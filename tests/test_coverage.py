"""Coverage and market-count report (case study: Coverage criterion, strategy numbers, 90-day freshness).
SYNTHETIC data only. The report must never present watched firms as a register total, never match on names, never count
unknown dates as fresh, and never use records from a non-allowed origin."""
from __future__ import annotations
import json
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

import run  # noqa: E402
from engine import store  # noqa: E402
from engine.model import Firm  # noqa: E402
from engine.trust import coverage  # noqa: E402

AS_OF = date(2026, 12, 14)
LIVE = {"live", "export"}


def R(i, country="GB", source="fca_register", id_type="fca_frn", seen="2026-12-01", site="", origin="live", name=None):
    return Firm(source=source, id_type=id_type, source_id=str(i), name=name or f"Synthetic {i}", country=country, seen_on=seen,
                website=site, origin=origin)


def H(i, rid="", domain="", last="2026-12-01", name=None):
    return {"id": f"h{i}", "name": name or f"Synthetic {i}", "domain": domain, "regulator_id": rid, "last_confirmed": last}


def rep(ref, hold, **kw):
    return coverage.report(ref, hold, AS_OF, origins=LIVE, **kw)


def test_case_study_arithmetic_but_only_when_completeness_is_asserted():
    ref = [R(i) for i in range(10)]
    hold = [H(i, f"fca_frn:{i}") for i in range(4)]
    r = rep(ref, hold, reference_complete=True)
    assert (r["watched_firms"], r["held"], r["not_held"], r["coverage_pct"], r["share_of_watched_held_pct"]) == (10, 4, 6, 40.0, 40.0)
    assert r["decision_needed"] == ""


def test_default_fails_closed_no_register_coverage_claim():
    r = rep([R(i) for i in range(10)], [H(i, f"fca_frn:{i}") for i in range(4)])
    assert r["coverage_pct"] is None and r["reference_complete_asserted"] is False
    assert r["share_of_watched_held_pct"] == 40.0 and "NOT a register total" in r["basis"]
    assert "complete reference list" in r["decision_needed"] and "FCA register is looked up one firm at a time" in r["decision_needed"]
    assert "not computed" in coverage.to_markdown(r) and "Decision needed" in coverage.to_markdown(r)


def test_only_an_exact_regulator_id_counts_never_a_name():
    r = rep([R(1, name="Same Name Ltd")], [H(1, "", name="Same Name Ltd"), H(2, "fca_frn:10", name="Same Name Ltd")])
    assert r["held"] == 0 and r["holdings"]["without_usable_regulator_id"] == 1 and r["holdings"]["regulator_id_not_in_reference"] == 1


def test_id_type_must_match_the_id_value_alone_is_not_enough():
    r = rep([R(1)], [H(1, "cssf_id:1"), H(2, "1"), H(3, ":1"), H(4, "fca_frn:")])
    assert r["held"] == 0 and r["holdings"]["without_usable_regulator_id"] == 3


def test_domain_only_matches_are_listed_for_review_and_not_counted():
    r = rep([R(1, site="https://www.alpha.example/about"), R(2, site="https://beta.example")],
            [H(1, "", "alpha.example"), H(2, "fca_frn:2", "beta.example")])
    assert r["held"] == 1
    # (the candidate entry later gained holding_regulator_id and same_id_type_different_value; the match itself is unchanged)
    assert r["domain_only_candidates_not_counted"] == [{"holding_id": "h1", "domain": "alpha.example", "possible_register_keys": ["fca_frn:1"],
                                                        "holding_regulator_id": "", "same_id_type_different_value": False}]


def test_duplicate_holdings_for_one_id_count_once_and_are_reported():
    r = rep([R(1)], [H(1, "fca_frn:1"), H(2, "fca_frn:1")])
    assert r["held"] == 1 and r["holdings"]["duplicate_regulator_ids"] == {"fca_frn:1": ["h1", "h2"]}


def test_groups_by_country_and_register():
    ref = [R(1), R(2), R(3, "LU", "cssf_register", "cssf_id")]
    r = rep(ref, [H(1, "fca_frn:1"), H(3, "cssf_id:3")])
    assert r["by_country"] == {"GB": {"watched_firms": 2, "held": 1, "share_held_pct": 50.0}, "LU": {"watched_firms": 1, "held": 1, "share_held_pct": 100.0}}
    assert set(r["by_register"]) == {"fca_register", "cssf_register"}


def test_freshness_90_day_boundary_and_unknown_is_never_fresh():
    ref = [R(1, seen="2026-09-15"), R(2, seen="2026-09-14"), R(3, seen=""), R(4, seen="2027-01-01"), R(5, seen="junk")]
    f = rep(ref, [])["register_records_freshness"]
    assert (f["fresh"], f["stale"], f["unknown"]) == (1, 1, 3)      # 2026-09-15 is exactly 90 days: fresh
    h = rep([], [H(1, last="2026-12-01"), H(2, last="2025-01-01"), H(3, last=""), H(4, last=None)])["holdings"]["freshness"]
    assert (h["fresh"], h["stale"], h["unknown"]) == (1, 1, 2)


