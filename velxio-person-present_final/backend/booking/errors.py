from __future__ import annotations


class ServiceError(Exception):
    """A failure that is reported to the caller as an HTTP status, a short code and a message."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
