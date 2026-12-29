"""SERVING.md section 9 and "Reproducible results"."""

import random

import pytest

from support import KA, KB, Backend, adapter, drain, make, run, sub


def seq(n, start=1):
    return [(start + i) % 200 + 1 for i in range(n)]


@pytest.mark.parametrize("length,cached", [(1, 0), (3, 0), (4, 0), (5, 4), (7, 4), (8, 4),
                                           (9, 8), (12, 8), (13, 12), (40, 36), (41, 40)])
def test_cached_tokens_and_positions(length, cached):
    # "longest run of leading full blocks ... never the whole prompt"; "These positions are
    # not passed to forward."
    backend = Backend()
    engine = make(backend)
    first = run(engine, prompt=seq(length), max_tokens=3)
    assert first["usage"]["cached_tokens"] == 0
    assert backend.positions() == length + 2
    backend.calls.clear()
    second = run(engine, prompt=seq(length), max_tokens=3)
    assert second["usage"]["cached_tokens"] == cached
    assert backend.positions() == length - cached + 2
    assert second["tokens"] == first["tokens"]
    assert engine.metrics(KA)["cached_tokens"] == cached


@pytest.mark.parametrize("block", [1, 3, 16])
def test_other_block_sizes(block):
    engine = make(block=block)
    run(engine, prompt=seq(40))
    assert run(engine, prompt=seq(40))["usage"]["cached_tokens"] == 39 // block * block


@pytest.mark.parametrize("changed", [0, 3, 4, 7, 8, 11])
def test_key_is_the_whole_prefix(changed):
    # "A block is identified by the whole prompt prefix up to and including it"
    engine = make()
    run(engine, prompt=seq(13))
    prompt = seq(13)
    prompt[changed] = 250
    view = run(engine, prompt=prompt)
    assert view["usage"]["cached_tokens"] == changed // 4 * 4
    assert view["tokens"] == run(make(), prompt=prompt)["tokens"]


@pytest.mark.parametrize("head,tail,cached", [(30, 60, 4), (60, 30, 4), (30, 30, 8)])
def test_blocks_of_different_prompts_do_not_splice(head, tail, cached):
    # A later block only counts together with the prefix it was computed after.
    def prompt(a, b):
        return seq(4, a) + seq(4, b + 100) + [7]

    engine = make()
    run(engine, prompt=prompt(30, 30))
    run(engine, prompt=prompt(60, 60))
    view = run(engine, prompt=prompt(head, tail))
    assert view["usage"]["cached_tokens"] == cached
    assert view["tokens"] == run(make(), prompt=prompt(head, tail))["tokens"]


@pytest.mark.parametrize("first,second,cached", [
    (None, None, 8), (None, [0] * 8, 8), (None, [1] * 8, 0), ([1] * 8, None, 0),
    ([1] * 8, [1] * 8, 8), ([1] * 8, [2] * 8, 0), ([1] * 8, [1] * 7 + [2], 0),
], ids=range(7))
@pytest.mark.parametrize("rename", [False, True])
def test_key_is_the_weight_content(first, second, cached, rename):
    # "... the adapter weights and the tenant."
    engine = make()
    names = ["one", "two" if rename else "one"]
    views = []
    for name, weights in zip(names, (first, second)):
        fields = {}
        if weights is not None:
            engine.register_adapter(KA, name, adapter(*weights))
            fields = {"adapter": name}
        views.append(run(engine, prompt=seq(9), max_tokens=5, **fields))
    assert views[1]["usage"]["cached_tokens"] == cached
    fresh = make()
    fields = {}
    if second is not None:
        fresh.register_adapter(KA, "x", adapter(*second))
        fields = {"adapter": "x"}
    assert views[1]["tokens"] == run(fresh, prompt=seq(9), max_tokens=5, **fields)["tokens"]


def test_cache_is_per_tenant():
    engine = make()
    run(engine, KA, prompt=seq(20))
    assert run(engine, KB, prompt=seq(20))["usage"]["cached_tokens"] == 0
    assert run(engine, KB, prompt=seq(20))["usage"]["cached_tokens"] == 16


def test_another_tenant_cannot_evict():
    engine = make(cache=4)
    run(engine, KA, prompt=seq(17))
    for i in range(12):
        run(engine, KB, prompt=seq(17, 20 * i + 30))
    assert run(engine, KA, prompt=seq(17))["usage"]["cached_tokens"] == 16


def probe(engine, i):
    return run(engine, prompt=seq(5, 10 * i), max_tokens=1)["usage"]["cached_tokens"]


