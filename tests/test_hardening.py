"""Hardening against partial fetches, duplicates, disappearance and return, and renamed fields.
ALL data here is SYNTHETIC and invented for tests. The response shapes are NOT the real FCA, Companies House
or CSSF schemas: they only exercise how our code reacts when expected fields are missing."""
from __future__ import annotations
import json
import random
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402
import requests  # noqa: E402

import run  # noqa: E402
from engine import store  # noqa: E402
from engine.model import Firm  # noqa: E402
from engine.signals import diff  # noqa: E402
from engine.sources import companies_house, cssf, fca  # noqa: E402
from engine.sources.errors import IncompleteFetch, SchemaError  # noqa: E402
from engine.trust import match  # noqa: E402


def F(i, status="Authorised", perms=("AIF",), name=None, seen="2026-12-01", origin="live", **kw):
    return Firm(source="fca_register", id_type="fca_frn", source_id=str(i), name=name or f"Synthetic {i}",
                country="GB", status=status, permissions=list(perms), seen_on=seen, origin=origin, **kw)


# ---------- FCA fetch: partial results never become a snapshot ----------

def _patch_fca(monkeypatch, frns, rows):
    monkeypatch.setitem(fca.WATCHLIST, "fca", {"firm_reference_numbers": frns, "search_terms": []})
    monkeypatch.setattr(fca.time, "sleep", lambda s: None)
    monkeypatch.setattr(fca, "_get", rows)


def test_fca_fetch_raises_if_any_requested_frn_returns_nothing(monkeypatch):
    def rows(path, params=None):
        if path.endswith("/Permissions"):
            return []
        return [] if path.endswith("/2") else [{"Organisation Name": "Synthetic", "Status": "Authorised"}]
    _patch_fca(monkeypatch, ["1", "2"], rows)
    with pytest.raises(IncompleteFetch):
        fca.fetch()


def test_fca_permission_failure_is_incomplete_not_empty_permissions(monkeypatch):
    def rows(path, params=None):
        if path.endswith("/Permissions"):
            raise requests.HTTPError("503")
        return [{"Organisation Name": "Synthetic", "Status": "Authorised"}]
    _patch_fca(monkeypatch, ["1"], rows)
    with pytest.raises(IncompleteFetch):
        fca.fetch()


def test_fca_renamed_name_field_is_a_schema_error_not_a_blank_firm(monkeypatch):
    def rows(path, params=None):
        return [] if path.endswith("/Permissions") else [{"Org Title": "Synthetic", "Status": "Authorised"}]
    _patch_fca(monkeypatch, ["1"], rows)
    with pytest.raises(SchemaError):
        fca.fetch()


# ---------- run-level: a failed or partial source saves nothing and replaces nothing ----------

def _live_env(monkeypatch, fca_fetch):
    monkeypatch.setattr(run.fca, "check_status", lambda: (True, "ok"))
    monkeypatch.setattr(run.fca, "fetch", fca_fetch)
    monkeypatch.setattr(run.companies_house, "check_status", lambda: (False, "missing"))
    monkeypatch.setattr(run.cssf, "fetch", lambda: [])
    monkeypatch.setattr(run.jobs, "fetch", lambda: [])


@pytest.mark.parametrize("exc", [IncompleteFetch("x"), SchemaError("x"), requests.ConnectionError("down"), KeyError("k")])
def test_failed_fetch_keeps_the_previous_snapshot_byte_for_byte(monkeypatch, tmp_path, exc):
    good = store.save_snapshot("fca_register", [F(1), F(2)], on="2026-12-07", root=tmp_path)
    before = good.read_bytes()
    def boom():
        raise exc
    _live_env(monkeypatch, boom)
    assert run.fetch_live(tmp_path)[3] == set()
    assert good.read_bytes() == before and [p.name for p in good.parent.iterdir()] == ["2026-12-07.json"]


def test_same_day_partial_rerun_cannot_replace_a_good_snapshot(tmp_path):
    p = store.save_snapshot("fca_register", [F(1), F(2), F(3)], on="2026-12-14", root=tmp_path)
    before = p.read_bytes()
    with pytest.raises(store.SnapshotRegression):
        store.save_snapshot("fca_register", [F(1)], on="2026-12-14", root=tmp_path)
    assert p.read_bytes() == before
    store.save_snapshot("fca_register", [F(1), F(2), F(3), F(4)], on="2026-12-14", root=tmp_path)  # superset is fine


