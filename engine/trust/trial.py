"""Trial scorecard: the case study's "right people" test (page 1) and three-month proof (page 2, section 5), as arithmetic.

INPUT IS OUR OWN FORMAT, NOT A VENDOR SCHEMA. Sales checks about 200 known accounts by hand and fills one row per account:
    regulator_id        id_type:value, e.g. fca_frn:900001 (exact; the same key the engine uses)
    named_decision_maker  True / "yes" when a named decision maker was found and checked by a person. Anything else = no.
    email_status        "valid" or "bounced" (a person or a send checked it). Blank or anything else = untested.
    flagged_wrong       True / "yes" when sales marked the contact wrong. False / "no" when sales reviewed it and did NOT flag it.
                        Blank or missing = not recorded. Anything else (1, a list, "maybe") = unreadable. Only an explicit
                        False / "no" counts as "not flagged": a blank or unreadable flag is UNKNOWN, never good (it is counted
                        and reported, not silently treated as clean). "Not flagged" is also not "confirmed correct": nobody
                        verified the contact, sales just did not complain. An operator who decides that a blank means "no
                        complaint" can pass blank_flag_means_clear=True; the default is the conservative reading.
    last_updated        the date the provider (or CRM) says the record was updated; unparseable or future = unknown.
    cost                NOT per row: a total cost for the run is passed separately, and only when someone supplies it.

Rules, all fail-closed:
  - an account counts only with an exact, well-formed regulator_id; rows without one are counted and left out;
  - the same account twice counts once, and a conflicting repeat is reported and the account is excluded;
  - "unknown" is never good: untested email is not working, a missing decision maker is not found, an unknown date is not fresh;
  - rates are None when their denominator is zero;
  - comparisons use ONLY accounts present in both runs, report how many were left out, and give no verdict beyond the sign
    of the difference. What counts as "clearly higher" is NOT defined by the case study, so no pass or fail is invented."""

from __future__ import annotations
import math
from datetime import date

from ..settings import RULES
from . import freshness

_YES_WORDS = ("yes", "y", "true")
_NO_WORDS = ("no", "n", "false")
# Regulator ID types are the ones the engine's own id_priority names, minus the company number and the domain (not regulator IDs).
REGULATOR_ID_TYPES = tuple(t for t in RULES.get("id_priority", ["fca_frn", "cssf_id", "bafin_id"]) if t not in ("ch_number", "domain"))
HIGHER_IS_BETTER = {"complete_pct": True, "valid_email_pct": True, "fresh_pct": True, "bounce_rate_pct": False, "wrong_flag_pct": False,
                    "cost_per_usable_contact": False}


def _id(v) -> str:
    """An exact regulator ID: a known regulator type, a colon, and a value with no spaces or further colons. Anything else is not an
    account here (so "foo:bar", "domain:x.example", "ch_number:1" and "fca_frn:1 2" never enter a comparison). That the number exists
    on a register is NOT checked unless the caller passes known_keys."""
    if not isinstance(v, str):
        return ""
    t, sep, val = v.strip().partition(":")
    return f"{t}:{val}" if sep and t in REGULATOR_ID_TYPES and val and not any(c.isspace() or c == ":" for c in val) else ""


def _yes(v) -> bool:
    """Only the literal True or the words yes/y/true. Numbers (1, 1.0), lists, dicts and everything else are NOT yes."""
    return v is True or (isinstance(v, str) and v.strip().lower() in _YES_WORDS)


def _pct(n, d):
    return round(100 * n / d, 1) if d else None


def _flag(v) -> str:
    """"flagged" (True or yes/y/true), "clear" (False or no/n/false: an explicit not-flagged), "unrecorded" (missing, None or blank),
    or "unreadable" (anything else: numbers, lists, dicts, other words). Numbers are NOT booleans here."""
    if v is True:
        return "flagged"
    if v is False:
        return "clear"
    if v is None or (isinstance(v, str) and not v.strip()):
        return "unrecorded"
    if isinstance(v, str):
        w = v.strip().lower()
        return "flagged" if w in _YES_WORDS else "clear" if w in _NO_WORDS else "unreadable"
    return "unreadable"


def _row(r: dict, as_of: date, stale: int) -> dict:
    raw = r.get("email_status")
    email = raw.strip().lower() if isinstance(raw, str) else ""
    d = freshness.parse_observed(r.get("last_updated"), as_of)
    return {"dm": _yes(r.get("named_decision_maker")), "email": email if email in ("valid", "bounced") else "untested",
            "flag": _flag(r.get("flagged_wrong")), "fresh": bool(d and (as_of - d).days <= stale)}


