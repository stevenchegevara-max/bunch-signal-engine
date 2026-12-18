"""Approved FCA search-dropout policy: a search-found firm that misses repeatedly is kept as a clearly NON-CURRENT
last-seen reference (original observation date, no expiry), never creates a task or a removal, and a later return is
compared with its last valid observation. All data is SYNTHETIC; watch settings are our own config, not a provider schema."""
from __future__ import annotations
import hashlib
import json
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

import run  # noqa: E402
from engine import store  # noqa: E402
from engine.model import Firm  # noqa: E402
from engine.signals import diff  # noqa: E402

AS_OF = date(2026, 12, 28)
LIVE = {"live", "export"}


def F(i, via="search", status="Authorised", seen="2026-12-01", perms=("AIF",), name=None, origin="live"):
    return Firm(source="fca_register", id_type="fca_frn", source_id=str(i), name=name or f"Synthetic {i} Ltd", country="GB",
                status=status, permissions=list(perms), seen_on=seen, origin=origin, discovered_via=via)


def M(frns=(), terms=("capital",), found_by=None):
    return {"frn_list": sorted(frns), "search_terms": sorted(terms), "found_by": {k: sorted(v) for k, v in (found_by or {}).items()}}


WATCH = M(found_by={"1": ["capital"], "2": ["capital"], "3": ["capital"]})


def seed(d, days):
    """days: {date: [firms]} saved as dated live snapshots with the same watch settings."""
    for on, firms in days.items():
        store.save_snapshot("fca_register", firms, on=on, root=d, meta=WATCH)


def go(tmp, name="o", as_of=AS_OF, fresh=None):
    d, o = tmp / "d", tmp / name
    assert run.pipeline([], [], [], as_of=as_of, mode="live", data_dir=d, out_dir=o, fresh=fresh) == 0
    return (json.loads((o / "signals.json").read_text()), json.loads((o / "review_queue.json").read_text()),
            json.loads((o / "hubspot_plan.json").read_text()))


def snap_hashes(d):
    return {str(p.relative_to(d)): hashlib.sha1(p.read_bytes()).hexdigest() for p in sorted((d / "snapshots").rglob("*")) if p.is_file()}


def carried(review):
    return [r for r in review if r.get("current") is False]


# ---------- repeated misses ----------

def test_repeated_misses_keep_a_non_current_reference_with_its_original_date_and_no_signal_or_task(tmp_path):
    d = tmp_path / "d"
    seed(d, {"2026-12-01": [F(1), F(2)], "2026-12-08": [F(1)], "2026-12-15": [F(1)], "2026-12-22": [F(1)]})
    sigs, review, plan = go(tmp_path)
    assert sigs == [] and plan == []
    c = carried(review)
    assert [r["firm"]["key"] for r in c] == ["fca_frn:2"]
    r = c[0]
    assert r["kind"] == "search_miss" and r["fresh"] is False and r["current"] is False
    assert r["firm"]["last_seen"] == "2026-12-01" and r["firm"]["last_seen_snapshot"] == "2026-12-01"
    assert r["firm"]["days_since_last_seen"] == 27
    assert "not evidence of removal" in r["reason"] and "NOT current" in r["reason"]
    assert not any("removed" in s["type"] for s in sigs)


def test_reference_has_no_expiry_it_is_still_listed_a_year_later(tmp_path):
    d = tmp_path / "d"
    seed(d, {"2026-12-01": [F(1), F(2)], "2026-12-08": [F(1)], "2026-12-15": [F(1)]})
    _, review, _ = go(tmp_path, as_of=date(2028, 6, 1))
    c = carried(review)
    assert len(c) == 1 and c[0]["firm"]["days_since_last_seen"] > 500 and c[0]["firm"]["last_seen"] == "2026-12-01"


