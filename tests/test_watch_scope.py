"""Watch-configuration safeguard: additions to FRN/search inputs must not be presented as new authorisations,
real changes to already monitored firms stay visible, and unknown scope is FLAGGED, never guessed or silently hidden.
All data is SYNTHETIC. Watch settings here are our own config, not any provider's schema. No demo, no script, no network."""
from __future__ import annotations
import hashlib
import json
import re
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

import run  # noqa: E402
from engine import store  # noqa: E402
from engine.model import Firm, observed_today  # noqa: E402
from engine.notify import timing  # noqa: E402
from engine.signals import diff  # noqa: E402
from engine.sources import companies_house as chmod, fca  # noqa: E402

AS_OF = date(2026, 12, 14)
RECENCY = re.compile(r"\b(now|new|newly|recent|recently|just|this week|today|urgent|fresh|latest|registered)\b", re.I)


def F(i, via="search", status="Authorised", seen="2026-12-01", perms=("AIF",)):
    return Firm(source="fca_register", id_type="fca_frn", source_id=str(i), name=f"Synthetic {i} Ltd", country="GB", status=status,
                permissions=list(perms), seen_on=seen, origin="live", discovered_via=via)


def M(frns=(), terms=(), found_by=None):
    return {"frn_list": sorted(frns), "search_terms": sorted(terms), "found_by": {k: sorted(v) for k, v in (found_by or {}).items()}}


def snaps(tmp, prev, now, prev_meta=None, now_meta=None):
    d = tmp / "d"
    store.save_snapshot("fca_register", prev, on="2026-12-07", root=d, meta=prev_meta)
    store.save_snapshot("fca_register", now, on="2026-12-14", root=d, meta=now_meta)
    assert run.pipeline([], [], [], as_of=AS_OF, mode="live", data_dir=d, out_dir=tmp / "o") == 0
    o = tmp / "o"
    return (json.loads((o / "signals.json").read_text()), json.loads((o / "review_queue.json").read_text()),
            json.loads((o / "hubspot_plan.json").read_text()))


def types(sigs):
    return sorted(s["type"] for s in sigs)


# ---------- unchanged watch settings: current behaviour and policy ----------

def test_unchanged_watch_keeps_new_firm_without_caveat_and_its_task(tmp_path):
    m = M(terms=["capital"], found_by={"1": ["capital"], "2": ["capital"]})
    sigs, review, plan = snaps(tmp_path, [F(1)], [F(1), F(2)], M(terms=["capital"], found_by={"1": ["capital"]}), m)
    assert types(sigs) == ["new_firm"] and sigs[0]["caveat"] == "" and len(plan) == 1
    assert not [r for r in review if "caution" in r["reason"]]


def test_real_changes_to_an_already_monitored_firm_survive_a_widened_watch(tmp_path):
    prev = M(terms=["capital"], found_by={"1": ["capital"]})
    now = M(frns=["9"], terms=["capital", "ventures"], found_by={"1": ["capital"], "9": []})
    sigs, _, plan = snaps(tmp_path, [F(1, status="Registered", perms=("AIF",))], [F(1, status="Authorised", perms=("AIF", "UCITS")), F(9, via="frn_list")], prev, now)
    assert types(sigs) == ["added_to_watch", "permission_added", "status_changed"]
    assert len(plan) == 2                                                  # the two real changes still create tasks


# ---------- added watch inputs ----------

def test_a_newly_watched_frn_is_not_a_new_firm_and_creates_no_task(tmp_path):
    prev, now = M(), M(frns=["7"])
    sigs, review, plan = snaps(tmp_path, [F(1, via="frn_list")], [F(1, via="frn_list"), F(7, via="frn_list")], M(frns=["1"]), M(frns=["1", "7"]))
    s = next(s for s in sigs if s["type"] == "added_to_watch")
    assert s["creates_task"] is False and plan == [] and "does not show when it was authorised" in s["detail"]   # wording corrected: was "not known to be newly authorised"
    assert "new_firm" not in types(sigs)
    assert any(r["reason"] == "signal not routed to a seller" for r in review)


