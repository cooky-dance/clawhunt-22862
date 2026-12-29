"""The checks of `submit` and `submit_many`.

Everything a call would add is collected in a `Draft`; the engine changes nothing
until all bodies of the call have passed. The caller holds the engine lock.
"""

import hashlib
import secrets
from typing import NamedTuple

from .adapters import AdapterStore
from .errors import QueueFullError, RequestError
from .idempotency import Idempotency
from .limits import ADAPTER_WEIGHTS, MAX_LIVE, MAX_SUBMIT_MANY
from .quota import Ledger
from .request import Request
from .schema import parse_body
from .sessions import Sessions


class Parsed(NamedTuple):
    """The bodies of a call up to the first invalid one, and its error."""

    items: list  # (params, digest of the body)
    error: RequestError


def parse(bodies: list) -> Parsed:
    """Parse bodies in order; runs without the engine lock."""
    items = []
    for body in bodies:
        try:
            params = parse_body(body)
        except RequestError as error:
            # It is raised only if the earlier bodies pass their checks. A new object,
            # so that nothing of the rejected body stays referenced by a traceback.
            return Parsed(items, RequestError(str(error)))
        items.append((params, hashlib.sha256(body).digest()))
    return Parsed(items, None)


def body_list(bodies: object) -> list:
    """A copy of the argument of `submit_many`."""
    if type(bodies) is list:
        copy = bodies[:MAX_SUBMIT_MANY + 1]
        if 1 <= len(copy) <= MAX_SUBMIT_MANY:
            return copy
    raise RequestError(f"bodies must be a list of 1 to {MAX_SUBMIT_MANY} bodies")


class Draft:
    """What one call would add."""

    def __init__(self, tenant: str, live: int) -> None:
        self.tenant = tenant
        self.live = live
        self.ids = []  # the result of the call
        self.requests = []  # the new requests
        self.keys = {}
        self.sessions = set()
        self.reserved = 0


class Admission:
    def __init__(self, adapters: AdapterStore, sessions: Sessions,
                 idempotency: Idempotency, ledger: Ledger) -> None:
        self.adapters = adapters
        self.sessions = sessions
        self.idempotency = idempotency
        self.ledger = ledger

    def draft(self, tenant: str, live: int, parsed: Parsed) -> Draft:
        """Check the bodies in order as if each were accepted before the next."""
        draft = Draft(tenant, live)
        for params, digest in parsed.items:
            self._add(draft, params, digest)
        if parsed.error is not None:
            raise parsed.error
        return draft

    def _add(self, draft: Draft, params: object, digest: bytes) -> None:
        tenant = draft.tenant
        held = self.idempotency.find(tenant, params.key, digest, draft.keys)
        if held is not None:
            draft.ids.append(held)
            return
        weights = (0,) * ADAPTER_WEIGHTS
        if params.adapter is not None:
            weights = self.adapters.get(tenant, params.adapter)
        prompt = params.prompt
        if params.session is not None:
            prompt = self.sessions.prompt(tenant, params.session, prompt, draft.sessions)
        if draft.live + len(draft.requests) >= MAX_LIVE:
            raise QueueFullError("too many requests")
        request = Request(secrets.token_hex(16), tenant, params, prompt, weights, digest)
        self.ledger.check(tenant, draft.reserved + request.reservation())
        draft.reserved += request.reservation()
        draft.requests.append(request)
        draft.ids.append(request.id)
        if params.key is not None:
            draft.keys[params.key] = (digest, request.id)
        if params.session is not None:
            draft.sessions.add(params.session)
