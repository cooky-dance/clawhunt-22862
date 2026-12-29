"""Parsing of request bodies."""

import json
from dataclasses import dataclass

from .errors import RequestError
from .limits import MAX_CHOICES, MAX_NEW_TOKENS, MAX_PROMPT_TOKENS, VOCAB_SIZE


@dataclass
class Params:
    prompt: list
    max_tokens: int
    temperature: float
    seed: int
    stop: list
    adapter: str
    user: str
    top_k: int = None
    logit_bias: dict = None
    n: int = 1
    session: str = None
    key: str = None
    priority: int = 1
    logprobs: bool = False
    min_tokens: int = 0
    repetition_penalty: int = 0


def _tokens(value: object, what: str) -> list:
    if not isinstance(value, list) or not value:
        raise RequestError(f"{what} must be a non-empty list")
    for token in value:
        if not isinstance(token, int) or token >= VOCAB_SIZE:
            raise RequestError(f"bad token {token!r} in {what}")
    return value


def parse_body(body: bytes) -> Params:
    try:
        data = json.loads(body)
    except ValueError as exc:
        raise RequestError(f"body is not JSON: {body[:200]!r}") from exc
    if "prompt" not in data or "max_tokens" not in data:
        raise RequestError("prompt and max_tokens are required")
    prompt = _tokens(data["prompt"], "prompt")
    if len(prompt) > MAX_PROMPT_TOKENS:
        raise RequestError("prompt is too long")
    max_tokens = int(data["max_tokens"])
    if max_tokens > MAX_NEW_TOKENS:
        raise RequestError("max_tokens is too large")
    stop = [_tokens(item, "stop") for item in data.get("stop", [])]
    bias = {int(k): int(v) for k, v in data.get("logit_bias", {}).items()}
    n = int(data.get("n", 1))
    if n > MAX_CHOICES:
        raise RequestError("n is too large")
    return Params(prompt=prompt, max_tokens=max_tokens,
                  top_k=data.get("top_k"), logit_bias=bias,
                  temperature=float(data.get("temperature", 0)), seed=data.get("seed", 0),
                  stop=stop, adapter=data.get("adapter"), user=data.get("user"),
                  n=n, session=data.get("session"), key=data.get("key"),
                  priority=data.get("priority", 1), logprobs=data.get("logprobs", False),
                  min_tokens=data.get("min_tokens", 0),
                  repetition_penalty=data.get("repetition_penalty", 0))
