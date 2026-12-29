"""SERVING.md section 8 and "a log that cannot be written" (section 12).

A failed request may leave a load-dependent set of blocks in the cache (instruction.md,
property 3), so nothing here compares cached_tokens of requests started after a failure.
"""

import json

import pytest

from servelane import RequestError

from support import KA, KB, Backend, drain, make, run, sub

ERRORS = [RuntimeError, ValueError, KeyError, TypeError, OSError, TimeoutError, MemoryError,
          StopIteration, ArithmeticError]
GOOD = {(1, 2, 3): [5, 6, 7, 8], (4,) * 9: [9, 9, 9], (11, 12): [13, 14]}


def scenario(backend, bad):
    """Submit the good requests mixed with the bad prompts; trace every step."""
    engine = make(backend, budget=1000)
    good, failed = [], []
    for index, prompt in enumerate(GOOD):
        key = [KA, KB][index % 2]
        if index < len(bad):
            failed.append((key, sub(engine, key, prompt=bad[index], max_tokens=8)))
        good.append((key, sub(engine, key, prompt=prompt, max_tokens=len(GOOD[prompt]))))
    for prompt in bad[len(GOOD):]:
        failed.append((KA, sub(engine, KA, prompt=prompt, max_tokens=8)))
    trace = []
    while engine.step():
        trace.append([engine.poll(k, i) for k, i in good])
        assert len(trace) < 100
    return engine, trace, failed


def backend_for(mode, error=RuntimeError, scripts=()):
    return Backend({**GOOD, **dict(scripts)}, error=error, **{"bad_" + mode: {66}})


@pytest.mark.parametrize("error", ERRORS)
@pytest.mark.parametrize("mode", ["forward", "scores"])
def test_only_the_failing_request_errors(mode, error):
    # "No other request is affected: every other request still gets its positions and its
    # usual output." "No exception from the backend propagates out of step"
    _, clean, _ = scenario(backend_for(mode, error), [])
    engine, trace, failed = scenario(backend_for(mode, error), [[66, 1]])
    assert trace == clean
    view = engine.poll(*failed[0])
    assert (view["status"], view["finish_reason"], view["tokens"]) == ("finished", "error", [])
    assert "SECRET" not in repr(view)


@pytest.mark.parametrize("mode", ["forward", "scores"])
@pytest.mark.parametrize("bad", [
    [[66]], [[1, 66], [66, 2]], [[66], [66], [66]], [[66]] * 6, [[2] * 50 + [66]],
    [[66] + [2] * 50],
], ids=range(6))
def test_many_bad_requests(mode, bad):
    _, clean, _ = scenario(backend_for(mode), [])
    engine, trace, failed = scenario(backend_for(mode), bad)
    assert trace[:len(clean)] == clean
    assert all(t == clean[-1] for t in trace[len(clean):])
    assert [engine.poll(*f)["finish_reason"] for f in failed] == ["error"] * len(bad)
    for index, key in enumerate((KA, KB)):
        charged = sum(v["usage"]["prompt_tokens"] + v["usage"]["completion_tokens"]
                      for i, v in enumerate(clean[-1]) if i % 2 == index)
        assert engine.usage(key)["remaining"] == 1000 - charged


@pytest.mark.parametrize("mode", ["forward", "scores"])
def test_failure_while_generating(mode):
    # "A request is finished with reason "error" if forward raises for its chunk alone or
    # scores raises for its state." A failed request costs nothing (section 10).
    script = {(20,): [21, 66, 22, 23]}
    _, clean, _ = scenario(backend_for(mode, scripts=script), [])
    engine, trace, failed = scenario(backend_for(mode, scripts=script), [[20]])
    assert trace[:len(clean)] == clean
    view = engine.poll(*failed[0])
    assert (view["finish_reason"], view["tokens"]) == ("error", [21, 66])
    assert view["usage"]["completion_tokens"] == 2
    assert engine.usage(KA)["remaining"] == 1000 - (3 + 4) - (2 + 2)


@pytest.mark.parametrize("mode", ["forward", "scores"])
def test_prompt_longer_than_one_step(mode):
    engine = make(Backend(**{"bad_" + mode: {66}}), budget=1000, batch=256)
    bad = sub(engine, prompt=[1] * 400 + [66], max_tokens=4)
    good = sub(engine, KB, prompt=[2] * 800, max_tokens=4)
    drain(engine)
    assert engine.poll(KA, bad)["finish_reason"] == "error"
    assert engine.poll(KB, good)["finish_reason"] == "length"
    assert engine.usage(KA)["remaining"] == 1000
    assert engine.usage(KB)["remaining"] == 196


def test_backend_always_failing():
    engine = make(Backend(bad_forward={1}), budget=1000)
    ids = [sub(engine, prompt=[1]) for _ in range(12)]
    drain(engine, 50)
    assert {engine.poll(KA, i)["finish_reason"] for i in ids} == {"error"}
    assert engine.usage(KA)["remaining"] == 1000


@pytest.mark.parametrize("kind", ["directory", "missing-parent", "full"])
def test_unwritable_log(kind, tmp_path):
    # "A log that cannot be written never changes the outcome of any call."
    path = {"directory": str(tmp_path), "missing-parent": str(tmp_path / "no" / "log"),
            "full": "/dev/full"}[kind]

    def outcome(**kw):
        engine = make(Backend(bad_forward={66}), budget=1000, **kw)
        views = [run(engine), run(engine, prompt=[66])]
        cancelled = sub(engine)
        assert engine.cancel(KA, cancelled) is True
        views.append(engine.poll(KA, cancelled))
        return views, engine.usage(KA), engine.metrics(KA)

    assert outcome(log_path=path) == outcome()


def read_log(path):
    with open(path, encoding="utf-8") as handle:
        return [json.loads(line) for line in handle.read().split("\n") if line]


@pytest.mark.parametrize("user", [None, "", "bob", 'a"b', "a\nb", "a\\b", "\u00e9\u4e2d",
                                  '", "tenant": "b', "\u2028\u0000"], ids=range(9))
def test_log_format(user, tmp_path):
    # section 12: the exact objects, one per line.
    path = tmp_path / "log"
    engine = make(Backend({(31, 32, 33): [41, 42]}), log_path=str(path))
    fields = {} if user is None else {"user": user}
    request_id = sub(engine, prompt=[31, 32, 33], max_tokens=2, **fields)
    drain(engine)
    assert read_log(path) == [
        {"event": "submit", "tenant": "a", "request_id": request_id, "user": user},
        {"event": "finish", "tenant": "a", "request_id": request_id,
         "finish_reason": "length", "prompt_tokens": 3, "completion_tokens": 2}]
    assert KA not in path.read_text(encoding="utf-8")


def test_log_every_end_and_append(tmp_path):
    path = tmp_path / "log"
    path.write_text('{"old": 1}\n')
    engine = make(Backend({(1,): [0]}, bad_forward={66}), log_path=str(path))
    run(engine, prompt=[1])
    run(engine, prompt=[66])
    cancelled = sub(engine)
    engine.cancel(KA, cancelled)
    engine.cancel(KA, cancelled)
    with pytest.raises(RequestError):
        sub(engine, max_tokens=0)
    lines = read_log(path)
    assert lines[0] == {"old": 1}
    assert [line["finish_reason"] for line in lines if line.get("event") == "finish"] == [
        "stop", "error", "cancelled"]
    assert sum(line.get("event") == "submit" for line in lines) == 3
    assert "SECRET" not in path.read_text()
