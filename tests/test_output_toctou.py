"""Time-of-check to time-of-use and writer races for derived outputs. Disposable temp folders, SYNTHETIC data. The manifest does NOT lock
writers and nothing here claims atomic visibility or concurrency safety. What is asserted: the bytes that are verified are the bytes that are
copied; a candidate backup is verified on disk before it is kept, and an existing verified last-good is put back if it is not; if the main
files change while a run is handling them, nothing is overwritten and the run says so; a pair is never reported verified unless one writer
wrote all of it."""
from __future__ import annotations
import json
import os
import sys
import threading
from datetime import date
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

from engine.notify import lists, outputs  # noqa: E402

BASE = "campaign_list"


def mk(names, as_of="2026-12-14"):
    import hashlib
    d = {"produced": True, "as_of": as_of, "eligible": [{c: "x" for c in lists.COLUMNS} | {"name": n, "sources": ["s"], "origins": ["live"]} for n in names],
         "held_back": []}
    d["pair_id"] = hashlib.sha256(json.dumps(d, sort_keys=True).encode()).hexdigest()[:16]
    return {"json": json.dumps(d, indent=2), "csv": lists.to_csv(d)}


def stub():
    j, c = lists.stub(date(2026, 12, 21), "not produced (X)")
    return {"json": j, "csv": c}


def put(d, f):
    assert outputs.publish(d, BASE, f)["error"] == ""


def grab(d, prefix=BASE):
    return {p.name: p.read_bytes() for p in sorted(d.glob(f"{prefix}.*")) if not p.name.endswith(".tmp")}


def names_in(d, base=BASE):
    return [r["name"] for r in json.loads((d / f"{base}.json").read_text())["eligible"]]


def with_hook(monkeypatch, name, hook):
    """Runs `hook` right after outputs._read_snapshot has read `name` (the main files), i.e. between the check and the copy."""
    real = outputs._read_snapshot
    state = {"fired": 0}

    def wrapped(out_dir, base, exts):
        snap = real(out_dir, base, exts)
        if base == name and not state["fired"]:
            state["fired"] += 1
            hook()
        return snap
    monkeypatch.setattr(outputs, "_read_snapshot", wrapped)
    return state


def test_a_writer_replacing_the_files_between_check_and_copy_changes_nothing_and_is_reported(tmp_path, monkeypatch):
    put(tmp_path, mk(["Old"]))
    outputs.publish_stub(tmp_path, BASE, stub(), "2026-12-20")                    # a verified last-good exists: L0
    put(tmp_path, mk(["A"]))
    l0 = grab(tmp_path, f"{BASE}.last_good")
    st = with_hook(monkeypatch, BASE, lambda: put(tmp_path, mk(["B"])))          # writer B publishes a newer list after our read
    r = outputs.publish_stub(tmp_path, BASE, stub(), "2026-12-21")
    assert st["fired"] == 1 and r["error"] == outputs.CONCURRENT and not r["stub_written"] and not r["kept_last_good"]
    assert names_in(tmp_path) == ["B"] and outputs.verify_pair(tmp_path, BASE) == "verified"      # B's list was not overwritten by our stub
    assert grab(tmp_path, f"{BASE}.last_good") == l0                              # the existing verified last-good is untouched
    note = outputs.failure_note("campaign list", BASE, "X", r)
    assert "another writer changed" in note and "SECRET" not in note and "OUT OF DATE" not in note


def test_the_copy_is_made_from_the_bytes_that_were_verified_never_from_the_files_read_later(tmp_path, monkeypatch):
    put(tmp_path, mk(["A"]))
    real = outputs._unchanged
    monkeypatch.setattr(outputs, "_unchanged", lambda *a, **k: True)             # disable the re-check to isolate the in-memory guarantee
    with_hook(monkeypatch, BASE, lambda: put(tmp_path, mk(["B"])))
    outputs.publish_stub(tmp_path, BASE, stub(), "2026-12-21")
    assert names_in(tmp_path, f"{BASE}.last_good") == ["A"]                       # the verified bytes (A) were copied, not whatever was on disk later
    assert outputs.verify_pair(tmp_path, f"{BASE}.last_good") == "verified"
    monkeypatch.setattr(outputs, "_unchanged", real)


def test_a_half_replaced_pair_read_during_a_writers_publish_is_never_copied_as_last_good(tmp_path):
    put(tmp_path, mk(["A"]))
    (tmp_path / f"{BASE}.csv").write_text(mk(["B"])["csv"], encoding="utf-8")     # what a reader sees mid-publish: new CSV, old JSON and manifest
    r = outputs.publish_stub(tmp_path, BASE, stub(), "2026-12-21")
    assert r["kept_unverified"] and not r["kept_last_good"] and not (tmp_path / f"{BASE}.last_good.json").exists()


def test_a_writer_changing_main_after_the_backup_stops_the_stub_and_keeps_the_new_main(tmp_path, monkeypatch):
    put(tmp_path, mk(["A"]))
    real, n = outputs._publish_marked, {"c": 0}

    def after_backup(*a, **k):
        res = real(*a, **k)
        n["c"] += 1
        put(tmp_path, mk(["B"]))                                                 # B publishes between our backup and our stub
        return res
    monkeypatch.setattr(outputs, "_publish_marked", after_backup)
    r = outputs.publish_stub(tmp_path, BASE, stub(), "2026-12-21")
    assert n["c"] == 1 and r["error"] == outputs.CONCURRENT and r["stage"] == "stub" and r["kept_last_good"] and not r["stub_written"]
    assert names_in(tmp_path) == ["B"] and names_in(tmp_path, f"{BASE}.last_good") == ["A"]     # A kept as marked last-good, B left alone
    assert outputs.verify_pair(tmp_path, f"{BASE}.last_good") == "verified"


