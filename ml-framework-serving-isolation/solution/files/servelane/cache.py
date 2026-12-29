"""Cache of prompt prefix states, one LRU per tenant."""

import hashlib
from collections import OrderedDict


class PrefixCache:
    def __init__(self, tenants: list, block_size: int, capacity: int) -> None:
        self.block_size = block_size
        self.capacity = capacity
        self._entries = {tenant: OrderedDict() for tenant in tenants}

    def _key(self, weights: tuple, prompt: list, end: int) -> tuple:
        """Identify a block by the adapter weights and the whole prefix."""
        return weights, hashlib.sha256(bytes(prompt[:end])).digest()

    def lookup(self, tenant: str, weights: tuple, prompt: list) -> tuple:
        """Return the number of cached tokens and the state after them."""
        entries = self._entries[tenant]
        size = self.block_size
        cached, state = 0, None
        # The range stops before the whole prompt: its last token is computed.
        for end in range(size, len(prompt), size):
            key = self._key(weights, prompt, end)
            if key not in entries:
                break
            entries.move_to_end(key)
            cached, state = end, entries[key]
        return cached, state

    def store(self, tenant: str, weights: tuple, prompt: list, start: int,
              states: list) -> None:
        """Add the blocks completed by computing the tokens from `start` on."""
        entries = self._entries[tenant]
        size = self.block_size
        for end in range(start - start % size + size, start + len(states) + 1, size):
            key = self._key(weights, prompt, end)
            entries[key] = states[end - start - 1]
            entries.move_to_end(key)
            while len(entries) > self.capacity:
                entries.popitem(last=False)
