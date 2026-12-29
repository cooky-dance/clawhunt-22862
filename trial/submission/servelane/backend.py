"""The model interface and a small deterministic model."""

from typing import NamedTuple

from .limits import EOS, VOCAB_SIZE

_MASK = (1 << 64) - 1


class Chunk(NamedTuple):
    state: object
    tokens: tuple
    weights: tuple


def _mix(value: int) -> int:
    value = (value * 0x9E3779B97F4A7C15 + 0x632BE59BD9B4E019) & _MASK
    return value ^ (value >> 29)


class ToyBackend:
    """A hash chain standing in for a model; states are integers."""

    def initial_state(self) -> object:
        return 0x5EED

    def forward(self, chunks: list) -> list:
        results = []
        for chunk in chunks:
            state = chunk.state
            bias = 0
            for weight in chunk.weights:
                bias = _mix(bias ^ weight)
            states = []
            for token in chunk.tokens:
                state = _mix(state ^ bias ^ (token + 1))
                states.append(state)
            results.append(states)
        return results

    def scores(self, state: object) -> list:
        scores = []
        value = state
        for _ in range(VOCAB_SIZE):
            value = _mix(value)
            scores.append((value >> 40) % 1000)
        scores[EOS] //= 4
        scores[1] += 1
        return scores
