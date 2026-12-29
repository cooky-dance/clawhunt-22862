"""Collects the mechanical evidence that RUBRIC.md refers to.

usage: python rubric_check.py ORIGINAL_APP CANDIDATE_APP

Prints JSON. It reads source files only and never imports the candidate.
"""

import ast
import json
import pathlib
import sys

LIMIT_VALUES = {256, 4096, 65536, 65535, 1024, 1000, 64, 32, 16, 8, 4}
BROAD = {"Exception", "BaseException"}


def files(root: pathlib.Path) -> dict:
    return {p.relative_to(root).as_posix(): p.read_bytes().replace(b"\r\n", b"\n")
            for p in sorted(root.rglob("*"))
            if p.is_file() and not {"__pycache__", ".pytest_cache"} & set(p.parts)}


def names(node: ast.expr) -> list:
    nodes = node.elts if isinstance(node, ast.Tuple) else [node]
    return [n.attr if isinstance(n, ast.Attribute) else getattr(n, "id", "?") for n in nodes]


def scan_package(path: str, tree: ast.AST, found: dict) -> None:
    for node in ast.walk(tree):
        where = f"{path}:{getattr(node, 'lineno', 0)}"
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            length = node.end_lineno - node.lineno + 1
            if length > 60:
                found["functions_over_60_lines"].append(f"{where} {node.name} ({length})")
            args = node.args.posonlyargs + node.args.args + node.args.kwonlyargs
            missing = [a.arg for a in args if a.annotation is None and a.arg not in ("self", "cls")]
            found["functions_total"] += 1
            if missing or (node.returns is None and node.name != "__init__"):
                found["functions_not_fully_annotated"].append(f"{where} {node.name}")
        elif isinstance(node, ast.ExceptHandler):
            if node.type is None or BROAD & set(names(node.type)):
                found["broad_except"].append(where)
            if all(isinstance(s, ast.Pass) for s in node.body):
                found["except_pass"].append(where)
        elif isinstance(node, ast.Call) and getattr(node.func, "id", "") in ("print", "breakpoint"):
            found["debug_calls"].append(where)
        elif (isinstance(node, ast.Constant) and type(node.value) is int
              and node.value in LIMIT_VALUES and not path.endswith("limits.py")):
            found["limit_literal_candidates"].append(f"{where} {node.value}")


def scan_tests(path: str, tree: ast.AST, found: dict) -> None:
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        called = getattr(node.func, "attr", getattr(node.func, "id", ""))
        if called == "raises" and node.args:
            found["test_raises"].append(f"{path}:{node.lineno} {'|'.join(names(node.args[0]))}")
        elif called == "sleep":
            found["test_sleeps"].append(f"{path}:{node.lineno}")


def main(original: str, candidate: str) -> None:
    before, after = files(pathlib.Path(original)), files(pathlib.Path(candidate))
    found = {key: [] for key in (
        "functions_over_60_lines", "functions_not_fully_annotated", "broad_except",
        "except_pass", "debug_calls", "limit_literal_candidates", "test_raises", "test_sleeps")}
    found["functions_total"] = 0
    for path, data in after.items():
        if path.endswith(".py") and path.startswith("servelane/"):
            scan_package(path, ast.parse(data), found)
        elif path.endswith(".py") and path.startswith("tests/"):
            scan_tests(path, ast.parse(data), found)
    found["changed"] = [p for p in after if p in before and after[p] != before[p]]
    found["added"] = [p for p in after if p not in before]
    found["removed"] = [p for p in before if p not in after]
    print(json.dumps(found, indent=1))


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
