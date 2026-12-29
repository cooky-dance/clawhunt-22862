"""Parsing of request bodies."""

import re
from dataclasses import dataclass

from .errors import RequestError
from .limits import (MAX_BIAS, MAX_BIAS_VALUE, MAX_BODY_BYTES, MAX_CHOICES, MAX_KEY_CHARS,
                     MAX_NEW_TOKENS, MAX_PRIORITY, MAX_PROMPT_TOKENS, MAX_STOP_LEN,
                     MAX_STOPS, MAX_USER_CHARS, VOCAB_SIZE)
from .strictjson import load_object

_FIELDS = frozenset(("prompt", "max_tokens", "temperature", "seed", "stop", "top_k",
                     "logit_bias", "adapter", "user", "n", "min_tokens",
                     "repetition_penalty", "logprobs", "priority", "key", "session"))
_NAME = re.compile(r"[a-z0-9_-]{1,64}")
_MAX_NAME_CHARS = 64
_MAX_PENALTY = 1000
_TOKEN_NAMES = {str(token): token for token in range(VOCAB_SIZE)}


@dataclass(frozen=True)
class Params:
    """The validated fields of a body."""

    prompt: list
    max_tokens: int
    temperature: float
    seed: int
    stop: list
    adapter: str
    user: str
    top_k: int
    logit_bias: dict
    n: int
    min_tokens: int
    repetition_penalty: int
    logprobs: bool
    priority: int
    key: str
    session: str


def _name(value: object, what: str) -> str:
    if (type(value) is not str or len(value) > _MAX_NAME_CHARS
            or not _NAME.fullmatch(value)):
        raise RequestError(f"invalid {what} name")
    return value


def adapter_name(value: object) -> str:
    """Return the value if it is a valid adapter name."""
    return _name(value, "adapter")


def session_name(value: object) -> str:
    """Return the value if it is a valid session name."""
    return _name(value, "session")


def _integer(value: object, low: int, high: int, what: str) -> int:
    if type(value) is not int or not low <= value <= high:
        raise RequestError(f"{what} must be an integer from {low} to {high}")
    return value


def _tokens(value: object, longest: int, what: str) -> list:
    if type(value) is not list or not 1 <= len(value) <= longest:
        raise RequestError(f"{what} must be a list of 1 to {longest} tokens")
    for token in value:
        _integer(token, 0, VOCAB_SIZE - 1, what)
    return value


def _temperature(value: object) -> float:
    if type(value) not in (int, float) or not 0 <= value <= 2:
        raise RequestError("temperature must be a number from 0 to 2")
    return float(value)


def _stops(value: object) -> list:
    if type(value) is not list or len(value) > MAX_STOPS:
        raise RequestError(f"stop must be a list of at most {MAX_STOPS} sequences")
    return [_tokens(item, MAX_STOP_LEN, "stop") for item in value]


def _bias(value: object) -> dict:
    if type(value) is not dict or len(value) > MAX_BIAS:
        raise RequestError(f"logit_bias must be an object of at most {MAX_BIAS} entries")
    result = {}
    for key, bias in value.items():
        if key not in _TOKEN_NAMES:
            raise RequestError("logit_bias keys must be tokens in canonical decimal")
        result[_TOKEN_NAMES[key]] = _integer(bias, -MAX_BIAS_VALUE, MAX_BIAS_VALUE, "bias")
    return result


def _string(value: object, shortest: int, longest: int, what: str) -> str:
    if type(value) is not str or not shortest <= len(value) <= longest:
        raise RequestError(f"{what} must be a string of {shortest} to {longest} characters")
    return value


def _boolean(value: object, what: str) -> bool:
    if type(value) is not bool:
        raise RequestError(f"{what} must be a boolean")
    return value


def _generation(data: dict, max_tokens: int) -> dict:
    """The fields that steer the choice of tokens."""
    return {
        "temperature": _temperature(data.get("temperature", 0)),
        "seed": _integer(data.get("seed", 0), 0, 2**32 - 1, "seed"),
        "stop": _stops(data.get("stop", [])),
        "top_k": _integer(data["top_k"], 1, VOCAB_SIZE, "top_k") if "top_k" in data else None,
        "logit_bias": _bias(data.get("logit_bias", {})),
        "n": _integer(data.get("n", 1), 1, MAX_CHOICES, "n"),
        "min_tokens": _integer(data.get("min_tokens", 0), 0, max_tokens, "min_tokens"),
        "repetition_penalty": _integer(data.get("repetition_penalty", 0), 0, _MAX_PENALTY,
                                       "repetition_penalty"),
        "logprobs": _boolean(data.get("logprobs", False), "logprobs"),
    }


def parse_body(body: bytes) -> Params:
    """Validate a request body."""
    data = load_object(body, MAX_BODY_BYTES, "body")
    if not _FIELDS.issuperset(data):
        raise RequestError("unknown field")
    if "prompt" not in data or "max_tokens" not in data:
        raise RequestError("prompt and max_tokens are required")
    max_tokens = _integer(data["max_tokens"], 1, MAX_NEW_TOKENS, "max_tokens")
    params = Params(
        prompt=_tokens(data["prompt"], MAX_PROMPT_TOKENS, "prompt"),
        max_tokens=max_tokens,
        adapter=adapter_name(data["adapter"]) if "adapter" in data else None,
        user=_string(data["user"], 0, MAX_USER_CHARS, "user") if "user" in data else None,
        priority=_integer(data.get("priority", 1), 0, MAX_PRIORITY, "priority"),
        key=_string(data["key"], 1, MAX_KEY_CHARS, "key") if "key" in data else None,
        session=session_name(data["session"]) if "session" in data else None,
        **_generation(data, max_tokens))
    if params.session is not None and params.n != 1:
        raise RequestError("a session requires n to be 1")
    return params
