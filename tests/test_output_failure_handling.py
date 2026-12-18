"""Failure handling for derived outputs (campaign list, coverage report): repeated failures, interrupted writes, and failures around
the backup and the stub. An older file must not look current, the last valid one must not be silently lost or replaced by a stub or
a partial file, preserved copies are unmistakably NOT CURRENT, errors are loud and secret-free, routing outputs never change.
Faults are injected only into engine/notify/outputs.py (its own os.replace), never into the rest of the pipeline. SYNTHETIC data."""
from __future__ import annotations
import csv
import json
import os
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

import run  # noqa: E402
from engine import store  # noqa: E402
from engine.model import Firm  # noqa: E402
from engine.notify import outputs  # noqa: E402

AS_OF = date(2026, 12, 14)
ROUTING = ("signals.json", "hubspot_plan.json", "id_claims.json")
CRM = [{"id": "c1", "name": "x", "regulator_id": "fca_frn:1", "last_confirmed": "2026-12-01"}]


def F(i, seen="2026-12-01"):
    return Firm(source="fca_register", id_type="fca_frn", source_id=str(i), name=f"Synthetic {i} Ltd", country="GB", seen_on=seen, origin="live")


def seed(d):
    store.save_snapshot("fca_register", [F(1)], on="2026-12-07", root=d)
    store.save_snapshot("fca_register", [F(1), F(2)], on="2026-12-14", root=d)


def go(d, o, as_of=AS_OF):
    assert run.pipeline([], [], CRM, as_of=as_of, mode="live", data_dir=d, out_dir=o) == 0
    return {n: (o / n).read_text() for n in ROUTING}


def boom(*a, **k):
    raise RuntimeError("SECRET-TOKEN-123")


def reviews(o):
    return [r["reason"] for r in json.loads((o / "review_queue.json").read_text())]


def note(o, prefix="campaign list not produced"):
    return [r for r in reviews(o) if r.startswith(prefix)][0]


def inject(monkeypatch, should_fail):
    """should_fail(call_number, destination_name) -> bool. Only outputs.os.replace is affected."""
    state = {"n": 0, "failed": 0}
    real = os.replace

    def fake(a, b):
        state["n"] += 1
        if should_fail(state["n"], Path(b).name):
            state["failed"] += 1
            raise OSError("SECRET-PATH /x/y disk full")
        return real(a, b)
    monkeypatch.setattr(outputs, "os", SimpleNamespace(replace=fake, getpid=os.getpid))
    return state


def snap(o, *names):
    return {n: (o / n).read_bytes() for n in names if (o / n).exists()}


MAIN = ("campaign_list.json", "campaign_list.csv")
LG = ("campaign_list.last_good.json", "campaign_list.last_good.csv")


def test_failure_keeps_the_last_valid_list_marked_not_current_and_stubs_the_main_files(tmp_path, monkeypatch):
    d, o = tmp_path / "d", tmp_path / "o"
    seed(d)
    go(d, o)
    base = go(d, tmp_path / "ob", date(2026, 12, 21))      # routing reference at the same date as the failing run, no output faults
    good = json.loads((o / "campaign_list.json").read_text())
    good_rows = list(csv.reader((o / "campaign_list.csv").open(encoding="utf-8")))
    monkeypatch.setattr(run.lists, "build", boom)
    after = go(d, o, date(2026, 12, 21))
    stub = json.loads((o / "campaign_list.json").read_text())
    assert stub["produced"] is False and stub["eligible"] == [] and "RuntimeError" in stub["reason"]
    lg = json.loads((o / "campaign_list.last_good.json").read_text())
    assert lg["current"] is False and lg["produced"] is False and lg["last_good_copy"] is True and "NOT CURRENT" in lg["status"]
    assert lg["original_as_of"] == good["as_of"] == "2026-12-14" and lg["kept_on"] == "2026-12-21"
    assert {k: v for k, v in lg.items() if k in good and k not in ("produced",)} == {k: v for k, v in good.items() if k != "produced"}  # data kept
    rows = list(csv.reader((o / "campaign_list.last_good.csv").open(encoding="utf-8")))
    assert rows[0] == good_rows[0] + ["NOT_CURRENT"] and [r[:-1] for r in rows[1:]] == good_rows[1:] and all("NOT CURRENT" in r[-1] for r in rows[1:])
    assert not outputs.is_good(o / "campaign_list.last_good.json") and not outputs.is_good(o / "campaign_list.json")
    n = note(o)
    assert "campaign_list.last_good" in n and "NOT CURRENT" in n and "SECRET" not in n
    assert base == after


