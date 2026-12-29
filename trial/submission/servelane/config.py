"""Operator configuration."""

from dataclasses import dataclass, field

from .errors import ServeError
from .limits import MAX_CHOICES, MAX_RUNNING, MAX_TENANTS


@dataclass(frozen=True)
class TenantConfig:
    """One customer of the server."""

    name: str
    api_key: str = field(repr=False)
    budget: int


@dataclass(frozen=True)
class Config:
    """Settings of one engine."""

    tenants: list
    batch_tokens: int = 256
    block_size: int = 16
    cache_blocks: int = 64


def validate(config: Config) -> None:
    """Refuse a configuration that the engine cannot serve."""
    if not 1 <= len(config.tenants) <= MAX_TENANTS:
        raise ServeError(f"between 1 and {MAX_TENANTS} tenants are required")
    names = [tenant.name for tenant in config.tenants]
    if len(set(names)) != len(names):
        raise ServeError("tenant names must be unique")
    keys = [tenant.api_key for tenant in config.tenants]
    if len(set(keys)) != len(keys):
        raise ServeError("api keys must be unique")
    for tenant in config.tenants:
        if not tenant.name or not tenant.api_key:
            raise ServeError("a tenant needs a name and a key")
        if tenant.budget < 0:
            raise ServeError("budgets must not be negative")
    if config.batch_tokens < MAX_TENANTS * MAX_RUNNING * MAX_CHOICES:
        raise ServeError("batch_tokens is too small")
    if config.block_size < 1 or config.cache_blocks < 0:
        raise ServeError("bad cache settings")
