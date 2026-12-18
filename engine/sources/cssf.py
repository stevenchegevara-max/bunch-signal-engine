"""Layer 1: Luxembourg CSSF.

The CSSF publishes lists of the entities it supervises (for example AIFMs and
management companies). The prototype reads a CSV export of such a list.

TO VERIFY: the exact download format and column names on the CSSF site.
Map them in COLUMN_MAP below; nothing else needs to change.
"""

from __future__ import annotations
import csv
from pathlib import Path

from ..model import EXPORT, Firm
from ..settings import ROOT, WATCHLIST
from .errors import IncompleteFetch, SchemaError

SOURCE = "cssf_register"

# Our field -> possible column names in the CSSF export
COLUMN_MAP = {
    "id": ["CSSF ID", "Code", "Identifier", "id"],
    "name": ["Name", "Entity name", "Denomination", "name"],
    "type": ["Type", "Category", "type"],
    "status": ["Status", "status"],
    "address": ["Address", "address"],
    "website": ["Website", "website"],
}


def _col(row: dict, field: str) -> str:
    for c in COLUMN_MAP[field]:
        if row.get(c):
            return row[c].strip()
    return ""


def read_csv(path: Path) -> list[Firm]:
    firms = []
    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames is None or not (set(reader.fieldnames) & set(COLUMN_MAP["id"])) or not (set(reader.fieldnames) & set(COLUMN_MAP["name"])):
            raise SchemaError("CSSF export has no recognised id or name column (renamed column?)")
        bad_rows = []
        for row in reader:
            if not any((v or "").strip() for v in row.values()):
                continue  # blank line
            entity_id = _col(row, "id")
            if not entity_id or not _col(row, "name"):
                bad_rows.append({k: v for k, v in row.items() if k})  # keep the row itself for review
                continue
            firms.append(Firm(
                source=SOURCE,
                id_type="cssf_id",
                source_id=entity_id,
                name=_col(row, "name"),
                country="LU",
                status=_col(row, "status") or "Authorised",
                address=_col(row, "address"),
                website=_col(row, "website"),
                permissions=[t for t in [_col(row, "type")] if t],
                source_url="https://www.cssf.lu/en/search-entities/",
                origin=EXPORT,
            ))
    if bad_rows:
        raise IncompleteFetch(f"{len(bad_rows)} CSSF row(s) had no id or name; refusing a partial list", partial=firms, details={"rejected_rows": bad_rows[:50]})
    return firms


def fetch() -> list[Firm]:
    path = ROOT / WATCHLIST.get("cssf", {}).get("csv_path", "data/cssf/latest.csv")
    if not path.exists():
        return []
    return read_csv(path)


def check() -> str:
    path = ROOT / WATCHLIST.get("cssf", {}).get("csv_path", "data/cssf/latest.csv")
    return "ok" if path.exists() else f"no CSSF export yet at {path.relative_to(ROOT)}"
