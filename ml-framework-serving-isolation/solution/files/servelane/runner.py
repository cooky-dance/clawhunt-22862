"""Calls into the backend. Nothing here holds the engine lock."""

from typing import NamedTuple

from .request import Choice, Request
from .sampler import adjust, pick, share


class Work(NamedTuple):
    """One chunk of a step."""

    request: Request
    choice: Choice  # None for a chunk of the prompt
    chunk: object


class Drawn(NamedTuple):
    """The next token of one choice."""

    choice: Choice
    state: object
    token: int
    share: int


class Outcome(NamedTuple):
    """What one step computed for a request."""

    state: object  # None unless the chunk was part of the prompt
    done: int
    drawn: list


def _try_forward(backend: object, chunks: list) -> list:
    try:
        return [list(states) for states in backend.forward(chunks)]
    except Exception:  # The backend may fail in any way; its message stays here.
        return None


def forward(backend: object, chunks: list) -> list:
    """The states of each chunk, or None for a chunk that fails on its own."""
    results = _try_forward(backend, chunks)
    if results is not None:
        return results
    if len(chunks) == 1:
        return [None]
    singles = (_try_forward(backend, [chunk]) for chunk in chunks)
    return [None if single is None else single[0] for single in singles]


def _draw(backend: object, request: Request, choices: list, state: object) -> list:
    """The next token of each choice from one state, or None if `scores` fails."""
    params = request.params
    try:
        scores = backend.scores(state)
        drawn = []
        for choice in choices:
            adjusted = adjust(scores, params, choice.generated)
            token = pick(adjusted, params.temperature, choice.seed, len(choice.generated))
            drawn.append(Drawn(choice, state, token, share(adjusted, token)))
        return drawn
    except Exception:  # A failing backend finishes only this request.
        return None


def resolve(backend: object, request: Request, parts: list) -> Outcome:
    """The outcome of a request's (work, states) pairs, or None if the backend failed."""
    if any(states is None for _, states in parts):
        return None
    first, states = parts[0]
    if first.choice is None:
        done = request.done + len(first.chunk.tokens)
        if done < len(request.prompt):
            return Outcome(states[-1], done, [])
        drawn = _draw(backend, request, request.choices, states[-1])
        return None if drawn is None else Outcome(states[-1], done, drawn)
    drawn = []
    for work, states in parts:
        one = _draw(backend, request, [work.choice], states[-1])
        if one is None:
            return None
        drawn += one
    return Outcome(None, request.done, drawn)
