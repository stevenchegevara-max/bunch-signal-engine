"""Provenance, dates, quarantine, gates, relationships. All data is SYNTHETIC and fixed-date: no clock, no network.
Shapes here are NOT real FCA, Companies House or CSSF schemas."""
from __future__ import annotations
import hashlib
import json
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

import run  # noqa: E402
from engine import alerts, store  # noqa: E402
from engine.crm import hubspot  # noqa: E402
from engine.model import Firm  # noqa: E402
from engine.sources import cssf, fca  # noqa: E402
from engine.sources.errors import IncompleteFetch, SchemaError  # noqa: E402
from engine.trust import freshness as fr  # noqa: E402
from engine.trust import match  # noqa: E402
from engine.trust.relationships import InvalidRelationship, Relationship, RelationshipLog  # noqa: E402

AS_OF = date(2026, 12, 14)


def F(i, seen="2026-12-01", origin="live", name=None, status="Authorised", **kw):
    return Firm(source="fca_register", id_type="fca_frn", source_id=str(i), name=f"Synthetic {i} Ltd" if name is None else name, country="GB",
                status=status, permissions=["AIF"], seen_on=seen, origin=origin, **kw)


def tree(root: Path) -> dict:
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(root.rglob("*")) if p.is_file()}


# ---------- snapshot validation: incorrectly dated, mixed or mislabelled data never becomes a snapshot ----------

@pytest.mark.parametrize("bad", [
    [F(1, seen="2026-12-20")],                         # observed after the snapshot day
    [F(1, seen="not a date")],
    [F(1, seen="2026-02-30")],
    [F(1, event_date="2027-01-01")],                   # event in the future
    [F(1), F(2, origin="fixture")],                    # mixed origins
    [F(1, name="Fund (example)")],                     # an example name posing as live data
    [F(1, name="")],
    [Firm(source="fca_register", id_type="fca_frn", source_id="", name="X Ltd", origin="live")],
])
def test_bad_snapshots_are_rejected_and_the_good_one_is_untouched(tmp_path, bad):
    good = store.save_snapshot("fca_register", [F(1), F(2)], on="2026-12-07", root=tmp_path)
    before = tree(tmp_path)
    with pytest.raises(store.SnapshotRejected) as e:
        store.save_snapshot("fca_register", bad, on="2026-12-14", root=tmp_path)
    assert e.value.problems
    assert tree(tmp_path) == before and good.exists()   # nothing new, nothing changed, no temp file


def test_unknown_dates_are_allowed_but_stay_unknown(tmp_path):
    store.save_snapshot("cssf_register", [F(1, seen="", origin="export")], on="2026-12-07", root=tmp_path)
    assert store.latest_two("cssf_register", tmp_path)[1][0].seen_on == ""


def test_fixture_with_example_names_is_valid_as_a_fixture(tmp_path):
    store.save_snapshot("fca_register", [F(1, origin="fixture", name="Fund (example)", seen="2026-12-07")], on="2026-12-07", root=tmp_path)


# ---------- fixtures and live data are separated ----------

def test_live_run_ignores_origin_less_and_fixture_snapshots_without_touching_them(tmp_path, capsys):
    """Existing data/snapshots written by earlier demos have no origin. A live run must not diff against them."""
    d = tmp_path / "d" / "snapshots" / "fca_register"
    d.mkdir(parents=True)
    legacy = [{"source": "fca_register", "id_type": "fca_frn", "source_id": "900001", "name": "Old Demo (example)", "country": "GB",
               "status": "Authorised", "seen_on": ""}]
    (d / "2026-12-07.json").write_text(json.dumps(legacy), encoding="utf-8")
    (d / "2026-12-14.json").write_text(json.dumps(legacy + [{**legacy[0], "source_id": "900002"}]), encoding="utf-8")
    before = tree(tmp_path / "d")
    assert run.pipeline([], [], [], as_of=AS_OF, mode="live", data_dir=tmp_path / "d", out_dir=tmp_path / "o") == 0
    assert json.loads((tmp_path / "o" / "signals.json").read_text()) == []
    assert json.loads((tmp_path / "o" / "hubspot_plan.json").read_text()) == []
    assert "not from a live source were left alone" in capsys.readouterr().out
    after = tree(tmp_path / "d")
    assert {k: v for k, v in after.items() if k.startswith("snapshots")} == before   # legacy files byte-identical
    assert {k for k in after if not k.startswith("snapshots")} == {"state/run_log.json"}   # only the run log was added


