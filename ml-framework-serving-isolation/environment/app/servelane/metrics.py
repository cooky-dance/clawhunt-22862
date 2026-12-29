"""Usage counters."""

from collections import Counter


class Metrics:
    def __init__(self) -> None:
        self._counts = Counter()

    def submitted(self, tenant: str) -> None:
        self._counts["submitted"] += 1

    def finished(self, tenant: str, usage: dict) -> None:
        self._counts["finished"] += 1
        self._counts.update(usage)

    def snapshot(self, tenant: str) -> dict:
        names = ("submitted", "finished", "prompt_tokens", "completion_tokens",
                 "cached_tokens")
        return {name: self._counts[name] for name in names}
