"""Loads config files and environment variables in one place."""

from __future__ import annotations
import os
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
OUT = ROOT / "out"
FIXTURES = ROOT / "fixtures"

try:  # optional: read .env if python-dotenv is installed
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
except ImportError:
    pass


def load_yaml(name: str) -> dict:
    with open(ROOT / "config" / name, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


RULES = load_yaml("rules.yaml")
WATCHLIST = load_yaml("watchlist.yaml")


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def owner_for(country: str) -> str:
    owners = RULES.get("owners", {})
    return owners.get(country or "", owners.get("default", "GTM review queue"))
