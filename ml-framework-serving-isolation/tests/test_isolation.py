"""instruction.md property 3 (isolation)."""

import random

import pytest

from servelane import NotFoundError, ServeError

from support import KA, KB, Backend, adapter, body, drain, make, outcome, run, sub

SHARED = [list(range(1, 14)), list(range(20, 45)), [7] * 9]


def victim_ops(seed):
    rng = random.Random(seed)
    ops = []
    for _ in range(14):
        kind = rng.choice(["run", "run", "run", "register", "remove", "bad", "session", "session",
                           "end", "many", "keyed"])
        name = rng.choice(["tone", "x", "y"])
        if kind in ("run", "session", "many", "keyed"):
            fields = {"prompt": rng.choice(SHARED), "max_tokens": rng.choice([1, 4, 30, 200]),
                      "temperature": rng.choice([0, 1])}
            if rng.random() < 0.4:
                fields["adapter"] = name
            if kind == "session":
                fields["session"] = rng.choice(["s", "t"])
            else:
                fields["n"] = rng.choice([1, 1, 3])
            if kind == "keyed":
                fields["key"] = rng.choice(["k1", "k2"])
            ops.append((kind, fields))
        else:
            ops.append((kind, {"name": name, "value": rng.randrange(3)}))
    return ops


def observe(engine, op, fields, attack):
    if op in ("run", "session"):
        def call():
            request_id = sub(engine, KB, **fields)
            attack()
            while engine.poll(KB, request_id)["status"] != "finished":
                assert engine.step()
                attack()
            view = engine.poll(KB, request_id), engine.read(KB, request_id)
            engine.release(KB, request_id)
            return view
    elif op == "many":
        def call():
            ids = engine.submit_many(KB, [body(**fields)] * 2)
            attack()
            while engine.poll(KB, ids[-1])["status"] != "finished" or \
                    engine.poll(KB, ids[0])["status"] != "finished":
                assert engine.step()
                attack()
            views = [engine.poll(KB, i) for i in ids]
            for request_id in ids:
                engine.release(KB, request_id)
            return views
    elif op == "keyed":
        def call():
            first = engine.submit(KB, body(**fields))
            attack()
            same = engine.submit(KB, body(**fields)) == first
            while engine.poll(KB, first)["status"] != "finished":
                assert engine.step()
                attack()
            view = engine.poll(KB, first)
            engine.release(KB, first)
            return same, view
    elif op == "end":
        def call():
            return engine.end_session(KB, "s")
    elif op == "register":
        def call():
            return engine.register_adapter(KB, fields["name"], adapter(fields["value"]))
    elif op == "remove":
        def call():
            return engine.remove_adapter(KB, fields["name"])
    else:
        def call():
            return engine.submit(KB, b"{")
    result = outcome(call)
    attack()
    charges = [(e["finish_reason"], e["charge"]) for e in engine.statement(KB)]
    histories = [outcome(lambda name=name: engine.session_history(KB, name)) for name in "st"]
    return (result, engine.usage(KB), engine.metrics(KB), charges, histories,
            engine.list_requests(KB), engine.list_adapters(KB))


def scenario(seed, hostile):
    engine = make(Backend(spread=True, bad_forward={250}, bad_scores={251}), batch=256,
                  cache=8, budget=3000)
    rng = random.Random(seed * 7 + 1)

    def act():
        if not hostile:
            return
        name = rng.choice(["tone", "x", "y", "n1", "n2", "n3", "n4", "n5", "n6", "n7"])
        choice = rng.randrange(8)
        if choice == 0:
            outcome(lambda: engine.register_adapter(KA, name, adapter(rng.randrange(3))))
        elif choice == 1:
            outcome(lambda: engine.remove_adapter(KA, name))
        elif choice in (2, 3, 4):
            prompt = rng.choice(SHARED + [[250, 1], [251], [rng.randrange(1, 200)] * 1200])
            outcome(lambda: sub(engine, KA, prompt=prompt, max_tokens=rng.choice([1, 50]),
                                adapter=name) if rng.random() < 0.3 else
                    sub(engine, KA, prompt=prompt, max_tokens=rng.choice([1, 50])))
        elif choice == 6:
            fields = {"prompt": rng.choice(SHARED), "max_tokens": rng.choice([1, 50])}
            extra = rng.choice([{"session": "s"}, {"session": "t"}, {"key": "k1"},
                                {"key": "k2"}, {"n": 4}, {"priority": 2}])
            outcome(lambda: engine.submit_many(KA, [body(**fields, **extra)]))
        elif choice == 7:
            outcome(lambda: engine.end_session(KA, rng.choice("st")))
            for request_id in engine.list_requests(KA)[:3]:
                outcome(lambda: engine.cancel(KA, request_id))
                outcome(lambda: engine.release(KA, request_id))
        elif choice == 5:
            engine.step()

    observed = []
    for op, fields in victim_ops(seed):
        for _ in range(4):
            act()
        observed.append(observe(engine, op, fields, act))
    return observed


@pytest.mark.parametrize("seed", range(30))
def test_victim_sees_the_same(seed):
    # "everything it can observe (tokens, usage, finish reasons, errors, accept or reject)
    # is the same whatever other tenants do"
    assert scenario(seed, hostile=True) == scenario(seed, hostile=False)


@pytest.mark.parametrize("method", ["poll", "read", "cancel", "release"])
@pytest.mark.parametrize("stage", ["queued", "running", "finished"])
def test_foreign_requests_do_not_exist(method, stage):
    engine = make()
    request_id = sub(engine, KB, max_tokens=3)
    if stage == "running":
        engine.step()
    if stage == "finished":
        drain(engine)
    before = engine.poll(KB, request_id), engine.usage(KB), engine.usage(KA)
    with pytest.raises(NotFoundError):
        getattr(engine, method)(KA, request_id)
    assert (engine.poll(KB, request_id), engine.usage(KB), engine.usage(KA)) == before


def test_errors_reveal_nothing_of_others():
    engine = make()
    engine.register_adapter(KB, "private-adapter-name", adapter())
    for call in (lambda: sub(engine, KA, adapter="missing"),
                 lambda: engine.remove_adapter(KA, "missing"),
                 lambda: engine.poll(KA, "missing")):
        with pytest.raises(ServeError) as caught:
            call()
        assert "private-adapter-name" not in str(caught.value)
        assert KB not in str(caught.value)


def test_metrics_are_private():
    engine = make()
    run(engine, KA, prompt=SHARED[0], max_tokens=3)
    assert engine.metrics(KB) == dict.fromkeys(
        ["submitted", "finished", "prompt_tokens", "completion_tokens", "cached_tokens"], 0)
    assert engine.metrics(KA)["submitted"] == 1
    assert engine.usage(KB)["remaining"] == engine.usage(KB)["budget"]
