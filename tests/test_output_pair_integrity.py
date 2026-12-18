"""Pair integrity for derived outputs: same-date/different-content, empty lists, legacy files (no manifest), a hard process exit between
replaces, restart and repeated failure, overlapping writers. Disposable temp folders only; SYNTHETIC data. A mismatched pair must never
be treated as last-good, valid data must not be lost, and the limits (no true atomicity, no lock, no authenticity) are asserted, not hidden."""
from __future__ import annotations
import csv
import io
import json
import os
import subprocess
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402

from engine.notify import lists, outputs  # noqa: E402

BASE = "campaign_list"


def doc(names, as_of="2026-12-14"):
    d = {"produced": True, "as_of": as_of, "eligible": [{c: "x" for c in lists.COLUMNS} | {"name": n, "sources": ["s"], "origins": ["live"]} for n in names],
         "held_back": []}
    import hashlib
    d["pair_id"] = hashlib.sha256(json.dumps(d, sort_keys=True).encode()).hexdigest()[:16]
    return d


def files(names, as_of="2026-12-14"):
    d = doc(names, as_of)
    return {"json": json.dumps(d, indent=2), "csv": lists.to_csv(d)}


def stub_files():
    j, c = lists.stub(date(2026, 12, 21), "not produced (X)")
    return {"json": j, "csv": c}


def put(d, f):
    assert outputs.publish(d, BASE, f)["error"] == ""


# ---------- verification ----------

def test_same_date_different_content_is_a_mismatch(tmp_path):
    put(tmp_path, files(["Alpha"]))
    assert outputs.verify_pair(tmp_path, BASE) == "verified"
    (tmp_path / f"{BASE}.csv").write_text(files(["Beta"])["csv"], encoding="utf-8")     # B's CSV next to A's JSON, same as_of
    assert outputs.verify_pair(tmp_path, BASE) == "mismatch"


def test_empty_lists_are_covered_by_the_manifest_even_though_the_csv_has_no_rows(tmp_path):
    put(tmp_path, files(["Alpha"]))
    (tmp_path / f"{BASE}.csv").write_text(files([])["csv"], encoding="utf-8")           # header-only CSV next to a non-empty JSON
    assert outputs.verify_pair(tmp_path, BASE) == "mismatch"
    put(tmp_path, files([]))
    assert outputs.verify_pair(tmp_path, BASE) == "verified"
    (tmp_path / f"{BASE}.json").write_text(files(["Zed"])["json"], encoding="utf-8")
    assert outputs.verify_pair(tmp_path, BASE) == "mismatch"


def test_missing_file_or_edited_manifest_is_a_mismatch(tmp_path):
    put(tmp_path, files(["Alpha"]))
    (tmp_path / f"{BASE}.manifest.json").write_text("{bad", encoding="utf-8")
    assert outputs.verify_pair(tmp_path, BASE) == "mismatch"
    (tmp_path / f"{BASE}.manifest.json").write_text('{"files": {"json": "00", "csv": "00"}}', encoding="utf-8")
    assert outputs.verify_pair(tmp_path, BASE) == "mismatch"
    assert outputs.verify_pair(tmp_path / "nothing", BASE) == "absent"


def test_legacy_pairs_without_a_manifest_are_only_ok_if_dates_and_content_ids_agree(tmp_path):
    a, b = files(["Alpha"]), files(["Beta"])
    (tmp_path / f"{BASE}.json").write_text(a["json"], encoding="utf-8")
    (tmp_path / f"{BASE}.csv").write_text(a["csv"], encoding="utf-8")
    assert outputs.verify_pair(tmp_path, BASE) == "legacy_ok"                         # cannot be proven, so never "verified"
    (tmp_path / f"{BASE}.csv").write_text(b["csv"], encoding="utf-8")                  # same date, different content id
    assert outputs.verify_pair(tmp_path, BASE) == "legacy_mismatch"
    c = files(["Alpha"], "2026-11-01")
    (tmp_path / f"{BASE}.csv").write_text(c["csv"], encoding="utf-8")                  # different date
    assert outputs.verify_pair(tmp_path, BASE) == "legacy_mismatch"


def test_a_legacy_empty_csv_cannot_be_checked_and_that_is_reported_as_legacy_not_verified(tmp_path):
    (tmp_path / f"{BASE}.json").write_text(files(["Alpha"])["json"], encoding="utf-8")
    (tmp_path / f"{BASE}.csv").write_text(files([])["csv"], encoding="utf-8")
    assert outputs.verify_pair(tmp_path, BASE) == "legacy_ok"                          # the limit: nothing in a header-only CSV can disagree


# ---------- what a standalone CSV reader can and cannot tell ----------

def test_a_standalone_csv_shows_its_date_and_content_id_but_cannot_detect_a_mismatch_alone_or_when_empty():
    f = files(["Alpha"])
    rows = list(csv.reader(io.StringIO(f["csv"])))
    head = rows[0]
    assert head[-2:] == ["list_id", "list_as_of"] and rows[1][head.index("list_id")] == json.loads(f["json"])["pair_id"]
    assert rows[1][-1] == "2026-12-14"                                                  # with the JSON in hand, ids can be compared
    assert len(list(csv.reader(io.StringIO(files([])["csv"])))) == 1                    # an empty list has no rows to carry the id


