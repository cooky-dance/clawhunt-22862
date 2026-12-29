"""Choice of the next token."""

import random

_rng = random.Random()


def adjust(scores: list, bias: dict, top_k: int) -> list:
    for token, value in bias.items():
        scores[token] += value
    if top_k:
        limit = sorted(scores, reverse=True)[top_k - 1]
        return [score if score >= limit else 0 for score in scores]
    return scores


def penalise(scores: list, output: list, penalty: int, allow_eos: bool) -> None:
    """Lower the scores of repeated tokens and, early on, forbid the end token."""
    for token in output:
        scores[token] -= penalty
    if not allow_eos:
        scores[0] = 0


def share(scores: list, token: int) -> int:
    """The chosen token's part of all scores, in thousandths."""
    return scores[token] * 1000 // sum(scores)


def pick(scores: list, temperature: float, seed: int, position: int) -> int:
    if temperature == 0:
        return max(range(len(scores)), key=lambda token: (scores[token], token))
    if position == 0:
        _rng.seed(seed)
    weights = [score ** (1.0 / temperature) for score in scores]
    return _rng.choices(range(len(scores)), weights=weights)[0]