def test_demo_run_ignores_live_snapshots(tmp_path):
    store.save_snapshot("fca_register", [F(1)], on="2026-12-01", root=tmp_path / "d")
    store.save_snapshot("fca_register", [F(1), F(2)], on="2026-12-08", root=tmp_path / "d")
    run.pipeline([], [], [], as_of=AS_OF, mode="demo", data_dir=tmp_path / "d", out_dir=tmp_path / "o")
    assert json.loads((tmp_path / "o" / "signals.json").read_text()) == []


def test_a_company_record_with_the_wrong_origin_is_kept_for_review_not_used(tmp_path):
    ch = [Firm(source="companies_house", id_type="ch_number", source_id="LP1", name="Fund LP", country="GB", ch_number="LP1",
               seen_on="2026-12-14", origin="fixture")]
    run.pipeline(ch, [], [], as_of=AS_OF, mode="live", data_dir=tmp_path / "d", out_dir=tmp_path / "o")
    review = json.loads((tmp_path / "o" / "review_queue.json").read_text())
    assert any("origin fixture not allowed" in r["reason"] and r["record"]["source_id"] == "LP1" for r in review)
    assert json.loads((tmp_path / "o" / "hubspot_plan.json").read_text()) == []


def test_demo_loads_every_record_as_fixture(tmp_path):
    ch, _, _ = run.load_demo(tmp_path)
    assert {f.origin for f in ch} == {"fixture"}
    assert all(f.origin == "fixture" for src in ("fca_register", "cssf_register") for f in store.latest_two(src, tmp_path)[1])


def test_real_sources_label_their_records_live_or_export(monkeypatch, tmp_path):
    monkeypatch.setattr(fca, "_get", lambda path, params=None: [] if path.endswith("/Permissions") else [{"Organisation Name": "Synthetic Ltd", "Status": "Authorised"}])
    assert fca.get_firm("1").origin == "live"
    p = tmp_path / "c.csv"
    p.write_text("CSSF ID,Name\nA1,Synthetic SA\n", encoding="utf-8")
    f = cssf.read_csv(p)[0]
    assert f.origin == "export" and f.seen_on == ""      # an export is labelled, and still has no per-row date


# ---------- rejected data is retained with the reason ----------

def _live(monkeypatch, fca_fetch):
    monkeypatch.setattr(run.fca, "check_status", lambda: (True, "ok"))
    monkeypatch.setattr(run.fca, "fetch", fca_fetch)
    monkeypatch.setattr(run.companies_house, "check_status", lambda: (False, "missing"))
    monkeypatch.setattr(run.cssf, "fetch", lambda: [])
    monkeypatch.setattr(run.jobs, "fetch", lambda: [])


def test_partial_fetch_is_quarantined_with_records_and_reason_and_snapshot_is_unchanged(monkeypatch, tmp_path):
    good = store.save_snapshot("fca_register", [F(1)], on="2026-12-07", root=tmp_path)
    snap = good.read_bytes()
    def partial():
        raise IncompleteFetch("1 requested FRN(s) could not be read completely", partial=[F(1), F(3)], details={"problems": {"2": "returned nothing"}})
    _live(monkeypatch, partial)
    assert run.fetch_live(tmp_path)[3] == set()
    assert good.read_bytes() == snap and [p.name for p in good.parent.iterdir()] == ["2026-12-07.json"]
    q = sorted((tmp_path / "quarantine" / "fca_register").glob("*.json"))
    assert len(q) == 1
    body = json.loads(q[0].read_text())
    assert body["error_type"] == "IncompleteFetch" and body["details"]["problems"] == {"2": "returned nothing"}
    assert [r["source_id"] for r in body["records"]] == ["1", "3"]


