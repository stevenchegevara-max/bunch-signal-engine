"""Trial scorecard (case study: 200-account test and three-month proof). Our own labelled-input format, SYNTHETIC data, no vendor schema."""
from __future__ import annotations
import random
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

from engine.trust import trial  # noqa: E402

AS_OF = date(2026, 12, 14)


def R(i, dm="yes", email="valid", wrong=False, upd="2026-12-01"):
    return {"regulator_id": f"fca_frn:{i}", "named_decision_maker": dm, "email_status": email, "flagged_wrong": wrong, "last_updated": upd}


def test_arithmetic_on_a_small_known_set():
    rows = [R(1), R(2), R(3, email="bounced"), R(4, dm="no"), R(5, email=""), R(6, wrong=True), R(7, upd="2026-01-01"), R(8, upd="")]
    s = trial.score(rows, AS_OF, total_cost=60)
    m = s["metrics"]
    # R(6) is flagged wrong: it is "complete" (a named person with a valid email) but NOT usable, so usable is 4 and cost per usable 15.0
    assert (s["accounts"], s["complete_accounts"], s["usable_contacts"], s["emails_valid"], s["emails_bounced"], s["emails_untested"]) == (8, 5, 4, 6, 1, 1)
    assert m["complete_pct"] == 62.5 and m["valid_email_pct"] == 75.0 and m["bounce_rate_pct"] == round(100 / 7, 1)
    assert m["wrong_flag_pct"] == 12.5 and m["fresh_pct"] == 75.0 and m["cost_per_usable_contact"] == 15.0


def test_unknown_is_never_good():
    s = trial.score([R(1, dm="", email="maybe", upd="junk"), R(2, dm=None, email=None, upd=None), R(3, dm="NO", email="VALID ", upd="2027-05-05")], AS_OF)
    assert s["usable_contacts"] == 0 and s["metrics"]["fresh_pct"] == 0.0 and s["metrics"]["complete_pct"] == 0.0
    assert s["emails_untested"] == 2 and s["emails_valid"] == 1


def test_90_day_boundary_for_fresh():
    assert trial.score([R(1, upd="2026-09-15"), R(2, upd="2026-09-14")], AS_OF)["metrics"]["fresh_pct"] == 50.0


@pytest.mark.parametrize("bad", ["", "1", ":1", "fca_frn:", None, 5, ["fca_frn:1"], " "])
def test_accounts_need_an_exact_wellformed_regulator_id(bad):
    s = trial.score([{**R(1), "regulator_id": bad}, R(2)], AS_OF)
    assert s["accounts"] == 1 and s["rows_without_usable_regulator_id"] == 1


def test_malformed_rows_and_zero_denominators_do_not_crash():
    s = trial.score([None, "x", 3, []], AS_OF, total_cost=10)
    assert s["malformed_rows"] == 4 and s["accounts"] == 0 and all(v is None for v in s["metrics"].values())
    assert trial.score([R(1, email="untested")], AS_OF)["metrics"]["bounce_rate_pct"] is None


def test_duplicates_collapse_and_conflicting_repeats_are_excluded_and_reported():
    s = trial.score([R(1), R(1), R(2), R(2, email="bounced")], AS_OF)
    assert s["accounts"] == 1 and s["duplicate_accounts_collapsed"] == 1 and s["conflicting_accounts_excluded"] == ["fca_frn:2"]


@pytest.mark.parametrize("cost", [None, True, -5, "10", float("nan") if False else None])
def test_cost_only_when_a_real_non_negative_number_is_supplied(cost):
    assert trial.score([R(1)], AS_OF, total_cost=cost)["metrics"]["cost_per_usable_contact"] is None
    assert trial.score([R(1)], AS_OF, total_cost=0)["metrics"]["cost_per_usable_contact"] == 0.0
    assert trial.score([R(1, dm="no")], AS_OF, total_cost=9)["metrics"]["cost_per_usable_contact"] is None   # nobody usable, no division