def test_a_firm_found_only_by_a_newly_added_search_term_is_added_to_watch(tmp_path):
    prev = M(terms=["capital"], found_by={"1": ["capital"]})
    now = M(terms=["capital", "ventures"], found_by={"1": ["capital"], "2": ["ventures"]})
    sigs, _, plan = snaps(tmp_path, [F(1)], [F(1), F(2)], prev, now)
    assert types(sigs) == ["added_to_watch"] and plan == []


def test_a_firm_also_found_by_an_old_term_stays_an_ordinary_first_appearance(tmp_path):
    """Provable only when ALL ways it was found are new. One old term means we cannot attribute it to the addition."""
    prev = M(terms=["capital"], found_by={"1": ["capital"]})
    now = M(terms=["capital", "ventures"], found_by={"1": ["capital"], "2": ["capital", "ventures"]})
    sigs, _, plan = snaps(tmp_path, [F(1)], [F(1), F(2)], prev, now)
    assert types(sigs) == ["new_firm"] and sigs[0]["caveat"] == "" and len(plan) == 1


def test_a_firm_not_findable_by_any_recorded_route_is_flagged_unknown(tmp_path):
    prev = M(terms=["capital"], found_by={})
    now = M(terms=["capital"], found_by={})                                # settings recorded, but no route recorded for firm 2
    sigs, _, _ = snaps(tmp_path, [F(1)], [F(1), F(2)], prev, now)
    assert types(sigs) == ["new_firm"] and sigs[0]["caveat"] == diff.UNKNOWN_SCOPE


# ---------- removed watch inputs ----------

def test_a_removed_frn_is_unwatched_not_removed(tmp_path):
    sigs, review, plan = snaps(tmp_path, [F(1, via="frn_list"), F(2, via="frn_list")], [F(1, via="frn_list")], M(frns=["1", "2"]), M(frns=["1"]))
    assert sigs == [] and plan == []
    item = next(r for r in review if "no longer watched" in r["reason"])
    assert item["firm"]["key"] == "fca_frn:2" and item["firm"]["last_seen"] == "2026-12-01"


def test_a_still_watched_direct_lookup_that_is_missing_keeps_the_removal_signal(tmp_path):
    sigs, _, _ = snaps(tmp_path, [F(1, via="frn_list"), F(2, via="frn_list")], [F(1, via="frn_list")], M(frns=["1", "2"]), M(frns=["1", "2"]))
    assert types(sigs) == ["removed_from_register"] and sigs[0]["caveat"] == ""


def test_removed_search_term_is_unwatched_but_a_retained_term_is_still_a_dropout(tmp_path):
    prev = M(terms=["capital", "ventures"], found_by={"1": ["capital"], "2": ["ventures"], "3": ["capital", "ventures"]})
    now = M(terms=["capital"], found_by={"1": ["capital"]})
    sigs, review, _ = snaps(tmp_path, [F(1), F(2), F(3)], [F(1)], prev, now)
    assert sigs == []
    reasons = {r["firm"]["key"]: r["reason"] for r in review if "firm" in r and r.get("source") == "fca_register"}
    assert reasons["fca_frn:2"].startswith("no longer watched")               # only ever found by the removed term
    assert reasons["fca_frn:3"].startswith("no longer watched") is False and "not evidence of removal" in reasons["fca_frn:3"]  # capital still watched


# ---------- migration: older snapshots with no recorded watch settings ----------

def test_migration_unknown_scope_flags_the_ambiguity_and_keeps_policy(tmp_path):
    sigs, review, plan = snaps(tmp_path, [F(1)], [F(1), F(2)])             # neither snapshot has watch settings
    s = sigs[0]
    assert s["type"] == "new_firm" and s["caveat"] == diff.UNKNOWN_SCOPE and s["creates_task"] is True
    assert len(plan) == 1 and "Caution: " + diff.UNKNOWN_SCOPE in plan[0]["task"]["body"]     # not suppressed, not claimed as new
    assert any(r["reason"].startswith("task created with a caution") for r in review)


