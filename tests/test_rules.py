"""The trust rules, as tests. If a rule breaks, the run must not ship."""

from __future__ import annotations
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from datetime import date  # noqa: E402

from engine.model import Firm  # noqa: E402
from engine.signals import diff  # noqa: E402
from engine.trust import health, match  # noqa: E402


def firm(sid, name, status="Authorised", perms=None, src="fca_register", idt="fca_frn", website="", ch=""):
    return Firm(source=src, id_type=idt, source_id=sid, name=name, country="GB", status=status,
                permissions=perms or [], website=website, ch_number=ch)


def test_first_run_is_baseline_only():
    assert diff.compare([], [firm("1", "A")]) == []


def test_new_firm_status_and_permission_signals():
    before = [firm("1", "A", "Registered"), firm("2", "B", perms=["AIF"])]
    after = [firm("1", "A", "Authorised"), firm("2", "B", perms=["AIF", "UCITS"]), firm("3", "C")]
    kinds = sorted(s.type for s in diff.compare(before, after))
    assert kinds == ["new_firm", "permission_added", "status_changed"]


def test_never_merge_on_name_alone():
    a = firm("900004", "Corvid Private Equity LLP")
    b = firm("A2", "Corvid Private Equity S.a r.l.", src="cssf_register", idt="cssf_id")
    res = match.build([a, b])
    assert len(res.records) == 2
    assert len(res.review) == 1


def test_merge_on_exact_id():
    a = firm("900001", "Northbridge Capital Partners LLP", ch="OC1")
    b = firm("OC1", "Northbridge Capital", src="companies_house", idt="ch_number", ch="OC1")
    res = match.build([a, b])
    assert len(res.records) == 1
    rec = next(iter(res.records.values()))
    assert rec.get("name") == "Northbridge Capital Partners LLP"  # register beats Companies House
    assert rec.history, "the losing value is kept, not deleted"


def test_health_flags_duplicates_and_stale():
    crm = [
        {"id": "1", "name": "X Capital LLP", "regulator_id": "fca_frn:1", "country": "GB", "owner": "AE", "last_confirmed": "2026-12-01"},
        {"id": "2", "name": "X Capital", "regulator_id": "", "country": "", "owner": "", "last_confirmed": "2025-01-01"},
    ]
    r = health.report(crm, today=date(2026, 12, 16))  # fixed date: the test must not depend on the clock
    assert r["possible_duplicate_groups"][0]["ids"] == ["1", "2"]
    assert r["stale"]["count"] == 1
