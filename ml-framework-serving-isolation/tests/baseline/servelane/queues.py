"""Order of the requests that wait for a running slot."""

from .request import Request


class WaitQueue:
    """Waiting requests, highest priority first, then in submission order."""

    def __init__(self) -> None:
        self._waiting = []

    def __len__(self) -> int:
        return len(self._waiting)

    def add(self, request: Request) -> None:
        self._waiting.append(request)
        self._waiting.sort(key=lambda item: (item.params.priority, item.id))

    def pop(self) -> Request:
        return self._waiting.pop(0)

    def discard(self, request: Request) -> None:
        if request in self._waiting:
            self._waiting.remove(request)
