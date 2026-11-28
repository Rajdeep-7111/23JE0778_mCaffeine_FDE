"""Errors whose message is safe to show to users. Anything else is logged and shown as a generic error."""
from __future__ import annotations


class AppError(Exception):
    def __init__(self, status: int, message: str, *, details: dict | None = None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.details = details or {}


TITLES = {
    400: "Bad request",
    401: "Please sign in",
    403: "Not allowed",
    404: "Not found",
    409: "Can't do that right now",
    413: "File too large",
    415: "Wrong file type",
    422: "Please fix the highlighted problems",
    429: "Slow down",
    500: "Something went wrong",
    503: "Temporarily unavailable",
}
