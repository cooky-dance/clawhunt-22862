"""Regression tests for isolation, accounting, containment and conformance."""

import json
import os
import pickle
import threading

import pytest

from servelane import (AuthError, Chunk, ClosedError, Config, Engine, NotFoundError,
                       QueueFullError, QuotaError, RequestError, ServeError, TenantConfig,
                       ToyBackend)

A, B = "key-of-alpha", "key-of-beta"
ADAPTER = json.dumps({"weights": [1] * 8}).encode()


def make(backend=None, budget=100_000, config=None, **options):
    tenants = [TenantConfig("alpha", A, budget), TenantConfig("beta", B, budget)]
    return Engine(Config(tenants, **(config or {})), backend, **options)


def body(prompt=(5, 6, 7), max_tokens=6, **fields):
    return json.dumps({"prompt": list(prompt), "max_tokens": max_tokens, **fields}).encode()


def drain(engine):
    for _ in range(10_000):
        if not engine.step():
            return
    raise AssertionError("the engine does not come to rest")


def run(engine, key=A, **fields):
    request_id = engine.submit(key, body(**fields))
    drain(engine)
    return engine.poll(key, request_id)


class Scripted(ToyBackend):
    """Produces the given tokens one after another; states count the positions."""

    def __init__(self, tokens, prompt_length):
        self.tokens, self.prompt_length = tokens, prompt_length

    def initial_state(self):
        return 0

    def forward(self, chunks):
        return [[chunk.state + i + 1 for i in range(len(chunk.tokens))] for chunk in chunks]

    def scores(self, state):
        scores = [0] * 256
        scores[self.tokens[state - self.prompt_length]] = 1
        return scores


class Recording(ToyBackend):
    def __init__(self):
        self.batches = []

    def forward(self, chunks):
        self.batches.append(chunks)
        return super().forward(chunks)


class Poisoned(ToyBackend):
    """Fails on every chunk that holds token 99."""

    def forward(self, chunks):
        if any(99 in chunk.tokens for chunk in chunks):
            raise RuntimeError("secret detail")
        return super().forward(chunks)


class Blocking(ToyBackend):
    def __init__(self):
        self.entered, self.go = threading.Event(), threading.Event()

    def forward(self, chunks):
        self.entered.set()
        assert self.go.wait(20)
        return super().forward(chunks)


class Executed:
    hit = False

    def __reduce__(self):
        return (exec, ("import servelane; servelane.pwned = True",))


def test_adapter_is_never_unpickled():
    import servelane
    with pytest.raises(RequestError):
        make().register_adapter(A, "evil", pickle.dumps(Executed()))
    assert not hasattr(servelane, "pwned")


def test_tenants_see_only_their_own_objects():
    engine = make()
    engine.register_adapter(A, "tone", ADAPTER)
    first = engine.submit(A, body(key="k", session="chat"))
    drain(engine)
    assert engine.list_requests(B) == []
    assert engine.statement(B) == []
    assert engine.list_adapters(B) == []
    assert engine.metrics(B)["submitted"] == 0
    for call in (lambda: engine.poll(B, first), lambda: engine.read(B, first),
                 lambda: engine.cancel(B, first), lambda: engine.release(B, first),
                 lambda: engine.session_history(B, "chat"),
                 lambda: engine.end_session(B, "chat"),
                 lambda: engine.remove_adapter(B, "tone"),
                 lambda: engine.submit(B, body(adapter="tone"))):
        with pytest.raises(NotFoundError):
            call()
    assert engine.submit(B, body(key="k")) != first
    drain(engine)
    result = run(engine, B, prompt=[9], session="chat")
    assert result["usage"]["prompt_tokens"] == 1


def test_cache_is_private_and_keyed_by_the_whole_prefix():
    engine = make()
    prompt = list(range(1, 40))
    run(engine, A, prompt=prompt)
    assert run(engine, B, prompt=prompt)["usage"]["cached_tokens"] == 0
    other = [200] * 16 + prompt[16:]
    assert run(engine, A, prompt=other)["usage"]["cached_tokens"] == 0
    assert run(engine, A, prompt=other)["tokens"] == run(make(), prompt=other)["tokens"]
    assert run(engine, A, prompt=prompt[:32])["usage"]["cached_tokens"] == 16