def test_quarantine_never_overwrites_and_never_stores_unexpected_error_text(monkeypatch, tmp_path):
    def boom():
        raise RuntimeError("https://x.example/?key=SECRET-TOKEN-123")
    _live(monkeypatch, boom)
    run.fetch_live(tmp_path)
    run.fetch_live(tmp_path)
    q = sorted((tmp_path / "quarantine" / "fca_register").glob("*.json"))
    assert len(q) == 2                                              # second failure got its own file
    assert all("SECRET-TOKEN-123" not in p.read_text() for p in q)


def test_rejected_snapshot_goes_to_quarantine_with_the_problems(monkeypatch, tmp_path):
    _live(monkeypatch, lambda: [F(1, seen="2099-01-01")])
    assert run.fetch_live(tmp_path)[3] == set()
    assert not list((tmp_path / "snapshots" / "fca_register").glob("*.json"))
    body = json.loads(next((tmp_path / "quarantine" / "fca_register").glob("*.json")).read_text())
    assert body["error_type"] == "SnapshotRejected" and body["details"]["problems"] and body["records"]


def test_fca_fetch_reads_everything_it_can_and_keeps_the_partial_result(monkeypatch):
    monkeypatch.setitem(fca.WATCHLIST, "fca", {"firm_reference_numbers": ["1", "2", "3"], "search_terms": []})
    monkeypatch.setattr(fca.time, "sleep", lambda s: None)
    def rows(path, params=None):
        if path.endswith("/Permissions"):
            return []
        return [] if path.endswith("/2") else [{"Organisation Name": "Synthetic Ltd", "Status": "Authorised"}]
    monkeypatch.setattr(fca, "_get", rows)
    with pytest.raises(IncompleteFetch) as e:
        fca.fetch()
    assert [f.source_id for f in e.value.partial] == ["1", "3"] and e.value.details["problems"] == {"2": "returned nothing"}


def test_cssf_rejected_rows_are_retained(tmp_path):
    p = tmp_path / "c.csv"
    p.write_text("CSSF ID,Name\nA1,Good SA\n,No id SA\n", encoding="utf-8")
    with pytest.raises(IncompleteFetch) as e:
        cssf.read_csv(p)
    assert [f.source_id for f in e.value.partial] == ["A1"] and e.value.details["rejected_rows"] == [{"CSSF ID": "", "Name": "No id SA"}]


def test_match_keeps_the_losing_claim_on_the_record_and_in_review():
    res = match.build([F(1, ch_number="OC1"), F(2, ch_number="OC1")])
    loser = res.records["fca_frn:2"]
    claim = [h for h in loser.history if h.get("field") == "id_claim"]
    assert claim and claim[0]["value"] == "ch_number:OC1" and claim[0]["status"] == "rejected" and claim[0]["held_by"] == "fca_frn:1"
    item = next(r for r in res.review if r.get("shared_id") == "ch_number:OC1")
    assert item["firm"]["ids"]["fca_frn"] == "2" and item["held_by_a"]["fca_frn"] == "1" and item["firm"]["source"] == "fca_register"


# ---------- event date is not observed date; old events are not urgent; no default limit ----------