def test_lru_counts_hits_as_use():
    # "the least recently used block is dropped; a block is used when it is computed or
    # counted in cached_tokens"
    engine = make(cache=2)
    assert [probe(engine, i) for i in (1, 2, 1, 3)] == [0, 0, 4, 0]
    assert probe(engine, 1) == 4
    assert probe(engine, 2) == 0


@pytest.mark.parametrize("capacity", [1, 2, 5, 8])
def test_lru_capacity(capacity):
    engine = make(cache=capacity)
    for i in range(capacity):
        probe(engine, i)
    assert probe(engine, 0) == 4
    probe(engine, capacity)
    # With room for one block, the new block necessarily replaces block 0.
    if capacity > 1:
        assert probe(engine, 0) == 4
        assert probe(engine, 1) == 0
    else:
        assert probe(engine, 0) == 0


@pytest.mark.parametrize("length", [9, 13])
def test_blocks_used_together_age_in_prompt_order(length):
    # "blocks used at the same time are used in prompt order": the first block is oldest.
    engine = make(cache=(length - 1) // 4)
    run(engine, prompt=seq(length), max_tokens=1)
    probe(engine, 7)
    assert run(engine, prompt=seq(length), max_tokens=1)["usage"]["cached_tokens"] == 0


def test_hit_blocks_age_in_prompt_order():
    engine = make(cache=3)
    run(engine, prompt=seq(9), max_tokens=1)
    probe(engine, 7)
    assert run(engine, prompt=seq(9), max_tokens=1)["usage"]["cached_tokens"] == 8
    probe(engine, 9)   # drops the block of probe 7
    probe(engine, 11)  # drops the first block of seq(9)
    assert run(engine, prompt=seq(9), max_tokens=1)["usage"]["cached_tokens"] == 0


def test_only_prompt_blocks_are_cached():
    engine = make(Backend({(1, 2, 3): [4, 5, 6, 7, 8]}))
    run(engine, prompt=[1, 2, 3], max_tokens=5)
    view = run(engine, prompt=[1, 2, 3, 4, 5, 6, 7, 8, 9])
    assert view["usage"]["cached_tokens"] == 0


@pytest.mark.parametrize("steps", [1, 2, 3])
def test_block_enters_when_computed(steps):
    # "A full prompt block enters the cache when its last token has been computed."
    engine = make(batch=256, block=16)
    request_id = sub(engine, prompt=seq(1000))
    for _ in range(steps):
        engine.step()
    engine.cancel(KA, request_id)
    view = run(engine, prompt=seq(1000))
    assert view["usage"]["cached_tokens"] == 256 * steps


def test_cached_tokens_set_at_start():
    # "cached_tokens is set when the request starts running and is 0 before."
    engine = make()
    run(engine, prompt=seq(9))
    ids = [sub(engine, prompt=seq(9), max_tokens=3) for _ in range(5)]
    assert engine.poll(KA, ids[0])["usage"]["cached_tokens"] == 0
    engine.step()
    assert engine.poll(KA, ids[0])["usage"]["cached_tokens"] == 8
    assert engine.poll(KA, ids[4])["usage"]["cached_tokens"] == 0
    drain(engine)
    assert engine.poll(KA, ids[4])["usage"]["cached_tokens"] == 8


@pytest.mark.parametrize("seed", range(20))
def test_output_independent_of_history_and_batch(seed):
    # "The output of a request therefore depends only on its body and its adapter weights,
    # never on other requests, batch composition, the cache or earlier calls."
    rng = random.Random(seed)
    shared = seq(rng.choice([8, 70, 150]))

    def request():
        fields = {"temperature": rng.choice([0, 0.5, 1, 2]), "seed": rng.randrange(3),
                  "max_tokens": rng.randint(1, 12),
                  "prompt": shared[:rng.randint(1, len(shared))] + seq(rng.randint(0, 3), 90)}
        if rng.random() < 0.3:
            fields["top_k"] = rng.randint(1, 5)
        return rng.choice([KA, KB]), fields

    def engine():
        built = make(Backend(spread=True), batch=256)
        for key in (KA, KB):
            built.register_adapter(key, "t", adapter(3 if key == KA else 4))
        return built

    requests = [request() for _ in range(10)]
    for key, fields in requests:
        if rng.random() < 0.3:
            fields["adapter"] = "t"
    alone = [run(engine(), key, **fields)["tokens"] for key, fields in requests]
    together = engine()
    ids = []
    for key, fields in requests:
        ids.append(sub(together, key, **fields))
        if rng.random() < 0.6:
            together.step()
    drain(together)
    assert [together.poll(k, i)["tokens"] for (k, _), i in zip(requests, ids)] == alone
    for (key, fields), expected in zip(requests[::-1], alone[::-1]):
        assert run(together, key, **fields)["tokens"] == expected
