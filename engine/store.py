"""Dated snapshots per source, so every run can be compared with the last one.

A snapshot is only written if it is complete in the ways we can check offline:
  - not smaller than a good snapshot of the same day (SnapshotRegression)
  - every record has an id and a name, and every observation date is real (SnapshotRejected)
  - one origin only, and fixtures never mix with live data (SnapshotRejected)
Rejected data is kept in data/quarantine/ with the reason, never dropped and never written over a snapshot."""

from __future__ import annotations
import json
import os
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from .model import FIXTURE, HISTORICAL, Firm
from .settings import DATA
from .trust import freshness


class SnapshotRegression(RuntimeError):
    pass


class SnapshotRejected(RuntimeError):
    def __init__(self, message: str, problems: list[str] | None = None):
        super().__init__(message)
        self.problems = problems or []


def _load(path: Path) -> list[Firm]:
    return [Firm.from_dict(d) for d in json.loads(path.read_text(encoding="utf-8"))]


def _check_on_read(path: Path, origins: set | None) -> list[Firm] | None:
    """Re-checks a snapshot file when it is READ, not only when it was written (a file can be placed or edited by hand).
    Fails closed, never silently skips:
      - a file that cannot be parsed raises (as before);
      - a file with mixed origins, or whose records fail the write-time checks while claiming an allowed origin, raises
        SnapshotRejected: the run stops and the file's bytes are left exactly as they were;
      - a file that is wholly ONE explicit origin this run does not accept (fixture, historical, or the legacy
        unlabelled origin) returns None: it is isolated, left alone, and run.py reports it. It is never used as a baseline.
    This catches mistakes and wrong labels, not a deliberately edited file: nothing here proves authenticity."""
    firms = _load(path)
    found = {f.origin for f in firms}
    if origins is not None and not found <= origins:
        if len(found) <= 1:
            return None
        raise SnapshotRejected(f"{path.name}: mixed or disallowed origins {sorted(found)}; snapshot not used, file left untouched",
                               ["mixed origins in one snapshot"])
    try:
        problems = validate(firms, path.stem)
    except ValueError:
        problems = [f"file name {path.name!r} is not a real date"]
    if problems:
        raise SnapshotRejected(f"{path.name}: failed re-validation on read ({len(problems)} problem(s)); file left untouched", problems)
    return firms


def _dir(source: str, root: Path | None = None) -> Path:
    d = (root or DATA) / "snapshots" / source
    d.mkdir(parents=True, exist_ok=True)
    return d


def validate(firms: list[Firm], on: str) -> list[str]:
    """Problems that make a snapshot untrustworthy. Empty list = fine. Unknown (empty) seen_on is allowed."""
    day = date.fromisoformat(on)
    problems = []
    for f in firms:
        if not f.source_id or not f.name:
            problems.append(f"{f.key}: missing id or name")
        if f.seen_on and freshness.parse_observed(f.seen_on, day) is None:
            problems.append(f"{f.key}: seen_on {f.seen_on!r} is not a real date on or before the snapshot day {on}")
        if f.event_date and freshness.parse_observed(f.event_date, day) is None:
            problems.append(f"{f.key}: event_date {f.event_date!r} is not a real date on or before the snapshot day {on}")
        if f.name.rstrip().endswith("(example)") and f.origin != FIXTURE:
            problems.append(f"{f.key}: an '(example)' name must have origin 'fixture'")
    origins = {f.origin for f in firms}
    if HISTORICAL in origins:
        problems.append("historical (hand-transcribed) records are test-only and can never be saved as a snapshot")
    if len(origins) > 1:
        problems.append(f"mixed origins in one snapshot: {sorted(origins)}")
    if FIXTURE in origins and origins != {FIXTURE}:
        problems.append("fixture and non-fixture records mixed")
    return problems