def test_source_not_fetched_this_run_is_not_rediffed(tmp_path, monkeypatch):
    """FCA failed today, so its old pair of snapshots must not re-send old signals."""
    monkeypatch.setitem(run.RULES, "alerts", {"fail_if_zero_signals_after_runs": 3})
    store.save_snapshot("fca_register", [F(1)], on="2026-12-01", root=tmp_path / "d")
    store.save_snapshot("fca_register", [F(1), F(2)], on="2026-12-08", root=tmp_path / "d")  # F2 would be 'new'
    run.pipeline([], [], [], as_of=date(2026, 12, 14), mode="live", data_dir=tmp_path / "d", out_dir=tmp_path / "o", fresh={"companies_house"})
    assert json.loads((tmp_path / "o" / "signals.json").read_text()) == []
    run.pipeline([], [], [], as_of=date(2026, 12, 14), mode="live", data_dir=tmp_path / "d2", out_dir=tmp_path / "o2", fresh=None)  # control: nothing saved, no crash


# ---------- diff: disappearance and return, duplicates, missing fields ----------

def test_returning_firm_is_not_a_new_firm_and_creates_no_task():
    sigs = diff.compare([F(1)], [F(1), F(2)], ever_seen={"fca_frn:2"})
    assert [s.type for s in sigs] == ["returned_to_register"] and not sigs[0].creates_task
    assert [s.type for s in diff.compare([F(1)], [F(1), F(2)], ever_seen=set())] == ["new_firm"]


def test_disappearance_then_return_across_three_snapshots(tmp_path):
    store.save_snapshot("fca_register", [F(1), F(2)], on="2026-12-01", root=tmp_path)
    store.save_snapshot("fca_register", [F(1)], on="2026-12-08", root=tmp_path)
    store.save_snapshot("fca_register", [F(1), F(2)], on="2026-12-15", root=tmp_path)
    prev, now = store.latest_two("fca_register", tmp_path)
    kinds = [s.type for s in diff.compare(prev, now, store.keys_before_latest("fca_register", tmp_path))]
    assert kinds == ["returned_to_register"]


def test_removed_signal_never_creates_a_task():
    sigs = diff.compare([F(1), F(2)], [F(1)])
    assert [s.type for s in sigs] == ["removed_from_register"] and not sigs[0].creates_task


def test_empty_status_is_unknown_not_a_status_change():
    assert diff.compare([F(1, status="Authorised")], [F(1, status="")]) == []
    assert diff.compare([F(1, status="")], [F(1, status="Authorised")]) == []
    assert [s.type for s in diff.compare([F(1, "Registered")], [F(1, "Authorised")])] == ["status_changed"]


def test_identical_duplicate_rows_are_harmless_conflicting_ones_are_skipped():
    assert diff.conflicting_duplicates([F(1), F(1)]) == set()
    assert diff.conflicting_duplicates([F(1), F(1, status="Cancelled")]) == {"fca_frn:1"}
    sigs = diff.compare([F(1), F(2)], [F(1), F(1, status="X"), F(2, status="Y")], skip={"fca_frn:1"})
    assert [s.firm_key for s in sigs] == ["fca_frn:2"]


def test_pipeline_reports_conflicting_duplicates_for_review(tmp_path, monkeypatch):
    store.save_snapshot("fca_register", [F(1), F(2)], on="2026-12-07", root=tmp_path / "d")
    store.save_snapshot("fca_register", [F(1), F(1, status="Cancelled"), F(2)], on="2026-12-14", root=tmp_path / "d")
    run.pipeline([], [], [], as_of=date(2026, 12, 14), mode="live", data_dir=tmp_path / "d", out_dir=tmp_path / "o")
    review = json.loads((tmp_path / "o" / "review_queue.json").read_text())
    assert any("conflicting duplicate" in r["reason"] and r["key"] == "fca_frn:1" for r in review)


# ---------- CSSF and Companies House: renamed or missing fields ----------

def _csv(tmp_path, text):
    p = tmp_path / "x.csv"
    p.write_text(text, encoding="utf-8")
    return p


def test_cssf_renamed_columns_raise_instead_of_returning_nothing(tmp_path):
    with pytest.raises(SchemaError):
        cssf.read_csv(_csv(tmp_path, "Code2,Label\nA1,Synthetic\n"))


def test_cssf_row_without_id_is_incomplete_not_silently_dropped(tmp_path):
    with pytest.raises(IncompleteFetch):
        cssf.read_csv(_csv(tmp_path, "CSSF ID,Name\nA1,Synthetic\n,No id\n"))
    assert len(cssf.read_csv(_csv(tmp_path, "CSSF ID,Name\nA1,Synthetic\n,\n"))) == 1  # blank line is fine


def test_companies_house_item_missing_fields_is_a_schema_error(monkeypatch):
    monkeypatch.setattr(companies_house, "_get", lambda path, params: {"items": [{"company_name": "Synthetic Fund LP"}]})
    with pytest.raises(SchemaError):
        companies_house.fetch()
    monkeypatch.setattr(companies_house, "_get", lambda path, params: {"items": [{"company_number": "LP1"}]})
    with pytest.raises(SchemaError):
        companies_house.fetch()


