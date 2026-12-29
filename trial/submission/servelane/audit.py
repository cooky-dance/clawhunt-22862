"""Append-only event log."""

import contextlib
import json
import os
import stat
import threading


class AuditLog:
    def __init__(self, path: str = None) -> None:
        self.path = path
        self._lock = threading.Lock()

    def write(self, event: str, **fields) -> None:
        """Append one line. A log that cannot be written is ignored."""
        if not self.path:
            return
        line = (json.dumps({"event": event, **fields}) + "\n").encode("ascii")
        with self._lock, contextlib.suppress(OSError, ValueError):
            self._append(line)

    def _append(self, line: bytes) -> None:
        flags = (os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0)
                 | getattr(os, "O_NONBLOCK", 0))
        descriptor = os.open(self.path, flags, 0o666)
        try:
            before = os.fstat(descriptor)
            try:
                view = memoryview(line)
                while view:
                    written = os.write(descriptor, view)
                    if not written:
                        raise OSError("nothing written")
                    view = view[written:]
            except OSError:
                # Do not leave half a line that would spoil the next one.
                if stat.S_ISREG(before.st_mode):
                    os.ftruncate(descriptor, before.st_size)
                raise
        finally:
            os.close(descriptor)
