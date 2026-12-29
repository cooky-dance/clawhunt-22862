"""Uploaded adapters, private to their tenant."""

import contextlib
import hashlib
import os
import stat
import threading

from .errors import NotFoundError, RequestError
from .fsio import atomic_write
from .limits import ADAPTER_WEIGHTS, MAX_ADAPTER_BYTES, MAX_ADAPTERS, MAX_WEIGHT
from .schema import adapter_name
from .strictjson import load_object

_SUFFIX = ".json"


def _decode(data: bytes) -> tuple:
    value = load_object(data, MAX_ADAPTER_BYTES, "adapter file")
    weights = value.get("weights")
    if set(value) != {"weights"} or type(weights) is not list \
            or len(weights) != ADAPTER_WEIGHTS:
        raise RequestError("an adapter file holds exactly eight weights")
    if any(type(w) is not int or not 0 <= w <= MAX_WEIGHT for w in weights):
        raise RequestError(f"weights must be integers from 0 to {MAX_WEIGHT}")
    return tuple(weights)


def _prefix(tenant: str) -> str:
    """A file name prefix that is safe for any tenant name."""
    return hashlib.sha256(tenant.encode("utf-8", "surrogatepass")).hexdigest()[:32] + "."


def _read_regular(path: str) -> bytes:
    """Contents of a regular file; None for links and everything else."""
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            return None
        with open(path, "rb") as handle:
            return handle.read(MAX_ADAPTER_BYTES + 1)
    except FileNotFoundError:
        return None


class AdapterStore:
    def __init__(self, tenants: list, directory: str = None) -> None:
        self.directory = None if directory is None else os.fspath(directory)
        self._weights = {tenant: {} for tenant in tenants}
        self._lock = threading.Lock()
        if self.directory is not None:
            # A directory that cannot be made shows up as OSError on registration.
            with contextlib.suppress(OSError):
                os.makedirs(self.directory, exist_ok=True)
            if os.path.isdir(self.directory):
                self._load()

    def _load(self) -> None:
        owners = {_prefix(tenant): tenant for tenant in self._weights}
        for entry in os.listdir(self.directory):
            prefix, rest = entry[:33], entry[33:]
            if prefix not in owners or not rest.endswith(_SUFFIX):
                continue
            data = _read_regular(os.path.join(self.directory, entry))
            if data is None:
                continue
            # Files that the library cannot have written are ignored.
            with contextlib.suppress(RequestError):
                name = adapter_name(rest[:-len(_SUFFIX)])
                self._weights[owners[prefix]][name] = _decode(data)

    def _path(self, tenant: str, name: str) -> str:
        return os.path.join(self.directory, _prefix(tenant) + name + _SUFFIX)

    def register(self, tenant: str, name: str, data: bytes) -> None:
        adapter_name(name)
        weights = _decode(data)
        with self._lock:
            owned = self._weights[tenant]
            if name not in owned and len(owned) >= MAX_ADAPTERS:
                raise RequestError(f"at most {MAX_ADAPTERS} adapters")
            if self.directory is not None:
                atomic_write(self._path(tenant, name), bytes(data))
            owned[name] = weights

    def remove(self, tenant: str, name: str) -> None:
        adapter_name(name)
        with self._lock:
            self.get(tenant, name)
            if self.directory is not None:
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(self._path(tenant, name))
            del self._weights[tenant][name]

    def names(self, tenant: str) -> list:
        # Not under the lock, which is held while files are written.
        return sorted(self._weights[tenant].copy())

    def get(self, tenant: str, name: str) -> tuple:
        weights = self._weights[tenant].get(name)
        if weights is None:
            raise NotFoundError("no such adapter")
        return weights