@pytest.mark.parametrize("value,limit,status", [
    ("", None, fr.UNKNOWN), (None, 30, fr.UNKNOWN),
    ("2026-12-10", None, fr.RECENT), ("2020-01-01", None, fr.RECENT),   # no limit configured: age alone never blocks
    ("2020-01-01", 30, fr.OLD), ("2026-11-14", 30, fr.RECENT), ("2026-11-13", 30, fr.OLD),   # boundary: exactly 30 days is allowed
    ("2026-12-15", None, fr.INVALID), ("garbage", 30, fr.INVALID), (20261210, None, fr.INVALID),
])
def test_assess_event(value, limit, status):
    assert fr.assess_event(value, AS_OF, limit)[0] == status


def test_only_recent_or_unknown_events_may_create_tasks():
    assert fr.event_allows_task(fr.RECENT) and fr.event_allows_task(fr.UNKNOWN)
    assert not fr.event_allows_task(fr.OLD) and not fr.event_allows_task(fr.INVALID)


def _ch(event_date):
    return Firm(source="companies_house", id_type="ch_number", source_id="LP1", name="Synthetic Fund LP", country="GB",
                ch_number="LP1", seen_on="2026-12-14", origin="live", event_date=event_date)


def _plan(tmp_path, ch):
    run.pipeline([ch], [], [], as_of=AS_OF, mode="live", data_dir=tmp_path / "d", out_dir=tmp_path / "o")
    return (json.loads((tmp_path / "o" / "hubspot_plan.json").read_text()),
            json.loads((tmp_path / "o" / "review_queue.json").read_text()),
            json.loads((tmp_path / "o" / "signals.json").read_text()))


def test_signal_keeps_event_date_observed_on_and_detected_on_apart(tmp_path):
    plan, _, sigs = _plan(tmp_path, _ch("2026-12-10"))
    s = sigs[0]
    assert (s["event_date"], s["observed_on"], s["detected_on"]) == ("2026-12-10", "2026-12-14", "2026-12-14")
    assert len(plan) == 1 and plan[0]["gates"]["passed"] is True and plan[0]["gates"]["event"] == fr.RECENT


@pytest.mark.parametrize("event", ["2026-12-15", "not a date"])
def test_badly_dated_event_creates_no_task_and_is_kept_for_review(tmp_path, event):
    plan, review, _ = _plan(tmp_path, _ch(event))
    assert plan == [] and any("event date invalid" in r["reason"] for r in review)


def test_old_event_is_blocked_only_when_a_limit_is_configured(tmp_path, monkeypatch):
    plan, _, _ = _plan(tmp_path / "a", _ch("2020-01-01"))
    assert len(plan) == 1                                            # no rule configured: nothing invented
    monkeypatch.setitem(run.RULES, "event_max_age_days", 30)
    plan, review, _ = _plan(tmp_path / "b", _ch("2020-01-01"))
    assert plan == [] and any("event date old" in r["reason"] for r in review)


# ---------- HubSpot gates and idempotent reruns ----------

def test_live_write_refuses_ops_without_passed_gates(monkeypatch, tmp_path):
    monkeypatch.setenv("HUBSPOT_TOKEN", "fake")
    monkeypatch.setenv("HUBSPOT_WRITE", "true")
    made = []
    monkeypatch.setattr(hubspot, "_find_company", lambda r: "c")
    monkeypatch.setattr(hubspot, "_create_task", lambda *a: made.append(a) or "t")
    op = lambda k, g: {"dedupe_key": k, **({"gates": g} if g is not None else {}), "company": {"regulator_id": k, "name": "n", "country": "GB", "domain": ""},
                       "task": {"owner": "o", "subject": "s", "body": "b", "priority": "HIGH"}}
    msg = hubspot.push([op("a", None), op("b", {"passed": False}), op("c", {"passed": "yes"}), op("d", {"passed": True})], tmp_path / "o", tmp_path / "d")
    assert len(made) == 1 and "3 refused by gates" in msg


