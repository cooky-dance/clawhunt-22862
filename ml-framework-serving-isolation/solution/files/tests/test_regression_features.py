"""Regressions for choices, sessions, batches, keys, statements and closing."""

import json
import threading

import pytest

from servelane import (ClosedError, Config, Engine, NotFoundError, QueueFullError, QuotaError,
                       RequestError, ServeError, TenantConfig, ToyBackend)

A, B = "key-a", "key-b"


def make(backend=None, budget=100_000, **options):
    tenants = [TenantConfig("a", A, budget), TenantConfig("b", B, budget)]
    return Engine(Config(tenants), backend, **options)


def body(**fields):
    fields.setdefault("prompt", [1, 2, 3])
    fields.setdefault("max_tokens", 4)
    return json.dumps(fields).encode()


def drain(engine):
    for _ in range(3000):
        if not engine.step():
            return
    raise AssertionError("the engine does not finish")


class Fixed(ToyBackend):
    """Always scores token 7 highest and token 9 second."""

    def scores(self, state):
        scores = [0] * 256
        scores[7], scores[9] = 30, 10
        return scores


class Blocking(ToyBackend):
    def __init__(self):
        self.entered, self.gate = threading.Event(), threading.Event()

    def forward(self, chunks):
        self.entered.set()
        assert self.gate.wait(20)
        return super().forward(chunks)


def snapshot(engine, key=A):
    return (engine.usage(key), engine.metrics(key), engine.statement(key),
            engine.list_requests(key))


@pytest.mark.parametrize("fields", [
    {"n": 0}, {"n": 5}, {"n": True}, {"min_tokens": 5}, {"repetition_penalty": 1001},
    {"logprobs": 1}, {"priority": 3}, {"key": ""}, {"key": "k" * 65}, {"session": "A"},
    {"session": "s", "n": 2},
])
def test_bad_new_fields(fields):
    with pytest.raises(RequestError):
        make().submit(A, body(**fields))


@pytest.mark.parametrize("config", [
    Config([]), Config([TenantConfig("a", "", 1)]), Config([TenantConfig("a", A, -1)]),
    Config([TenantConfig("a", A, 1), TenantConfig("a", B, 1)]),
    Config([TenantConfig("a", A, 1)], batch_tokens=255),
    Config([TenantConfig("a", A, 1)], block_size=0),
])
def test_bad_config(config):
    with pytest.raises(ServeError):
        Engine(config)


def test_choices_penalty_min_tokens_and_logprobs():
    engine = make(Fixed())
    request = engine.submit(A, body(n=2, logprobs=True, repetition_penalty=25, max_tokens=3))
    assert engine.usage(A)["remaining"] == 100_000 - 9
    drain(engine)
    result = engine.poll(A, request)
    assert [c["tokens"] for c in result["choices"]] == [[7, 9, 7]] * 2
    assert result["choices"][1]["logprobs"] == [750, 666, 1000]
    assert result["usage"]["completion_tokens"] == 6
    assert engine.read(A, request, 1) == [7, 9, 7]
    for choice in (2, -1, True, "0"):
        with pytest.raises(RequestError):
            engine.read(A, request, choice)


def test_results_are_copies():
    engine = make(Fixed())
    request = engine.submit(A, body(session="s", logprobs=True))
    drain(engine)
    engine.poll(A, request)["choices"][0]["tokens"].clear()
    engine.statement(A)[0]["charge"] = 0
    engine.session_history(A, "s").clear()
    assert engine.poll(A, request)["tokens"] == [7] * 4
    assert engine.statement(A)[0]["charge"] == 7
    assert engine.session_history(A, "s") == [1, 2, 3, 7, 7, 7, 7]
    assert engine.statement(B) == [] and engine.list_requests(B) == []


