"""SERVING.md section 14: submit_many is all or nothing."""

import pytest

from servelane import (AuthError, ClosedError, NotFoundError, QueueFullError, QuotaError,
                       RequestError)

from support import KA, KB, Backend, Gate, body, bounded, drain, in_thread, make, snapshot, sub
from test_concurrency import racy, together  # noqa: F401  (fixture)

GOOD = body(prompt=[1, 2], max_tokens=3)


@pytest.mark.parametrize("bodies", [[], [GOOD] * 33, (GOOD,), None, GOOD, {0: GOOD}, "x", 1,
                                    [GOOD, "text"], [GOOD, None], [bytearray(GOOD)], [[GOOD]]],
                         ids=range(12))
def test_invalid_lists(bodies):
    # "bodies is a list of 1 to MAX_SUBMIT_MANY (32) request bodies; anything else is a
    # RequestError"; "A body ... that is not bytes is a RequestError."
    engine = make()
    before = snapshot(engine)
    with pytest.raises(RequestError):
        engine.submit_many(KA, bodies)
    assert snapshot(engine) == before and engine.step() is False


def test_key_and_closed_come_first():
    engine = make()
    with pytest.raises(AuthError):
        engine.submit_many("bad", [])
    engine.close()
    with pytest.raises(AuthError):
        engine.submit_many("bad", [])
    for bodies in ([], None, [b"x"], [GOOD]):
        with pytest.raises(ClosedError):
            engine.submit_many(KA, bodies)


def test_thirty_two_in_order():
    engine = make()
    bodies = [body(prompt=[i + 1], max_tokens=1, priority=i % 3) for i in range(32)]
    ids = engine.submit_many(KA, bodies)
    assert len(set(ids)) == 32 and engine.list_requests(KA) == ids
    ids.clear()
    assert len(engine.list_requests(KA)) == 32
    drain(engine)
    assert [engine.poll(KA, i)["usage"]["prompt_tokens"]
            for i in engine.list_requests(KA)] == [1] * 32
    assert engine.metrics(KA)["submitted"] == 32


def prepared(tmp_path):
    """Adapter 'w', finished session 's', busy session 'b', held key 'h'."""
    log = tmp_path / "log"
    engine = make(Backend(), budget=2000, log_path=str(log))
    sub(engine, session="s", max_tokens=2)
    drain(engine)
    sub(engine, session="b", max_tokens=2)
    engine.submit(KA, body(key="h"))
    return engine, log


FAILURES = {
    "syntax": (b"{", RequestError),
    "field": (body(max_tokens=0), RequestError),
    "n-with-session": (body(session="z", n=2), RequestError),
    "adapter": (body(adapter="nothing"), NotFoundError),
    "busy": (body(session="b"), RequestError),
    "busy-in-batch": (body(session="new0"), RequestError),
    "too-long-session": (body(prompt=[1] * 4095, session="s"), RequestError),
    "conflict": (body(key="h", max_tokens=1), RequestError),
    "quota": (body(prompt=[1] * 1000, max_tokens=1024), QuotaError),
}


@pytest.mark.parametrize("position", [0, 2, 3])
@pytest.mark.parametrize("name", FAILURES)
def test_failure_leaves_no_trace(name, position, tmp_path):
    # "If one of them would raise, submit_many raises that error and nothing changes: no
    # request, id, reservation, session, idempotency key, metric or log line of the call
    # remains."
    engine, log = prepared(tmp_path)
    bad, error = FAILURES[name]
    batch = [body(session="new0", key="fresh", max_tokens=2), body(session="s", max_tokens=2),
             body(key="h"), body(prompt=[7] * 3, max_tokens=2)]
    if name == "busy-in-batch":
        position = max(position, 1)
    batch.insert(position, bad)
    names = ("s", "b", "new0", "z")
    before = snapshot(engine, sessions=names), log.read_bytes()
    with pytest.raises(error):
        engine.submit_many(KA, batch)
    assert (snapshot(engine, sessions=names), log.read_bytes()) == before
    # the key and the sessions of the call are free again
    again = engine.submit(KA, body(session="new0", key="fresh", max_tokens=1))
    assert engine.poll(KA, again)["status"] == "queued"
    sub(engine, session="s", max_tokens=2)
    drain(engine)
    assert engine.metrics(KA)["submitted"] == 5


