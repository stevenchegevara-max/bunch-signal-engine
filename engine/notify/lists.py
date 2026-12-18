"""Firm-level campaign list: "clean lists for campaigns by country" (case study, page 1 diagram and page 2 section 4).

Built ONLY from trust records, with the rules the engine already uses:
  - a record is listed only if its freshness is 'fresh' (same gate and boundary as seller tasks); stale and unknown are
    held back with the reason, never listed;
  - a record is listed only if its identity is clean: no claimed identifier is contested or held by another record;
  - a record with no name or no country is held back (it cannot be placed on a country list);
  - source records that joined no record (contested identifiers) are held back whole.
Held-back records are kept in the output with reasons, never dropped.

What is NOT here, because the engine does not hold it: fund type, a person's role, or any email or phone. The list has no
personal data. The whole list is derived from register and Companies House records, so it says nothing about fund type
or about whether a firm wants to be contacted. Whether stale or unknown records may ever be listed is a decision for the
operator; the default is to hold them back."""

from __future__ import annotations
import csv
import hashlib
import io
import json
import unicodedata
from datetime import date

from ..model import ALLOWED_ORIGINS
from ..trust import freshness
from ..trust.match import domain_of

MISSING_FIELDS = ["fund_type", "role", "email", "phone"]
COLUMNS = ["country", "name", "canonical_id", "status", "domain", "sources", "origins", "last_observed", "freshness", "list_id", "list_as_of"]


_FORMULA_START = ("=", "+", "-", "@")


def _first_significant(s: str) -> str:
    """First character that is not whitespace, a control or an invisible format character (zero-width, BOM, NBSP...),
    folded to its plain form so full-width look-alikes (＝ ＋ － ＠) are caught too."""
    for ch in s:
        if ch.isspace() or unicodedata.category(ch) in ("Cc", "Cf", "Zs", "Zl", "Zp"):
            continue
        return unicodedata.normalize("NFKC", ch)[:1]
    return ""


def _safe_cell(v) -> str:
    """Neutralise spreadsheet formulas. CSV quoting does NOT do this: a quoted cell that starts with = + - @ is still
    evaluated by Excel, LibreOffice and Google Sheets. A cell is prefixed with an apostrophe when it starts with a tab or
    carriage return, or when its first significant character (after any leading whitespace, control or invisible
    characters) is = + - or @. The apostrophe makes spreadsheet apps show the cell as text. ASSUMPTIONS: that is the
    behaviour of the common spreadsheet apps (not tested here); a plain CSV parser keeps the apostrophe as part of the
    value, so this CSV is for people opening it in a spreadsheet. campaign_list.json is the faithful record. Cells like
    a name starting with '-' are prefixed too, on purpose: safe over exact."""
    s = str(v if v is not None else "")
    if s[:1] in ("\t", "\r") or _first_significant(s) in _FORMULA_START:
        return "'" + s
    return s


def stub(as_of: date, reason: str) -> tuple[str, str]:
    """What is written when the list could not be built, so an older list is never left looking current."""
    doc = {"produced": False, "as_of": as_of.isoformat(), "reason": reason, "eligible": [], "held_back": []}
    return json.dumps(doc, indent=2), '"' + '","'.join(COLUMNS) + '"\n'


def _duplicate_ids(review: list | None) -> set:
    """Records that a person must still decide on: same name but different IDs (not merged, so they could both be mailed)."""
    out = set()
    for r in review or []:
        if isinstance(r, dict) and str(r.get("reason", "")).startswith("same name, different IDs"):
            out |= {r.get("a"), r.get("b")} - {None}
    return out


def build(records: dict, unassigned: list | None, as_of: date, stale_after_days: int, *, origins: set | None = None,
          review: list | None = None, mode: str = "live", notes: list | None = None) -> dict:
    """origins: the origins this run allows (default: live and export). Every claim behind a record must come from one of
    them, or the record is held back: a second check, in addition to the snapshot-level isolation that already happened."""
    origins = set(origins) if origins is not None else set(ALLOWED_ORIGINS["live"])
    dups = _duplicate_ids(review)
    eligible, held = [], []
    for cid, rec in sorted(records.items()):
        name, country = rec.get("name"), rec.get("country")
        status, why = freshness.assess(rec.observations, as_of, stale_after_days)
        reasons = []
        if status != freshness.FRESH:
            reasons.append(f"freshness {status}: {why}")
        bad = sorted({c["key"] for c in rec.claims if c.get("status") in ("contested", "held_elsewhere")})
        if bad:
            reasons.append("identity not clean: identifier(s) contested or held by another record: " + ", ".join(bad))
        seen_origins = sorted({str(c.get("origin") or "unknown") for c in rec.claims})
        if not seen_origins:
            reasons.append("provenance unknown: the record has no source claims")
        elif any(o not in origins for o in seen_origins):
            reasons.append("origin not allowed in this run: " + ", ".join(o for o in seen_origins if o not in origins))
        if cid in dups:
            reasons.append("possible duplicate awaiting review (same name, different IDs): not listed until a person decides")
        if not name:
            reasons.append("no name")
        if not country:
            reasons.append("no country, cannot be placed on a country list")
        valid = [d for d in (freshness.parse_observed(o, as_of) for o in rec.observations) if d]
        row = {"country": country, "name": name, "canonical_id": cid, "status": rec.get("status"),
               "domain": domain_of(rec.ids.get("domain", "")), "sources": sorted(rec.sources),
               "origins": seen_origins,
               "last_observed": max(valid).isoformat() if valid else "", "freshness": status}
        (held if reasons else eligible).append({**row, "held_back_because": reasons} if reasons else row)
    for u in unassigned or []:
        f = u.get("firm", {})
        held.append({"country": f.get("country", ""), "name": f.get("name", ""), "canonical_id": "", "sources": [f.get("source", "")], "origins": [str(f.get("origin") or "unknown")],
                     "held_back_because": ["source record joined no record: every identifier it claims is contested or held elsewhere"]})
    key = lambda r: (str(r.get("country") or ""), str(r.get("name") or ""), str(r.get("canonical_id") or ""))
    eligible.sort(key=key)
    held.sort(key=key)
    by_country: dict[str, int] = {}
    for r in eligible:
        by_country[r["country"]] = by_country.get(r["country"], 0) + 1
    doc = {"produced": True, "as_of": as_of.isoformat(), "mode": mode, "synthetic": mode == "demo", "notes": list(notes or []),
            "stale_after_days": stale_after_days,
            "basis": "firm-level list from register and Companies House records we hold. No people, no fund type.",
            "fields_not_available": MISSING_FIELDS, "eligible_count": len(eligible), "held_back_count": len(held),
            "eligible_by_country": dict(sorted(by_country.items())), "eligible": eligible, "held_back": held}
    # content id: the same id sits in every CSV row (list_id), so a CSV and a JSON from two different runs of the SAME date can be told apart
    doc["pair_id"] = hashlib.sha256(json.dumps(doc, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:16]
    return doc


def to_csv(result: dict) -> str:
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n", quoting=csv.QUOTE_ALL)   # quote every cell: a bare CR or LF can never split a row
    w.writerow(COLUMNS)
    for r in result["eligible"]:
        r = {**r, "list_as_of": result.get("as_of", ""), "list_id": result.get("pair_id", "")}      # lets a half-updated JSON/CSV pair be noticed
        w.writerow([_safe_cell(", ".join(r[c]) if c in ("sources", "origins") else r.get(c)) for c in COLUMNS])
    return out.getvalue()