def test_first_miss_keeps_the_existing_dropout_item_and_is_not_double_listed(tmp_path):
    d = tmp_path / "d"
    seed(d, {"2026-12-01": [F(1), F(2)], "2026-12-08": [F(1), F(2)], "2026-12-15": [F(1)]})
    sigs, review, _ = go(tmp_path)
    assert sigs == [] and carried(review) == []
    assert sum("search-discovered firm not returned" in r["reason"] for r in review) == 1


def test_carried_record_never_enters_matching_or_routing(tmp_path):
    d = tmp_path / "d"
    seed(d, {"2026-12-01": [F(1), F(2)], "2026-12-08": [F(1)], "2026-12-15": [F(1)]})
    go(tmp_path)
    claims = (tmp_path / "o" / "id_claims.json").read_text()
    assert "Synthetic 2 Ltd" not in claims and "fca_frn:2" not in claims


def test_firm_not_found_by_a_failed_fca_fetch_is_not_reported_as_a_miss(tmp_path):
    d = tmp_path / "d"
    seed(d, {"2026-12-01": [F(1), F(2)], "2026-12-08": [F(1)], "2026-12-15": [F(1)]})
    sigs, review, _ = go(tmp_path, fresh={"cssf"})            # FCA was not fetched in this run
    assert sigs == [] and carried(review) == []


# ---------- returns ----------

def test_return_with_no_change_is_not_an_event_and_creates_no_task(tmp_path):
    d = tmp_path / "d"
    seed(d, {"2026-12-01": [F(1), F(2)], "2026-12-08": [F(1)], "2026-12-15": [F(1)], "2026-12-22": [F(1), F(2, seen="2026-12-22")]})
    sigs, review, plan = go(tmp_path)
    assert [s["type"] for s in sigs] == ["returned_to_register"] and not sigs[0]["creates_task"] and plan == []
    assert carried(review) == []


def test_return_with_changes_compares_with_the_last_valid_observation_and_is_labelled(tmp_path):
    d = tmp_path / "d"
    seed(d, {"2026-12-01": [F(1), F(2)], "2026-12-08": [F(1)], "2026-12-15": [F(1)],
             "2026-12-22": [F(1), F(2, status="Cancelled", perms=("AIF", "Depositary"), name="Synthetic 2 Capital Ltd", seen="2026-12-22")]})
    sigs, review, plan = go(tmp_path)
    by = {s["type"]: s for s in sigs}
    assert sorted(by) == ["name_changed", "permission_added", "returned_to_register", "status_changed"]
    assert not by["returned_to_register"]["creates_task"]
    for t in ("status_changed", "permission_added", "name_changed"):
        s = by[t]
        assert "Detected by comparing two observations" in s["detail"] and "2026-12-01" in s["detail"]
        assert "does not say when it changed" in s["detail"]
        assert s["event_date"] == "" and s["observed_on"] == "2026-12-22"          # no invented event date
        assert "Detected between two observations" in s["caveat"]
    assert "Permission added since the last valid observation: Depositary." in by["permission_added"]["detail"]
    # undated policy: existing gates and rules.yaml apply. status_changed and permission_added create tasks; name_changed is
    # configured review-only, so it does not.
    blob = json.dumps(plan).lower()
    assert len(plan) == 2 and "permission added" in blob and "status changed" in blob and "name changed" not in blob
    assert any("task created with a caution" in r["reason"] for r in review)


def test_return_changes_still_pass_through_the_freshness_gate(tmp_path):
    d = tmp_path / "d"
    seed(d, {"2026-12-01": [F(1), F(2)], "2026-12-08": [F(1)], "2026-12-15": [F(1)],
             "2026-12-22": [F(1), F(2, status="Cancelled", seen="2026-06-01")]})        # observation older than 90 days
    sigs, review, plan = go(tmp_path)
    assert "status_changed" in {s["type"] for s in sigs} and plan == []
    assert any("freshness stale" in r["reason"] for r in review)