def test_repeated_failures_never_replace_last_good_with_a_stub_or_partial_file(tmp_path, monkeypatch):
    d, o = tmp_path / "d", tmp_path / "o"
    seed(d)
    go(d, o)
    monkeypatch.setattr(run.lists, "build", boom)
    go(d, o, date(2026, 12, 21))
    first = snap(o, *LG)
    for day in (22, 23, 24, 25):
        go(d, o, date(2026, 12, day))
        assert snap(o, *LG) == first                                        # byte-identical after every further failure
        assert json.loads((o / "campaign_list.last_good.json").read_text())["kept_on"] == "2026-12-21"
        assert json.loads((o / "campaign_list.json").read_text())["produced"] is False
        assert "last_good" not in note(o)                                  # nothing new was kept, and it does not claim to have


def test_failure_after_a_failure_with_a_flaky_backup_still_keeps_the_first_last_good(tmp_path, monkeypatch):
    d, o = tmp_path / "d", tmp_path / "o"
    seed(d)
    go(d, o)
    with monkeypatch.context() as m:
        m.setattr(run.lists, "build", boom)
        go(d, o, date(2026, 12, 21))
    first = snap(o, *LG)
    go(d, o, date(2026, 12, 22))                                            # recovery: a new valid list
    with monkeypatch.context() as m:
        m.setattr(run.lists, "build", boom)
        st = inject(m, lambda n, name: "last_good" in name and name.endswith(".csv"))      # CSV backup interrupted
        before_main = snap(o, *MAIN)
        go(d, o, date(2026, 12, 23))
    assert st["failed"] >= 1                                                # the injected fault really fired
    assert snap(o, *LG) == first                                            # the older last_good survived the failed backup
    assert snap(o, *MAIN) == before_main                                    # valid main files NOT replaced by a stub
    n = note(o)
    assert "backup of the last valid copy could not be written (OSError)" in n and "OUT OF DATE" in n and "SECRET" not in n


def test_backup_failure_leaves_the_valid_main_files_untouched_and_loud(tmp_path, monkeypatch):
    d, o = tmp_path / "d", tmp_path / "o"
    seed(d)
    go(d, o)
    base = go(d, tmp_path / "ob", date(2026, 12, 21))      # routing reference at the same date as the failing run, no output faults
    before = snap(o, *MAIN)
    monkeypatch.setattr(run.lists, "build", boom)
    st = inject(monkeypatch, lambda n, name: "last_good" in name)
    after = go(d, o, date(2026, 12, 21))
    assert st["failed"] >= 1
    assert snap(o, *MAIN) == before and not (o / "campaign_list.last_good.json").exists()
    assert "OUT OF DATE" in note(o) and base == after


def test_stub_write_failure_rolls_back_a_half_replaced_pair_and_is_loud(tmp_path, monkeypatch):
    d, o = tmp_path / "d", tmp_path / "o"
    seed(d)
    go(d, o)
    base = go(d, tmp_path / "ob", date(2026, 12, 21))      # routing reference at the same date as the failing run, no output faults
    before = snap(o, *MAIN)
    monkeypatch.setattr(run.lists, "build", boom)
    # the stub's JSON replace fails after its CSV was replaced: the CSV must be restored, so no stub/old mismatch is left
    st = inject(monkeypatch, lambda n, name: name == "campaign_list.json")
    after = go(d, o, date(2026, 12, 21))
    assert st["failed"] >= 1
    assert snap(o, *MAIN) == before
    assert (o / "campaign_list.last_good.json").exists()                    # the backup itself succeeded, and is marked
    n = note(o)
    assert "the stub could not be written (OSError)" in n and "OUT OF DATE" in n and "do not use them" in n and "SECRET" not in n
    assert base == after