def test_migration_old_snapshot_files_are_never_rewritten(tmp_path):
    d = tmp_path / "d"
    old = store.save_snapshot("fca_register", [F(1)], on="2026-12-07", root=d)
    before = hashlib.sha256(old.read_bytes()).hexdigest()
    store.save_snapshot("fca_register", [F(1), F(2)], on="2026-12-14", root=d, meta=M(terms=["capital"], found_by={"2": ["capital"]}))
    run.pipeline([], [], [], as_of=AS_OF, mode="live", data_dir=d, out_dir=tmp_path / "o")
    assert hashlib.sha256(old.read_bytes()).hexdigest() == before
    assert not (d / "snapshots" / "fca_register" / "_watch" / "2026-12-07.json").exists()      # no settings invented for it


def test_unknown_scope_removal_is_kept_with_a_caution_and_flagged(tmp_path):
    sigs, review, _ = snaps(tmp_path, [F(1, via="frn_list"), F(2, via="frn_list")], [F(1, via="frn_list")])
    assert types(sigs) == ["removed_from_register"] and sigs[0]["caveat"] == diff.UNKNOWN_SCOPE_REMOVAL
    assert any("cannot tell removal from un-watching" in r["reason"] for r in review)


@pytest.mark.parametrize("junk", ["{broken", "[]", '{"frn_list": 1}', '{"frn_list": [], "search_terms": [], "found_by": {"1": "x"}}'])
def test_corrupt_or_malformed_settings_count_as_unknown(tmp_path, junk):
    d = tmp_path / "d"
    store.save_snapshot("fca_register", [F(1)], on="2026-12-07", root=d, meta=M(terms=["capital"], found_by={"1": ["capital"]}))
    store.save_snapshot("fca_register", [F(1), F(2)], on="2026-12-14", root=d, meta=M(terms=["capital"], found_by={"1": ["capital"], "2": ["capital"]}))
    bad = d / "snapshots" / "fca_register" / "_watch" / "2026-12-07.json"
    bad.write_text(junk, encoding="utf-8")
    assert store.latest_two_meta("fca_register", d)[0] is None
    run.pipeline([], [], [], as_of=AS_OF, mode="live", data_dir=d, out_dir=tmp_path / "o")
    s = json.loads((tmp_path / "o" / "signals.json").read_text())
    assert [x["caveat"] for x in s] == [diff.UNKNOWN_SCOPE] and bad.read_text() == junk     # flagged, and the file is left alone


# ---------- the settings are recorded next to the snapshot, as evidence ----------

def test_settings_sidecar_is_separate_from_the_snapshot_and_never_overwritten(tmp_path):
    d = tmp_path / "d"
    p = store.save_snapshot("fca_register", [F(1)], on="2026-12-14", root=d, meta=M(terms=["a"]))
    assert json.loads(p.read_text())[0]["source_id"] == "1"                  # the snapshot is still a plain list of firms
    side = p.parent / "_watch" / p.name
    before = side.read_bytes()
    with pytest.raises(store.SnapshotRejected):
        store.save_snapshot("fca_register", [F(1), F(2)], on="2026-12-14", root=d, meta=M(terms=["a", "b"]))
    assert side.read_bytes() == before and len(json.loads(p.read_text())) == 1
    store.save_snapshot("fca_register", [F(1), F(2)], on="2026-12-14", root=d, meta=M(terms=["a"]))   # same settings: fine
    assert len(list(p.parent.glob("*.json"))) == 1                            # the sidecar is not mistaken for a snapshot


