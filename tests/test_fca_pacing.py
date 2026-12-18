"""FCA request pacing and stop-on-throttle. Offline only: no network, no real sleeping, no credentials.
Responses are SYNTHETIC stand-ins; their shape is NOT the real FCA schema (unverified).
The limiter is per process: these tests make NO claim about other processes or clients sharing an account."""
from __future__ import annotations
import inspect
import json
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402
import requests  # noqa: E402

import run  # noqa: E402
from engine import store  # noqa: E402
from engine.model import Firm  # noqa: E402
from engine.sources import companies_house, fca, ratelimit  # noqa: E402
from engine.sources.errors import FetchStopped, IncompleteFetch  # noqa: E402
from engine.sources.ratelimit import SlidingWindowLimiter  # noqa: E402


class Clock:
    def __init__(self):
        self.t = 0.0
        self.slept = []

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.slept.append(s)
        self.t += s


def mk(max_attempts=40, window=10.0):
    c = Clock()
    return SlidingWindowLimiter(max_attempts, window, clock=c, sleeper=c.sleep), c


# ---------- limiter ----------

def test_forty_attempts_in_one_window_do_not_wait_and_the_forty_first_does():
    lim, c = mk()
    for _ in range(40):
        lim.acquire()
    assert c.slept == [] and lim.attempts == 40
    lim.acquire()
    assert len(c.slept) == 1 and abs(c.slept[0] - 10.001) < 1e-9 and lim.attempts == 41


def test_window_edge_is_conservative_exactly_ten_seconds_still_counts():
    lim, c = mk(max_attempts=2)
    lim.acquire(); lim.acquire()
    c.t = 10.0                        # exactly at the edge: the old attempts still count
    lim.acquire()
    assert c.slept and c.t > 10.0     # had to wait past the edge
    lim2, c2 = mk(max_attempts=2)
    lim2.acquire(); lim2.acquire()
    c2.t = 10.002                     # strictly past the window: no wait
    lim2.acquire()
    assert c2.slept == []


def test_sliding_not_fixed_window():
    lim, c = mk(max_attempts=3)
    lim.acquire(); c.t = 4; lim.acquire(); c.t = 8; lim.acquire()
    c.t = 10.5                         # only the first attempt (t=0) has left the window
    lim.acquire()
    assert c.slept == []
    lim.acquire()                      # window now holds t=4, 8, 10.5: must wait for t=4 to expire
    assert c.t > 14.0


def test_default_is_forty_and_configuration_can_only_lower_it(monkeypatch):
    assert ratelimit.DEFAULT_MAX_ATTEMPTS == 40 < ratelimit.HANDBOOK_LIMIT == 50 and ratelimit.WINDOW_SECONDS == 10.0
    assert ratelimit.max_attempts_from("5") == 5 and ratelimit.max_attempts_from("40") == 40
    for raw in ("", "abc", "0", "-3", "41", "50", "1000", "4.5"):
        assert ratelimit.max_attempts_from(raw) == 40
    for bad in (0, -1, 41, 50, True, 2.5):
        with pytest.raises(ValueError):
            SlidingWindowLimiter(bad)
    monkeypatch.setenv("FCA_MAX_REQUESTS_PER_10S", "7")
    assert fca._limiter().max_attempts == 7
    fca._LIMITER = None
    monkeypatch.setenv("FCA_MAX_REQUESTS_PER_10S", "500")
    assert fca._limiter().max_attempts == 40


def test_default_limiter_uses_a_monotonic_clock_and_time_sleep(monkeypatch):
    import time
    assert SlidingWindowLimiter().__dict__["_clock"] is time.monotonic
    slept = []
    monkeypatch.setattr(time, "sleep", lambda s: slept.append(s))
    t = [0.0]
    lim = SlidingWindowLimiter(1, clock=lambda: t[0])
    lim.acquire()
    t[0] = 1.0
    # second attempt must sleep via time.sleep (looked up at call time); advance the clock when it does
    monkeypatch.setattr(time, "sleep", lambda s: (slept.append(s), t.__setitem__(0, t[0] + s)))
    lim.acquire()
    assert slept and slept[0] > 8.9


# ---------- every attempt is counted before it is sent ----------

class Resp:
    def __init__(self, status=200, data=None):
        self.status_code, self._data = status, data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))

    def json(self):
        return {"Data": self._data if self._data is not None else []}


def _wire(monkeypatch, handler, max_attempts=40):
    """Replaces requests.get with `handler(path)` and gives the module a controllable limiter."""
    lim, clock = mk(max_attempts)
    fca._LIMITER = lim
    calls = []

    def fake_get(url, headers=None, params=None, timeout=None):
        calls.append(url.replace(fca.BASE, ""))
        assert lim.attempts == len(calls), "the attempt must be counted before the request is sent"
        return handler(url.replace(fca.BASE, ""))
    monkeypatch.setattr(fca.requests, "get", fake_get)
    return lim, calls


def test_failures_and_timeouts_count_as_attempts(monkeypatch):
    def handler(path):
        if path.endswith("/1"):
            raise requests.Timeout("slow")
        return Resp(404)
    lim, calls = _wire(monkeypatch, handler)
    with pytest.raises(requests.Timeout):
        fca._get("/Firm/1")
    with pytest.raises(requests.HTTPError):
        fca._get("/Firm/2")
    assert lim.attempts == 2 == len(calls)


def test_every_lookup_is_counted_two_per_frn(monkeypatch):
    lim, calls = _wire(monkeypatch, lambda p: Resp(200, [{"Organisation Name": "Synthetic"}]))
    monkeypatch.setitem(fca.WATCHLIST, "fca", {"firm_reference_numbers": ["1", "2", "3"], "search_terms": []})
    fca.fetch()
    assert lim.attempts == len(calls) == 6


