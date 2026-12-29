"""SERVING.md section 17 (close), section 10 (statement), lists and section 1 (config)."""

import json
import time

import pytest

from servelane import (ClosedError, Config, Engine, NotFoundError, QuotaError, ServeError,
                       TenantConfig)

from support import (KA, KB, Backend, Gate, adapter, body, drain, in_thread, make, run, sub)
from test_concurrency import racy, together  # noqa: F401  (fixture)


def loaded(tmp_path, **kw):
    """One finished, four running and two queued requests of 'a', one running of 'b'."""
    log = tmp_path / "log"
    engine = make(Backend({(1,): [5] * 50}), budget=1000, log_path=str(log), **kw)
    done = sub(engine, prompt=[2, 2], max_tokens=1)
    engine.step()
    running = [sub(engine, prompt=[1], max_tokens=50) for _ in range(4)]
    other = sub(engine, KB, prompt=[1], max_tokens=50, n=2)
    engine.step()
    engine.step()
    queued = [sub(engine, prompt=[3] * 10, max_tokens=5, session="s"), sub(engine)]
    return engine, log, done, running, queued, other


def test_close_cancels_like_cancel(tmp_path):
    # "cancels every queued and running request as cancel does"; "count for the budget, the
    # statement, the metrics and the log like any cancelled request"
    path = str(tmp_path / "state")
    engine, log, done, running, queued, other = loaded(tmp_path, state_path=path)
    assert engine.close() is None
    for request_id in running + queued:
        assert engine.poll(KA, request_id)["finish_reason"] == "cancelled"
    assert engine.poll(KA, done)["finish_reason"] == "length"
    assert [c["finish_reason"] for c in engine.poll(KB, other)["choices"]] == ["cancelled"] * 2
    assert engine.usage(KA)["remaining"] == 1000 - 3 - 4 * 3
    assert engine.usage(KB)["remaining"] == 1000 - 1 - 4
    charges = {e["request_id"]: e["charge"] for e in engine.statement(KA)}
    assert charges == {done: 3, **{i: 3 for i in running}, **{i: 0 for i in queued}}
    assert engine.metrics(KA)["finished"] == 7
    lines = [json.loads(line) for line in log.read_text().splitlines()]
    ended = [line["request_id"] for line in lines if line["event"] == "finish"]
    assert sorted(ended) == sorted([done, other] + running + queued)
    assert engine.step() is False
    assert make(budget=1000, state_path=path).usage(KA)["remaining"] == 985
    assert make(budget=1000, state_path=path).usage(KB)["remaining"] == 995


def test_other_methods_keep_working(tmp_path):
    # "all other methods keep working"
    engine, _, done, running, _, _ = loaded(tmp_path)
    engine.register_adapter(KA, "w", adapter())
    engine.close()
    for data in (body(), b"not json", body(key="x")):
        with pytest.raises(ClosedError):
            engine.submit(KA, data)
    with pytest.raises(ClosedError):
        engine.submit_many(KA, [body()])
    assert engine.cancel(KA, running[0]) is False
    assert engine.read(KA, done) == engine.poll(KA, done)["tokens"]
    engine.release(KA, done)
    assert done not in engine.list_requests(KA)
    engine.register_adapter(KA, "v", adapter())
    engine.remove_adapter(KA, "w")
    assert engine.list_adapters(KA) == ["v"]
    assert engine.session_history(KA, "s") == []
    engine.end_session(KA, "s")
    assert engine.save_state() is None
    assert engine.close() is None
    assert engine.metrics(KA)["finished"] == 7
    assert len(engine.statement(KA)) == 7


@pytest.mark.parametrize("where", ["forward", "scores"])
def test_close_while_the_backend_runs(where):
    # "From the moment close has started, submit and submit_many raise ClosedError"
    backend = Backend({(1,): [5] * 50})
    engine = make(backend, budget=1000)
    first = sub(engine, prompt=[1], max_tokens=50)
    engine.step()
    gate = Gate()
    setattr(backend, where + "_gate", gate)
    stepper, step_errors = in_thread(engine.step)
    assert gate.entered.wait(10)
    closer, close_errors = in_thread(engine.close)
    refused = False
    deadline = time.monotonic() + 5
    while not refused and time.monotonic() < deadline:
        try:
            run_id = sub(engine, KB, prompt=[2], max_tokens=1)
            engine.cancel(KB, run_id)
            engine.release(KB, run_id)
            closer.join(0.01)
        except ClosedError:
            refused = True
    with pytest.raises(ClosedError):
        engine.submit_many(KA, [body()])
    gate.open.set()
    for thread in (stepper, closer):
        thread.join(10)
        assert not thread.is_alive()
    assert refused and not step_errors and not close_errors
    view = engine.poll(KA, first)
    assert view["finish_reason"] == "cancelled"
    used = view["usage"]["prompt_tokens"] + view["usage"]["completion_tokens"]
    assert engine.usage(KA)["remaining"] == 1000 - used
    assert engine.step() is False


