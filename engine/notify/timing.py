"""How a signal's timing is shown to a seller. One place, used by the brief and the HubSpot task.

Three different dates, never mixed up:
  event date    when the thing happened, ONLY if the source says so. Empty = unknown.
  observed on   the day the source last returned the record (evidence the record is current).
  detected on   the day OUR run found the change.
Observed and detected dates say nothing about when the event happened, so they are never shown as, or
turned into, an event date. With no event date we say so and make no claim about recency or urgency.
There is no maximum age rule: this module shows dates, it does not judge them."""

from __future__ import annotations

# Date-free wording used for EVERY task. No 'new', 'now', 'recent', 'this week', 'just'.
NEUTRAL_WHY = {
    "new_firm": "A firm that was not in our previous register snapshot. Check when it was authorised before you rely on timing.",
    "status_changed": "The regulatory status differs from our previous snapshot. A status change can go with extra funds, restructuring or a change of providers.",
    "permission_added": "A permission that was not in our previous snapshot. It may point to an additional activity or fund type.",
    "new_fund_entity": "A fund vehicle found in the Companies House results. A fund needs fund operations from day one.",
    "returned_to_register": "Seen in an earlier snapshot, absent from a later one, present in this one. Check the record.",
    "fund_ops_job": "A fund operations job ad is listed. It may point to a fund or team that is growing or changing.",
}

# Used instead of NEUTRAL_WHY when a firm came back and was compared with its last valid observation, which can be older
# than the previous snapshot. Same date-free rule: it says when it was compared, never that anything just happened.
BETWEEN = "last_valid_observation"
NEUTRAL_WHY_BETWEEN = {
    "status_changed": "The regulatory status differs from the last valid observation of this firm, which can come from an earlier snapshot than the one before this run. The source does not say when it changed. A status change can go with extra funds, restructuring or a change of providers.",
    "permission_added": "A permission that was not in the last valid observation of this firm, which can come from an earlier snapshot than the one before this run. The source does not say when it was added. It may point to an additional activity or fund type.",
    "name_changed": "The name differs from the last valid observation of this firm, which can come from an earlier snapshot than the one before this run. It may be a rebrand or restructuring. Check the record and the contacts.",
}

UNKNOWN_EVENT = "unknown (the source does not say when this happened)"


def event_known(s) -> bool:
    return bool(getattr(s, "event_date", ""))


WHY_LABEL = "Why it matters"
CONFIDENCE_LABEL = "How sure we are in the data (not urgency)"


def why_label(s) -> str:
    """Same label for dated and undated events. Timing is shown only by the date lines, never by this label:
    with no maximum age defined we cannot call any event 'now'."""
    return WHY_LABEL


def why_text(s) -> str:
    """Same date-free wording for dated and undated events, so an old event never reads as current."""
    if getattr(s, "compared_with", "") == BETWEEN and s.type in NEUTRAL_WHY_BETWEEN:
        return NEUTRAL_WHY_BETWEEN[s.type]
    return NEUTRAL_WHY.get(s.type, s.why_it_matters)


def lines(s) -> list[str]:
    """Plain lines, same text in the brief and in the HubSpot task."""
    return [
        f"Event date: {s.event_date if event_known(s) else UNKNOWN_EVENT}",
        f"Last returned by the source: {s.observed_on or 'unknown'}",
        f"Found by our run on: {s.detected_on}",
    ]


def as_dict(s) -> dict:
    return {"event_date": s.event_date or None, "event_date_known": event_known(s),
            "observed_on": s.observed_on or None, "detected_on": s.detected_on}


# Display names for signal types. The type key stays as configured (config/rules.yaml). These labels never claim that a firm
# or entity is newly registered: a search result or a snapshot difference does not show that.
SIGNAL_LABELS = {
    "new_firm": "firm first seen in register data",
    "added_to_watch": "firm found after the watch settings changed",
    "status_changed": "regulatory status changed",
    "permission_added": "permission added since previous snapshot",
    "name_changed": "name changed",
    "removed_from_register": "not in this register snapshot",
    "returned_to_register": "firm seen again after an absence",
    "new_fund_entity": "entity found in Companies House results",
    "fund_ops_job": "fund operations job ad",
}


LABEL_BETWEEN = {"permission_added": "permission added since last valid observation"}


def label(s) -> str:
    if getattr(s, "compared_with", "") == BETWEEN and s.type in LABEL_BETWEEN:
        return LABEL_BETWEEN[s.type]
    return SIGNAL_LABELS.get(s.type, s.type.replace("_", " "))


def caution_lines(s) -> list[str]:
    return [f"Caution: {s.caveat}"] if getattr(s, "caveat", "") else []
