"""Coverage and market-count report: the case study's "Coverage" test and the Strategy numbers, as code.

Case study (page 1, criteria): take the list from the regulator registers, count how many of those managers a provider
or our CRM holds, and report the share (500 in the register, 200 held = 40%). Page 2 (section 5): "our manager count
compared with the registers", and "records updated in the last 90 days".

What this report does NOT claim:
  - A register total. The FCA register is looked up firm by firm (not a bulk list) and the CSSF export format is not
    confirmed, so the firms we hold are the firms we WATCH, not every licensed manager. `coverage_pct` is therefore None
    unless the caller states the reference list is complete (reference_complete=True). That is a decision for the
    operator with evidence (see `decision_needed`); the engine never assumes it. The share of the WATCHED firms that are
    held is always reported, labelled as such.
  - A match on a name. Only an exact regulator ID counts as held (existing merge rule). A domain-only match is listed as a
    candidate for review and is not counted.
  - Freshness it cannot see. A record with no valid date is 'unknown' and is never counted fresh.
Inputs are never modified. Records from a non-allowed origin stop the report (fail closed)."""

from __future__ import annotations
from collections import Counter, defaultdict
from datetime import date

from ..model import Firm
from ..settings import RULES
from . import freshness
from .match import domain_of

DECISION_NEEDED = ("Coverage against a full register needs a complete reference list. The FCA register is looked up one firm at a time and "
                   "the CSSF export format is unconfirmed, so completeness is not established. Supply evidence that the list is complete "
                   "(for example an official full export) before treating coverage_pct as a register coverage figure.")


def _pct(n: int, d: int) -> float | None:
    return round(100 * n / d, 1) if d else None


def _clean_id(value) -> str:
    v = str(value or "").strip()
    return v if ":" in v and all(v.split(":", 1)) else ""


def _fresh_split(dates, as_of: date, stale_days: int) -> dict:
    fresh = stale = unknown = 0
    for raw in dates:
        d = freshness.parse_observed(raw, as_of)
        if d is None:
            unknown += 1
        elif (as_of - d).days > stale_days:
            stale += 1
        else:
            fresh += 1
    total = fresh + stale + unknown
    return {"fresh": fresh, "stale": stale, "unknown": unknown, "fresh_pct": _pct(fresh, total), "after_days": stale_days,
            "note": "unknown (no valid date) is never counted as fresh"}


