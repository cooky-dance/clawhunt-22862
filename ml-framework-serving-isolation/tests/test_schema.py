"""SERVING.md section 3 (request body): one violation per rejected case."""

import json

import pytest

from servelane import RequestError

from support import KA, drain, make

OK = {"prompt": [1, 2, 3], "max_tokens": 4}


def raw(**override):
    return json.dumps(dict(OK, **override)).encode()


def extra(text):
    return b'{"prompt":[1,2,3],"max_tokens":4,' + text + b"}"


BAD_FIELDS = {
    "prompt": [[], "123", 1, None, {}, [-1], [256], [True], [False], [1.0], ["1"], [None],
               [[1]], [1] * 4097, [1, 2, 10 ** 30]],
    "max_tokens": [0, -1, 1025, True, 1.0, 2.5, "3", None, [3], 10 ** 30],
    "temperature": [-0.1, -1, 2.0001, 3, "1", True, False, None, [1], 10 ** 400],
    "seed": [-1, 2 ** 32, 1.0, True, "1", None, [1]],
    "stop": [None, "a", 1, {}, [1], [[]], [[1]] * 5, [[1] * 17], [[256]], [[-1]], [[True]],
             [[1.0]], [["1"]], [None], ["ab"]],
    "top_k": [0, -1, 257, True, 1.0, "5", None],
    "logit_bias": [None, [], [[1, 2]], 1, "x", {"256": 1}, {"-1": 1}, {"01": 1}, {"+1": 1},
                   {" 1": 1}, {"1 ": 1}, {"1.0": 1}, {"1_0": 1}, {"a": 1}, {"": 1},
                   {"\u0661": 1}, {"1": 1001}, {"1": -1001}, {"1": 1.5}, {"1": 1.0},
                   {"1": True}, {"1": "1"}, {"1": None}, {str(i): 1 for i in range(33)}],
    "adapter": [None, 1, True, [], {}, ["a"], "", "A", "a.b", "../x", "a/b", "a" * 65, "a\n"],
    "user": [None, 1, True, [], {}, "x" * 65, "\u00e9" * 65],
    "n": [0, -1, 5, True, 1.0, "1", None, [1], 10 ** 30],
    "min_tokens": [-1, 5, 1025, True, 1.0, "1", None],
    "repetition_penalty": [-1, 1001, True, 1.5, 1.0, "1", None],
    "logprobs": [0, 1, "true", None, [], 1.0],
    "priority": [-1, 3, True, 1.0, "1", None],
    "key": ["", "x" * 65, "\u00e9" * 65, 1, True, None, [], ["k"], {}],
    "session": [None, 1, True, [], {}, ["s"], "", "A", "a.b", "../x", "a/b", "a" * 65, "a\n"],
}
REJECTED = {f"{field}-{i}": raw(**{field: value})
            for field, values in BAD_FIELDS.items() for i, value in enumerate(values)}
REJECTED.update({
    "no-prompt": b'{"max_tokens":4}',
    "no-max-tokens": b'{"prompt":[1]}',
    "empty-object": b"{}",
    "empty": b"",
    "not-json": b"hello",
    "truncated": b'{"prompt":[1],"max_tokens":4',
    "trailing": raw() + b"x",
    "two-documents": raw() + raw(),
    "array": b"[1,2]",
    "string": b'"prompt max_tokens"',
    "number": b"7",
    "null": b"null",
    "boolean": b"true",
    "unknown-field": raw(extra_field=1),
    "unknown-case": raw(Seed=1),
    "duplicate-key": extra(b'"max_tokens":4'),
    "duplicate-optional": extra(b'"seed":1,"seed":1'),
    "nan": extra(b'"temperature":NaN'),
    "infinity": extra(b'"temperature":Infinity'),
    "minus-infinity": extra(b'"temperature":-Infinity'),
    "overflowing-float": extra(b'"temperature":1e999'),
    "bad-utf8": extra(b'"user":"\xff"'),
    "utf16": raw().decode().encode("utf-16"),
    "utf32": raw().decode().encode("utf-32-le"),
    "too-long": raw() + b" " * (64 * 1024 + 1 - len(raw())),
    "deep-arrays": b"[" * 60000,
    "deep-prompt": b'{"max_tokens":1,"prompt":' + b"[" * 30000 + b"]" * 30000 + b"}",
    "deep-objects": b'{"a":' * 10000 + b"1" + b"}" * 10000,
    "session-with-two": raw(session="s", n=2),
    "min-over-max": raw(max_tokens=2, min_tokens=3),
    "long-integer": b'{"prompt":[1],"max_tokens":' + b"9" * 5000 + b"}",
    "long-token": b'{"max_tokens":1,"prompt":[' + b"1" * 20000 + b"]}",
    "long-seed": extra(b'"seed":' + b"7" * 30000),
    "long-bias-key": extra(b'"logit_bias":{"' + b"1" * 30000 + b'":1}'),
})

ACCEPTED_FIELDS = {
    "prompt": [[0], [255], [1] * 4096],
    "max_tokens": [1, 1024],
    "temperature": [0, 0.0, 1, 0.5, 2, 2.0, 1e-9],
    "seed": [0, 2 ** 32 - 1],
    "stop": [[], [[1]] * 4, [[0]], [[255] * 16], [[1, 2], [1]]],
    "top_k": [1, 256],
    "logit_bias": [{}, {"0": -1000}, {"255": 1000}, {"7": 0},
                   {str(i): 1 for i in range(32)}],
    "user": ["", "x" * 64, "\u00e9" * 64, "\U0001F600" * 64, "quote \" \\ \n \u0000"],
    "n": [1, 4],
    "min_tokens": [0, 4],
    "repetition_penalty": [0, 1000],
    "logprobs": [True, False],
    "priority": [0, 2],
    "key": ["k", "x" * 64, "\u00e9" * 64, "quote \" \\ \n \u0000"],
    "session": ["s", "a" * 64, "0-_"],
}
ACCEPTED = {f"{field}-{i}": raw(**{field: value})
            for field, values in ACCEPTED_FIELDS.items() for i, value in enumerate(values)}
ACCEPTED["session-with-one"] = raw(session="s", n=1)
ACCEPTED["exactly-64k"] = raw() + b" " * (64 * 1024 - len(raw()))
ACCEPTED["whitespace"] = b' \r\n\t{ "prompt" : [ 1 ] , "max_tokens" : 1 } \n'
ACCEPTED["exponent"] = extra(b'"temperature":1E0')


@pytest.mark.parametrize("data", REJECTED.values(), ids=REJECTED.keys())
def test_rejected(data):
    # "Invalid input raises the documented ServeError subclass"; "A call that raises
    # changes nothing."
    engine = make(budget=10_000)
    with pytest.raises(RequestError):
        engine.submit(KA, data)
    assert engine.usage(KA) == {"budget": 10_000, "remaining": 10_000}
    assert engine.metrics(KA)["submitted"] == 0
    assert engine.step() is False


@pytest.mark.parametrize("data", ACCEPTED.values(), ids=ACCEPTED.keys())
def test_accepted(data):
    engine = make()
    request_id = engine.submit(KA, data)
    drain(engine)
    assert engine.poll(KA, request_id)["status"] == "finished"
    assert engine.poll(KA, request_id)["finish_reason"] in ("stop", "length")


def test_lone_surrogate_user_never_crashes(tmp_path):
    # Either accepted or a RequestError, and a log never changes the outcome.
    engine = make(log_path=str(tmp_path / "log"))
    try:
        engine.submit(KA, extra(b'"user":"\\ud800"'))
    except RequestError:
        return
    drain(engine)