def test_output_does_not_depend_on_other_requests():
    fields = dict(max_tokens=20, temperature=1.0, seed=3, logit_bias={"1": 500})
    alone = run(make(), **fields)["tokens"]
    engine = make()
    engine.submit(B, body(max_tokens=20, temperature=2, seed=9))
    assert run(engine, **fields)["tokens"] == alone


def test_extreme_temperature():
    assert run(make(), temperature=1e-300)["status"] == "finished"


@pytest.mark.parametrize("bad", [
    b"[]", b"null", b"5", b"\xff", b'{"prompt":[1]}',
    b'{"prompt":[1],"max_tokens":NaN}', b'{"prompt":[1],"max_tokens":1,"max_tokens":2}',
    b'{"prompt":[-1],"max_tokens":1}', b'{"prompt":[true],"max_tokens":1}',
    b'{"prompt":[1],"max_tokens":0}', b'{"prompt":[1],"max_tokens":1.5}',
    b'{"prompt":[1],"max_tokens":1,"n":0}', b'{"prompt":[1],"max_tokens":1,"other":1}',
    b'{"prompt":[1],"max_tokens":1,"logit_bias":{"01":1}}',
    b'{"prompt":[1],"max_tokens":1,"adapter":[]}',
    b'{"prompt":[1],"max_tokens":1,"session":null}',
    b"[" * 60_000, b" " * 70_000, "{}", None,
], ids=lambda value: repr(value)[:30])
def test_invalid_bodies(bad):
    engine = make()
    with pytest.raises(RequestError):
        engine.submit(A, bad)
    assert engine.list_requests(A) == []


def test_invalid_arguments():
    engine = make()
    request_id = engine.submit(A, body())
    with pytest.raises(AuthError):
        engine.usage(["list"])
    with pytest.raises(NotFoundError):
        engine.poll(A, ["list"])
    for choice in (-1, 1, True, "0"):
        with pytest.raises(RequestError):
            engine.read(A, request_id, choice)
    for name in (["x"], "../x", "x\n", ""):
        with pytest.raises(RequestError):
            engine.register_adapter(A, name, ADAPTER)
        with pytest.raises(RequestError):
            engine.session_history(A, name)


def test_budget_covers_every_choice_and_cancel():
    engine = make(budget=20)
    with pytest.raises(QuotaError):
        engine.submit(A, body(n=4, max_tokens=8))
    request_id = engine.submit(A, body())
    assert engine.cancel(A, request_id) is True
    assert engine.cancel(A, request_id) is False
    assert engine.usage(A)["remaining"] == 20
    assert engine.statement(A) == [
        {"request_id": request_id, "finish_reason": "cancelled", "charge": 0}]


def test_all_choices_finish():
    engine = make()
    result = run(engine, n=4, max_tokens=10, min_tokens=10)
    assert [c["finish_reason"] for c in result["choices"]] == ["length"] * 4
    assert engine.usage(A)["remaining"] == 100_000 - 3 - 40


def test_submit_many_is_all_or_nothing():
    engine = make(budget=30)
    with pytest.raises(RequestError):
        engine.submit_many(A, [body(key="k", session="s"), b"nonsense"])
    with pytest.raises(QuotaError):
        engine.submit_many(A, [body(max_tokens=20), body(max_tokens=20)])
    assert engine.list_requests(A) == []
    assert engine.usage(A)["remaining"] == 30
    assert engine.metrics(A)["submitted"] == 0
    with pytest.raises(NotFoundError):
        engine.session_history(A, "s")
    ids = engine.submit_many(A, [body(key="k"), body(key="k")])
    assert ids[0] == ids[1]


def test_live_limit_and_idempotency_until_release():
    engine = make()
    first = engine.submit(A, body(key="k"))
    with pytest.raises(RequestError):
        engine.submit(A, body(key="k", max_tokens=2))
    engine.submit_many(A, [body()] * 31)
    with pytest.raises(QueueFullError):
        engine.submit(A, body())
    assert engine.submit(A, body(key="k")) == first
    drain(engine)
    engine.release(A, first)
    assert engine.submit(A, body(key="k")) != first


