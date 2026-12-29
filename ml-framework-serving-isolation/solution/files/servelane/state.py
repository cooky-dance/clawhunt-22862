"""Persistence of the remaining budgets."""

import json

from .errors import ServeError
from .fsio import atomic_write


def load(path: str) -> dict:
    """Saved remaining amounts; empty if there is no file."""
    if path is None:
        return {}
    try:
        with open(path, "rb") as handle:
            data = json.loads(handle.read().decode("utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, RecursionError):
        raise ServeError("the state file cannot be read") from None
    # The previous release wrote the amounts themselves; now they are wrapped, which
    # no file of that release looks like, as its values are all integers.
    if _amounts(data):
        return data
    if type(data) is dict and set(data) == {"remaining"} and _amounts(data["remaining"]):
        return data["remaining"]
    raise ServeError("the state file cannot be understood")


def _amounts(value: object) -> bool:
    """Whether the value maps names to remaining amounts."""
    return type(value) is dict and all(type(v) is int and v >= 0 for v in value.values())


def save(path: str, remaining: dict) -> None:
    atomic_write(path, json.dumps({"remaining": remaining}).encode("ascii"))
