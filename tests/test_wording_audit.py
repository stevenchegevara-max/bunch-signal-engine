"""Audit of user-facing wording about FCA first appearances and absences.
Facts we may state: a firm appears in a snapshot, or does not. Facts we may NOT state: that a firm was newly authorised,
or that it was removed from the register. A search appearance does not prove the first; unknown watch scope or a search
dropout does not prove the second. All data is SYNTHETIC. No demo, no script, no network. Routing is unchanged."""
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
from engine.signals import diff  # noqa: E402

AS_OF = date(2026, 12, 14)
ROOT = Path(__file__).resolve().parent.parent

# phrases that state something we cannot know. Disclaimers that DENY them are removed first (see _clean).
OVERSTATEMENTS = [
    r"newly (authori[sz]ed|registered|incorporated|created)", r"new (authori[sz]ation|registration|firm|fund entity|entity|fund vehicle)",
    r"recently (authori[sz]ed|registered)", r"\bnow\b", r"no longer on the register", r"removed from the register",
    r"has been removed", r"was removed", r"back on the register", r"deregistered", r"stop outreach", r"just (authori[sz]ed|registered)", r"\bregistered\.",
]
DISCLAIMERS = ["does not show it was removed from the register", "does not show when it was authorised", "Check when it was authorised",
               "may be missing only because its FRN was removed from the watch list", "removed from the watch settings",
               "was removed from the watch list", "is not proof of removal", "not a removal", "not evidence of removal",
               "cannot tell removal from un-watching", "removed from the watch"]


def _clean(text: str) -> str:
    for d in DISCLAIMERS:
        text = text.replace(d, "")
    return text


def F(i, via="search", status="Authorised", perms=("AIF",), name=None, seen="2026-12-01"):
    return Firm(source="fca_register", id_type="fca_frn", source_id=str(i), name=name or f"Synthetic {i} Ltd", country="GB", status=status,
                permissions=list(perms), seen_on=seen, origin="live", discovered_via=via)


def M(frns=(), terms=(), found_by=None):
    return {"frn_list": sorted(frns), "search_terms": sorted(terms), "found_by": {k: sorted(v) for k, v in (found_by or {}).items()}}


def texts(tmp) -> str:
    """Every user-facing string a run produced: signals, review queue, HubSpot plan, briefs, id claims."""
    o = tmp / "o"
    parts = [(o / n).read_text() for n in ("signals.json", "review_queue.json", "hubspot_plan.json", "id_claims.json")]
    parts += [p.read_text() for p in sorted((o / "briefs").glob("*.md"))] if (o / "briefs").exists() else []
    return "\n".join(parts)


def scenario_with_settings(tmp):
    d = tmp / "d"
    store.save_snapshot("fca_register", [F(7)], on="2026-12-01", root=d, meta=M(terms=["capital"], found_by={"7": ["capital"]}))
    prev = [F(1, status="Registered"), F(2, via="frn_list"), F(3), F(4)]
    store.save_snapshot("fca_register", prev, on="2026-12-07", root=d,
                        meta=M(frns=["2"], terms=["capital", "gone"], found_by={"1": ["capital"], "3": ["capital"], "4": ["gone"]}))
    now = [F(1, status="Authorised", perms=("AIF", "UCITS"), name="Synthetic 1 Holdings Ltd"), F(5), F(6), F(7), F(8, via="frn_list"), F(9, via="frn_list")]
    store.save_snapshot("fca_register", now, on="2026-12-14", root=d,
                        meta=M(frns=["8", "9"], terms=["capital", "ventures"], found_by={"1": ["capital"], "5": ["capital"], "6": ["ventures"], "7": ["capital"]}))
    assert run.pipeline([], [], [], as_of=AS_OF, mode="live", data_dir=d, out_dir=tmp / "o") == 0
    return json.loads((tmp / "o" / "signals.json").read_text())


def scenario_unknown_scope(tmp):
    d = tmp / "d"
    store.save_snapshot("fca_register", [F(1), F(2, via="frn_list"), F(3)], on="2026-12-07", root=d)
    store.save_snapshot("fca_register", [F(1), F(4)], on="2026-12-14", root=d)
    assert run.pipeline([], [], [], as_of=AS_OF, mode="live", data_dir=d, out_dir=tmp / "o") == 0
    return json.loads((tmp / "o" / "signals.json").read_text())


# ---------- exact wording (pinned) ----------

def test_exact_wording_of_each_first_appearance_and_absence_signal(tmp_path):
    by_type = {}
    for s in scenario_with_settings(tmp_path):
        by_type.setdefault(s["type"], []).append(s)
    assert sorted(by_type) == ["added_to_watch", "name_changed", "new_firm", "permission_added", "returned_to_register", "status_changed"]
    nf = next(s for s in by_type["new_firm"] if s["firm_name"] == "Synthetic 5 Ltd")
    assert nf["detail"] == ("Synthetic 5 Ltd appears in this register snapshot but not in the previous one (Authorised). "
                            "Appearing in our data does not show when it was authorised.")
    assert nf["label"] == "firm first seen in register data" and nf["caveat"] == "" and nf["creates_task"] is True
    assert nf["why_it_matters"] == timing.NEUTRAL_WHY["new_firm"]
    aw = {s["firm_name"]: s for s in by_type["added_to_watch"]}
    assert sorted(aw) == ["Synthetic 6 Ltd", "Synthetic 8 Ltd", "Synthetic 9 Ltd"]   # one new term, two new FRNs
    assert aw["Synthetic 6 Ltd"]["detail"] == ("Synthetic 6 Ltd appeared after the watch settings were widened (FRN list or search terms). "
                                               "This does not show when it was authorised.")
    assert aw["Synthetic 6 Ltd"]["creates_task"] is False and aw["Synthetic 6 Ltd"]["label"] == "firm found after the watch settings changed"
    ret = by_type["returned_to_register"][0]
    assert ret["firm_name"] == "Synthetic 7 Ltd" and ret["detail"] == "Synthetic 7 Ltd is in this snapshot again after not being in an earlier one."
    assert ret["label"] == "firm seen again after an absence" and ret["creates_task"] is False