def test_return_with_unknown_observation_date_fails_closed(tmp_path):
    d = tmp_path / "d"
    seed(d, {"2026-12-01": [F(1), F(2)], "2026-12-08": [F(1)], "2026-12-15": [F(1)],
             "2026-12-22": [F(1), F(2, status="Cancelled", seen="")]})
    sigs, review, plan = go(tmp_path)
    assert plan == [] and any("freshness unknown" in r["reason"] for r in review)


def test_reference_date_is_shown_as_unknown_not_guessed_when_the_old_record_had_none(tmp_path):
    d = tmp_path / "d"
    seed(d, {"2026-12-01": [F(1), F(2, seen="")], "2026-12-08": [F(1)], "2026-12-15": [F(1)],
             "2026-12-22": [F(1), F(2, status="Cancelled", seen="2026-12-22")]})
    sigs, _, _ = go(tmp_path)
    st = [s for s in sigs if s["type"] == "status_changed"][0]
    assert "unknown (snapshot dated 2026-12-01)" in st["detail"]


def test_duplicate_conflicting_old_rows_are_not_compared(tmp_path):
    d = tmp_path / "d"
    store.save_snapshot("fca_register", [F(1), F(2), F(2, status="Cancelled")], on="2026-12-01", root=d, meta=WATCH)
    seed(d, {"2026-12-08": [F(1)], "2026-12-15": [F(1)], "2026-12-22": [F(1), F(2, status="Suspended", seen="2026-12-22")]})
    sigs, review, _ = go(tmp_path)
    assert [s["type"] for s in sigs] == ["returned_to_register"] and carried(review) == []


# ---------- watch scope ----------

def test_deliberate_watch_removal_is_distinguished_from_a_search_miss(tmp_path):
    d = tmp_path / "d"
    store.save_snapshot("fca_register", [F(1), F(2)], on="2026-12-01", root=d, meta=M(terms=["capital", "ventures"], found_by={"1": ["capital"], "2": ["ventures"]}))
    for on in ("2026-12-08", "2026-12-15"):
        store.save_snapshot("fca_register", [F(1)], on=on, root=d, meta=M(terms=["capital"], found_by={"1": ["capital"]}))
    sigs, review, _ = go(tmp_path)
    c = carried(review)
    assert sigs == [] and [r["kind"] for r in c] == ["unwatched"] and "deliberate change" in c[0]["reason"]


def test_unrecorded_settings_are_flagged_as_ambiguous_not_called_a_miss_or_a_removal(tmp_path):
    d = tmp_path / "d"
    store.save_snapshot("fca_register", [F(1), F(2)], on="2026-12-01", root=d)             # no watch settings recorded
    store.save_snapshot("fca_register", [F(1)], on="2026-12-08", root=d)
    store.save_snapshot("fca_register", [F(1)], on="2026-12-15", root=d)
    sigs, review, _ = go(tmp_path)
    c = carried(review)
    assert sigs == [] and [r["kind"] for r in c] == ["scope_unknown"]
    assert "cannot be told apart" in c[0]["reason"]


def test_a_direct_frn_firm_is_not_turned_into_a_reference_by_this_policy(tmp_path):
    d = tmp_path / "d"
    m = M(frns=["2"], found_by={})
    store.save_snapshot("fca_register", [F(1, via="frn_list"), F(2, via="frn_list")], on="2026-12-01", root=d, meta=M(frns=["1", "2"], terms=[]))
    store.save_snapshot("fca_register", [F(1, via="frn_list")], on="2026-12-08", root=d, meta=M(frns=["1", "2"], terms=[]))
    store.save_snapshot("fca_register", [F(1, via="frn_list")], on="2026-12-15", root=d, meta=M(frns=["1", "2"], terms=[]))
    _, review, _ = go(tmp_path)
    assert carried(review) == []


# ---------- origin isolation and fail-closed reads ----------

