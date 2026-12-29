"""API key lookup."""

import hmac

from .errors import AuthError


def _encode(key: str) -> bytes:
    return key.encode("utf-8", "surrogatepass")


class Authenticator:
    def __init__(self, tenants: list) -> None:
        self._keys = [(_encode(tenant.api_key), tenant.name) for tenant in tenants]
        self._longest = max((len(tenant.api_key) for tenant in tenants), default=0)

    def tenant(self, api_key: str) -> str:
        """Return the name of the tenant that owns the key."""
        found = None
        if type(api_key) is str and len(api_key) <= self._longest:
            given = _encode(api_key)
            for key, name in self._keys:
                if hmac.compare_digest(given, key):
                    found = name
        if found is None:
            raise AuthError("unknown api key")
        return found
