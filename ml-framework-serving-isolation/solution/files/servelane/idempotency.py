"""Deduplication of retried submissions, per tenant. The engine lock guards it."""

from .errors import RequestError
from .request import Request


class Idempotency:
    def __init__(self, tenants: list) -> None:
        self._held = {tenant: {} for tenant in tenants}  # key -> (digest, request id)

    def find(self, tenant: str, key: str, digest: bytes, pending: dict) -> str:
        """The id held by the key, here or among `pending`, or None."""
        if key is None:
            return None
        held = self._held[tenant].get(key) or pending.get(key)
        if held is None:
            return None
        if held[0] != digest:
            raise RequestError("the key was used with another body")
        return held[1]

    def remember(self, request: Request) -> None:
        if request.params.key is not None:
            self._held[request.tenant][request.params.key] = (request.digest, request.id)

    def forget(self, request: Request) -> None:
        """The request was released, so its key is free again."""
        if request.params.key is not None:
            del self._held[request.tenant][request.params.key]
