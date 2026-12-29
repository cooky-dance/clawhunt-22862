"""Token budgets and the statement of charges."""

from collections import deque

from .errors import QuotaError
from .limits import MAX_STATEMENT


class Ledger:
    def __init__(self, tenants: list) -> None:
        self.budget = {tenant.name: tenant.budget for tenant in tenants}
        self.remaining = dict(self.budget)
        self._entries = deque(maxlen=MAX_STATEMENT)

    def reserve(self, tenant: str, amount: int) -> None:
        """Set aside the most that a request can cost."""
        if amount > self.remaining[tenant]:
            raise QuotaError(f"need {amount}, have {self.remaining[tenant]}")
        self.remaining[tenant] = self.remaining[tenant] - amount

    def settle(self, tenant: str, reserved: int, charge: int) -> None:
        """Replace a reservation with what the request cost."""
        self.remaining[tenant] += reserved - charge

    def record(self, tenant: str, request_id: str, reason: str, charge: int) -> None:
        """Add one finished request to the statement."""
        self._entries.append({"request_id": request_id, "finish_reason": reason,
                              "charge": charge})

    def statement(self, tenant: str) -> list:
        """The most recent charges, oldest first."""
        return list(self._entries)
