"""Uploaded adapters and their files."""

import contextlib
import hashlib
import os
import stat
import threading

from . import schema
from .errors import NotFoundError, RequestError
from .files import replace_file
from .limits import MAX_ADAPTER_BYTES, MAX_ADAPTERS

_SUFFIX = ".adapter"
_PREFIX_LENGTH = 33


def _prefix(tenant: str) -> str:
    return hashlib.sha256(tenant.encode("utf-8", "surrogatepass")).hexdigest()[:32] + "."


def _read(path: str) -> bytes:
    """The content of a regular file, never through a symbolic link; else None."""
    if not stat.S_ISREG(os.lstat(path).st_mode):
        return None
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags), "rb") as handle:
        return handle.read(MAX_ADAPTER_BYTES + 1)


class AdapterStore:
    """The weights of every tenant's adapters.

    Files lie directly in the directory, so no link to a directory is ever followed,
    and they are replaced rather than written to, so no link to a file is either.
    """

    def __init__(self, tenants: list, directory: str, lock: threading.RLock) -> None:
        self.directory = os.fspath(directory) if directory else None
        self._weights = {tenant: {} for tenant in tenants}
        self._lock = lock                      # guards the dictionaries
        self._changes = threading.Lock()       # one change of the directory at a time
        if self.directory and os.path.isdir(self.directory):
            self._load()

    def _load(self) -> None:
        owners = {_prefix(tenant): tenant for tenant in self._weights}
        for entry in sorted(os.listdir(self.directory)):
            prefix, rest = entry[:_PREFIX_LENGTH], entry[_PREFIX_LENGTH:]
            if prefix not in owners or not rest.endswith(_SUFFIX):
                continue
            try:
                adapter = schema.name(rest[:-len(_SUFFIX)], "adapter")
                data = _read(os.path.join(self.directory, entry))
                if data is None:
                    continue
                weights = schema.parse_adapter(data)[1]
            except (OSError, RequestError):
                continue
            self._weights[owners[prefix]][adapter] = weights

    def _path(self, tenant: str, name: str) -> str:
        return os.path.join(self.directory, _prefix(tenant) + name + _SUFFIX)

    def names(self, tenant: str) -> list:
        with self._lock:
            return sorted(self._weights[tenant])

    def get(self, tenant: str, name: str) -> tuple:
        with self._lock:
            if name not in self._weights[tenant]:
                raise NotFoundError(f"no adapter {name!r}")
            return self._weights[tenant][name]

    def register(self, tenant: str, name: str, data: bytes) -> None:
        name = schema.name(name, "adapter")
        data, weights = schema.parse_adapter(data)
        with self._changes:
            with self._lock:
                owned = self._weights[tenant]
                if name not in owned and len(owned) >= MAX_ADAPTERS:
                    raise RequestError("too many adapters")
            if self.directory:
                self._write(self._path(tenant, name), data)
            with self._lock:
                self._weights[tenant][name] = weights

    def remove(self, tenant: str, name: str) -> None:
        name = schema.name(name, "adapter")
        with self._changes:
            self.get(tenant, name)
            if self.directory:
                with contextlib.suppress(FileNotFoundError):
                    os.remove(self._path(tenant, name))
            with self._lock:
                del self._weights[tenant][name]

    def _write(self, path: str, data: bytes) -> None:
        missing = []
        parent = os.path.abspath(self.directory)
        while not os.path.lexists(parent) and parent != os.path.dirname(parent):
            missing.append(parent)
            parent = os.path.dirname(parent)
        try:
            os.makedirs(self.directory, exist_ok=True)
            replace_file(path, data)
        except BaseException:
            for created in missing:
                with contextlib.suppress(OSError):
                    os.rmdir(created)
            raise
