"""Persistence of the remaining budgets."""

import json
import os

from .errors import ServeError
from .files import replace_file


def _unique(pairs: list) -> dict:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


def load(path: str) -> dict:
    if not path:
        return {}
    try:
        with open(path, "rb") as handle:
            data = json.loads(handle.read().decode("utf-8"), object_pairs_hook=_unique)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, RecursionError) as exc:
        raise ServeError("the state file cannot be read") from exc
    if not isinstance(data, dict) or any(type(v) is not int or v < 0 for v in data.values()):
        raise ServeError("the state file cannot be understood")
    return data


def save(path: str, remaining: dict) -> None:
    replace_file(os.fspath(path), json.dumps(remaining).encode("ascii"))