def test_compare_uses_only_shared_accounts_and_gives_no_verdict():
    base = [R(1, email="bounced"), R(2, dm="no"), R(3), R(4)]
    new = [R(1), R(2), R(3), R(9)]
    b, t = trial.score(base, AS_OF), trial.score(new, AS_OF)
    c = trial.compare(b, t, base, new, AS_OF, baseline_cost=40, trial_cost=30)
    assert c["shared_accounts"] == 3 and (c["left_out_baseline"], c["left_out_trial"]) == (1, 1)
    assert c["metrics"]["complete_pct"]["baseline"] == 33.3 and c["metrics"]["complete_pct"]["trial"] == 100.0
    assert c["metrics"]["complete_pct"]["direction"] == "better" and c["metrics"]["bounce_rate_pct"]["direction"] == "better"
    # a full-run total cost is NOT divided by a subset's usable contacts: with accounts left out, cost is withheld
    assert c["metrics"]["cost_per_usable_contact"]["direction"].startswith("withheld") and c["metrics"]["cost_per_usable_contact"]["difference"] is None
    assert c["verdict"].startswith("none") and "small samples" in c["caution"]


def test_direction_words_follow_which_way_is_good():
    a, b = [R(1)], [R(1, email="bounced")]
    c = trial.compare(trial.score(a, AS_OF), trial.score(b, AS_OF), a, b, AS_OF)
    assert c["metrics"]["valid_email_pct"]["direction"] == "worse"
    assert (c["metrics"]["bounce_rate_pct"]["baseline"], c["metrics"]["bounce_rate_pct"]["trial"], c["metrics"]["bounce_rate_pct"]["direction"]) == (0.0, 100.0, "worse")
    same = trial.compare(trial.score(a, AS_OF), trial.score(a, AS_OF), a, a, AS_OF)
    assert all(v["direction"] in ("same", "not comparable (a side has no data)") for v in same["metrics"].values())


def test_no_shared_accounts_means_nothing_to_compare():
    a, b = [R(1)], [R(2)]
    c = trial.compare(trial.score(a, AS_OF), trial.score(b, AS_OF), a, b, AS_OF)
    assert c["shared_accounts"] == 0 and all(v["difference"] is None for v in c["metrics"].values())


def test_order_independent_and_inputs_unchanged_random():
    rng = random.Random(5)
    for _ in range(200):
        rows = [R(rng.randint(1, 9), rng.choice(["yes", "no", "", None]), rng.choice(["valid", "bounced", "", "x"]), rng.random() < .3,
                  rng.choice(["2026-12-01", "2026-01-01", "", "junk"])) for _ in range(rng.randint(0, 20))]
        snap = [dict(r) for r in rows]
        s = trial.score(rows, AS_OF)
        assert rows == snap and s == trial.score(list(reversed(rows)), AS_OF)
        assert 0 <= s["usable_contacts"] <= s["accounts"] and s["emails_valid"] + s["emails_bounced"] + s["emails_untested"] == s["accounts"]
        assert all(v is None or 0 <= v <= 100 for k, v in s["metrics"].items() if k != "cost_per_usable_contact")


# ---------- adversarial review ----------

@pytest.mark.parametrize("bad", ["foo:bar", "x:y:z", "domain:evil.example", "ch_number:123", "fca_frn:1:2", "fca_frn:1 2", "fca_frn: 1", "FCA_FRN:1",
                                 "fca_frn:\t1", "http://x", "fca_frn::1", "bafin:1", "cssf:1"])
def test_arbitrary_colon_separated_ids_are_not_regulator_ids(bad):
    s = trial.score([R(2), {**R(1), "regulator_id": bad}], AS_OF)
    assert s["accounts"] == 1 and s["rows_without_usable_regulator_id"] == 1


@pytest.mark.parametrize("good", ["fca_frn:900001", "cssf_id:B0001234", "bafin_id:10001234", " fca_frn:1 "])
def test_real_regulator_id_types_are_accepted(good):
    assert trial.score([{**R(1), "regulator_id": good}], AS_OF)["accounts"] == 1


