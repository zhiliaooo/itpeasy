"""Project-level exceptions for missing screens and invalid writes."""

from __future__ import annotations


class HmiprojProjectError(RuntimeError):
    """Raised for missing screens or invalid engineering-level write requests."""


class ZValueAlignmentError(HmiprojProjectError):
    """Raised when the opt-in source-mode ``zValue`` alignment refuses.

    The row was not inserted yet (the rewrite happens before the INSERT), so
    the caller can retry the same copy with the verbatim source bytes without
    leaving a partial row behind.
    """
