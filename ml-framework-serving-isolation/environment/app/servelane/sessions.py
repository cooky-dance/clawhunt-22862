"""Conversation histories."""

from .errors import NotFoundError, RequestError
from .limits import MAX_PROMPT_TOKENS, MAX_SESSIONS


class Sessions:
    def __init__(self) -> None:
        self._history = {}

    def prompt(self, tenant: str, name: str, turn: list) -> list:
        """The prompt of a new turn: the history of the session followed by the turn."""
        if name not in self._history:
            if len(self._history) > MAX_SESSIONS:
                raise RequestError("too many sessions")
            self._history[name] = []
        prompt = self._history[name]
        if len(turn) > MAX_PROMPT_TOKENS:
            raise RequestError("the session is too long")
        prompt.extend(turn)
        return prompt

    def history(self, tenant: str, name: str) -> list:
        """What the session has said and heard so far."""
        if name not in self._history:
            raise NotFoundError(f"no session {name!r}")
        return self._history[name]

    def commit(self, tenant: str, name: str, output: list) -> None:
        """Remember the answer of a finished turn."""
        self._history.setdefault(name, []).extend(output)

    def end(self, tenant: str, name: str) -> None:
        if name not in self._history:
            raise NotFoundError(f"no session {name!r}; known: {sorted(self._history)}")
        del self._history[name]