def test_a_run_over_the_cap_waits_instead_of_bursting(monkeypatch):
    lim, calls = _wire(monkeypatch, lambda p: Resp(200, [{"Organisation Name": "Synthetic"}]), max_attempts=4)
    monkeypatch.setitem(fca.WATCHLIST, "fca", {"firm_reference_numbers": ["1", "2", "3"], "search_terms": []})
    fca.fetch()                                   # 6 attempts, cap 4 per 10 s
    clock = lim._clock
    assert len(calls) == 6 and clock.t > 10.0 and clock.slept


# ---------- 429 / 5xx stop the fetch immediately ----------

@pytest.mark.parametrize("status", [429, 500, 502, 503, 599])
def test_throttle_or_server_error_stops_at_once_without_retry_or_more_frns(monkeypatch, status):
    def handler(path):
        return Resp(status) if path == "/Firm/2" else Resp(200, [{"Organisation Name": "Synthetic " + path[-1]}])
    lim, calls = _wire(monkeypatch, handler)
    monkeypatch.setitem(fca.WATCHLIST, "fca", {"firm_reference_numbers": ["1", "2", "3", "4"], "search_terms": []})
    with pytest.raises(FetchStopped) as ei:
        fca.fetch()
    e = ei.value
    assert isinstance(e, IncompleteFetch) and e.status_code == status
    assert calls == ["/Firm/1", "/Firm/1/Permissions", "/Firm/2"]          # no retry, FRNs 3 and 4 never asked
    assert [f.source_id for f in e.partial] == ["1"]
    assert e.details["http_status"] == status and e.details["retried"] is False
    assert e.details["frns_not_attempted"] == ["3", "4"] and e.details["frn_in_progress"] == "2"


def test_throttle_on_the_permissions_call_is_not_downgraded_to_a_skippable_problem(monkeypatch):
    lim, calls = _wire(monkeypatch, lambda p: Resp(429) if p.endswith("/Permissions") else Resp(200, [{"Organisation Name": "S"}]))
    monkeypatch.setitem(fca.WATCHLIST, "fca", {"firm_reference_numbers": ["1", "2"], "search_terms": []})
    with pytest.raises(FetchStopped):
        fca.fetch()
    assert calls == ["/Firm/1", "/Firm/1/Permissions"]


def test_throttle_during_search_stops_before_any_firm_lookup(monkeypatch):
    lim, calls = _wire(monkeypatch, lambda p: Resp(429))
    monkeypatch.setitem(fca.WATCHLIST, "fca", {"firm_reference_numbers": ["1"], "search_terms": ["a", "b"]})
    with pytest.raises(FetchStopped):
        fca.fetch()
    assert calls == ["/Search"]


def test_other_client_errors_keep_their_existing_behaviour(monkeypatch):
    lim, calls = _wire(monkeypatch, lambda p: Resp(404))
    with pytest.raises(requests.HTTPError):
        fca._get("/Firm/1")


def test_no_secrets_or_urls_in_the_stop_message(monkeypatch):
    monkeypatch.setenv("FCA_API_KEY", "SECRETKEY123")
    monkeypatch.setenv("FCA_API_EMAIL", "who@example.test")
    _wire(monkeypatch, lambda p: Resp(429))
    with pytest.raises(FetchStopped) as ei:
        fca._get("/Firm/9")
    blob = str(ei.value) + json.dumps(ei.value.details)
    assert "SECRETKEY123" not in blob and "who@example.test" not in blob and "://" not in blob


# ---------- run level: nothing saved, good snapshot untouched, other providers unaffected ----------

def _firm(i, source="fca_register", id_type="fca_frn", origin="live"):
    return Firm(source=source, id_type=id_type, source_id=str(i), name=f"Synthetic {i}", country="GB",
                seen_on="2026-12-01" if origin == "live" else "", origin=origin)


def test_throttled_fca_run_keeps_the_good_snapshot_byte_identical_and_keeps_other_providers(monkeypatch, tmp_path):
    good = store.save_snapshot("fca_register", [_firm(1), _firm(2)], on="2026-12-07", root=tmp_path)
    before = good.read_bytes()
    lim, calls = _wire(monkeypatch, lambda p: Resp(429) if p == "/Firm/2" else Resp(200, [{"Organisation Name": "S"}]))
    monkeypatch.setitem(fca.WATCHLIST, "fca", {"firm_reference_numbers": ["1", "2", "3"], "search_terms": []})
    monkeypatch.setattr(run.fca, "check_status", lambda: (True, "ok"))
    monkeypatch.setattr(run.cssf, "fetch", lambda: [_firm("L1", "cssf_register", "cssf_id", "export")])
    monkeypatch.setattr(run.companies_house, "check_status", lambda: (False, "missing"))
    monkeypatch.setattr(run.jobs, "fetch", lambda: [])
    out = run.fetch_live(tmp_path)
    assert "fca" not in out[3] and "cssf" in out[3]                      # CSSF is independent of the FCA stop
    assert good.read_bytes() == before and [p.name for p in good.parent.iterdir()] == ["2026-12-07.json"]
    assert len(list((tmp_path / "snapshots" / "cssf_register").glob("*.json"))) == 1
    q = list((tmp_path / "quarantine" / "fca_register").glob("*.json"))
    assert len(q) == 1 and "FetchStopped" in q[0].read_text()
    assert calls == ["/Firm/1", "/Firm/1/Permissions", "/Firm/2"]


def test_only_the_fca_module_uses_the_fca_limiter():
    assert "ratelimit" not in inspect.getsource(companies_house)
    assert "ratelimit" in inspect.getsource(fca)