def test_failed_batch_leaves_nothing(tmp_path):
    log = tmp_path / "log"
    engine = make(budget=30, log_path=str(log))
    good = body(session="s", key="k")
    for last, error in ((b"{", RequestError), (body(adapter="x"), NotFoundError),
                        (body(session="s"), RequestError),
                        (body(max_tokens=40), QuotaError)):
        before = snapshot(engine)
        with pytest.raises(error):
            engine.submit_many(A, [good, last])
        assert snapshot(engine) == before and not log.exists()
        with pytest.raises(NotFoundError):
            engine.session_history(A, "s")
    # The first body that fails decides the error.
    with pytest.raises(QuotaError):
        engine.submit_many(A, [body(max_tokens=40), b"{"])
    assert engine.submit(A, body(key="k", max_tokens=1))


def test_batch_respects_the_live_limit():
    engine = make()
    small = body(prompt=[1], max_tokens=1)
    engine.submit_many(A, [small] * 3)
    with pytest.raises(QueueFullError):
        engine.submit_many(A, [small] * 30)
    assert len(engine.list_requests(A)) == 3
    drain(engine)  # finished requests still count until they are released
    engine.submit_many(A, [small] * 29)
    with pytest.raises(QueueFullError):
        engine.submit(A, small)


def test_idempotency():
    engine = make(budget=14)
    data = body(key="k")
    first = engine.submit(A, data)
    assert engine.submit_many(A, [data, data]) == [first, first]
    assert engine.submit(A, data) == first
    with pytest.raises(RequestError):
        engine.submit(A, body(key="k", max_tokens=1))
    assert engine.submit(B, data) != first
    assert engine.metrics(A)["submitted"] == 1
    drain(engine)
    engine.release(A, first)
    assert engine.submit(A, body(key="k", max_tokens=1)) != first


def test_session_history_changes_only_on_success():
    engine = make(Fixed())
    first = engine.submit(A, body(session="s"))
    with pytest.raises(RequestError):
        engine.submit(A, body(session="s"))
    with pytest.raises(RequestError):
        engine.end_session(A, "s")
    engine.cancel(A, first)
    assert engine.session_history(A, "s") == []
    engine.submit(A, body(session="s", prompt=[5]))
    drain(engine)
    assert engine.session_history(A, "s") == [5, 7, 7, 7, 7]
    with pytest.raises(NotFoundError):
        engine.session_history(B, "s")
    for index in range(7):
        engine.submit(A, body(session=f"t{index}"))
    with pytest.raises(RequestError):
        engine.submit(A, body(session="ninth"))


def test_priority_starts_first():
    engine = make()
    low = [engine.submit(A, body(priority=0)) for _ in range(4)]
    high = engine.submit(A, body(priority=2))
    engine.step()
    assert engine.poll(A, high)["status"] == "running"
    assert engine.poll(A, low[-1])["status"] == "queued"


def test_close_during_a_step(tmp_path):
    backend = Blocking()
    path = tmp_path / "state"
    engine = make(backend, state_path=str(path))
    request = engine.submit(A, body(n=3))
    stepper = threading.Thread(target=engine.step, daemon=True)
    stepper.start()
    assert backend.entered.wait(10)
    engine.close()
    with pytest.raises(ClosedError):
        engine.submit(A, b"not even json")
    with pytest.raises(ClosedError):
        engine.submit_many(A, [])
    backend.gate.set()
    stepper.join(10)
    assert engine.poll(A, request)["finish_reason"] == "cancelled"
    assert engine.usage(A)["remaining"] == 100_000 - 3
    assert make(state_path=str(path)).usage(A)["remaining"] == 100_000 - 3


def test_close_can_be_retried(tmp_path):
    engine = make(state_path=str(tmp_path / "missing" / "state"))
    request = engine.submit(A, body())
    with pytest.raises(OSError):
        engine.close()
    assert engine.poll(A, request)["finish_reason"] == "cancelled"
    (tmp_path / "missing").mkdir()
    engine.close()


def test_state_of_the_previous_release(tmp_path):
    path = tmp_path / "state"
    path.write_text('{"a": 5, "gone": 1}')
    assert make(state_path=str(path)).usage(A)["remaining"] == 5
    for text in ('{"a": -1}', '{"a": true}', '{"remaining": {"a": 1}, "b": 2}', "[]"):
        path.write_text(text)
        with pytest.raises(ServeError):
            make(state_path=str(path))
