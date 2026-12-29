"""Append-only event log. The caller serializes writes."""

import json
import os


class AuditLog:
    def __init__(self, path: str = None) -> None:
        self.path = path
        self._torn = False

    def write(self, event: str, **fields) -> None:
        if self.path is None:
            return
        line = json.dumps({"event": event, **fields}).encode("ascii") + b"\n"
        if self._torn:
            # Start a new line after one that was only partly written.
            line = b"\n" + line
        try:
            self._append(line)
        except OSError:
            # A log that cannot be written never changes the outcome of a call.
            pass

    def _append(self, line: bytes) -> None:
        handle = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
        try:
            view = memoryview(line)
            while view:
                view = view[os.write(handle, view):]
                self._torn = bool(view)
        finally:
            os.close(handle)
