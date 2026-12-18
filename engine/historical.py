"""TEST-ONLY route for hand-transcribed historical public-register records.

Purpose: to let a person check the parsers and the diff logic against records they copied BY HAND from a public
register page, kept apart from synthetic fixtures (origin "fixture") and from live data (origin "live"/"export").

Rules, all enforced on write AND on read:
  - origin must be exactly "historical". It is in neither ALLOWED_ORIGINS set, so run.py (live or demo) can never use it,
    and store.save_snapshot rejects it.
  - the file must carry provenance: source_url (https), transcribed_by, transcribed_on, as_of_date, plus a plain
    description of what was copied. Dates must be real, not in the future, and transcribed_on is not before as_of_date.
  - names must not end with "(example)": that marks synthetic data, which belongs in fixtures/.
  - seen_on stays empty: a hand copy is not a successful per-record observation, so freshness fails closed.
  - the file must not sit under the live data folder.
  - nothing imports this module from run.py. Callers must pass purpose="offline_test".

LIMIT: provenance fields are labels a person typed. They do NOT prove the records are authentic, and a deliberately
edited file passes these checks. No historical fixture is shipped with the project; none has been transcribed."""

from __future__ import annotations
import json
import os
from datetime import date
from pathlib import Path

from .model import HISTORICAL, Firm
from .settings import DATA

PURPOSE = "offline_test"
PROVENANCE_FIELDS = ("source_url", "transcribed_by", "transcribed_on", "as_of_date", "what_was_copied")


class HistoricalRejected(ValueError):
    def __init__(self, problems: list[str]):
        super().__init__("; ".join(problems))
        self.problems = problems


def _real_past_date(value, today: date) -> date | None:
    try:
        d = date.fromisoformat(value) if isinstance(value, str) and len(value) == 10 else None
    except ValueError:
        return None
    return d if d is not None and d <= today else None


def validate(provenance, firms: list[Firm], today: date | None = None) -> list[str]:
    today = today or date.today()
    problems: list[str] = []
    if not isinstance(provenance, dict):
        return ["provenance block missing"]
    for k in PROVENANCE_FIELDS:
        v = provenance.get(k)
        if not isinstance(v, str) or not v.strip():
            problems.append(f"provenance field {k!r} is required and must be non-empty text")
    url = provenance.get("source_url")
    if isinstance(url, str) and url.strip() and not url.startswith("https://"):
        problems.append("source_url must start with https://")
    as_of = _real_past_date(provenance.get("as_of_date"), today)
    done = _real_past_date(provenance.get("transcribed_on"), today)
    if provenance.get("as_of_date") and as_of is None:
        problems.append("as_of_date is not a real date on or before today")
    if provenance.get("transcribed_on") and done is None:
        problems.append("transcribed_on is not a real date on or before today")
    if as_of and done and done < as_of:
        problems.append("transcribed_on is before as_of_date")
    if not firms:
        problems.append("no records")
    for f in firms:
        if f.origin != HISTORICAL:
            problems.append(f"{f.key}: origin must be {HISTORICAL!r}, not {f.origin or 'empty'!r}")
        if not f.source_id or not f.name:
            problems.append(f"{f.key}: missing id or name")
        if f.name.rstrip().endswith("(example)"):
            problems.append(f"{f.key}: '(example)' marks synthetic data; it does not belong in a historical file")
        if f.seen_on:
            problems.append(f"{f.key}: seen_on must be empty (a hand copy is not a per-record observation)")
    return problems


def _guard(path: Path, purpose: str) -> Path:
    if purpose != PURPOSE:
        raise HistoricalRejected([f"historical records are test-only: pass purpose={PURPOSE!r}"])
    p = Path(path).resolve()
    live = DATA.resolve()
    if p == live or live in p.parents:
        raise HistoricalRejected(["historical files must not be kept under the live data folder"])
    return p


def write_historical(path: Path, provenance: dict, firms: list[Firm], *, purpose: str, today: date | None = None) -> Path:
    p = _guard(path, purpose)
    problems = validate(provenance, firms, today)
    if problems:
        raise HistoricalRejected(problems)
    if p.exists():
        raise HistoricalRejected(["file already exists: historical files are never overwritten"])
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({"provenance": provenance, "records": [f.to_dict() for f in firms]}, indent=2), encoding="utf-8")
    os.replace(tmp, p)
    return p


def read_historical(path: Path, *, purpose: str, today: date | None = None) -> tuple[dict, list[Firm]]:
    p = _guard(path, purpose)
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
        prov, rows = doc["provenance"], doc["records"]
        firms = [Firm.from_dict(d) for d in rows]
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        raise HistoricalRejected([f"file is not a readable historical document ({type(e).__name__})"]) from e
    problems = validate(prov, firms, today)
    if problems:
        raise HistoricalRejected(problems)
    return prov, firms