def test_interrupted_good_write_rolls_back_the_csv_then_the_failure_path_is_consistent(tmp_path, monkeypatch):
    d, o = tmp_path / "d", tmp_path / "o"
    seed(d)
    go(d, o)
    old_csv = (o / "campaign_list.csv").read_bytes()
    store.save_snapshot("fca_register", [F(1), F(2), F(3)], on="2026-12-21", root=d)
    fail_once = {"done": False}

    def only_first_json(n, name):
        if name == "campaign_list.json" and not fail_once["done"]:
            fail_once["done"] = True
            return True
        return False
    st = inject(monkeypatch, only_first_json)
    go(d, o, date(2026, 12, 21))
    assert st["failed"] == 1
    j = json.loads((o / "campaign_list.json").read_text())
    assert j["produced"] is False and (o / "campaign_list.csv").read_text().count("\n") == 1          # a consistent stub pair
    rows = list(csv.reader((o / "campaign_list.last_good.csv").open(encoding="utf-8")))
    assert {r[-2] for r in rows[1:]} == {"2026-12-14"}                       # the backup is the OLD pair, not the interrupted new CSV
    assert [r[:-1] for r in rows] == list(csv.reader(old_csv.decode().splitlines())) and "SECRET" not in json.dumps(reviews(o))


def test_failed_rollback_leaves_a_visibly_mismatched_pair_and_the_old_backup_is_kept(tmp_path, monkeypatch):
    d, o = tmp_path / "d", tmp_path / "o"
    seed(d)
    go(d, o)
    with monkeypatch.context() as m:
        m.setattr(run.lists, "build", boom)
        go(d, o, date(2026, 12, 20))
    lg = snap(o, *LG)
    go(d, o, date(2026, 12, 21))                                            # recovery: a good list for 2026-12-21
    store.save_snapshot("fca_register", [F(1), F(2), F(3)], on="2026-12-28", root=d)
    calls = {"csv": 0}

    def fail(n, name):
        if name == "campaign_list.json":
            return True                                                      # JSON replace always fails
        if name == "campaign_list.csv":
            calls["csv"] += 1
            return calls["csv"] > 1                                          # the CSV replace works once, the rollback and stub do not
        return False
    st = inject(monkeypatch, fail)
    go(d, o, date(2026, 12, 28))
    assert st["failed"] >= 2
    assert snap(o, *LG) == lg                                                # the older marked backup is untouched
    rows = list(csv.reader((o / "campaign_list.csv").open(encoding="utf-8")))
    assert {r[-1] for r in rows[1:]} == {"2026-12-28"} and json.loads((o / "campaign_list.json").read_text())["as_of"] == "2026-12-21"
    n = note(o)
    assert "OUT OF DATE" in n and "SECRET" not in n


def test_a_mismatched_main_pair_is_never_backed_up(tmp_path, monkeypatch):
    d, o = tmp_path / "d", tmp_path / "o"
    seed(d)
    go(d, o)
    txt = (o / "campaign_list.csv").read_text().replace("2026-12-14", "2026-11-01")     # as if a process died between the two replaces
    (o / "campaign_list.csv").write_text(txt, encoding="utf-8")
    monkeypatch.setattr(run.lists, "build", boom)
    go(d, o, date(2026, 12, 21))
    assert not (o / "campaign_list.last_good.json").exists()                     # a mismatched pair is NEVER last-good
    n = note(o)
    assert "NOT treated as last-good" in n and "campaign_list.unverified" in n and "NOT VERIFIED" in n
    u = json.loads((o / "campaign_list.unverified.json").read_text())
    assert u["pair_verified"] is False and u["current"] is False and u["produced"] is False and "NOT VERIFIED" in u["status"]
    assert json.loads((o / "campaign_list.json").read_text())["produced"] is False


def test_leftover_temp_files_and_first_ever_failure(tmp_path, monkeypatch):
    d, o = tmp_path / "d", tmp_path / "o"
    seed(d)
    o.mkdir()
    (o / "campaign_list.json.tmp").write_text("{half", encoding="utf-8")
    go(d, o)
    assert json.loads((o / "campaign_list.json").read_text())["produced"] is True
    d2, o2 = tmp_path / "d2", tmp_path / "o2"
    seed(d2)
    monkeypatch.setattr(run.lists, "build", boom)
    go(d2, o2)
    assert not (o2 / "campaign_list.last_good.json").exists() and json.loads((o2 / "campaign_list.json").read_text())["produced"] is False