def test_absence_wording_never_says_removed_and_unknown_scope_says_so(tmp_path):
    sigs = scenario_with_settings(tmp_path / "a")
    # FRN 2 was dropped from the FRN list, so its absence is 'no longer watched', not a removal signal.
    assert not [s for s in sigs if s["type"] == "removed_from_register"]
    sigs = scenario_unknown_scope(tmp_path / "b")
    rem = next(s for s in sigs if s["type"] == "removed_from_register")
    assert rem["detail"] == ("Synthetic 2 Ltd is not in this snapshot (it was in the previous one). "
                             "This does not show it was removed from the register.")
    assert rem["label"] == "not in this register snapshot" and rem["why_it_matters"].startswith("Not in this snapshot. That does not show it was removed")
    assert rem["caveat"] == diff.UNKNOWN_SCOPE_REMOVAL and "not proof of removal" in rem["caveat"]
    nf = next(s for s in sigs if s["type"] == "new_firm")
    assert nf["caveat"] == diff.UNKNOWN_SCOPE and nf["creates_task"] is True      # cautioned, routing unchanged


def test_review_reasons_for_absences_never_claim_removal(tmp_path):
    scenario_with_settings(tmp_path / "a")
    reasons = [r["reason"] for r in json.loads((tmp_path / "a" / "o" / "review_queue.json").read_text())]
    absence = [r for r in reasons if "watched" in r or "not returned" in r]
    assert any("not evidence of removal" in r for r in absence) and any("not a removal" in r for r in absence)
    scenario_unknown_scope(tmp_path / "b")
    reasons = [r["reason"] for r in json.loads((tmp_path / "b" / "o" / "review_queue.json").read_text())]
    assert any("cannot tell removal from un-watching" in r for r in reasons)


# ---------- the whole output is free of overstatements ----------

@pytest.mark.parametrize("scenario", [scenario_with_settings, scenario_unknown_scope])
def test_no_output_text_overstates_authorisation_or_removal(tmp_path, scenario):
    scenario(tmp_path)
    cleaned = _clean(texts(tmp_path))
    for pat in OVERSTATEMENTS:
        m = re.search(pat, cleaned, re.I)
        assert not m, f"overstatement {pat!r} in output: ...{cleaned[max(0, m.start() - 60):m.end() + 60]}..."


def test_the_stored_why_text_for_every_kind_is_free_of_overstatements():
    for kind, text in diff.WHY.items():
        for pat in OVERSTATEMENTS:
            assert not re.search(pat, _clean(text), re.I), (kind, text)


def test_no_source_file_still_contains_the_old_overstated_phrases():
    old = ["is no longer on the register", "No longer on the register", "newly authorised manager", "Stop outreach",
           "is back on the register", "A new fund vehicle was registered", "appeared on the register"]
    for p in list((ROOT / "engine").rglob("*.py")) + [ROOT / "run.py"]:
        src = p.read_text(encoding="utf-8")
        assert not [o for o in old if o in src], (p, [o for o in old if o in src])


# ---------- routing, real changes and cautions are unchanged ----------

def test_routing_is_unchanged_by_the_wording_fix(tmp_path):
    scenario_with_settings(tmp_path)
    plan = json.loads((tmp_path / "o" / "hubspot_plan.json").read_text())
    subjects = sorted(p["task"]["subject"] for p in plan)
    assert subjects == ["[Signal] Synthetic 1 Holdings Ltd: permission added since previous snapshot",
                        "[Signal] Synthetic 1 Holdings Ltd: regulatory status changed",
                        "[Signal] Synthetic 5 Ltd: firm first seen in register data"]       # real changes + one ordinary first appearance
    assert all(p["task"]["priority"] == "MEDIUM" for p in plan)


def test_cautions_stay_visible_in_task_and_brief(tmp_path):
    scenario_unknown_scope(tmp_path)
    plan = json.loads((tmp_path / "o" / "hubspot_plan.json").read_text())
    assert len(plan) == 1 and "Caution: " + diff.UNKNOWN_SCOPE in plan[0]["task"]["body"]
    brief = "\n".join(p.read_text() for p in (tmp_path / "o" / "briefs").glob("*.md"))
    assert "**Caution:** " + diff.UNKNOWN_SCOPE in brief


def test_signals_export_adds_a_label_and_keeps_the_type_key(tmp_path):
    for s in scenario_with_settings(tmp_path):
        assert s["label"] == timing.SIGNAL_LABELS[s["type"]]
    assert {"new_firm", "added_to_watch"} <= {s["type"] for s in json.loads((tmp_path / "o" / "signals.json").read_text())}


def test_demo_style_untagged_firms_keep_their_behaviour_with_the_new_wording():
    untagged = lambda i: F(i, via="")
    sigs = diff.compare([untagged(1), untagged(2)], [untagged(1), untagged(3)])
    assert sorted(s.type for s in sigs) == ["new_firm", "removed_from_register"]
    assert all(s.caveat == "" for s in sigs)