def test_session_limit_adds_up():
    engine = make()
    for i in range(6):
        sub(engine, session=f"s{i}", max_tokens=1)
    drain(engine)
    batch = [body(session=f"n{i}") for i in range(3)]
    with pytest.raises(RequestError):
        engine.submit_many(KA, batch)
    for i in range(3):
        with pytest.raises(NotFoundError):
            engine.session_history(KA, f"n{i}")
    assert len(engine.submit_many(KA, batch[:2])) == 2


@pytest.mark.parametrize("held,count,ok", [(30, 2, True), (30, 3, False), (0, 32, True),
                                           (1, 32, False)])
def test_live_limit_adds_up(held, count, ok):
    engine = make()
    for _ in range(held):
        sub(engine, max_tokens=1)
    before = snapshot(engine)
    if ok:
        assert len(engine.submit_many(KA, [GOOD] * count)) == count
    else:
        with pytest.raises(QueueFullError):
            engine.submit_many(KA, [GOOD] * count)
        assert snapshot(engine) == before
        assert len(engine.submit_many(KA, [GOOD] * (32 - held))) == 32 - held


@pytest.mark.parametrize("budget,ok", [(20, True), (19, False)])
def test_budget_adds_up(budget, ok):
    engine = make(budget=budget)
    if ok:
        engine.submit_many(KA, [GOOD] * 4)
        assert engine.usage(KA)["remaining"] == 0
    else:
        with pytest.raises(QuotaError):
            engine.submit_many(KA, [GOOD] * 4)
        assert engine.usage(KA)["remaining"] == 19
        assert engine.step() is False


def test_first_failing_body_decides_the_error():
    engine = make(budget=10)
    with pytest.raises(NotFoundError):
        engine.submit_many(KA, [GOOD, body(adapter="none"), body(max_tokens=0)])
    with pytest.raises(QuotaError):
        engine.submit_many(KA, [body(max_tokens=50), body(adapter="none")])


@pytest.mark.parametrize("round_", range(6))
@pytest.mark.parametrize("fails", [False, True])
def test_no_other_call_sees_part_of_a_batch(round_, fails, racy):
    # "No other call ever sees a part of the batch."
    backend = Backend()
    engine = make(backend, budget=10 ** 6)
    good = body(prompt=[77], max_tokens=1)
    batch = [good] * 7 + [body(max_tokens=0) if fails else good]
    seen = []

    def work(index):
        if index == 0:
            for _ in range(4):
                try:
                    engine.submit_many(KA, batch)
                except RequestError:
                    pass
        elif index == 1:
            for _ in range(40):
                engine.step()
        else:
            for _ in range(60):
                seen.append((len(engine.list_requests(KA)),
                             (10 ** 6 - engine.usage(KA)["remaining"]) % 16,
                             engine.metrics(KA)["submitted"]))

    together(4, work)
    drain(engine)
    if fails:
        assert set(seen) == {(0, 0, 0)}
        assert not backend.calls
    else:
        assert all(listed % 8 == 0 and count % 8 == 0 for listed, _, count in seen)
        assert engine.metrics(KA)["finished"] == 32
        assert engine.usage(KA)["remaining"] == 10 ** 6 - 32 * 2


def test_does_not_wait_for_the_backend():
    backend = Backend()
    engine = make(backend)
    sub(engine)
    backend.forward_gate = gate = Gate()
    thread, errors = in_thread(engine.step)
    assert gate.entered.wait(10)
    assert len(bounded(lambda: engine.submit_many(KA, [GOOD] * 3))) == 3
    with pytest.raises(RequestError):
        bounded(lambda: engine.submit_many(KB, [GOOD, b"{"]))
    gate.open.set()
    thread.join(10)
    assert not thread.is_alive() and not errors
    drain(engine)
    assert engine.metrics(KA)["finished"] == 4
    assert engine.metrics(KB)["submitted"] == 0
