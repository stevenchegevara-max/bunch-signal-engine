"""Companies House result caps / missing items and FCA search dropouts. What they do to snapshots and diffs.
Response shapes below are SYNTHETIC GUESSES that only exercise our reaction to odd results. They are NOT the real
Companies House or FCA schemas. Whether the real APIs cap, page or omit fields is UNVERIFIED."""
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
from engine.signals import diff  # noqa: E402
from engine.sources import companies_house as ch, fca  # noqa: E402
from engine.sources.errors import Fetched, SchemaError  # noqa: E402

AS_OF = date(2026, 12, 14)


# ---------- Companies House ----------

def _ch(monkeypatch, body, words=()):
    monkeypatch.setitem(ch.WATCHLIST, "companies_house", {"name_keywords": list(words)})
    monkeypatch.setattr(ch, "_get", lambda path, params: body)


def _items(n):
    return [{"company_name": f"Synthetic Fund {i} LP", "company_number": f"LP{i:05d}", "company_status": "active"} for i in range(n)]


def test_a_result_as_big_as_the_requested_size_is_flagged_but_its_entities_are_kept(monkeypatch):
    _ch(monkeypatch, {"items": _items(ch.REQUESTED_SIZE)})
    got = ch.fetch()
    assert len(got) == ch.REQUESTED_SIZE and isinstance(got, Fetched)       # the entities we did get are real: not discarded
    assert len(got.notes) == 1 and "may be cut off" in got.notes[0] and "unverified" in got.notes[0]


def test_a_smaller_result_has_no_truncation_note(monkeypatch):
    _ch(monkeypatch, {"items": _items(ch.REQUESTED_SIZE - 1)})
    assert ch.fetch().notes == []


def test_an_explicit_empty_result_is_zero_without_a_note_and_a_blank_response_is_noted(monkeypatch):
    _ch(monkeypatch, {"items": []})
    assert list(ch.fetch()) == [] and ch.fetch().notes == []
    _ch(monkeypatch, {})
    got = ch.fetch()
    assert list(got) == [] and "empty response" in got.notes[0]             # zero results is NOT confirmed


@pytest.mark.parametrize("body", [{"errors": [{"error": "x"}]}, {"results": []}, {"total": 3}])
def test_content_without_items_is_a_schema_error_not_zero_results(monkeypatch, body):
    _ch(monkeypatch, body)
    with pytest.raises(SchemaError) as e:
        ch.fetch()
    assert e.value.details["response_keys"] == sorted(body)


@pytest.mark.parametrize("items", [None, "oops", {"a": 1}, 5])
def test_items_that_are_not_a_list_are_a_schema_error(monkeypatch, items):
    _ch(monkeypatch, {"items": items})
    with pytest.raises(SchemaError):
        ch.fetch()


def test_companies_house_notes_reach_the_review_queue_and_do_not_block_true_signals(tmp_path):
    entity = Firm(source="companies_house", id_type="ch_number", source_id="LP1", name="Synthetic Fund LP", country="GB",
                  ch_number="LP1", seen_on="2026-12-14", origin="live")
    notes = [{"source": "companies_house", "note": "returned 500 items, as many as we asked for: may be cut off"}]
    rc = run.run_mode("live", AS_OF, tmp_path / "d", tmp_path / "o", lambda: ([entity], [], [], {"companies_house"}, notes))
    assert rc == 0
    review = json.loads((tmp_path / "o" / "review_queue.json").read_text())
    assert any("could not confirm completeness" in r["reason"] and r["source"] == "companies_house" for r in review)
    assert len(json.loads((tmp_path / "o" / "hubspot_plan.json").read_text())) == 1     # the entity we did see still gets its task


def test_fetch_live_collects_notes_from_sources(monkeypatch, tmp_path):
    monkeypatch.setattr(run.fca, "check_status", lambda: (False, "missing"))
    monkeypatch.setattr(run.companies_house, "check_status", lambda: (True, "ok"))
    monkeypatch.setattr(run.companies_house, "fetch", lambda: Fetched([], ["cut off?"]))
    monkeypatch.setattr(run.cssf, "fetch", lambda: [])
    monkeypatch.setattr(run.jobs, "fetch", lambda: [])
    out = run.fetch_live(tmp_path)
    assert out[4] == [{"source": "companies_house", "note": "cut off?"}] and out[3] == {"companies_house"}


# ---------- FCA search ----------

def _fca(monkeypatch, explicit, terms, search_results, lookup=None):
    monkeypatch.setitem(fca.WATCHLIST, "fca", {"firm_reference_numbers": explicit, "search_terms": terms})
    monkeypatch.setattr(fca.time, "sleep", lambda s: None)
    monkeypatch.setattr(fca, "search", lambda t: search_results[t])
    monkeypatch.setattr(fca, "_get", lambda path, params=None: [] if path.endswith("/Permissions") else [{"Organisation Name": "Synthetic Ltd", "Status": "Authorised"}])


def test_firms_are_tagged_with_how_they_were_found(monkeypatch):
    _fca(monkeypatch, ["1"], ["a", "b"], {"a": ["1", "2"], "b": ["3"]})
    got = {f.source_id: f.discovered_via for f in fca.fetch()}
    assert got == {"1": "frn_list", "2": "search", "3": "search"}          # a configured FRN is never labelled search-only


