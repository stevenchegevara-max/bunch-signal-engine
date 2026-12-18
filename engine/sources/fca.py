"""Layer 1: UK FCA register.

The FCA register API works by firm reference number (FRN) or by search.
It does not hand out a full list of fund managers, so we watch:
  1. known FRNs (bunch's target list), and
  2. search terms that catch new fund managers.
Each run saves a snapshot. Comparing snapshots gives the signals.

Requests: every attempt passes a per-process sliding-window limiter first (default at most 40 per 10 seconds, can only
be lowered with FCA_MAX_REQUESTS_PER_10S), and a 429 or 5xx stops the fetch at once with no retry. The limiter does NOT
protect against other processes or clients sharing the account. See engine/sources/ratelimit.py. Live use is unverified.

TO VERIFY ON FIRST LIVE RUN: base URL, header names and response field names
below match the FCA developer portal docs at the time of building.
The parser reads several possible field names so small differences don't break it.
"""

from __future__ import annotations
import time  # noqa: F401  (kept so tests can stub time.sleep; the limiter sleeps through it)

import requests

from ..model import LIVE, Firm, observed_today
from ..settings import WATCHLIST, env
from . import ratelimit
from .errors import Fetched, FetchRejected, FetchStopped, IncompleteFetch, SchemaError

BASE = "https://register.fca.org.uk/services/V0.1"
SOURCE = "fca_register"


def _headers() -> dict:
    return {
        "X-Auth-Email": env("FCA_API_EMAIL"),
        "X-Auth-Key": env("FCA_API_KEY"),
        "Content-Type": "application/json",
    }


_LIMITER: ratelimit.SlidingWindowLimiter | None = None


def _limiter() -> ratelimit.SlidingWindowLimiter:
    """One limiter per process. FCA_MAX_REQUESTS_PER_10S can only lower the cap (default 40). Not shared across processes."""
    global _LIMITER
    if _LIMITER is None:
        _LIMITER = ratelimit.SlidingWindowLimiter(ratelimit.max_attempts_from(env("FCA_MAX_REQUESTS_PER_10S")))
    return _LIMITER


def _get(path: str, params: dict | None = None) -> list[dict]:
    _limiter().acquire()   # counted BEFORE the request is sent, so failures and timeouts count too
    r = requests.get(f"{BASE}{path}", headers=_headers(), params=params, timeout=20)
    status = getattr(r, "status_code", None)
    if isinstance(status, int) and (status == 429 or status >= 500):
        # Stop at once: no retry, no further lookups. Nothing from the response (URL, headers, body) is kept.
        raise FetchStopped(f"FCA register answered HTTP {status}: fetch stopped, not retried",
                           details={"http_status": status, "attempts_this_process": _limiter().attempts, "retried": False},
                           status_code=status)
    r.raise_for_status()
    body = r.json() or {}
    data = body.get("Data") or []
    return data if isinstance(data, list) else [data]


def _pick(d: dict, *names: str) -> str:
    for n in names:
        v = d.get(n)
        if v:
            return str(v).strip()
    return ""


def firm_url(frn: str) -> str:
    return f"https://register.fca.org.uk/s/firm?id={frn}"


def get_firm(frn: str) -> Firm | None:
    rows = _get(f"/Firm/{frn}")
    if not rows:
        return None
    d = rows[0]
    name = _pick(d, "Organisation Name", "Name", "Firm Name")
    if not name:
        raise SchemaError(f"FRN {frn}: no name field found (renamed field?)")
    try:
        perms = [_pick(p, "Permission", "Name") for p in _get(f"/Firm/{frn}/Permissions")]
    except requests.HTTPError as e:
        # An empty permission list would later look like 'permission added' on every firm. Do not guess.
        raise IncompleteFetch(f"FRN {frn}: permissions could not be read ({type(e).__name__})") from e
    return Firm(
        source=SOURCE,
        id_type="fca_frn",
        source_id=str(frn),
        name=name,
        country="GB",
        status=_pick(d, "Status", "Current Status"),
        address=_pick(d, "Address", "Principal Place of Business"),
        website=_pick(d, "Website Address", "Website"),
        ch_number=_pick(d, "Companies House Number", "Company Number"),
        permissions=sorted(p for p in perms if p),
        source_url=firm_url(frn),
        seen_on=observed_today(),  # this FRN lookup just succeeded
        origin=LIVE,
    )


def search(term: str) -> list[str]:
    """Returns FRNs that match a search term."""
    rows = _get("/Search", params={"q": term, "type": "firm"})
    frns = [_pick(r, "Reference Number", "FRN", "ReferenceNumber") for r in rows if r]
    if rows and not any(frns):  # rows came back but none had an id we can read: a renamed field, not 'no results'
        raise SchemaError(f"search {term!r}: {len(rows)} row(s) returned but none had a readable FRN (renamed field?)",
                          details={"first_row_keys": sorted(rows[0]) if isinstance(rows[0], dict) else []})
    return frns


def fetch() -> list[Firm]:
    """Firms for the configured FRNs (direct lookup) plus firms found by the search terms.
    Search results are NOT known to be complete or stable between runs (unverified), so each firm is tagged with how
    it was found, and a term that returns nothing is noted rather than trusted."""
    cfg = WATCHLIST.get("fca", {})
    explicit = {str(x) for x in cfg.get("firm_reference_numbers", [])}
    frns, notes, found_by = set(explicit), [], {}
    for term in cfg.get("search_terms", []):
        found = [f for f in search(term) if f]
        if not found:
            notes.append(f"search term {term!r} returned no results: not confirmed whether the register has none or the search missed them")
        frns.update(found)
        for frn in found:
            found_by.setdefault(frn, []).append(term)
    firms, problems = [], {}
    order = sorted(frns)
    for i, frn in enumerate(order):
        try:
            firm = get_firm(frn)
        except FetchStopped as e:          # 429 or 5xx: stop NOW. Keep what was read for review, never save it as a snapshot
            raise FetchStopped(str(e), partial=firms, status_code=e.status_code,
                               details={**e.details, "frn_in_progress": frn, "frns_not_attempted": order[i + 1:],
                                        "earlier_problems": problems}) from e
        except FetchRejected as e:         # keep going: we want to retain everything we could read
            problems[frn] = f"{type(e).__name__}: {e}"
            continue
        if firm:
            firm.discovered_via = "frn_list" if frn in explicit else "search"
            firms.append(firm)
        else:
            problems[frn] = "returned nothing"
    if problems:  # a partial snapshot would later show these firms as removed, then as new
        kind = SchemaError if any(v.startswith("SchemaError") for v in problems.values()) else IncompleteFetch
        raise kind(f"{len(problems)} requested FRN(s) could not be read completely", partial=firms, details={"problems": problems})
    meta = {"frn_list": sorted(explicit), "search_terms": sorted(cfg.get("search_terms", [])),
            "found_by": {k: sorted(set(v)) for k, v in sorted(found_by.items())}}
    return Fetched(firms, notes, meta)


def check_status() -> tuple[bool, str]:
    """(usable, message). Only a literal True means the source is usable."""
    if not env("FCA_API_KEY") or not env("FCA_API_EMAIL"):
        return False, "missing FCA_API_EMAIL / FCA_API_KEY in .env"
    try:
        search("capital")
        return True, "ok"
    except Exception as e:  # noqa: BLE001
        return False, f"error: {type(e).__name__}"


def check() -> str:
    return check_status()[1]
