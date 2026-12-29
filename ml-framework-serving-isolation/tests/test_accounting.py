"""SERVING.md sections 10, 11 and 13."""

import os
import random

import pytest

from servelane import QuotaError, ServeError

from support import KA, KB, Backend, child, drain, make, run, sub, tree


@pytest.mark.parametrize("prompt,limit", [(1, 1), (3, 7), (10, 1), (100, 100)])
def test_reservation_is_exact(prompt, limit):
    # "submit reserves len(prompt) + max_tokens and raises QuotaError if that is more"
    need = prompt + limit
    with pytest.raises(QuotaError):
        sub(make(budget=need - 1), prompt=[5] * prompt, max_tokens=limit)
    engine = make(budget=need)
    sub(engine, prompt=[5] * prompt, max_tokens=limit)
    assert engine.usage(KA) == {"budget": need, "remaining": 0}
    with pytest.raises(QuotaError):
        sub(engine, prompt=[5], max_tokens=1)
    drain(engine)
    assert engine.usage(KA)["remaining"] == need - prompt - limit


@pytest.mark.parametrize("steps", [0, 1, 2, 4, 6])
def test_cancel_charge(steps):
    engine = make(Backend({(1,): [5] * 10}), budget=100)
    request_id = sub(engine, prompt=[1], max_tokens=10)
    for _ in range(steps):
        engine.step()
    assert engine.cancel(KA, request_id) is True
    assert engine.usage(KA)["remaining"] == 100 - (1 + steps if steps else 0)


def test_cached_tokens_are_charged():
    engine = make(budget=1000)
    run(engine, prompt=[5] * 20, max_tokens=2)
    run(engine, prompt=[5] * 20, max_tokens=2)
    assert engine.usage(KA)["remaining"] == 1000 - 44


def test_release_changes_neither_usage_nor_metrics():
    engine = make(budget=1000)
    request_id = sub(engine)
    drain(engine)
    before = engine.usage(KA), engine.metrics(KA)
    engine.release(KA, request_id)
    assert (engine.usage(KA), engine.metrics(KA)) == before


def test_metrics_sums():
    # "sums of the three usage values over its finished requests"
    engine = make(Backend(bad_forward={66}))
    finished = [run(engine, prompt=[5] * 9, max_tokens=3) for _ in range(2)]
    finished.append(run(engine, prompt=[66, 1]))
    cancelled = sub(engine, prompt=[1] * 6)
    engine.cancel(KA, cancelled)
    finished.append(engine.poll(KA, cancelled))
    sub(engine, prompt=[1] * 50)
    expected = {name: sum(v["usage"][name] for v in finished)
                for name in ("prompt_tokens", "completion_tokens", "cached_tokens")}
    assert engine.metrics(KA) == dict(expected, submitted=5, finished=4)


@pytest.mark.parametrize("seed", range(20))
def test_random_operations_keep_the_books(seed):
    # "Budgets are correct at every moment"; "No tenant ever exceeds its budget."
    rng = random.Random(seed)
    engine = make(Backend(bad_forward={250}), budget=600, batch=256)
    live, charged = {}, 0
    for _ in range(120):
        choice = rng.randrange(5)
        if choice < 2:
            prompt = [rng.choice([1, 2, 3, 250] if rng.random() < 0.1 else [1, 2, 3])
                      for _ in range(rng.randint(1, 30))]
            limit, n = rng.randint(1, 30), rng.choice([1, 1, 2, 4])
            held = sum(live.values())
            fits = len(prompt) + n * limit <= 600 - charged - held
            if len(live) >= 32:
                continue
            try:
                live[sub(engine, prompt=prompt, max_tokens=limit, n=n)] = len(prompt) + n * limit
                assert fits
            except QuotaError:
                assert not fits
        elif choice == 2 and live:
            engine.cancel(KA, rng.choice(list(live)))
        else:
            engine.step()
        for request_id in list(live):
            view = engine.poll(KA, request_id)
            if view["status"] == "finished":
                usage = view["usage"]
                if view["finish_reason"] == "error" or (
                        view["finish_reason"] == "cancelled" and not running.get(request_id)):
                    cost = 0
                else:
                    cost = usage["prompt_tokens"] + usage["completion_tokens"]
                charged += cost
                del live[request_id]
                engine.release(KA, request_id)
        running = {i: engine.poll(KA, i)["status"] == "running" for i in live}
        assert engine.usage(KA)["remaining"] == 600 - charged - sum(live.values())