# ---------- publish / stub behaviour with the new states ----------

def test_publish_writes_a_manifest_last_and_it_matches_what_was_written(tmp_path):
    put(tmp_path, files(["Alpha"]))
    m = json.loads((tmp_path / f"{BASE}.manifest.json").read_text())
    assert set(m["files"]) == {"json", "csv"} and outputs.verify_pair(tmp_path, BASE) == "verified"


def test_a_verified_pair_is_backed_up_and_a_mismatched_one_is_set_aside_not_called_last_good(tmp_path):
    put(tmp_path, files(["Alpha"]))
    r = outputs.publish_stub(tmp_path, BASE, stub_files(), "2026-12-21")
    assert r["kept_last_good"] and not r["kept_unverified"]
    lg = json.loads((tmp_path / f"{BASE}.last_good.json").read_text())
    assert lg["pair_verified"] is True and lg["current"] is False and outputs.verify_pair(tmp_path, f"{BASE}.last_good") == "verified"
    first = {p.name: p.read_bytes() for p in tmp_path.glob(f"{BASE}.last_good.*")}
    put(tmp_path, files(["Beta"]))
    (tmp_path / f"{BASE}.csv").write_text(files(["Gamma"])["csv"], encoding="utf-8")   # a mismatched main pair
    r = outputs.publish_stub(tmp_path, BASE, stub_files(), "2026-12-22")
    assert r["kept_unverified"] and not r["kept_last_good"]
    assert {p.name: p.read_bytes() for p in tmp_path.glob(f"{BASE}.last_good.*")} == first      # the verified last-good is untouched
    u = json.loads((tmp_path / f"{BASE}.unverified.json").read_text())
    assert u["pair_verified"] is False and u["eligible"][0]["name"] == "Beta"                  # valid data preserved, labelled
    assert json.loads((tmp_path / f"{BASE}.json").read_text())["produced"] is False


def test_a_legacy_pair_is_kept_but_marked_unverified_in_its_json(tmp_path):
    a = files(["Alpha"])
    (tmp_path / f"{BASE}.json").write_text(a["json"], encoding="utf-8")
    (tmp_path / f"{BASE}.csv").write_text(a["csv"], encoding="utf-8")
    r = outputs.publish_stub(tmp_path, BASE, stub_files(), "2026-12-21")
    assert r["kept_last_good"] and r["legacy"]
    assert json.loads((tmp_path / f"{BASE}.last_good.json").read_text())["pair_verified"] is False
    assert "could not be verified" in outputs.failure_note("campaign list", BASE, "X", r)


def test_the_stub_pair_itself_verifies_and_repeated_failures_keep_the_first_last_good(tmp_path):
    put(tmp_path, files(["Alpha"]))
    outputs.publish_stub(tmp_path, BASE, stub_files(), "2026-12-21")
    first = {p.name: p.read_bytes() for p in tmp_path.glob(f"{BASE}.last_good.*")}
    assert outputs.verify_pair(tmp_path, BASE) == "verified"
    for day in ("22", "23", "24"):
        r = outputs.publish_stub(tmp_path, BASE, stub_files(), f"2026-12-{day}")
        assert not r["kept_last_good"] and not r["kept_unverified"] and r["stub_written"]
        assert {p.name: p.read_bytes() for p in tmp_path.glob(f"{BASE}.last_good.*")} == first


# ---------- hard process exit between replaces ----------

CHILD = r"""
import os, sys, json
sys.path.insert(0, sys.argv[1])
from types import SimpleNamespace
from engine.notify import outputs
real = os.replace
def die(a, b):
    if str(b).endswith(sys.argv[3]):
        os._exit(9)                      # hard exit: no cleanup, no exception handling
    return real(a, b)
outputs.os = SimpleNamespace(replace=die, getpid=os.getpid)
files = json.loads(sys.argv[4])
outputs.publish(__import__("pathlib").Path(sys.argv[2]), "campaign_list", files)
"""


