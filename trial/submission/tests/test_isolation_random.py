"""A tenant sees the same things whatever another tenant does, and budgets add up."""

import json
import random

import pytest

from servelane import Config, Engine, ServeError, TenantConfig, ToyBackend

A, B = "key-of-alpha", "key-of-beta"
BUDGET = 60_000


class Flaky(ToyBackend):
    def forward(self, chunks):
        if any(250 in chunk.tokens for chunk in chunks):
            raise RuntimeError("bad input")
        return super().forward(chunks)


def make():
    config = Config([TenantConfig("alpha", A, BUDGET), TenantConfig("beta", B, BUDGET)],
                    block_size=4, cache_blocks=6)
    return Engine(config, Flaky())


def random_body(rng):
    prompt = [rng.choice((1, 2)) for _ in range(rng.choice((1, 4, 9, 20, 300)))]
    if rng.random() < 0.05:
        prompt.append(250)
    fields = {"prompt": prompt, "max_tokens": rng.randint(1, 12),
              "temperature": rng.choice((0, 1.0)), "seed": rng.randint(0, 3),
              "priority": rng.randint(0, 2), "logprobs": rng.random() < 0.3,
              "stop": rng.choice(([], [[5]], [[7, 8], [8]]))}
    if rng.random() < 0.3:
        fields["session"] = rng.choice(("x", "y"))
    else:
        fields["n"] = rng.randint(1, 3)
    return json.dumps(fields).encode()


def attempt(call):
    try:
        return call()
    except ServeError as error:
        return type(error).__name__


def history(seed, noisy):
    engine = make()
    rng, noise = random.Random(seed), random.Random(seed + 1000)
    seen, others = [], []
    for _ in range(40):
        if noisy:
            for _ in range(noise.randint(0, 4)):
                result = attempt(lambda: engine.submit(B, random_body(noise)))
                others.append(result)
                engine.step()
        request_id = attempt(lambda: engine.submit(A, random_body(rng)))
        if not request_id.startswith("req-"):
            seen.append(request_id)
            continue
        while engine.poll(A, request_id)["status"] != "finished":
            assert engine.step()
        seen.append(engine.poll(A, request_id))
        seen.append(engine.usage(A))
        seen.append(engine.metrics(A))
        if rng.random() < 0.5:
            engine.release(A, request_id)
    seen.append([(e["finish_reason"], e["charge"]) for e in engine.statement(A)])
    seen.append([attempt(lambda: engine.session_history(A, name)) for name in "xy"])
    return seen


def without_cache_counts_after_errors(seen):
    """After an error the cache may differ with the load, so later hits are not compared."""
    failed = False
    for item in seen:
        if isinstance(item, dict):
            failed = failed or item.get("finish_reason") == "error"
            if failed and "usage" in item:
                item["usage"].pop("cached_tokens")
            if failed:
                item.pop("cached_tokens", None)
    return seen


@pytest.mark.parametrize("seed", range(12))
def test_isolation(seed):
    alone = without_cache_counts_after_errors(history(seed, False))
    assert without_cache_counts_after_errors(history(seed, True)) == alone


@pytest.mark.parametrize("seed", range(8))
def test_budget_after_random_operations(seed):
    engine = make()
    rng = random.Random(seed)
    ids, charged = [], {}
    for _ in range(300):
        action = rng.random()
        if action < 0.4:
            result = attempt(lambda: engine.submit(A, random_body(rng)))
            if result.startswith("req-"):
                ids.append(result)
        elif action < 0.7:
            engine.step()
        elif ids:
            request_id = rng.choice(ids)
            if action < 0.8:
                engine.cancel(A, request_id)
            elif action < 0.9:
                engine.read(A, request_id)
            elif engine.poll(A, request_id)["status"] == "finished":
                charged.update({e["request_id"]: e["charge"] for e in engine.statement(A)})
                engine.release(A, request_id)
                ids.remove(request_id)
    while engine.step():
        pass
    charged.update({e["request_id"]: e["charge"] for e in engine.statement(A)})
    usage = engine.usage(A)
    assert usage["remaining"] == usage["budget"] - sum(charged.values()) >= 0
