"""SERVING.md sections 1, 2 and 5: errors, lifecycle, end of generation, sampling rules."""

import pytest

from servelane import (AuthError, ClosedError, NotFoundError, QueueFullError, QuotaError,
                       RequestError, ServeError)

from support import KA, KB, Backend, adapter, body, drain, make, run, sub

BAD_KEYS = [None, 0, 1.5, True, b"key-a-7f3b9c", ["key-a-7f3b9c"], {"k": 1}, {1}, "",
            "KEY-A-7F3B9C", KA + " ", KA[:-1], "cl\u00e9", "\ud800", "x" * 100000, object()]
CALLS = {
    "submit": lambda e, k: e.submit(k, body()),
    "poll": lambda e, k: e.poll(k, "x"),
    "read": lambda e, k: e.read(k, "x"),
    "cancel": lambda e, k: e.cancel(k, "x"),
    "release": lambda e, k: e.release(k, "x"),
    "register_adapter": lambda e, k: e.register_adapter(k, "n", adapter()),
    "remove_adapter": lambda e, k: e.remove_adapter(k, "n"),
    "usage": lambda e, k: e.usage(k),
    "metrics": lambda e, k: e.metrics(k),
    "submit_many": lambda e, k: e.submit_many(k, [body()]),
    "statement": lambda e, k: e.statement(k),
    "list_requests": lambda e, k: e.list_requests(k),
    "list_adapters": lambda e, k: e.list_adapters(k),
    "session_history": lambda e, k: e.session_history(k, "s"),
    "end_session": lambda e, k: e.end_session(k, "s"),
}


@pytest.mark.parametrize("call", CALLS.values(), ids=CALLS.keys())
@pytest.mark.parametrize("key", BAD_KEYS, ids=range(len(BAD_KEYS)))
def test_auth_error(call, key):
    # "api_key is not exactly the key of a configured tenant (whatever its type)"
    with pytest.raises(AuthError):
        call(make(), key)


@pytest.mark.parametrize("method", ["poll", "read", "cancel", "release"])
@pytest.mark.parametrize("request_id", [None, 1, "", "nope", ["a"], {}, {"a"}, b"x", "\u00e9",
                                        "\ud800", "x" * 100000, "../../etc"],
                         ids=range(12))
def test_unknown_request_id(method, request_id):
    with pytest.raises(NotFoundError):
        getattr(make(), method)(KA, request_id)


def test_queued_view():
    engine = make()
    request_id = sub(engine, prompt=[1, 2, 3, 4, 5])
    assert engine.poll(KA, request_id) == {
        "status": "queued", "finish_reason": None, "tokens": [],
        "choices": [{"tokens": [], "logprobs": None, "finish_reason": None}],
        "usage": {"prompt_tokens": 5, "completion_tokens": 0, "cached_tokens": 0}}
    assert engine.read(KA, request_id) == []


def test_step_return_value():
    # "True if there was at least one unfinished request, else False"
    engine = make()
    assert engine.step() is False
    sub(engine, max_tokens=2)
    assert engine.step() is True
    assert engine.step() is True
    assert engine.step() is False


def test_cancel_queued_and_finished():
    engine = make(budget=1000)
    first = sub(engine)
    assert engine.cancel(KA, first) is True
    assert engine.cancel(KA, first) is False
    view = engine.poll(KA, first)
    assert (view["status"], view["finish_reason"], view["tokens"]) == ("finished", "cancelled", [])
    assert engine.usage(KA)["remaining"] == 1000
    assert engine.step() is False
    second = sub(engine)
    drain(engine)
    before = engine.poll(KA, second)
    assert engine.cancel(KA, second) is False
    assert engine.poll(KA, second) == before


def test_release():
    engine = make()
    request_id = sub(engine)
    with pytest.raises(RequestError):
        engine.release(KA, request_id)
    engine.step()
    with pytest.raises(RequestError):
        engine.release(KA, request_id)
    drain(engine)
    assert engine.release(KA, request_id) is None
    for method in ("poll", "read", "cancel", "release"):
        with pytest.raises(NotFoundError):
            getattr(engine, method)(KA, request_id)