def score(rows: list, as_of: date | None = None, *, total_cost: float | None = None, stale_after_days: int | None = None,
          known_keys=None, blank_flag_means_clear: bool = False) -> dict:
    as_of = as_of or date.today()
    stale = int(stale_after_days if stale_after_days is not None else RULES.get("stale_after_days", 90))
    malformed = no_id = unknown_key = 0
    by: dict[str, list[dict]] = {}
    for r in rows:
        if not isinstance(r, dict):
            malformed += 1
            continue
        k = _id(r.get("regulator_id"))
        if not k:
            no_id += 1
            continue
        if known_keys is not None and k not in known_keys:
            unknown_key += 1                       # a well-formed ID that is not on the reference list: not an account
            continue
        by.setdefault(k, []).append(_row(r, as_of, stale))
    conflicting = sorted(k for k, v in by.items() if any(x != v[0] for x in v))
    acc = {k: v[0] for k, v in by.items() if k not in conflicting}
    n = len(acc)
    complete = [k for k, a in acc.items() if a["dm"] and a["email"] == "valid"]
    ok_flags = ("clear", "unrecorded") if blank_flag_means_clear is True else ("clear",)
    usable = [k for k in complete if acc[k]["flag"] in ok_flags]   # flagged, unreadable (and by default unrecorded) flags are not usable
    flags = {f: sum(a["flag"] == f for a in acc.values()) for f in ("flagged", "clear", "unrecorded", "unreadable")}
    known = flags["flagged"] + flags["clear"] + (flags["unrecorded"] if blank_flag_means_clear is True else 0)
    valid = sum(a["email"] == "valid" for a in acc.values())
    bounced = sum(a["email"] == "bounced" for a in acc.values())
    cost_ok = isinstance(total_cost, (int, float)) and not isinstance(total_cost, bool) and math.isfinite(total_cost) and total_cost >= 0
    m = {"complete_pct": _pct(len(complete), n), "valid_email_pct": _pct(valid, n), "bounce_rate_pct": _pct(bounced, valid + bounced),
         "wrong_flag_pct": _pct(flags["flagged"], known), "fresh_pct": _pct(sum(a["fresh"] for a in acc.values()), n),
         "cost_per_usable_contact": round(total_cost / len(usable), 2) if cost_ok and usable else None}
    return {"as_of": as_of.isoformat(), "accounts": n, "complete_accounts": len(complete), "usable_contacts": len(usable),
            "usable_definition": ("named decision maker + valid email + an explicit not-flagged (blank counts as not flagged only if "
                                  "blank_flag_means_clear=True). Not flagged is not 'confirmed correct'. complete_pct ignores the flag (presence only)."),
            "flags": flags, "flags_unknown": flags["unreadable"] + (0 if blank_flag_means_clear is True else flags["unrecorded"]),
            "blank_flag_means_clear": blank_flag_means_clear is True, "emails_valid": valid, "emails_bounced": bounced,
            "emails_untested": sum(a["email"] == "untested" for a in acc.values()), "rows_without_usable_regulator_id": no_id, "rows_not_in_known_list": unknown_key,
            "malformed_rows": malformed, "conflicting_accounts_excluded": conflicting,
            "duplicate_accounts_collapsed": sum(len(v) - 1 for k, v in by.items() if k not in conflicting and len(v) > 1),
            "metrics": m, "accounts_keys": sorted(acc), "stale_after_days": stale,
            "note": ("unknown is never counted as good; bounce rate counts only emails that were tested; wrong_flag_pct is flagged over "
                     "accounts whose flag is KNOWN (see flags_unknown)")}


def compare(baseline: dict, trial: dict, baseline_rows: list, trial_rows: list, as_of: date | None = None, *,
            baseline_cost: float | None = None, trial_cost: float | None = None, known_keys=None, blank_flag_means_clear: bool = False) -> dict:
    """Re-scores both runs on the accounts they share and reports the sign of each difference. No pass or fail.
    The passed-in score dicts are not trusted: the shared accounts come from the rows themselves.
    COST: a total cost belongs to a whole run. It is compared only if BOTH runs are compared in full (no account left out); dividing a
    full-run cost by the usable contacts of a subset would overstate the cost per contact, so on a subset it is withheld."""
    kw = {"known_keys": known_keys, "blank_flag_means_clear": blank_flag_means_clear}
    b0, t0 = score(baseline_rows, as_of, **kw), score(trial_rows, as_of, **kw)
    shared = sorted(set(b0["accounts_keys"]) & set(t0["accounts_keys"]))
    keep = set(shared)
    pick = lambda rows: [r for r in rows if isinstance(r, dict) and _id(r.get("regulator_id")) in keep]
    left_b, left_t = b0["accounts"] - len(shared), t0["accounts"] - len(shared)
    full = left_b == 0 and left_t == 0
    b = score(pick(baseline_rows), as_of, total_cost=baseline_cost if full else None, **kw)
    t = score(pick(trial_rows), as_of, total_cost=trial_cost if full else None, **kw)
    out = {}
    for k, better_high in HIGHER_IS_BETTER.items():
        x, y = b["metrics"][k], t["metrics"][k]
        if k == "cost_per_usable_contact" and not full and (baseline_cost is not None or trial_cost is not None):
            out[k] = {"baseline": None, "trial": None, "difference": None,
                      "direction": "withheld: a total cost covers a whole run, and some accounts were left out of the comparison"}
        elif x is None or y is None:
            out[k] = {"baseline": x, "trial": y, "difference": None, "direction": "not comparable (a side has no data)"}
        else:
            d = round(y - x, 2)
            out[k] = {"baseline": x, "trial": y, "difference": d,
                      "direction": "same" if d == 0 else ("better" if (d > 0) == better_high else "worse")}
    return {"shared_accounts": len(shared), "left_out_baseline": left_b, "left_out_trial": left_t,
            "metrics": out, "verdict": "none: the case study does not define how much better counts as 'clearly' better",
            "caution": "small samples show a pattern, not statistical proof" if len(shared) < 200 else ""}
