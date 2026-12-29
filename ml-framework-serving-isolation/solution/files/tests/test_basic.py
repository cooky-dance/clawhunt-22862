import json

from servelane import Config, Engine, TenantConfig

KEY = "test-key-alpha"


def make_engine():
    return Engine(Config([TenantConfig("alpha", KEY, 10_000)]))


def run(engine, **body):
    request_id = engine.submit(KEY, json.dumps(body).encode())
    while engine.step():
        pass
    return engine.poll(KEY, request_id)


def test_completes():
    result = run(make_engine(), prompt=[5, 6, 7], max_tokens=8)
    assert result["status"] == "finished"
    assert result["finish_reason"] in ("stop", "length")
    assert result["usage"]["prompt_tokens"] == 3


def test_repeatable():
    first = run(make_engine(), prompt=list(range(1, 40)), max_tokens=12)
    engine = make_engine()
    run(engine, prompt=list(range(1, 40)), max_tokens=12)
    second = run(engine, prompt=list(range(1, 40)), max_tokens=12)
    assert first["tokens"] == second["tokens"]
    assert second["usage"]["cached_tokens"] == 32


def test_adapter():
    engine = make_engine()
    engine.register_adapter(KEY, "tone", json.dumps({"weights": [1] * 8}).encode())
    result = run(engine, prompt=[5, 6, 7], max_tokens=8, adapter="tone")
    assert result["status"] == "finished"