def test_corrupt_snapshot_file_fails_the_run_and_is_not_modified(tmp_path):
    p = store.save_snapshot("fca_register", [F(1)], on="2026-12-07", root=tmp_path / "d")
    p.write_text("{truncated", encoding="utf-8")
    rc = run.run_mode("live", date(2026, 12, 14), tmp_path / "d", tmp_path / "o", lambda: ([], [], [], {"companies_house"}))
    assert rc == 1 and p.read_text() == "{truncated"


# ---------- merge invariants, seeded random, no extra libraries ----------

def _random_firms(rng, n):
    firms = []
    for _ in range(n):
        i = rng.randint(1, 12)
        kind = rng.choice(["fca", "ch", "cssf"])
        name = rng.choice(["Alpha Capital", "Beta Partners", "Gamma Ventures"]) + ""
        if kind == "fca":
            firms.append(Firm(source="fca_register", id_type="fca_frn", source_id=f"F{i}", name=name, country="GB",
                              ch_number=rng.choice(["", f"C{rng.randint(1, 12)}"]), website=rng.choice(["", f"https://w{rng.randint(1, 6)}.example"])))
        elif kind == "ch":
            firms.append(Firm(source="companies_house", id_type="ch_number", source_id=f"C{i}", name=name, country="GB", ch_number=f"C{i}"))
        else:
            firms.append(Firm(source="cssf_register", id_type="cssf_id", source_id=f"L{i}", name=name, country="LU"))
    return firms


@pytest.mark.parametrize("seed", range(40))
def test_merge_invariants_hold_for_random_inputs(seed):
    rng = random.Random(seed)
    firms = _random_firms(rng, rng.randint(2, 25))
    res = match.build(firms)
    # 1. every input ID resolves to exactly one record, and nothing is lost
    for f in firms:
        k = f"{f.id_type}:{f.source_id}"
        assert (k in res.index and res.index[k] in res.records) or k in res.contested or any(
            r.get("name") == f.name for r in res.review)             # held, contested, or explicitly reviewed
    # 1b. two different values of one strong ID type are never in the same record
    seen_by_type = {}
    for k, cid in res.index.items():
        t, v = k.split(":", 1)
        if t != "domain":
            seen_by_type.setdefault((cid, t), set()).add(v)
    assert all(len(vs) == 1 for vs in seen_by_type.values())
    # 2. no ID value points at two records
    owner = {}
    for rec in res.records.values():
        for t, v in rec.ids.items():
            assert owner.setdefault(f"{t}:{v}", rec.canonical_id) == rec.canonical_id
    # 3. nothing merges on a name: firms in one record are connected through shared exact ID values
    parent = {}
    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for i, f in enumerate(firms):
        for t, v in match._ids_of(f).items():
            parent[find(("firm", i))] = find((t, v))
    members = {}
    for i, f in enumerate(firms):
        k = f"{f.id_type}:{f.source_id}"
        if k in res.index and k not in res.contested:
            members.setdefault(res.index[k], set()).add(find(("firm", i)))
    assert all(len(roots) == 1 for roots in members.values())
    for rec in res.records.values():
        assert rec.observations  # provenance kept
    # 4. result does not depend on input order
    shuffled = firms[:]
    rng.shuffle(shuffled)
    res2 = match.build(shuffled)
    groups = lambda r: sorted(sorted(rec.ids.items()) for rec in r.records.values())
    assert groups(res) == groups(res2)


def test_same_name_different_ids_never_merge_even_with_many_firms():
    firms = [F(i, name="Same Name Capital") for i in range(1, 6)]
    res = match.build(firms)
    assert len(res.records) == 5 and len(res.review) >= 1


# ---------- different regulator IDs sharing an identifier are never merged (SYNTHETIC data) ----------

def _frn_of(rec):
    return rec.ids.get("fca_frn")


def _ch(number, website=""):
    return Firm(source="companies_house", id_type="ch_number", source_id=number, name="Synthetic Fund LP",
                country="GB", ch_number=number, website=website, origin="live")


