"""Trust layer: the data health report.

Runs against a CRM export (companies) and reports what makes data untrustworthy:
duplicates, empty key fields and stale records. Run it weekly and track the numbers.
"""

from __future__ import annotations
from collections import defaultdict
from datetime import date, datetime

from ..settings import RULES
from .match import domain_of, normalise_name

KEY_FIELDS = ["regulator_id", "country", "owner"]


def report(companies: list[dict], today: date | None = None) -> dict:
    today = today or date.today()
    stale_days = RULES.get("stale_after_days", 90)
    n = len(companies) or 1

    by_name, by_domain = defaultdict(list), defaultdict(list)
    for c in companies:
        if c.get("name"):
            by_name[normalise_name(c["name"])].append(c["id"])
        if c.get("domain"):
            by_domain[domain_of(c["domain"])].append(c["id"])
    seen, dup_groups = set(), []
    for ids in list(by_name.values()) + list(by_domain.values()):
        key = tuple(sorted(ids))
        if len(ids) > 1 and key not in seen:
            seen.add(key)
            dup_groups.append(list(key))
    dup_ids = {i for g in dup_groups for i in g}
    by_id = {c["id"]: c for c in companies}

    def verdict(group):
        regs = {by_id[i].get("regulator_id") for i in group if by_id[i].get("regulator_id")}
        if len(regs) > 1:
            return "different regulator IDs: likely separate entities, link them as related, do not merge"
        return "same or missing regulator ID: review and merge into the record with the regulator ID"

    dup_review = [{"ids": g, "verdict": verdict(g)} for g in dup_groups]

    empty = {f: [c["id"] for c in companies if not c.get(f)] for f in KEY_FIELDS}

    stale = []
    for c in companies:
        d = c.get("last_confirmed")
        if not d or (today - datetime.fromisoformat(d).date()).days > stale_days:
            stale.append(c["id"])

    return {
        "as_of": today.isoformat(),
        "companies": len(companies),
        "possible_duplicate_groups": dup_review,
        "duplicate_rate_pct": round(100 * len(dup_ids) / n, 1),
        "empty_key_fields": {f: {"count": len(v), "pct": round(100 * len(v) / n, 1), "ids": v} for f, v in empty.items()},
        "stale": {"count": len(stale), "pct": round(100 * len(stale) / n, 1), "after_days": stale_days, "ids": stale},
    }


class CrmRejected(ValueError):
    """The CRM export could not be analysed. The message carries the error type only, never row values."""


def prepare(companies, today: date | None = None) -> tuple[dict, str]:
    """Runs the real report and its Markdown in memory, before the pipeline has any side effect.

    It proves only that this export can be analysed by report() and to_markdown(): no shape or ID format is
    imposed beyond what those two functions already need, so anything they handle today still passes. It does not
    check that the data is true or complete. Returns (report, markdown) to be reused, not recomputed."""
    try:
        r = report(companies, today=today)
        return r, to_markdown(r)
    except Exception as e:  # noqa: BLE001  (keep the type name only: the original message could carry row values)
        kind = type(e).__name__
    # Raised outside the except block, so the original exception is not attached as __context__ (type name only).
    # This does not sanitise tracebacks or local-frame introspection: the caller's frames still hold the rows.
    raise CrmRejected(f"CRM export could not be analysed ({kind})")


def to_markdown(r: dict) -> str:
    lines = [
        f"# Data health report ({r['as_of']})",
        "",
        f"Companies checked: {r['companies']}",
        "",
        "| Measure | Count | Share |",
        "| --- | --- | --- |",
        f"| Records in possible duplicate groups | {len({i for g in r['possible_duplicate_groups'] for i in g['ids']})} | {r['duplicate_rate_pct']}% |",
    ]
    for f, v in r["empty_key_fields"].items():
        lines.append(f"| Missing {f.replace('_', ' ')} | {v['count']} | {v['pct']}% |")
    lines.append(f"| Not confirmed in {r['stale']['after_days']} days | {r['stale']['count']} | {r['stale']['pct']}% |")
    lines += ["", "## Possible duplicates (for review, nothing merged)", ""]
    for g in r["possible_duplicate_groups"]:
        lines.append(f"- {', '.join(g['ids'])}: {g['verdict']}")
    if not r["possible_duplicate_groups"]:
        lines.append("- none")
    return "\n".join(lines) + "\n"