def test_a_search_term_with_no_results_is_noted_not_trusted(monkeypatch):
    _fca(monkeypatch, [], ["a", "b"], {"a": ["1"], "b": []})
    got = fca.fetch()
    assert [f.source_id for f in got] == ["1"] and len(got.notes) == 1 and "'b' returned no results" in got.notes[0]


def test_search_rows_without_a_readable_frn_are_a_schema_error_not_zero_results(monkeypatch):
    monkeypatch.setattr(fca, "_get", lambda path, params=None: [{"Ref": "1", "Name": "x"}, {"Ref": "2"}])
    with pytest.raises(SchemaError) as e:
        fca.search("capital")
    assert e.value.details["first_row_keys"] == ["Name", "Ref"]
    monkeypatch.setattr(fca, "_get", lambda path, params=None: [])
    assert fca.search("capital") == []                                      # genuinely no rows is still just no rows


# ---------- what a dropout does to diffs and snapshots ----------

def F(i, via="search", seen="2026-12-01", **kw):
    return Firm(source="fca_register", id_type="fca_frn", source_id=str(i), name=f"Synthetic {i} Ltd", country="GB", status="Authorised",
                permissions=["AIF"], seen_on=seen, origin="live", discovered_via=via, **kw)


def test_a_search_discovered_firm_that_drops_out_is_never_reported_as_removed():
    sigs = diff.compare([F(1), F(2)], [F(1)])
    assert sigs == []
    assert [f.source_id for f in diff.unconfirmed_absences([F(1), F(2)], [F(1)])] == ["2"]


def test_firms_without_search_provenance_keep_the_existing_removal_behaviour():
    for via in ("", "frn_list"):
        assert [s.type for s in diff.compare([F(1), F(2, via=via)], [F(1)])] == ["removed_from_register"]
        assert diff.unconfirmed_absences([F(1), F(2, via=via)], [F(1)]) == []


def _snaps(tmp_path, days_to_firms):
    for day, firms in days_to_firms.items():
        store.save_snapshot("fca_register", firms, on=day, root=tmp_path / "d")


def _run(tmp_path, as_of):
    assert run.pipeline([], [], [], as_of=as_of, mode="live", data_dir=tmp_path / "d", out_dir=tmp_path / "o") == 0
    o = tmp_path / "o"
    return (json.loads((o / "signals.json").read_text()), json.loads((o / "review_queue.json").read_text()),
            json.loads((o / "hubspot_plan.json").read_text()))


def test_dropout_creates_no_signal_no_task_and_is_listed_for_review(tmp_path):
    _snaps(tmp_path, {"2026-12-07": [F(1), F(2)], "2026-12-14": [F(1)]})
    sigs, review, plan = _run(tmp_path, AS_OF)
    assert sigs == [] and plan == []
    item = next(r for r in review if "not evidence of removal" in r["reason"])
    assert item["firm"] == {"key": "fca_frn:2", "name": "Synthetic 2 Ltd", "last_seen": "2026-12-01", "discovered_via": "search"}


def test_a_next_day_shrunken_snapshot_is_still_saved_and_the_earlier_one_is_untouched(tmp_path):
    """Different days are different observations, so a smaller search result is saved. Nothing is lost: the earlier file stays."""
    first = store.save_snapshot("fca_register", [F(1), F(2)], on="2026-12-07", root=tmp_path / "d")
    before = first.read_bytes()
    store.save_snapshot("fca_register", [F(1)], on="2026-12-14", root=tmp_path / "d")
    assert first.read_bytes() == before
    with pytest.raises(store.SnapshotRegression):                              # same day: still refused
        store.save_snapshot("fca_register", [F(1)], on="2026-12-07", root=tmp_path / "d")


def test_dropout_then_return_is_returned_not_new_and_makes_no_task(tmp_path):
    _snaps(tmp_path, {"2026-12-01": [F(1), F(2)], "2026-12-07": [F(1)], "2026-12-14": [F(1), F(2)]})
    sigs, _, plan = _run(tmp_path, AS_OF)
    assert [s["type"] for s in sigs] == ["returned_to_register"] and plan == []


def test_first_appearance_through_search_is_still_a_new_firm_and_that_is_a_known_limit(tmp_path):
    """A firm that first shows up in a search may have been on the register for years. We cannot know. Reported, not 'fixed'."""
    _snaps(tmp_path, {"2026-12-07": [F(1)], "2026-12-14": [F(1), F(2)]})
    sigs, _, plan = _run(tmp_path, AS_OF)
    assert [s["type"] for s in sigs] == ["new_firm"] and len(plan) == 1


def test_dropout_of_every_search_firm_does_not_turn_into_mass_removals(tmp_path):
    _snaps(tmp_path, {"2026-12-07": [F(i) for i in range(1, 8)], "2026-12-14": [F(0, via="frn_list")]})
    sigs, review, plan = _run(tmp_path, AS_OF)
    assert [s["type"] for s in sigs] == ["new_firm"] and sum("not evidence of removal" in r["reason"] for r in review) == 7
