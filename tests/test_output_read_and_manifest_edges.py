"""Two edge cases in engine/notify/outputs.py, confirmed by reproduction and then fixed fail-closed:
 (1) an existing target that cannot be READ must never be treated as "no predecessor" (and so overwritten, with its bytes lost);
 (2) a manifest that is well-formed but omits a file (or lists a different set) must never make a pair "verified" or promotable.
Disposable temp folders, SYNTHETIC data. Faults are injected by patching pathlib.Path.read_bytes for chosen file names only."""
from __future__ import annotations
import hashlib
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
from engine.notify import lists, outputs  # noqa: E402

BASE = "campaign_list"


def mk(names, as_of="2026-12-14"):
    d = {"produced": True, "as_of": as_of, "eligible": [{c: "x" for c in lists.COLUMNS} | {"name": n, "sources": ["s"], "origins": ["live"]} for n in names],
         "held_back": []}
    d["pair_id"] = hashlib.sha256(json.dumps(d, sort_keys=True).encode()).hexdigest()[:16]
    return {"json": json.dumps(d, indent=2), "csv": lists.to_csv(d)}


def stub():
    j, c = lists.stub(date(2026, 12, 21), "not produced (X)")
    return {"json": j, "csv": c}


def grab(d, prefix=BASE):
    return {p.name: p.read_bytes() for p in sorted(d.glob(f"{prefix}.*")) if not p.name.endswith(".tmp")}


def unreadable(monkeypatch, *names, error=PermissionError):
    """read_bytes raises for these file names only. Returns a counter of how often it fired."""
    real, fired = Path.read_bytes, {"n": 0}

    def fake(self):
        if self.name in names:
            fired["n"] += 1
            raise error("SECRET-READ-ERROR")
        return real(self)
    monkeypatch.setattr(Path, "read_bytes", fake)
    return fired


def sha(b):
    return hashlib.sha256(b if isinstance(b, bytes) else b.encode()).hexdigest()


# ---------- (1) unreadable existing targets ----------

def test_a_read_failure_on_an_existing_target_writes_nothing_even_if_a_later_replace_would_have_failed(tmp_path, monkeypatch):
    assert outputs.publish(tmp_path, BASE, mk(["Old"]))["error"] == ""
    before = grab(tmp_path)
    fired = unreadable(monkeypatch, f"{BASE}.csv")
    real = os.replace
    replaced = []

    def rep(a, b):
        replaced.append(Path(b).name)
        if str(b).endswith(f"{BASE}.json"):
            raise OSError("SECRET-DISK")                 # the later failure from the suspicion: it must never be reached
        return real(a, b)
    monkeypatch.setattr(outputs, "os", SimpleNamespace(replace=rep, getpid=os.getpid))
    r = outputs.publish(tmp_path, BASE, mk(["New"]))
    monkeypatch.undo()
    assert fired["n"] >= 1 and r["error"] == "PermissionError" and r["pair_consistent"] is True
    assert replaced == []                                # not a single replace was attempted
    assert grab(tmp_path) == before                      # old bytes of EVERY file preserved
    assert outputs.verify_pair(tmp_path, BASE) == "verified" and "SECRET" not in json.dumps(r)


@pytest.mark.parametrize("name", [f"{BASE}.json", f"{BASE}.csv", f"{BASE}.manifest.json"])
def test_any_unreadable_existing_file_aborts_the_publish_untouched(tmp_path, monkeypatch, name):
    outputs.publish(tmp_path, BASE, mk(["Old"]))
    before = grab(tmp_path)
    fired = unreadable(monkeypatch, name, error=OSError)
    r = outputs.publish(tmp_path, BASE, mk(["New"]))
    monkeypatch.undo()
    assert fired["n"] >= 1 and r["error"] == "OSError" and grab(tmp_path) == before


def test_a_missing_file_is_still_just_no_predecessor_so_a_first_publish_works(tmp_path):
    assert outputs.publish(tmp_path, BASE, mk(["First"]))["error"] == ""
    assert outputs.verify_pair(tmp_path, BASE) == "verified"


def test_an_unreadable_main_is_not_treated_as_absent_by_the_failure_path_and_is_never_overwritten(tmp_path, monkeypatch):
    outputs.publish(tmp_path, BASE, mk(["Keep"]))
    before = grab(tmp_path)
    fired = unreadable(monkeypatch, f"{BASE}.json")
    r = outputs.publish_stub(tmp_path, BASE, stub(), "2026-12-21")
    monkeypatch.undo()
    assert fired["n"] >= 1 and r["error"] == "PermissionError" and r["stage"] == "backup" and not r["stub_written"]
    assert grab(tmp_path) == before and not list(tmp_path.glob(f"{BASE}.last_good.*"))
    note = outputs.failure_note("campaign list", BASE, "X", r)
    assert "OUT OF DATE" in note and "SECRET" not in note


