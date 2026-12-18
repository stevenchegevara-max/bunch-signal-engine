"""Safe publishing of derived output files (campaign list, coverage report): never leave an older file looking current, never
silently lose the last valid one, never touch routing outputs.

TRADEOFFS (stated, not hidden):
  1. A failed run replaces the main files with a stub ("produced": false) so an older list is not used as today's. To avoid
     losing the last valid data, it is first copied to <base>.last_good.<ext>, unmistakably marked NOT CURRENT (JSON gets
     "current": false, "produced": false and a notice; CSV gets a NOT_CURRENT column; Markdown gets a banner). Only a file that
     parses and is not itself a stub, whose JSON/CSV pair agrees on its date, is copied. A second failed run therefore never
     replaces last_good with a stub, because the main file is by then a stub.
  2. If the backup cannot be written, the main files are NOT overwritten (we will not trade the last valid data for a stub): they stay
     as they were and the caller must say loudly that they are OUT OF DATE. If the backup works but the stub cannot be written, the
     same applies. Stale-but-intact is chosen over deleting or truncating, because this code never deletes.
  3. Two files cannot be swapped atomically, so a MANIFEST ("<base>.manifest.json": the SHA-256 of every file written) is written last as
     the commit marker. A pair is "verified" only if every file on disk still matches the manifest. That catches a process killed between
     the replaces, two overlapping writers, a CSV from one run next to a JSON from another with the SAME date, and empty lists. It does
     not make the swap atomic, does not stop two writers (there is no lock, because a lock file could be left behind forever and this code
     never deletes), and cannot tell a deliberately edited file from a genuine one. A pair with no manifest (written by an older version)
     is "legacy": it is kept only if its dates and content ids agree, and then marked pair_verified=false. A main pair that does not verify
     is never copied to last_good: it is kept as <base>.unverified.* (marked NOT CURRENT and pair_verified=false), so its data is not
     lost and is not mistaken for a verified last-good copy. There is one unverified slot; a later one replaces it.
     Temp file names include the process id and a counter, so two writers do not share a temp file. Leftover *.tmp files are harmless
     (never deleted by this code).
Messages carry exception TYPE names only, never text from the error."""

from __future__ import annotations
import csv
import hashlib
import io
import itertools
import json
import os
from pathlib import Path

_counter = itertools.count()

NOTICE = "NOT CURRENT: last valid copy, kept after a later run failed. Do not use it as today's output."


def _tmp(path: Path) -> Path:
    return path.with_name(f"{path.name}.{os.getpid()}.{next(_counter)}.tmp")


def _write(path: Path, text: str) -> None:
    with open(path, "w", encoding="utf-8", newline="") as f:      # no newline translation: the hashes are of exactly these bytes
        f.write(text)


def _atomic(path: Path, text: str) -> None:
    tmp = _tmp(path)
    _write(tmp, text)
    os.replace(tmp, path)


def _read_bytes(path: Path):
    """The file's bytes; None ONLY if it does not exist. Any other failure (permission, I/O) is raised, never treated as 'no file':
    an unreadable file might hold the only copy of valid data."""
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _sha(data) -> str:
    return hashlib.sha256(data if isinstance(data, bytes) else data.encode("utf-8")).hexdigest()


def is_good(path: Path) -> bool:
    """A previous output worth keeping: parses as a JSON object and is not a stub or a marked last-good copy."""
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(doc, dict) and doc.get("produced", True) is not False


def publish(out_dir: Path, base: str, files: dict) -> dict:
    """files: {ext: text}. Every temp file is complete before any target changes; the data files are replaced (JSON last of them) and
    the manifest last of all. Returns {"error": type name or "", "pair_consistent": bool}; on a failure part way, what was already
    replaced is restored from the bytes read beforehand."""
    names = sorted(files, key=lambda e: e == "json") + ["manifest.json"]
    manifest = json.dumps({"version": 1, "files": {ext: _sha(files[ext]) for ext in sorted(files)}}, indent=2, sort_keys=True)
    texts = {**files, "manifest.json": manifest}
    paths = {n: out_dir / f"{base}.{n}" for n in names}
    old = {}
    for n, p in paths.items():
        try:
            old[n] = _read_bytes(p)
        except Exception as e:  # noqa: BLE001
            # an existing target cannot be read, so it cannot be rolled back if a later write fails: write NOTHING
            return {"error": type(e).__name__, "pair_consistent": True}
    tmps, done = {}, []
    try:
        for n in names:
            tmps[n] = _tmp(paths[n])
            _write(tmps[n], texts[n])
        for n in names:
            os.replace(tmps[n], paths[n])
            done.append(n)
    except Exception as e:  # noqa: BLE001
        consistent = True
        for n in done:                                               # put back what was already replaced
            try:
                if old[n] is None:
                    consistent = False                               # a new file with no predecessor cannot be removed here
                else:
                    t = _tmp(paths[n])
                    with open(t, "wb") as f:
                        f.write(old[n])
                    os.replace(t, paths[n])
            except Exception:  # noqa: BLE001
                consistent = False
        return {"error": type(e).__name__, "pair_consistent": consistent}
    return {"error": "", "pair_consistent": True}


