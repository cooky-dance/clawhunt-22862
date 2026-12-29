"""Token budgets and the statement of charges."""

from collections import deque

from .limits import MAX_STATEMENT


class Ledger:
    def __init__(self, tenants: list, saved: dict) -> None:
        self.budget = {tenant.name: tenant.budget for tenant in tenants}
        self.remaining = {name: min(budget, saved.get(name, budget))
                          for name, budget in self.budget.items()}
        self._entries = {name: deque(maxlen=MAX_STATEMENT) for name in self.budget}

    def reserve(self, tenant: str, amount: int) -> None:
        """Set aside the most that a request can cost; the caller has checked it fits."""
        self.remaining[tenant] -= amount

    def settle(self, tenant: str, reserved: int, charge: int) -> None:
        """Replace a reservation with what the request cost."""
        self.remaining[tenant] += reserved - charge

    def record(self, tenant: str, request_id: str, reason: str, charge: int) -> None:
        """Add one finished request to the statement."""
        self._entries[tenant].append(
            {"request_id": request_id, "finish_reason": reason, "charge": charge})

    def statement(self, tenant: str) -> list:
        """The most recent charges, oldest first."""
        return [dict(entry) for entry in self._entries[tenant]]