@pytest.mark.parametrize("die_on", ["campaign_list.json", "campaign_list.manifest.json", "campaign_list.csv"])
def test_hard_exit_between_replaces_leaves_a_pair_that_does_not_verify_or_is_still_the_old_one(tmp_path, die_on):
    put(tmp_path, files(["Alpha"]))
    old = {p.name: p.read_bytes() for p in tmp_path.glob(f"{BASE}.*") if not p.name.endswith(".tmp")}
    new = files(["Beta"])
    proc = subprocess.run([sys.executable, "-I", "-c", CHILD, str(ROOT), str(tmp_path), die_on, json.dumps(new)], cwd=tmp_path, capture_output=True)
    assert proc.returncode == 9
    state = outputs.verify_pair(tmp_path, BASE)
    now = {p.name: p.read_bytes() for p in tmp_path.glob(f"{BASE}.*") if not p.name.endswith(".tmp")}
    if die_on == "campaign_list.csv":
        assert now == old and state == "verified"                    # died before any replace: the old pair is intact and verifies
    else:
        assert state == "mismatch"                                   # the pair is half new: it must not verify
    # restart: the next failure must not treat a mismatched pair as last-good, and must keep the data
    r = outputs.publish_stub(tmp_path, BASE, stub_files(), "2026-12-21")
    if state == "mismatch":
        assert r["kept_unverified"] and not (tmp_path / f"{BASE}.last_good.json").exists()
        assert json.loads((tmp_path / f"{BASE}.unverified.json").read_text())["pair_verified"] is False
    assert r["stub_written"] and outputs.verify_pair(tmp_path, BASE) == "verified"
    again = outputs.publish_stub(tmp_path, BASE, stub_files(), "2026-12-22")                # repeated failure after a restart
    assert not again["kept_last_good"] and again["stub_written"]


# ---------- overlapping writers ----------

def test_overlapping_writers_leave_a_pair_that_does_not_verify(tmp_path):
    put(tmp_path, files(["Base"]))
    a, b = files(["Alpha"]), files(["Beta"])
    real, state = os.replace, {"b_ran": False}

    def fake(src, dst):
        if str(dst).endswith(f"{BASE}.json") and not state["b_ran"]:
            state["b_ran"] = True
            outputs.os = SimpleNamespace(replace=real, getpid=os.getpid)        # writer B runs a complete publish in the middle of A's
            assert outputs.publish(tmp_path, BASE, b)["error"] == ""
            outputs.os = SimpleNamespace(replace=fake, getpid=os.getpid)
        return real(src, dst)
    outputs.os = SimpleNamespace(replace=fake, getpid=os.getpid)
    try:
        assert outputs.publish(tmp_path, BASE, a)["error"] == ""                 # A finishes last, so the manifest is A's
    finally:
        outputs.os = os
    csv_is_b = (tmp_path / f"{BASE}.csv").read_text() == b["csv"]
    assert csv_is_b and outputs.verify_pair(tmp_path, BASE) == "mismatch"          # A's manifest vs B's CSV
    r = outputs.publish_stub(tmp_path, BASE, stub_files(), "2026-12-21")
    assert r["kept_unverified"] and not r["kept_last_good"]


def test_two_writers_do_not_share_a_temp_file_name(tmp_path):
    names = {outputs._tmp(tmp_path / "x.json").name for _ in range(5)}
    assert len(names) == 5 and all(str(os.getpid()) in n for n in names)


def test_no_lock_is_taken_and_atomicity_is_not_claimed():
    src = " ".join(Path(outputs.__file__).read_text().split())              # whitespace-normalised: the phrases wrap across lines
    assert "O_EXCL" not in src and "flock" not in src                         # no lock is taken
    assert "cannot be swapped atomically" in src and "does not make the swap atomic" in src and "does not stop two writers" in src


# ---------- failure around the backup and the stub with the manifest ----------

def test_backup_failure_keeps_main_files_and_stub_failure_rolls_the_manifest_back(tmp_path):
    put(tmp_path, files(["Alpha"]))
    before = {p.name: p.read_bytes() for p in tmp_path.glob(f"{BASE}.*")}
    real = os.replace

    fired = []

    def fail_on(suffix):
        def fake(a, b):
            if str(b).endswith(suffix):
                fired.append(suffix)
                raise OSError("SECRET disk")
            return real(a, b)
        return SimpleNamespace(replace=fake, getpid=os.getpid)
    outputs.os = fail_on("last_good.json")
    try:
        r = outputs.publish_stub(tmp_path, BASE, stub_files(), "2026-12-21")
    finally:
        outputs.os = os
    assert fired == ["last_good.json"]                                             # the intended fault really fired, on the backup
    assert r["stage"] == "backup" and not r["stub_written"] and {p.name: p.read_bytes() for p in tmp_path.glob(f"{BASE}.*") if "last_good" not in p.name} == before
    assert outputs.verify_pair(tmp_path, BASE) == "verified"                       # the untouched main pair still verifies
    for p in tmp_path.glob(f"{BASE}.last_good.*"):
        if not p.name.endswith(".tmp"):
            pass
    outputs.os = fail_on(f"{BASE}.manifest.json")
    try:
        r2 = outputs.publish_stub(tmp_path, BASE, stub_files(), "2026-12-22")
    finally:
        outputs.os = os
    assert f"{BASE}.manifest.json" in fired[1:]                                    # and the second fault fired on a manifest write
    assert r2["stage"] in ("backup", "stub") and not r2["stub_written"]
    assert "SECRET" not in outputs.failure_note("campaign list", BASE, "X", r2)
    assert json.loads((tmp_path / f"{BASE}.json").read_text())["produced"] is True          # valid main data still there
    assert outputs.verify_pair(tmp_path, BASE) == "verified"
