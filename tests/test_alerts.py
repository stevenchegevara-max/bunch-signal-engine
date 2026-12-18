"""Zero-signal alert: threshold, resets, failed runs, mode isolation. Temp dirs only, no network."""
from __future__ import annotations
import json
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

import run  # noqa: E402
from engine import alerts, store  # noqa: E402
from engine.model import Firm  # noqa: E402

D0 = date(2026, 12, 1)


def day(n):
    return D0 + timedelta(days=n)


def rec(tmp, mode, n, status, signals=0):
    return alerts.record(tmp, mode, day(n), status, signals)


def test_threshold_is_reached_only_at_n_consecutive_zero_runs(tmp_path):
    for n in range(2):
        log = rec(tmp_path, "live", n, alerts.OK)
    assert alerts.check(log, "live", 3) == (False, 2)
    log = rec(tmp_path, "live", 2, alerts.OK)
    assert alerts.check(log, "live", 3) == (True, 3)
    assert alerts.check(log, "live", 4) == (False, 3)


def test_a_run_with_signals_resets_the_streak(tmp_path):
    rec(tmp_path, "live", 0, alerts.OK)
    rec(tmp_path, "live", 1, alerts.OK)
    log = rec(tmp_path, "live", 2, alerts.OK, signals=1)
    assert alerts.zero_streak(log, "live") == 0
    log = rec(tmp_path, "live", 3, alerts.OK)
    assert alerts.zero_streak(log, "live") == 1


def test_failed_runs_are_neutral_never_zero_never_reset(tmp_path):
    rec(tmp_path, "live", 0, alerts.OK)
    rec(tmp_path, "live", 1, alerts.FAILED)
    log = rec(tmp_path, "live", 2, alerts.OK)
    assert alerts.zero_streak(log, "live") == 2          # failed run did not reset the streak
    log = rec(tmp_path, "live", 3, alerts.FAILED)
    log = rec(tmp_path, "live", 4, alerts.FAILED)
    assert alerts.zero_streak(log, "live") == 2          # and did not count as a zero run


def test_failures_alone_never_raise_the_zero_signal_alert(tmp_path):
    for n in range(5):
        log = rec(tmp_path, "live", n, alerts.FAILED)
    assert alerts.check(log, "live", 3) == (False, 0)


def test_baseline_is_neutral(tmp_path):
    rec(tmp_path, "live", 0, alerts.BASELINE)
    log = rec(tmp_path, "live", 1, alerts.OK)
    assert alerts.zero_streak(log, "live") == 1


def test_same_day_rerun_replaces_the_entry_not_double_counts(tmp_path):
    rec(tmp_path, "live", 0, alerts.OK)
    log = rec(tmp_path, "live", 0, alerts.OK)
    assert len(log) == 1 and alerts.zero_streak(log, "live") == 1
    log = rec(tmp_path, "live", 0, alerts.OK, signals=2)   # later run that day found signals
    assert alerts.zero_streak(log, "live") == 0


def test_modes_never_mix(tmp_path):
    for n in range(3):
        rec(tmp_path, "demo", n, alerts.OK)
    log = alerts.load(tmp_path)
    assert alerts.zero_streak(log, "demo") == 3
    assert alerts.zero_streak(log, "live") == 0


def test_corrupt_state_is_refused_and_left_untouched(tmp_path):
    p = tmp_path / "state" / "run_log.json"
    p.parent.mkdir()
    p.write_text("{not json", encoding="utf-8")
    with pytest.raises(alerts.StateError):
        alerts.record(tmp_path, "live", day(0), alerts.OK)
    assert p.read_text() == "{not json"
    p.write_text(json.dumps([{"mode": "live", "date": "x", "status": "weird"}]), encoding="utf-8")
    with pytest.raises(alerts.StateError):
        alerts.load(tmp_path)


def _firm():
    return Firm(source="fca_register", id_type="fca_frn", source_id="1", name="A", country="GB",
                status="Authorised", seen_on="2026-12-01", origin="live")


def _pipeline_day(tmp, n, monkeypatch, unchanged=True):
    monkeypatch.setitem(run.RULES, "alerts", {"fail_if_zero_signals_after_runs": 3})
    return run.pipeline([], [], [], as_of=day(n), mode="live", data_dir=tmp / "data", out_dir=tmp / "out")


def test_pipeline_alerts_on_third_comparable_zero_run_and_baseline_does_not_count(tmp_path, monkeypatch, capsys):
    root = tmp_path / "data"
    store.save_snapshot("fca_register", [_firm()], on="2026-12-01", root=root)
    assert _pipeline_day(tmp_path, 0, monkeypatch) == 0           # only one snapshot: baseline
    assert "baseline" in capsys.readouterr().out
    store.save_snapshot("fca_register", [_firm()], on="2026-12-02", root=root)   # identical, so zero signals
    for n in (1, 2):
        _pipeline_day(tmp_path, n, monkeypatch)
        assert "ALERT" not in capsys.readouterr().out
    _pipeline_day(tmp_path, 3, monkeypatch)
    assert "ALERT: 3 runs in a row" in capsys.readouterr().out


def test_failed_loader_records_failure_and_returns_1(tmp_path, monkeypatch, capsys):
    def boom():
        raise ValueError("secret-token-123 in a url")
    assert run.run_mode("live", day(0), tmp_path, tmp_path / "out", boom) == 1
    out = capsys.readouterr().out
    assert "RUN FAILED" in out and "ValueError" in out and "secret-token-123" not in out
    log = alerts.load(tmp_path)
    assert log[0]["status"] == alerts.FAILED and alerts.zero_streak(log, "live") == 0


def test_no_usable_source_is_a_failed_run_not_a_zero_run(tmp_path, capsys):
    assert run.run_mode("live", day(0), tmp_path, tmp_path / "out", lambda: ([], [], [], False)) == 1
    assert alerts.load(tmp_path)[0]["status"] == alerts.FAILED
    assert not (tmp_path / "out").exists()  # nothing was produced from an empty fetch
