"""Conversation histories, separate for every tenant."""

from .errors import NotFoundError, RequestError
from .limits import MAX_PROMPT_TOKENS, MAX_SESSIONS


class _Session:
    def __init__(self) -> None:
        self.history = []
        self.busy = False


class Sessions:
    def __init__(self, tenants: list) -> None:
        self._sessions = {tenant: {} for tenant in tenants}

    def prompt(self, tenant: str, name: str, turn: list, staged: set) -> list:
        """Check that a turn can be accepted and return its whole prompt.

        `staged` names the sessions of requests that are about to be accepted.
        """
        owned = self._sessions[tenant]
        session = owned.get(name)
        if name in staged or (session is not None and session.busy):
            raise RequestError("the session is busy")
        if session is None:
            new = sum(1 for other in staged if other not in owned)
            if len(owned) + new >= MAX_SESSIONS:
                raise RequestError("too many sessions")
        prompt = (session.history if session else []) + turn
        if len(prompt) > MAX_PROMPT_TOKENS:
            raise RequestError("the session is too long")
        return prompt

    def start(self, tenant: str, name: str) -> None:
        self._sessions[tenant].setdefault(name, _Session()).busy = True

    def finish(self, tenant: str, name: str, history: list = None) -> None:
        """End the turn; `history` is the new history if the turn succeeded."""
        session = self._sessions[tenant][name]
        session.busy = False
        if history is not None:
            session.history = history

    def history(self, tenant: str, name: str) -> list:
        """What the session has said and heard so far."""
        return list(self._get(tenant, name).history)

    def end(self, tenant: str, name: str) -> None:
        if self._get(tenant, name).busy:
            raise RequestError("the session is busy")
        del self._sessions[tenant][name]

    def _get(self, tenant: str, name: str) -> _Session:
        session = self._sessions[tenant].get(name)
        if session is None:
            raise NotFoundError(f"no session {name!r}")
        return session
