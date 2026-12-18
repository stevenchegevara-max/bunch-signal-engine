"""Layer 5: HubSpot.

For each signal that creates a task:
  1. find the company by regulator_id (custom property), create it if missing
  2. create a task for the owner with the reason and the source link

Safe by default: unless HUBSPOT_WRITE=true, nothing is written. The planned
calls are saved to out/hubspot_plan.json so you can review them first.

Use a free HubSpot developer TEST account for the prototype.
TO VERIFY ON FIRST LIVE RUN: the custom property 'regulator_id' exists on
companies, and the task-to-company association type ID below.
"""

from __future__ import annotations
import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import requests

from ..notify import timing
from ..settings import DATA, OUT, env

BASE = "https://api.hubapi.com"
NEUTRAL_PRIORITY = "MEDIUM"
TASK_TO_COMPANY = 192  # HubSpot-defined association type, to verify


def _h() -> dict:
    return {"Authorization": f"Bearer {env('HUBSPOT_TOKEN')}", "Content-Type": "application/json"}


def _find_company(regulator_id: str) -> str | None:
    body = {"filterGroups": [{"filters": [{"propertyName": "regulator_id", "operator": "EQ", "value": regulator_id}]}], "limit": 1}
    r = requests.post(f"{BASE}/crm/v3/objects/companies/search", headers=_h(), json=body, timeout=20)
    r.raise_for_status()
    res = r.json().get("results", [])
    return res[0]["id"] if res else None


def _create_company(props: dict) -> str:
    r = requests.post(f"{BASE}/crm/v3/objects/companies", headers=_h(), json={"properties": props}, timeout=20)
    r.raise_for_status()
    return r.json()["id"]


def _create_task(company_id: str, subject: str, body: str, priority: str) -> str:
    payload = {
        "properties": {
            "hs_task_subject": subject,
            "hs_task_body": body,
            "hs_task_priority": priority,
            "hs_task_status": "NOT_STARTED",
            "hs_timestamp": datetime.now(timezone.utc).isoformat(),
        },
        "associations": [{"to": {"id": company_id}, "types": [{"associationCategory": "HUBSPOT_DEFINED", "associationTypeId": TASK_TO_COMPANY}]}],
    }
    r = requests.post(f"{BASE}/crm/v3/objects/tasks", headers=_h(), json=payload, timeout=20)
    r.raise_for_status()
    return r.json()["id"]


def plan(items: list[dict]) -> list[dict]:
    """items: [{record, signal, owner}] -> planned operations."""
    ops = []
    for it in items:
        rec, s = it["record"], it["signal"]
        ops.append({
            # Every gate this task passed upstream. A live write refuses any op without passed == True.
            "gates": it.get("gates", {"passed": False}),
            # Same company, change and source link = same task. Used to avoid duplicate tasks on re-runs.
            "dedupe_key": hashlib.sha256("|".join([rec.canonical_id, s.type, s.detail, s.source_url]).encode()).hexdigest()[:24],
            "company": {
                "regulator_id": rec.canonical_id,
                "name": rec.get("name"),
                "country": rec.get("country"),
                "domain": rec.ids.get("domain", ""),
                # local review only, never sent: every claimed id with its status. Contested ids are assigned to no one.
                "id_claims": [{k: c[k] for k in ("key", "status", "source", "source_id")} for c in getattr(rec, "claims", [])],
            },
            "task": {
                "owner": it["owner"],
                "subject": f"[Signal] {s.firm_name}: {timing.label(s)}",
                "body": "\n".join([s.detail, f"{timing.why_label(s)}: {timing.why_text(s)}", *timing.lines(s), *timing.caution_lines(s), f"Source: {s.source_url}", f"{timing.CONFIDENCE_LABEL}: {s.confidence}"]),
                # One neutral value for every task. Confidence must not look like urgency, so it is NOT mapped to priority;
                # it is shown, labelled, in the body. MEDIUM is the value this code already used. Which values the HubSpot
                # account accepts is UNVERIFIED (TO VERIFY on the first test-account write).
                "priority": NEUTRAL_PRIORITY,
            },
            "timing": timing.as_dict(s),
        })
    return ops


class WriteError(RuntimeError):
    """A live write failed part way. The ledger already holds everything that did succeed."""


def _ledger_path(data_dir: Path) -> Path:
    return Path(data_dir) / "state" / "hubspot_pushed.json"


def _load_ledger(data_dir: Path) -> set:
    p = _ledger_path(data_dir)
    if not p.exists():
        return set()
    try:
        keys = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(keys, list) and all(isinstance(k, str) for k in keys):
            return set(keys)
    except (OSError, ValueError):
        pass
    raise WriteError(f"{p} is unreadable or has an unexpected shape; refusing to write (risk of duplicate tasks)")


def _save_ledger(data_dir: Path, keys: set) -> None:
    p = _ledger_path(data_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(sorted(keys)), encoding="utf-8")
    os.replace(tmp, p)


def push(ops: list[dict], out=None, data_dir=None, allow_write: bool = True) -> str:
    """Dry run unless ALL of: allow_write (live mode only), HUBSPOT_WRITE == "true", a token is set.
    Live writes are idempotent per task (ledger), and stop at the first error."""
    out = out or OUT
    data_dir = Path(data_dir) if data_dir else DATA
    out.mkdir(parents=True, exist_ok=True)
    (out / "hubspot_plan.json").write_text(json.dumps(ops, indent=2), encoding="utf-8")
    if not allow_write or env("HUBSPOT_WRITE") != "true" or not env("HUBSPOT_TOKEN"):
        return f"dry run: {len(ops)} tasks planned, see {out.name}/hubspot_plan.json"
    pushed = _load_ledger(data_dir)
    done = skipped = refused = 0
    for op in ops:
        if op.get("gates", {}).get("passed") is not True:
            refused += 1      # defence in depth: stale, unknown, ambiguous or badly dated data never becomes a task
            continue
        if op["dedupe_key"] in pushed:
            skipped += 1
            continue
        try:
            c = op["company"]
            cid = _find_company(c["regulator_id"]) or _create_company({
                "name": c["name"], "regulator_id": c["regulator_id"], "country": c["country"], "domain": c["domain"],
            })
            t = op["task"]
            _create_task(cid, t["subject"], t["body"] + f"\nOwner: {t['owner']}", t["priority"])
        except requests.RequestException as e:
            raise WriteError(f"stopped after {done} tasks written, {skipped} skipped, {refused} refused: {type(e).__name__}") from e
        pushed.add(op["dedupe_key"])
        _save_ledger(data_dir, pushed)  # after every task, so a crash never forgets a written one
        done += 1
    return f"written to HubSpot: {done} tasks, {skipped} already pushed earlier, {refused} refused by gates"


def check() -> str:
    if not env("HUBSPOT_TOKEN"):
        return "missing HUBSPOT_TOKEN in .env (dry run still works)"
    try:
        requests.get(f"{BASE}/crm/v3/objects/companies", headers=_h(), params={"limit": 1}, timeout=20).raise_for_status()
        return "ok" + ("" if env("HUBSPOT_WRITE").lower() == "true" else " (write is OFF, set HUBSPOT_WRITE=true to write)")
    except Exception as e:  # noqa: BLE001
        return f"error: {e}"