def test_csv_carries_the_list_date_so_a_mismatched_pair_is_visible(tmp_path):
    d, o = tmp_path / "d", tmp_path / "o"
    seed(d)
    go(d, o)
    rows = list(csv.reader((o / "campaign_list.csv").open(encoding="utf-8")))
    assert rows[0][-1] == "list_as_of" and {r[-1] for r in rows[1:]} == {json.loads((o / "campaign_list.json").read_text())["as_of"]}


def test_coverage_report_repeated_failures_and_backup_marking(tmp_path, monkeypatch):
    d, o = tmp_path / "d", tmp_path / "o"
    seed(d)
    go(d, o)
    base = go(d, tmp_path / "ob", date(2026, 12, 21))      # routing reference at the same date as the failing run, no output faults
    good = json.loads((o / "coverage_report.json").read_text())
    monkeypatch.setattr(run.coverage, "report", boom)
    after = go(d, o, date(2026, 12, 21))
    lg = snap(o, "coverage_report.last_good.json", "coverage_report.last_good.md")
    j = json.loads(lg["coverage_report.last_good.json"])
    assert j["current"] is False and j["produced"] is False and j["original_as_of"] == good["as_of"]
    assert lg["coverage_report.last_good.md"].decode().startswith("> NOT CURRENT")
    for day in (22, 23):
        go(d, o, date(2026, 12, day))
        assert snap(o, "coverage_report.last_good.json", "coverage_report.last_good.md") == lg
    assert base == after and "SECRET" not in note(o, "coverage report not produced")
    st = inject(monkeypatch, lambda n, name: True)
    go(d, o, date(2026, 12, 24))
    assert st["failed"] >= 1
    assert "OUT OF DATE" in note(o, "coverage report not produced")


def test_unit_is_good_ignores_stubs_and_marked_copies(tmp_path):
    p = tmp_path / "x.json"
    for text, expect in (('{"produced": false}', False), ('{"produced": false, "last_good_copy": true}', False), ("[1]", False),
                         ("{trunc", False), ('{"a": 1}', True), ('{"produced": true}', True)):
        p.write_text(text)
        assert outputs.is_good(p) is expect


def test_an_operator_can_tell_a_mismatched_prior_pair_from_an_ordinary_failure_without_any_exception_text(tmp_path, monkeypatch, capsys):
    # ordinary failure: previous pair verified
    d, o = tmp_path / "d", tmp_path / "o"
    seed(d)
    go(d, o)
    monkeypatch.setattr(run.lists, "build", boom)
    go(d, o, date(2026, 12, 21))
    ordinary_note = note(o)
    ordinary_stub = json.loads((o / "campaign_list.json").read_text())
    # mismatched prior pair: a good run, then the CSV is replaced by another run's (same date, different content), then a failure
    monkeypatch.undo()
    d2, o2 = tmp_path / "d2", tmp_path / "o2"
    seed(d2)
    go(d2, o2)
    (o2 / "campaign_list.csv").write_text((o2 / "campaign_list.csv").read_text().replace("Synthetic 2 Ltd", "Other Ltd"), encoding="utf-8")
    monkeypatch.setattr(run.lists, "build", boom)
    capsys.readouterr()
    go(d2, o2, date(2026, 12, 21))
    printed = capsys.readouterr().out
    mismatch_note = note(o2)
    mismatch_stub = json.loads((o2 / "campaign_list.json").read_text())
    assert ordinary_stub["previous_outputs"] == "kept_as_last_good"
    assert mismatch_stub["previous_outputs"] == "set_aside_unverified_because_files_did_not_match"
    assert "last_good" in ordinary_note and "NOT treated as last-good" not in ordinary_note
    assert "NOT treated as last-good" in mismatch_note and "NOT VERIFIED" in mismatch_note and "campaign_list.unverified" in mismatch_note
    assert "SECRET" not in json.dumps([ordinary_note, mismatch_note, ordinary_stub, mismatch_stub]) and "SECRET" not in printed
    assert "NOT VERIFIED" in printed and "RuntimeError" in printed             # the console line says it too, with the type name only
    assert not (o2 / "campaign_list.last_good.json").exists()                  # and the mismatched pair was never promoted
    assert json.loads((o2 / "campaign_list.unverified.json").read_text())["pair_verified"] is False