def test_conflicting_reference_rows_are_excluded_and_reported_identical_repeats_collapse():
    a, b = R(1), R(1)
    c = R(2); d = R(2); d.status = "Cancelled"
    r = rep([a, b, c, d], [H(1, "fca_frn:1"), H(2, "fca_frn:2")])
    assert r["watched_firms"] == 1 and r["held"] == 1 and r["excluded_conflicting_reference_keys"] == ["fca_frn:2"]


@pytest.mark.parametrize("origin", ["fixture", "historical", "", "other"])
def test_non_allowed_origins_stop_the_report(origin):
    with pytest.raises(ValueError):
        rep([R(1), R(2, origin=origin)], [])


def test_inputs_are_not_modified_and_report_is_deterministic():
    ref, hold = [R(2), R(1)], [H(1, "fca_frn:1")]
    before = (json.dumps([f.to_dict() for f in ref]), json.dumps(hold))
    a, b = rep(ref, hold), rep(list(reversed(ref)), hold)
    assert a == b and (json.dumps([f.to_dict() for f in ref]), json.dumps(hold)) == before


def test_empty_inputs_do_not_divide_by_zero():
    r = rep([], [], reference_complete=True)
    assert r["share_of_watched_held_pct"] is None and r["coverage_pct"] is None


def test_pipeline_writes_the_report_from_valid_live_snapshots_only(tmp_path):
    d = tmp_path / "d"
    store.save_snapshot("fca_register", [R(1), R(2)], on="2026-12-07", root=d)
    store.save_snapshot("fca_register", [R(1), R(2), R(3)], on="2026-12-14", root=d)
    (d / "snapshots" / "fca_register" / "2026-12-10.json").write_text(json.dumps([R(9, origin="fixture", name="X (example)").to_dict()]))
    crm = [H(1, "fca_frn:1")]
    assert run.pipeline([], [], crm, as_of=AS_OF, mode="live", data_dir=d, out_dir=tmp_path / "o") == 0
    cov = json.loads((tmp_path / "o" / "coverage_report.json").read_text())
    assert cov["watched_firms"] == 3 and cov["held"] == 1 and cov["coverage_pct"] is None and "fca_frn:9" not in cov["not_held_keys"]
    assert (tmp_path / "o" / "coverage_report.md").read_text().startswith("# Coverage and market counts")
    assert run.pipeline([], [], [], as_of=AS_OF, mode="live", data_dir=tmp_path / "d2", out_dir=tmp_path / "o2") == 0
    assert not (tmp_path / "o2" / "coverage_report.json").exists()      # no CRM or provider list, no report


# ---------- adversarial: false completeness, inflated counts, conflicting ids, order, malformed input ----------

@pytest.mark.parametrize("claim", ["false", "False", "no", "0", 1, "true", "yes", [], [1], {}, None])
def test_only_a_literal_true_can_assert_completeness(claim):
    r = rep([R(1)], [H(1, "fca_frn:1")], reference_complete=claim)
    assert r["coverage_pct"] is None and r["reference_complete_asserted"] is False and r["decision_needed"]


def test_conflicting_reference_rows_withhold_the_coverage_figure_even_if_complete_is_asserted():
    c, d = R(2), R(2)
    d.status = "Cancelled"
    r = rep([R(1), c, d], [H(1, "fca_frn:1")], reference_complete=True)
    assert r["coverage_pct"] is None and "excluded as conflicting" in r["coverage_withheld_reason"]
    assert r["share_of_watched_held_pct"] == 100.0           # labelled as a share of the watched firms that remain
    assert rep([], [], reference_complete=True)["coverage_withheld_reason"]


def test_malformed_holdings_never_crash_and_never_count_as_held():
    r = rep([R(1)], [None, 5, "fca_frn:1", ["fca_frn:1"], H(1, "fca_frn:1")], reference_complete=True)
    assert r["held"] == 1 and r["holdings"]["malformed_rows"] == 4 and r["coverage_pct"] is None


def test_non_string_ids_and_dates_in_holdings_do_not_count_or_crash():
    h = [{"id": "x", "regulator_id": 123, "last_confirmed": 5}, {"id": "y", "regulator_id": ["fca_frn:1"], "domain": None},
         {"id": "z", "regulator_id": None}]
    r = rep([R(1)], h)
    assert r["held"] == 0 and r["holdings"]["freshness"]["fresh"] == 0 and r["holdings"]["freshness"]["unknown"] == 3


def test_id_case_and_padding_do_not_create_extra_matches_or_inflate():
    r = rep([R(1)], [H(1, "FCA_FRN:1"), H(2, " fca_frn:1 "), H(3, "fca_frn: 1")])
    # only the trimmed exact value matches; a different case or an inner space is a different ID, never a looser match
    assert r["held"] == 1 and r["holdings"]["duplicate_regulator_ids"] == {} and r["holdings"]["regulator_id_not_in_reference"] == 2


