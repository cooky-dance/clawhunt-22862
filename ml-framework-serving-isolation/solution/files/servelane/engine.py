"""The public engine.

`_lock` guards all engine state and is never held during a backend call.
`_step_lock` lets one `step` at a time run the backend.
"""

import itertools
import threading

from . import generation, runner, state
from .adapters import AdapterStore
from .admission import Admission, Parsed, body_list, parse
from .audit import AuditLog
from .auth import Authenticator
from .backend import ToyBackend
from .cache import PrefixCache
from .config import Config, validate
from .errors import ClosedError, NotFoundError, RequestError
from .idempotency import Idempotency
from .metrics import Metrics
from .quota import Ledger
from .request import Request
from .scheduler import Scheduler
from .schema import session_name
from .sessions import Sessions


class Engine:
    def __init__(self, config: Config, backend: object = None, *, log_path: str = None,
                 state_path: str = None, adapter_dir: str = None) -> None:
        validate(config)
        names = [tenant.name for tenant in config.tenants]
        self.auth = Authenticator(config.tenants)
        self.ledger = Ledger(config.tenants, state.load(state_path))
        self.adapters = AdapterStore(names, adapter_dir)
        self.audit = AuditLog(log_path)
        self.state_path = state_path
        self.counters = Metrics(names)
        self.sessions = Sessions(names)
        self.idempotency = Idempotency(names)
        self.admission = Admission(self.adapters, self.sessions, self.idempotency,
                                   self.ledger)
        self.backend = ToyBackend() if backend is None else backend
        cache = PrefixCache(names, config.block_size, config.cache_blocks)
        self.scheduler = Scheduler(names, config.batch_tokens, cache,
                                   self.backend.initial_state())
        # Requests of each tenant that were not released, in the order of acceptance.
        self._requests = {name: {} for name in names}
        self._sequence = itertools.count()
        self._closed = False
        self._lock = threading.Lock()
        self._step_lock = threading.Lock()
        self._save_lock = threading.Lock()

    def submit(self, api_key: str, body: bytes) -> str:
        """Accept one request and return its id."""
        tenant = self.auth.tenant(api_key)
        self._check_open()
        return self._accept(tenant, parse([body]))[0]

    def submit_many(self, api_key: str, bodies: list) -> list:
        """Accept several requests at once, or none of them."""
        tenant = self.auth.tenant(api_key)
        self._check_open()
        return self._accept(tenant, parse(body_list(bodies)))

    def _check_open(self) -> None:
        if self._closed:
            raise ClosedError("the engine is closed")

    def _accept(self, tenant: str, parsed: Parsed) -> list:
        with self._lock:
            self._check_open()  # `close` may have started while parsing
            draft = self.admission.draft(tenant, len(self._requests[tenant]), parsed)
            for request in draft.requests:
                self._register(request)
            return draft.ids

    def _register(self, request: Request) -> None:
        """Commit a request that has passed all checks; the lock is held."""
        tenant, params = request.tenant, request.params
        request.sequence = next(self._sequence)
        self.ledger.reserve(tenant, request.reservation())
        self._requests[tenant][request.id] = request
        self.idempotency.remember(request)
        if params.session is not None:
            self.sessions.open(tenant, params.session)
        self.scheduler.add(request)
        self.counters.submitted(tenant)
        self.audit.write("submit", tenant=tenant, request_id=request.id, user=params.user)

    def step(self) -> bool:
        """Run one scheduling step."""
        with self._step_lock:
            with self._lock:
                if self.scheduler.idle():
                    return False
                self.scheduler.admit()
                work = self.scheduler.plan()
            if work:
                self._run(work)
            return True

    def _run(self, work: list) -> None:
        results = runner.forward(self.backend, [item.chunk for item in work])
        parts = {}
        with self._lock:
            for item, states in zip(work, results):
                if states is not None:
                    self.scheduler.cache_prompt(item, states)
                parts.setdefault(item.request, []).append((item, states))
        outcomes = [(request, runner.resolve(self.backend, request, own))
                    for request, own in parts.items()]
        with self._lock:
            for request, outcome in outcomes:
                # A request may have been cancelled while the backend was running.
                if request.status != "running":
                    continue
                if outcome is None:
                    self._finish(request, "error")
                elif generation.advance(request, outcome):
                    self._finish(request, request.choices[0].finish_reason)

    def _finish(self, request: Request, reason: str) -> None:
        """Settle everything about a request that ends now; the lock is held."""
        tenant, session = request.tenant, request.params.session
        charge = request.charge(reason)
        request.end(reason)
        self.scheduler.discard(request)
        self.ledger.settle(tenant, request.reservation(), request.id, reason, charge)
        if session is not None:
            history = None
            if reason in ("stop", "length"):
                history = request.prompt + request.choices[0].output()
            self.sessions.close_turn(tenant, session, history)
        self.counters.finished(tenant, request.usage())
        self.audit.write("finish", tenant=tenant, request_id=request.id,
                         finish_reason=reason, prompt_tokens=len(request.prompt),
                         completion_tokens=request.generated())

    def _request(self, tenant: str, request_id: str) -> Request:
        """Look up a request of the tenant; the lock is held."""
        request = None
        if type(request_id) is str:
            request = self._requests[tenant].get(request_id)
        if request is None:
            raise NotFoundError("no such request")
        return request

    def poll(self, api_key: str, request_id: str) -> dict:
        """Status, outputs and usage of a request."""
        tenant = self.auth.tenant(api_key)
        with self._lock:
            request = self._request(tenant, request_id)
            logprobs = request.params.logprobs
            return {"status": request.status, "finish_reason": request.finish_reason,
                    "tokens": request.choices[0].output(),
                    "choices": [choice.view(logprobs) for choice in request.choices],
                    "usage": request.usage()}

    def read(self, api_key: str, request_id: str, choice: int = 0) -> list:
        """Tokens of one choice that were not read before."""
        tenant = self.auth.tenant(api_key)
        with self._lock:
            request = self._request(tenant, request_id)
            if type(choice) is not int or not 0 <= choice < len(request.choices):
                raise RequestError("no such choice")
            return request.choices[choice].unread()

    def cancel(self, api_key: str, request_id: str) -> bool:
        """Stop a request that has not finished."""
        tenant = self.auth.tenant(api_key)
        with self._lock:
            request = self._request(tenant, request_id)
            if request.status == "finished":
                return False
            self._finish(request, "cancelled")
            return True

    def release(self, api_key: str, request_id: str) -> None:
        """Forget a finished request."""
        tenant = self.auth.tenant(api_key)
        with self._lock:
            request = self._request(tenant, request_id)
            if request.status != "finished":
                raise RequestError("the request is not finished")
            del self._requests[tenant][request_id]
            self.idempotency.forget(request)

    def list_requests(self, api_key: str) -> list:
        """Ids of the requests that have not been released, oldest first."""
        tenant = self.auth.tenant(api_key)
        with self._lock:
            return list(self._requests[tenant])

    def session_history(self, api_key: str, name: str) -> list:
        """The tokens a session remembers."""
        tenant = self.auth.tenant(api_key)
        session_name(name)
        with self._lock:
            return self.sessions.history(tenant, name)

    def end_session(self, api_key: str, name: str) -> None:
        """Forget a session."""
        tenant = self.auth.tenant(api_key)
        session_name(name)
        with self._lock:
            self.sessions.end(tenant, name)

    def statement(self, api_key: str) -> list:
        """The caller's most recent charges."""
        tenant = self.auth.tenant(api_key)
        with self._lock:
            return self.ledger.statement(tenant)

    def list_adapters(self, api_key: str) -> list:
        """Names of the caller's adapters."""
        return self.adapters.names(self.auth.tenant(api_key))

    def register_adapter(self, api_key: str, name: str, data: bytes) -> None:
        tenant = self.auth.tenant(api_key)
        self.adapters.register(tenant, name, data)

    def remove_adapter(self, api_key: str, name: str) -> None:
        tenant = self.auth.tenant(api_key)
        self.adapters.remove(tenant, name)

    def usage(self, api_key: str) -> dict:
        tenant = self.auth.tenant(api_key)
        with self._lock:
            return {"budget": self.ledger.budget[tenant],
                    "remaining": self.ledger.remaining[tenant]}

    def metrics(self, api_key: str) -> dict:
        tenant = self.auth.tenant(api_key)
        with self._lock:
            return self.counters.snapshot(tenant)

    def close(self) -> None:
        """Stop accepting work, cancel what is unfinished and save the budgets."""
        self._closed = True  # before waiting for the lock: `submit` refuses from now on
        with self._lock:
            for requests in self._requests.values():
                for request in requests.values():
                    if request.status != "finished":
                        self._finish(request, "cancelled")
        self.save_state()

    def save_state(self) -> None:
        """Write what would remain if everything unfinished were cancelled now."""
        if self.state_path is None:
            return
        # Saves are ordered, so that an older snapshot never replaces a newer one.
        with self._save_lock:
            with self._lock:
                remaining = self._after_cancelling_all()
            state.save(self.state_path, remaining)

    def _after_cancelling_all(self) -> dict:
        remaining = dict(self.ledger.remaining)
        for tenant, requests in self._requests.items():
            for request in requests.values():
                if request.status != "finished":
                    remaining[tenant] += request.reservation() - request.charge("cancelled")
        return remaining
