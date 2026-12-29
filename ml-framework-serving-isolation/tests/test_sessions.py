"""SERVING.md section 16 with cancellation, failure, cache, limits and tenants."""

import pytest

from servelane import (NotFoundError, QueueFullError, QuotaError, RequestError, ServeError)

from support import KA, KB, Backend, Gate, adapter, bounded, drain, in_thread, make, run, sub
from test_concurrency import racy, together  # noqa: F401  (fixture)


def turn(engine, prompt, max_tokens=4, key=KA, name="s", **fields):
    return run(engine, key, prompt=prompt, max_tokens=max_tokens, session=name, **fields)


@pytest.mark.parametrize("script,limit,stop,output", [
    ([5, 6, 7], 3, [], [5, 6, 7]),
    ([5, 0], 9, [], [5]),
    ([0], 9, [], []),
    ([5, 7, 8], 9, [[7, 8]], [5]),
    ([5, 7, 8], 3, [[8, 9]], [5, 7, 8]),
    ([5, 7, 0], 9, [[7, 8]], [5, 7]),
], ids=range(6))
def test_history_after_stop_and_length(script, limit, stop, output):
    # "it becomes the request's prompt followed by the output of choice 0"
    engine = make(Backend({(1, 2): script}))
    turn(engine, [1, 2], limit, stop=stop)
    assert engine.session_history(KA, "s") == [1, 2] + output


def test_turns_use_history_as_prompt():
    engine = make(budget=1000)
    first = turn(engine, list(range(1, 10)))
    history = list(range(1, 10)) + first["tokens"]
    second = turn(engine, [20, 21], temperature=1, seed=3)
    whole = history + [20, 21]
    alone = run(make(), prompt=whole, temperature=1, seed=3)
    assert second["tokens"] == alone["tokens"]
    assert second["usage"]["prompt_tokens"] == len(whole)
    assert second["usage"]["cached_tokens"] == 8
    assert engine.session_history(KA, "s") == whole + second["tokens"]
    spent = sum(v["usage"]["prompt_tokens"] + v["usage"]["completion_tokens"]
                for v in (first, second))
    assert engine.usage(KA)["remaining"] == 1000 - spent
    assert engine.metrics(KA)["prompt_tokens"] == 9 + len(whole)


@pytest.mark.parametrize("budget,ok", [(18, True), (17, False)])
def test_reservation_covers_history(budget, ok):
    engine = make(Backend({(1, 2, 3): [5]}), budget=4 + budget)
    turn(engine, [1, 2, 3], 1)          # costs 4; history has 4 tokens
    if ok:
        sub(engine, prompt=[8] * 10, max_tokens=4, session="s")
        assert engine.usage(KA)["remaining"] == 0
    else:
        with pytest.raises(QuotaError):
            sub(engine, prompt=[8] * 10, max_tokens=4, session="s")
        assert engine.session_history(KA, "s") == [1, 2, 3, 5]
        sub(engine, prompt=[8], max_tokens=4, session="s")


@pytest.mark.parametrize("how", ["cancel-queued", "cancel-running", "error", "close"])
def test_history_unchanged_unless_it_ends_well(how):
    # "The history changes only when such a request finishes with "stop" or "length"";
    # "A session exists from the moment its first request is accepted ... whatever becomes of
    # its requests."
    backend = Backend({(1,): [5] * 20}, bad_forward={66})
    engine = make(backend)
    turn(engine, [1], 2)
    prompt = [66] if how == "error" else [9, 9]
    ids = [sub(engine, prompt=prompt, max_tokens=10, session=name) for name in ("s", "fresh")]
    if how in ("cancel-running", "close"):
        engine.step()
    if how.startswith("cancel"):
        for request_id in ids:
            engine.cancel(KA, request_id)
    elif how == "close":
        engine.close()
    drain(engine)
    assert engine.session_history(KA, "s") == [1, 5, 5]
    assert engine.session_history(KA, "fresh") == []
    engine.end_session(KA, "fresh")
    engine.end_session(KA, "s")


