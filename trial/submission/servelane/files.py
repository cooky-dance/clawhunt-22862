"""Writing files safely."""

import contextlib
import os
import tempfile


def replace_file(path: str, data: bytes) -> None:
    """Atomically put a new file with the data at the path.

    Whatever was at the path (also a link) is replaced, never written through. On
    failure nothing changes and no new file is left.
    """
    descriptor, temporary = tempfile.mkstemp(prefix=".tmp-", dir=os.path.dirname(path) or ".")
    try:
        try:
            view = memoryview(data)
            while view:
                view = view[os.write(descriptor, view):]
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.remove(temporary)
        raise
