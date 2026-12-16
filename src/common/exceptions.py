"""Domain exceptions. Each one maps cleanly to an HTTP status code."""

from typing import Any


class DomainError(Exception):
    """Base class for errors that are safe to show to API clients."""

    status_code: int = 500
    code: str = "INTERNAL_ERROR"

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details


class ValidationError(DomainError):
    status_code = 400
    code = "VALIDATION_ERROR"


class NotFoundError(DomainError):
    status_code = 404
    code = "NOT_FOUND"


class ConflictError(DomainError):
    status_code = 409
    code = "CONFLICT"


class EventFullError(ConflictError):
    code = "EVENT_FULL"


class DuplicateRegistrationError(ConflictError):
    code = "DUPLICATE_REGISTRATION"


class EventNotOpenError(ConflictError):
    code = "EVENT_NOT_OPEN"


class InternalError(DomainError):
    status_code = 500
    code = "INTERNAL_ERROR"


class ConfigurationError(InternalError):
    code = "CONFIGURATION_ERROR"