def test_an_unreadable_csv_of_the_main_pair_is_also_fail_closed(tmp_path, monkeypatch):
    outputs.publish(tmp_path, BASE, mk(["Keep"]))
    before = grab(tmp_path)
    unreadable(monkeypatch, f"{BASE}.csv")
    r = outputs.publish_stub(tmp_path, BASE, stub(), "2026-12-21")
    monkeypatch.undo()
    assert not r["stub_written"] and grab(tmp_path) == before


def test_an_unreadable_existing_last_good_is_not_overwritten_by_a_new_backup(tmp_path, monkeypatch):
    outputs.publish(tmp_path, BASE, mk(["Old"]))
    outputs.publish_stub(tmp_path, BASE, stub(), "2026-12-20")
    outputs.publish(tmp_path, BASE, mk(["New"]))
    lg, main = grab(tmp_path, f"{BASE}.last_good"), {k: v for k, v in grab(tmp_path).items() if "last_good" not in k}
    unreadable(monkeypatch, f"{BASE}.last_good.csv")
    r = outputs.publish_stub(tmp_path, BASE, stub(), "2026-12-21")
    monkeypatch.undo()
    assert r["stage"] == "backup" and not r["stub_written"]
    assert grab(tmp_path, f"{BASE}.last_good") == lg and {k: v for k, v in grab(tmp_path).items() if "last_good" not in k} == main


def test_pipeline_with_an_unreadable_main_output_keeps_it_says_out_of_date_and_leaves_routing_alone(tmp_path, monkeypatch, capsys):
    d, o, ob = tmp_path / "d", tmp_path / "o", tmp_path / "ob"
    store.save_snapshot("fca_register", [Firm(source="fca_register", id_type="fca_frn", source_id="1", name="Synthetic 1 Ltd", country="GB", seen_on="2026-12-01", origin="live")],
                        on="2026-12-07", root=d)
    store.save_snapshot("fca_register", [Firm(source="fca_register", id_type="fca_frn", source_id=str(i), name=f"Synthetic {i} Ltd", country="GB", seen_on="2026-12-01", origin="live") for i in (1, 2)],
                        on="2026-12-14", root=d)
    A = date(2026, 12, 21)
    assert run.pipeline([], [], [], as_of=date(2026, 12, 14), mode="live", data_dir=d, out_dir=o) == 0
    assert run.pipeline([], [], [], as_of=A, mode="live", data_dir=d, out_dir=ob) == 0
    ref = {n: (ob / n).read_text() for n in ("signals.json", "hubspot_plan.json", "id_claims.json")}
    before = grab(o)
    unreadable(monkeypatch, f"{BASE}.json")
    capsys.readouterr()
    assert run.pipeline([], [], [], as_of=A, mode="live", data_dir=d, out_dir=o) == 0
    monkeypatch.undo()
    out = capsys.readouterr().out
    assert grab(o) == before                                               # the valid list was neither overwritten nor stubbed
    assert {n: (o / n).read_text() for n in ref} == ref
    reasons = [r["reason"] for r in json.loads((o / "review_queue.json").read_text())]
    n = [r for r in reasons if r.startswith("campaign list not produced")]
    assert n and "OUT OF DATE" in n[0] and "SECRET" not in n[0] and "OUT OF DATE" in out and "SECRET" not in out


# ---------- (2) manifests that omit or add files ----------

def manifest(d, files):
    (d / f"{BASE}.manifest.json").write_text(json.dumps({"version": 1, "files": files}), encoding="utf-8")


def fresh(tmp_path, names=("A",)):
    outputs.publish(tmp_path, BASE, mk(list(names)))
    return {e: (tmp_path / f"{BASE}.{e}").read_bytes() for e in ("json", "csv")}


def test_a_manifest_omitting_the_csv_cannot_verify_a_pair_with_a_garbage_csv(tmp_path):
    b = fresh(tmp_path)
    manifest(tmp_path, {"json": sha(b["json"])})
    (tmp_path / f"{BASE}.csv").write_text("GARBAGE FROM ANOTHER RUN", encoding="utf-8")
    assert outputs.verify_pair(tmp_path, BASE) == "mismatch"
    assert outputs.verify_pair(tmp_path, BASE, ("json", "csv")) == "mismatch"
    r = outputs.publish_stub(tmp_path, BASE, stub(), "2026-12-21")
    assert r["kept_unverified"] and not r["kept_last_good"] and not (tmp_path / f"{BASE}.last_good.json").exists()
    assert json.loads((tmp_path / f"{BASE}.unverified.json").read_text())["pair_verified"] is False