def report(reference: list[Firm], holdings: list[dict], as_of: date | None = None, *, origins: set,
           reference_complete: bool = False, stale_after_days: int | None = None, notes: list | None = None) -> dict:
    """reference: register records (Firm) from valid snapshots. holdings: CRM or provider records with 'regulator_id'
    (id_type:value), optional 'domain' and 'last_confirmed'. origins: the origins this run allows."""
    as_of = as_of or date.today()
    stale_days = int(stale_after_days if stale_after_days is not None else RULES.get("stale_after_days", 90))
    bad = sorted({f.origin or "unknown" for f in reference if f.origin not in origins})
    if bad:
        raise ValueError(f"reference records with origin(s) {bad} are not allowed here; coverage not computed")

    # one entry per register key; identical repeats collapse, conflicting repeats are excluded and counted
    rows: dict[str, list[Firm]] = defaultdict(list)
    for f in reference:
        rows[f.key].append(f)
    conflicting = {k for k, v in rows.items() if any({x: y for x, y in a.to_dict().items() if x != "seen_on"} !=
                                                      {x: y for x, y in v[0].to_dict().items() if x != "seen_on"} for a in v)}
    ref = {k: v[0] for k, v in rows.items() if k not in conflicting}

    def newest_seen(k: str) -> str:   # identical repeats may carry different dates: use the newest VALID one, never input order
        ok = [d for d in (freshness.parse_observed(f.seen_on, as_of) for f in rows[k]) if d]
        return max(ok).isoformat() if ok else ""

    held_by_id: dict[str, list[dict]] = defaultdict(list)
    no_id, malformed = [], 0
    for h in holdings:
        if not isinstance(h, dict):          # a broken row is counted, never allowed to crash or to count as held
            malformed += 1
            continue
        rid = _clean_id(h.get("regulator_id"))
        (held_by_id[rid] if rid else no_id).append(h)
    covered = {k for k in ref if k in held_by_id}
    dup_held = {k: sorted((h.get("id") for h in v), key=str) for k, v in sorted(held_by_id.items()) if len(v) > 1}

    ref_domains: dict[str, list[str]] = defaultdict(list)
    for k, f in ref.items():
        d = domain_of(f.website)
        if d:
            ref_domains[d].append(k)
    candidates = []
    for h in no_id + [x for k, v in held_by_id.items() if k not in ref for x in v]:
        d = domain_of(h.get("domain", ""))
        keys = [k for k in ref_domains.get(d, []) if k not in covered] if d else []
        if keys:
            hid = _clean_id(h.get("regulator_id"))
            clash = bool(hid) and any(hid.split(":", 1)[0] == k.split(":", 1)[0] and hid != k for k in keys)
            candidates.append({"holding_id": h.get("id"), "domain": d, "possible_register_keys": sorted(keys),
                               "holding_regulator_id": hid, "same_id_type_different_value": clash})

    def group(keyfn):
        tot, cov = Counter(), Counter()
        for k, f in ref.items():
            g = keyfn(f)
            tot[g] += 1
            cov[g] += k in covered
        return {g: {"watched_firms": tot[g], "held": cov[g], "share_held_pct": _pct(cov[g], tot[g])} for g in sorted(tot)}

    n = len(ref)
    withheld = ""
    if reference_complete is not True:
        withheld = "completeness of the reference list is not asserted"
    elif conflicting or malformed:
        withheld = "reference rows were excluded as conflicting, or holdings were malformed: the counts are not complete"
    elif n == 0:
        withheld = "the reference list is empty"
    return {
        "produced": True,
        "as_of": as_of.isoformat(),
        "basis": "register entries in the snapshots we hold (watched). NOT a register total, NOT market size, NOT unique managers: "
                 "a firm listed in two registers appears once per register.",
        "reference_complete_asserted": reference_complete is True,
        "notes": list(notes or []),
        "watched_firms": n,
        "held": len(covered),
        "not_held": n - len(covered),
        "share_of_watched_held_pct": _pct(len(covered), n),
        "coverage_pct": None if withheld else _pct(len(covered), n),
        "coverage_withheld_reason": withheld,
        "decision_needed": DECISION_NEEDED if reference_complete is not True else "",
        "by_country": group(lambda f: f.country or "unknown"),
        "by_register": group(lambda f: f.source),
        "register_records_freshness": _fresh_split([newest_seen(k) for k in ref], as_of, stale_days),
        "holdings": {"records": len(holdings), "malformed_rows": malformed, "without_usable_regulator_id": len(no_id),
                     "regulator_id_not_in_reference": sum(1 for k in held_by_id if k not in ref),
                     "duplicate_regulator_ids": dup_held,
                     "freshness": _fresh_split([h.get("last_confirmed") for h in holdings if isinstance(h, dict)], as_of, stale_days)},
        "domain_only_candidates_not_counted": sorted(candidates, key=lambda c: (str(c["holding_id"]), c["domain"])),
        "excluded_conflicting_reference_keys": sorted(conflicting),
        "not_held_keys": sorted(k for k in ref if k not in covered),
    }


def to_markdown(r: dict) -> str:
    cp = "not computed (see decision needed)" if r["coverage_pct"] is None else f"{r['coverage_pct']}%"
    L = [f"# Coverage and market counts ({r['as_of']})", "", f"Basis: {r['basis']}", "",
         "| Measure | Value |", "|---|---|",
         f"| Firms we watch | {r['watched_firms']} |", f"| Held in the CRM or provider (exact regulator ID) | {r['held']} |",
         f"| Share of watched firms held | {r['share_of_watched_held_pct']}% |", f"| Coverage of a full register | {cp} |",
         f"| Register records seen in the last {r['register_records_freshness']['after_days']} days | {r['register_records_freshness']['fresh_pct']}% (unknown dates: {r['register_records_freshness']['unknown']}) |",
         f"| Holdings updated in that window | {r['holdings']['freshness']['fresh_pct']}% (unknown dates: {r['holdings']['freshness']['unknown']}) |",
         f"| Holdings with no usable regulator ID | {r['holdings']['without_usable_regulator_id']} |",
         f"| Domain-only matches to review (not counted) | {len(r['domain_only_candidates_not_counted'])} |"]
    if r["decision_needed"]:
        L += ["", f"**Decision needed:** {r['decision_needed']}"]
    return "\n".join(L) + "\n"
