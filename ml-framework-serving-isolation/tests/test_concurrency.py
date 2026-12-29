"""SERVING.md section 1: many threads, and no waiting for the backend."""

import random
import sys
import threading

import pytest

from servelane import NotFoundError, QueueFullError, QuotaError

from support import KA, KB, Backend, Gate, body, bounded, drain, in_thread, make, outcome, sub


@pytest.fixture
def racy():
    old = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    yield
    sys.setswitchinterval(old)


class Blocked:
    """An engine whose step is stuck inside the backend."""

    def __init__(self, where, warm=0):
        self.backend = Backend({(1, 2, 3): [5] * 30})
        self.engine = make(self.backend, budget=1000)
        self.id = sub(self.engine, max_tokens=20)
        self.done = sub(self.engine, KB, max_tokens=1)
        for _ in range(warm + 1):
            self.engine.step()
        self.gate = Gate()
        setattr(self.backend, where + "_gate", self.gate)

    def __enter__(self):
        self.thread, self.errors = in_thread(self.engine.step)
        assert self.gate.entered.wait(10)
        return self

    def __exit__(self, *exc):
        self.gate.open.set()
        self.thread.join(10)
        assert not self.thread.is_alive()
        if exc[0] is None:
            assert not self.errors


@pytest.mark.parametrize("where", ["forward", "scores"])
@pytest.mark.parametrize("call", [
    lambda b: sub(b.engine, KB), lambda b: sub(b.engine, KA),
    lambda b: b.engine.poll(KB, b.done), lambda b: b.engine.poll(KA, b.id),
    lambda b: b.engine.read(KA, b.id), lambda b: b.engine.read(KB, b.done),
    lambda b: b.engine.cancel(KA, b.id), lambda b: b.engine.cancel(KB, b.done),
    lambda b: b.engine.release(KB, b.done), lambda b: b.engine.usage(KB),
    lambda b: b.engine.usage(KA), lambda b: b.engine.metrics(KB),
    lambda b: b.engine.submit_many(KB, [body(), body()]), lambda b: b.engine.statement(KA),
    lambda b: b.engine.list_requests(KA), lambda b: b.engine.list_adapters(KA),
    lambda b: outcome(lambda: b.engine.session_history(KA, "s")),
    lambda b: outcome(lambda: b.engine.end_session(KA, "s")),
], ids=["submit-b", "submit-a", "poll-b", "poll-a", "read-a", "read-b", "cancel-a",
        "cancel-b", "release-b", "usage-b", "usage-a", "metrics-b", "many-b", "statement-a",
        "requests-a", "adapters-a", "history-a", "end-a"])
def test_never_waits_for_the_backend(where, call):
    # "submit, poll, read, cancel, release, usage and metrics never wait for a backend call
    # to return."
    with Blocked(where) as blocked:
        bounded(lambda: call(blocked))


@pytest.mark.parametrize("where", ["forward", "scores"])
@pytest.mark.parametrize("warm", [0, 3])
@pytest.mark.parametrize("release", [False, True])
def test_cancel_during_backend_call(where, warm, release):
    with Blocked(where, warm=warm) as blocked:
        engine = blocked.engine
        seen = bounded(lambda: engine.poll(KA, blocked.id))
        assert bounded(lambda: engine.cancel(KA, blocked.id)) is True
        cancelled = bounded(lambda: engine.poll(KA, blocked.id))
        remaining = bounded(lambda: engine.usage(KA))["remaining"]
        assert cancelled["finish_reason"] == "cancelled"
        usage = cancelled["usage"]
        assert remaining == 1000 - usage["prompt_tokens"] - usage["completion_tokens"]
        assert usage["completion_tokens"] == seen["usage"]["completion_tokens"]
        if release:
            bounded(lambda: engine.release(KA, blocked.id))
    drain(engine)
    assert engine.usage(KA)["remaining"] == remaining
    if release:
        with pytest.raises(NotFoundError):
            engine.poll(KA, blocked.id)
    else:
        assert engine.poll(KA, blocked.id) == cancelled
    assert engine.metrics(KA)["finished"] == 1