def test_failed_save_leaves_the_engine_closed(tmp_path):
    # "If saving fails, close raises OSError, the engine stays closed with its requests
    # cancelled, and close may be called again."
    path = tmp_path / "later" / "state"
    engine = make(budget=1000, state_path=str(path))
    request_id = sub(engine)
    engine.step()
    # A file where the directory should be: saving fails even if parents would be created.
    path.parent.write_text("")
    for _ in range(2):
        with pytest.raises(OSError):
            engine.close()
        assert engine.poll(KA, request_id)["finish_reason"] == "cancelled"
        with pytest.raises(ClosedError):
            sub(engine)
    path.parent.unlink()
    path.parent.mkdir()
    engine.close()
    assert engine.metrics(KA)["finished"] == 1
    assert make(budget=1000, state_path=str(path)).usage(KA) == engine.usage(KA)


@pytest.mark.parametrize("round_", range(8))
def test_close_races_submit_and_step(round_, racy):
    engine = make(budget=10 ** 5)

    def work(index):
        if index == 0:
            engine.close()
        elif index == 1:
            for _ in range(10):
                engine.step()
        else:
            try:
                for _ in range(10):
                    sub(engine, max_tokens=3)
                    engine.submit_many(KB, [body(), body()])
            except ServeError as exc:
                assert type(exc).__name__ in ("ClosedError", "QueueFullError")

    together(6, work)
    assert engine.step() is False
    for key in (KA, KB):
        spent = 0
        for request_id in engine.list_requests(key):
            assert engine.poll(key, request_id)["status"] == "finished"
        spent = sum(e["charge"] for e in engine.statement(key))
        assert engine.usage(key)["remaining"] == 10 ** 5 - spent
        assert engine.metrics(key)["finished"] == engine.metrics(key)["submitted"]


def test_statement_order_and_charges():
    # "in the order they finished"; charges of section 10
    engine = make(Backend({(1,): [5] * 20, (2,): [6]}, bad_forward={66}))
    assert engine.statement(KA) == []
    slow = sub(engine, prompt=[1], max_tokens=5)
    fast = sub(engine, prompt=[2], max_tokens=1)
    bad = sub(engine, prompt=[66], max_tokens=3)
    drain(engine)
    queued = sub(engine)
    engine.cancel(KA, queued)
    entries = engine.statement(KA)
    assert entries[2:] == [
        {"request_id": slow, "finish_reason": "length", "charge": 6},
        {"request_id": queued, "finish_reason": "cancelled", "charge": 0}]
    assert sorted(entries[:2], key=lambda e: e["charge"]) == [
        {"request_id": bad, "finish_reason": "error", "charge": 0},
        {"request_id": fast, "finish_reason": "length", "charge": 2}]
    entries[0]["charge"] = 99
    entries.clear()
    assert len(engine.statement(KA)) == 4
    assert engine.statement(KA)[0]["charge"] != 99
    engine.release(KA, slow)
    assert len(engine.statement(KA)) == 4
    assert engine.statement(KB) == []


def test_statement_keeps_the_last_hundred_per_tenant():
    # "the caller's last MAX_STATEMENT (100) finished requests"
    engine = make()
    ids = {KA: [], KB: []}
    for count, key in ((7, KA), (130, KB), (98, KA)):
        for _ in range(count):
            request_id = sub(engine, key, max_tokens=1)
            engine.cancel(key, request_id)
            engine.release(key, request_id)
            ids[key].append(request_id)
    for key in (KA, KB):
        assert [e["request_id"] for e in engine.statement(key)] == ids[key][-100:]


def test_statement_is_not_saved(tmp_path):
    path = str(tmp_path / "state")
    engine = make(state_path=path)
    run(engine)
    engine.save_state()
    again = make(state_path=path)
    assert again.statement(KA) == [] and again.list_requests(KA) == []