def test_a_manifest_omitting_the_json_cannot_verify(tmp_path):
    b = fresh(tmp_path)
    manifest(tmp_path, {"csv": sha(b["csv"])})
    assert outputs.verify_pair(tmp_path, BASE) == "mismatch"
    r = outputs.publish_stub(tmp_path, BASE, stub(), "2026-12-21")
    assert not r["kept_last_good"]


def test_a_manifest_that_lists_a_file_that_is_not_there_or_one_that_is_extra_cannot_verify(tmp_path):
    b = fresh(tmp_path)
    manifest(tmp_path, {"json": sha(b["json"]), "csv": sha(b["csv"]), "md": sha("x")})      # lists an md that does not exist
    assert outputs.verify_pair(tmp_path, BASE) == "mismatch"
    manifest(tmp_path, {"json": sha(b["json"]), "csv": sha(b["csv"])})
    assert outputs.verify_pair(tmp_path, BASE) == "verified"
    (tmp_path / f"{BASE}.md").write_text("an unlisted file that sits next to the pair", encoding="utf-8")
    assert outputs.verify_pair(tmp_path, BASE) == "mismatch"                                  # present but not in the manifest


def test_the_caller_can_require_the_exact_file_set(tmp_path):
    fresh(tmp_path)
    assert outputs.verify_pair(tmp_path, BASE, ("json", "csv")) == "verified"
    assert outputs.verify_pair(tmp_path, BASE, ("json",)) == "mismatch"                      # the manifest lists more than was asked for
    assert outputs.verify_pair(tmp_path, BASE, ("json", "csv", "md")) == "mismatch"


@pytest.mark.parametrize("m", ['{"files": {}}', '{"files": []}', '{"files": null}', '{}', '[]', '"x"', '{"files": {"json": 5}}',
                               '{"files": {"json": ["a"]}}', '{"files": {"json": ""}}', "{bad", ""])
def test_malformed_or_empty_manifests_never_verify(tmp_path, m):
    fresh(tmp_path)
    (tmp_path / f"{BASE}.manifest.json").write_text(m, encoding="utf-8")
    assert outputs.verify_pair(tmp_path, BASE) == "mismatch"
    assert outputs.publish_stub(tmp_path, BASE, stub(), "2026-12-21")["kept_last_good"] is False


@pytest.mark.parametrize("missing", ["json", "csv"])
def test_a_listed_file_that_is_missing_cannot_verify_or_be_promoted(tmp_path, missing):
    fresh(tmp_path)
    p = tmp_path / f"{BASE}.{missing}"
    keep = p.read_bytes()
    p.rename(tmp_path / f"{BASE}.{missing}.moved")                           # moved aside, not deleted
    assert outputs.verify_pair(tmp_path, BASE) == "mismatch"
    r = outputs.publish_stub(tmp_path, BASE, stub(), "2026-12-21")
    assert not r["kept_last_good"] and (tmp_path / f"{BASE}.{missing}.moved").read_bytes() == keep


def test_a_candidate_backup_whose_manifest_omits_a_file_is_reported_and_the_old_last_good_is_restored(tmp_path, monkeypatch):
    outputs.publish(tmp_path, BASE, mk(["Old"]))
    outputs.publish_stub(tmp_path, BASE, stub(), "2026-12-20")
    outputs.publish(tmp_path, BASE, mk(["New"]))
    l0 = grab(tmp_path, f"{BASE}.last_good")
    real = outputs.publish

    def sabotaged(out_dir, base, files):
        res = real(out_dir, base, files)
        if base.endswith("last_good") and files.get("json", "").count('"NOT CURRENT') and "New" in files["json"]:
            m = json.loads((out_dir / f"{base}.manifest.json").read_text())
            m["files"].pop("csv")                                            # the candidate's own manifest omits its CSV
            (out_dir / f"{base}.manifest.json").write_text(json.dumps(m), encoding="utf-8")
        return res
    monkeypatch.setattr(outputs, "publish", sabotaged)
    r = outputs.publish_stub(tmp_path, BASE, stub(), "2026-12-21")
    monkeypatch.undo()
    assert r["error"] == outputs.CONCURRENT and not r["stub_written"] and not r["kept_last_good"]
    assert grab(tmp_path, f"{BASE}.last_good") == l0                         # the earlier verified last-good was put back
    assert json.loads((tmp_path / f"{BASE}.json").read_text())["eligible"][0]["name"] == "New"     # main untouched
