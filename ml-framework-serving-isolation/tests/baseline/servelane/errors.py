"""Exceptions raised by the engine."""


class ServeError(Exception):
    """Base class of all engine errors."""


class AuthError(ServeError):
    """The API key is not known."""


class RequestError(ServeError):
    """A request or an adapter is invalid."""


class NotFoundError(ServeError):
    """The named object does not exist for this tenant."""


class ClosedError(ServeError):
    """The engine is closed for new requests."""


class QuotaError(ServeError):
    """The token budget does not allow the request."""


class QueueFullError(ServeError):
    """The tenant holds too many requests."""
