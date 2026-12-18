"""Firm-level campaign list. SYNTHETIC data. Only fresh, identity-clean, named, country-placed records are listed; everything
else is held back WITH a reason; no personal data, no fund type; spreadsheet cells cannot carry formulas."""
from __future__ import annotations
import csv
import io
import json
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

import run  # noqa: E402
from engine import store  # noqa: E402
from engine.model import Firm  # noqa: E402
from engine.notify import lists  # noqa: E402
from engine.trust import match  # noqa: E402

AS_OF = date(2026, 12, 14)


def F(i, country="GB", seen="2026-12-01", name=None, ch="", site="", src="fca_register", t="fca_frn", status="Authorised"):
    return Firm(source=src, id_type=t, source_id=str(i), name=name if name is not None else f"Synthetic {i} Ltd", country=country,
                seen_on=seen, origin="live", ch_number=ch, website=site, status=status)


def build(firms):
    res = match.build(firms)
    return lists.build(res.records, res.unassigned, AS_OF, 90), res


def names(rows):
    return [r["name"] for r in rows]


def test_fresh_listed_stale_and_unknown_held_with_reasons_and_boundary():
    out, _ = build([F(1, seen="2026-09-15"), F(2, seen="2026-09-14"), F(3, seen=""), F(4, seen="2027-01-01"), F(5, seen="junk")])
    assert names(out["eligible"]) == ["Synthetic 1 Ltd"]                       # exactly 90 days is fresh
    why = {r["name"]: r["held_back_because"][0] for r in out["held_back"]}
    assert why["Synthetic 2 Ltd"].startswith("freshness stale") and all(why[f"Synthetic {i} Ltd"].startswith("freshness unknown") for i in (3, 4, 5))


def test_nothing_is_dropped_every_record_is_listed_or_held_back():
    firms = [F(1), F(2, seen=""), F(3, country=""), F(4, name="")]
    out, res = build(firms)
    assert out["eligible_count"] + out["held_back_count"] == len(res.records) + len(res.unassigned)
    held = {r["canonical_id"]: r["held_back_because"] for r in out["held_back"]}
    assert any("no country" in x for x in held["fca_frn:3"]) and any("no name" in x for x in held["fca_frn:4"])


def test_a_contested_identifier_keeps_both_firms_off_the_list():
    a, b = F(1, ch="CH100"), F(2, ch="CH100")                                   # different FRNs claiming one company number
    out, res = build([a, b, F(3)])
    assert names(out["eligible"]) == ["Synthetic 3 Ltd"]
    assert all(any("identity not clean" in x for x in r["held_back_because"]) for r in out["held_back"] if r["canonical_id"])
    assert out["eligible_count"] + out["held_back_count"] == len(res.records) + len(res.unassigned)


def test_unassigned_source_records_are_held_back_whole():
    res = match.build([F(1, ch="CH100"), F(2, ch="CH100"), F(3, ch="CH100")])
    out = lists.build(res.records, res.unassigned, AS_OF, 90)
    assert out["held_back_count"] == len(res.records) + len(res.unassigned) - out["eligible_count"]
    assert not any(r["canonical_id"] == "" for r in out["eligible"])


def test_no_personal_data_or_fund_type_and_columns_are_fixed():
    out, _ = build([F(1)])
    assert out["fields_not_available"] == ["fund_type", "role", "email", "phone"]
    assert set(out["eligible"][0]) == {"country", "name", "canonical_id", "status", "domain", "sources", "origins", "last_observed", "freshness"}
    assert list(csv.reader(io.StringIO(lists.to_csv(out))))[0] == lists.COLUMNS
    assert lists.to_csv(out).splitlines()[0] == ",".join(f'"{c}"' for c in lists.COLUMNS)    # every cell is quoted


@pytest.mark.parametrize("bad", ["=HYPERLINK(\"http://x\")", "+1+1", "-2", "@SUM(A1)", "\tcmd", "\rcmd"])
def test_csv_cells_cannot_be_formulas(bad):
    out, _ = build([F(1, name=bad + " Capital")])
    rows = list(csv.reader(io.StringIO(lists.to_csv(out))))
    assert rows[1][1].startswith("'") and rows[1][1][1:] == bad + " Capital"


def test_csv_quotes_commas_and_newlines_stay_one_cell():
    out, _ = build([F(1, name='A, "B"\nC Ltd')])
    rows = list(csv.reader(io.StringIO(lists.to_csv(out))))
    assert len(rows) == 2 and rows[1][1] == 'A, "B"\nC Ltd'


