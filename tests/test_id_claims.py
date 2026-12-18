"""Every source ID and every conflicting claim is kept, with provenance. A contested ID is assigned to nobody.
DECISION (user): the broad clash guard stays; company IDs are needed, so they must never be silently dropped or given away.
All data is SYNTHETIC."""
from __future__ import annotations
import json
import random
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402

import run  # noqa: E402
from engine import store  # noqa: E402
from engine.crm import hubspot  # noqa: E402
from engine.model import Firm  # noqa: E402
from engine.trust import match  # noqa: E402


def F(i, ch="", site="", seen="2026-12-01", source="fca_register"):
    return Firm(source=source, id_type="fca_frn", source_id=str(i), name=f"Synthetic {i} Ltd", country="GB", status="Authorised",
                ch_number=ch, website=site, seen_on=seen, origin="live")


def CH(number, site="", seen="2026-12-02"):
    return Firm(source="companies_house", id_type="ch_number", source_id=number, name=f"Synthetic Co {number}", country="GB",
                ch_number=number, website=site, seen_on=seen, origin="live")


def claims_of(res, key):
    return [(r.canonical_id, c) for r in res.records.values() for c in r.claims if c["key"] == key]


def test_both_company_number_claims_are_kept_with_provenance_and_assigned_to_nobody():
    res = match.build([F(1, ch="OC1", seen="2026-12-01"), F(2, ch="OC1", seen="2026-12-03")])
    got = claims_of(res, "ch_number:OC1")
    assert sorted((cid, c["source_id"], c["seen_on"], c["status"]) for cid, c in got) == [
        ("fca_frn:1", "1", "2026-12-01", "contested"), ("fca_frn:2", "2", "2026-12-03", "contested")]
    assert all(c["origin"] == "live" and c["firm_name"] and c["source"] == "fca_register" for _, c in got)
    assert all("ch_number" not in r.ids for r in res.records.values())
    assert match.resolve(res, "ch_number:OC1") == "ch_number:OC1"


def test_a_company_record_for_the_contested_number_is_kept_whole_not_dropped():
    res = match.build([F(1, ch="OC1"), F(2, ch="OC1"), CH("OC1")])
    assert len(res.records) == 2 and len(res.unassigned) == 1
    u = res.unassigned[0]
    assert u["firm"]["source"] == "companies_house" and u["firm"]["source_id"] == "OC1" and u["firm"]["seen_on"] == "2026-12-02"
    assert {c["key"]: c["status"] for c in u["claims"]} == {"ch_number:OC1": "contested"}
    assert any("not added to any record" in r["reason"] for r in res.review)


def test_third_firm_with_a_contested_number_keeps_its_claim_and_its_own_ids():
    res = match.build([F(1, ch="OC1"), F(2, ch="OC1"), F(3, ch="OC1")])
    assert len(res.records) == 3
    assert [c["status"] for _, c in claims_of(res, "ch_number:OC1")] == ["contested"] * 3
    assert all("ch_number" not in r.ids for r in res.records.values())
    assert any("claims an identifier that is contested" in r["reason"] and r["firm"]["ids"]["fca_frn"] == "3" for r in res.review)


def test_a_later_firm_cannot_hand_a_record_a_different_company_number():
    """A claimed OC1 (now contested). A later firm that matches A by domain but carries OC7 must not merge into A."""
    res = match.build([F(1, ch="OC1", site="https://a.example"), F(2, ch="OC1"), CH("OC7", site="https://a.example")])
    assert len(res.records) == 3
    assert res.records["fca_frn:1"].ids.get("ch_number") is None
    assert [c["key"] for c in res.records["fca_frn:1"].claims if c["id_type"] == "ch_number"] == ["ch_number:OC1"]


def test_group_domain_is_assigned_to_nobody_and_both_claims_are_kept():
    res = match.build([F(1, site="https://group.example"), F(2, site="https://www.group.example")])
    assert "domain:group.example" in res.contested and "domain:group.example" not in res.index
    assert all("domain" not in r.ids for r in res.records.values())
    assert len(claims_of(res, "domain:group.example")) == 2


def test_an_id_held_by_another_record_is_recorded_as_held_elsewhere_not_dropped():
    res = match.build([F(1, ch="OC1"), F(2, site="https://group.example"), CH("OC1", site="https://group.example")])
    c = next(c for _, c in claims_of(res, "domain:group.example") if c["source"] == "companies_house")
    assert c["status"] == "held_elsewhere" and c["held_by"] == "fca_frn:2"
    assert res.records["fca_frn:1"].ids["ch_number"] == "OC1"       # uncontested ids are assigned as before