def test_non_live_origins_never_become_the_reference(tmp_path):
    d = tmp_path / "d"
    seed(d, {"2026-12-08": [F(1)], "2026-12-15": [F(1)]})
    sd = d / "snapshots" / "fca_register"
    for day, origin, name in (("2026-12-01", "historical", "Hist Firm 9"), ("2026-12-02", "fixture", "Synthetic 9 (example)"), ("2026-12-03", "", "Old Unlabelled 9")):
        (sd / f"{day}.json").write_text(json.dumps([F(9, origin=origin, name=name, seen="").to_dict()]), encoding="utf-8")
    before = {p.name: p.read_bytes() for p in sd.glob("*.json")}
    assert store.last_observations("fca_register", d, LIVE).keys() == {"fca_frn:1"}
    sigs, review, _ = go(tmp_path)
    assert sigs == [] and carried(review) == []
    assert {p.name: p.read_bytes() for p in sd.glob("*.json")} == before


def test_corrupt_or_mixed_snapshots_still_fail_closed_for_references(tmp_path):
    d = tmp_path / "d"
    seed(d, {"2026-12-01": [F(1), F(2)], "2026-12-08": [F(1)], "2026-12-15": [F(1)]})
    p = d / "snapshots" / "fca_register" / "2026-12-01.json"
    p.write_text("{truncated", encoding="utf-8")
    with pytest.raises(ValueError):
        store.last_observations("fca_register", d, LIVE)
    p.write_text(json.dumps([F(1).to_dict(), F(2, origin="fixture", name="X (example)").to_dict()]), encoding="utf-8")
    with pytest.raises(store.SnapshotRejected):
        store.last_observations("fca_register", d, LIVE)
    assert run.run_mode("live", AS_OF, d, tmp_path / "o2", lambda: ([], [], [], {"cssf"})) == 1     # run fails, nothing routed
    assert not (tmp_path / "o2" / "signals.json").exists()


# ---------- preservation, idempotence ----------

def test_snapshots_are_never_modified_and_reruns_are_identical(tmp_path):
    d = tmp_path / "d"
    seed(d, {"2026-12-01": [F(1), F(2)], "2026-12-08": [F(1)], "2026-12-15": [F(1)],
             "2026-12-22": [F(1), F(2, status="Cancelled", seen="2026-12-22")]})
    before = snap_hashes(d)
    a = go(tmp_path, "oa")
    b = go(tmp_path, "ob")
    assert a == b and snap_hashes(d) == before
    assert not list((d / "snapshots").rglob("*.tmp"))
    # nothing was written back as a carried snapshot: the only snapshot dates are the ones we saved
    assert sorted(p.name for p in (d / "snapshots" / "fca_register").glob("*.json")) == ["2026-12-01.json", "2026-12-08.json", "2026-12-15.json", "2026-12-22.json"]


def test_a_failed_or_partial_fetch_cannot_replace_a_snapshot_so_it_cannot_create_references(tmp_path):
    d = tmp_path / "d"
    seed(d, {"2026-12-15": [F(1), F(2), F(3)]})
    p = d / "snapshots" / "fca_register" / "2026-12-15.json"
    b = p.read_bytes()
    with pytest.raises(store.SnapshotRegression):
        store.save_snapshot("fca_register", [F(1)], on="2026-12-15", root=d, meta=WATCH)
    assert p.read_bytes() == b


def test_helper_returns_nothing_for_firms_in_current_or_previous_snapshot():
    h = {"fca_frn:2": store.LastSeen(F(2), "2026-12-01", WATCH)}
    assert diff.search_miss_references([], [F(2)], h, WATCH) == []
    assert diff.search_miss_references([F(2)], [], h, WATCH) == []
    assert len(diff.search_miss_references([], [], h, WATCH)) == 1