def _mark(ext: str, text: str, kept_on: str, verified: bool = True, notice: str = "") -> str:
    notice = notice or NOTICE
    if ext == "json":
        doc = json.loads(text)
        return json.dumps({**doc, "produced": False, "current": False, "last_good_copy": True, "status": notice,
                           "pair_verified": verified, "original_as_of": doc.get("as_of"), "kept_on": kept_on}, indent=2)
    if ext == "csv":
        rows = list(csv.reader(io.StringIO(text)))
        out = io.StringIO()
        w = csv.writer(out, lineterminator="\n", quoting=csv.QUOTE_ALL)
        for i, r in enumerate(rows):
            w.writerow(r + (["NOT_CURRENT"] if i == 0 else [notice]))
        return out.getvalue()
    return f"> {notice} (kept on {kept_on})\n\n{text}"


UNVERIFIED_NOTICE = ("NOT CURRENT and NOT VERIFIED: the JSON and CSV (or other files) of this output did not match each other when it was "
                     "set aside, so they may come from different runs. Kept only so the data is not lost.")


KNOWN_EXTS = ("json", "csv", "md")


def _read_snapshot(out_dir: Path, base: str, exts) -> dict:
    """Reads the manifest and every file ONCE into memory (all known extensions, so a file the manifest does not list is noticed).
    Everything that is verified and later copied comes from these bytes, so a writer that changes the files afterwards cannot make a
    mixed pair look verified (time-of-check to time-of-use). A file that exists but cannot be read RAISES: it is never 'absent'."""
    snap = {}
    for name in ["manifest.json", *sorted(set(exts) | set(KNOWN_EXTS))]:
        snap[name] = _read_bytes(out_dir / f"{base}.{name}")
    return snap


def _state(snap: dict, required=None) -> str:
    """"verified" (every file's bytes match the manifest), "mismatch", "legacy_ok" (no manifest; dates and content ids agree, cannot be
    proven), "legacy_mismatch" or "absent"."""
    if snap.get("manifest.json") is not None:
        try:
            files = json.loads(snap["manifest.json"].decode("utf-8"))["files"]
            listed = set(files)
            present = {e for e in KNOWN_EXTS if snap.get(e) is not None}
            # the manifest must list the JSON, list exactly the files that are there (no unlisted file, no missing one), match their
            # bytes, and, when the caller says which files make up this output, list exactly those
            ok = ("json" in listed and listed == present and (required is None or listed == set(required))
                  and all(_sha(snap[e]) == h for e, h in files.items()))
            return "verified" if ok else "mismatch"
        except Exception:  # noqa: BLE001
            return "mismatch"
    if snap.get("json") is None:
        return "absent"
    try:
        doc = json.loads(snap["json"].decode("utf-8"))
        if snap.get("csv") is None:
            return "legacy_ok"
        rows = list(csv.reader(io.StringIO(snap["csv"].decode("utf-8"))))
    except Exception:  # noqa: BLE001
        return "legacy_mismatch"
    if not rows or "list_as_of" not in rows[0]:
        return "legacy_ok"
    head = rows[0]
    ok = all(len(r) == len(head) and r[head.index("list_as_of")] == doc.get("as_of")
             and ("list_id" not in head or not doc.get("pair_id") or r[head.index("list_id")] == doc.get("pair_id")) for r in rows[1:])
    return "legacy_ok" if ok else "legacy_mismatch"


def verify_pair(out_dir: Path, base: str, exts=None) -> str:
    """exts: the files that make up this output, when known (then the manifest must list exactly those). An unreadable file is a mismatch."""
    try:
        return _state(_read_snapshot(out_dir, base, exts or ()), exts)
    except Exception:  # noqa: BLE001
        return "mismatch"


def _unchanged(out_dir: Path, base: str, snap: dict) -> bool:
    """True only if every file still holds exactly the bytes that were read and verified. Narrows, but cannot close, the window
    between this check and the write that follows."""
    for name, data in snap.items():
        try:
            now = _read_bytes(out_dir / f"{base}.{name}")
        except Exception:  # noqa: BLE001
            return False
        if now != data:
            return False
    return True


CONCURRENT = "ConcurrentWriteDetected"


