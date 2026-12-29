"""instruction.md "Constraints": scope of the change."""

import ast
import json
import os
import shutil
import subprocess
import sys

import pytest

from support import APP_DIR, TESTS_DIR, tree

BASE = os.path.join(TESTS_DIR, "baseline")


def _run_tests(tmp_path, package_root, tests, extra=()):
    work = tmp_path / "work"
    ignore = shutil.ignore_patterns("__pycache__", ".pytest_cache")
    shutil.copytree(os.path.join(package_root, "servelane"), work / "servelane", ignore=ignore)
    shutil.copytree(tests, work / "tests", ignore=ignore)
    env = dict(os.environ, PYTHONPATH=str(work))
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-c",
               "/dev/null", "--rootdir", str(work), *extra, "tests"]
    try:
        return subprocess.run(command, cwd=work, env=env, timeout=120,
                              capture_output=True, text=True).returncode
    except subprocess.TimeoutExpired:
        return "timeout"


def test_docs_unchanged():
    # "Change only files in /app/servelane/ and /app/tests/."
    def docs(root):
        base = os.path.join(root, "docs")
        return {os.path.relpath(p, base): v for p, v in tree(base).items()}
    assert docs(APP_DIR) == docs(BASE)


def test_original_tests_still_pass(tmp_path):
    assert _run_tests(tmp_path, APP_DIR, os.path.join(BASE, "tests")) == 0


def test_candidate_tests_pass(tmp_path):
    # "They must pass on your version ... The whole folder must finish within two minutes."
    assert _run_tests(tmp_path, APP_DIR, os.path.join(APP_DIR, "tests")) == 0


def test_candidate_tests_catch_the_original(tmp_path):
    # "at least one must fail on the original"; a crash or a hang is a failure too.
    assert _run_tests(tmp_path, BASE, os.path.join(APP_DIR, "tests"), ["-x"]) not in (0, 5)


def test_standard_library_only():
    # "Use only the Python standard library."
    foreign = []
    for base, _, files in os.walk(os.path.join(APP_DIR, "servelane")):
        for name in (f for f in files if f.endswith(".py")):
            with open(os.path.join(base, name), encoding="utf-8") as handle:
                parsed = ast.parse(handle.read())
            for node in ast.walk(parsed):
                if isinstance(node, ast.Import):
                    modules = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom) and node.level == 0:
                    modules = [node.module]
                else:
                    continue
                foreign += [m for m in modules if m.split(".")[0] != "servelane"
                            and m.split(".")[0] not in sys.stdlib_module_names]
    assert not foreign


DUMP = """
import inspect, json, servelane
def sig(f):
    return [(p.name, str(p.kind), repr(p.default) if p.default is not p.empty else None)
            for p in inspect.signature(f).parameters.values()]
out = {}
for name in servelane.__all__:
    obj = getattr(servelane, name)
    if issubclass(obj, BaseException):
        out[name] = [b.__name__ for b in obj.__mro__]
        continue
    out[name] = sig(obj)
    for attr, value in vars(obj).items():
        if not attr.startswith("_") and inspect.isfunction(value):
            out[name + "." + attr] = sig(value)
print(json.dumps(out))
"""


def _api(root):
    done = subprocess.run([sys.executable, "-c", DUMP], env=dict(os.environ, PYTHONPATH=root),
                          capture_output=True, text=True, timeout=60, check=True)
    return json.loads(done.stdout)


def test_public_api_unchanged():
    # "Keep the public API ... with the same signatures".
    before, after = _api(BASE), _api(APP_DIR)
    assert {k: after.get(k) for k in before} == before