@pytest.mark.parametrize("stage", ["queued", "running"])
def test_busy(stage):
    # "A session is busy while it has a queued or running request."
    engine = make(Backend({(1,): [5] * 20}))
    request_id = sub(engine, prompt=[1], max_tokens=10, session="s")
    if stage == "running":
        engine.step()
    before = engine.usage(KA), engine.metrics(KA)
    with pytest.raises(RequestError):
        sub(engine, prompt=[2], session="s")
    with pytest.raises(RequestError):
        engine.end_session(KA, "s")
    assert (engine.usage(KA), engine.metrics(KA)) == before
    assert engine.session_history(KA, "s") == []
    sub(engine, prompt=[2], session="t", max_tokens=1)
    sub(engine, KB, prompt=[2], session="s", max_tokens=1)
    engine.cancel(KA, request_id)
    sub(engine, prompt=[2], session="s", max_tokens=1)


def test_cancel_frees_the_session_during_a_backend_call():
    backend = Backend({(1,): [5] * 20})
    engine = make(backend)
    first = sub(engine, prompt=[1], max_tokens=5, session="s")
    engine.step()
    backend.forward_gate = gate = Gate()
    thread, errors = in_thread(engine.step)
    assert gate.entered.wait(10)
    assert bounded(lambda: engine.cancel(KA, first)) is True
    second = bounded(lambda: sub(engine, prompt=[2, 2], max_tokens=1, session="s"))
    assert bounded(lambda: engine.session_history(KA, "s")) == []
    gate.open.set()
    thread.join(10)
    assert not thread.is_alive() and not errors
    drain(engine)
    view = engine.poll(KA, second)
    assert view["usage"]["prompt_tokens"] == 2
    assert engine.session_history(KA, "s") == [2, 2] + view["tokens"]


def test_end_session_during_a_backend_call_after_cancel():
    backend = Backend({(1,): [5] * 20})
    engine = make(backend)
    first = sub(engine, prompt=[1], max_tokens=1, session="s")
    backend.forward_gate = gate = Gate()
    thread, errors = in_thread(engine.step)
    assert gate.entered.wait(10)
    bounded(lambda: engine.cancel(KA, first))
    bounded(lambda: engine.end_session(KA, "s"))
    gate.open.set()
    thread.join(10)
    assert not thread.is_alive() and not errors
    with pytest.raises(NotFoundError):
        engine.session_history(KA, "s")


def test_limit_of_eight_and_end():
    # "it exists or the tenant has fewer than MAX_SESSIONS (8) sessions"
    engine = make()
    for i in range(8):
        turn(engine, [1], 1, name=f"s{i}")
    with pytest.raises(RequestError):
        sub(engine, session="s8")
    with pytest.raises(NotFoundError):
        engine.session_history(KA, "s8")
    turn(engine, [2], 1, name="s0")
    turn(engine, [2], 1, name="s8", key=KB)
    engine.end_session(KA, "s3")
    turn(engine, [2], 1, name="s8")
    with pytest.raises(RequestError):
        sub(engine, session="s3")
    for name in ("s3", "nothing"):
        with pytest.raises(NotFoundError):
            engine.session_history(KA, name)
        with pytest.raises(NotFoundError):
            engine.end_session(KA, name)


def test_ended_session_starts_empty():
    engine = make()
    turn(engine, [1, 2, 3])
    engine.end_session(KA, "s")
    view = turn(engine, [4])
    assert view["usage"]["prompt_tokens"] == 1
    assert engine.session_history(KA, "s") == [4] + view["tokens"]


def test_release_does_not_change_sessions():
    engine = make()
    turn(engine, [1, 2])
    history = engine.session_history(KA, "s")
    engine.release(KA, engine.list_requests(KA)[0])
    assert engine.session_history(KA, "s") == history
    history.append(99)
    assert engine.session_history(KA, "s") != history