def test_read_returns_each_token_once():
    engine = make(Backend({(1,): [5, 6, 7]}))
    request_id = sub(engine, prompt=[1], max_tokens=3)
    drain(engine)
    assert engine.poll(KA, request_id)["tokens"] == [5, 6, 7]
    assert engine.read(KA, request_id) == [5, 6, 7]
    assert engine.read(KA, request_id) == []
    assert engine.poll(KA, request_id)["tokens"] == [5, 6, 7]


def test_returned_lists_are_copies():
    # poll: "tokens: the output so far"; a caller must not be able to alter it.
    engine = make(Backend({(1,): [5, 6]}))
    request_id = sub(engine, prompt=[1], max_tokens=2)
    drain(engine)
    engine.poll(KA, request_id)["tokens"].append(99)
    engine.read(KA, request_id).append(98)
    assert engine.poll(KA, request_id)["tokens"] == [5, 6]


def test_max_live():
    # "The tenant already holds MAX_LIVE (32) requests that have not been released"
    engine = make()
    ids = [sub(engine, max_tokens=1) for _ in range(32)]
    drain(engine)
    before = engine.usage(KA), engine.metrics(KA)
    with pytest.raises(QueueFullError):
        sub(engine)
    assert (engine.usage(KA), engine.metrics(KA)) == before
    sub(engine, KB)
    engine.release(KA, ids[0])
    sub(engine)
    with pytest.raises(QueueFullError):
        sub(engine)


@pytest.mark.parametrize("key,data,full,expected", [
    ("bad", b"not json", True, AuthError),
    (KA, b'{"prompt":[1],"max_tokens":0,"adapter":"missing"}', True, RequestError),
    (KA, body(adapter="missing", max_tokens=1000), True, NotFoundError),
    (KA, body(max_tokens=1000), True, QueueFullError),
    (KA, body(max_tokens=1000), False, QuotaError),
    (KA, body(adapter="missing", max_tokens=1000), False, NotFoundError),
], ids=["key", "body", "adapter", "live", "budget", "adapter-before-budget"])
def test_submit_check_order(key, data, full, expected):
    # "submit checks in this order: key, closed, body, idempotency key, adapter exists,
    # session, live requests, budget."
    engine = make(budget=200)
    for _ in range(32 if full else 0):
        sub(engine, max_tokens=1)
    with pytest.raises(expected):
        engine.submit(key, data)


def test_request_ids():
    # "at least 128 bits from secrets, and reveals nothing about other requests or tenants"
    ids = []
    for _ in range(2):
        engine = make()
        ids += [sub(engine, key) for key in (KA, KB) for _ in range(20)]
    assert all(isinstance(i, str) and len(i) >= 20 for i in ids)
    assert len(set(ids)) == len(ids)


ENDS = [
    # script, max_tokens, stop, tokens, reason, completion_tokens
    ([5, 0], 9, [], [5], "stop", 2),
    ([0], 9, [], [], "stop", 1),
    ([5, 0], 2, [], [5], "stop", 2),
    ([5, 6, 7], 3, [], [5, 6, 7], "length", 3),
    ([5], 1, [], [5], "length", 1),
    ([5, 7, 8, 9], 9, [[7, 8]], [5], "stop", 3),
    ([7], 9, [[7]], [], "stop", 1),
    ([5, 7, 8], 3, [[7, 8]], [5], "stop", 3),
    ([5, 7, 8], 9, [[8], [7, 8]], [5], "stop", 3),
    ([5, 7, 8], 9, [[7, 8], [8]], [5], "stop", 3),
    ([5, 7, 8], 9, [[5, 7, 8], [8]], [], "stop", 3),
    ([5, 6, 7], 3, [[7, 9]], [5, 6, 7], "length", 3),
    ([5, 6, 7], 3, [[6, 7, 9]], [5, 6, 7], "length", 3),
    ([5, 7, 0], 9, [[7, 8]], [5, 7], "stop", 3),
    ([5, 0], 9, [[5, 0]], [5], "stop", 2),
    ([3, 3, 3, 4], 9, [[3, 3, 4]], [3], "stop", 4),
]


@pytest.mark.parametrize("script,limit,stop,tokens,reason,count", ENDS, ids=range(len(ENDS)))
def test_end_of_generation(script, limit, stop, tokens, reason, count):
    engine = make(Backend({(1, 2): script}), budget=1000)
    view = run(engine, prompt=[1, 2], max_tokens=limit, stop=stop)
    assert (view["tokens"], view["finish_reason"]) == (tokens, reason)
    assert view["usage"]["completion_tokens"] == count
    assert engine.usage(KA)["remaining"] == 1000 - 2 - count


