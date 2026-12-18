"""The 'historical' origin: hand-transcribed public-register records, test-only, never live or demo.
No historical fixture exists in this project and none is created here. The records below are throwaway test inputs
written into pytest temp folders; they are NOT real register data. Metadata fields are labels a person typed and do
not prove authenticity: a deliberately edited file passes these checks."""
from __future__ import annotations
import json
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

import run  # noqa: E402
from engine import historical, store  # noqa: E402
from engine.model import ALLOWED_ORIGINS, FIXTURE, HISTORICAL, Firm  # noqa: E402

TODAY = date(2026, 12, 16)
PROV = {"source_url": "https://example.test/register-page", "transcribed_by": "tester", "transcribed_on": "2026-12-10",
        "as_of_date": "2026-12-01", "what_was_copied": "test input only"}


def H(i, **kw):
    d = dict(source="fca_register", id_type="fca_frn", source_id=str(i), name=f"Hist Test Firm {i}", country="GB", origin=HISTORICAL)
    d.update(kw)
    return Firm(**d)


def test_historical_is_in_no_mode():
    assert all(HISTORICAL not in v for v in ALLOWED_ORIGINS.values())


def test_snapshot_write_rejects_historical(tmp_path):
    with pytest.raises(store.SnapshotRejected):
        store.save_snapshot("fca_register", [H(1)], on="2026-12-07", root=tmp_path)
    assert not list((tmp_path / "snapshots" / "fca_register").glob("*.json"))


def _place(tmp_path, name, firms, source="fca_register"):
    d = tmp_path / "snapshots" / source
    d.mkdir(parents=True, exist_ok=True)
    p = d / name
    p.write_text(json.dumps([f.to_dict() for f in firms], indent=2), encoding="utf-8")
    return p


@pytest.mark.parametrize("mode", ["live", "demo"])
def test_hand_placed_historical_snapshot_is_isolated_in_both_modes_and_bytes_untouched(tmp_path, mode):
    p = _place(tmp_path, "2026-12-07.json", [H(1), H(2)])
    before = p.read_bytes()
    origins = ALLOWED_ORIGINS[mode]
    assert store.latest_two("fca_register", tmp_path, origins) == ([], [])
    assert store.ignored_snapshots("fca_register", tmp_path, origins) == ["2026-12-07.json"]
    run.pipeline([], [], [], as_of=date(2026, 12, 14), mode=mode, data_dir=tmp_path, out_dir=tmp_path / "o", fresh=set())
    assert json.loads((tmp_path / "o" / "signals.json").read_text()) == []
    assert p.read_bytes() == before


def test_historical_snapshot_cannot_become_a_baseline_next_to_a_good_live_one(tmp_path):
    good = store.save_snapshot("fca_register", [H(1, origin="live", seen_on="2026-12-01")], on="2026-12-07", root=tmp_path)
    _place(tmp_path, "2026-12-14.json", [H(1), H(9)])      # newer, but historical: must not be the 'current' register
    prev, cur = store.latest_two("fca_register", tmp_path, ALLOWED_ORIGINS["live"])
    assert prev == [] and [f.source_id for f in cur] == ["1"] and good.exists()


def test_historical_firms_passed_into_a_run_go_to_review_not_into_trust_records(tmp_path):
    for mode in ("live", "demo"):
        out = tmp_path / mode
        run.pipeline([H(1, id_type="ch_number", source="companies_house")], [], [], as_of=date(2026, 12, 14), mode=mode,
                     data_dir=tmp_path / "d" / mode, out_dir=out, fresh=set())
        review = json.loads((out / "review_queue.json").read_text())
        assert any("origin historical not allowed" in r["reason"] for r in review)
        assert json.loads((out / "signals.json").read_text()) == []


# ---------- read-time validation of ordinary snapshots: fail closed, never silently skip ----------

def test_corrupt_snapshot_still_raises_and_is_untouched(tmp_path):
    p = _place(tmp_path, "2026-12-07.json", [H(1, origin="live")])
    p.write_text("{truncated", encoding="utf-8")
    with pytest.raises(ValueError):
        store.latest_two("fca_register", tmp_path, ALLOWED_ORIGINS["live"])
    assert p.read_text() == "{truncated"


def test_example_named_record_claiming_live_fails_closed_on_read(tmp_path):
    p = _place(tmp_path, "2026-12-07.json", [H(1, origin="live", name="Fake Capital (example)")])
    before = p.read_bytes()
    with pytest.raises(store.SnapshotRejected):
        store.latest_two("fca_register", tmp_path, ALLOWED_ORIGINS["live"])
    assert p.read_bytes() == before


def test_mixed_origin_snapshot_fails_closed_on_read_in_every_mode(tmp_path):
    p = _place(tmp_path, "2026-12-07.json", [H(1, origin="live"), H(2)])
    for mode in ("live", "demo"):
        with pytest.raises(store.SnapshotRejected):
            store.latest_two("fca_register", tmp_path, ALLOWED_ORIGINS[mode])
    with pytest.raises(store.SnapshotRejected):
        store.latest_two("fca_register", tmp_path, None)


def test_future_dated_observation_or_bad_file_name_fails_closed_on_read(tmp_path):
    _place(tmp_path, "2026-12-07.json", [H(1, origin="live", seen_on="2027-01-01")])
    with pytest.raises(store.SnapshotRejected):
        store.latest_two("fca_register", tmp_path, ALLOWED_ORIGINS["live"])
    other = tmp_path / "x"
    _place(other, "notadate.json", [H(1, origin="live")])
    with pytest.raises(store.SnapshotRejected):
        store.latest_two("fca_register", other, ALLOWED_ORIGINS["live"])