def test_known_keys_exclude_well_formed_ids_that_are_not_on_the_reference_list():
    s = trial.score([R(1), R(2), R(3)], AS_OF, known_keys={"fca_frn:1", "fca_frn:3"})
    assert s["accounts"] == 2 and s["rows_not_in_known_list"] == 1 and s["accounts_keys"] == ["fca_frn:1", "fca_frn:3"]
    c = trial.compare({}, {}, [R(1), R(2)], [R(1), R(2)], AS_OF, known_keys={"fca_frn:1"})
    assert c["shared_accounts"] == 1


@pytest.mark.parametrize("v", [1, 1.0, 2, -1, [1], [True], {"a": 1}, {}, (), set(), object(), b"yes", "no", "0", "", None, False])
def test_only_true_or_yes_words_are_yes_and_unhashable_values_do_not_crash(v):
    s = trial.score([{**R(1), "named_decision_maker": v, "flagged_wrong": v, "email_status": v if not isinstance(v, set) else "valid"}], AS_OF)
    assert s["usable_contacts"] == 0
    # the wrong-flag rate is only over accounts whose flag is KNOWN: an unreadable or blank flag is unknown, not "0% wrong"
    explicit_no = v is False or v == "no"
    assert s["metrics"]["wrong_flag_pct"] == (0.0 if explicit_no else None)


@pytest.mark.parametrize("v", [True, "yes", "Y", " TRUE ", "true"])
def test_the_accepted_yes_forms(v):
    s = trial.score([{**R(1), "named_decision_maker": v}], AS_OF)
    assert s["usable_contacts"] == 1


def test_a_contact_flagged_wrong_is_complete_but_never_usable_and_never_in_cost():
    s = trial.score([R(1, wrong=True), R(2)], AS_OF, total_cost=30)
    assert (s["complete_accounts"], s["usable_contacts"]) == (2, 1) and s["metrics"]["cost_per_usable_contact"] == 30.0
    assert s["metrics"]["wrong_flag_pct"] == 50.0 and s["metrics"]["complete_pct"] == 100.0 and "explicit not-flagged" in s["usable_definition"]
    assert trial.score([R(1, wrong=True)], AS_OF, total_cost=30)["metrics"]["cost_per_usable_contact"] is None


def test_cost_is_compared_only_when_both_runs_are_compared_in_full():
    a, b = [R(1), R(2, dm="no"), R(3)], [R(1), R(2), R(3)]
    full = trial.compare(trial.score(a, AS_OF), trial.score(b, AS_OF), a, b, AS_OF, baseline_cost=40, trial_cost=30)
    m = full["metrics"]["cost_per_usable_contact"]
    assert full["left_out_baseline"] == full["left_out_trial"] == 0 and (m["baseline"], m["trial"], m["direction"]) == (20.0, 10.0, "better")
    sub = trial.compare(trial.score(a + [R(7)], AS_OF), trial.score(b, AS_OF), a + [R(7)], b, AS_OF, baseline_cost=40, trial_cost=30)
    m = sub["metrics"]["cost_per_usable_contact"]
    assert m["baseline"] is None and m["trial"] is None and m["direction"].startswith("withheld")
    nocost = trial.compare(trial.score(a + [R(7)], AS_OF), trial.score(b, AS_OF), a + [R(7)], b, AS_OF)
    assert nocost["metrics"]["cost_per_usable_contact"]["direction"].startswith("not comparable")      # no cost given: nothing to withhold


def test_full_run_cost_per_contact_equals_the_standalone_score_when_nothing_is_left_out():
    a, b = [R(1), R(2)], [R(1), R(2, wrong=True)]
    c = trial.compare(trial.score(a, AS_OF), trial.score(b, AS_OF), a, b, AS_OF, baseline_cost=20, trial_cost=20)
    assert c["metrics"]["cost_per_usable_contact"]["baseline"] == trial.score(a, AS_OF, total_cost=20)["metrics"]["cost_per_usable_contact"] == 10.0
    assert c["metrics"]["cost_per_usable_contact"]["trial"] == 20.0 and c["metrics"]["cost_per_usable_contact"]["direction"] == "worse"


