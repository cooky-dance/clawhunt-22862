"""Stop sequences."""


def match_length(output: list, stops: list) -> int:
    """Length of the stop sequence that the output ends with, or 0."""
    for stop in stops:
        if output[-len(stop):] == stop:
            return len(stop)
    return 0
