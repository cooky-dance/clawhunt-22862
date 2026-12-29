"""SERVING.md section 6, compared step by step with an independent reference model."""

import random

import pytest

from support import KA, Backend, make, sub


def held(generated, stops):
    """Longest suffix that is a proper prefix of one of the stop sequences."""
    best = 0
    for stop in stops:
        for length in range(1, len(stop)):
            if generated[len(generated) - length:] == stop[:length]:
                best = max(best, length)
    return best


def expect(generated, stops, limit):
    """(visible output, finish reason) after these tokens were generated."""
    if generated[-1] == 0:
        return generated[:-1], "stop"
    matched = [len(s) for s in stops if generated[-len(s):] == s]
    if matched:
        return generated[:-max(matched)], "stop"
    if len(generated) == limit:
        return list(generated), "length"
    return generated[:len(generated) - held(generated, stops)], None


def check(script, stops, limit):
    engine = make(Backend({(9,): script}))
    request_id = sub(engine, prompt=[9], max_tokens=limit, stop=stops)
    received = []
    for count in range(1, limit + 1):
        assert engine.step() is True
        visible, reason = expect(script[:count], stops, limit)
        before = engine.poll(KA, request_id)
        assert before["tokens"] == visible
        assert before["finish_reason"] == reason
        received += engine.read(KA, request_id)
        assert received == visible
        assert engine.poll(KA, request_id)["tokens"] == visible
        if reason:
            break
    assert engine.step() is False


FIXED = [
    ([1, 2, 1, 2, 3, 4], [[1, 2, 3]]),
    ([1, 1, 1, 1, 1, 2], [[1, 1, 2]]),
    ([1, 2, 1, 2, 1, 3], [[1, 2, 1, 3]]),
    ([1, 2, 3, 4], [[1, 2, 3, 4], [2, 3]]),
    ([1, 2, 4, 4], [[1, 2, 3], [2, 4]]),
    ([1, 2, 3, 5], [[1, 2], [1, 2, 3, 4]]),
    ([4, 1, 2, 1], [[1, 2, 5], [2, 1, 5]]),
    ([1] * 6, [[1] * 16]),
    ([1, 2] * 4, [[2, 1, 2, 2], [1, 2, 9]]),
    ([3, 3, 3, 0], [[3, 3, 3, 3]]),
]


@pytest.mark.parametrize("script,stops", FIXED, ids=range(len(FIXED)))
def test_overlapping_stops(script, stops):
    check(script, stops, len(script))


@pytest.mark.parametrize("seed", range(150))
def test_random_streams(seed):
    rng = random.Random(seed)
    alphabet = [1, 2, 3][:rng.choice([2, 2, 3])]
    stops = [[rng.choice(alphabet) for _ in range(rng.randint(2, 5))]
             for _ in range(rng.randint(1, 4))]
    limit = rng.randint(1, 14)
    script = [rng.choice(alphabet * 8 + [0]) for _ in range(limit)]
    check(script, stops, limit)


@pytest.mark.parametrize("how", ["cancelled", "error"])
@pytest.mark.parametrize("script,stops,shown", [
    ([5, 7], [[7, 8]], [5]),
    ([7, 8], [[7, 8, 9]], []),
    ([5, 1, 2], [[2, 3], [1, 2, 3]], [5]),
    ([5, 6], [[7, 8]], [5, 6]),
], ids=range(4))
def test_held_tokens_dropped(how, script, stops, shown):
    # "When it finishes with "cancelled" or "error", they do not."
    backend = Backend({(9,): script + [4, 4, 4]})
    engine = make(backend, budget=1000)
    request_id = sub(engine, prompt=[9], max_tokens=20, stop=stops)
    for _ in script:
        engine.step()
    if how == "cancelled":
        assert engine.cancel(KA, request_id) is True
    else:
        backend.bad_forward = {script[-1]}
        engine.step()
    view = engine.poll(KA, request_id)
    assert view["finish_reason"] == how
    assert view["tokens"] == shown
    assert engine.read(KA, request_id) == shown
    assert view["usage"]["completion_tokens"] == len(script)
    charge = 1 + len(script) if how == "cancelled" else 0
    assert engine.usage(KA)["remaining"] == 1000 - charge