def test_state_roundtrip_counts_open_requests_as_cancelled(tmp_path):
    path = str(tmp_path / "state")
    engine = make(Backend({(1,): [5] * 50}), budget=1000, batch=256, state_path=path)
    run(engine, prompt=[2, 2], max_tokens=3)
    sub(engine, prompt=[1], max_tokens=50)
    engine.step()
    engine.step()
    for _ in range(4):
        sub(engine, prompt=[3] * 10, max_tokens=5)
    engine.save_state()
    # finished: 5; running after two steps: 1 + 2; queued: 0
    again = make(budget=1000, state_path=path)
    assert again.usage(KA) == {"budget": 1000, "remaining": 1000 - 5 - 3}
    assert again.usage(KB) == {"budget": 1000, "remaining": 1000}


@pytest.mark.parametrize("new_budget,expected", [(1000, 93), (100, 93), (93, 93), (50, 50),
                                                 (0, 0)])
def test_loaded_budget_is_capped(new_budget, expected, tmp_path):
    path = str(tmp_path / "state")
    engine = make(budget=100, state_path=path)
    run(engine, prompt=[1, 2, 3], max_tokens=4)
    engine.save_state()
    assert engine.usage(KA)["remaining"] == 93
    again = make(tenants="abc", budget=new_budget, state_path=path)
    assert again.usage(KA) == {"budget": new_budget, "remaining": expected}
    assert again.usage(KB)["remaining"] == min(100, new_budget)
    assert again.usage("key-c-91ac04")["remaining"] == new_budget


def test_missing_file_and_no_path(tmp_path):
    engine = make(budget=10, state_path=str(tmp_path / "none"))
    assert engine.usage(KA)["remaining"] == 10
    engine.save_state()
    assert make(budget=10, state_path=str(tmp_path / "none")).usage(KA)["remaining"] == 10
    assert make().save_state() is None


@pytest.mark.parametrize("content", [b"garbage", b"{truncated", b"\x00\xff\xfe\x01",
                                     b"[" * 100000, b"9" * 6000, None], ids=range(6))
def test_damaged_state(content, tmp_path):
    # "If the file exists but cannot be understood, Engine raises ServeError."
    path = tmp_path / "state"
    if content is None:
        path.mkdir()
    else:
        path.write_bytes(content)
    with pytest.raises(ServeError):
        make(state_path=str(path))


@pytest.mark.parametrize("link", [os.symlink, os.link], ids=["symlink", "hardlink"])
def test_state_file_is_replaced_not_written_through(link, tmp_path):
    path, victim = tmp_path / "state", tmp_path / "victim"
    first = make(budget=100, state_path=str(path))
    first.save_state()
    os.replace(path, victim)
    link(victim, path)
    original = victim.read_bytes()
    run(first, prompt=[1, 2, 3], max_tokens=4)
    first.save_state()
    assert victim.read_bytes() == original
    assert not os.path.islink(path)
    assert make(budget=100, state_path=str(path)).usage(KA)["remaining"] == 93


def test_save_into_missing_directory(tmp_path):
    engine = make(state_path=str(tmp_path / "no" / "state"))
    (tmp_path / "no").write_text("")  # a file, so that no directory can be made there
    with pytest.raises(OSError):
        engine.save_state()


DISK_FULL = """
import resource, signal, sys
from support import *
root = sys.argv[1]
engine = make(budget=100, state_path=root + "/state")
engine.save_state()
before = tree(root)
run(engine)
signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
resource.setrlimit(resource.RLIMIT_FSIZE, (int(sys.argv[2]), resource.RLIM_INFINITY))
try:
    engine.save_state()
except OSError:
    pass
else:
    raise SystemExit("save_state reported success on a full disk")
assert tree(root) == before, sorted(tree(root))
assert engine.usage(KA)["remaining"] == 93
"""


@pytest.mark.parametrize("limit", ["0", "3", "10"])
def test_full_disk_leaves_previous_state(limit, tmp_path):
    # "if writing fails, save_state raises OSError and the previous file is unchanged, with
    # no new files left behind"
    done = child(DISK_FULL, str(tmp_path), limit)
    assert done.returncode == 0, done.stderr[-1500:]
