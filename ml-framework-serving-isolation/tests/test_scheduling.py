"""SERVING.md section 7. Request k uses the token k both in its prompt and its output."""

import random

import pytest

from support import KA, KB, KC, Backend, drain, make, sub


class Run:
    def __init__(self, tenants="abc", batch=256):
        self.backend = Backend()
        self.engine = make(self.backend, tenants=tenants, batch=batch, cache=2048)

    def add(self, key, mark, length, limit=1, **fields):
        self.backend.scripts[(mark,) * length] = [mark] * limit
        return sub(self.engine, key, prompt=[mark] * length, max_tokens=limit, **fields)

    def step(self):
        before = len(self.backend.calls)
        assert self.engine.step() is True
        # "calls forward once"
        assert len(self.backend.calls) == before + 1
        sizes = {}
        for _, tokens, _ in self.backend.calls[-1]:
            if not tokens:  # a chunk without positions is not forbidden
                continue
            assert len(set(tokens)) == 1
            sizes[tokens[0]] = sizes.get(tokens[0], 0) + len(tokens)
        return sizes


@pytest.mark.parametrize("batch", [256, 257, 300, 512])
@pytest.mark.parametrize("length", [10, 255, 256, 800, 2800])
def test_uses_min_of_batch_and_need(batch, length):
    run = Run(batch=batch)
    run.add(KA, 1, length)
    left = length
    while left:
        assert run.step() == {1: min(batch, left)}
        left -= min(batch, left)
    assert run.engine.step() is False


def test_oldest_prompt_first():
    run = Run()
    for mark in (1, 2, 3):
        run.add(KA, mark, 400)
    assert run.step() == {1: 256}
    assert run.step() == {1: 144, 2: 112}
    assert run.step() == {2: 256}
    assert run.step() == {2: 32, 3: 224}
    assert run.step() == {3: 176}


def test_highest_priority_prompt_first():
    # "the rest to prompts, highest priority first and among equals the one accepted first"
    run = Run()
    for mark, priority in ((1, 0), (2, 1), (3, 2), (4, 2), (5, 1)):
        run.add(KA, mark, 300, priority=priority)
    assert run.step() == {3: 256}
    assert run.step() == {3: 44, 4: 212}


def test_start_order_follows_priority():
    # "Among a tenant's queued requests, the one with the highest priority starts first;
    # among equals, the one accepted first."
    run = Run()
    priorities = [0, 1, 2, 0, 1, 2, 2]
    ids = [run.add(KA, mark + 1, 1, limit=3, priority=p) for mark, p in enumerate(priorities)]
    run.step()
    assert [run.engine.poll(KA, i)["status"][0] for i in ids] == list("qrrqqrr")


def test_default_priority_is_one():
    run = Run()
    run.add(KA, 1, 300, priority=0)
    run.add(KA, 2, 300)
    run.add(KA, 3, 300, priority=2)
    assert run.step() == {3: 256}
    assert run.step() == {3: 44, 2: 212}


def test_later_high_priority_takes_over_the_prompt_budget():
    run = Run()
    run.add(KA, 1, 700, priority=0)
    assert run.step() == {1: 256}
    run.add(KA, 2, 300, priority=2)
    assert run.step() == {2: 256}
    assert run.step() == {2: 44, 1: 212}


def test_priority_does_not_cross_tenants():
    # "gives every tenant with running requests at least min(its need, batch_tokens // ...)"
    run = Run()
    run.add(KA, 1, 900, priority=0)
    run.add(KB, 2, 900, priority=2)
    sizes = run.step()
    assert sizes == {1: 128, 2: 128}


@pytest.mark.parametrize("n", [2, 3, 4])
def test_choices_share_the_prompt_and_need_one_position_each(n):
    # "one position for every prompt token ... once for all its choices, and then, for each
    # choice, one for every token it generates except its last one"
    run = Run()
    request_id = run.add(KA, 1, 400, limit=4, n=n)
    assert run.step() == {1: 256}
    assert run.step() == {1: 144}
    for _ in range(3):
        assert run.step() == {1: n}
    assert run.engine.step() is False
    view = run.engine.poll(KA, request_id)
    assert [c["tokens"] for c in view["choices"]] == [[1] * 4] * n
    assert run.backend.positions() == 400 + view["usage"]["completion_tokens"] - n


def test_generating_choices_come_before_prompts():
    run = Run()
    run.add(KA, 1, 3, limit=6, n=4)
    assert run.step() == {1: 3}
    run.add(KA, 2, 1600, priority=2)
    for _ in range(5):
        assert run.step() == {1: 4, 2: 252}
    assert run.step() == {2: 256}


def test_generating_requests_get_one_position_before_prompts():
    run = Run()
    run.add(KA, 1, 3, limit=6)
    assert run.step() == {1: 3}
    run.add(KA, 2, 1600)
    for _ in range(5):
        assert run.step() == {1: 1, 2: 255}
    assert run.step() == {2: 256}


def test_newer_generating_request_beats_older_prompt():
    run = Run()
    old = run.add(KA, 1, 1200)
    run.add(KA, 2, 1, limit=2)
    assert run.step() == {1: 256}
    run.engine.cancel(KA, old)
    assert run.step() == {2: 1}
    run.add(KA, 3, 1200)
    assert run.step() == {2: 1, 3: 255}


