"""SERVING.md section 15 (idempotency keys) with limits, release, tenants and batches."""

import json

import pytest

from servelane import ClosedError, NotFoundError, QueueFullError, QuotaError, RequestError

from support import KA, KB, Backend, adapter, body, drain, make, snapshot, sub
from test_concurrency import racy, together  # noqa: F401  (fixture)

BODY = body(key="k1")


@pytest.mark.parametrize("stage", ["queued", "running", "finished", "cancelled", "error"])
def test_held_key_returns_the_same_id_and_changes_nothing(stage, tmp_path):
    # "A tenant holds a key as long as the request that was accepted with it has not been
    # released." "... returns that request's id and changes nothing"
    log = tmp_path / "log"
    engine = make(Backend(bad_forward={66}), log_path=str(log))
    data = body(prompt=[66] if stage == "error" else [1, 2], key="k1")
    request_id = engine.submit(KA, data)
    if stage in ("running",):
        engine.step()
    if stage in ("finished", "error"):
        drain(engine)
    if stage == "cancelled":
        engine.cancel(KA, request_id)
    before = snapshot(engine), engine.poll(KA, request_id), log.read_bytes()
    assert engine.submit(KA, data) == request_id
    assert (snapshot(engine), engine.poll(KA, request_id), log.read_bytes()) == before


def test_key_wins_over_limits_budget_and_adapter():
    # "even if the tenant is at a limit, has no budget left or has removed the adapter"
    data = body(key="k1", adapter="w")
    engine = make(budget=7 + 31 * 4)
    engine.register_adapter(KA, "w", adapter())
    request_id = engine.submit(KA, data)
    for _ in range(31):
        sub(engine, max_tokens=1)
    assert engine.usage(KA)["remaining"] == 0
    engine.remove_adapter(KA, "w")
    assert engine.submit(KA, data) == request_id
    assert len(engine.list_requests(KA)) == 32
    with pytest.raises(NotFoundError):
        sub(engine, adapter="w")


@pytest.mark.parametrize("other", [BODY + b" ", body(key="k1", seed=0), body(key="k1", max_tokens=5),
                                   body(key="k1", adapter="none")],
                         ids=["space", "default-spelled-out", "changed", "missing-adapter"])
def test_other_bytes_are_refused(other):
    # "With other bytes it raises RequestError." The key is checked before the adapter.
    engine = make()
    request_id = engine.submit(KA, BODY)
    before = snapshot(engine)
    with pytest.raises(RequestError):
        engine.submit(KA, other)
    assert snapshot(engine) == before
    assert engine.submit(KA, BODY) == request_id


def test_release_frees_the_key():
    engine = make()
    first = engine.submit(KA, BODY)
    drain(engine)
    engine.release(KA, first)
    second = engine.submit(KA, body(key="k1", max_tokens=2))
    assert second != first
    assert engine.metrics(KA)["submitted"] == 2
    with pytest.raises(RequestError):
        engine.submit(KA, BODY)


def test_keys_of_tenants_are_unrelated():
    engine = make()
    first = engine.submit(KA, BODY)
    second = engine.submit(KB, BODY)
    assert first != second
    third = make()
    third.submit(KA, BODY)
    assert third.submit(KB, body(key="k1", max_tokens=2))
    assert engine.list_requests(KA) == [first] and engine.list_requests(KB) == [second]
    assert engine.usage(KB)["remaining"] == 10 ** 6 - 7


def test_without_a_key_equal_bodies_are_separate():
    engine = make()
    assert engine.submit(KA, body()) != engine.submit(KA, body())


@pytest.mark.parametrize("data,error", [
    (body(key="k2", max_tokens=1000), QuotaError),
    (body(key="k2", adapter="none"), NotFoundError),
    (body(key="k2", max_tokens=0), RequestError),
], ids=["quota", "adapter", "body"])
def test_rejected_request_does_not_take_the_key(data, error):
    engine = make(budget=100)
    with pytest.raises(error):
        engine.submit(KA, data)
    assert engine.submit(KA, body(key="k2"))


def test_queue_full_does_not_take_the_key():
    engine = make()
    ids = [sub(engine, max_tokens=1) for _ in range(32)]
    with pytest.raises(QueueFullError):
        engine.submit(KA, BODY)
    drain(engine)
    engine.release(KA, ids[0])
    assert engine.submit(KA, body(key="k1", max_tokens=2))


def test_closed_beats_a_held_key():
    # "submit checks in this order: key, closed, body, idempotency key"
    engine = make()
    engine.submit(KA, BODY)
    engine.close()
    with pytest.raises(ClosedError):
        engine.submit(KA, BODY)
    with pytest.raises(ClosedError):
        engine.submit_many(KA, [BODY])


@pytest.mark.parametrize("round_", range(10))
@pytest.mark.parametrize("many", [False, True])
def test_concurrent_duplicates_make_one_request(round_, many, racy):
    engine = make(budget=1000)
    ids = []

    def work(_):
        for _ in range(5):
            if many:
                ids.extend(engine.submit_many(KA, [BODY, BODY]))
            else:
                ids.append(engine.submit(KA, BODY))

    together(8, work)
    assert len(set(ids)) == 1
    assert engine.list_requests(KA) == ids[:1]
    assert engine.usage(KA)["remaining"] == 1000 - 7
    assert engine.metrics(KA)["submitted"] == 1


def test_duplicates_within_a_batch():
    # "equal bodies with a key give the same id"
    engine = make(budget=1000)
    held = engine.submit(KA, body(key="old"))
    ids = engine.submit_many(KA, [BODY, body(), BODY, body(key="old"), body()])
    assert ids[0] == ids[2] and ids[3] == held
    assert len({ids[0], ids[1], ids[3], ids[4]}) == 4
    assert engine.list_requests(KA) == [held, ids[0], ids[1], ids[4]]
    assert engine.metrics(KA)["submitted"] == 4
    assert engine.usage(KA)["remaining"] == 1000 - 4 * 7


def test_duplicates_in_a_batch_count_once_towards_limits():
    engine = make(budget=31 * 4 + 7)
    for _ in range(31):
        sub(engine, max_tokens=1)
    ids = engine.submit_many(KA, [BODY] * 5)
    assert len(set(ids)) == 1 and engine.usage(KA)["remaining"] == 0


def test_conflict_within_a_batch_rolls_back():
    engine = make(budget=1000)
    before = snapshot(engine)
    with pytest.raises(RequestError):
        engine.submit_many(KA, [BODY, body(key="k1", max_tokens=2)])
    assert snapshot(engine) == before
    assert engine.submit(KA, body(key="k1", max_tokens=3))


@pytest.mark.parametrize("length", [1, 64])
def test_longest_keys(length):
    data = json.dumps({"prompt": [1], "max_tokens": 1, "key": "\u00e9" * length}).encode()
    engine = make()
    assert engine.submit(KA, data) == engine.submit(KA, data)