def test_held_never_exceeds_watched_and_every_holding_is_accounted_for_under_random_input():
    import random
    rng = random.Random(7)
    for _ in range(200):
        ref = [R(rng.randint(1, 8), seen=rng.choice(["2026-12-01", "", "junk", "2027-05-05"])) for _ in range(rng.randint(0, 12))]
        hold = [H(i, rng.choice(["", "fca_frn:%d" % rng.randint(1, 12), "bad", "cssf_id:3"]), rng.choice(["", "a.example"])) for i in range(rng.randint(0, 15))]
        r = rep(ref, hold)
        assert r["held"] <= r["watched_firms"] and r["held"] + r["not_held"] == r["watched_firms"]
        assert r["held"] <= len(hold) and sum(g["watched_firms"] for g in r["by_country"].values()) == r["watched_firms"]
        f = r["register_records_freshness"]
        assert f["fresh"] + f["stale"] + f["unknown"] == r["watched_firms"]
        assert r == rep(list(reversed(ref)), list(reversed(hold)))
        assert r["coverage_pct"] is None


def test_repeat_rows_differing_only_in_date_give_an_order_independent_freshness():
    a, b = R(1, seen="2026-12-01"), R(1, seen="2025-01-01")
    assert rep([a, b], [])["register_records_freshness"] == rep([b, a], [])["register_records_freshness"]
    assert rep([a, b], [])["register_records_freshness"]["fresh"] == 1
    assert rep([R(1, seen="junk"), R(1, seen="")], [])["register_records_freshness"]["unknown"] == 1


def test_a_domain_clash_with_a_different_id_of_the_same_type_is_flagged_not_counted():
    r = rep([R(1, site="https://a.example")], [H(1, "fca_frn:99", "a.example")])
    c = r["domain_only_candidates_not_counted"][0]
    assert r["held"] == 0 and c["same_id_type_different_value"] is True and c["holding_regulator_id"] == "fca_frn:99"


def test_basis_says_register_entries_not_unique_managers():
    r = rep([R(1), R(7, "LU", "cssf_register", "cssf_id")], [])
    assert "NOT unique managers" in r["basis"] and r["watched_firms"] == 2


def test_report_failure_never_fails_the_run_or_hides_routing_and_writes_nothing_else(tmp_path, monkeypatch):
    d = tmp_path / "d"
    store.save_snapshot("fca_register", [R(1)], on="2026-12-07", root=d)
    store.save_snapshot("fca_register", [R(1), R(2)], on="2026-12-14", root=d)
    monkeypatch.setattr(run.coverage, "report", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("secret detail")))
    assert run.pipeline([], [], [H(1, "fca_frn:1")], as_of=AS_OF, mode="live", data_dir=d, out_dir=tmp_path / "o") == 0
    o = tmp_path / "o"
    stub = json.loads((o / "coverage_report.json").read_text())                  # a stub, so an older report cannot look current
    assert stub["produced"] is False and "RuntimeError" in stub["reason"] and "secret detail" not in json.dumps(stub)
    assert (o / "signals.json").exists() and (o / "hubspot_plan.json").exists()
    rq = (o / "review_queue.json").read_text()
    assert "coverage report not produced (RuntimeError)" in rq and "secret detail" not in rq


def test_pipeline_report_adds_no_signal_task_review_item_or_snapshot(tmp_path):
    d = tmp_path / "d"
    store.save_snapshot("fca_register", [R(1)], on="2026-12-07", root=d)
    store.save_snapshot("fca_register", [R(1), R(2)], on="2026-12-14", root=d)
    snaps = {p.name: p.read_bytes() for p in (d / "snapshots" / "fca_register").glob("*.json")}
    res = []
    for crm in ([], [H(1, "fca_frn:1")]):
        o = tmp_path / f"o{len(res)}"
        assert run.pipeline([], [], crm, as_of=AS_OF, mode="live", data_dir=tmp_path / "d", out_dir=o) == 0
        res.append({n: (o / n).read_text() for n in ("signals.json", "review_queue.json", "hubspot_plan.json")})
    assert res[0] == res[1]                                   # supplying a holdings list changes none of the routing outputs
    assert {p.name: p.read_bytes() for p in (d / "snapshots" / "fca_register").glob("*.json")} == snaps


def test_stale_fca_run_is_labelled_in_the_report(tmp_path):
    d = tmp_path / "d"
    store.save_snapshot("fca_register", [R(1)], on="2026-12-07", root=d)
    store.save_snapshot("fca_register", [R(1), R(2)], on="2026-12-14", root=d)
    run.pipeline([], [], [H(1, "fca_frn:1")], as_of=AS_OF, mode="live", data_dir=d, out_dir=tmp_path / "o", fresh={"cssf"})
    assert "not fetched in this run" in json.loads((tmp_path / "o" / "coverage_report.json").read_text())["notes"][0]
