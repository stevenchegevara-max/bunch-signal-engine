"""Relationships between firms, with dates. They LINK records, they never merge them.

Examples: an appointed representative and its principal firm, a fund and its manager.
We do not yet know whether any register exposes these links, so nothing fills this automatically.
A relationship is evidence from one source on one day, valid for a period. Old versions are kept.
"""

from __future__ import annotations
from dataclasses import asdict, dataclass
from datetime import date

from .freshness import parse_observed

TYPES = ("appointed_representative_of", "managed_by", "same_group_as")


class InvalidRelationship(ValueError):
    pass


@dataclass(frozen=True)
class Relationship:
    type: str            # one of TYPES
    from_id: str         # canonical record id, e.g. "fca_frn:900001"
    to_id: str
    source: str          # who says so
    source_url: str
    observed_on: str     # day the source stated it (required, must be a real past or present date)
    valid_from: str = "" # empty = start unknown
    valid_to: str = ""   # empty = no end known (still open), NOT 'forever'

    def to_dict(self) -> dict:
        return asdict(self)


def _d(value: str, as_of: date, label: str) -> date | None:
    if value == "":
        return None
    d = parse_observed(value, as_of)
    if d is None:
        raise InvalidRelationship(f"{label} {value!r} is not a real date on or before {as_of.isoformat()}")
    return d


def validate(r: Relationship, as_of: date) -> None:
    if r.type not in TYPES:
        raise InvalidRelationship(f"unknown relationship type {r.type!r}")
    if not r.from_id or not r.to_id or r.from_id == r.to_id:
        raise InvalidRelationship("a relationship needs two different record ids")
    if not r.source:
        raise InvalidRelationship("a relationship needs a source")
    if _d(r.observed_on, as_of, "observed_on") is None:
        raise InvalidRelationship("observed_on is required")
    start = _d(r.valid_from, as_of, "valid_from")
    # valid_to may lie in the future (a planned end); it must not precede the start
    end = date.fromisoformat(r.valid_to) if r.valid_to else None
    if start and end and end < start:
        raise InvalidRelationship("valid_to is before valid_from")


class RelationshipLog:
    """Append only. Adding a fact never edits or removes an earlier one."""

    def __init__(self) -> None:
        self._items: list[Relationship] = []
        self.rejected: list[dict] = []   # kept with the reason, for review

    def add(self, r: Relationship, as_of: date) -> bool:
        try:
            validate(r, as_of)
        except (InvalidRelationship, ValueError) as e:
            self.rejected.append({"relationship": r.to_dict(), "reason": str(e)})
            return False
        if r not in self._items:
            self._items.append(r)
        return True

    def all(self) -> list[Relationship]:
        return list(self._items)

    def active_on(self, day: date, record_id: str | None = None) -> list[Relationship]:
        """Relationships whose stated period covers `day`. Unknown start counts as started; open end as not ended."""
        out = []
        for r in self._items:
            if record_id and record_id not in (r.from_id, r.to_id):
                continue
            if r.valid_from and date.fromisoformat(r.valid_from) > day:
                continue
            if r.valid_to and date.fromisoformat(r.valid_to) < day:
                continue
            out.append(r)
        return out

    def conflicts(self, day: date) -> list[tuple[Relationship, Relationship]]:
        """Two active 'appointed representative of' claims for one firm naming different principals."""
        ar = [r for r in self.active_on(day) if r.type == "appointed_representative_of"]
        return [(a, b) for i, a in enumerate(ar) for b in ar[i + 1:] if a.from_id == b.from_id and a.to_id != b.to_id]
