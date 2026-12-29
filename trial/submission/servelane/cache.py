"""Cache of prompt prefix states, separate for every tenant."""

import hashlib
from collections import OrderedDict


class PrefixCache:
    def __init__(self, tenants: list, block_size: int, capacity: int) -> None:
        self.block_size = block_size
        self.capacity = capacity
        self._entries = {tenant: OrderedDict() for tenant in tenants}

    def keys(self, weights: tuple, prompt: list) -> list:
        """One key per full block; each stands for the weights and the whole prefix."""
        if not self.capacity:
            return []
        size = self.block_size
        digest = hashlib.sha256(repr(weights).encode("ascii")).digest()
        result = []
        for end in range(size, len(prompt) + 1, size):
            digest = hashlib.sha256(digest + bytes(prompt[end - size:end])).digest()
            result.append(digest)
        return result

    def lookup(self, tenant: str, keys: list, length: int) -> tuple:
        """Return the number of cached tokens of a prompt and the state after them."""
        entries = self._entries[tenant]
        cached, state = 0, None
        for index, key in enumerate(keys):
            end = (index + 1) * self.block_size
            if end >= length or key not in entries:
                break
            entries.move_to_end(key)
            cached, state = end, entries[key]
        return cached, state

    def store(self, tenant: str, key: bytes, state: object) -> None:
        if not self.capacity:
            return
        entries = self._entries[tenant]
        entries[key] = state
        entries.move_to_end(key)
        while len(entries) > self.capacity:
            entries.popitem(last=False)
