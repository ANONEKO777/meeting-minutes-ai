from __future__ import annotations


class AppError(Exception):
    """A failure a person reads. `code` never changes, `message` is Traditional Chinese."""

    def __init__(self, code: str, message: str, *, status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status