def save_snapshot(source: str, firms: list[Firm], on: str | None = None, root: Path | None = None, meta: dict | None = None) -> Path:
    on = on or date.today().isoformat()
    problems = validate(firms, on)
    if problems:
        raise SnapshotRejected(f"snapshot for {source} on {on} rejected ({len(problems)} problem(s))", problems)
    path = _dir(source, root) / f"{on}.json"
    if path.exists():
        old = {f.key for f in _load(path)}
        lost = old - {f.key for f in firms}
        if lost:  # a later same-day run that sees fewer firms is a partial fetch, not news
            raise SnapshotRegression(f"{path.name} already holds {len(lost)} firm(s) the new snapshot lacks; not replacing a good snapshot")
    mpath = path.parent / "_watch" / path.name
    if meta is not None and mpath.exists() and _read_meta(mpath) != meta:
        # never overwrite recorded watch settings: they are evidence of what this snapshot was asked to find
        raise SnapshotRejected(f"{path.name}: watch settings differ from the ones already recorded for this day", ["watch settings changed within one day"])
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps([f.to_dict() for f in firms], indent=2), encoding="utf-8")
    os.replace(tmp, path)  # atomic: a crash never leaves a half-written snapshot
    if meta is not None and not mpath.exists():
        mpath.parent.mkdir(parents=True, exist_ok=True)
        mtmp = mpath.with_suffix(".tmp")
        mtmp.write_text(json.dumps(meta, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(mtmp, mpath)
    return path


def _read_meta(path: Path) -> dict | None:
    """Watch settings recorded with a snapshot. Missing or malformed means UNKNOWN, never guessed."""
    try:
        m = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    ok = (isinstance(m, dict) and isinstance(m.get("frn_list"), list) and isinstance(m.get("search_terms"), list)
          and isinstance(m.get("found_by"), dict) and all(isinstance(v, list) for v in m["found_by"].values()))
    return m if ok else None


def latest_two_meta(source: str, root: Path | None = None, origins: set | None = None) -> tuple[dict | None, dict | None]:
    """Watch settings of the same two snapshots latest_two() uses. None = not recorded (older snapshots) or unreadable."""
    files = _usable_files(source, root, origins)
    meta = lambda p: _read_meta(p.parent / "_watch" / p.name)
    if not files:
        return None, None
    return (None, meta(files[-1])) if len(files) == 1 else (meta(files[-2]), meta(files[-1]))


def _usable_files(source: str, root: Path | None, origins: set | None) -> list[Path]:
    ok = []
    for p in sorted(_dir(source, root).glob("*.json")):
        if _check_on_read(p, origins) is not None:   # read-time validation; raises on corrupt or ambiguous files
            ok.append(p)
    return ok


def ignored_snapshots(source: str, root: Path | None, origins: set) -> list[str]:
    """Snapshots left alone because their records are not from an allowed origin (never deleted or edited)."""
    keep = set(_usable_files(source, root, origins))
    return [p.name for p in sorted(_dir(source, root).glob("*.json")) if p not in keep]


def latest_two(source: str, root: Path | None = None, origins: set | None = None) -> tuple[list[Firm], list[Firm]]:
    """Returns (previous, current). Previous is empty on the first run.
    origins: only snapshots whose records all come from these origins are used (unknown origin is not allowed)."""
    files = _usable_files(source, root, origins)
    if not files:
        return [], []
    if len(files) == 1:
        return [], _load(files[-1])
    return _load(files[-2]), _load(files[-1])


@dataclass(frozen=True)
class LastSeen:
    """The last valid observation of a firm in a snapshot BEFORE the latest one. A reference only: it is derived from
    snapshots that already exist on disk, never written back, never marked current, and never merged or routed."""
    firm: Firm
    snapshot_date: str          # file date of the snapshot that held it
    meta: dict | None           # watch settings recorded with that snapshot (None = not recorded)
    ambiguous: bool = False     # conflicting duplicate rows for this key in that snapshot: do not compare against it


def last_observations(source: str, root: Path | None = None, origins: set | None = None) -> dict[str, LastSeen]:
    """Newest earlier observation per key, from usable snapshots before the latest (same origin and read-time checks as
    everything else, so historical, fixture, unlabelled, corrupt or mixed files never contribute). No expiry."""
    out: dict[str, LastSeen] = {}
    for p in _usable_files(source, root, origins)[:-1]:
        rows: dict[str, list[dict]] = {}
        for f in _load(p):
            rows.setdefault(f.key, []).append({k: v for k, v in f.to_dict().items() if k != "seen_on"})
        meta = _read_meta(p.parent / "_watch" / p.name)
        for f in _load(p):
            same = all(r == rows[f.key][0] for r in rows[f.key])
            out[f.key] = LastSeen(f, p.stem, meta, ambiguous=not same)
    return out


def keys_before_latest(source: str, root: Path | None = None, origins: set | None = None) -> set[str]:
    """Every firm key seen in any usable snapshot except the newest. Used to tell 'new' from 'returned'."""
    return {f.key for p in _usable_files(source, root, origins)[:-1] for f in _load(p)}


def quarantine(root: Path | None, source: str, reason: str, error_type: str, on: date,
               firms: list[Firm] | None = None, details: dict | None = None) -> Path:
    """Keeps rejected data and the reason for a human to review. Never overwrites: each call makes a new file."""
    d = (root or DATA) / "quarantine" / source
    d.mkdir(parents=True, exist_ok=True)
    body = json.dumps({
        "source": source, "rejected_on": on.isoformat(), "error_type": error_type, "reason": reason,
        "details": details or {}, "records": [f.to_dict() for f in firms or []],
        "note": "Rejected data kept for review. Not used in any snapshot, signal or task.",
    }, indent=2, default=str)
    n = 1
    while True:
        path = d / f"{on.isoformat()}_{n}.json"
        try:
            with open(path, "x", encoding="utf-8") as fh:   # "x": fail rather than overwrite
                fh.write(body)
            return path
        except FileExistsError:
            n += 1
