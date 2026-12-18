"""The demo must never read, delete or overwrite live state. Sentinel files prove it. Temp dirs only."""
from __future__ import annotations
import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

import run  # noqa: E402
from engine import alerts, store  # noqa: E402
from engine.sources import cssf, fca  # noqa: E402


def snapshot_tree(root: Path) -> dict:
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(root.rglob("*")) if p.is_file()}


@pytest.fixture
def live(tmp_path, monkeypatch):
    data, out = tmp_path / "live_data", tmp_path / "live_out"
    for src in ("fca_register", "cssf_register"):
        d = data / "snapshots" / src
        d.mkdir(parents=True)
        (d / "2026-12-15.json").write_text(json.dumps([{"sentinel": src}]), encoding="utf-8")
    (data / "crm_export.json").write_text('[{"sentinel": true}]', encoding="utf-8")
    alerts.record(data, "live", __import__("datetime").date(2026, 12, 15), alerts.OK)
    (out / "briefs").mkdir(parents=True)
    (out / "briefs" / "monday_brief_ae_uk.md").write_text("LIVE BRIEF SENTINEL", encoding="utf-8")
    (out / "signals.json").write_text("LIVE SIGNALS SENTINEL", encoding="utf-8")
    for mod in (run, store):
        monkeypatch.setattr(mod, "DATA", data)
    monkeypatch.setattr(run, "OUT", out)
    return data, out


def test_demo_leaves_live_snapshots_state_and_outputs_untouched(live, tmp_path):
    data, out = live
    before = (snapshot_tree(data), snapshot_tree(out))
    demo_out = tmp_path / "demo_out"
    assert run.run_demo(out_dir=demo_out) == 0
    assert (snapshot_tree(data), snapshot_tree(out)) == before   # byte for byte, no new files
    assert (demo_out / "briefs" / "monday_brief_ae_uk.md").exists()
    assert (demo_out / run.DEMO_MARKER).exists()


def test_demo_does_not_change_the_live_zero_streak(live, tmp_path):
    data, _ = live
    run.run_demo(out_dir=tmp_path / "demo_out")
    log = alerts.load(data)
    assert {e["mode"] for e in log} == {"live"} and alerts.zero_streak(log, "live") == 1


def test_demo_uses_a_fresh_data_folder_each_time(live, tmp_path):
    seen = []
    orig = run.load_demo
    def spy(d):
        seen.append(Path(d))
        return orig(d)
    run.load_demo = spy
    try:
        run.run_demo(out_dir=tmp_path / "o1")
        run.run_demo(out_dir=tmp_path / "o2")
    finally:
        run.load_demo = orig
    assert len(set(seen)) == 2 and not any(p.exists() for p in seen)   # own temp dirs, cleaned up


def test_demo_refuses_live_paths_and_foreign_folders(live, tmp_path):
    data, out = live
    before = snapshot_tree(out)
    with pytest.raises(RuntimeError):
        run.run_demo(out_dir=out)                    # live output folder
    with pytest.raises(RuntimeError):
        run.run_demo(out_dir=out / "sub")            # inside live output
    foreign = tmp_path / "user_files"
    foreign.mkdir()
    (foreign / "mine.txt").write_text("keep", encoding="utf-8")
    with pytest.raises(RuntimeError):
        run.run_demo(out_dir=foreign)                # exists, not a demo folder
    assert (foreign / "mine.txt").read_text() == "keep" and list(foreign.iterdir()) == [foreign / "mine.txt"]
    assert snapshot_tree(out) == before


def test_load_demo_refuses_a_data_folder_that_already_has_snapshots(live):
    data, _ = live
    before = snapshot_tree(data)
    with pytest.raises(RuntimeError):
        run.load_demo(data)
    assert snapshot_tree(data) == before


def test_demo_dates_all_use_the_demo_as_of_date(live, tmp_path):
    out = tmp_path / "demo_out"
    run.run_demo(out_dir=out)
    d = run.DEMO_AS_OF.isoformat()
    assert f"({d})" in (out / "health_report.md").read_text()
    assert all(f"({d})" in p.read_text().splitlines()[0] for p in (out / "briefs").glob("*.md"))
    assert {s["detected_on"] for s in json.loads((out / "signals.json").read_text())} == {d}


def test_cssf_rows_stay_freshness_unknown(tmp_path):
    p = tmp_path / "cssf.csv"
    p.write_text("CSSF ID,Name,Website\nA1,Test SA (example),https://t.example\n", encoding="utf-8")
    firms = cssf.read_csv(p)
    assert firms and all(f.seen_on == "" for f in firms)   # file existing or being read is not evidence per record


def test_source_status_is_literal_true_only_on_success(monkeypatch):
    monkeypatch.setenv("FCA_API_EMAIL", "x")
    monkeypatch.setenv("FCA_API_KEY", "y")
    monkeypatch.setattr(fca, "search", lambda t: ["1"])
    assert fca.check_status() == (True, "ok")
    def boom(t):
        raise OSError("token ok broken")
    monkeypatch.setattr(fca, "search", boom)
    assert fca.check_status() == (False, "error: OSError")
    monkeypatch.setenv("FCA_API_KEY", "")
    assert fca.check_status()[0] is False
