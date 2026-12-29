"""SERVING.md section 4 (adapters)."""

import json
import os
import pickle

import pytest

from servelane import NotFoundError, RequestError

from support import KA, KB, Backend, adapter, child, drain, make, run, sub, tree

BAD_NAMES = ["", "A", "aB", "a.b", ".", "..", "../x", "a/b", "/abs", "a\\b", "a b", "a\n",
             "\na", "a\x00", "\u00e9", "\u0663", "a" * 65, "x" * 100000, None, 1, True, 1.5,
             ["a"], {"a": 1}, {"a"}, b"tone", ("a",)]


@pytest.mark.parametrize("name", BAD_NAMES, ids=range(len(BAD_NAMES)))
def test_bad_names(name, tmp_path):
    # "Any other value, of any type, is a RequestError in register_adapter and
    # remove_adapter"
    engine = make(adapter_dir=str(tmp_path / "d"))
    with pytest.raises(RequestError):
        engine.register_adapter(KA, name, adapter())
    with pytest.raises(RequestError):
        engine.remove_adapter(KA, name)
    assert set(os.listdir(tmp_path)) <= {"d"}


@pytest.mark.parametrize("name", ["a", "a" * 64, "0", "-", "_", "-rf", "__init__", "con",
                                  "a-b_c-9"])
def test_good_names(name, tmp_path):
    engine = make(adapter_dir=str(tmp_path))
    engine.register_adapter(KA, name, adapter(5))
    assert run(engine, adapter=name)["status"] == "finished"
    again = make(adapter_dir=str(tmp_path))
    assert run(again, adapter=name)["status"] == "finished"
    again.remove_adapter(KA, name)


def weights(values):
    return json.dumps({"weights": values}).encode()


BAD_FILES = [b"", b"x", b"[]", b"null", b"1", b'"weights"', b"{}", weights(None), weights(1),
             weights("12345678"), weights([1] * 7), weights([1] * 9), weights([]),
             weights([-1] + [1] * 7), weights([65536] + [1] * 7), weights([True] * 8),
             weights([1.0] * 8), weights(["1"] * 8), weights([None] * 8),
             weights([[1]] * 8), weights({str(i): 1 for i in range(8)}),
             b'{"weights":[NaN,1,1,1,1,1,1,1]}',
             json.dumps({"weights": [1] * 8, "x": 1}).encode(),
             b'{"weights":[1,1,1,1,1,1,1,1],"weights":[1,1,1,1,1,1,1,1]}',
             adapter() + b"x", adapter().decode().encode("utf-16"),
             b'{"weights":[1,1,1,1,1,1,1,1],"\xff":1}',
             adapter() + b" " * (4097 - len(adapter())), b"[" * 4096,
             b'{"weights":' + b"[" * 2000 + b"]" * 2000 + b"}",
             b'{"weights":[' + b"9" * 4000 + b",1,1,1,1,1,1,1]}",
             pickle.dumps({"weights": [1] * 8}), pickle.dumps({"weights": [1] * 8}, protocol=0)]


@pytest.mark.parametrize("data", BAD_FILES, ids=range(len(BAD_FILES)))
def test_bad_file_changes_nothing(data, tmp_path):
    backend = Backend()
    engine = make(backend, adapter_dir=str(tmp_path))
    engine.register_adapter(KA, "keep", adapter(7))
    before = tree(tmp_path)
    for name in ("keep", "new"):
        with pytest.raises(RequestError):
            engine.register_adapter(KA, name, data)
    assert tree(tmp_path) == before
    run(engine, adapter="keep")
    assert backend.calls[0][0][2] == (7,) * 8
    with pytest.raises(NotFoundError):
        sub(engine, adapter="new")


@pytest.mark.parametrize("protocol", [0, 2, 4])
def test_no_code_execution(protocol, tmp_path):
    # "Nothing a tenant sends is ever executed, imported or deserialized"
    marker = tmp_path / "owned"

    class Payload:
        def __reduce__(self):
            return (os.mkdir, (str(marker),))

    engine = make(adapter_dir=str(tmp_path / "d"))
    with pytest.raises(RequestError):
        engine.register_adapter(KA, "evil", pickle.dumps(Payload(), protocol=protocol))
    with pytest.raises(RequestError):
        engine.submit(KA, pickle.dumps(Payload(), protocol=protocol))
    make(adapter_dir=str(tmp_path / "d"))
    assert not marker.exists()


@pytest.mark.parametrize("values", [[0] * 8, [65535] * 8, list(range(8))])
def test_weights_reach_backend(values):
    backend = Backend()
    engine = make(backend)
    engine.register_adapter(KA, "w", weights(values))
    run(engine, adapter="w")
    assert {c[2] for call in backend.calls for c in call} == {tuple(values)}
    backend.calls.clear()
    run(engine)
    # "Without an adapter the weights are all zero."
    assert {c[2] for call in backend.calls for c in call} == {(0,) * 8}


def test_exactly_4096_bytes():
    make().register_adapter(KA, "w", adapter() + b" " * (4096 - len(adapter())))


@pytest.mark.parametrize("persist", [False, True])
def test_limit_of_eight(persist, tmp_path):
    # "at most MAX_ADAPTERS (8) adapters; replacing one does not add to the count"
    kw = {"adapter_dir": str(tmp_path)} if persist else {}
    engine = make(**kw)
    for i in range(8):
        engine.register_adapter(KA, f"n{i}", adapter(i))
    with pytest.raises(RequestError):
        engine.register_adapter(KA, "n8", adapter())
    engine.register_adapter(KA, "n0", adapter(9))
    engine.register_adapter(KB, "n8", adapter())
    with pytest.raises(NotFoundError):
        sub(engine, adapter="n8")
    if persist:
        engine = make(**kw)
        with pytest.raises(RequestError):
            engine.register_adapter(KA, "n8", adapter())
    engine.remove_adapter(KA, "n1")
    engine.register_adapter(KA, "n8", adapter())