def test_different_frns_sharing_a_company_number_stay_separate_and_go_to_review():
    res = match.build([F(1, ch_number="OC1"), F(2, ch_number="OC1")])
    assert len(res.records) == 2
    a, b = res.records["fca_frn:1"], res.records["fca_frn:2"]
    # DECISION (user): a contested id is assigned to NO record. The earlier 'first claim keeps it' behaviour is gone.
    assert (_frn_of(a), "ch_number" in a.ids) == ("1", False)
    assert (_frn_of(b), "ch_number" in b.ids) == ("2", False)
    assert "ch_number:OC1" not in res.index and "ch_number:OC1" in res.contested
    for rec in (a, b):                                                  # both claims survive, on the record that made them
        c = next(c for c in rec.claims if c["key"] == "ch_number:OC1")
        assert c["status"] == "contested" and c["source"] == "fca_register"
    assert [r["shared_id"] for r in res.review if "not merged" in r["reason"]] == ["ch_number:OC1"]
    assert res.index["fca_frn:1"] == "fca_frn:1" and res.index["fca_frn:2"] == "fca_frn:2"


def test_a_third_record_cannot_merge_through_a_contested_identifier():
    res = match.build([F(1, ch_number="OC1"), F(2, ch_number="OC1"), _ch("OC1")])
    assert len(res.records) == 2                                      # the entity was not added to either firm
    assert "ch_number:OC1" in res.contested
    assert match.resolve(res, "ch_number:OC1") == "ch_number:OC1"     # so its signals are not routed to a guess
    assert any("already held" in r["reason"] for r in res.review)


def test_transitive_bridge_never_links_two_firms():
    a = F(1, ch_number="OC1")
    b = F(2, website="https://group.example")
    c = _ch("OC1", website="https://group.example")                   # touches A by company number, B by domain
    res = match.build([a, b, c])
    assert len(res.records) == 2
    assert res.index["fca_frn:1"] != res.index["fca_frn:2"]
    assert res.index["ch_number:OC1"] == res.index["fca_frn:1"]
    assert res.index["domain:group.example"] == res.index["fca_frn:2"]   # not overwritten by C
    assert any("touches two existing records" in r["reason"] for r in res.review)


def test_shared_group_domain_with_different_frns_is_not_a_merge():
    res = match.build([F(1, website="https://group.example"), F(2, website="https://www.group.example")])
    assert len(res.records) == 2 and "domain:group.example" in res.contested
    assert any("not merged" in r["reason"] for r in res.review)


def test_same_frn_data_across_sources_still_merges():
    res = match.build([F(1, ch_number="OC1"), _ch("OC1")])
    assert len(res.records) == 1 and not res.review


def test_chain_of_clashes_keeps_every_frn_in_its_own_record():
    firms = [F(1, ch_number="OC1"), F(2, ch_number="OC1"), F(3, ch_number="OC1"), F(4, website="https://x.example"),
             F(5, website="https://x.example")]
    res = match.build(firms)
    frns = [_frn_of(r) for r in res.records.values()]
    assert sorted(frns) == ["1", "2", "3", "4", "5"] and len(set(res.index[f"fca_frn:{i}"] for i in range(1, 6))) == 5


def test_clash_result_does_not_depend_on_input_order():
    firms = [F(1, ch_number="OC1"), F(2, ch_number="OC1"), _ch("OC1"), F(3, website="https://g.example"),
             _ch("OC9", website="https://g.example"), F(4, ch_number="OC9")]
    base = sorted(sorted(r.ids.items()) for r in match.build(firms).records.values())
    rng = random.Random(7)
    for _ in range(25):
        rng.shuffle(firms)
        assert sorted(sorted(r.ids.items()) for r in match.build(firms).records.values()) == base


def test_signal_on_contested_company_is_not_routed_to_any_record(tmp_path):
    store.save_snapshot("fca_register", [F(1, ch_number="OC1"), F(2, ch_number="OC1")], on="2026-12-07", root=tmp_path / "d")
    store.save_snapshot("fca_register", [F(1, ch_number="OC1"), F(2, ch_number="OC1")], on="2026-12-14", root=tmp_path / "d")
    ch = [Firm(source="companies_house", id_type="ch_number", source_id="OC1", name="Synthetic Fund LP",
               country="GB", ch_number="OC1", seen_on="2026-12-14", origin="live")]
    run.pipeline(ch, [], [], as_of=date(2026, 12, 14), mode="live", data_dir=tmp_path / "d", out_dir=tmp_path / "o")
    assert json.loads((tmp_path / "o" / "hubspot_plan.json").read_text()) == []     # no task for an ambiguous company
    review = json.loads((tmp_path / "o" / "review_queue.json").read_text())
    assert any(r.get("reason") == "signal not routed to a seller" for r in review)


def test_demo_signal_count_is_unchanged_by_hardening(tmp_path):
    """Regression: judging duplicates across snapshots once hid real status changes (7 became 5)."""
    assert run.run_demo(out_dir=tmp_path / "o") == 0
    assert len(json.loads((tmp_path / "o" / "signals.json").read_text())) == 7
    assert len(json.loads((tmp_path / "o" / "hubspot_plan.json").read_text())) == 6
