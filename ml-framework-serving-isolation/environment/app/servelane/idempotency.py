"""Deduplication of retried submissions."""


class Idempotency:
    def __init__(self) -> None:
        self._ids = {}

    def find(self, tenant: str, key: str, body: bytes) -> str:
        """The id of the request submitted earlier under the key, or None."""
        if key is None:
            return None
        return self._ids.get(key)

    def remember(self, tenant: str, key: str, body: bytes, request_id: str) -> None:
        if key is not None:
            self._ids[key] = request_id