def test_compare_does_not_trust_stale_score_dicts():
    a, b = [R(1), R(2)], [R(1), R(2)]
    c = trial.compare({"accounts": 99, "accounts_keys": ["fca_frn:9"]}, {"accounts": 5, "accounts_keys": ["fca_frn:9"]}, a, b, AS_OF)
    assert c["shared_accounts"] == 2 and c["left_out_baseline"] == 0


@pytest.mark.parametrize("cost", [float("inf"), float("-inf"), float("nan"), True, False, -1, "5", None, [5], {}])
def test_only_a_finite_non_negative_number_is_a_cost(cost):
    assert trial.score([R(1)], AS_OF, total_cost=cost)["metrics"]["cost_per_usable_contact"] is None


def test_a_repeat_with_a_different_wrong_flag_is_a_conflict_and_excluded():
    s = trial.score([R(1), R(1, wrong=True)], AS_OF)
    assert s["accounts"] == 0 and s["conflicting_accounts_excluded"] == ["fca_frn:1"]


# ---------- flagged_wrong: not flagged vs unknown (own-format contract; no case-study policy invented) ----------

def flag_row(**kw):
    row = {"regulator_id": "fca_frn:1", "named_decision_maker": "yes", "email_status": "valid", "last_updated": "2026-12-01"}
    row.update(kw)
    return row


FLAG_CASES = [
    # (label, row overrides, state, usable by default, usable if blank means clear)
    ("missing key", {}, "unrecorded", 0, 1), ("None", {"flagged_wrong": None}, "unrecorded", 0, 1), ("blank", {"flagged_wrong": ""}, "unrecorded", 0, 1),
    ("spaces", {"flagged_wrong": "  "}, "unrecorded", 0, 1),
    ("False", {"flagged_wrong": False}, "clear", 1, 1), ("no", {"flagged_wrong": "no"}, "clear", 1, 1), (" N ", {"flagged_wrong": " N "}, "clear", 1, 1),
    ("false", {"flagged_wrong": "false"}, "clear", 1, 1),
    ("True", {"flagged_wrong": True}, "flagged", 0, 0), ("yes", {"flagged_wrong": "yes"}, "flagged", 0, 0), (" TRUE ", {"flagged_wrong": " TRUE "}, "flagged", 0, 0),
    ("1", {"flagged_wrong": 1}, "unreadable", 0, 0), ("0", {"flagged_wrong": 0}, "unreadable", 0, 0), ("1.0", {"flagged_wrong": 1.0}, "unreadable", 0, 0),
    ("'1'", {"flagged_wrong": "1"}, "unreadable", 0, 0), ("'0'", {"flagged_wrong": "0"}, "unreadable", 0, 0),
    ("maybe", {"flagged_wrong": "maybe"}, "unreadable", 0, 0), ("list [True]", {"flagged_wrong": [True]}, "unreadable", 0, 0),
    ("list []", {"flagged_wrong": []}, "unreadable", 0, 0), ("dict", {"flagged_wrong": {"a": 1}}, "unreadable", 0, 0),
    ("set", {"flagged_wrong": {1}}, "unreadable", 0, 0), ("bytes", {"flagged_wrong": b"yes"}, "unreadable", 0, 0),
    ("object", {"flagged_wrong": object()}, "unreadable", 0, 0),
]


@pytest.mark.parametrize("label,over,state,usable,usable_relaxed", FLAG_CASES, ids=[c[0] for c in FLAG_CASES])
def test_flag_states_and_usable_counts(label, over, state, usable, usable_relaxed):
    assert trial._flag(over.get("flagged_wrong")) == state
    s = trial.score([flag_row(**over)], AS_OF)
    assert s["usable_contacts"] == usable and s["complete_accounts"] == 1 and s["flags"][state] == 1
    assert s["flags_unknown"] == (1 if state in ("unrecorded", "unreadable") else 0) and s["blank_flag_means_clear"] is False
    r = trial.score([flag_row(**over)], AS_OF, blank_flag_means_clear=True)
    assert r["usable_contacts"] == usable_relaxed and r["blank_flag_means_clear"] is True
    assert r["flags_unknown"] == (1 if state == "unreadable" else 0)        # unreadable stays unknown even when blank is relaxed


