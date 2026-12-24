"""Errors raised by the service layer and shown to the user."""


class AppError(Exception):
    """A business rule was not met; the message is safe to show."""

    def __init__(self, message: str, details: list[str] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or []


class FieldErrors(AppError):
    """Validation errors shown next to the fields."""

    def __init__(self, fields: dict[str, str]) -> None:
        super().__init__("Check the highlighted fields.")
        self.fields = fields


class NotFoundError(AppError):
    """The record does not exist."""


class AccessDenied(AppError):
    """The role does not allow this screen."""


class LoginRequired(Exception):
    """No valid session."""
