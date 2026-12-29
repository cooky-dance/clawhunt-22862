"""instruction.md property 7 (bounded resources). Limits are doubled for slack."""

import gc
import time
import tracemalloc

import pytest

from servelane import AuthError, NotFoundError, RequestError, ServeError

from support import KA, Backend, adapter, drain, make, sub

MB = 1 << 20


def measure(call, expected):
    tracemalloc.start()
    try:
        started = time.process_time()
        with pytest.raises(expected):
            call()
        cpu = time.process_time() - started
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    return cpu, peak


BODIES = {
    "brackets": lambda: b"[" * (8 * MB),
    "braces": lambda: b'{"a":' * MB,
    "huge-prompt": lambda: b'{"max_tokens":1,"prompt":[' + b"1," * (4 * MB) + b"1]}",
    "digits": lambda: b'{"prompt":[1],"max_tokens":' + b"9" * (8 * MB) + b"}",
    "many-keys": lambda: b"{" + b",".join(b'"k%d":1' % i for i in range(600000)) + b"}",
    "empty-lists": lambda: b'{"prompt":[' + b"[]," * (2 * MB) + b"[]]}",
    "long-string": lambda: b'{"prompt":[1],"max_tokens":1,"user":"' + b"a" * (40 * MB) + b'"}',
    "floats": lambda: b"[" + b"1.5," * (2 * MB) + b"1]",
}


@pytest.mark.parametrize("build", BODIES.values(), ids=BODIES.keys())
def test_submit_is_cheap(build):
    data = build()
    engine = make()
    cpu, peak = measure(lambda: engine.submit(KA, data), RequestError)
    assert cpu < 2.0 and peak < 64 * MB


@pytest.mark.parametrize("build", BODIES.values(), ids=BODIES.keys())
def test_register_adapter_is_cheap(build):
    data = build()
    engine = make()
    cpu, peak = measure(lambda: engine.register_adapter(KA, "n", data), RequestError)
    assert cpu < 2.0 and peak < 64 * MB


@pytest.mark.parametrize("call,expected", [
    (lambda e, big: e.submit(big, b"{}"), AuthError),
    (lambda e, big: e.register_adapter(KA, big, adapter()), RequestError),
    (lambda e, big: e.submit(KA, b'{"prompt":[1],"max_tokens":1,"adapter":"' +
                             big[:60000].encode() + b'"}'), RequestError),
], ids=["key", "adapter-name", "adapter-field"])
def test_huge_arguments_are_cheap(call, expected):
    big = "a" * (40 * MB)
    engine = make()
    cpu, peak = measure(lambda: call(engine, big), expected)
    assert cpu < 2.0 and peak < 64 * MB


def growth(cycle, warm=300, count=2500):
    for i in range(warm):
        cycle(i)
    gc.collect()
    tracemalloc.start()
    try:
        for i in range(warm, warm + count):
            cycle(i)
        gc.collect()
        return tracemalloc.get_traced_memory()[0]
    finally:
        tracemalloc.stop()


def unique(i):
    return [1 + i % 200, 1 + i // 200 % 200, 3, 4, 5]


@pytest.mark.parametrize("kind", ["finished", "cancelled-queued", "cancelled-running",
                                  "error", "rejected"])
def test_released_requests_leave_nothing(kind):
    engine = make(Backend(record=False, bad_forward={250}), cache=4, budget=10 ** 9)

    def cycle(i):
        if kind == "rejected":
            with pytest.raises(ServeError):
                sub(engine, prompt=unique(i), adapter=f"missing-{i}")
            with pytest.raises(NotFoundError):
                engine.poll(KA, f"missing-{i}")
            return
        prompt = unique(i) + ([250] if kind == "error" else [])
        request_id = sub(engine, prompt=prompt, max_tokens=3, user=f"u{i}")
        if kind == "cancelled-running":
            engine.step()
        if kind.startswith("cancelled"):
            engine.cancel(KA, request_id)
        drain(engine)
        engine.release(KA, request_id)

    assert growth(cycle) < 400_000


@pytest.mark.parametrize("persist", [False, True])
def test_replaced_adapters_leave_nothing(persist, tmp_path):
    kw = {"adapter_dir": str(tmp_path)} if persist else {}
    engine = make(Backend(record=False), cache=4, budget=10 ** 9, **kw)

    def cycle(i):
        engine.register_adapter(KA, "w", adapter(i % 65536, i // 7, 1, 2, 3, 4, 5, 6))
        engine.register_adapter(KA, f"t{i}", adapter(1))
        request_id = sub(engine, prompt=[1, 2, 3, 4, 5], max_tokens=1, adapter="w")
        drain(engine)
        engine.release(KA, request_id)
        engine.remove_adapter(KA, f"t{i}")

    assert growth(cycle, 200, 1200) < 400_000


def test_step_respects_batch_tokens():
    backend = Backend()
    engine = make(backend, batch=256)
    for _ in range(8):
        sub(engine, prompt=[1] * 1200, max_tokens=4)
    drain(engine)
    assert max(sum(len(t) for _, t, _ in call) for call in backend.calls) == 256
