"""Layer 2 signal source: new UK fund entities at Companies House.

A manager raising a new fund usually sets up a new legal entity (often a
limited partnership). Companies House shows it publicly, often before any press.

TO VERIFY ON FIRST LIVE RUN: the advanced search parameters and the SIC codes
in config/watchlist.yaml.
"""

from __future__ import annotations
from datetime import date, timedelta

import requests

from ..model import LIVE, Firm, observed_today
from ..settings import WATCHLIST, env
from .errors import Fetched, SchemaError

REQUESTED_SIZE = 500  # what we ask for. The real page cap, and whether results can be paged, are UNVERIFIED
BASE = "https://api.company-information.service.gov.uk"
SOURCE = "companies_house"


def _get(path: str, params: dict) -> dict:
    r = requests.get(f"{BASE}{path}", params=params, auth=(env("COMPANIES_HOUSE_API_KEY"), ""), timeout=20)
    r.raise_for_status()
    return r.json() or {}


def company_url(number: str) -> str:
    return f"https://find-and-update.company-information.service.gov.uk/company/{number}"


def fetch() -> list[Firm]:
    cfg = WATCHLIST.get("companies_house", {})
    since = (date.today() - timedelta(days=cfg.get("incorporated_in_last_days", 14))).isoformat()
    params = {
        "incorporated_from": since,
        "sic_codes": ",".join(cfg.get("sic_codes", [])),
        "company_type": ",".join(cfg.get("company_types", [])),
        "size": REQUESTED_SIZE,
    }
    body = _get("/advanced-search/companies", params)
    notes = []
    if body and "items" not in body:   # something came back that we cannot read. Not the same as 'no results'
        raise SchemaError("Companies House response has content but no 'items' (renamed field or an error message?)",
                          details={"response_keys": sorted(body) if isinstance(body, dict) else []})
    items = body.get("items", []) if isinstance(body, dict) else None
    if not isinstance(items, list):
        raise SchemaError("Companies House 'items' is not a list", details={"type": type(items).__name__})
    if not body:
        notes.append("Companies House returned an empty response: not confirmed whether there were no results or the response was empty by mistake")
    if len(items) >= REQUESTED_SIZE:
        notes.append(f"Companies House returned {len(items)} items, as many as we asked for ({REQUESTED_SIZE}): "
                     "the list may be cut off and entities may be missing. Whether the API honours that size, or pages, is unverified")
    words = [w.lower() for w in cfg.get("name_keywords", [])]
    firms = []
    for it in items:
        name = it.get("company_name", "")
        number = it.get("company_number", "")
        if not number or not name:
            raise SchemaError("Companies House item without company_number or company_name (renamed field?)", partial=firms, details={"item": it})
        if words and not any(w in name.lower() for w in words):
            continue
        addr = it.get("registered_office_address", {}) or {}
        firms.append(Firm(
            source=SOURCE,
            id_type="ch_number",
            source_id=number,
            name=name,
            country="GB",
            status=it.get("company_status", ""),
            address=", ".join(v for v in [addr.get("address_line_1"), addr.get("locality"), addr.get("postal_code")] if v),
            ch_number=number,
            permissions=[it.get("company_type", "")],
            source_url=company_url(number),
            seen_on=observed_today(),  # this item was just returned by the API
            origin=LIVE,
            discovered_via="search",   # found by a search query: presence there says nothing about when it was registered
        ))
    return Fetched(firms, notes)


def check_status() -> tuple[bool, str]:
    """(usable, message). Only a literal True means the source is usable."""
    if not env("COMPANIES_HOUSE_API_KEY"):
        return False, "missing COMPANIES_HOUSE_API_KEY in .env"
    try:
        _get("/search/companies", {"q": "capital", "items_per_page": 1})
        return True, "ok"
    except Exception as e:  # noqa: BLE001
        return False, f"error: {type(e).__name__}"


def check() -> str:
    return check_status()[1]