def test_claims_report_lists_everything_that_is_not_plainly_held():
    res = match.build([F(1, ch="OC1"), F(2, ch="OC1"), CH("OC1"), F(9)])
    rep = match.id_claims_report(res)
    assert rep["contested_ids"] == ["ch_number:OC1"]
    assert {r["record"] for r in rep["records"]} == {"fca_frn:1", "fca_frn:2"} and len(rep["unassigned"]) == 1


def test_pipeline_writes_id_claims_json_and_never_sends_contested_ids(tmp_path, monkeypatch):
    d = tmp_path / "d"
    for day in ("2026-12-07", "2026-12-14"):
        store.save_snapshot("fca_register", [F(1, ch="OC1"), F(2, ch="OC1", site="https://x.example")], on=day, root=d)
    ch = [CH("OC1")]
    run.pipeline(ch, [], [], as_of=date(2026, 12, 14), mode="live", data_dir=d, out_dir=tmp_path / "o")
    rep = json.loads((tmp_path / "o" / "id_claims.json").read_text())
    assert rep["contested_ids"] == ["ch_number:OC1"] and len(rep["unassigned"]) == 1
    # the company record for the contested number produced no task
    assert json.loads((tmp_path / "o" / "hubspot_plan.json").read_text()) == []


def test_hubspot_company_properties_do_not_change_and_plan_shows_claims(monkeypatch, tmp_path):
    from types import SimpleNamespace as NS
    res = match.build([F(1, ch="OC1"), F(2, ch="OC1")])
    rec = res.records["fca_frn:1"]
    sig = NS(type="status_changed", detail="d", source_url="u", firm_name="n", why_it_matters="w", confidence="high",
             event_date="", observed_on="", detected_on="2026-12-14")
    op = hubspot.plan([{"record": rec, "signal": sig, "owner": "o", "gates": {"passed": True}}])[0]
    assert {"key": "ch_number:OC1", "status": "contested", "source": "fca_register", "source_id": "1"} in op["company"]["id_claims"]
    made = []
    monkeypatch.setenv("HUBSPOT_TOKEN", "fake")
    monkeypatch.setenv("HUBSPOT_WRITE", "true")
    monkeypatch.setattr(hubspot, "_find_company", lambda r: None)
    monkeypatch.setattr(hubspot, "_create_company", lambda props: made.append(props) or "c")
    monkeypatch.setattr(hubspot, "_create_task", lambda *a: "t")
    hubspot.push([op], tmp_path / "o", tmp_path / "d")
    assert set(made[0]) == {"name", "regulator_id", "country", "domain"} and made[0]["domain"] == ""   # claims are local only


# ---------- property: no source id is ever silently lost; claims do not depend on input order ----------

def _random(rng):
    out = []
    for _ in range(rng.randint(2, 20)):
        i = rng.randint(1, 8)
        if rng.random() < 0.7:
            out.append(F(i, ch=rng.choice(["", f"OC{rng.randint(1, 5)}"]), site=rng.choice(["", f"https://w{rng.randint(1, 3)}.example"]),
                         seen=rng.choice(["2026-12-01", "2026-12-05"])))
        else:
            out.append(CH(f"OC{rng.randint(1, 5)}", site=rng.choice(["", f"https://w{rng.randint(1, 3)}.example"])))
    return out


@pytest.mark.parametrize("seed", range(300))
def test_every_source_id_is_kept_somewhere_and_claims_are_order_independent(seed):
    rng = random.Random(seed)
    firms = _random(rng)
    res = match.build(firms)
    kept = {(c["key"], c["source"], c["source_id"]) for r in res.records.values() for c in r.claims}
    kept |= {(c["key"], c["source"], c["source_id"]) for u in res.unassigned for c in u["claims"]}
    for f in firms:
        for t, v in match._ids_of(f).items():
            assert (f"{t}:{v}", f.source, f.source_id) in kept, (f.key, t, v)       # nothing silently discarded
    # a contested id is assigned to nobody
    assert all(k not in res.index or res.records[res.index[k]].canonical_id == k for k in res.contested)
    assert all(r.ids.get(k.split(":", 1)[0]) != k.split(":", 1)[1] for k in res.contested for r in res.records.values() if r.canonical_id != k)
    shuffled = firms[:]
    rng.shuffle(shuffled)
    sig = lambda x: sorted((r.canonical_id, c["key"], c["source"], c["source_id"], c["status"]) for r in x.records.values() for c in r.claims)
    assert sig(res) == sig(match.build(shuffled))
