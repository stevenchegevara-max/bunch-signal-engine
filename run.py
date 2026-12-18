"""bunch signal engine: one command per run.

  python run.py --check   check keys and sources
  python run.py --demo    full run on example data (no keys needed)
  python run.py --live    fetch real public data, then run

Flow: registers -> signals -> trust layer -> enrich -> HubSpot -> seller briefs.
"""

from __future__ import annotations
import argparse
import json
import sys
import tempfile
from pathlib import Path
from datetime import date

from engine import alerts, store
from engine.crm import hubspot
from engine.enrich import funds, people
from engine.model import ALLOWED_ORIGINS, EXPORT, FIXTURE, LIVE, Firm
from engine.notify import brief, lists, outputs, timing
from engine.settings import DATA, FIXTURES, OUT, ROOT, RULES, owner_for
from engine.signals import diff
from engine.sources import cssf, companies_house, fca, jobs
from engine.sources.errors import FetchRejected
from engine.trust import coverage, freshness, health, match


# The demo pretends to run on the day of the newest fixture snapshot, so it never goes stale.
DEMO_AS_OF = date(2026, 12, 14)
# Demo outputs go here, never into out/ (live outputs). Demo snapshots live in a fresh temp dir.
DEMO_OUT = ROOT / "out_demo"
DEMO_MARKER = ".demo_output"


def line(t=""):
    print(t, flush=True)


PROVIDERS = {"fca": ("FCA register", fca.check), "companies_house": ("Companies House", companies_house.check),
             "cssf": ("CSSF export", cssf.check), "hubspot": ("HubSpot", hubspot.check)}


def check(only: str | None = None) -> int:
    """Read-only. Validates providers one at a time (--only NAME) or all. Never writes anywhere,
    whatever HUBSPOT_WRITE says: production writes stay off during validation."""
    if only is not None and only not in PROVIDERS:
        line(f"unknown provider {only!r}; choose one of: {', '.join(PROVIDERS)}")
        return 2
    line("Checking sources (read-only)")
    for key, (name, fn) in PROVIDERS.items():
        if only in (None, key):
            line(f"  {name:<16} {fn()}")
    return 0


def _inside(path: Path, parent: Path) -> bool:
    try:
        Path(path).resolve().relative_to(Path(parent).resolve())
        return True
    except ValueError:
        return False


def assert_demo_isolated(data_dir: Path, out_dir: Path) -> None:
    """The demo must never touch live state. Refuse before writing anything."""
    if _inside(data_dir, DATA) or _inside(DATA, data_dir) or _inside(out_dir, OUT) or _inside(OUT, out_dir):
        raise RuntimeError("demo paths overlap live data or live output; refusing to run")
    out = Path(out_dir)
    if out.exists() and any(out.iterdir()) and not (out / DEMO_MARKER).exists():
        raise RuntimeError(f"{out} exists and is not a demo output folder; refusing to write into it")


def load_demo(data_dir: Path):
    """Writes example snapshots into data_dir (a fresh, empty, isolated folder). Nothing is deleted."""
    data_dir = Path(data_dir)
    if (data_dir / "snapshots").exists():
        raise RuntimeError("demo data folder is not empty; refusing to reuse it")
    for src, (w1, w2) in {"fca_register": ("fca_week1.json", "fca_week2.json"),
                          "cssf_register": ("cssf_week1.json", "cssf_week2.json")}.items():
        for name, day in [(w1, "2026-12-07"), (w2, "2026-12-14")]:
            firms = [Firm.from_dict({**d, "origin": FIXTURE}) for d in json.loads((FIXTURES / name).read_text())]
            store.save_snapshot(src, firms, on=day, root=data_dir)
    ch = [Firm.from_dict({**d, "origin": FIXTURE}) for d in json.loads((FIXTURES / "companies_house.json").read_text())]
    job_list = json.loads((FIXTURES / "jobs.json").read_text())
    crm = json.loads((FIXTURES / "crm_export.json").read_text())
    return ch, job_list, crm