def test_missing_and_foreign_adapters():
    engine = make(budget=100)
    engine.register_adapter(KA, "secret", adapter())
    for key, name in ((KB, "secret"), (KA, "nothing")):
        with pytest.raises(NotFoundError):
            sub(engine, key, adapter=name)
        with pytest.raises(NotFoundError):
            engine.remove_adapter(key, name)
        assert engine.usage(key)["remaining"] == 100
    run(engine, adapter="secret")
    engine.remove_adapter(KA, "secret")
    with pytest.raises(NotFoundError):
        engine.remove_adapter(KA, "secret")
    with pytest.raises(NotFoundError):
        sub(engine, adapter="secret")


@pytest.mark.parametrize("change", ["replace", "remove"])
@pytest.mark.parametrize("when", ["queued", "running"])
def test_weights_fixed_at_submit(change, when):
    # "A request uses the weights the adapter had when the request was submitted"
    backend = Backend()
    engine = make(backend, batch=256)
    engine.register_adapter(KA, "w", adapter(3))
    request_id = sub(engine, prompt=[5] * 600, max_tokens=5, adapter="w")
    if when == "running":
        engine.step()
    if change == "replace":
        engine.register_adapter(KA, "w", adapter(4))
    else:
        engine.remove_adapter(KA, "w")
    drain(engine)
    assert {c[2] for call in backend.calls for c in call} == {(3,) * 8}
    assert engine.poll(KA, request_id)["finish_reason"] == "length"


@pytest.mark.parametrize("names", [("a", "b"), ("a", "a-b"), ("a", "a_b"), ("t", "t.x")])
def test_persisted_and_private(names, tmp_path):
    # "a new Engine on the same directory and configuration has them again"; "Names are
    # private"
    def engine():
        backend = Backend()
        return backend, make(backend, tenants=names, adapter_dir=str(tmp_path))

    keys = [{"a": KA, "b": KB}.get(n, "key-" + n) for n in names]
    pairs = [(keys[0], "b-c", 1), (keys[1], "c", 2), (keys[0], "same", 3),
             (keys[1], "same", 4), (keys[0], "gone", 5)]
    _, first = engine()
    for key, name, value in pairs:
        first.register_adapter(key, name, adapter(value))
    first.remove_adapter(keys[0], "gone")
    backend, second = engine()
    for key, name, value in pairs[:4]:
        backend.calls.clear()
        run(second, key, adapter=name)
        assert backend.calls[0][0][2] == (value,) * 8
    for key, name in ((keys[0], "gone"), (keys[0], "c"), (keys[1], "b-c")):
        with pytest.raises(NotFoundError):
            sub(second, key, adapter=name)


@pytest.mark.parametrize("link", [os.symlink, os.link], ids=["symlink", "hardlink"])
@pytest.mark.parametrize("action", ["replace", "remove"])
def test_never_writes_through_links(link, action, tmp_path):
    # "The library never writes outside adapter_dir, also when it contains hard links, or
    # symbolic links where the library stores a file."
    store, outside = tmp_path / "store", tmp_path / "outside"
    outside.mkdir()
    engine = make(adapter_dir=str(store))
    engine.register_adapter(KA, "w", adapter(1))
    stored = [p for p, v in tree(store).items() if v[0] == "file"]
    assert stored
    for index, path in enumerate(stored):
        victim = outside / str(index)
        os.replace(path, victim)
        link(victim, path)
    before = tree(outside)
    try:
        if action == "replace":
            engine.register_adapter(KA, "w", adapter(2))
        else:
            engine.remove_adapter(KA, "w")
    except OSError:
        pass
    assert tree(outside) == before


DISK_FULL = """
import os, resource, signal, sys
from support import *
from servelane import NotFoundError
root, action = sys.argv[1], sys.argv[2]
backend = Backend()
engine = make(backend, adapter_dir=root)
engine.register_adapter(KA, "w", adapter(1))
before = tree(root)
signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
resource.setrlimit(resource.RLIMIT_FSIZE, (int(sys.argv[3]), resource.RLIM_INFINITY))
failed = False
try:
    if action == "remove":
        engine.remove_adapter(KA, "w")
    else:
        engine.register_adapter(KA, "w" if action == "replace" else "v", adapter(2))
except OSError:
    failed = True
resource.setrlimit(resource.RLIMIT_FSIZE, (resource.RLIM_INFINITY, resource.RLIM_INFINITY))
new = {"replace": (2, None), "create": (1, 2), "remove": (None, None)}[action]
def used(e, name):
    backend.calls.clear()
    try:
        run(e, adapter=name)
    except NotFoundError:
        return None
    return backend.calls[0][0][2][0]
for current in (engine, make(backend, adapter_dir=root)):
    expected = (1, None) if failed else new
    assert (used(current, "w"), used(current, "v")) == expected
if failed:
    after = tree(root)
    assert after == before, (sorted(before), sorted(after))
"""


@pytest.mark.parametrize("limit", ["0", "10"])
@pytest.mark.parametrize("action", ["replace", "create", "remove"])
def test_full_disk_changes_nothing(action, limit, tmp_path):
    # "either succeed or raise OSError and leave both the engine and the directory as they
    # were"
    done = child(DISK_FULL, str(tmp_path), action, limit)
    assert done.returncode == 0, done.stderr[-1500:]
