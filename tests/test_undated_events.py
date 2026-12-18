"""Undated events stay eligible, are shown as UNKNOWN, and never get a recency claim.
Business choice (user): an unknown event date does not block a task. There is no maximum age rule.
All data is SYNTHETIC. No demo, no script, no network. Runs write only to pytest temp folders."""
from __future__ import annotations
import json
import re
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

import run  # noqa: E402
from engine import store  # noqa: E402
from engine.model import Firm  # noqa: E402
from engine.notify import timing  # noqa: E402

AS_OF = date(2026, 12, 14)
# words that would claim recency or urgency. None may appear in the timing and why text of an undated task.
RECENCY = re.compile(r"\b(now|new|newly|recent|recently|just|this week|today|urgent|fresh|latest)\b", re.I)


def FCA(i, status="Authorised", perms=("AIF",), seen="2026-12-01"):
    return Firm(source="fca_register", id_type="fca_frn", source_id=str(i), name=f"Synthetic {i} Ltd", country="GB",
                status=status, permissions=list(perms), seen_on=seen, origin="live")


def CH(event_date="", seen="2026-12-14"):
    return Firm(source="companies_house", id_type="ch_number", source_id="LP1", name="Synthetic Fund LP", country="GB",
                ch_number="LP1", seen_on=seen, origin="live", event_date=event_date)


def go(tmp_path, ch=(), prev=None, now=None, as_of=AS_OF):
    d = tmp_path / "d"
    if prev is not None:
        store.save_snapshot("fca_register", prev, on="2026-12-07", root=d)
        store.save_snapshot("fca_register", now, on="2026-12-14", root=d)
    assert run.pipeline(list(ch), [], [], as_of=as_of, mode="live", data_dir=d, out_dir=tmp_path / "o") == 0
    o = tmp_path / "o"
    brief = "\n".join(p.read_text() for p in sorted((o / "briefs").glob("*.md"))) if (o / "briefs").exists() else ""
    return (json.loads((o / "hubspot_plan.json").read_text()), json.loads((o / "review_queue.json").read_text()),
            json.loads((o / "signals.json").read_text()), brief)


# ---------- observed and detected dates never become an event date ----------

def test_event_date_stays_empty_for_every_signal_kind_when_the_source_gives_none(tmp_path):
    prev = [FCA(1, "Registered", ("AIF",)), FCA(2), FCA(4)]
    now = [FCA(1, "Authorised", ("AIF", "UCITS")), FCA(3)]          # status change, permission added, new firm, removed
    plan, _, sigs, _ = go(tmp_path, ch=[CH()], prev=prev, now=now)
    kinds = {s["type"] for s in sigs}
    assert {"status_changed", "permission_added", "new_firm", "removed_from_register", "new_fund_entity"} <= kinds
    assert all(s["event_date"] == "" for s in sigs)                   # never copied from observed or detected dates
    assert all(s["detected_on"] == "2026-12-14" for s in sigs)
    assert all(p["timing"]["event_date"] is None and p["timing"]["event_date_known"] is False for p in plan)


def test_a_known_event_date_is_shown_as_given_and_is_not_the_observed_date(tmp_path):
    plan, _, sigs, brief = go(tmp_path, ch=[CH(event_date="2026-12-10")])
    assert sigs[0]["event_date"] == "2026-12-10" and sigs[0]["observed_on"] == "2026-12-14"
    assert plan[0]["timing"]["event_date"] == "2026-12-10"
    assert "Event date: 2026-12-10" in plan[0]["task"]["body"] and "**Event date:** 2026-12-10" in brief
    assert "Why it matters:" in plan[0]["task"]["body"] and "**Why it matters:**" in brief   # same label as undated (changed: was "Why now")


# ---------- undated tasks stay eligible and are presented as unknown ----------

def test_undated_task_is_still_created_and_says_the_event_date_is_unknown(tmp_path):
    plan, review, _, brief = go(tmp_path, ch=[CH()])
    assert len(plan) == 1 and plan[0]["gates"]["passed"] is True and plan[0]["gates"]["event"] == "unknown"
    body = plan[0]["task"]["body"]
    assert "Event date: unknown (the source does not say when this happened)" in body
    assert "Last returned by the source: 2026-12-14" in body and "Found by our run on: 2026-12-14" in body
    assert "Why it matters:" in body and "Why now" not in body
    assert "**Event date:** unknown (the source does not say when this happened)" in brief and "Why now" not in brief
    assert not [r for r in review if "event date" in r["reason"]]