def _publish_marked(out_dir: Path, snap: dict, dst_base: str, exts, kept_on: str, verified: bool, notice: str) -> dict:
    """Writes a marked copy of the ALREADY-READ bytes, then checks that what is on disk is a verified pair. If it is not (a second
    writer touched the same files), the previous copy is put back from memory and the failure is reported."""
    try:
        marked = {ext: _mark(ext, snap[ext].decode("utf-8"), kept_on, verified, notice) for ext in exts if snap.get(ext) is not None}
    except Exception as e:  # noqa: BLE001
        return {"error": type(e).__name__}
    req = set(marked)
    try:
        before = _read_snapshot(out_dir, dst_base, exts)
    except Exception as e:  # noqa: BLE001
        return {"error": type(e).__name__}                              # the existing copy cannot be read: do not write over it
    prev_state = _state(before, req) if before.get("json") is not None else "absent"
    b = publish(out_dir, dst_base, marked)
    if b["error"]:
        return {"error": b["error"]}
    try:
        after_state = _state(_read_snapshot(out_dir, dst_base, exts), req)
    except Exception:  # noqa: BLE001
        after_state = "mismatch"
    if after_state != "verified":
        if prev_state == "verified":                                   # undo: put the earlier verified copy back from memory
            try:
                publish(out_dir, dst_base, {e: before[e].decode("utf-8") for e in KNOWN_EXTS if before.get(e) is not None})
            except Exception:  # noqa: BLE001
                pass
        return {"error": CONCURRENT}
    return {"error": ""}


def publish_stub(out_dir: Path, base: str, stubs: dict, kept_on: str, pair_trusted: bool = True) -> dict:
    """Keeps the last valid files (marked non-current), then replaces the main ones with stubs. Everything is read once and the bytes
    that are verified are the bytes that are copied. If the main files change between the read and a write, nothing is overwritten.
    Returns {"stub_written", "kept_last_good", "kept_unverified", "legacy", "error", "stage"}."""
    r = {"stub_written": False, "kept_last_good": False, "kept_unverified": False, "legacy": False, "error": "", "stage": ""}
    exts = list(stubs)
    try:
        snap = _read_snapshot(out_dir, base, exts)
    except Exception as e:  # noqa: BLE001
        r.update(error=type(e).__name__, stage="backup")             # the main files cannot be read: they may hold the only valid copy, so touch nothing
        return r
    try:
        good = snap.get("json") is not None and json.loads(snap["json"].decode("utf-8")).get("produced", True) is not False
    except Exception:  # noqa: BLE001
        good = False
    if good:
        state = _state(snap, exts) if pair_trusted else "mismatch"
        if not _unchanged(out_dir, base, snap):
            r.update(error=CONCURRENT, stage="backup")                # another writer got in after the read: touch nothing
            return r
        if state in ("verified", "legacy_ok"):
            r["legacy"] = state == "legacy_ok"
            b = _publish_marked(out_dir, snap, f"{base}.last_good", exts, kept_on, state == "verified", NOTICE)
            key = "kept_last_good"
        else:                                                         # a mismatched pair is never last-good: set it aside, marked
            b = _publish_marked(out_dir, snap, f"{base}.unverified", exts, kept_on, False, UNVERIFIED_NOTICE)
            key = "kept_unverified"
        if b["error"]:
            r.update(error=b["error"], stage="backup")                # keep the main files as they are: no stub over unsaved data
            return r
        r[key] = True
        if not _unchanged(out_dir, base, snap):                       # changed while we were backing up: do not overwrite the newer files
            r.update(error=CONCURRENT, stage="stub")
            return r
    stubs = dict(stubs)
    if "json" in stubs:                  # a reader of the stub alone can tell the three cases apart (no error text is ever included)
        try:
            d = json.loads(stubs["json"])
            d["previous_outputs"] = ("kept_as_last_good" if r["kept_last_good"] else
                                     "set_aside_unverified_because_files_did_not_match" if r["kept_unverified"] else "none_kept")
            stubs["json"] = json.dumps(d, indent=2)
        except ValueError:
            pass
    s = publish(out_dir, base, stubs)
    r.update(stub_written=not s["error"], error=s["error"], stage="stub" if s["error"] else "")
    try:
        final = _state(_read_snapshot(out_dir, base, exts), exts) if r["stub_written"] else "n/a"
    except Exception:  # noqa: BLE001
        final = "mismatch"
    if r["stub_written"] and final != "verified":
        r.update(stub_written=False, error=CONCURRENT, stage="stub")  # someone else wrote while we did: we do not claim our stub is what is there
    return r


def failure_note(label: str, base: str, reason: str, r: dict) -> str:
    if r["stub_written"]:
        kept = ""
        if r["kept_last_good"]:
            kept = f"; the previous valid one is kept, marked NOT CURRENT, as {base}.last_good.*" + (" (an older file pair that could not be verified)" if r["legacy"] else "")
        elif r["kept_unverified"]:
            kept = (f"; the previous files did not match each other, so they were NOT treated as last-good and were set aside, marked NOT CURRENT "
                    f"and NOT VERIFIED, as {base}.unverified.*")
        return f"{label} not produced ({reason}); the {base}.* files now say so{kept}. Nothing else was affected."
    if r["error"] == CONCURRENT:
        return (f"{label} not produced ({reason}); another writer changed the {base}.* files while this run was handling them, so nothing was "
                "overwritten or claimed. Check which copy is current before using any of them. Nothing else was affected.")
    where = "the backup of the last valid copy" if r["stage"] == "backup" else "the stub"
    return (f"{label} not produced ({reason}) and {where} could not be written ({r['error'] or 'unknown'}): the existing {base}.* files "
            "were left untouched and are OUT OF DATE; do not use them. Nothing else was affected.")
