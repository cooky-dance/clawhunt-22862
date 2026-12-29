"""The state of one request and of each of its choices."""

from dataclasses import dataclass, field

from .schema import Params


@dataclass
class Choice:
    """One of the outputs generated for a request."""

    index: int
    seed: int
    output: list = field(default_factory=list)
    generated: int = 0
    state: object = None
    finish_reason: str = None
    delivered: int = 0
    logprobs: list = None

    def view(self) -> dict:
        return {"tokens": self.output, "logprobs": self.logprobs,
                "finish_reason": self.finish_reason}


@dataclass
class Request:
    id: str
    tenant: str
    params: Params
    prompt: list
    reserved: int
    status: str = "queued"
    choices: list = field(default_factory=list)
    cached: int = 0
    done: int = 0
    state: object = None

    def __post_init__(self) -> None:
        self.choices = [Choice(index, self.params.seed) for index in range(self.params.n)]
        if self.params.logprobs:
            for choice in self.choices:
                choice.logprobs = []

    @property
    def generated(self) -> int:
        return sum(choice.generated for choice in self.choices)

    def open_choices(self) -> list:
        return [choice for choice in self.choices if choice.finish_reason is None]

    def usage(self) -> dict:
        return {"prompt_tokens": len(self.prompt), "completion_tokens": self.generated,
                "cached_tokens": self.cached}
