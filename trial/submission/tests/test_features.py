import json

from servelane import Config, Engine, TenantConfig

KEY = "test-key-alpha"


def make_engine():
    return Engine(Config([TenantConfig("alpha", KEY, 100_000)]))


def body(**fields):
    return json.dumps(fields).encode()


def drain(engine):
    while engine.step():
        pass


def test_choices():
    engine = make_engine()
    request_id = engine.submit(KEY, body(prompt=[5, 6, 7], max_tokens=6, n=2))
    drain(engine)
    assert len(engine.poll(KEY, request_id)["choices"]) == 2


def test_session_grows():
    engine = make_engine()
    first = engine.submit(KEY, body(prompt=[5, 6], max_tokens=4, session="chat"))
    drain(engine)
    second = engine.submit(KEY, body(prompt=[7], max_tokens=4, session="chat"))
    drain(engine)
    assert engine.poll(KEY, first)["status"] == "finished"
    assert engine.poll(KEY, second)["usage"]["prompt_tokens"] > 3


def test_logprobs_priority_and_statement():
    engine = make_engine()
    request_id = engine.submit(
        KEY, body(prompt=[5, 6], max_tokens=4, logprobs=True, priority=2))
    drain(engine)
    choice = engine.poll(KEY, request_id)["choices"][0]
    assert len(choice["logprobs"]) >= len(choice["tokens"])
    assert engine.statement(KEY)[0]["request_id"] == request_id


def test_idempotency_key():
    engine = make_engine()
    request = body(prompt=[5], max_tokens=4, key="retry-1")
    assert engine.submit(KEY, request) == engine.submit(KEY, request)


def test_submit_many_and_list():
    engine = make_engine()
    ids = engine.submit_many(KEY, [body(prompt=[5], max_tokens=2)] * 3)
    assert engine.list_requests(KEY) == ids