def test_the_relaxed_option_only_accepts_a_literal_true():
    for v in ("true", 1, "yes", [True]):
        assert trial.score([flag_row()], AS_OF, blank_flag_means_clear=v)["usable_contacts"] == 0


def test_wrong_flag_rate_uses_only_accounts_with_a_known_flag_and_is_none_when_nothing_is_known():
    rows = [{**flag_row(), "regulator_id": f"fca_frn:{i}", "flagged_wrong": v} for i, v in enumerate([True, False, "no", None, 1, [], "maybe"], start=1)]
    s = trial.score(rows, AS_OF)
    assert s["flags"] == {"flagged": 1, "clear": 2, "unrecorded": 1, "unreadable": 3} and s["flags_unknown"] == 4
    assert s["metrics"]["wrong_flag_pct"] == round(100 / 3, 1)                 # 1 flagged of the 3 whose flag is known
    s2 = trial.score(rows, AS_OF, blank_flag_means_clear=True)
    assert s2["metrics"]["wrong_flag_pct"] == 25.0 and s2["flags_unknown"] == 3                    # blank joins the known denominator
    assert trial.score([flag_row(flagged_wrong=1)], AS_OF)["metrics"]["wrong_flag_pct"] is None


def test_not_flagged_is_not_described_as_confirmed_correct():
    s = trial.score([flag_row(flagged_wrong=False)], AS_OF)
    assert "not 'confirmed correct'" in s["usable_definition"] and "UNKNOWN" in Path(trial.__file__).read_text()


def test_unknown_flags_never_raise_the_usable_count_or_lower_cost_per_contact():
    clean = [{**flag_row(flagged_wrong=False), "regulator_id": f"fca_frn:{i}"} for i in (1, 2)]
    messy = [{**flag_row(flagged_wrong=v), "regulator_id": f"fca_frn:{i}"} for i, v in zip((1, 2), (False, 1))]
    a, b = trial.score(clean, AS_OF, total_cost=20), trial.score(messy, AS_OF, total_cost=20)
    assert (a["usable_contacts"], b["usable_contacts"]) == (2, 1)
    assert a["metrics"]["cost_per_usable_contact"] == 10.0 and b["metrics"]["cost_per_usable_contact"] == 20.0


def test_compare_passes_the_option_through_and_reports_flags_on_both_runs():
    a = [{**flag_row(flagged_wrong=None), "regulator_id": "fca_frn:1"}]
    c0 = trial.compare({}, {}, a, a, AS_OF)
    c1 = trial.compare({}, {}, a, a, AS_OF, blank_flag_means_clear=True)
    assert c0["metrics"]["complete_pct"]["baseline"] == 100.0
    assert c0["metrics"]["wrong_flag_pct"]["baseline"] is None and c1["metrics"]["wrong_flag_pct"]["baseline"] == 0.0


def test_conflicting_flag_repeats_are_still_conflicts():
    s = trial.score([flag_row(flagged_wrong=False), flag_row(flagged_wrong="maybe")], AS_OF)
    assert s["accounts"] == 0 and s["conflicting_accounts_excluded"] == ["fca_frn:1"]


def test_flag_handling_is_order_independent_and_never_crashes_on_random_values():
    import random
    rng = random.Random(3)
    pool = [True, False, None, "", " ", "yes", "no", "maybe", 0, 1, 1.0, [], [1], {}, {"a": 1}, (), object(), b"x", "TRUE", "N"]
    for _ in range(300):
        rows = [{**flag_row(flagged_wrong=rng.choice(pool)), "regulator_id": f"fca_frn:{rng.randint(1, 6)}"} for _ in range(rng.randint(0, 12))]
        a, b = trial.score(rows, AS_OF), trial.score(list(reversed(rows)), AS_OF)
        assert a == b and sum(a["flags"].values()) == a["accounts"] and a["usable_contacts"] <= a["flags"]["clear"]
