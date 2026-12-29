"""The state of one request and of each of its choices."""

from dataclasses import dataclass, field

from .schema import Params


@dataclass(eq=False)
class Choice:
    """One of the outputs generated for a request."""

    seed: int
    generated: list = field(default_factory=list)
    shares: list = field(default_factory=list)  # one logprob per generated token
    visible: int = 0
    delivered: int = 0
    state: object = None
    finish_reason: str = None

    def output(self) -> list:
        return self.generated[:self.visible]

    def unread(self) -> list:
        """The output tokens that were not read before; marks them as read."""
        tokens = self.generated[self.delivered:self.visible]
        self.delivered = self.visible
        return tokens

    def view(self, logprobs: bool) -> dict:
        return {"tokens": self.output(),
                "logprobs": self.shares[:self.visible] if logprobs else None,
                "finish_reason": self.finish_reason}


@dataclass(eq=False)
class Request:
    """A request that was accepted and has not been released."""

    id: str
    tenant: str
    params: Params
    prompt: list  # the history of the session followed by the prompt field
    weights: tuple
    digest: bytes  # of the body, to recognise a retry
    sequence: int = 0  # order of acceptance
    status: str = "queued"
    finish_reason: str = None
    cached: int = 0
    done: int = 0
    state: object = None
    choices: list = field(init=False)

    def __post_init__(self) -> None:
        self.choices = [Choice((self.params.seed + index) % 2**32)
                        for index in range(self.params.n)]

    def reservation(self) -> int:
        return len(self.prompt) + self.params.n * self.params.max_tokens

    def generated(self) -> int:
        return sum(len(choice.generated) for choice in self.choices)

    def open_choices(self) -> list:
        return [choice for choice in self.choices if choice.finish_reason is None]

    def computing_prompt(self) -> bool:
        return self.done < len(self.prompt)

    def need(self) -> int:
        """Positions that the request can use in one step."""
        if self.computing_prompt():
            return len(self.prompt) - self.done
        return len(self.open_choices())

    def charge(self, reason: str) -> int:
        """What the request costs if it finishes now for this reason."""
        if reason == "error" or (reason == "cancelled" and self.status == "queued"):
            return 0
        return len(self.prompt) + self.generated()

    def end(self, reason: str) -> None:
        """Finish the request; choices that had ended keep their reason."""
        for choice in self.open_choices():
            choice.finish_reason = reason
        for choice in self.choices:
            choice.state = None
        self.status = "finished"
        self.finish_reason = reason
        self.state = None

    def usage(self) -> dict:
        return {"prompt_tokens": len(self.prompt), "completion_tokens": self.generated(),
                "cached_tokens": self.cached}