def test_order_independent_and_inputs_unchanged():
    firms = [F(i, country=c) for i, c in ((1, "LU"), (2, "GB"), (3, "GB"), (4, "LU"))]
    a, _ = build(firms)
    b, _ = build(list(reversed(firms)))
    assert a == b and [r["country"] for r in a["eligible"]] == ["GB", "GB", "LU", "LU"]
    assert a["eligible_by_country"] == {"GB": 2, "LU": 2}


def test_listed_row_carries_dates_and_sources_without_inventing_any():
    out, _ = build([F(1, seen="2026-12-01", site="https://www.ex.example/a")])
    r = out["eligible"][0]
    assert r["last_observed"] == "2026-12-01" and r["domain"] == "ex.example" and r["sources"] == ["fca_register"] and r["freshness"] == "fresh"


# ---------- pipeline wiring ----------

def _snaps(d, extra_fixture=False):
    store.save_snapshot("fca_register", [F(1), F(2, seen="2026-06-01")], on="2026-12-07", root=d)
    store.save_snapshot("fca_register", [F(1), F(2, seen="2026-06-01"), F(3)], on="2026-12-14", root=d)
    if extra_fixture:
        fx = Firm(source="fca_register", id_type="fca_frn", source_id="9", name="Fixture 9 (example)", country="GB", seen_on="2026-12-10", origin="fixture")
        (d / "snapshots" / "fca_register" / "2026-12-10.json").write_text(json.dumps([fx.to_dict()]), encoding="utf-8")


def _go(d, o, **kw):
    assert run.pipeline([], [], [], as_of=AS_OF, mode="live", data_dir=d, out_dir=o, **kw) == 0
    return {n: (o / n).read_text() for n in ("signals.json", "review_queue.json", "hubspot_plan.json", "id_claims.json")}


def test_pipeline_writes_the_list_from_live_records_only(tmp_path):
    _snaps(tmp_path / "d", extra_fixture=True)
    _go(tmp_path / "d", tmp_path / "o")
    j = json.loads((tmp_path / "o" / "campaign_list.json").read_text())
    assert names(j["eligible"]) == ["Synthetic 1 Ltd", "Synthetic 3 Ltd"] and names(j["held_back"]) == ["Synthetic 2 Ltd"]
    assert "Fixture 9" not in json.dumps(j)                                       # asserted on its own: fixture data is never admitted
    assert "Fixture 9" not in (tmp_path / "o" / "campaign_list.csv").read_text()
    assert (tmp_path / "o" / "campaign_list.csv").read_text().startswith('"country","name"')