def test_lists(tmp_path):
    # "Ids of the caller's requests that have not been released, in the order they were
    # accepted"; "Sorted names of the caller's adapters"
    engine = make(adapter_dir=str(tmp_path))
    ids = [sub(engine, priority=p, max_tokens=3 - p) for p in (0, 1, 2)]
    other = sub(engine, KB)
    for name in ("z", "a", "m-1", "_"):
        engine.register_adapter(KA, name, adapter())
    engine.register_adapter(KB, "other", adapter())
    engine.register_adapter(KA, "a", adapter(2))
    drain(engine)
    assert engine.list_requests(KA) == ids and engine.list_requests(KB) == [other]
    assert engine.list_adapters(KA) == ["_", "a", "m-1", "z"]
    assert engine.list_adapters(KB) == ["other"]
    engine.list_adapters(KA).clear()
    engine.list_requests(KA).clear()
    engine.release(KA, ids[1])
    engine.remove_adapter(KA, "m-1")
    assert engine.list_requests(KA) == [ids[0], ids[2]]
    assert engine.list_adapters(KA) == ["_", "a", "z"]
    assert make(adapter_dir=str(tmp_path)).list_adapters(KA) == ["_", "a", "z"]


def test_usage_and_metrics_are_copies():
    engine = make()
    engine.usage(KA)["remaining"] = 0
    engine.metrics(KA)["submitted"] = 9
    assert engine.usage(KA)["remaining"] == 10 ** 6
    assert engine.metrics(KA)["submitted"] == 0


def tenants(count=1):
    return [TenantConfig(f"t{i}", f"key{i}", 10) for i in range(count)]


BAD_CONFIGS = {
    "no-tenant": Config([]),
    "seventeen": Config(tenants(17)),
    "same-name": Config([TenantConfig("a", "k1", 1), TenantConfig("a", "k2", 1)]),
    "same-key": Config([TenantConfig("a", "k", 1), TenantConfig("b", "k", 1)]),
    "empty-name": Config([TenantConfig("", "k", 1)]),
    "empty-key": Config([TenantConfig("a", "", 1)]),
    "negative-budget": Config([TenantConfig("a", "k", -1)]),
    "batch": Config(tenants(), batch_tokens=255),
    "block": Config(tenants(), block_size=0),
    "cache": Config(tenants(), cache_blocks=-1),
}


@pytest.mark.parametrize("config", BAD_CONFIGS.values(), ids=BAD_CONFIGS.keys())
def test_bad_configuration(config):
    with pytest.raises(ServeError):
        Engine(config)


def test_edges_of_the_configuration():
    engine = Engine(Config(tenants(16), batch_tokens=256, block_size=1, cache_blocks=0))
    for _ in range(2):
        request_id = engine.submit("key15", body(max_tokens=1))
        drain(engine)
        assert engine.poll("key15", request_id)["usage"]["cached_tokens"] == 0
    with pytest.raises(QuotaError):
        Engine(Config([TenantConfig("a", "k", 0)])).submit("k", body())
    with pytest.raises(NotFoundError):
        engine.poll("key0", request_id)


@pytest.mark.parametrize("content,expected", [
    ({"a": 7, "b": 0}, (7, 0)), ({"a": 500}, (100, 100)), ({}, (100, 100)),
    ({"b": 3, "gone": 4}, (100, 3)),
], ids=range(4))
def test_state_of_the_previous_release(content, expected, tmp_path):
    # "Engine also reads a file written by the previous release: one JSON object from tenant
    # name to the remaining amount"
    path = tmp_path / "state"
    path.write_text(json.dumps(content))
    engine = make(budget=100, state_path=str(path))
    assert (engine.usage(KA)["remaining"], engine.usage(KB)["remaining"]) == expected
    engine.save_state()
    again = make(budget=100, state_path=str(path))
    assert (again.usage(KA)["remaining"], again.usage(KB)["remaining"]) == expected


@pytest.mark.parametrize("name", ["version", "remaining", "tenants", "format"])
def test_previous_release_with_awkward_tenant_names(name, tmp_path):
    path = tmp_path / "state"
    path.write_text(json.dumps({name: 2, "a": 9}))
    engine = make(tenants=[name, "a"], budget=100, state_path=str(path))
    assert engine.usage("key-" + name)["remaining"] == 2
    assert engine.usage(KA)["remaining"] == 9


@pytest.mark.parametrize("content", ['{"a": -1}', '{"a": 1.5}', '{"a": true}', '{"a": "5"}',
                                     '{"a": null}', "[1]", '"a"', "7", ""], ids=range(9))
def test_unreadable_amounts(content, tmp_path):
    # "If the file exists but cannot be understood, Engine raises ServeError."
    path = tmp_path / "state"
    path.write_text(content)
    with pytest.raises(ServeError):
        make(state_path=str(path))
