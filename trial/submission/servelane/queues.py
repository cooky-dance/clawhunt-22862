"""The requests of one tenant that wait or run."""

from .limits import MAX_RUNNING
from .request import Request


class TenantQueue:
    def __init__(self) -> None:
        self.waiting = []
        self.running = []

    def admit(self) -> list:
        """Move waiting requests into free running slots and return them."""
        free = MAX_RUNNING - len(self.running)
        self.waiting.sort(key=lambda request: request.rank)
        admitted, self.waiting = self.waiting[:free], self.waiting[free:]
        self.running.extend(admitted)
        self.running.sort(key=lambda request: request.rank)
        return admitted

    def discard(self, request: Request) -> None:
        for group in (self.waiting, self.running):
            if request in group:
                group.remove(request)
