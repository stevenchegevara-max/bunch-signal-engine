"""Stale-record rule: deterministic tests with a fixed as_of date. No network, no clock."""
from __future__ import annotations
import json
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

import run  # noqa: E402
from engine.crm import hubspot  # noqa: E402
from engine.model import Firm  # noqa: E402
from engine.trust import freshness as fr  # noqa: E402

AS_OF = date(2026, 12, 14)


@pytest.mark.parametrize("seen,expected", [
    ("2026-12-14", fr.FRESH),            # today
    ("2026-09-15", fr.FRESH),            # exactly 90 days: boundary is still fresh
    ("2026-09-14", fr.STALE),            # 91 days
    ("2025-01-01", fr.STALE),
    ("", fr.UNKNOWN), (None, fr.UNKNOWN), (20261214, fr.UNKNOWN),
    ("not a date", fr.UNKNOWN), ("2026-13-45", fr.UNKNOWN),
    ("2026-12-15", fr.UNKNOWN),          # future date is invalid, never fresh
    ("2026-12-01T10:00:00Z", fr.FRESH),  # full timestamp accepted
])
def test_assess_single_observation(seen, expected):
    assert fr.assess([seen], AS_OF, 90)[0] == expected


def test_no_observations_is_unknown():
    assert fr.assess([], AS_OF, 90)[0] == fr.UNKNOWN
    assert fr.assess(None, AS_OF, 90)[0] == fr.UNKNOWN


def test_newest_valid_observation_wins_and_bad_ones_never_help():
    assert fr.assess(["2025-01-01", "2026-12-10"], AS_OF, 90)[0] == fr.FRESH
    assert fr.assess(["2025-01-01", "2027-01-01", "junk"], AS_OF, 90)[0] == fr.STALE


def test_unknown_never_creates_task_even_if_stale_tasks_allowed():
    assert not fr.may_create_task(fr.UNKNOWN, True)
    assert not fr.may_create_task(fr.STALE, False)
    assert fr.may_create_task(fr.STALE, True)
    assert fr.may_create_task(fr.FRESH, False)


def _firm(frn, seen, name):
    return Firm(source="fca_register", id_type="fca_frn", source_id=frn, name=name, country="GB",
                status="Authorised", permissions=["AIF"], seen_on=seen)


def _run(monkeypatch, tmp_path, seen_by_frn):
    before = [_firm(f, "2026-12-07", f"F{f} (example)") for f in seen_by_frn]
    after = [_firm(f, s, f"F{f} (example)") for f, s in seen_by_frn.items()]
    after.append(_firm("999", seen_by_frn["1"], "New (example)"))  # a new_firm signal
    # make firm 1 produce a signal too: change permissions
    after[0].permissions = ["AIF", "UCITS"]
    monkeypatch.setattr(run.store, "latest_two", lambda src, root=None, origins=None: (before, after) if src == "fca_register" else ([], []))
    monkeypatch.delenv("HUBSPOT_WRITE", raising=False)
    monkeypatch.setattr(hubspot.requests, "post", lambda *a, **k: (_ for _ in ()).throw(AssertionError("network")))
    assert run.pipeline([], [], [], as_of=AS_OF, mode="demo", data_dir=tmp_path / "d", out_dir=tmp_path) == 0
    plan = json.loads((tmp_path / "hubspot_plan.json").read_text())
    review = json.loads((tmp_path / "review_queue.json").read_text())
    return plan, review


def test_pipeline_fresh_creates_task(monkeypatch, tmp_path):
    plan, review = _run(monkeypatch, tmp_path, {"1": "2026-12-14", "2": "2026-12-14"})
    assert len(plan) >= 1 and not [r for r in review if "freshness" in r["reason"]]


@pytest.mark.parametrize("seen,word", [("2026-09-14", "stale"), ("", "unknown"), ("garbage", "unknown"), ("2027-01-01", "unknown")])
def test_pipeline_stale_or_unknown_creates_no_task_but_is_reviewed(monkeypatch, tmp_path, seen, word):
    plan, review = _run(monkeypatch, tmp_path, {"1": seen, "2": seen})
    assert plan == []
    assert any(f"freshness {word}" in r["reason"] for r in review)


def test_pipeline_boundary_90_days_is_fresh(monkeypatch, tmp_path):
    plan, _ = _run(monkeypatch, tmp_path, {"1": "2026-09-15", "2": "2026-09-15"})
    assert len(plan) >= 1
