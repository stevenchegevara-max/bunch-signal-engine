"""Layer 2: compare last snapshot with this one and turn changes into signals."""

from __future__ import annotations
from ..model import Firm, Signal
from ..notify import timing
from ..settings import RULES

# Wording for signals that never create a task, plus the shared date-free wording for the ones that do (timing.NEUTRAL_WHY).
# Nothing here claims a firm is newly authorised or registered, or that it was removed from the register: a snapshot
# difference, a search result or a missing search result does not show that.
WHY = {
    "name_changed": "The name differs from the previous snapshot. It may be a rebrand or restructuring. Check the record and the contacts.",
    "removed_from_register": "Not in this snapshot. That does not show it was removed from the register. Check the record before changing any outreach.",
    **timing.NEUTRAL_WHY,
    "added_to_watch": "This firm appeared after the watch settings changed. This does not show when it was authorised.",
}

UNKNOWN_SCOPE = ("The watch settings used for the previous snapshot were not recorded, so this firm may have appeared only because "
                 "its FRN or a search term was added to the watch list. Check when it was authorised before relying on it as news.")

UNKNOWN_SCOPE_REMOVAL = ("The watch settings used for the previous snapshot were not recorded, so this firm may be missing only "
                         "because its FRN was removed from the watch list. A direct lookup that is missing is not proof of removal.")


def _signal(kind: str, firm: Firm, detail: str, creates_task: bool | None = None, event_date: str = "", caveat: str = "",
            between: bool = False) -> Signal:
    rule = RULES.get("signals", {}).get(kind, {})
    return Signal(
        type=kind,
        firm_key=firm.key,
        firm_name=firm.name,
        country=firm.country,
        detail=detail,
        why_it_matters=timing.NEUTRAL_WHY_BETWEEN.get(kind, WHY.get(kind, "")) if between else WHY.get(kind, ""),
        compared_with=timing.BETWEEN if between else "",
        source=firm.source,
        source_url=firm.source_url,
        confidence=rule.get("confidence", "medium"),
        creates_task=rule.get("creates_task", True) if creates_task is None else creates_task,
        event_date=event_date,
        observed_on=firm.seen_on,
        caveat=caveat,
    )


def conflicting_duplicates(firms: list[Firm]) -> set[str]:
    """Keys that appear more than once with different content. Identical repeats are harmless."""
    seen: dict[str, dict] = {}
    bad: set[str] = set()
    for f in firms:
        d = {k: v for k, v in f.to_dict().items() if k != "seen_on"}
        if f.key in seen and seen[f.key] != d:
            bad.add(f.key)
        seen.setdefault(f.key, d)
    return bad


def _scope(meta: dict) -> set[str]:
    return {f"frn:{x}" for x in meta["frn_list"]} | {f"term:{t}" for t in meta["search_terms"]}


def _routes(meta: dict, frn: str) -> set[str]:
    """The ways this FRN could have been found under these watch settings."""
    r = {f"frn:{frn}"} if frn in meta["frn_list"] else set()
    return r | {f"term:{t}" for t in meta["found_by"].get(frn, [])}


def classify_appearance(f: Firm, prev_meta: dict | None, now_meta: dict | None) -> str:
    """'added': every way this firm was found now was NOT in the previous snapshot's watch settings, so it appeared because
    the watch list grew. 'normal': at least one way it was found was already being watched. 'unknown': settings not recorded."""
    if not prev_meta or not now_meta:
        return "unknown"
    routes = _routes(now_meta, f.source_id)
    if not routes:
        return "unknown"
    return "normal" if routes & _scope(prev_meta) else "added"


def classify_absence(f: Firm, prev_meta: dict | None, now_meta: dict | None) -> str:
    """'unwatched': every way this firm was found before has been removed from the watch settings, so it is simply not
    looked for any more. 'still_watched': one of them is still watched. 'unknown': settings not recorded."""
    if not prev_meta or not now_meta:
        return "unknown"
    routes = _routes(prev_meta, f.source_id)
    if not routes:
        return "unknown"
    return "still_watched" if routes & _scope(now_meta) else "unwatched"


def absence_kinds(previous: list[Firm], current: list[Firm], prev_meta: dict | None, now_meta: dict | None) -> dict[str, str]:
    """For live-FCA firms missing from the current snapshot: 'unwatched' (provably no longer looked for), 'dropout'
    (found by search, search is not a full list) or 'scope_unknown' (a direct lookup is missing and the settings are not recorded)."""
    now = {f.key for f in current}
    out = {}
    for f in previous:
        if f.key in now or f.discovered_via not in ("search", "frn_list"):
            continue
        c = classify_absence(f, prev_meta, now_meta)
        if c == "unwatched":
            out[f.key] = "unwatched"
        elif f.discovered_via == "search":
            out[f.key] = "dropout"
        elif c == "unknown":
            out[f.key] = "scope_unknown"
    return out


def _changes(old: Firm, f: Firm, suffix: str = "", caveat: str = "") -> list[Signal]:
    out = []
    if old.status != f.status and old.status and f.status:  # an empty status is 'unknown', never a change
        out.append(_signal("status_changed", f, f"Status changed from {old.status or 'unknown'} to {f.status or 'unknown'}.{suffix}", caveat=caveat, between=bool(suffix)))
    if old.name != f.name:
        out.append(_signal("name_changed", f, f"Name changed from {old.name} to {f.name}.{suffix}", caveat=caveat, between=bool(suffix)))
    added = sorted(set(f.permissions) - set(old.permissions))
    if added:
        out.append(_signal("permission_added", f, f"Permission added since the {'last valid observation' if suffix else 'previous snapshot'}: " + "; ".join(added) + "." + suffix, caveat=caveat, between=bool(suffix)))
    return out