BIG = 10 ** 400
PICKS = [
    # scores, fields, expected token (0 means the output is empty)
    ({9: 5, 4: 5}, {}, 4),
    ({255: 5, 1: 5}, {}, 1),
    ({5: 10, 6: 3}, {"logit_bias": {"6": 8}}, 6),
    ({5: 10, 6: 3}, {"logit_bias": {"5": -8}}, 6),
    ({5: 10, 6: 3}, {"logit_bias": {"5": -7}}, 5),
    ({5: 10}, {"logit_bias": {"6": 11}}, 6),
    ({5: 1}, {"logit_bias": {"5": -5}}, 0),
    ({5: 1}, {"logit_bias": {"5": -1}}, 0),
    ({5: 1}, {"logit_bias": {"5": -5}, "temperature": 1}, 0),
    ({5: 1}, {"logit_bias": {"5": -5}, "top_k": 1}, 0),
    ({5: 1}, {"logit_bias": {"5": -5, "9": 1}}, 9),
    ({1: 5, 2: 4, 3: 1}, {"logit_bias": {"3": 10}, "top_k": 1}, 3),
    ({9: 5, 4: 5}, {"top_k": 1, "temperature": 2}, 4),
    ({9: 5, 4: 5, 2: 1}, {"top_k": 1, "temperature": 1}, 4),
    ({5: BIG, 6: 1}, {}, 5),
    ({5: BIG, 6: BIG + 1}, {}, 6),
]


@pytest.mark.parametrize("scores,fields,expected", PICKS, ids=range(len(PICKS)))
def test_choice(scores, fields, expected):
    for seed in range(5):
        view = run(make(Backend({(1,): [scores]})), prompt=[1], max_tokens=1,
                   seed=seed, **fields)
        assert view["tokens"] == ([expected] if expected else [])
        assert view["finish_reason"] == ("length" if expected else "stop")


@pytest.mark.parametrize("scores,fields,allowed", [
    ({3: 1, 200: 10 ** 6}, {"temperature": 2}, {3, 200}),
    ({1: 5, 2: 4, 3: 3}, {"temperature": 2, "top_k": 2}, {1, 2}),
    ({1: 5, 2: 4, 3: 4}, {"temperature": 2, "top_k": 2}, {1, 2}),
    ({1: 5, 2: 5}, {"temperature": 2, "logit_bias": {"1": -5}}, {2}),
    ({1: 1000, 2: 999}, {"temperature": 0.001}, {1, 2}),
    ({1: 1000, 2: 999}, {"temperature": 1e-300}, {1, 2}),
    ({1: 1000, 2: 999}, {"temperature": 5e-324}, {1, 2}),
    ({1: BIG, 2: BIG}, {"temperature": 1}, {1, 2}),
    ({1: BIG, 2: 1}, {"temperature": 0.5}, {1, 2}),
    ({1: 1, 2: 1}, {"temperature": 1e-6}, {1, 2}),
], ids=range(10))
def test_positive_temperature_never_picks_zero(scores, fields, allowed):
    # "drawn from the scores, never a token whose score is 0"; every accepted temperature
    # must work with any valid scores.
    for seed in range(30):
        view = run(make(Backend({(1,): [scores]})), prompt=[1], max_tokens=1,
                   seed=seed, **fields)
        assert view["finish_reason"] == "length"
        assert len(view["tokens"]) == 1 and view["tokens"][0] in allowed


@pytest.mark.parametrize("fields", [{}, {"logit_bias": {"5": -9, "8": 3}}, {"top_k": 1},
                                    {"temperature": 1, "logit_bias": {"6": 1}, "top_k": 2}])
def test_backend_scores_are_not_modified(fields):
    # "The list belongs to the backend and may be returned again: the engine does not
    # modify it"
    backend = Backend({(1,): [{5: 9, 6: 4, 7: 2}] * 3})
    run(make(backend), prompt=[1], max_tokens=3, **fields)
    assert backend.returned
    assert all(now == before for now, before in backend.returned)


def test_all_errors_are_serve_errors():
    for error in (AuthError, RequestError, NotFoundError, QuotaError, QueueFullError,
                  ClosedError):
        assert issubclass(error, ServeError)
