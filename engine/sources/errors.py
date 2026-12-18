"""Errors that mean 'do not trust this fetch'. A run that hits one saves no snapshot for that source.
They carry what was rejected, so the data and the reason can be kept for review instead of lost."""

from __future__ import annotations


class FetchRejected(RuntimeError):
    def __init__(self, message: str, partial=None, details=None):
        super().__init__(message)
        self.partial = list(partial or [])     # records that were read before the problem (never saved as a snapshot)
        self.details = details or {}           # what exactly was wrong, no secrets


class IncompleteFetch(FetchRejected):
    """Some requested records could not be read. Saving what we have would fake removals or changes."""


class FetchStopped(IncompleteFetch):
    """The provider answered 429 or 5xx. The fetch stops at once: no retry, no further lookups. What was read before
    the stop is kept in `partial` for review only, and is never saved as a snapshot."""

    def __init__(self, message: str, partial=None, details=None, status_code: int | None = None):
        super().__init__(message, partial=partial, details=details)
        self.status_code = status_code


class SchemaError(FetchRejected):
    """A required field is missing or renamed. We refuse to turn blanks into signals."""


class Fetched(list):
    """A list of records plus plain-English notes about what we could NOT confirm (for example a result that may be
    truncated). Notes never block the run and never become signals: they go to the review queue."""

    def __init__(self, items=(), notes=None, meta=None):
        super().__init__(items)
        self.notes = list(notes or [])
        self.meta = meta   # what we asked for and which search term returned which firm (saved next to the snapshot)