def test_fca_fetch_records_what_it_asked_for_and_which_term_found_which_firm(monkeypatch):
    monkeypatch.setitem(fca.WATCHLIST, "fca", {"firm_reference_numbers": ["1"], "search_terms": ["b", "a"]})
    monkeypatch.setattr(fca.time, "sleep", lambda s: None)
    monkeypatch.setattr(fca, "search", lambda t: {"a": ["1", "2"], "b": ["2"]}[t])
    monkeypatch.setattr(fca, "_get", lambda path, params=None: [] if path.endswith("/Permissions") else [{"Organisation Name": "Synthetic Ltd", "Status": "Authorised"}])
    got = fca.fetch()
    assert got.meta == {"frn_list": ["1"], "search_terms": ["a", "b"], "found_by": {"1": ["a"], "2": ["a", "b"]}}


def test_fetch_live_saves_the_settings_with_the_snapshot(monkeypatch, tmp_path):
    from engine.sources.errors import Fetched
    monkeypatch.setattr(run.fca, "check_status", lambda: (True, "ok"))
    monkeypatch.setattr(run.fca, "fetch", lambda: Fetched([F(1, seen=observed_today())], [], M(terms=["a"], found_by={"1": ["a"]})))
    monkeypatch.setattr(run.companies_house, "check_status", lambda: (False, "missing"))
    monkeypatch.setattr(run.cssf, "fetch", lambda: [])
    monkeypatch.setattr(run.jobs, "fetch", lambda: [])
    assert run.fetch_live(tmp_path)[3] == {"fca"}
    (side,) = list((tmp_path / "snapshots" / "fca_register" / "_watch").glob("*.json"))
    assert json.loads(side.read_text())["found_by"] == {"1": ["a"]}


# ---------- truth in wording, including Companies House ----------

def test_no_label_or_stored_wording_claims_a_new_registration_or_authorisation():
    for kind, label in timing.SIGNAL_LABELS.items():
        assert not RECENCY.search(label), (kind, label)
    for kind in ("new_firm", "added_to_watch", "new_fund_entity", "permission_added", "status_changed", "fund_ops_job"):
        assert not RECENCY.search(diff.WHY[kind]), (kind, diff.WHY[kind])         # stored in signals.json, not only shown


def test_companies_house_entity_is_labelled_as_found_in_results_never_as_a_new_registration(tmp_path, monkeypatch):
    monkeypatch.setitem(chmod.WATCHLIST, "companies_house", {"name_keywords": []})
    monkeypatch.setattr(chmod, "_get", lambda path, params: {"items": [{"company_name": "Synthetic Fund LP", "company_number": "LP1", "company_status": "active"}]})
    entity = chmod.fetch()[0]
    assert entity.discovered_via == "search" and entity.event_date == "" and entity.seen_on  # seen_on is today by design
    entity.seen_on = "2026-12-14"                                             # pinned: this test must not depend on the clock
    assert run.run_mode("live", AS_OF, tmp_path / "d", tmp_path / "o", lambda: ([entity], [], [], {"companies_house"}, [])) == 0
    plan = json.loads((tmp_path / "o" / "hubspot_plan.json").read_text())
    sig = json.loads((tmp_path / "o" / "signals.json").read_text())[0]
    text = plan[0]["task"]["subject"] + "\n" + plan[0]["task"]["body"] + "\n" + sig["detail"] + "\n" + sig["why_it_matters"]
    assert plan[0]["task"]["subject"] == "[Signal] Synthetic Fund LP: entity found in Companies House results"
    assert not RECENCY.search(text.replace("Synthetic Fund LP", "")), text


def test_hubspot_subjects_use_labels_not_type_names(tmp_path):
    sigs, _, plan = snaps(tmp_path, [F(1)], [F(1), F(2)], M(terms=["a"], found_by={"1": ["a"]}), M(terms=["a"], found_by={"1": ["a"], "2": ["a"]}))
    assert plan[0]["task"]["subject"] == "[Signal] Synthetic 2 Ltd: firm first seen in register data"
