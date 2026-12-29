"""API key lookup."""

import hashlib

from .errors import AuthError


def _digest(key: str) -> bytes:
    return hashlib.sha256(str.encode(key, "utf-8", "surrogatepass")).digest()


class Authenticator:
    def __init__(self, tenants: list) -> None:
        # Digests are looked up, so that timing says nothing about the keys themselves.
        self._by_digest = {_digest(tenant.api_key): tenant.name for tenant in tenants}
        self._longest = max(len(tenant.api_key) for tenant in tenants)

    def tenant(self, api_key: str) -> str:
        """Return the name of the tenant that owns the key."""
        if isinstance(api_key, str) and str.__len__(api_key) <= self._longest:
            name = self._by_digest.get(_digest(api_key))
            if name is not None:
                return name
        raise AuthError("unknown api key")