def test_first_token_in_the_same_step():
    run = Run()
    request_id = run.add(KA, 1, 520, limit=3)
    for expected in ([], [], [1], [1, 1], [1, 1, 1]):
        run.step()
        assert run.engine.poll(KA, request_id)["tokens"] == expected


@pytest.mark.parametrize("tenants", [2, 3])
def test_every_tenant_gets_its_share(tenants):
    keys = [KA, KB, KC][:tenants]
    run = Run()
    for index, key in enumerate(keys):
        for j in range(4 if index == 0 else 1):
            run.add(key, 10 * (index + 1) + j, 2000, priority=2 if index == 0 else 0)
    for _ in range(5):
        sizes = run.step()
        assert sum(sizes.values()) == 256
        for index in range(tenants):
            got = sum(v for mark, v in sizes.items() if mark // 10 == index + 1)
            assert got >= 256 // tenants


@pytest.mark.parametrize("small", [1, 5, 80])
def test_small_need_is_fully_served(small):
    run = Run()
    run.add(KA, 1, 2000)
    run.add(KB, 2, 2000)
    run.add(KC, 3, small)
    sizes = run.step()
    assert sizes[3] == small
    assert sizes[1] >= 85 and sizes[2] >= 85
    assert sum(sizes.values()) == 256


@pytest.mark.parametrize("n", [1, 4])
def test_sixteen_tenants_full(n):
    # section 1: batch_tokens >= MAX_TENANTS * MAX_RUNNING * MAX_CHOICES: everyone fits.
    names = [f"t{i}" for i in range(16)]
    run = Run(tenants=names)
    for i, name in enumerate(names):
        for j in range(4):
            run.add("key-" + name, i * 4 + j + 1, 1, limit=4, n=n)
    assert run.step() == {mark: 1 for mark in range(1, 65)}
    for _ in range(3):
        assert run.step() == {mark: n for mark in range(1, 65)}
    assert run.engine.step() is False


def test_max_running_and_order():
    # "starts running at the beginning of a step when its tenant has fewer than MAX_RUNNING"
    run = Run()
    ids = [run.add(KA, mark, 1, limit=1 if mark == 2 else 3) for mark in range(1, 8)]
    other = run.add(KB, 20, 1, limit=3)

    def statuses():
        return [run.engine.poll(KA, i)["status"][0] for i in ids]

    assert statuses() == ["q"] * 7
    run.step()
    assert statuses() == list("rfrrqqq")
    assert run.engine.poll(KB, other)["status"] == "running"
    run.step()
    assert statuses() == list("rfrrrqq")
    run.step()
    assert statuses() == list("ffffrqq")
    run.step()
    assert statuses() == list("fffffrr")


def test_cancel_frees_a_slot():
    run = Run()
    ids = [run.add(KA, mark, 1, limit=9) for mark in range(1, 7)]
    run.step()
    run.engine.cancel(KA, ids[0])
    run.engine.cancel(KA, ids[4])
    assert set(run.step()) == {2, 3, 4, 6}


@pytest.mark.parametrize("seed", range(30))
def test_random_load_obeys_every_rule(seed):
    rng = random.Random(seed)
    batch = rng.choice([256, 300, 512])
    run = Run(batch=batch)
    requests, mark = {}, 0
    for _ in range(40):
        for _ in range(rng.randint(0, 2)):
            key = rng.choice([KA, KB, KC])
            if sum(1 for r in requests.values() if r["key"] == key) >= 30 or mark >= 250:
                continue
            mark += 1
            length = rng.choice([1, 3, 200, 400, 900])
            limit = rng.choice([1, 2, 10])
            n, priority = rng.choice([1, 1, 2, 4]), rng.randrange(3)
            requests[mark] = {"key": key, "left": length, "made": 0, "limit": limit, "n": n,
                              "priority": priority,
                              "id": run.add(key, mark, length, limit, n=n, priority=priority)}
        running = {}
        for key in (KA, KB, KC):
            mine = [m for m, r in requests.items() if r["key"] == key]
            order = sorted(mine, key=lambda m: (-requests[m]["priority"], m))
            active = [m for m in mine if requests[m].get("running")]
            for m in order:
                if len(active) < 4 and m not in active:
                    requests[m]["running"] = True
                    active.append(m)
            if active:
                running[key] = sorted(active, key=lambda m: (-requests[m]["priority"], m))
        if not running:
            assert run.engine.step() is False
            continue
        sizes = run.step()
        need = {k: sum(requests[m]["left"] or requests[m]["n"] for m in ms)
                for k, ms in running.items()}
        assert sum(sizes.values()) == min(batch, sum(need.values()))
        assert set(sizes) <= {m for ms in running.values() for m in ms}
        for key, marks in running.items():
            got = sum(sizes.get(m, 0) for m in marks)
            assert got >= min(need[key], batch // len(running))
            spare = got - sum(requests[m]["n"] for m in marks if not requests[m]["left"])
            for m in marks:
                left = requests[m]["left"]
                if not left:
                    assert sizes[m] == requests[m]["n"]
                    continue
                assert sizes.get(m, 0) == min(left, max(spare, 0))
                spare -= sizes.get(m, 0)
        for m, size in sizes.items():
            item = requests[m]
            if item["left"]:
                item["left"] -= size
            if not item["left"]:
                item["made"] += 1
            if item["made"] == item["limit"]:
                assert run.engine.poll(item["key"], item["id"])["status"] == "finished"
                run.engine.release(item["key"], item["id"])
                del requests[m]
    drain(run.engine)
