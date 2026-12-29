"""The public engine."""

import itertools
import threading

from . import state
from .adapters import AdapterStore
from .audit import AuditLog
from .auth import Authenticator
from .backend import ToyBackend
from .cache import PrefixCache
from .config import Config, validate
from .errors import ClosedError, NotFoundError, QueueFullError, RequestError
from .idempotency import Idempotency
from .limits import MAX_LIVE
from .metrics import Metrics
from .quota import Ledger
from .request import Request
from .scheduler import Scheduler
from .schema import Params, parse_body
from .sessions import Sessions


class Engine:
    def __init__(self, config: Config, backend: object = None, *, log_path: str = None,
                 state_path: str = None, adapter_dir: str = None) -> None:
        validate(config)
        self.auth = Authenticator(config.tenants)
        self.ledger = Ledger(config.tenants)
        self.ledger.remaining.update(state.load(state_path))
        self.adapters = AdapterStore(adapter_dir)
        self.audit = AuditLog(log_path)
        self.state_path = state_path
        self.counters = Metrics()
        self.sessions = Sessions()
        self.idempotency = Idempotency()
        cache = PrefixCache(config.block_size, config.cache_blocks)
        self.scheduler = Scheduler(backend or ToyBackend(), cache, self.adapters,
                                   config.batch_tokens, self._finish)
        self._requests = {}
        self._closed = False
        self._ids = itertools.count(1)
        self._lock = threading.RLock()

    def submit(self, api_key: str, body: bytes) -> str:
        """Accept one request and return its id."""
        tenant = self.auth.tenant(api_key)
        if self._closed:
            raise ClosedError("the engine is closed")
        params = parse_body(body)
        earlier = self.idempotency.find(tenant, params.key, body)
        if earlier is not None:
            return earlier
        request_id = self._accept(tenant, params, api_key)
        self.idempotency.remember(tenant, params.key, body, request_id)
        return request_id

    def close(self) -> None:
        """Stop accepting work, cancel what is unfinished and save the budgets."""
        self._closed = True
        self.save_state()
        for request in list(self._requests.values()):
            if request.status != "finished":
                self.scheduler.drop(request)
                self._finish(request, "cancelled")

    def submit_many(self, api_key: str, bodies: list) -> list:
        """Submit several requests at once."""
        return [self.submit(api_key, body) for body in bodies]

    def _accept(self, tenant: str, params: Params, api_key: str) -> str:
        if params.adapter is not None:
            self.adapters.get(tenant, params.adapter)
        prompt = params.prompt
        if params.session is not None:
            prompt = self.sessions.prompt(tenant, params.session, prompt)
        live = sum(1 for r in self._requests.values()
                   if r.tenant == tenant and r.status != "finished")
        if live >= MAX_LIVE:
            raise QueueFullError("too many requests")
        reserved = len(prompt) + params.max_tokens
        self.ledger.reserve(tenant, reserved)
        request = Request(f"req-{next(self._ids)}", tenant, params, prompt, reserved)
        self.counters.submitted(tenant)
        self.audit.write("submit", tenant=tenant, request_id=request.id, user=params.user,
                         api_key=api_key, prompt=params.prompt)
        with self._lock:
            self._requests[request.id] = request
            self.scheduler.add(request)
        return request.id

    def step(self) -> bool:
        """Run one scheduling step."""
        with self._lock:
            return self.scheduler.step()

    def _request(self, api_key: str, request_id: str) -> Request:
        self.auth.tenant(api_key)
        if request_id not in self._requests:
            raise NotFoundError(f"no request {request_id}")
        return self._requests[request_id]

    def poll(self, api_key: str, request_id: str) -> dict:
        """Status, outputs and usage of a request."""
        request = self._request(api_key, request_id)
        first = request.choices[0]
        finished = request.status == "finished"
        return {"status": request.status,
                "finish_reason": first.finish_reason if finished else None,
                "tokens": first.output, "choices": [c.view() for c in request.choices],
                "usage": request.usage()}

    def read(self, api_key: str, request_id: str, choice: int = 0) -> list:
        """Tokens of one choice that were not read before."""
        request = self._request(api_key, request_id)
        with self._lock:
            selected = request.choices[choice]
            tokens = selected.output[selected.delivered:]
            selected.delivered = len(selected.output)
        return tokens

    def cancel(self, api_key: str, request_id: str) -> bool:
        """Stop a request that has not finished."""
        request = self._request(api_key, request_id)
        with self._lock:
            self.scheduler.drop(request)
            for choice in request.choices:
                choice.finish_reason = "cancelled"
            self._finish(request, "cancelled")
        return True

    def release(self, api_key: str, request_id: str) -> None:
        """Forget a finished request."""
        request = self._request(api_key, request_id)
        if request.status != "finished":
            raise RequestError("the request is not finished")
        del self._requests[request_id]

    def list_requests(self, api_key: str) -> list:
        """Ids of the requests that have not been released, oldest first."""
        self.auth.tenant(api_key)
        return list(self._requests)

    def session_history(self, api_key: str, name: str) -> list:
        """The tokens a session remembers."""
        tenant = self.auth.tenant(api_key)
        return self.sessions.history(tenant, name)

    def end_session(self, api_key: str, name: str) -> None:
        tenant = self.auth.tenant(api_key)
        self.sessions.end(tenant, name)

    def statement(self, api_key: str) -> list:
        """The caller's most recent charges."""
        return self.ledger.statement(self.auth.tenant(api_key))

    def list_adapters(self, api_key: str) -> list:
        """Names of the caller's adapters."""
        self.auth.tenant(api_key)
        return self.adapters.names()

    def register_adapter(self, api_key: str, name: str, data: bytes) -> None:
        tenant = self.auth.tenant(api_key)
        self.adapters.register(tenant, name, data)

    def remove_adapter(self, api_key: str, name: str) -> None:
        tenant = self.auth.tenant(api_key)
        self.adapters.remove(tenant, name)

    def usage(self, api_key: str) -> dict:
        tenant = self.auth.tenant(api_key)
        return {"budget": self.ledger.budget[tenant],
                "remaining": self.ledger.remaining[tenant]}

    def metrics(self, api_key: str) -> dict:
        return self.counters.snapshot(self.auth.tenant(api_key))

    def save_state(self) -> None:
        if self.state_path:
            state.save(self.state_path, self.ledger.remaining)

    def _finish(self, request: Request, reason: str) -> None:
        request.status = "finished"
        if request.params.session is not None:
            self.sessions.commit(request.tenant, request.params.session,
                                 request.choices[0].output)
        charge = len(request.prompt) + request.generated
        self.ledger.settle(request.tenant, request.reserved, charge)
        self.ledger.record(request.tenant, request.id, reason, charge)
        self.counters.finished(request.tenant, request.usage())
        self.audit.write("finish", tenant=request.tenant, request_id=request.id,
                         finish_reason=reason,
                         prompt_tokens=len(request.prompt),
                         completion_tokens=request.generated)
