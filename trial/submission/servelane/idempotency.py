"""Deduplication of retried submissions."""

import hashlib


def digest(body: bytes) -> bytes:
    return hashlib.sha256(body).digest()


class Idempotency:
    def __init__(self, tenants: list) -> None:
        self._held = {tenant: {} for tenant in tenants}

    def find(self, tenant: str, key: str) -> tuple:
        """(body digest, request id) of the held key, or None."""
        return self._held[tenant].get(key)

    def remember(self, tenant: str, key: str, body_digest: bytes, request_id: str) -> None:
        self._held[tenant][key] = (body_digest, request_id)

    def forget(self, tenant: str, key: str) -> None:
        self._held[tenant].pop(key, None)
