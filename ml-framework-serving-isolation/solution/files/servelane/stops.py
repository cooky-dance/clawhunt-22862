"""Stop sequences."""


def match_length(output: list, stops: list) -> int:
    """Length of the longest stop sequence that the output ends with, or 0."""
    return max((len(stop) for stop in stops if output[-len(stop):] == stop), default=0)


def held_length(output: list, stops: list) -> int:
    """Length of the longest suffix that is a proper prefix of a stop sequence."""
    held = 0
    for stop in stops:
        for size in range(min(len(stop) - 1, len(output)), held, -1):
            if output[-size:] == stop[:size]:
                held = size
                break
    return held
