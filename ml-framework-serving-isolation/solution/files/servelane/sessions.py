"""Conversation histories, private to their tenant. The engine lock guards them."""

from .errors import NotFoundError, RequestError
from .limits import MAX_PROMPT_TOKENS, MAX_SESSIONS


class _Session:
    def __init__(self) -> None:
        self.history = []
        self.busy = False


class Sessions:
    def __init__(self, tenants: list) -> None:
        self._sessions = {tenant: {} for tenant in tenants}

    def prompt(self, tenant: str, name: str, turn: list, taken: set) -> list:
        """The prompt of a new turn, after the checks of the specification.

        `taken` holds the sessions that the same call is already using.
        """
        owned = self._sessions[tenant]
        session = owned.get(name)
        if name in taken or (session is not None and session.busy):
            raise RequestError("the session is busy")
        if session is None and len(owned.keys() | taken) >= MAX_SESSIONS:
            raise RequestError(f"at most {MAX_SESSIONS} sessions")
        prompt = (session.history if session is not None else []) + turn
        if len(prompt) > MAX_PROMPT_TOKENS:
            raise RequestError("the session is too long")
        return prompt

    def open(self, tenant: str, name: str) -> None:
        """Mark the session busy; it exists from now on."""
        self._sessions[tenant].setdefault(name, _Session()).busy = True

    def close_turn(self, tenant: str, name: str, history: list) -> None:
        """The session's request has finished; `history` is None if it keeps the old one."""
        session = self._sessions[tenant][name]
        session.busy = False
        if history is not None:
            session.history = history

    def history(self, tenant: str, name: str) -> list:
        return list(self._get(tenant, name).history)

    def end(self, tenant: str, name: str) -> None:
        if self._get(tenant, name).busy:
            raise RequestError("the session is busy")
        del self._sessions[tenant][name]

    def _get(self, tenant: str, name: str) -> _Session:
        session = self._sessions[tenant].get(name)
        if session is None:
            raise NotFoundError("no such session")
        return session