def _between(ref) -> tuple[str, str]:
    """Wording for a change found by comparing a fresh return with its last valid observation (a store.LastSeen)."""
    seen = ref.firm.seen_on or f"unknown (snapshot dated {ref.snapshot_date})"
    return (f" Detected by comparing two observations: the last valid one ({seen}) and this one. The source does not say when it changed.",
            f"Detected between two observations (last valid one: {seen}), not on a known date.")


def compare(previous: list[Firm], current: list[Firm], ever_seen: set[str] | None = None,
            skip: set[str] | None = None, prev_meta: dict | None = None, now_meta: dict | None = None,
            history: dict | None = None) -> list[Signal]:
    """ever_seen: keys from older snapshots, so a firm that came back is not called new.
    skip: keys with conflicting duplicate rows, where we cannot say what changed.
    history: store.last_observations(). A firm that returns after missing one or more snapshots is compared with its last
    valid observation. The return alone is not an event (returned_to_register never creates a task); a net change is
    labelled as detected between two observations, with no event date, and goes through the usual gates."""
    if not previous:  # first run = baseline, nothing to compare yet
        return []
    skip = skip or set()
    ever_seen = ever_seen or set()
    before = {f.key: f for f in previous}
    after = {f.key: f for f in current}
    out: list[Signal] = []
    for key, f in after.items():
        if key in skip:
            continue
        old = before.get(key)
        if old is None:
            cls = classify_appearance(f, prev_meta, now_meta) if f.discovered_via in ("search", "frn_list") else "normal"
            if key in ever_seen:
                out.append(_signal("returned_to_register", f, f"{f.name} is in this snapshot again after not being in an earlier one.", creates_task=False))
                ref = (history or {}).get(key)
                if ref is not None and not ref.ambiguous:
                    suffix, caveat = _between(ref)
                    out += _changes(ref.firm, f, suffix, caveat)
            elif cls == "added":
                out.append(_signal("added_to_watch", f, f"{f.name} appeared after the watch settings were widened (FRN list or search terms). "
                                   "This does not show when it was authorised.", creates_task=False))
            elif cls == "unknown":
                out.append(_signal("new_firm", f, f"{f.name} appears in this register snapshot but not in the previous one ({f.status or 'status unknown'}). "
                                   "Appearing in our data does not show when it was authorised.",
                                   caveat=UNKNOWN_SCOPE))
            else:
                out.append(_signal("new_firm", f, f"{f.name} appears in this register snapshot but not in the previous one ({f.status or 'status unknown'}). "
                                   "Appearing in our data does not show when it was authorised."))
            continue
        out += _changes(old, f)
    for key, f in before.items():
        # A firm that was only FOUND BY SEARCH and is missing now is not evidence of removal: a search is not a full list.
        if key not in after and key not in skip and f.discovered_via != "search":
            cls = classify_absence(f, prev_meta, now_meta) if f.discovered_via == "frn_list" else "still_watched"
            if cls == "unwatched":
                continue                      # we stopped looking for it: not a removal (reported in the review queue)
            out.append(_signal("removed_from_register", f, f"{f.name} is not in this snapshot (it was in the previous one). This does not show it was removed from the register.",
                               caveat=UNKNOWN_SCOPE_REMOVAL if cls == "unknown" else ""))
    return out


def unconfirmed_absences(previous: list[Firm], current: list[Firm]) -> list[Firm]:
    """Search-discovered firms in the previous snapshot that this snapshot does not contain. No signal: review only."""
    now = {f.key for f in current}
    return [f for f in previous if f.key not in now and f.discovered_via == "search"]


def search_miss_references(previous: list[Firm], current: list[Firm], history: dict | None, now_meta: dict | None) -> list[dict]:
    """Search-found firms missing from this snapshot AND the previous one (a repeated miss), kept as last-seen references
    for review only. Never current, never fresh, never merged or routed, no signal, no expiry. A search miss is not
    evidence of removal. kind: 'search_miss' (still watched), 'unwatched' (every way it was found was removed from the
    watch settings: deliberate), or 'scope_unknown' (settings not recorded: cannot tell a miss from a deliberate change)."""
    gone = {f.key for f in current} | {f.key for f in previous}
    out = []
    for key, ref in sorted((history or {}).items()):
        f = ref.firm
        if key in gone or f.discovered_via != "search" or ref.ambiguous:
            continue
        c = classify_absence(f, ref.meta, now_meta)
        out.append({"firm": f, "snapshot_date": ref.snapshot_date,
                    "kind": {"unwatched": "unwatched", "still_watched": "search_miss"}.get(c, "scope_unknown")})
    return out


def new_entities(entities: list[Firm]) -> list[Signal]:
    """Companies House: every newly incorporated fund-like entity is a signal."""
    return [_signal("new_fund_entity", e, f"Entity {e.name} ({e.permissions[0] if e.permissions else 'type unknown'}) found in the Companies House results.", event_date=e.event_date) for e in entities]


def job_signals(jobs: list[dict], firms_by_domain: dict[str, Firm]) -> list[Signal]:
    out = []
    for j in jobs:
        firm = firms_by_domain.get(j.get("board", ""))
        name = firm.name if firm else j.get("board", "")
        s = Signal(
            type="fund_ops_job",
            firm_key=firm.key if firm else f"board:{j.get('board')}",
            firm_name=name,
            country=firm.country if firm else "",
            detail=f"Job ad: {j['title']}.",
            why_it_matters=WHY["fund_ops_job"],
            source="job_board",
            source_url=j.get("url", ""),
            confidence=RULES.get("signals", {}).get("fund_ops_job", {}).get("confidence", "medium"),
            creates_task=bool(firm),  # unmatched job ads go to review, not to sellers
        )
        out.append(s)
    return out
