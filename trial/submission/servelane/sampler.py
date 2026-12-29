"""Choice of the next token."""

import hashlib
import math

from .limits import EOS


def adjust(scores: list, params: object, output: list, generated: int) -> list:
    """An adjusted copy of the scores, as section 5 orders it."""
    scores = list(scores)
    for token, value in params.logit_bias.items():
        scores[token] += value
    if params.repetition_penalty:
        for token in output:
            scores[token] -= params.repetition_penalty
    scores = [score if score > 0 else 0 for score in scores]
    if generated < params.min_tokens:
        scores[EOS] = 0
    if params.top_k and any(scores):
        order = sorted(range(len(scores)), key=lambda token: (-scores[token], token))
        for token in order[params.top_k:]:
            scores[token] = 0
    return scores


def share(scores: list, token: int) -> int:
    """The chosen token's part of all scores, in thousandths."""
    return scores[token] * 1000 // sum(scores)


def pick(scores: list, temperature: float, seed: int, position: int) -> int:
    """The next token. Depends on nothing but the arguments."""
    best = max(scores)
    if best <= 0:
        return EOS
    if temperature == 0:
        return scores.index(best)
    # Relative to the best score, so that no temperature can overflow.
    top = math.log(best)
    candidates = [token for token, score in enumerate(scores) if score > 0]
    weights = [math.exp((math.log(scores[token]) - top) / temperature) for token in candidates]
    noise = hashlib.sha256(f"{seed}:{position}".encode("ascii")).digest()
    target = (int.from_bytes(noise[:7], "big") >> 3) / (1 << 53) * math.fsum(weights)
    total = 0.0
    for token, weight in zip(candidates, weights):
        total += weight
        if total > target:
            return token
    return scores.index(best)