def test_explicit_valid_fixture_is_isolated_in_live_and_used_in_demo(tmp_path):
    f = H(1, origin=FIXTURE, name="Synthetic One (example)")
    p = _place(tmp_path, "2026-12-07.json", [f])
    before = p.read_bytes()
    assert store.latest_two("fca_register", tmp_path, ALLOWED_ORIGINS["live"]) == ([], [])
    assert store.ignored_snapshots("fca_register", tmp_path, ALLOWED_ORIGINS["live"]) == ["2026-12-07.json"]
    assert [x.source_id for x in store.latest_two("fca_register", tmp_path, ALLOWED_ORIGINS["demo"])[1]] == ["1"]
    assert p.read_bytes() == before


def test_unlabelled_legacy_snapshot_is_isolated_and_reported_not_used(tmp_path):
    p = _place(tmp_path, "2026-12-07.json", [H(1, origin="")])
    assert store.latest_two("fca_register", tmp_path, ALLOWED_ORIGINS["live"]) == ([], [])
    assert store.ignored_snapshots("fca_register", tmp_path, ALLOWED_ORIGINS["live"]) == ["2026-12-07.json"]


# ---------- the test-only route ----------

def _write(tmp_path, prov=None, firms=None, **kw):
    return historical.write_historical(tmp_path / "h.json", PROV if prov is None else prov, [H(1)] if firms is None else firms,
                                       purpose="offline_test", today=TODAY, **kw)


def test_round_trip_and_nothing_is_marked_fresh(tmp_path):
    p = _write(tmp_path)
    prov, firms = historical.read_historical(p, purpose="offline_test", today=TODAY)
    assert prov == PROV and [f.origin for f in firms] == [HISTORICAL] and all(f.seen_on == "" for f in firms)


def test_purpose_is_required_on_write_and_read(tmp_path):
    with pytest.raises(historical.HistoricalRejected):
        historical.write_historical(tmp_path / "h.json", PROV, [H(1)], purpose="live")
    p = _write(tmp_path)
    with pytest.raises(historical.HistoricalRejected):
        historical.read_historical(p, purpose="")


@pytest.mark.parametrize("field", historical.PROVENANCE_FIELDS)
@pytest.mark.parametrize("bad", ["", "   ", None, 5])
def test_every_provenance_field_is_required(tmp_path, field, bad):
    with pytest.raises(historical.HistoricalRejected):
        _write(tmp_path, prov={**PROV, field: bad})
    assert not (tmp_path / "h.json").exists()


@pytest.mark.parametrize("change", [
    {"source_url": "http://example.test/x"}, {"as_of_date": "2026-13-01"}, {"as_of_date": "2027-01-01"},
    {"transcribed_on": "2027-01-01"}, {"transcribed_on": "2026-11-01"}, {"transcribed_on": "10/12/2026"}])
def test_bad_urls_and_dates_are_rejected(tmp_path, change):
    with pytest.raises(historical.HistoricalRejected):
        _write(tmp_path, prov={**PROV, **change})


def test_missing_provenance_block_and_empty_records_are_rejected(tmp_path):
    with pytest.raises(historical.HistoricalRejected):
        historical.write_historical(tmp_path / "h.json", None, [H(1)], purpose="offline_test")
    with pytest.raises(historical.HistoricalRejected):
        _write(tmp_path, firms=[])


@pytest.mark.parametrize("firm", [H(1, origin="live"), H(1, origin="fixture"), H(1, origin=""),
                                  H(1, name="Synthetic (example)"), H(1, seen_on="2026-12-01"), H(1, name="")])
def test_record_rules(tmp_path, firm):
    with pytest.raises(historical.HistoricalRejected):
        _write(tmp_path, firms=[firm])


def test_refuses_the_live_data_folder_and_never_overwrites(tmp_path, monkeypatch):
    with pytest.raises(historical.HistoricalRejected):
        historical.write_historical(historical.DATA / "snapshots" / "h.json", PROV, [H(1)], purpose="offline_test", today=TODAY)
    assert not (historical.DATA / "snapshots" / "h.json").exists()
    p = _write(tmp_path)
    before = p.read_bytes()
    with pytest.raises(historical.HistoricalRejected):
        _write(tmp_path)
    assert p.read_bytes() == before


def test_read_validates_again_so_a_hand_edited_file_is_checked(tmp_path):
    p = _write(tmp_path)
    for mutate in (lambda d: d["provenance"].pop("transcribed_by"),
                   lambda d: d["records"][0].update(origin="live"),
                   lambda d: d["records"][0].update(seen_on="2026-12-01"),
                   lambda d: d.pop("provenance"), lambda d: d.pop("records")):
        doc = json.loads(p.read_text())
        mutate(doc)
        q = tmp_path / "edited.json"
        q.write_text(json.dumps(doc), encoding="utf-8")
        with pytest.raises(historical.HistoricalRejected):
            historical.read_historical(q, purpose="offline_test", today=TODAY)
    bad = tmp_path / "junk.json"
    bad.write_text("{nope", encoding="utf-8")
    with pytest.raises(historical.HistoricalRejected):
        historical.read_historical(bad, purpose="offline_test", today=TODAY)


def test_pipeline_code_never_imports_the_historical_route():
    root = Path(__file__).resolve().parent.parent
    for f in [root / "run.py", *(root / "engine").rglob("*.py")]:
        if f.name != "historical.py":
            assert "historical import" not in f.read_text() and "import historical" not in f.read_text() and "engine.historical" not in f.read_text(), f


def test_no_historical_fixture_exists_in_the_project():
    root = Path(__file__).resolve().parent.parent
    for d in ("fixtures", "data"):
        for f in (root / d).rglob("*.json"):
            assert '"origin": "historical"' not in f.read_text(), f