def test_list_adds_no_task_signal_or_snapshot_and_a_failure_cannot_touch_routing(tmp_path, monkeypatch):
    _snaps(tmp_path / "d")
    before = {p.name: p.read_bytes() for p in (tmp_path / "d" / "snapshots" / "fca_register").glob("*.json")}
    good = _go(tmp_path / "d", tmp_path / "o1")
    monkeypatch.setattr(run.lists, "build", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom detail")))
    bad = _go(tmp_path / "d", tmp_path / "o2")
    stub = json.loads((tmp_path / "o2" / "campaign_list.json").read_text())      # a stub, not a missing file or an older list
    assert stub["produced"] is False and stub["eligible"] == [] and "RuntimeError" in stub["reason"] and "boom detail" not in stub["reason"]
    assert (tmp_path / "o2" / "campaign_list.csv").read_text().count("\n") == 1
    for n in ("signals.json", "hubspot_plan.json", "id_claims.json"):
        assert good[n] == bad[n]
    assert "campaign list not produced (RuntimeError)" in bad["review_queue.json"] and "boom detail" not in bad["review_queue.json"]
    assert json.loads(bad["review_queue.json"])[:-1] == json.loads(good["review_queue.json"])
    assert {p.name: p.read_bytes() for p in (tmp_path / "d" / "snapshots" / "fca_register").glob("*.json")} == before


def test_rerun_is_identical(tmp_path):
    _snaps(tmp_path / "d")
    _go(tmp_path / "d", tmp_path / "a")
    _go(tmp_path / "d", tmp_path / "b")
    for n in ("campaign_list.json", "campaign_list.csv"):
        assert (tmp_path / "a" / n).read_text() == (tmp_path / "b" / n).read_text()


# ---------- adversarial: provenance, duplicates, stale outputs, atomicity ----------

def test_rows_show_their_origins_and_a_non_allowed_origin_is_held_back_even_if_it_reached_the_records():
    fx = F(1, name="Fixture One (example)")
    fx.origin = "fixture"
    res = match.build([fx, F(2)])
    out = lists.build(res.records, res.unassigned, AS_OF, 90)                   # default: live and export only
    assert names(out["eligible"]) == ["Synthetic 2 Ltd"] and out["eligible"][0]["origins"] == ["live"]
    h = [r for r in out["held_back"] if r["name"] == "Fixture One (example)"][0]
    assert any("origin not allowed in this run: fixture" in x for x in h["held_back_because"])
    demo = lists.build(res.records, res.unassigned, AS_OF, 90, origins={"fixture"}, mode="demo")
    assert names(demo["eligible"]) == ["Fixture One (example)"] and demo["synthetic"] is True and demo["mode"] == "demo"
    assert demo["eligible"][0]["origins"] == ["fixture"]


@pytest.mark.parametrize("origin", ["historical", "", "other"])
def test_historical_unlabelled_or_unknown_origins_are_never_listed(origin):
    f = F(1)
    f.origin = origin
    res = match.build([f])
    out = lists.build(res.records, res.unassigned, AS_OF, 90)
    assert out["eligible"] == [] and out["held_back_count"] == 1


def test_a_record_with_no_claims_has_unknown_provenance_and_is_held_back():
    res = match.build([F(1)])
    for rec in res.records.values():
        rec.claims = []
    out = lists.build(res.records, [], AS_OF, 90)
    assert out["eligible"] == [] and "provenance unknown" in out["held_back"][0]["held_back_because"][0]


def test_same_name_different_ids_are_held_back_not_mailed_twice():
    a, b = F(1, name="Twin Capital LLP"), F(2, name="Twin Capital LLP")
    res = match.build([a, b, F(3)])
    assert any(r["reason"].startswith("same name, different IDs") for r in res.review)       # the engine does not merge them
    out = lists.build(res.records, res.unassigned, AS_OF, 90, review=res.review)
    assert names(out["eligible"]) == ["Synthetic 3 Ltd"]
    assert sorted(names(out["held_back"])) == ["Twin Capital LLP", "Twin Capital LLP"]
    assert all("possible duplicate awaiting review" in r["held_back_because"][0] for r in out["held_back"])
    assert out["eligible_count"] + out["held_back_count"] == len(res.records)                 # nothing dropped


def test_a_failed_run_overwrites_an_older_list_with_a_stub_so_it_cannot_look_current(tmp_path, monkeypatch):
    d, o = tmp_path / "d", tmp_path / "o"
    _snaps(d)
    _go(d, o)
    assert json.loads((o / "campaign_list.json").read_text())["produced"] is True
    monkeypatch.setattr(run.lists, "build", lambda *a, **k: (_ for _ in ()).throw(ValueError("x")))
    _go(d, o)
    j = json.loads((o / "campaign_list.json").read_text())
    assert j["produced"] is False and j["eligible"] == [] and "Synthetic 1" not in (o / "campaign_list.csv").read_text()


def test_csv_failure_after_a_good_build_still_leaves_no_half_written_pair(tmp_path, monkeypatch):
    d, o = tmp_path / "d", tmp_path / "o"
    _snaps(d)
    monkeypatch.setattr(run.lists, "to_csv", lambda c: (_ for _ in ()).throw(RuntimeError("csv")))
    _go(d, o)
    assert json.loads((o / "campaign_list.json").read_text())["produced"] is False       # not a real JSON next to a missing CSV
    assert (o / "campaign_list.csv").read_text().count("\n") == 1


def test_pipeline_in_demo_mode_marks_the_list_synthetic_and_live_mode_does_not(tmp_path):
    fx = Firm(source="fca_register", id_type="fca_frn", source_id="9", name="Demo Nine (example)", country="GB", seen_on="2026-12-10", origin="fixture")
    store.save_snapshot("fca_register", [fx], on="2026-12-10", root=tmp_path / "dd")
    assert run.pipeline([], [], [], as_of=AS_OF, mode="demo", data_dir=tmp_path / "dd", out_dir=tmp_path / "od") == 0
    j = json.loads((tmp_path / "od" / "campaign_list.json").read_text())
    assert j["synthetic"] is True and j["mode"] == "demo" and j["eligible"][0]["origins"] == ["fixture"]
    _snaps(tmp_path / "dl")
    _go(tmp_path / "dl", tmp_path / "ol")
    jl = json.loads((tmp_path / "ol" / "campaign_list.json").read_text())
    assert jl["synthetic"] is False and jl["mode"] == "live" and all(r["origins"] == ["live"] for r in jl["eligible"])


def test_notes_flag_a_list_built_from_an_older_fca_snapshot(tmp_path):
    _snaps(tmp_path / "d")
    _go(tmp_path / "d", tmp_path / "o", fresh={"cssf"})
    assert "not fetched in this run" in json.loads((tmp_path / "o" / "campaign_list.json").read_text())["notes"][0]


def test_stale_and_unknown_never_listed_even_with_clean_identity_and_origin():
    out, _ = build([F(1, seen="2026-01-01"), F(2, seen="")])
    assert out["eligible"] == [] and out["held_back_count"] == 2
