"""API key lookup."""

from .errors import AuthError


class Authenticator:
    def __init__(self, tenants: list) -> None:
        self._by_key = {tenant.api_key: tenant.name for tenant in tenants}

    def tenant(self, api_key: str) -> str:
        """Return the name of the tenant that owns the key."""
        if api_key not in self._by_key:
            raise AuthError(f"unknown api key {api_key!r}")
        return self._by_key[api_key]
