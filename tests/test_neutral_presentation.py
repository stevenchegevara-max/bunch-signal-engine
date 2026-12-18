"""Neutral presentation: one label, date-free wording, one priority. Confidence is shown, never mapped to urgency.
DECISION (user): no maximum age, undated events stay eligible, MEDIUM is the uniform default for now.
Accepted HubSpot priority values are UNVERIFIED. All data is SYNTHETIC. No demo, no script, no network."""
from __future__ import annotations
import inspect
import json
import re
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

import run  # noqa: E402
from engine.crm import hubspot  # noqa: E402
from engine.model import Signal  # noqa: E402
from engine.notify import timing  # noqa: E402
from engine.signals import diff  # noqa: E402
from engine.model import Firm  # noqa: E402

AS_OF = date(2026, 12, 14)
RECENCY = re.compile(r"\b(now|new|newly|recent|recently|just|this week|today|urgent|fresh|latest)\b", re.I)


def CH(event_date, seen="2026-12-14"):
    return Firm(source="companies_house", id_type="ch_number", source_id="LP1", name="Synthetic Fund LP", country="GB",
                ch_number="LP1", seen_on=seen, origin="live", event_date=event_date,
                source_url="https://find-and-update.company-information.service.gov.uk/company/LP1")


def go(tmp_path, ch):
    assert run.pipeline([ch], [], [], as_of=AS_OF, mode="live", data_dir=tmp_path / "d", out_dir=tmp_path / "o") == 0
    o = tmp_path / "o"
    return (json.loads((o / "hubspot_plan.json").read_text()), json.loads((o / "review_queue.json").read_text()),
            "\n".join(p.read_text() for p in sorted((o / "briefs").glob("*.md"))) if (o / "briefs").exists() else "")


def sig(kind, event_date="", confidence="medium"):
    return Signal(type=kind, firm_key="k", firm_name="n", country="GB", detail="d", why_it_matters=diff.WHY[kind], source="s",
                  source_url="u", confidence=confidence, event_date=event_date, observed_on="2026-12-14", detected_on="2026-12-14")


# ---------- unknown, very old and recent event dates are presented the same way, apart from the date line ----------

@pytest.mark.parametrize("event,date_line", [
    ("", "Event date: unknown (the source does not say when this happened)"),
    ("2015-01-01", "Event date: 2015-01-01"),       # very old, valid, no maximum age: still eligible, shown exactly as given
    ("2026-12-10", "Event date: 2026-12-10"),
])
def test_task_and_brief_use_the_same_label_and_date_free_wording(tmp_path, event, date_line):
    plan, review, brief = go(tmp_path, CH(event))
    assert len(plan) == 1 and not [r for r in review if "event date" in r["reason"]]
    body = plan[0]["task"]["body"]
    assert "Why it matters: " + timing.NEUTRAL_WHY["new_fund_entity"] in body
    assert "Why now" not in body and "Why now" not in brief
    assert date_line in body and f"**{date_line.split(': ', 1)[0]}:** {date_line.split(': ', 1)[1]}" in brief
    assert "days" not in body.lower().split("event date:", 1)[1].split("\n", 1)[0]       # no 'N days ago' text added
    assert "\nSource: https://find-and-update.company-information.service.gov.uk/company/LP1\n" in body   # source link kept
    assert "Last returned by the source: 2026-12-14" in body and "Found by our run on: 2026-12-14" in body
    assert plan[0]["gates"]["passed"] is True


def test_the_why_line_is_identical_whatever_the_event_date(tmp_path):
    lines = []
    for event in ("", "2015-01-01", "2026-12-10"):
        plan, _, brief = go(tmp_path / (event or "none"), CH(event))
        lines.append(next(ln for ln in plan[0]["task"]["body"].splitlines() if ln.startswith("Why")))
    assert len(set(lines)) == 1 and lines[0].startswith("Why it matters: ")


@pytest.mark.parametrize("kind", sorted(diff.WHY))
@pytest.mark.parametrize("event", ["", "2015-01-01", "2026-12-10"])
def test_every_signal_kind_has_date_free_wording_for_every_event_date(kind, event):
    s = sig(kind, event)
    assert timing.why_label(s) == "Why it matters"
    assert timing.why_text(s) == timing.why_text(sig(kind, ""))                     # wording never depends on the date
    assert not RECENCY.search(timing.why_text(s)), (kind, timing.why_text(s))


# ---------- priority is uniform; confidence is labelled and still shown ----------

@pytest.mark.parametrize("confidence", ["high", "medium", "low"])
def test_priority_is_the_same_neutral_value_for_every_confidence(confidence):
    rec = NS(canonical_id="fca_frn:1", get=lambda f: "n", ids={}, claims=[])
    op = hubspot.plan([{"record": rec, "signal": sig("status_changed", "", confidence), "owner": "o", "gates": {"passed": True}}])[0]
    assert op["task"]["priority"] == hubspot.NEUTRAL_PRIORITY == "MEDIUM"
    assert f"{timing.CONFIDENCE_LABEL}: {confidence}" in op["task"]["body"]          # still there, clearly labelled


def test_confidence_is_labelled_in_the_brief_and_it_still_orders_the_brief(tmp_path):
    plan, _, brief = go(tmp_path, CH("2015-01-01"))
    assert f"**{timing.CONFIDENCE_LABEL}:** medium" in brief and "not urgency" in brief
    assert "Ordered by how sure we are, not by how recent the event is." in brief


def test_live_write_sends_the_neutral_priority(monkeypatch, tmp_path):
    sent = []
    monkeypatch.setenv("HUBSPOT_TOKEN", "fake")
    monkeypatch.setenv("HUBSPOT_WRITE", "true")
    monkeypatch.setattr(hubspot, "_find_company", lambda r: "c1")
    monkeypatch.setattr(hubspot, "_create_task", lambda cid, subject, body, priority: sent.append(priority) or "t")
    rec = NS(canonical_id="fca_frn:1", get=lambda f: "n", ids={}, claims=[])
    ops = hubspot.plan([{"record": rec, "signal": sig("status_changed", "", c), "owner": "o", "gates": {"passed": True}} for c in ("high", "low")])
    ops[1]["dedupe_key"] = "other"
    hubspot.push(ops, tmp_path / "o", tmp_path / "d")
    assert sent == ["MEDIUM", "MEDIUM"]


def test_no_code_path_maps_confidence_to_priority():
    src = inspect.getsource(hubspot)
    assert '"HIGH"' not in src and "'HIGH'" not in src and 'confidence == "high"' not in src


# ---------- eligibility and gates unchanged by the presentation change ----------

def test_gates_still_decide_eligibility(tmp_path):
    plan, review, _ = go(tmp_path / "a", CH("2026-12-15"))                            # future event date
    assert plan == [] and any("event date invalid" in r["reason"] for r in review)
    plan, review, _ = go(tmp_path / "b", CH("", seen="2026-09-14"))   # stale observation
    assert plan == [] and any("freshness stale" in r["reason"] for r in review)
    plan, review, _ = go(tmp_path / "c", CH("", seen=""))                              # unknown observation
    assert plan == [] and any("freshness unknown" in r["reason"] for r in review)
    assert "event_max_age_days" not in run.RULES


def test_source_details_are_kept_in_the_task(tmp_path):
    plan, _, _ = go(tmp_path, CH("2015-01-01"))
    body = plan[0]["task"]["body"]
    assert body.splitlines()[0].startswith("Entity Synthetic Fund LP") and "\nSource: https://find-and-update.company-information.service.gov.uk/company/LP1\n" in body
