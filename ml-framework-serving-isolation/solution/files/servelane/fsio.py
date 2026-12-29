"""Atomic replacement of files."""

import os
import tempfile


def _write_all(handle: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        view = view[os.write(handle, view):]


def atomic_write(path: str, data: bytes) -> None:
    """Replace the file at `path`; on OSError nothing has changed.

    A link at `path` is replaced, never written through.
    """
    directory = os.path.dirname(os.fspath(path)) or "."
    handle, temporary = tempfile.mkstemp(prefix=".tmp-", dir=directory)
    replaced = False
    try:
        try:
            _write_all(handle, data)
            os.fsync(handle)
        finally:
            os.close(handle)
        os.replace(temporary, path)
        replaced = True
    finally:
        if not replaced:
            os.unlink(temporary)
