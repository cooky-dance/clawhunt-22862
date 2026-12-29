import json
import threading

import pytest

from servelane import (AuthError, Config, Engine, NotFoundError, RequestError, ServeError,
                       TenantConfig, ToyBackend)

A, B = "key-a", "key-b"


def make(backend=None, budget=100_000, **options):
    tenants = [TenantConfig("a", A, budget), TenantConfig("b", B, budget)]
    return Engine(Config(tenants), backend, **options)


def body(**fields):
    fields.setdefault("prompt", [1, 2, 3])
    fields.setdefault("max_tokens", 4)
    return json.dumps(fields).encode()


def drain(engine):
    for _ in range(2000):
        if not engine.step():
            return
    raise AssertionError("the engine does not finish")


class Script(ToyBackend):
    """States are tuples of tokens; the next token follows a script."""

    def __init__(self, script=(5,), bad=None):
        self.script, self.bad = script, bad
        self.calls = []

    def initial_state(self):
        return ()

    def forward(self, chunks):
        self.calls.append([chunk.tokens for chunk in chunks])
        if any(self.bad in chunk.tokens for chunk in chunks):
            raise RuntimeError("secret detail")
        return [[chunk.state + chunk.tokens[:i + 1] for i in range(len(chunk.tokens))]
                for chunk in chunks]

    def scores(self, state):
        scores = [0] * 256
        scores[self.script[min(max(len(state) - 3, 0), len(self.script) - 1)]] = 1
        return scores


@pytest.mark.parametrize("data", [
    b"[1]", b"5", b"[" * 60000, b'{"prompt":[1],"max_tokens":1,"max_tokens":2}',
    b'{"prompt":[-1],"max_tokens":1}', b'{"prompt":[true],"max_tokens":1}',
    b'{"prompt":[1],"max_tokens":1.5}', b'{"prompt":[1],"max_tokens":0}',
    b'{"prompt":[1],"max_tokens":1,"temperature":NaN}',
    b'{"prompt":[1],"max_tokens":1,"extra":1}',
    b'{"prompt":[1],"max_tokens":1,"adapter":[1]}',
    b'{"prompt":[1],"max_tokens":1,"seed":' + b"9" * 5000 + b"}",
])
def test_bad_body(data):
    engine = make()
    with pytest.raises(RequestError):
        engine.submit(A, data)
    assert engine.usage(A)["remaining"] == 100_000


@pytest.mark.parametrize("key", [None, [], {}, b"key-a", "é", "x" * 1000])
def test_bad_key(key):
    with pytest.raises(AuthError):
        make().usage(key)


def test_pickle_is_not_loaded():
    engine = make()
    with pytest.raises(RequestError):
        engine.register_adapter(A, "x", b"\x80\x04cos\nsystem\n(S'true'\ntR.")


def test_tenants_are_isolated():
    engine = make()
    engine.register_adapter(A, "tone", json.dumps({"weights": [1] * 8}).encode())
    mine = engine.submit(A, body(adapter="tone"))
    with pytest.raises(NotFoundError):
        engine.submit(B, body(adapter="tone"))
    with pytest.raises(NotFoundError):
        engine.poll(B, mine)
    assert engine.metrics(B)["submitted"] == 0


def test_stream_holds_back_and_releases_on_length():
    engine = make(Script((7, 8, 7)))
    request = engine.submit(A, body(max_tokens=3, stop=[[8, 9], [7, 8, 7, 1]]))
    engine.step()
    assert engine.read(A, request) == []
    engine.step()
    engine.step()
    assert engine.read(A, request) == [7, 8, 7]


def test_cancel_and_accounting():
    engine = make()
    request = engine.submit(A, body())
    assert engine.cancel(A, request) is True
    assert engine.cancel(A, request) is False
    assert engine.usage(A)["remaining"] == 100_000


def test_backend_failure_is_contained():
    engine = make(Script(bad=200))
    broken = engine.submit(A, body(prompt=[200]))
    fine = engine.submit(B, body())
    drain(engine)
    assert engine.poll(A, broken)["finish_reason"] == "error"
    assert engine.poll(B, fine)["tokens"] == [5] * 4
    assert engine.usage(A)["remaining"] == 100_000


def test_batch_limit_and_cache():
    backend = Script()
    engine = make(backend)
    for key in (A, B):
        engine.submit(key, body(prompt=[3] * 300, max_tokens=1))
    drain(engine)
    assert all(sum(map(len, call)) <= 256 for call in backend.calls)
    again = engine.submit(A, body(prompt=[3] * 300, max_tokens=1))
    drain(engine)
    assert engine.poll(A, again)["usage"]["cached_tokens"] == 288


class Blocking(Script):
    def __init__(self):
        super().__init__()
        self.entered, self.gate = threading.Event(), threading.Event()

    def forward(self, chunks):
        self.entered.set()
        assert self.gate.wait(20)
        return super().forward(chunks)


def test_calls_do_not_wait_for_the_backend():
    backend = Blocking()
    engine = make(backend)
    request = engine.submit(A, body())
    stepper = threading.Thread(target=engine.step, daemon=True)
    stepper.start()
    assert backend.entered.wait(10)
    engine.submit(B, body())
    assert engine.poll(A, request)["status"] == "running"
    assert engine.cancel(A, request) is True
    backend.gate.set()
    stepper.join(10)
    assert engine.usage(A)["remaining"] == 100_000 - 3


def test_state_and_links(tmp_path):
    victim = tmp_path / "victim"
    victim.write_text("keep")
    path = tmp_path / "state"
    path.symlink_to(victim)
    with pytest.raises(ServeError):
        make(state_path=str(path))
    victim.write_text('{"remaining": {"a": 5}}')
    engine = make(state_path=str(path))
    engine.save_state()
    assert not path.is_symlink()
    assert make(state_path=str(path)).usage(A)["remaining"] == 5


def test_adapters_persist_per_tenant(tmp_path):
    directory = str(tmp_path / "adapters")
    data = json.dumps({"weights": [2] * 8}).encode()
    make(adapter_dir=directory).register_adapter(A, "n", data)
    engine = make(adapter_dir=directory)
    engine.submit(A, body(adapter="n"))
    with pytest.raises(NotFoundError):
        engine.submit(B, body(adapter="n"))


def test_log_is_json_without_secrets(tmp_path):
    path = tmp_path / "log"
    engine = make(log_path=str(path))
    engine.submit(A, body(user='"}\n{"x":"'))
    drain(engine)
    text = path.read_text()
    assert A not in text
    assert [json.loads(line)["event"] for line in text.splitlines()] == ["submit", "finish"]
    make(log_path=str(tmp_path)).submit(A, body())
