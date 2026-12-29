"""The public engine."""

import itertools
import secrets
import threading

from . import schema, state
from .adapters import AdapterStore
from .audit import AuditLog
from .auth import Authenticator
from .backend import ToyBackend
from .cache import PrefixCache
from .config import Config, validate
from .errors import ClosedError, NotFoundError, QueueFullError, QuotaError, RequestError
from .idempotency import Idempotency, digest
from .limits import MAX_LIVE, MAX_SUBMIT_MANY
from .metrics import Metrics
from .quota import Ledger
from .request import Request
from .scheduler import Scheduler
from .sessions import Sessions


class Engine:
    """Locks: `_lock` guards all state and is never held while the backend runs,
    `_step_lock` lets one step run at a time, `_save_lock` orders the saves."""

    def __init__(self, config: Config, backend: object = None, *, log_path: str = None,
                 state_path: str = None, adapter_dir: str = None) -> None:
        validate(config)
        tenants = [tenant.name for tenant in config.tenants]
        self._lock = threading.RLock()
        self._step_lock = threading.Lock()
        self._save_lock = threading.Lock()
        self.auth = Authenticator(config.tenants)
        self.ledger = Ledger(config.tenants, state.load(state_path))
        self.adapters = AdapterStore(tenants, adapter_dir, self._lock)
        self.audit = AuditLog(log_path)
        self.state_path = state_path
        self.counters = Metrics(tenants)
        self.sessions = Sessions(tenants)
        self.idempotency = Idempotency(tenants)
        cache = PrefixCache(tenants, config.block_size, config.cache_blocks)
        self.scheduler = Scheduler(tenants, ToyBackend() if backend is None else backend,
                                   cache, config.batch_tokens, self._finish)
        self._requests = {tenant: {} for tenant in tenants}     # in order of acceptance
        self._closed = False
        self._order = itertools.count()

    def _check_open(self) -> None:
        if self._closed:
            raise ClosedError("the engine is closed")

    def submit(self, api_key: str, body: bytes) -> str:
        """Accept one request and return its id."""
        tenant = self.auth.tenant(api_key)
        self._check_open()
        body, params = schema.parse_body(body)
        return self._accept(tenant, [(params, digest(body))])[0]

    def submit_many(self, api_key: str, bodies: list) -> list:
        """Submit several requests at once: all of them or none."""
        tenant = self.auth.tenant(api_key)
        self._check_open()
        if not isinstance(bodies, list) or not 1 <= list.__len__(bodies) <= MAX_SUBMIT_MANY:
            raise RequestError(f"a list of 1 to {MAX_SUBMIT_MANY} bodies is required")
        items, invalid = [], None
        for body in list.__getitem__(bodies, slice(None)):
            try:
                body, params = schema.parse_body(body)
            except RequestError as exc:
                invalid = str(exc)      # raised only if no earlier body fails
                break
            items.append((params, digest(body)))
        return self._accept(tenant, items, invalid)

    def _accept(self, tenant: str, items: list, invalid: str = None) -> list:
        """Check the requests in order and, only if all pass, accept them."""
        with self._lock:
            self._check_open()
            ids, accepted, keys, sessions, reserved = [], [], {}, set(), 0
            for params, body_digest in items:
                if params.key is not None:
                    held = keys.get(params.key) or self.idempotency.find(tenant, params.key)
                    if held is not None:
                        if held[0] != body_digest:
                            raise RequestError("the key was used with another body")
                        ids.append(held[1])
                        continue
                weights = (0,) * 8
                if params.adapter is not None:
                    weights = self.adapters.get(tenant, params.adapter)
                prompt = params.prompt
                if params.session is not None:
                    prompt = self.sessions.prompt(tenant, params.session, prompt, sessions)
                    sessions.add(params.session)
                if len(self._requests[tenant]) + len(accepted) >= MAX_LIVE:
                    raise QueueFullError("too many requests")
                amount = len(prompt) + params.n * params.max_tokens
                available = self.ledger.remaining[tenant] - reserved
                if amount > available:
                    raise QuotaError(f"need {amount}, have {available}")
                reserved += amount
                request = Request(f"req-{secrets.token_hex(16)}", tenant, params, prompt,
                                  weights, amount, next(self._order))
                accepted.append(request)
                ids.append(request.id)
                if params.key is not None:
                    keys[params.key] = (body_digest, request.id)
            if invalid is not None:
                raise RequestError(invalid)
            for request in accepted:
                self._add(request)
            for key, (body_digest, request_id) in keys.items():
                self.idempotency.remember(tenant, key, body_digest, request_id)
            return ids

    def _add(self, request: Request) -> None:
        tenant, params = request.tenant, request.params
        self.ledger.reserve(tenant, request.reserved)
        if params.session is not None:
            self.sessions.start(tenant, params.session)
        self._requests[tenant][request.id] = request
        self.scheduler.add(request)
        self.counters.submitted(tenant)
        self.audit.write("submit", tenant=tenant, request_id=request.id, user=params.user)

    def step(self) -> bool:
        """Run one scheduling step."""
        with self._step_lock:
            with self._lock:
                work = self.scheduler.plan()
            if not work:
                return False
            failed, sampled = self.scheduler.run(work)
            with self._lock:
                self.scheduler.apply(work, failed, sampled)
            return True

    def _request(self, tenant: str, request_id: str) -> Request:
        """A request of the tenant; the caller holds the lock."""
        request = None
        if isinstance(request_id, str):
            request = self._requests[tenant].get(str.__str__(request_id))
        if request is None:
            raise NotFoundError("no such request")
        return request

    def poll(self, api_key: str, request_id: str) -> dict:
        """Status, outputs and usage of a request."""
        tenant = self.auth.tenant(api_key)
        with self._lock:
            request = self._request(tenant, request_id)
            choices = [choice.view() for choice in request.choices]
            return {"status": request.status, "finish_reason": request.finish_reason,
                    "tokens": list(choices[0]["tokens"]), "choices": choices,
                    "usage": request.usage()}

    def read(self, api_key: str, request_id: str, choice: int = 0) -> list:
        """Tokens of one choice that were not read before."""
        tenant = self.auth.tenant(api_key)
        with self._lock:
            request = self._request(tenant, request_id)
            if (not isinstance(choice, int) or isinstance(choice, bool)
                    or not 0 <= int.__int__(choice) < len(request.choices)):
                raise RequestError("no such choice")
            selected = request.choices[int.__int__(choice)]
            end = selected.visible()
            tokens = selected.output[selected.delivered:end]
            selected.delivered = end
            return tokens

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
            del self._requests[tenant][request.id]
            if request.params.key is not None:
                self.idempotency.forget(tenant, request.params.key)

    def list_requests(self, api_key: str) -> list:
        """Ids of the requests that have not been released, oldest first."""
        tenant = self.auth.tenant(api_key)
        with self._lock:
            return list(self._requests[tenant])

    def session_history(self, api_key: str, name: str) -> list:
        """The tokens a session remembers."""
        tenant = self.auth.tenant(api_key)
        name = schema.name(name, "session")
        with self._lock:
            return self.sessions.history(tenant, name)

    def end_session(self, api_key: str, name: str) -> None:
        """Forget a session."""
        tenant = self.auth.tenant(api_key)
        name = schema.name(name, "session")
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
        """Create or replace one of the caller's adapters."""
        self.adapters.register(self.auth.tenant(api_key), name, data)

    def remove_adapter(self, api_key: str, name: str) -> None:
        """Remove one of the caller's adapters."""
        self.adapters.remove(self.auth.tenant(api_key), name)

    def usage(self, api_key: str) -> dict:
        """The caller's budget and what remains of it."""
        tenant = self.auth.tenant(api_key)
        with self._lock:
            return {"budget": self.ledger.budget[tenant],
                    "remaining": self.ledger.remaining[tenant]}

    def metrics(self, api_key: str) -> dict:
        """The caller's counters."""
        tenant = self.auth.tenant(api_key)
        with self._lock:
            return self.counters.snapshot(tenant)

    def save_state(self) -> None:
        """Save what would remain if all unfinished requests were cancelled now."""
        if not self.state_path:
            return
        with self._save_lock:
            with self._lock:
                remaining = dict(self.ledger.remaining)
                for tenant, requests in self._requests.items():
                    for request in requests.values():
                        if request.status != "finished":
                            remaining[tenant] += request.reserved - self._charge(
                                request, "cancelled")
            state.save(self.state_path, remaining)

    def close(self) -> None:
        """Stop accepting work, cancel what is unfinished and save the budgets."""
        with self._lock:
            self._closed = True
            unfinished = [request for requests in self._requests.values()
                          for request in requests.values() if request.status != "finished"]
            for request in sorted(unfinished, key=lambda item: item.order):
                self._finish(request, "cancelled")
        self.save_state()

    @staticmethod
    def _charge(request: Request, reason: str) -> int:
        if reason == "error" or (reason == "cancelled" and request.status == "queued"):
            return 0
        return len(request.prompt) + request.generated

    def _finish(self, request: Request, reason: str = None) -> None:
        """Finish a request; the caller holds the lock.

        `reason` is "cancelled" or "error", or None if every choice has ended.
        """
        charge = self._charge(request, reason)
        if reason is not None:
            for choice in request.open_choices():
                choice.finish_reason = reason
        reason = reason or request.choices[0].finish_reason
        request.status = "finished"
        request.finish_reason = reason
        self.scheduler.drop(request)
        if request.params.session is not None:
            history = None
            if reason in ("stop", "length"):
                history = request.prompt + request.choices[0].output
            self.sessions.finish(request.tenant, request.params.session, history)
        # Nothing of the backend and nothing only needed to generate is kept.
        request.state = request.keys = None
        for choice in request.choices:
            choice.state = None
        self.ledger.settle(request.tenant, request.reserved, charge)
        self.ledger.record(request.tenant, request.id, reason, charge)
        self.counters.finished(request.tenant, request.usage())
        self.audit.write("finish", tenant=request.tenant, request_id=request.id,
                         finish_reason=reason, prompt_tokens=len(request.prompt),
                         completion_tokens=request.generated)
