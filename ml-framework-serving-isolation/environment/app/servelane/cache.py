"""Cache of prompt prefix states."""

from collections import OrderedDict


class PrefixCache:
    def __init__(self, block_size: int, capacity: int) -> None:
        self.block_size = block_size
        self.capacity = capacity
        self._entries = OrderedDict()

    def lookup(self, adapter: str, prompt: list) -> tuple:
        """Return the number of cached tokens and the state after them."""
        size = self.block_size
        cached, state = 0, None
        for end in range(size, len(prompt) + 1, size):
            key = (adapter, tuple(prompt[end - size:end]))
            if key not in self._entries:
                break
            self._entries.move_to_end(key)
            cached, state = end, self._entries[key]
        return cached, state

    def store(self, adapter: str, prompt: list, end: int, state: object) -> None:
        key = (adapter, tuple(prompt[end - self.block_size:end]))
        self._entries[key] = state
        if len(self._entries) > self.capacity:
            self._entries.popitem(last=False)