def test_no_recency_words_in_the_new_wording():
    import re
    h = {"fca_frn:2": store.LastSeen(F(2), "2026-12-01", None)}
    texts = [_t for _t in diff._between(h["fca_frn:2"])]
    bad = re.compile(r"\b(now|new|newly|recent|recently|just|this week|today|urgent|latest|registered)\b", re.I)
    assert not [t for t in texts if bad.search(t)]


# ---------- wording for changes detected between observations (shared task text) ----------

import hashlib as _h  # noqa: E402
import re  # noqa: E402
from engine.notify import timing  # noqa: E402

RETURN_DAYS = {"2026-12-01": [F(1), F(2)], "2026-12-08": [F(1)], "2026-12-15": [F(1)],
               "2026-12-22": [F(1), F(2, status="Cancelled", perms=("AIF", "Depositary"), seen="2026-12-22")]}
ORDINARY_DAYS = {"2026-12-08": [F(1), F(2)], "2026-12-15": [F(1), F(2, status="Cancelled", perms=("AIF", "Depositary"), seen="2026-12-15")]}
RECENCY = re.compile(r"\b(now|new|newly|recent|recently|just|this week|today|urgent|latest|fresh|registered|immediately)\b", re.I)


def test_between_observation_tasks_do_not_say_previous_snapshot_in_brief_or_hubspot(tmp_path):
    seed(tmp_path / "d", RETURN_DAYS)
    sigs, _, plan = go(tmp_path)
    assert {s["compared_with"] for s in sigs if s["type"] in ("status_changed", "permission_added", "name_changed")} == {"last_valid_observation"}
    assert sigs and len(plan) == 2
    blob = json.dumps(plan) + "".join(p.read_text() for p in (tmp_path / "o" / "briefs").glob("*.md"))
    assert "previous snapshot" not in blob and "previous register snapshot" not in blob
    assert "last valid observation" in blob and "does not say when" in blob
    assert "Event date: unknown" in blob and "permission added since last valid observation" in blob
    assert not RECENCY.search(timing.NEUTRAL_WHY_BETWEEN["status_changed"] + timing.NEUTRAL_WHY_BETWEEN["permission_added"] + timing.NEUTRAL_WHY_BETWEEN["name_changed"]
                              + timing.LABEL_BETWEEN["permission_added"])


def test_ordinary_previous_snapshot_comparison_keeps_its_original_wording_and_label(tmp_path):
    seed(tmp_path / "d", ORDINARY_DAYS)
    sigs, _, plan = go(tmp_path)
    assert {s["compared_with"] for s in sigs} == {""}
    blob = json.dumps(plan)
    assert "permission added since previous snapshot" in blob and "differs from our previous snapshot" in blob
    assert "last valid observation" not in blob


def test_routing_gates_and_undated_policy_are_unchanged_by_the_wording(tmp_path):
    seed(tmp_path / "d", RETURN_DAYS)
    _, review, plan = go(tmp_path)
    assert all(p["gates"]["passed"] and p["gates"]["event"] == "unknown" for p in plan)
    assert all(p["task"]["priority"] == "MEDIUM" for p in plan)
    assert any("task created with a caution" in r["reason"] for r in review)


def test_dedupe_keys_are_stable_and_do_not_depend_on_the_wording(tmp_path):
    seed(tmp_path / "d", RETURN_DAYS)
    _, _, a = go(tmp_path, "oa")
    _, _, b = go(tmp_path, "ob")
    assert [p["dedupe_key"] for p in a] == [p["dedupe_key"] for p in b] and len({p["dedupe_key"] for p in a}) == 2
    sigs = json.loads((tmp_path / "oa" / "signals.json").read_text())
    for p in a:                                   # key = canonical id | type | detail | source url: no label or why text in it
        m = [x for x in sigs if x["detail"] in p["task"]["body"]]
        assert len(m) == 1
        expect = _h.sha256("|".join([p["company"]["regulator_id"], m[0]["type"], m[0]["detail"], m[0]["source_url"]]).encode()).hexdigest()[:24]
        assert p["dedupe_key"] == expect