def test_undated_text_makes_no_recency_or_urgency_claim(tmp_path):
    prev = [FCA(1, "Registered", ("AIF",)), FCA(2)]
    now = [FCA(1, "Authorised", ("AIF", "UCITS")), FCA(2), FCA(3)]
    plan, _, sigs, brief = go(tmp_path, ch=[CH()], prev=prev, now=now)
    assert len(plan) >= 3
    for p in plan:
        body = p["task"]["body"]
        timing_and_why = [ln for ln in body.splitlines() if ln.startswith(("Why", "Event date", "Last returned", "Found by"))]
        assert timing_and_why and not [ln for ln in timing_and_why if RECENCY.search(ln.split(": ", 1)[1].replace("(the source does not say when this happened)", ""))], timing_and_why
    for s in sigs:                                                                    # detail lines are factual too
        assert not RECENCY.search(s["detail"].replace("Synthetic Fund LP", "").replace("Synthetic", "")), s["detail"]
    assert "Ordered by how sure we are, not by how recent the event is." in brief and "this week" not in brief


def test_undated_why_text_is_neutral_for_every_kind_that_has_a_variant():
    for kind, text in timing.NEUTRAL_WHY.items():
        assert not RECENCY.search(text), (kind, text)                 # no exceptions
    # every task-creating kind has either a neutral text or an original text that is already free of the words
    from engine.signals import diff
    for kind in ("new_firm", "status_changed", "permission_added", "new_fund_entity", "fund_ops_job"):
        assert not RECENCY.search(timing.NEUTRAL_WHY.get(kind, diff.WHY[kind])), kind


# ---------- gates and priority rules are unchanged ----------

def test_observed_freshness_gate_still_blocks_when_event_date_is_unknown(tmp_path):
    plan, review, _, _ = go(tmp_path, ch=[CH(seen="2026-09-14")])     # 91 days old observation, no event date
    assert plan == [] and any("freshness stale" in r["reason"] for r in review)
    plan, review, _, _ = go(tmp_path / "b", ch=[CH(seen="")])         # no observation date at all
    assert plan == [] and any("freshness unknown" in r["reason"] for r in review)


def test_invalid_event_date_still_blocks_and_no_maximum_age_exists(tmp_path):
    plan, review, _, _ = go(tmp_path, ch=[CH(event_date="2026-12-15")])
    assert plan == [] and any("event date invalid" in r["reason"] for r in review)
    assert "event_max_age_days" not in run.RULES                       # nothing invented in config
    plan, _, _, _ = go(tmp_path / "b", ch=[CH(event_date="2015-01-01")])
    assert len(plan) == 1                                              # a very old but valid event is not blocked


def test_priority_is_one_neutral_value_whatever_the_confidence_or_dates(tmp_path):
    ops = {}
    for label, ev in (("undated", ""), ("dated", "2026-12-10"), ("old", "2015-01-01")):
        ops[label], _, _, _ = go(tmp_path / label, ch=[CH(event_date=ev)])        # confidence: medium
    plan, _, sigs, _ = go(tmp_path / "hi", prev=[FCA(1, "Registered")], now=[FCA(1, "Authorised")])  # confidence: high
    assert sigs[0]["confidence"] == "high"
    every = [o[0]["task"]["priority"] for o in ops.values()] + [plan[0]["task"]["priority"]]
    assert every == ["MEDIUM"] * 4                                                # changed: the high-confidence task was HIGH


def test_brief_order_still_follows_confidence(tmp_path):
    plan, _, _, brief = go(tmp_path, ch=[CH()], prev=[FCA(1, "Registered")], now=[FCA(1, "Authorised")])
    assert brief.index("Synthetic 1 Ltd") < brief.index("Synthetic Fund LP") or "Synthetic Fund LP" not in brief  # high before medium per owner


def test_rerun_with_undated_events_is_idempotent(tmp_path):
    a = go(tmp_path / "a", ch=[CH()])
    b = go(tmp_path / "b", ch=[CH()])
    assert a == b