def test_rerun_same_day_is_idempotent(tmp_path, monkeypatch):
    monkeypatch.setitem(run.RULES, "alerts", {"fail_if_zero_signals_after_runs": 3})
    store.save_snapshot("fca_register", [F(1), F(2)], on="2026-12-07", root=tmp_path / "d")
    store.save_snapshot("fca_register", [F(1, status="Registered"), F(2), F(3)], on="2026-12-14", root=tmp_path / "d")
    shots = {}
    for n in (1, 2):
        run.pipeline([], [], [], as_of=AS_OF, mode="live", data_dir=tmp_path / "d", out_dir=tmp_path / f"o{n}")
        shots[n] = tree(tmp_path / f"o{n}")
    assert shots[1] == shots[2] and shots[1]
    assert len([e for e in alerts.load(tmp_path / "d") if e["mode"] == "live"]) == 1


# ---------- dated relationships link records, never merge them ----------

def R(**kw):
    base = dict(type="appointed_representative_of", from_id="fca_frn:2", to_id="fca_frn:1", source="synthetic", source_url="u", observed_on="2026-12-01")
    base.update(kw)
    return Relationship(**base)


def test_relationship_validation():
    log = RelationshipLog()
    assert log.add(R(valid_from="2026-01-01", valid_to="2026-06-30"), AS_OF)
    for bad in (R(type="nonsense"), R(to_id="fca_frn:2"), R(observed_on=""), R(observed_on="2027-01-01"), R(valid_from="x"),
                R(valid_from="2026-06-01", valid_to="2026-01-01"), R(source="")):
        assert not log.add(bad, AS_OF)
    assert len(log.all()) == 1 and len(log.rejected) == 7 and all(r["reason"] for r in log.rejected)


def test_relationships_are_dated_and_history_is_kept():
    log = RelationshipLog()
    old = R(valid_from="2025-01-01", valid_to="2026-03-31")
    new = R(to_id="fca_frn:9", valid_from="2026-04-01", observed_on="2026-12-01")
    log.add(old, AS_OF)
    log.add(new, AS_OF)
    log.add(new, AS_OF)                                   # same fact twice stays one fact
    assert len(log.all()) == 2
    assert [r.to_id for r in log.active_on(date(2026, 2, 1))] == ["fca_frn:1"]
    assert [r.to_id for r in log.active_on(date(2026, 4, 1))] == ["fca_frn:9"]
    assert log.active_on(date(2024, 1, 1)) == []
    assert log.conflicts(date(2026, 2, 1)) == []


def test_conflicting_principals_are_reported_not_resolved():
    log = RelationshipLog()
    log.add(R(), AS_OF)
    log.add(R(to_id="fca_frn:9", source="other"), AS_OF)
    assert len(log.conflicts(AS_OF)) == 1


def test_relationships_do_not_change_matching():
    res = match.build([F(1), F(2)])
    RelationshipLog().add(R(), AS_OF)
    assert len(res.records) == 2 and res.index["fca_frn:1"] != res.index["fca_frn:2"]


# ---------- providers are validated one at a time, read-only ----------

def test_check_only_one_provider_and_unknown_provider(monkeypatch, capsys):
    called = []
    for key in run.PROVIDERS:
        monkeypatch.setitem(run.PROVIDERS, key, (key, lambda k=key: called.append(k) or "ok"))
    assert run.check("fca") == 0 and called == ["fca"]
    assert run.check("nope") == 2 and called == ["fca"]
    assert run.check() == 0 and called == ["fca", "fca", "companies_house", "cssf", "hubspot"]


def test_check_never_writes_even_if_write_flag_is_on(monkeypatch):
    monkeypatch.setenv("HUBSPOT_TOKEN", "fake")
    monkeypatch.setenv("HUBSPOT_WRITE", "true")
    class Resp:
        def raise_for_status(self): pass
    monkeypatch.setattr(hubspot.requests, "get", lambda *a, **k: Resp())
    monkeypatch.setattr(hubspot.requests, "post", lambda *a, **k: (_ for _ in ()).throw(AssertionError("write during check")))
    assert hubspot.check().startswith("ok")
