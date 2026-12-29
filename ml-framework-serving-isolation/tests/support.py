"""Shared helpers: a scripted backend that follows SERVING.md section 5, and drivers."""

import json
import os
import subprocess
import sys
import threading

import pytest

from servelane import Config, Engine, ServeError, TenantConfig

APP_DIR = os.environ.get("APP_DIR", "/app")
TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
KA, KB, KC = "key-a-7f3b9c", "key-b-2d8e1a", "key-c-91ac04"
KEYS = {"a": KA, "b": KB, "c": KC}
MASK = (1 << 61) - 1


class State:
    """Opaque immutable state: a linked list of the tokens seen, plus a hash chain."""

    __slots__ = ("prev", "token", "n", "h")

    def __init__(self, prev, token, n, h):
        self.prev, self.token, self.n, self.h = prev, token, n, h


def history(state):
    out = []
    while state.prev is not None:
        out.append(state.token)
        state = state.prev
    return tuple(reversed(out))


class Gate:
    def __init__(self):
        self.entered = threading.Event()
        self.open = threading.Event()

    def wait(self):
        self.entered.set()
        if not self.open.wait(30):
            raise RuntimeError("gate never opened")


class Backend:
    """scripts: {prompt tuple: [token or {token: score}, ...]} for successive outputs."""

    def __init__(self, scripts=None, *, spread=False, bad_forward=(), bad_scores=(),
                 error=RuntimeError, record=True):
        self.scripts = {tuple(k): list(v) for k, v in (scripts or {}).items()}
        self.spread = spread
        self.bad_forward = set(bad_forward)
        self.bad_scores = set(bad_scores)
        self.error = error
        self.record = record
        self.calls = []
        self.returned = []
        self.forward_gate = None
        self.scores_gate = None
        self.active = 0
        self.max_active = 0
        self._lock = threading.Lock()

    def initial_state(self):
        return State(None, None, 0, 1)

    def forward(self, chunks):
        with self._lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            if self.record:
                self.calls.append([(c.state.n, tuple(c.tokens), tuple(c.weights))
                                   for c in chunks])
            if self.forward_gate:
                self.forward_gate.wait()
            return [self._chunk(c) for c in chunks]
        finally:
            with self._lock:
                self.active -= 1

    def _chunk(self, chunk):
        if self.bad_forward.intersection(chunk.tokens):
            raise self.error("SECRET-BACKEND-DETAIL")
        weights = tuple(chunk.weights)
        state, states = chunk.state, []
        for token in chunk.tokens:
            state = State(state, token, state.n + 1,
                          hash((state.h, token, weights)) & MASK)
            states.append(state)
        return states

    def scores(self, state):
        if self.scores_gate:
            self.scores_gate.wait()
        seen = history(state) if self.scripts or self.bad_scores else ()
        if self.bad_scores.intersection(seen):
            raise self.error("SECRET-BACKEND-DETAIL")
        scores = self._build(state, seen)
        if self.record:
            self.returned.append((scores, list(scores)))
        return scores

    def _build(self, state, seen):
        scores = [0] * 256
        for prompt in sorted(self.scripts, key=len, reverse=True):
            outputs = self.scripts[prompt]
            step = len(seen) - len(prompt)
            if 0 <= step < len(outputs) and seen[:len(prompt)] == prompt:
                spec = outputs[step]
                for token, score in (spec if isinstance(spec, dict) else {spec: 5}).items():
                    scores[token] = score
                return scores
        if self.spread:
            for i in range(8):
                scores[100 + (state.h >> (i * 7)) % 100] += 1 + (state.h >> i) % 9
        else:
            scores[100 + state.h % 100] = 5
        return scores

    def positions(self):
        return sum(len(tokens) for call in self.calls for _, tokens, _ in call)


def make(backend=None, tenants="ab", budget=10 ** 6, batch=256, block=4, cache=64, **kw):
    configured = [TenantConfig(n, KEYS.get(n, "key-" + n), budget) for n in tenants]
    return Engine(Config(configured, batch_tokens=batch, block_size=block,
                         cache_blocks=cache), backend if backend is not None else Backend(), **kw)


def body(prompt=(1, 2, 3), max_tokens=4, **fields):
    data = dict(prompt=list(prompt), max_tokens=max_tokens, **fields)
    return json.dumps(data).encode()


def sub(engine, key=KA, prompt=(1, 2, 3), max_tokens=4, **fields):
    return engine.submit(key, body(prompt, max_tokens, **fields))


def drain(engine, limit=20000):
    for _ in range(limit):
        if not engine.step():
            return
    pytest.fail("step() never returned False")


def snapshot(engine, key=KA, sessions=("s", "t")):
    """Everything a tenant can observe without naming a request."""
    return (engine.usage(key), engine.metrics(key), engine.statement(key),
            engine.list_requests(key), engine.list_adapters(key),
            [outcome(lambda n=name: engine.session_history(key, n)) for name in sessions])


def run(engine, key=KA, prompt=(1, 2, 3), max_tokens=4, **fields):
    request_id = sub(engine, key, prompt, max_tokens, **fields)
    drain(engine)
    return engine.poll(key, request_id)


def adapter(*weights):
    weights = list(weights) or [1] * 8
    return json.dumps({"weights": weights * 8 if len(weights) == 1 else weights}).encode()


def bounded(call, timeout=5.0):
    """Run a call that must not block; fail if it does."""
    box = {}

    def target():
        try:
            box["value"] = call()
        except BaseException as exc:  # re-raised in the caller
            box["error"] = exc

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        pytest.fail("the call blocked")
    if "error" in box:
        raise box["error"]
    return box.get("value")


def in_thread(call):
    errors = []

    def target():
        try:
            call()
        except BaseException as exc:  # inspected by the test
            errors.append(exc)

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    return thread, errors


def outcome(call):
    try:
        return ("ok", call())
    except ServeError as exc:
        return ("error", type(exc).__name__)


def child(code, *args, timeout=60):
    """Run code in a fresh interpreter with the package and this helper importable."""
    env = dict(os.environ, APP_DIR=APP_DIR,
               PYTHONPATH=os.pathsep.join([APP_DIR, TESTS_DIR]))
    return subprocess.run([sys.executable, "-c", code, *args], env=env, timeout=timeout,
                          capture_output=True, text=True)


def tree(root):
    """Every file and link below root with its content."""
    found = {}
    for base, dirs, files in os.walk(root):
        for name in files + dirs:
            path = os.path.join(base, name)
            if os.path.islink(path):
                found[path] = ("link", os.readlink(path))
            elif os.path.isfile(path):
                with open(path, "rb") as handle:
                    found[path] = ("file", handle.read())
    return found
