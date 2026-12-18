"""The two shapes everything passes around: a firm record and a signal."""

from __future__ import annotations
from dataclasses import dataclass, field, asdict
from datetime import date


# Where a record came from. Fixtures and real data must never be mixed in one snapshot or one run.
LIVE, EXPORT, FIXTURE = "live", "export", "fixture"
# HISTORICAL = hand-transcribed from a public register page, for offline parser tests only. It is in neither set
# below, so neither a live run nor a demo run can read it. Metadata does not prove authenticity.
HISTORICAL = "historical"
ALLOWED_ORIGINS = {"live": {LIVE, EXPORT}, "demo": {FIXTURE}}


def observed_today() -> str:
    """Call only at the moment a source has successfully returned a record."""
    return date.today().isoformat()


@dataclass
class Firm:
    source: str                 # fca_register, cssf_register, companies_house, ...
    id_type: str                # fca_frn, cssf_id, ch_number, domain
    source_id: str              # the ID in that source
    name: str
    country: str = ""           # GB, LU, DE
    status: str = ""
    address: str = ""
    website: str = ""
    ch_number: str = ""         # company number, when the source gives it
    permissions: list = field(default_factory=list)
    source_url: str = ""
    seen_on: str = ""          # day this source successfully returned THIS record. Empty = unknown, never guessed
    origin: str = ""           # live (API), export (official file), fixture (synthetic), historical (hand-transcribed, test only). Empty = unknown, treated as not live
    event_date: str = ""       # day the underlying event happened, per the source. Empty = unknown, never guessed
    discovered_via: str = ""   # "frn_list" (looked up by a configured id) or "search" (found by a search term). Empty = not applicable

    @property
    def key(self) -> str:
        return f"{self.id_type}:{self.source_id}"

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Firm":
        return cls(**{k: v for k, v in d.items() if k in cls.__dataclass_fields__})


@dataclass
class Signal:
    type: str                   # new_firm, status_changed, new_fund_entity, fund_ops_job, ...
    firm_key: str
    firm_name: str
    country: str
    detail: str                 # one plain sentence: what changed
    why_it_matters: str         # one plain sentence for the seller
    source: str
    source_url: str
    detected_on: str = field(default_factory=lambda: date.today().isoformat())
    confidence: str = "medium"  # high, medium, low
    creates_task: bool = True
    event_date: str = ""        # when the event happened, if the source says. Not the same as observed_on
    observed_on: str = ""       # day the source last returned the record. detected_on is the day WE ran
    caveat: str = ""            # plain-English limit on what this signal proves (for example unknown watch settings)
    compared_with: str = ""     # "" = the previous snapshot. "last_valid_observation" = an older observation of a firm that returned

    def to_dict(self) -> dict:
        return asdict(self)
