"""Usage counters of each tenant."""

from collections import Counter

_NAMES = ("submitted", "finished", "prompt_tokens", "completion_tokens", "cached_tokens")


class Metrics:
    def __init__(self, tenants: list) -> None:
        self._counts = {tenant: Counter() for tenant in tenants}

    def submitted(self, tenant: str) -> None:
        self._counts[tenant]["submitted"] += 1

    def finished(self, tenant: str, usage: dict) -> None:
        self._counts[tenant]["finished"] += 1
        self._counts[tenant].update(usage)

    def snapshot(self, tenant: str) -> dict:
        return {name: self._counts[tenant][name] for name in _NAMES}
