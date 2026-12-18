"""Layer 4: the right person and a verified email.

PLACEHOLDER in the prototype. In the real system this runs a Clay waterfall
plus Cognism for verified European contacts, after they win the test.
Personal data only from providers with a clear GDPR basis. No LinkedIn scraping.
"""

from __future__ import annotations

TARGET_ROLES = ["CFO", "COO", "Head of Fund Operations", "Head of Finance"]


def find_contacts(record) -> list[dict]:
    return [{"role": r, "name": None, "email": None, "verified": False, "provider": "not connected (placeholder)"} for r in TARGET_ROLES[:2]]
