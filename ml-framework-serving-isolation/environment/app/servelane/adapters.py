"""Uploaded adapters."""

import io
import json
import os
import pickle

from .errors import NotFoundError, RequestError
from .limits import ADAPTER_WEIGHTS


def _decode(data: bytes) -> tuple:
    try:
        if data[:1] == b"\x80":
            obj = pickle.load(io.BytesIO(data))
        else:
            obj = json.loads(data)
        weights = tuple(int(w) for w in obj["weights"])
    except Exception as exc:
        raise RequestError(f"bad adapter file: {exc}") from exc
    if len(weights) != ADAPTER_WEIGHTS:
        raise RequestError("an adapter needs eight weights")
    return weights


class AdapterStore:
    def __init__(self, directory: str = None) -> None:
        self.directory = directory
        self._weights = {}
        if directory and os.path.isdir(directory):
            for entry in os.listdir(directory):
                with open(os.path.join(directory, entry), "rb") as handle:
                    self._weights[entry] = _decode(handle.read())

    def names(self) -> list:
        return sorted(self._weights)

    def register(self, tenant: str, name: str, data: bytes) -> None:
        self._weights[name] = _decode(data)
        if self.directory:
            os.makedirs(self.directory, exist_ok=True)
            with open(os.path.join(self.directory, name), "wb") as handle:
                handle.write(data)

    def remove(self, tenant: str, name: str) -> None:
        self.get(tenant, name)
        del self._weights[name]
        if self.directory:
            os.remove(os.path.join(self.directory, name))

    def get(self, tenant: str, name: str) -> tuple:
        if name not in self._weights:
            raise NotFoundError(f"no adapter {name!r}; known: {sorted(self._weights)}")
        return self._weights[name]
