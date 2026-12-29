"""Choice of the next token."""

import bisect
import hashlib
import itertools
import math
import random
from collections import Counter

from .limits import EOS, VOCAB_SIZE
from .schema import Params


def adjust(scores: list, params: Params, generated: list) -> list:
    """Apply the request's sampling fields to a copy of the scores."""
    result = list(scores)
    for token, value in params.logit_bias.items():
        result[token] += value
    if params.repetition_penalty:
        for token, count in Counter(generated).items():
            result[token] -= params.repetition_penalty * count
    result = [max(0, score) for score in result]
    if len(generated) < params.min_tokens:
        result[EOS] = 0
    if params.top_k is not None:
        # The sort is stable, so lower tokens win ties.
        order = sorted(range(len(result)), key=lambda token: -result[token])
        for token in order[params.top_k:]:
            result[token] = 0
    return result


def share(scores: list, token: int) -> int:
    """The token's part of all adjusted scores, in thousandths."""
    total = sum(scores)
    return scores[token] * 1000 // total if total else 0


def _draw(scores: list, temperature: float, seed: int, position: int) -> int:
    """A draw that depends only on the arguments."""
    tokens = [token for token in range(VOCAB_SIZE) if scores[token] > 0]
    # Logarithms relative to the maximum cannot overflow at any temperature.
    top = math.log(max(scores))
    weights = [math.exp((math.log(scores[token]) - top) / temperature) for token in tokens]
    totals = list(itertools.accumulate(weights))
    digest = hashlib.sha256(f"{seed}:{position}".encode("ascii")).digest()
    point = random.Random(int.from_bytes(digest, "big")).random() * totals[-1]
    index = bisect.bisect_right(totals, point)
    # Rounding can put the point on the total itself.
    return tokens[min(index, bisect.bisect_left(totals, totals[-1]))]


def pick(scores: list, temperature: float, seed: int, position: int) -> int:
    if not any(scores):
        return EOS
    if temperature == 0:
        return max(range(len(scores)), key=scores.__getitem__)
    return _draw(scores, temperature, seed, position)
