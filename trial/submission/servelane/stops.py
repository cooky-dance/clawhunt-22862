"""Stop sequences."""


def match_length(output: list, stops: list) -> int:
    """Length of the longest stop sequence that the output ends with, or 0."""
    return max((len(stop) for stop in stops if output[-len(stop):] == stop), default=0)


def held_back(output: list, stops: list) -> int:
    """Length of the longest suffix that may still turn into a stop sequence."""
    longest = 0
    for stop in stops:
        for size in range(min(len(stop) - 1, len(output)), longest, -1):
            if output[-size:] == stop[:size]:
                longest = size
                break
    return longest
