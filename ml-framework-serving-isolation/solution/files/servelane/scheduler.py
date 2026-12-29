"""Queues of the tenants and the building of batches."""

from .backend import Chunk
from .cache import PrefixCache
from .limits import MAX_RUNNING
from .request import Request
from .runner import Work


def _rank(request: Request) -> int:
    """Sort key: higher priority first; sorting is stable, so then acceptance order."""
    return -request.params.priority


def _shares(needs: dict, batch_tokens: int) -> dict:
    """Positions of each tenant: a guaranteed share, then whatever is left."""
    floor = batch_tokens // len(needs)
    shares = {tenant: min(need, floor) for tenant, need in needs.items()}
    left = batch_tokens - sum(shares.values())
    for tenant, need in needs.items():
        extra = min(need - shares[tenant], left)
        shares[tenant] += extra
        left -= extra
    return shares


def _tenant_work(requests: list, share: int) -> list:
    """Every generating choice gets a position; prompts share the rest by rank."""
    share -= sum(request.need() for request in requests if not request.computing_prompt())
    work = []
    for request in sorted(requests, key=_rank):
        if not request.computing_prompt():
            for choice in request.open_choices():
                chunk = Chunk(choice.state, (choice.generated[-1],), request.weights)
                work.append(Work(request, choice, chunk))
        elif share > 0:
            tokens = tuple(request.prompt[request.done:request.done + share])
            share -= len(tokens)
            work.append(Work(request, None, Chunk(request.state, tokens, request.weights)))
    return work


class Scheduler:
    """Holds the unfinished requests; the engine lock guards it."""

    def __init__(self, tenants: list, batch_tokens: int, cache: PrefixCache,
                 initial_state: object) -> None:
        self.batch_tokens = batch_tokens
        self.cache = cache
        self.initial_state = initial_state
        # Both lists are kept in the order of acceptance.
        self._queued = {tenant: [] for tenant in tenants}
        self._running = {tenant: [] for tenant in tenants}

    def add(self, request: Request) -> None:
        self._queued[request.tenant].append(request)

    def discard(self, request: Request) -> None:
        for requests in (self._queued[request.tenant], self._running[request.tenant]):
            if request in requests:
                requests.remove(request)

    def idle(self) -> bool:
        return not any(self._queued.values()) and not any(self._running.values())

    def admit(self) -> None:
        for tenant, queue in self._queued.items():
            running = self._running[tenant]
            while queue and len(running) < MAX_RUNNING:
                request = min(queue, key=_rank)
                queue.remove(request)
                cached, state = self.cache.lookup(tenant, request.weights, request.prompt)
                request.status = "running"
                request.cached = request.done = cached
                request.state = state if cached else self.initial_state
                running.append(request)
                running.sort(key=lambda item: item.sequence)

    def plan(self) -> list:
        """The work of one step."""
        needs = {tenant: sum(request.need() for request in requests)
                 for tenant, requests in self._running.items() if requests}
        if not needs:
            return []
        work = []
        for tenant, share in _shares(needs, self.batch_tokens).items():
            work += _tenant_work(self._running[tenant], share)
        return work

    def cache_prompt(self, work: Work, states: list) -> None:
        """Keep the prompt blocks that a chunk completed."""
        if work.choice is None:
            request = work.request
            self.cache.store(request.tenant, request.weights, request.prompt,
                             request.done, states)