def _safe(label: str, source: str, data_dir: Path, fn, firms=None):
    """Runs one source step. Any failure means 'no data from this source', never a partial result.
    What was rejected, and why, is kept in data/quarantine/ for review (type and our own messages only, no URLs)."""
    try:
        return fn()
    except Exception as e:  # noqa: BLE001
        ours = isinstance(e, (FetchRejected, store.SnapshotRejected, store.SnapshotRegression))
        details = dict(getattr(e, "details", {}) or {})
        if isinstance(e, store.SnapshotRejected):
            details["problems"] = e.problems
        try:
            path = store.quarantine(data_dir, source, str(e) if ours else "unexpected error (type only)", type(e).__name__,
                                    date.today(), getattr(e, "partial", None) or firms, details)
            kept = f"rejected data kept in {path.relative_to(path.parents[2])}"
        except OSError:
            kept = "could not keep the rejected data"
        line(f"  {label}: skipped, nothing saved ({type(e).__name__}); {kept}")
        return None


def fetch_live(data_dir: Path | None = None):
    """Returns (ch, jobs, crm, fresh, notes). fresh = registers fetched completely in this run; empty means failed.
    notes = things a source could not confirm (for example a possibly truncated list). They go to the review queue."""
    data_dir = data_dir or DATA
    ch, job_list, crm, notes = [], [], [], []
    fresh: set = set()
    fca_ok, fca_msg = fca.check_status()
    if fca_ok is True:
        firms = _safe("FCA register", "fca_register", data_dir, fca.fetch)
        notes += [{"source": "fca_register", "note": n} for n in getattr(firms, "notes", [])]
        if firms:
            if _safe("FCA register", "fca_register", data_dir, lambda: store.save_snapshot("fca_register", firms, root=data_dir, meta=getattr(firms, "meta", None)), firms):
                fresh.add("fca")
                line(f"  FCA register: {len(firms)} firms, snapshot saved")
        elif firms is not None:  # an empty result is a failed fetch, not an empty register
            line("  FCA register: returned no firms, snapshot NOT saved (add FRNs to config/watchlist.yaml?)")
    else:
        line(f"  FCA register: skipped ({fca_msg})")
    c = _safe("CSSF", "cssf_register", data_dir, cssf.fetch)
    if c and _safe("CSSF", "cssf_register", data_dir, lambda: store.save_snapshot("cssf_register", c, root=data_dir), c):
        fresh.add("cssf")
        line(f"  CSSF: {len(c)} entities, snapshot saved")
    ch_ok, ch_msg = companies_house.check_status()
    if ch_ok is True:
        got = _safe("Companies House", "companies_house", data_dir, companies_house.fetch)
        if got is not None:
            ch = got
            notes += [{"source": "companies_house", "note": n} for n in getattr(got, "notes", [])]
            fresh.add("companies_house")
            line(f"  Companies House: {len(ch)} new fund-like entities")
    else:
        line(f"  Companies House: skipped ({ch_msg})")
    job_list = _safe("Job boards", "jobs", data_dir, jobs.fetch) or []
    line(f"  Job boards: {len(job_list)} matching ads")
    crm_path = data_dir / "crm_export.json"
    if crm_path.exists():
        crm = json.loads(crm_path.read_text())
    for n in notes:
        line(f"  note ({n['source']}): {n['note']}")
    return ch, job_list, crm, fresh, notes


