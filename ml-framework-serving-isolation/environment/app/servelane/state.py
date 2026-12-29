"""Persistence of the remaining budgets."""

import json
import os


def load(path: str) -> dict:
    if not path or not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except ValueError:
        return {}


def save(path: str, remaining: dict) -> None:
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(remaining, handle)