def test_sessions_are_private():
    engine = make()
    turn(engine, [1, 2])
    with pytest.raises(NotFoundError):
        engine.session_history(KB, "s")
    with pytest.raises(NotFoundError):
        engine.end_session(KB, "s")
    view = turn(engine, [3], key=KB)
    assert view["usage"]["prompt_tokens"] == 1
    engine.end_session(KB, "s")
    assert engine.session_history(KA, "s")[:2] == [1, 2]


def test_whole_prompt_limit():
    # "the whole prompt has at most MAX_PROMPT_TOKENS tokens"
    engine = make(Backend({(1,) * 4000: [5]}))
    turn(engine, [1] * 4000, 1)
    before = engine.usage(KA), engine.metrics(KA)
    with pytest.raises(RequestError):
        sub(engine, prompt=[2] * 96, session="s")
    assert (engine.usage(KA), engine.metrics(KA)) == before
    view = turn(engine, [2] * 95, 1)
    assert view["usage"]["prompt_tokens"] == 4096
    assert len(engine.session_history(KA, "s")) == 4096 + len(view["tokens"])
    with pytest.raises(RequestError):
        sub(engine, prompt=[2], session="s")


@pytest.mark.parametrize("fields,error", [
    ({"max_tokens": 1000}, QuotaError), ({"adapter": "none"}, NotFoundError),
    ({"n": 2}, RequestError), ({"max_tokens": 0}, RequestError),
])
def test_rejected_first_request_creates_no_session(fields, error):
    engine = make(budget=100)
    for i in range(12):
        with pytest.raises(error):
            sub(engine, session=f"r{i}", **fields)
    with pytest.raises(NotFoundError):
        engine.session_history(KA, "r0")
    for i in range(8):
        turn(engine, [1], 1, name=f"ok{i}")


def test_check_order_with_sessions():
    # "key, closed, body, idempotency key, adapter exists, session (section 16), live
    # requests, budget"
    engine = make(Backend({(1,) * 4000: [5]}), budget=10 ** 4)
    turn(engine, [1] * 4000, 1, name="long")
    sub(engine, session="busy", max_tokens=1)
    for _ in range(30):
        sub(engine, max_tokens=1)
    with pytest.raises(NotFoundError):
        sub(engine, session="busy", adapter="none")
    with pytest.raises(RequestError):
        sub(engine, session="busy")          # busy before live requests
    with pytest.raises(RequestError):
        sub(engine, prompt=[2] * 200, session="long")   # length before live requests
    with pytest.raises(QueueFullError):
        sub(engine, session="other")
    with pytest.raises(NotFoundError):
        engine.session_history(KA, "other")
    with pytest.raises(RequestError):
        sub(engine, prompt=[2] * 96, max_tokens=1024, session="long")   # length before budget


@pytest.mark.parametrize("name", ["", "A", "a.b", "../x", "a" * 65, "a\n", None, 1, ["s"], {}],
                         ids=range(10))
def test_bad_session_names_in_calls(name):
    engine = make()
    for call in (engine.session_history, engine.end_session):
        # "A value that is not a session name is a RequestError in session_history,
        # end_session and as the session field."
        with pytest.raises(RequestError):
            call(KA, name)


def test_adapter_and_session_together():
    backend = Backend()
    engine = make(backend)
    engine.register_adapter(KA, "w", adapter(3))
    turn(engine, list(range(1, 10)), adapter="w")
    backend.calls.clear()
    assert turn(engine, [20])["usage"]["cached_tokens"] == 0     # other weights
    assert turn(engine, [21], adapter="w")["usage"]["cached_tokens"] == 8


@pytest.mark.parametrize("round_", range(8))
def test_concurrent_turns_of_one_session(round_, racy):
    engine = make()
    accepted = []

    def work(index):
        try:
            accepted.append(sub(engine, prompt=[index + 1], max_tokens=1, session="s"))
        except ServeError as exc:
            assert isinstance(exc, RequestError)

    together(8, work)
    assert len(accepted) == 1 and engine.metrics(KA)["submitted"] == 1
    drain(engine)
    assert len(engine.session_history(KA, "s")) in (1, 2)
