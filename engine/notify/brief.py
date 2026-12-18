"""Seller output: the notification and the Monday brief per seller."""

from __future__ import annotations
from collections import defaultdict
from datetime import date

from ..settings import OUT
from . import timing


def notification(rec, s, owner: str, funds: dict, people: list[dict]) -> str:
    contacts = ", ".join(p["role"] for p in people) or "not found yet"
    return "\n".join([
        f"### {s.firm_name}",
        "",
        f"**What changed:** {s.detail}",
        f"**{timing.why_label(s)}:** {timing.why_text(s)}",
        *[f"**{ln.split(': ', 1)[0]}:** {ln.split(': ', 1)[1]}" for ln in timing.lines(s) + timing.caution_lines(s)],
        f"**Source:** {s.source_url}",
        f"**{timing.CONFIDENCE_LABEL}:** {s.confidence}",
        f"**Owner:** {owner} · **Country:** {rec.get('country') or 'unknown'}",
        f"**Record:** {rec.canonical_id} (sources: {', '.join(sorted(rec.sources))})",
        f"**Who to reach:** {contacts} (contact lookup: {people[0]['provider'] if people else 'n/a'})",
        f"**Fund details:** {funds.get('provider')}",
        "**Was this useful?** reply useful / not useful",
        "",
    ])


def monday_briefs(items: list[dict], on: date | None = None) -> dict[str, str]:
    by_owner = defaultdict(list)
    for it in items:
        by_owner[it["owner"]].append(it)
    out = {}
    for owner, its in by_owner.items():
        its = sorted(its, key=lambda x: {"high": 0, "medium": 1, "low": 2}.get(x["signal"].confidence, 3))
        lines = [f"# Monday brief for {owner} ({(on or date.today()).isoformat()})", "",
                 f"{len(its)} accounts with a signal in this run. Ordered by how sure we are, not by how recent the event is.", ""]
        lines += [it["text"] for it in its]
        out[owner] = "\n".join(lines)
    return out


def write(items: list[dict], out=None, on: date | None = None) -> list[str]:
    out = out or OUT
    d = out / "briefs"
    d.mkdir(parents=True, exist_ok=True)
    paths = []
    for owner, text in monday_briefs(items, on).items():
        p = d / f"monday_brief_{owner.replace(' ', '_').lower()}.md"
        p.write_text(text, encoding="utf-8")
        paths.append(str(p.relative_to(out.parent)))
    return paths
