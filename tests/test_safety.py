"""Safety tests: dry run must never touch the network, and the FCA parser must not crash."""
from __future__ import annotations
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

from engine.crm import hubspot  # noqa: E402
from engine.sources import fca  # noqa: E402

OPS = [{"company": {"regulator_id": "fca_frn:1", "name": "X (example)", "country": "GB", "domain": ""},
        "task": {"owner": "AE UK", "subject": "s", "body": "b", "priority": "HIGH"}}]


def _no_network(*a, **k):
    raise AssertionError("network call attempted during dry run")


@pytest.mark.parametrize("write", ["", "false", "FALSE", "yes", "1"])
def test_hubspot_does_not_write_unless_exactly_true(monkeypatch, tmp_path, write):
    monkeypatch.setenv("HUBSPOT_TOKEN", "fake-token-for-test")
    monkeypatch.setenv("HUBSPOT_WRITE", write)
    monkeypatch.setattr(hubspot, "OUT", tmp_path)
    monkeypatch.setattr(hubspot.requests, "post", _no_network)
    monkeypatch.setattr(hubspot.requests, "get", _no_network)
    assert hubspot.push(OPS).startswith("dry run")


def test_hubspot_write_true_without_token_is_still_dry_run(monkeypatch, tmp_path):
    monkeypatch.setenv("HUBSPOT_TOKEN", "")
    monkeypatch.setenv("HUBSPOT_WRITE", "true")
    monkeypatch.setattr(hubspot, "OUT", tmp_path)
    monkeypatch.setattr(hubspot.requests, "post", _no_network)
    assert hubspot.push(OPS).startswith("dry run")


def test_fca_parser_on_synthetic_response(monkeypatch):
    """SYNTHETIC response shaped like our guess of the FCA API. TO VERIFY against a real saved response."""
    def fake_get(path, params=None):
        if path.endswith("/Permissions"):
            return [{"Permission": "Managing an AIF"}]
        return [{"Organisation Name": "Test Firm (example)", "Status": "Authorised", "Companies House Number": "OC9"}]
    monkeypatch.setattr(fca, "_get", fake_get)
    f = fca.get_firm("123456")
    assert f.key == "fca_frn:123456" and f.permissions == ["Managing an AIF"] and f.ch_number == "OC9"
    assert f.source_url.endswith("123456")


def test_live_fetch_only_proceeds_on_a_real_ok(monkeypatch, tmp_path):
    """Regression: the old check was `"ok" in message`, which matched error text like 'invalid token'."""
    import run
    monkeypatch.setattr(run.fca, "fetch", _no_network)
    monkeypatch.setattr(run.companies_house, "fetch", _no_network)
    monkeypatch.setattr(run.cssf, "fetch", lambda: [])
    monkeypatch.setattr(run.jobs, "fetch", lambda: [])
    monkeypatch.setattr(run.fca, "check_status", lambda: (False, "error: HTTPError"))
    monkeypatch.setattr(run.companies_house, "check_status", lambda: (False, "error: HTTPError"))
    assert run.fetch_live(tmp_path)[3] == set()  # no source usable; would raise if it tried to fetch
