"""Building and running batches."""

from .adapters import AdapterStore
from .backend import Chunk
from .cache import PrefixCache
from .limits import EOS, MAX_RUNNING
from .queues import WaitQueue
from .request import Choice, Request
from .sampler import adjust, penalise, pick, share
from .stops import match_length


class Scheduler:
    def __init__(self, backend: object, cache: PrefixCache, adapters: AdapterStore,
                 batch_tokens: int, finish) -> None:
        self.backend = backend
        self.cache = cache
        self.adapters = adapters
        self.batch_tokens = batch_tokens
        self.finish = finish
        self.queue = WaitQueue()
        self.running = []

    def add(self, request: Request) -> None:
        self.queue.add(request)

    def _admit(self) -> None:
        while self.queue and len(self.running) < MAX_RUNNING * 4:
            request = self.queue.pop()
            cached, state = self.cache.lookup(request.params.adapter, request.prompt)
            request.status = "running"
            request.cached = request.done = cached
            request.state = state if cached else self.backend.initial_state()
            self.running.append(request)

    def _weights(self, request: Request) -> tuple:
        if request.params.adapter is None:
            return (0,) * 8
        return self.adapters.get(request.tenant, request.params.adapter)

    def _chunks(self) -> list:
        budget = self.batch_tokens
        work = []
        for request in self.running:
            weights = self._weights(request)
            if request.done >= len(request.prompt):
                for choice in request.open_choices():
                    chunk = Chunk(choice.state, (choice.output[-1],), weights)
                    work.append((request, choice, chunk))
                    budget -= 1
            elif budget > 0:
                tokens = tuple(request.prompt[request.done:request.done + budget])
                budget -= len(tokens)
                work.append((request, None, Chunk(request.state, tokens, weights)))
        return work

    def step(self) -> bool:
        self._admit()
        if not self.running:
            return False
        work = self._chunks()
        results = self.backend.forward([chunk for _, _, chunk in work])
        for (request, choice, chunk), states in zip(work, results):
            if choice is None:
                self._advance_prompt(request, chunk, states)
            else:
                choice.state = states[-1]
                self._emit(request, choice)
        return True

    def _advance_prompt(self, request: Request, chunk: Chunk, states: list) -> None:
        request.state = states[-1]
        size = self.cache.block_size
        for index, state in enumerate(states):
            end = request.done + index + 1
            if end % size == 0:
                self.cache.store(request.params.adapter, request.prompt, end, state)
        request.done += len(chunk.tokens)
        if request.done < len(request.prompt):
            return
        for choice in request.choices:
            choice.state = request.state
            self._emit(request, choice)

    def _emit(self, request: Request, choice: Choice) -> None:
        params = request.params
        scores = adjust(self.backend.scores(choice.state), params.logit_bias, params.top_k)
        penalise(scores, choice.output, params.repetition_penalty,
                 choice.generated >= params.min_tokens)
        token = pick(scores, params.temperature, choice.seed, choice.generated)
        choice.generated += 1
        if params.logprobs:
            choice.logprobs.append(share(scores, token))
        if token == EOS:
            self._end(request, choice, "stop")
            return
        choice.output.append(token)
        matched = match_length(choice.output, params.stop)
        if matched:
            del choice.output[-matched:]
            self._end(request, choice, "stop")
        elif choice.generated >= params.max_tokens:
            self._end(request, choice, "length")

    def _end(self, request: Request, choice: Choice, reason: str) -> None:
        choice.finish_reason = reason
        if request in self.running:
            self.running.remove(request)
            self.finish(request, reason)

    def drop(self, request: Request) -> None:
        self.queue.discard(request)
        if request in self.running:
            self.running.remove(request)
