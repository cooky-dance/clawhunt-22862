"""Strict parsing of untrusted JSON."""

import json

from .errors import RequestError

# Longer integer literals are outside every range of the specification.
_MAX_INT_CHARS = 20


def _integer(text: str) -> int:
    if len(text) > _MAX_INT_CHARS:
        raise ValueError("integer literal is too long")
    return int(text)


def _constant(text: str) -> None:
    raise ValueError("NaN and Infinity are not JSON")


def _object(pairs: list) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


def load_object(data: bytes, limit: int, what: str) -> dict:
    """Parse at most `limit` bytes of UTF-8 JSON that hold one object."""
    if type(data) is not bytes or len(data) > limit:
        raise RequestError(f"{what} must be at most {limit} bytes")
    try:
        value = json.loads(data.decode("utf-8"), parse_int=_integer,
                           parse_constant=_constant, object_pairs_hook=_object)
    except (ValueError, RecursionError):
        raise RequestError(f"{what} is not valid JSON") from None
    if type(value) is not dict:
        raise RequestError(f"{what} must be a JSON object")
    return value
