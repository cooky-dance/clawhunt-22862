"""Usage counters."""

_NAMES = ("submitted", "finished", "prompt_tokens", "completion_tokens", "cached_tokens")


class Metrics:
    def __init__(self, tenants: list) -> None:
        self._counts = {tenant: dict.fromkeys(_NAMES, 0) for tenant in tenants}

    def submitted(self, tenant: str) -> None:
        self._counts[tenant]["submitted"] += 1

    def finished(self, tenant: str, usage: dict) -> None:
        counts = self._counts[tenant]
        counts["finished"] += 1
        for name, value in usage.items():
            counts[name] += value

    def snapshot(self, tenant: str) -> dict:
        return dict(self._counts[tenant])