def pipeline(ch: list[Firm], job_list: list[dict], crm: list[dict], as_of: date | None = None,
             mode: str = "live", data_dir: Path | None = None, out_dir: Path | None = None,
             fresh: set | None = None, notes: list | None = None) -> int:
    """fresh: registers fetched in THIS run ("fca", "cssf"). None means all. A register that was not
    fetched today keeps its old snapshot for matching, but is never diffed, so old news is not re-sent."""
    as_of = as_of or date.today()
    data_dir = Path(data_dir) if data_dir else DATA
    out_dir = Path(out_dir) if out_dir else OUT
    stale_days = int(RULES.get("stale_after_days", 90))
    stale_ok = bool(RULES.get("stale_records_create_tasks", False))
    # Prepare the health report before ANY write or HubSpot call: a CRM export it cannot analyse fails the whole run here.
    # Falsy input (None, [], {}, "", 0) is skipped exactly as before. This is not semantic validation of the data.
    health_pre = health.prepare(crm, as_of) if crm else None
    out_dir.mkdir(parents=True, exist_ok=True)

    # 1. Registers: last two snapshots per register
    origins = ALLOWED_ORIGINS[mode]     # demo reads only fixtures, live never reads fixtures or origin-less files
    for src in ("fca_register", "cssf_register"):
        skipped = store.ignored_snapshots(src, data_dir, origins)
        if skipped:
            line(f"   {src}: {len(skipped)} snapshot(s) not from a {mode} source were left alone and not used")
    fca_prev, fca_now = store.latest_two("fca_register", data_dir, origins)
    fca_prev_meta, fca_now_meta = store.latest_two_meta("fca_register", data_dir, origins)   # None = settings not recorded
    lu_prev, lu_now = store.latest_two("cssf_register", data_dir, origins)
    wrong_origin = [f for f in ch if f.origin not in origins]
    ch = [f for f in ch if f.origin in origins]
    if fresh is not None:
        if "fca" not in fresh:
            fca_prev = []
        if "cssf" not in fresh:
            lu_prev = []
    # duplicates are judged inside each snapshot; the same key differing BETWEEN snapshots is a normal change
    ambiguous = set().union(*(diff.conflicting_duplicates(x) for x in (fca_prev, fca_now, lu_prev, lu_now)))
    line(f"1. Registers      FCA {len(fca_now)} firms, CSSF {len(lu_now)} entities")

    # 2. Trust layer first, so every signal lands on one clean record
    res = match.build(fca_now + lu_now + ch)
    line(f"2. Trust layer    {len(res.records)} records, {len(res.review)} possible duplicates sent to review (not merged)")

    # 3. Signals
    domains = {d: res.records[cid] for k, cid in res.index.items() if k.startswith("domain:") for d in [k.split(":", 1)[1]]}
    firms_by_board = {}
    for f in fca_now + lu_now:
        if f.website:
            firms_by_board[match.domain_of(f.website).split(".")[0]] = f
    seen_fca = store.keys_before_latest("fca_register", data_dir, origins)
    seen_lu = store.keys_before_latest("cssf_register", data_dir, origins)
    fca_fresh = fresh is None or "fca" in fresh
    fca_history = store.last_observations("fca_register", data_dir, origins) if fca_fresh else {}   # reference only, never current
    sigs = (diff.compare(fca_prev, fca_now, seen_fca, ambiguous, fca_prev_meta, fca_now_meta, fca_history) + diff.compare(lu_prev, lu_now, seen_lu, ambiguous)
            + diff.new_entities(ch) + diff.job_signals(job_list, firms_by_board))
    for s in sigs:
        s.detected_on = as_of.isoformat()
    line(f"3. Signals        {len(sigs)} found")

    # 4. Route: task for a seller, or review queue
    items, review = [], list(res.review)
    review += [{"reason": f"source could not confirm completeness: {n['note']}", "source": n["source"]} for n in (notes or [])]
    kinds = diff.absence_kinds(fca_prev, fca_now, fca_prev_meta, fca_now_meta)
    reasons = {"dropout": "search-discovered firm not returned this run: absence from a search is not evidence of removal, no signal",
               "unwatched": "no longer watched (its FRN or every search term that found it was removed from the watch settings): not a removal, no signal",
               "scope_unknown": "direct lookup missing and the previous watch settings are not recorded: cannot tell removal from un-watching; flagged"}
    for src, prev, now in (("fca_register", fca_prev, fca_now), ("cssf_register", lu_prev, lu_now)):
        for f in prev:
            if src == "fca_register" and kinds.get(f.key):
                review.append({"reason": reasons[kinds[f.key]], "source": src,
                               "firm": {"key": f.key, "name": f.name, "last_seen": f.seen_on, "discovered_via": f.discovered_via}})
            elif src != "fca_register" and f in diff.unconfirmed_absences(prev, now):
                review.append({"reason": reasons["dropout"], "source": src,
                               "firm": {"key": f.key, "name": f.name, "last_seen": f.seen_on, "discovered_via": f.discovered_via}})
    carried_reasons = {
        "search_miss": "repeated search miss: kept as a last-seen reference only. It is NOT current and NOT fresh, is not matched or routed, and creates no signal or task. Absence from a search is not evidence of removal.",
        "unwatched": "no longer watched (its FRN or every search term that found it was removed from the watch settings): a deliberate change, not a search miss and not a removal. Last-seen reference only, no signal.",
        "scope_unknown": "not returned, and the watch settings for its last observation or for this run are not recorded, so a search miss cannot be told apart from a deliberate watch change. Last-seen reference only, flagged, no signal."}
    for c in diff.search_miss_references(fca_prev, fca_now, fca_history, fca_now_meta):
        f = c["firm"]
        seen = freshness.parse_observed(f.seen_on, as_of)
        review.append({"reason": carried_reasons[c["kind"]], "source": "fca_register", "kind": c["kind"],
                       "firm": {"key": f.key, "name": f.name, "status": f.status, "permissions": f.permissions, "origin": f.origin,
                                "discovered_via": f.discovered_via, "last_seen": f.seen_on, "last_seen_snapshot": c["snapshot_date"],
                                "days_since_last_seen": (as_of - seen).days if seen else None},
                       "current": False, "fresh": False})
    review += [{"reason": f"origin {f.origin or 'unknown'} not allowed in a {mode} run: record kept for review, not used", "record": f.to_dict()} for f in wrong_origin]
    review += [{"reason": "conflicting duplicate rows for the same ID: no signals for it this run", "key": k} for k in sorted(ambiguous)]
    for s in sigs:
        cid = match.resolve(res, s.firm_key)
        rec = res.records.get(cid)
        if not (s.creates_task and rec):
            review.append({"reason": "signal not routed to a seller", "signal": s.to_dict()})
            continue
        status, why = freshness.assess(rec.observations, as_of, stale_days)
        if not freshness.may_create_task(status, stale_ok):
            review.append({"reason": f"freshness {status}: no seller task ({why})", "signal": s.to_dict()})
            continue
        ev_status, ev_why = freshness.assess_event(s.event_date, as_of, RULES.get("event_max_age_days"))
        if not freshness.event_allows_task(ev_status):
            review.append({"reason": f"event date {ev_status}: no seller task ({ev_why})", "signal": s.to_dict()})
            continue
        if s.caveat:
            review.append({"reason": f"task created with a caution: {s.caveat}", "signal": s.to_dict()})
        gates = {"passed": True, "freshness": status, "freshness_reason": why, "event": ev_status, "event_reason": ev_why}
        owner = owner_for(rec.get("country"))
        fd, ppl = funds.enrich(rec), people.find_contacts(rec)
        items.append({"record": rec, "signal": s, "owner": owner, "gates": gates, "text": brief.notification(rec, s, owner, fd, ppl)})
    line(f"4. Routing        {len(items)} seller tasks, {len(review)} items in the review queue")

    # 5. HubSpot (dry run unless HUBSPOT_WRITE=true)
    hubspot_result = hubspot.push(hubspot.plan(items), out_dir, data_dir, allow_write=(mode == "live"))
    line(f"5. HubSpot        {hubspot_result}")

    # 6. Seller briefs + health report + logs
    paths = brief.write(items, out_dir, as_of)
    line(f"6. Seller briefs  {', '.join(paths) or 'none'}")
    if crm:
        h, health_md = health_pre   # prepared before any side effect, not recomputed
        (out_dir / "health_report.md").write_text(health_md, encoding="utf-8")
        cov_err, cov_files, cov_pub = "", None, {"pair_consistent": True}
        try:   # a report problem must never fail the run after routing and HubSpot planning, or hide what was done
            cov = coverage.report(fca_now + lu_now, crm, as_of, origins=origins,   # exact regulator ID only; watched, not a register total
                                  notes=([] if fca_fresh else ["FCA register was not fetched in this run: counts use its last saved snapshot"]))
            cov_files = {"json": json.dumps(cov, indent=2), "md": coverage.to_markdown(cov)}
            cov_pub = outputs.publish(out_dir, "coverage_report", cov_files)
            cov_err = cov_pub["error"]
        except Exception as e:  # noqa: BLE001  (type only)
            cov_err = type(e).__name__
        if cov_err:
            stub = {"json": json.dumps({"produced": False, "as_of": as_of.isoformat(), "reason": f"not produced ({cov_err})"}, indent=2),
                    "md": "# Coverage and market counts\n\nNot produced in this run.\n"}
            r = outputs.publish_stub(out_dir, "coverage_report", stub, as_of.isoformat(), cov_pub["pair_consistent"])
            note = outputs.failure_note("coverage report", "coverage_report", cov_err, r)
            review.append({"reason": note})
            line(f"  {note}")
        line(f"7. Data health    duplicates {h['duplicate_rate_pct']}%, stale {h['stale']['pct']}%, see {out_dir.name}/health_report.md")
    # campaign list: a problem here never fails the run or touches routing. A failed run replaces the main files with a stub
    # and keeps the last valid list as campaign_list.last_good.* (see engine/notify/outputs.py for the tradeoff).
    list_err, list_pub = "", {"pair_consistent": True}
    try:
        camp = lists.build(res.records, res.unassigned, as_of, stale_days, origins=origins, review=res.review, mode=mode,
                           notes=([] if fca_fresh else ["FCA register was not fetched in this run: records come from its last saved snapshot"]))
        list_pub = outputs.publish(out_dir, "campaign_list", {"json": json.dumps(camp, indent=2, default=str), "csv": lists.to_csv(camp)})
        list_err = list_pub["error"]
    except Exception as e:  # noqa: BLE001  (type only)
        list_err = type(e).__name__
    if list_err:
        j, c = lists.stub(as_of, f"not produced ({list_err})")
        r = outputs.publish_stub(out_dir, "campaign_list", {"json": j, "csv": c}, as_of.isoformat(), list_pub["pair_consistent"])
        note = outputs.failure_note("campaign list", "campaign_list", list_err, r)
        review.append({"reason": note})
        line(f"  {note}")

    (out_dir / "id_claims.json").write_text(json.dumps(match.id_claims_report(res), indent=2, default=str), encoding="utf-8")
    (out_dir / "signals.json").write_text(json.dumps([{**s.to_dict(), "label": timing.label(s)} for s in sigs], indent=2), encoding="utf-8")
    (out_dir / "review_queue.json").write_text(json.dumps(review, indent=2, default=str), encoding="utf-8")

    comparable = bool(fca_prev or lu_prev)
    status = alerts.OK if (sigs or comparable) else alerts.BASELINE
    log = alerts.record(data_dir, mode, as_of, status, len(sigs))
    threshold = int(RULES.get("alerts", {}).get("fail_if_zero_signals_after_runs", 0))
    raised, streak = alerts.check(log, mode, threshold)
    if status == alerts.BASELINE:
        line("   First run for these registers: baseline saved, nothing to compare yet (not counted as a zero run).")
    if raised:
        line(f"ALERT: {streak} runs in a row found zero signals (limit {threshold}). Check the sources.")
    line("Done.")
    return 0


