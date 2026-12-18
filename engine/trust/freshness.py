"""Freshness gate: may this record create a seller task?

Rule (config/rules.yaml): records not confirmed in `stale_after_days` are stale and,
unless `stale_records_create_tasks` is true, never create seller tasks.

Only a per-record observation date counts: the day a source successfully returned THAT
record (`Firm.seen_on`). A snapshot file date or a run date is not evidence about a record.

Fail closed: a missing, unparseable or future date means freshness is UNKNOWN, and unknown
never creates a task, whatever the stale policy says.
A record is stale when it is MORE than stale_after_days old (exactly N days is still fresh),
the same boundary the health report uses.
"""

from __future__ import annotations
from datetime import date, datetime

FRESH, STALE, UNKNOWN = "fresh", "stale", "unknown"


def parse_observed(value, as_of: date) -> date | None:
    """A valid observation date, or None. Future dates are invalid: nothing can be seen tomorrow."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    try:
        d = datetime.fromisoformat(text.replace("Z", "+00:00")).date() if len(text) > 10 else date.fromisoformat(text)
    except ValueError:
        return None
    return d if d <= as_of else None


def assess(observations, as_of: date, stale_after_days: int) -> tuple[str, str]:
    """observations: raw seen_on values of every source record merged into one record.
    Returns (status, plain-English reason)."""
    valid = [d for d in (parse_observed(o, as_of) for o in (observations or [])) if d]
    if not valid:
        return UNKNOWN, "no valid per-record observation date, so freshness is unknown"
    newest = max(valid)
    age = (as_of - newest).days
    if age > stale_after_days:
        return STALE, f"last observed {newest.isoformat()}, {age} days ago (limit {stale_after_days})"
    return FRESH, f"last observed {newest.isoformat()}, {age} days ago"


def may_create_task(status: str, stale_tasks_allowed: bool) -> bool:
    return status == FRESH or (status == STALE and stale_tasks_allowed)


# ---- event date vs observed date ----
# observed date = the day a source returned the record (freshness, above).
# event date    = the day the underlying event happened, if the source says so. Often unknown.
RECENT, OLD, INVALID = "recent", "old", "invalid"


def assess_event(value, as_of: date, max_age_days: int | None = None) -> tuple[str, str]:
    """Judges an event date, never an observation date.
    unknown: no date given (allowed to pass: absence is not evidence of age).
    invalid: given but unparseable or in the future (incorrectly dated: never creates a task).
    old:     valid, and older than max_age_days. Only when a limit is configured. There is NO default limit.
    recent:  valid and within the limit, or no limit configured."""
    if value in (None, ""):
        return UNKNOWN, "event date not given by the source"
    d = parse_observed(value, as_of)
    if d is None:
        return INVALID, f"event date {value!r} is not a real date on or before {as_of.isoformat()}"
    age = (as_of - d).days
    if max_age_days is not None and age > max_age_days:
        return OLD, f"event on {d.isoformat()}, {age} days ago (limit {max_age_days})"
    return RECENT, f"event on {d.isoformat()}, {age} days ago"


def event_allows_task(status: str) -> bool:
    return status in (RECENT, UNKNOWN)
