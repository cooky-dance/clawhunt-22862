"""Applying the outcome of a step to a request. The caller holds the engine lock."""

from .limits import EOS
from .request import Request
from .runner import Drawn, Outcome
from .schema import Params
from .stops import held_length, match_length


def _emit(params: Params, drawn: Drawn) -> None:
    """Add a token to its choice and end the choice if it is complete."""
    choice, token = drawn.choice, drawn.token
    generated = choice.generated
    choice.state = drawn.state
    generated.append(token)
    choice.shares.append(drawn.share)
    if token == EOS:
        choice.visible = len(generated) - 1
        choice.finish_reason = "stop"
        return
    matched = match_length(generated, params.stop)
    if matched:
        choice.visible = len(generated) - matched
        choice.finish_reason = "stop"
    elif len(generated) >= params.max_tokens:
        choice.visible = len(generated)
        choice.finish_reason = "length"
    else:
        choice.visible = len(generated) - held_length(generated, params.stop)


def advance(request: Request, outcome: Outcome) -> bool:
    """Apply an outcome; True if all choices have now ended."""
    if outcome.state is not None:
        request.state, request.done = outcome.state, outcome.done
    for drawn in outcome.drawn:
        _emit(request.params, drawn)
    return not request.open_choices()
