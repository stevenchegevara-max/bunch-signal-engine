"""Zero-signal alert with persistent state.

Rule (config/rules.yaml): alerts.fail_if_zero_signals_after_runs = N.
Raise the alert when the last N countable runs in a row found zero signals.

What counts:
  - ok run with 0 signals, where a previous snapshot existed to compare with  -> counts as a zero run
  - ok run with 1 or more signals                                              -> resets the streak
  - baseline run (no previous snapshot, so no comparison was possible)         -> neutral, never counted
  - failed run (exception, or no source returned data)                         -> neutral, recorded, never counted as zero
    and never resets the streak, because it says nothing about whether signals exist
One entry per (mode, run date): a re-run on the same day replaces that day's entry.
The log lives under the data directory of the run, and every entry carries its mode,
so a demo can never change a live streak.
"""

from __future__ import annotations
import json
import os
from datetime import date
from pathlib import Path

MODES = ("live", "demo")
OK, FAILED, BASELINE = "ok", "failed", "baseline"


class StateError(RuntimeError):
    """The state file exists but cannot be trusted. We refuse to overwrite it."""


def _path(data_dir: Path) -> Path:
    return Path(data_dir) / "state" / "run_log.json"


def load(data_dir: Path) -> list[dict]:
    p = _path(data_dir)
    if not p.exists():
        return []
    try:
        log = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise StateError(f"run log {p} is unreadable ({type(e).__name__}); fix or move it by hand") from e
    if not isinstance(log, list) or not all(isinstance(e, dict) and e.get("mode") in MODES and e.get("status") in (OK, FAILED, BASELINE) and isinstance(e.get("date"), str) for e in log):
        raise StateError(f"run log {p} has an unexpected shape; fix or move it by hand")
    return log


def record(data_dir: Path, mode: str, on: date, status: str, signals: int = 0) -> list[dict]:
    if mode not in MODES:
        raise ValueError(f"unknown mode {mode!r}")
    if status not in (OK, FAILED, BASELINE):
        raise ValueError(f"unknown status {status!r}")
    log = [e for e in load(data_dir) if not (e["mode"] == mode and e["date"] == on.isoformat())]
    log.append({"mode": mode, "date": on.isoformat(), "status": status, "signals": int(signals)})
    log.sort(key=lambda e: (e["mode"], e["date"]))
    p = _path(data_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(log, indent=2), encoding="utf-8")
    os.replace(tmp, p)  # atomic: a crash never leaves half a log
    return log


def zero_streak(log: list[dict], mode: str) -> int:
    """Consecutive zero-signal ok runs at the end of this mode's history. Neutral entries are skipped."""
    streak = 0
    for e in sorted((e for e in log if e["mode"] == mode), key=lambda e: e["date"], reverse=True):
        if e["status"] != OK:
            continue
        if e.get("signals", 0) == 0:
            streak += 1
        else:
            break
    return streak


def check(log: list[dict], mode: str, threshold: int) -> tuple[bool, int]:
    n = zero_streak(log, mode)
    return (threshold > 0 and n >= threshold), n
