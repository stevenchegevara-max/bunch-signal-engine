"""Live-write code paths, exercised with fakes only. No network is possible: requests is replaced."""
from __future__ import annotations
import json
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402
import requests  # noqa: E402

import run  # noqa: E402
from engine import store  # noqa: E402
from engine.crm import hubspot  # noqa: E402
from engine.model import Firm  # noqa: E402


def op(i):
    return {"dedupe_key": f"k{i}", "gates": {"passed": True}, "company": {"regulator_id": f"fca_frn:{i}", "name": f"F{i} (example)", "country": "GB", "domain": ""},
            "task": {"owner": "AE UK", "subject": "s", "body": "b", "priority": "HIGH"}}


@pytest.fixture
def fake(monkeypatch):
    calls = {"company": [], "task": []}
    monkeypatch.setenv("HUBSPOT_TOKEN", "fake-token")
    monkeypatch.setenv("HUBSPOT_WRITE", "true")
    monkeypatch.setattr(hubspot, "_find_company", lambda rid: None)
    monkeypatch.setattr(hubspot, "_create_company", lambda props: calls["company"].append(props) or "c1")
    monkeypatch.setattr(hubspot, "_create_task", lambda *a: calls["task"].append(a) or "t1")
    return calls


def test_live_write_is_idempotent_across_reruns(fake, tmp_path):
    assert "2 tasks, 0 already" in hubspot.push([op(1), op(2)], tmp_path / "out", tmp_path / "d")
    assert "0 tasks, 2 already" in hubspot.push([op(1), op(2)], tmp_path / "out", tmp_path / "d")
    assert len(fake["task"]) == 2


def test_failure_stops_and_keeps_ledger_of_what_succeeded(fake, monkeypatch, tmp_path):
    n = {"i": 0}
    def flaky(*a):
        n["i"] += 1
        if n["i"] == 2:
            raise requests.ConnectionError("down")
        return "t"
    monkeypatch.setattr(hubspot, "_create_task", flaky)
    with pytest.raises(hubspot.WriteError) as e:
        hubspot.push([op(1), op(2), op(3)], tmp_path / "out", tmp_path / "d")
    assert "stopped after 1 tasks" in str(e.value) and "down" not in str(e.value)
    assert json.loads((tmp_path / "d" / "state" / "hubspot_pushed.json").read_text()) == ["k1"]
    monkeypatch.setattr(hubspot, "_create_task", lambda *a: "t")
    assert "2 tasks, 1 already" in hubspot.push([op(1), op(2), op(3)], tmp_path / "out", tmp_path / "d")


def test_corrupt_ledger_refuses_to_write(fake, tmp_path):
    p = tmp_path / "d" / "state" / "hubspot_pushed.json"
    p.parent.mkdir(parents=True)
    p.write_text("nope", encoding="utf-8")
    with pytest.raises(hubspot.WriteError):
        hubspot.push([op(1)], tmp_path / "out", tmp_path / "d")
    assert fake["task"] == [] and p.read_text() == "nope"


@pytest.mark.parametrize("flag", ["TRUE", "True", "1", "yes", ""])
def test_only_exact_lowercase_true_enables_writes(fake, monkeypatch, tmp_path, flag):
    monkeypatch.setenv("HUBSPOT_WRITE", flag)
    assert hubspot.push([op(1)], tmp_path / "out", tmp_path / "d").startswith("dry run")
    assert fake["task"] == []


def test_demo_mode_never_writes_even_with_write_flag_and_token(fake, tmp_path):
    assert run.run_demo(out_dir=tmp_path / "demo_out") == 0
    assert fake["task"] == [] and fake["company"] == []


def test_allow_write_false_is_dry_run(fake, tmp_path):
    assert hubspot.push([op(1)], tmp_path / "out", tmp_path / "d", allow_write=False).startswith("dry run")
    assert fake["task"] == []


def test_empty_fca_result_does_not_save_a_snapshot(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(run.fca, "check_status", lambda: (True, "ok"))
    monkeypatch.setattr(run.fca, "fetch", lambda: [])
    monkeypatch.setattr(run.companies_house, "check_status", lambda: (False, "missing"))
    monkeypatch.setattr(run.cssf, "fetch", lambda: [])
    monkeypatch.setattr(run.jobs, "fetch", lambda: [])
    assert run.fetch_live(tmp_path)[3] == set()
    assert not (tmp_path / "snapshots").exists()


def test_plan_dedupe_key_is_stable_and_specific():
    from types import SimpleNamespace as NS
    rec = NS(canonical_id="fca_frn:1", get=lambda f: "n", ids={})
    s = lambda d: NS(type="new_firm", detail=d, source_url="u", firm_name="n", why_it_matters="w", confidence="high",
                    event_date="", observed_on="", detected_on="2026-12-14")
    a = hubspot.plan([{"record": rec, "signal": s("x"), "owner": "o"}])[0]["dedupe_key"]
    assert a == hubspot.plan([{"record": rec, "signal": s("x"), "owner": "o"}])[0]["dedupe_key"]
    assert a != hubspot.plan([{"record": rec, "signal": s("y"), "owner": "o"}])[0]["dedupe_key"]