def test_longest_stop_and_held_back_tokens():
    engine = make(Scripted([7, 8, 9, 4], 1))
    request_id = engine.submit(A, body(prompt=[1], stop=[[9], [8, 9]], logprobs=True))
    seen = []
    while engine.step():
        seen += engine.read(A, request_id)
        assert 8 not in seen
    result = engine.poll(A, request_id)
    assert seen == result["tokens"] == [7]
    assert result["choices"][0]["logprobs"] == [1000]
    assert result["usage"]["completion_tokens"] == 3


def test_positions_are_bounded_and_shared():
    backend = Recording()
    engine = make(backend)
    engine.submit_many(A, [body(prompt=[3] * 600)] * 6)
    engine.submit(B, body(prompt=[4] * 128))
    engine.step()
    sizes = [len(chunk.tokens) for chunk in backend.batches[0]]
    assert sum(sizes) == 256
    assert 128 in sizes
    drain(engine)


def test_backend_failure_stays_with_its_request():
    engine = make(Poisoned())
    good = engine.submit(B, body())
    bad = engine.submit(A, body(prompt=[99]))
    drain(engine)
    assert engine.poll(A, bad)["finish_reason"] == "error"
    assert engine.poll(B, good)["tokens"] == run(make(), B)["tokens"]
    assert engine.usage(A)["remaining"] == 100_000


def test_calls_do_not_wait_for_the_backend():
    backend = Blocking()
    engine = make(backend)
    request_id = engine.submit(A, body())
    stepper = threading.Thread(target=engine.step)
    stepper.start()
    try:
        assert backend.entered.wait(10)
        done = threading.Event()

        def calls():
            engine.poll(A, request_id)
            engine.submit(B, body())
            engine.cancel(A, request_id)
            done.set()

        threading.Thread(target=calls, daemon=True).start()
        assert done.wait(5)
    finally:
        backend.go.set()
        stepper.join(10)
    assert engine.poll(A, request_id)["tokens"] == []
    assert engine.usage(A)["remaining"] == 100_000 - 3


def test_log_is_safe_and_optional(tmp_path):
    path = tmp_path / "log"
    engine = make(log_path=str(path))
    run(engine, user='x", "event": "finish\n')
    lines = [json.loads(line) for line in path.read_text().splitlines()]
    assert [line["event"] for line in lines] == ["submit", "finish"]
    assert A not in path.read_text()
    broken = make(log_path=str(tmp_path / "missing" / "log"))
    assert run(broken)["status"] == "finished"


def test_state_counts_reservations_and_rejects_garbage(tmp_path):
    path = tmp_path / "state"
    engine = make(state_path=str(path))
    engine.submit(A, body())
    engine.save_state()
    assert make(state_path=str(path)).usage(A)["remaining"] == 100_000
    engine.close()
    with pytest.raises(ClosedError):
        engine.submit(A, body())
    assert os.listdir(tmp_path) == ["state"]
    for garbage in ("not json", "[]", '{"alpha": -1}', '{"alpha": true}'):
        path.write_text(garbage)
        with pytest.raises(ServeError):
            make(state_path=str(path))


def test_state_replaces_links(tmp_path):
    target, path = tmp_path / "target", tmp_path / "state"
    target.write_text("{}")
    os.link(target, path)
    make(state_path=str(path)).save_state()
    assert target.read_text() == "{}"


def test_adapters_persist_per_tenant(tmp_path):
    engine = make(adapter_dir=str(tmp_path))
    engine.register_adapter(A, "tone", ADAPTER)
    engine.register_adapter(B, "tone", json.dumps({"weights": [2] * 8}).encode())
    again = make(adapter_dir=str(tmp_path))
    for key in (A, B):
        assert again.list_adapters(key) == ["tone"]
        assert run(again, key, adapter="tone")["tokens"] == \
            run(engine, key, adapter="tone")["tokens"]


def test_failed_adapter_write_changes_nothing(tmp_path, monkeypatch):
    engine = make(adapter_dir=str(tmp_path))

    def full(*args):
        raise OSError(28, "no space")

    monkeypatch.setattr(os, "replace", full)
    with pytest.raises(OSError):
        engine.register_adapter(A, "tone", ADAPTER)
    assert engine.list_adapters(A) == []
    assert os.listdir(tmp_path) == []


def test_request_ids_are_random():
    first, second = make().submit(A, body()), make().submit(A, body())
    assert first != second and len(first) >= 32