def run_mode(mode: str, as_of: date, data_dir: Path, out_dir: Path, loader) -> int:
    """Runs one mode. A failure is recorded as a failed run (neutral for the zero-signal streak) and returns 1."""
    def fail(msg: str) -> int:
        line(f"RUN FAILED: {msg}")
        try:
            alerts.record(data_dir, mode, as_of, alerts.FAILED)
        except alerts.StateError as e:
            line(f"  run log not updated: {e}")
        return 1
    try:
        loaded = loader()
    except Exception as e:  # noqa: BLE001  (type only: messages can carry URLs)
        return fail(f"loading sources raised {type(e).__name__}")
    ch, job_list, crm = loaded[:3]
    if len(loaded) > 3 and not loaded[3]:
        return fail("no source returned data, so this run says nothing about signals")
    try:
        return pipeline(ch, job_list, crm, as_of=as_of, mode=mode, data_dir=data_dir, out_dir=out_dir,
                        fresh=loaded[3] if len(loaded) > 3 else None, notes=loaded[4] if len(loaded) > 4 else None)
    except health.CrmRejected as e:   # raised before any output or HubSpot call; message is type only
        return fail(str(e))
    except Exception as e:  # noqa: BLE001
        return fail(f"pipeline raised {type(e).__name__}")


