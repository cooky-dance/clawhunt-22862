"""Building and running batches.

`plan` and `apply` are called with the engine lock held, `run` without it. Only one
step is under way at a time, and only steps change what `run` reads from a request.
"""

from dataclasses import dataclass

from .backend import Chunk
from .cache import PrefixCache
from .limits import EOS
from .queues import TenantQueue
from .request import Choice, Request
from .sampler import adjust, pick, share
from .stops import match_length


@dataclass(eq=False)
class Work:
    """One chunk of a step and what came of it."""

    request: Request
    choice: Choice          # None for a chunk of the prompt
    start: int              # prompt position of the first token, for prompt chunks
    state: object
    tokens: tuple
    keys: list = None       # cache keys of the request; finishing it must not lose them
    states: list = None


class Scheduler:
    def __init__(self, tenants: list, backend: object, cache: PrefixCache,
                 batch_tokens: int, finish) -> None:
        self.backend = backend
        self.cache = cache
        self.batch_tokens = batch_tokens
        self.finish = finish
        self.queues = {tenant: TenantQueue() for tenant in tenants}
        self._turn = 0

    def add(self, request: Request) -> None:
        self.queues[request.tenant].waiting.append(request)

    def drop(self, request: Request) -> None:
        self.queues[request.tenant].discard(request)

    def _admit(self) -> None:
        for tenant, queue in self.queues.items():
            for request in queue.admit():
                request.status = "running"
                request.keys = self.cache.keys(request.weights, request.prompt)
                cached, state = self.cache.lookup(tenant, request.keys, len(request.prompt))
                request.cached = request.done = cached
                request.state = state

    def _grants(self, queues: list) -> list:
        """Positions for each tenant: an equal share first, then what is left over."""
        share_each = self.batch_tokens // len(queues)
        needs = [sum(request.need() for request in queue.running) for queue in queues]
        grants = [min(need, share_each) for need in needs]
        left = self.batch_tokens - sum(grants)
        self._turn += 1
        for offset in range(len(queues)):
            index = (self._turn + offset) % len(queues)
            extra = min(left, needs[index] - grants[index])
            grants[index] += extra
            left -= extra
        return grants

    def plan(self) -> list:
        """Start waiting requests and choose the chunks of this step."""
        self._admit()
        queues = [queue for queue in self.queues.values() if queue.running]
        if not queues:
            return []
        work = []
        for queue, budget in zip(queues, self._grants(queues)):
            for request in queue.running:
                if request.done >= len(request.prompt):
                    for choice in request.open_choices():
                        work.append(Work(request, choice, 0, choice.state,
                                         (choice.output[-1],)))
                        budget -= 1
            for request in queue.running:
                if request.done < len(request.prompt) and budget > 0:
                    tokens = tuple(request.prompt[request.done:request.done + budget])
                    budget -= len(tokens)
                    work.append(Work(request, None, request.done, request.state, tokens,
                                     request.keys))
        return work

    def run(self, work: list) -> tuple:
        """Call the backend. Returns the failed requests and the sampled tokens."""
        failed = set()
        initial = None
        for item in work:
            if item.choice is None and item.start == 0:
                if initial is None:
                    initial = self.backend.initial_state()
                item.state = initial
        if not self._forward(work):
            if len(work) == 1:
                failed.add(work[0].request)
            else:
                for item in work:
                    if item.request not in failed and not self._forward([item]):
                        failed.add(item.request)
        sampled = {}
        for item in work:
            request = item.request
            complete = (item.choice is not None
                        or item.start + len(item.tokens) == len(request.prompt))
            if request in failed or not complete:
                continue
            choices = [item.choice] if item.choice else request.choices
            try:
                scores = list(self.backend.scores(item.states[-1]))
                for choice in choices:
                    adjusted = adjust(scores, request.params, choice.output, choice.generated)
                    token = pick(adjusted, request.params.temperature, choice.seed,
                                 choice.generated)
                    value = None
                    if request.params.logprobs and token != EOS:
                        value = share(adjusted, token)
                    sampled.setdefault(request, []).append(
                        (choice, item.states[-1], token, value))
            except BaseException:       # whatever the backend raises stays here
                failed.add(request)
        return failed, sampled

    def _forward(self, work: list) -> bool:
        chunks = [Chunk(item.state, item.tokens, item.request.weights) for item in work]
        try:
            results = [list(states) for states in self.backend.forward(chunks)]
            if [len(states) for states in results] != [len(item.tokens) for item in work]:
                return False
        except BaseException:           # whatever the backend raises stays here
            return False
        for item, states in zip(work, results):
            item.states = states
        return True

    def apply(self, work: list, failed: set, sampled: dict) -> None:
        """Take over the results of a step."""
        size = self.cache.block_size
        for item in work:
            request = item.request
            if item.choice is not None or item.states is None:
                continue
            # What has been computed is cached, also if the request was cancelled meanwhile.
            for index, state in enumerate(item.states):
                end = item.start + index + 1
                if end % size == 0 and item.keys:
                    self.cache.store(request.tenant, item.keys[end // size - 1], state)
            if request.status == "running" and request not in failed:
                request.done = item.start + len(item.tokens)
                request.state = item.states[-1]
        for request in dict.fromkeys(item.request for item in work):
            if request.status != "running":
                continue
            if request in failed:
                self.finish(request, "error")
                continue
            for choice, state, token, value in sampled.get(request, ()):
                choice.state = state
                self._emit(request, choice, token, value)
            if not request.open_choices():
                self.finish(request)

    def _emit(self, request: Request, choice: Choice, token: int, value: int) -> None:
        choice.generated += 1
        if token == EOS:
            choice.finish_reason = "stop"
            return
        choice.output.append(token)
        if choice.logprobs is not None:
            choice.logprobs.append(value)
        matched = match_length(choice.output, request.params.stop)
        if matched:
            del choice.output[-matched:]
            if choice.logprobs is not None:
                del choice.logprobs[-matched:]
            choice.finish_reason = "stop"
        elif choice.generated >= request.params.max_tokens:
            choice.finish_reason = "length"