def test_a_second_writer_interfering_with_the_backup_cannot_destroy_a_verified_last_good(tmp_path):
    put(tmp_path, mk(["Old"]))
    outputs.publish_stub(tmp_path, BASE, stub(), "2026-12-20")                    # L0 = verified last-good of "Old"
    put(tmp_path, mk(["A"]))
    l0 = grab(tmp_path, f"{BASE}.last_good")
    real, state = os.replace, {"hit": 0}

    def fake(src, dst):
        if str(dst).endswith(f"{BASE}.last_good.json") and not state["hit"]:
            state["hit"] += 1
            outputs.os = SimpleNamespace(replace=real, getpid=os.getpid)           # writer C writes a different last_good in the middle of ours
            assert outputs.publish(tmp_path, f"{BASE}.last_good", {"json": mk(["C"])["json"], "csv": mk(["C"])["csv"]})["error"] == ""
            outputs.os = SimpleNamespace(replace=fake, getpid=os.getpid)
        return real(src, dst)
    outputs.os = SimpleNamespace(replace=fake, getpid=os.getpid)
    try:
        r = outputs.publish_stub(tmp_path, BASE, stub(), "2026-12-21")
    finally:
        outputs.os = os
    assert state["hit"] == 1 and r["error"] == outputs.CONCURRENT and r["stage"] == "backup" and not r["stub_written"]
    assert grab(tmp_path, f"{BASE}.last_good") == l0                              # the earlier verified copy was put back from memory
    assert outputs.verify_pair(tmp_path, f"{BASE}.last_good") == "verified" and names_in(tmp_path) == ["A"]   # main untouched


def test_when_there_was_no_earlier_copy_an_interfered_backup_is_reported_not_promoted(tmp_path):
    put(tmp_path, mk(["A"]))
    real, state = os.replace, {"hit": 0}

    def fake(src, dst):
        if str(dst).endswith(f"{BASE}.last_good.json") and not state["hit"]:
            state["hit"] += 1
            outputs.os = SimpleNamespace(replace=real, getpid=os.getpid)
            outputs.publish(tmp_path, f"{BASE}.last_good", mk(["C"]))
            outputs.os = SimpleNamespace(replace=fake, getpid=os.getpid)
        return real(src, dst)
    outputs.os = SimpleNamespace(replace=fake, getpid=os.getpid)
    try:
        r = outputs.publish_stub(tmp_path, BASE, stub(), "2026-12-21")
    finally:
        outputs.os = os
    assert r["error"] == outputs.CONCURRENT and not r["kept_last_good"] and names_in(tmp_path) == ["A"]
    # EXACT LIMITATION: with no earlier verified copy there is nothing to put back, so the interfered last_good is left on disk as a mix.
    # It is reported as a failure, never counted as kept, and a manifest check shows it does not verify.
    assert outputs.verify_pair(tmp_path, f"{BASE}.last_good") == "mismatch"
    assert "another writer changed" in outputs.failure_note("campaign list", BASE, "X", r)


def test_the_stub_is_not_claimed_if_another_writer_overwrote_it(tmp_path):
    put(tmp_path, mk(["A"]))
    real, state = os.replace, {"hit": 0}

    def fake(src, dst):
        res = real(src, dst)
        if str(dst).endswith(f"{BASE}.json") and "last_good" not in str(dst) and not state["hit"]:
            state["hit"] += 1
            outputs.os = SimpleNamespace(replace=real, getpid=os.getpid)
            put(tmp_path, mk(["Z"]))                                              # a writer lands right after our stub
            outputs.os = SimpleNamespace(replace=fake, getpid=os.getpid)
        return res
    outputs.os = SimpleNamespace(replace=fake, getpid=os.getpid)
    try:
        r = outputs.publish_stub(tmp_path, BASE, stub(), "2026-12-21")
    finally:
        outputs.os = os
    assert r["error"] == outputs.CONCURRENT and not r["stub_written"]


@pytest.mark.parametrize("round_", range(6))
def test_real_threads_racing_to_publish_never_produce_a_falsely_verified_pair(tmp_path, round_):
    writers = [mk([f"W{i}-{k}" for k in range(1 + i)]) for i in range(4)]
    barrier = threading.Barrier(len(writers))
    errors = []

    def run(i):
        try:
            barrier.wait()
            for _ in range(15):
                outputs.publish(tmp_path, BASE, writers[i])
        except Exception as e:  # noqa: BLE001
            errors.append(type(e).__name__)
    ts = [threading.Thread(target=run, args=(i,)) for i in range(len(writers))]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not errors
    state = outputs.verify_pair(tmp_path, BASE)
    assert state in ("verified", "mismatch")
    if state == "verified":                                                       # verified must mean ONE writer wrote the whole pair
        j, c = (tmp_path / f"{BASE}.json").read_text(), (tmp_path / f"{BASE}.csv").read_text()
        assert any(j == w["json"] and c == w["csv"] for w in writers)
    r = outputs.publish_stub(tmp_path, BASE, stub(), "2026-12-21")
    assert r["stub_written"] and not (r["kept_last_good"] and state != "verified")        # a mismatched pair never becomes last-good
    if r["kept_last_good"]:
        assert outputs.verify_pair(tmp_path, f"{BASE}.last_good") == "verified"


def test_documented_limits_are_stated_not_hidden():
    src = " ".join(Path(outputs.__file__).read_text().split())
    for phrase in ("does not stop two writers", "does not make the swap atomic", "cannot tell a deliberately edited file"):
        assert phrase in src