def main() -> int:
    p = argparse.ArgumentParser(description="bunch signal engine")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--check", action="store_true")
    g.add_argument("--demo", action="store_true")
    g.add_argument("--live", action="store_true")
    p.add_argument("--only", help="with --check: validate one provider (" + ", ".join(PROVIDERS) + ")")
    a = p.parse_args()
    if a.only and not a.check:
        p.error("--only works with --check")
    if a.check:
        return check(a.only)
    if a.demo:
        return run_demo()
    line("LIVE RUN on public sources\n")
    return run_mode("live", date.today(), DATA, OUT, fetch_live)


def run_demo(out_dir: Path | None = None) -> int:
    """Demo in isolation: fresh temp data folder, separate output folder, never reads or writes live state."""
    out_dir = Path(out_dir) if out_dir else DEMO_OUT
    with tempfile.TemporaryDirectory(prefix="bunch_demo_") as td:
        data_dir = Path(td)
        assert_demo_isolated(data_dir, out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / DEMO_MARKER).write_text("Generated by run.py --demo. Safe to overwrite.\n", encoding="utf-8")
        line("DEMO RUN on example data (fictional firms)\n")
        return run_mode("demo", DEMO_AS_OF, data_dir, out_dir, lambda: load_demo(data_dir))


if __name__ == "__main__":
    sys.exit(main())
