"""Layer 3: fund details (size, fundraising history).

PLACEHOLDER in the prototype. In the real system this calls Dealroom, and
PitchBook only if it wins the test on accounts bunch already knows.
Only called for firms that have a signal, to keep cost down.
"""

from __future__ import annotations


def enrich(record) -> dict:
    return {"fund_size": None, "last_fundraise": None, "provider": "not connected (placeholder)"}
