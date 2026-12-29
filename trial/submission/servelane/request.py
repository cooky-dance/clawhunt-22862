"""The state of one request and of each of its choices."""

from dataclasses import dataclass, field

from .schema import Params
from .stops import held_back


@dataclass(eq=False)
class Choice:
    """One of the outputs generated for a request."""

    seed: int
    stop: list
    output: list = field(default_factory=list)   # also the tokens still held back
    logprobs: list = None
    generated: int = 0
    state: object = None
    finish_reason: str = None
    delivered: int = 0

    def visible(self) -> int:
        """How many tokens of the output the tenant may see."""
        if self.finish_reason in ("stop", "length"):
            return len(self.output)
        return len(self.output) - held_back(self.output, self.stop)

    def view(self) -> dict:
        end = self.visible()
        return {"tokens": self.output[:end],
                "logprobs": None if self.logprobs is None else self.logprobs[:end],
                "finish_reason": self.finish_reason}


@dataclass(eq=False)
class Request:
    id: str
    tenant: str
    params: Params
    prompt: list
    weights: tuple
    reserved: int
    order: int
    status: str = "queued"
    finish_reason: str = None
    choices: list = field(default_factory=list)
    cached: int = 0
    done: int = 0
    state: object = None
    keys: list = None

    def __post_init__(self) -> None:
        params = self.params
        self.choices = [Choice((params.seed + index) % 2 ** 32, params.stop,
                               logprobs=[] if params.logprobs else None)
                        for index in range(params.n)]

    @property
    def rank(self) -> tuple:
        """Sort key: highest priority first, then in the order of acceptance."""
        return (-self.params.priority, self.order)

    @property
    def generated(self) -> int:
        return sum(choice.generated for choice in self.choices)

    def open_choices(self) -> list:
        return [choice for choice in self.choices if choice.finish_reason is None]

    def need(self) -> int:
        """Positions that the request could use in the next step."""
        if self.done < len(self.prompt):
            return len(self.prompt) - self.done
        return len(self.open_choices())

    def usage(self) -> dict:
        return {"prompt_tokens": len(self.prompt), "completion_tokens": self.generated,
                "cached_tokens": self.cached}
