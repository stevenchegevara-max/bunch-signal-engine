"""Layer 2 signal source: fund operations job ads on public job boards.

A manager hiring a Head of Fund Operations or a Fund Accountant is likely
launching or growing a fund. We read public job board feeds only.
"""

from __future__ import annotations
import requests

from ..settings import WATCHLIST

FEEDS = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{b}/jobs",
    "lever": "https://api.lever.co/v0/postings/{b}?mode=json",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{b}",
}


def _titles(kind: str, board: str) -> list[tuple[str, str]]:
    r = requests.get(FEEDS[kind].format(b=board), timeout=20)
    r.raise_for_status()
    body = r.json()
    if kind == "greenhouse":
        return [(j.get("title", ""), j.get("absolute_url", "")) for j in body.get("jobs", [])]
    if kind == "lever":
        return [(j.get("text", ""), j.get("hostedUrl", "")) for j in body]
    return [(j.get("title", ""), j.get("jobUrl", "")) for j in body.get("jobs", [])]


def matching_jobs(titles: list[tuple[str, str]], keywords: list[str]) -> list[dict]:
    kws = [k.lower() for k in keywords]
    return [{"title": t, "url": u} for t, u in titles if any(k in t.lower() for k in kws)]


def fetch() -> list[dict]:
    """Returns [{board, title, url}] for fund ops style roles."""
    cfg = WATCHLIST.get("jobs", {})
    out = []
    for kind in FEEDS:
        for board in cfg.get(kind, []):
            try:
                for job in matching_jobs(_titles(kind, board), cfg.get("title_keywords", [])):
                    out.append({"board": board, **job})
            except requests.RequestException:
                continue  # one broken board should not stop the run
    return out