def test_one_backend_call_at_a_time():
    # "At most one step runs the backend at a time."
    with Blocked("forward") as blocked:
        others = [in_thread(blocked.engine.step) for _ in range(4)]
        others[0][0].join(0.3)
        assert blocked.backend.max_active == 1
    for thread, errors in others:
        thread.join(10)
        assert not thread.is_alive() and not errors
    assert blocked.backend.max_active == 1


def together(count, work):
    barrier = threading.Barrier(count)
    failures = []

    def target(index):
        barrier.wait()
        try:
            work(index)
        except BaseException as exc:  # asserted below
            failures.append(exc)

    threads = [threading.Thread(target=target, args=(i,), daemon=True) for i in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
        assert not thread.is_alive()
    assert not failures, failures[:3]


@pytest.mark.parametrize("round_", range(8))
def test_concurrent_submit_never_overspends(round_, racy):
    engine = make(budget=70)
    accepted = []

    def work(_):
        for _ in range(5):
            try:
                accepted.append(sub(engine))
            except QuotaError:
                pass

    together(8, work)
    assert len(accepted) == 10
    assert engine.usage(KA)["remaining"] == 0
    assert engine.metrics(KA)["submitted"] == 10


@pytest.mark.parametrize("round_", range(8))
def test_concurrent_submit_keeps_max_live(round_, racy):
    engine = make()
    accepted = []

    def work(_):
        for _ in range(8):
            try:
                accepted.append(sub(engine, max_tokens=1))
            except QueueFullError:
                pass

    together(8, work)
    assert len(accepted) == 32 and len(set(accepted)) == 32


@pytest.mark.parametrize("round_", range(8))
def test_concurrent_cancel_settles_once(round_, racy):
    engine = make(budget=1000)
    ids = [sub(engine) for _ in range(8)]
    engine.step()
    wins = []
    together(8, lambda _: wins.extend(i for i in ids if engine.cancel(KA, i)))
    assert len(wins) == len(set(wins))
    spent = 0
    for request_id in ids:
        view = engine.poll(KA, request_id)
        assert view["status"] == "finished"
        if view["usage"]["completion_tokens"]:
            spent += 3 + view["usage"]["completion_tokens"]
    assert engine.usage(KA)["remaining"] == 1000 - spent
    assert engine.metrics(KA)["finished"] == 8


@pytest.mark.parametrize("round_", range(8))
def test_step_races_cancel_release(round_, racy):
    engine = make(budget=10 ** 5, batch=256)
    stop = threading.Event()

    def tenant(index):
        key = [KA, KB][index % 2]
        rng = random.Random(round_ * 10 + index)
        mine = []
        for _ in range(30):
            if len(mine) < 7:
                mine.append(sub(engine, key, prompt=[1] * rng.randint(1, 20),
                                max_tokens=rng.randint(1, 5)))
            chosen = rng.choice(mine)
            engine.poll(key, chosen)
            engine.read(key, chosen)
            if rng.random() < 0.3:
                engine.cancel(key, chosen)
            if engine.poll(key, chosen)["status"] == "finished":
                engine.release(key, chosen)
                mine.remove(chosen)
        for chosen in mine:
            engine.cancel(key, chosen)

    def stepper():
        while not stop.is_set():
            engine.step()

    steppers = [in_thread(stepper) for _ in range(2)]
    try:
        together(4, tenant)
    finally:
        stop.set()
        for thread, errors in steppers:
            thread.join(20)
            assert not thread.is_alive() and not errors, errors
    drain(engine)
    for key in (KA, KB):
        metrics, remaining = engine.metrics(key), engine.usage(key)["remaining"]
        assert metrics["finished"] == metrics["submitted"]
        # Requests cancelled while queued are free, so charges are at most the usage sums.
        charged = 10 ** 5 - remaining
        assert metrics["completion_tokens"] <= charged
        assert charged <= metrics["prompt_tokens"] + metrics["completion_tokens"]
