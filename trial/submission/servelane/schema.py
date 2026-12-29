"""Parsing and validation of everything that tenants send."""

import json
import re
from dataclasses import dataclass, field

from .errors import RequestError
from .limits import (ADAPTER_WEIGHTS, MAX_ADAPTER_BYTES, MAX_BIAS, MAX_BIAS_VALUE,
                     MAX_BODY_BYTES, MAX_CHOICES, MAX_KEY_CHARS, MAX_NEW_TOKENS,
                     MAX_PRIORITY, MAX_PROMPT_TOKENS, MAX_STOP_LEN, MAX_STOPS,
                     MAX_USER_CHARS, MAX_WEIGHT, VOCAB_SIZE)

_NAME = re.compile(r"[a-z0-9_-]{1,64}")
_TOKEN_KEYS = {str(token): token for token in range(VOCAB_SIZE)}
_FIELDS = frozenset(("prompt", "max_tokens", "temperature", "seed", "stop", "top_k",
                     "logit_bias", "adapter", "user", "n", "min_tokens",
                     "repetition_penalty", "logprobs", "priority", "key", "session"))


@dataclass
class Params:
    prompt: list
    max_tokens: int
    temperature: float = 0.0
    seed: int = 0
    stop: list = field(default_factory=list)
    adapter: str = None
    user: str = None
    top_k: int = None
    logit_bias: dict = field(default_factory=dict)
    n: int = 1
    session: str = None
    key: str = None
    priority: int = 1
    logprobs: bool = False
    min_tokens: int = 0
    repetition_penalty: int = 0


def name(value: object, what: str) -> str:
    """A valid adapter or session name as a plain string."""
    if isinstance(value, str):
        value = str.__str__(value)
        if _NAME.fullmatch(value):
            return value
    raise RequestError(f"bad {what} name")


def _unique(pairs: list) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


def _no_constant(value: str) -> None:
    raise ValueError("not a JSON number")


def _document(data: object, limit: int, what: str) -> tuple:
    """The bytes as a plain copy and the JSON value that they hold."""
    if not isinstance(data, bytes):
        raise RequestError(f"{what} must be bytes")
    if bytes.__len__(data) > limit:
        raise RequestError(f"{what} is too large")
    data = bytes.__getitem__(data, slice(None))
    try:
        value = json.loads(data.decode("utf-8"), object_pairs_hook=_unique,
                           parse_constant=_no_constant)
    except (ValueError, RecursionError):
        raise RequestError(f"{what} is not valid JSON") from None
    return data, value


def _integer(value: object, low: int, high: int, what: str) -> int:
    if type(value) is not int or not low <= value <= high:
        raise RequestError(f"{what} must be an integer from {low} to {high}")
    return value


def _tokens(value: object, limit: int, what: str) -> list:
    if not isinstance(value, list) or not 1 <= len(value) <= limit:
        raise RequestError(f"{what} must be a list of 1 to {limit} tokens")
    for token in value:
        _integer(token, 0, VOCAB_SIZE - 1, f"a token of {what}")
    return value


def _string(value: object, low: int, high: int, what: str) -> str:
    if not isinstance(value, str) or not low <= len(value) <= high:
        raise RequestError(f"{what} must be a string of {low} to {high} characters")
    return value


def parse_body(body: bytes) -> tuple:
    """Return the body as plain bytes and its parameters."""
    body, data = _document(body, MAX_BODY_BYTES, "the body")
    if not isinstance(data, dict) or not _FIELDS.issuperset(data):
        raise RequestError("the body must be an object with known fields only")
    if "prompt" not in data or "max_tokens" not in data:
        raise RequestError("prompt and max_tokens are required")
    params = Params(prompt=_tokens(data["prompt"], MAX_PROMPT_TOKENS, "prompt"),
                    max_tokens=_integer(data["max_tokens"], 1, MAX_NEW_TOKENS, "max_tokens"))
    if "temperature" in data:
        value = data["temperature"]
        if type(value) not in (int, float) or not 0 <= value <= 2:
            raise RequestError("temperature must be a number from 0 to 2")
        params.temperature = float(value)
    for what, low, high in (("seed", 0, 2 ** 32 - 1), ("top_k", 1, VOCAB_SIZE),
                            ("n", 1, MAX_CHOICES), ("min_tokens", 0, params.max_tokens),
                            ("repetition_penalty", 0, 1000), ("priority", 0, MAX_PRIORITY)):
        if what in data:
            setattr(params, what, _integer(data[what], low, high, what))
    if "stop" in data:
        stop = data["stop"]
        if not isinstance(stop, list) or len(stop) > MAX_STOPS:
            raise RequestError("stop must be a short list of sequences")
        params.stop = [_tokens(item, MAX_STOP_LEN, "a stop sequence") for item in stop]
    if "logit_bias" in data:
        bias = data["logit_bias"]
        if not isinstance(bias, dict) or len(bias) > MAX_BIAS:
            raise RequestError("logit_bias must be a small object")
        for key, value in bias.items():
            if key not in _TOKEN_KEYS:
                raise RequestError("bad token in logit_bias")
            params.logit_bias[_TOKEN_KEYS[key]] = _integer(
                value, -MAX_BIAS_VALUE, MAX_BIAS_VALUE, "a bias")
    if "logprobs" in data:
        if type(data["logprobs"]) is not bool:
            raise RequestError("logprobs must be a boolean")
        params.logprobs = data["logprobs"]
    if "adapter" in data:
        params.adapter = name(data["adapter"], "adapter")
    if "session" in data:
        params.session = name(data["session"], "session")
        if params.n != 1:
            raise RequestError("a session needs n to be 1")
    if "user" in data:
        params.user = _string(data["user"], 0, MAX_USER_CHARS, "user")
    if "key" in data:
        params.key = _string(data["key"], 1, MAX_KEY_CHARS, "key")
    return body, params


def parse_adapter(data: bytes) -> tuple:
    """Return an adapter file as plain bytes and its weights."""
    data, value = _document(data, MAX_ADAPTER_BYTES, "the adapter file")
    if not isinstance(value, dict) or set(value) != {"weights"}:
        raise RequestError("an adapter file holds exactly the weights")
    weights = value["weights"]
    if not isinstance(weights, list) or len(weights) != ADAPTER_WEIGHTS:
        raise RequestError("an adapter needs eight weights")
    return data, tuple(_integer(w, 0, MAX_WEIGHT, "a weight") for w in weights)
