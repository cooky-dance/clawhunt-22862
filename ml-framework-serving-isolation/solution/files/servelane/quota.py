"""Token budgets and the statement of charges. The engine lock guards them."""

from collections import deque

from .errors import QuotaError
from .limits import MAX_STATEMENT


class Ledger:
    def __init__(self, tenants: list, saved: dict) -> None:
        self.budget = {tenant.name: tenant.budget for tenant in tenants}
        self.remaining = {name: min(budget, saved.get(name, budget))
                          for name, budget in self.budget.items()}
        self._entries = {name: deque(maxlen=MAX_STATEMENT) for name in self.budget}

    def check(self, tenant: str, amount: int) -> None:
        if amount > self.remaining[tenant]:
            raise QuotaError("the request does not fit in the remaining budget")

    def reserve(self, tenant: str, amount: int) -> None:
        """Set aside the most that a request can cost."""
        self.check(tenant, amount)
        self.remaining[tenant] -= amount

    def settle(self, tenant: str, reserved: int, request_id: str, reason: str,
               charge: int) -> None:
        """Replace a reservation with what the request cost and record it."""
        self.remaining[tenant] += reserved - charge
        self._entries[tenant].append(
            {"request_id": request_id, "finish_reason": reason, "charge": charge})

    def statement(self, tenant: str) -> list:
        """The most recent charges, oldest first."""
        return [dict(entry) for entry in self._entries[tenant]]
