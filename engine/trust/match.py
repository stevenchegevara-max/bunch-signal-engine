"""Trust layer: one record per firm, with rules the whole team can read.

Rules (from config/rules.yaml):
  - one canonical ID per firm, by id_priority
  - merge ONLY on an exact ID match, never on a name alone
  - a name-only match goes to the review list
  - when sources disagree, source_priority decides; the losing value is kept
"""

from __future__ import annotations
import json
import re
from dataclasses import dataclass, field

from ..model import Firm
from ..settings import RULES

LEGAL_WORDS = r"\b(ltd|limited|llp|lp|plc|gmbh|sarl|s\.a\.r\.l|sa|scsp|scs|partners|partnership)\b"


def normalise_name(name: str) -> str:
    n = re.sub(r"\(example\)", " ", name.lower())
    n = re.sub(r"[^a-z0-9 ]", " ", n)
    n = re.sub(r"\bs a r l\b|\bs a\b", " ", n)
    n = re.sub(LEGAL_WORDS, " ", n)
    return " ".join(n.split())


def domain_of(url: str) -> str:
    d = re.sub(r"^https?://", "", (url or "").lower()).split("/")[0]
    return d[4:] if d.startswith("www.") else d


def _rank(source: str) -> int:
    order = RULES.get("source_priority", [])
    return order.index(source) if source in order else len(order)


@dataclass
class Record:
    canonical_id: str
    ids: dict = field(default_factory=dict)        # id_type -> value
    values: dict = field(default_factory=dict)     # field -> (value, source)
    history: list = field(default_factory=list)    # losing values, kept
    sources: set = field(default_factory=set)
    observations: list = field(default_factory=list)  # raw seen_on of every merged source record
    claims: list = field(default_factory=list)     # EVERY id a source record asserted for this firm, with provenance and status

    def set(self, fld: str, value: str, source: str):
        if not value:
            return
        cur = self.values.get(fld)
        if cur is None:
            self.values[fld] = (value, source)
        elif cur[0] != value:
            if _rank(source) < _rank(cur[1]):
                self.history.append({"field": fld, "value": cur[0], "source": cur[1], "replaced_by": source})
                self.values[fld] = (value, source)
            else:
                self.history.append({"field": fld, "value": value, "source": source, "kept": cur[1]})

    def get(self, fld: str) -> str:
        return self.values.get(fld, ("", ""))[0]


@dataclass
class MatchResult:
    records: dict = field(default_factory=dict)    # canonical_id -> Record
    review: list = field(default_factory=list)     # possible duplicates for a human
    index: dict = field(default_factory=dict)      # "id_type:value" -> canonical_id
    contested: set = field(default_factory=set)    # id keys claimed by clashing firms: assigned to nobody, never used to merge or route
    unassigned: list = field(default_factory=list) # source records that joined no record: kept whole, with every id they claimed


def _ids_of(f: Firm) -> dict:
    ids = {f.id_type: f.source_id}
    if f.ch_number:
        ids["ch_number"] = f.ch_number
    if f.website:
        ids["domain"] = domain_of(f.website)
    return ids


def _canonical(ids: dict) -> str:
    for t in RULES.get("id_priority", []):
        if ids.get(t):
            return f"{t}:{ids[t]}"
    k, v = next(iter(ids.items()))
    return f"{k}:{v}"


def _id_rank(id_type: str) -> int:
    order = RULES.get("id_priority", [])
    return order.index(id_type) if id_type in order else len(order)


def _claim(f: Firm) -> dict:
    """What this source record asserted, kept so a rejected claim can be traced."""
    return {"source": f.source, "ids": _ids_of(f), "name": f.name, "seen_on": f.seen_on, "origin": f.origin}


def _claim_entry(f: Firm, t: str, v: str, status: str, **extra) -> dict:
    return {"key": f"{t}:{v}", "id_type": t, "value": v, "source": f.source, "source_id": f.source_id, "firm_name": f.name,
            "seen_on": f.seen_on, "origin": f.origin, "status": status, **extra}


def _contest(res: MatchResult, key: str, why: str) -> None:
    """An id claimed by clashing firms belongs to nobody. Every claim stays, marked contested, with provenance."""
    res.contested.add(key)
    t, v = key.split(":", 1)
    for rec in res.records.values():
        for c in rec.claims:
            if c["key"] == key:
                c["status"], c["reason"] = "contested", why
        if rec.ids.get(t) == v and rec.canonical_id != key:   # a record's own canonical id cannot be taken from it
            del rec.ids[t]
    # the index may point at the key even when the record shows another value of that type (a firm can have several
    # domains and `ids` shows the first), so always unassign it. Only a record's own canonical id stays resolvable.
    holder = res.index.get(key)
    if holder is not None and holder != key:
        del res.index[key]


def build(firms: list[Firm]) -> MatchResult:
    """One record per firm. Merge ONLY on an exact ID match, and never when it would join two firms that
    claim DIFFERENT values of the same ID type (for example two FRNs, or two company numbers).

    - A clash is sent to review and both identities stay separate.
    - An identifier claimed by clashing firms is 'contested': assigned to NO record, never used to merge or route.
    - EVERY id a source record claims is kept in its record's `claims` with source, date, origin and a status
      (held, contested, held_elsewhere). A record that joins nothing is kept whole in `unassigned`.
    - A firm whose IDs touch two or more existing records is never used to bridge them; it joins at most one.
    - An existing ID mapping is never overwritten.
    Domain is the weakest ID and may differ between records of one firm, so it is not a clash by itself.
    Input order does not matter: firms are processed in a fixed order."""
    res = MatchResult()
    by_name: dict[str, str] = {}
    contested = res.contested
    # most trusted sources first, then a fixed order, so the result does not depend on input order
    for f in sorted(firms, key=lambda x: (_rank(x.source), _id_rank(x.id_type), x.id_type, x.source_id, json.dumps(x.to_dict(), sort_keys=True))):
        ids = _ids_of(f)
        hits: list[tuple[str, list[str]]] = []          # (record id, the id keys that led to it)
        for t, v in sorted(ids.items(), key=lambda kv: _id_rank(kv[0])):
            k = f"{t}:{v}"
            cid = res.index.get(k)
            if cid is None or k in contested:
                continue
            for h in hits:
                if h[0] == cid:
                    h[1].append(k)
                    break
            else:
                hits.append((cid, [k]))

        chosen, notes, newly = None, [], []
        for cid, via in hits:
            rec = res.records[cid]
            claimed = lambda t: {c["value"] for c in rec.claims if c["id_type"] == t}
            clash = [t for t, v in ids.items() if t != "domain" and claimed(t) and v not in claimed(t)]
            if clash:
                newly.append((via, f"different {', '.join(clash)} values share this identifier"))
                notes.append({"reason": f"different {', '.join(clash)} values share an identifier: not merged, kept separate",
                              "shared_id": via[0], "a": cid, "name": f.name, "firm": _claim(f),
                              "held_by_a": {c["id_type"]: c["value"] for c in rec.claims}})
            elif chosen is None:
                chosen = cid
            else:
                notes.append({"reason": "this firm touches two existing records: not used to link them, kept separate",
                              "shared_id": via[0], "a": chosen, "b": cid, "name": f.name, "firm": _claim(f)})
        pre_contested = [f"{t}:{v}" for t, v in ids.items() if f"{t}:{v}" in contested]
        for via, why in newly:
            for k in via:
                _contest(res, k, why)

        if chosen is not None:
            rec = res.records[chosen]
        else:
            free = {t: v for t, v in ids.items() if f"{t}:{v}" not in contested and f"{t}:{v}" not in res.index}
            if not free:
                notes.append({"reason": "every identifier of this firm is already held by other records or contested: not added to any record",
                              "name": f.name, "firm": _claim(f)})
                res.unassigned.append({"firm": f.to_dict(), "claims": [_claim_entry(f, t, v, "contested" if f"{t}:{v}" in contested else "held_elsewhere",
                                                                                     held_by=res.index.get(f"{t}:{v}")) for t, v in ids.items()]})
                res.review.extend(notes)
                continue
            cid = _canonical(free)
            rec = res.records.setdefault(cid, Record(canonical_id=cid))
            nn = normalise_name(f.name)
            if nn and nn in by_name and by_name[nn] != cid:
                res.review.append({
                    "reason": "same name, different IDs: not merged",
                    "a": by_name[nn], "b": cid, "name": f.name,
                })
            by_name.setdefault(nn, cid)
        for k in pre_contested:   # this firm claims an id that was already contested: say so, do not assign it
            if not any(n.get("shared_id") == k for n in notes):
                notes.append({"reason": "this firm claims an identifier that is contested between other firms: not assigned",
                              "shared_id": k, "b": rec.canonical_id, "name": f.name, "firm": _claim(f)})
        for n in notes:
            n.setdefault("b", rec.canonical_id)
            if n["reason"].startswith(("different", "this firm claims")):
                # the losing claim stays on the record that made it, not only in the review queue
                rec.history.append({"field": "id_claim", "value": n["shared_id"], "source": f.source, "status": "rejected",
                                    "reason": n["reason"], "held_by": n.get("a")})
        res.review.extend(notes)

        for t, v in ids.items():
            k = f"{t}:{v}"
            holder = res.index.get(k)
            if k in contested:
                status, extra = "contested", {"reason": "claimed by clashing firms; assigned to no record"}
            elif holder is None or holder == rec.canonical_id:
                status, extra = "held", {}
                rec.ids.setdefault(t, v)
                res.index[k] = rec.canonical_id
            else:
                status, extra = "held_elsewhere", {"held_by": holder}
            entry = _claim_entry(f, t, v, status, **extra)
            if entry not in rec.claims:
                rec.claims.append(entry)
        rec.sources.add(f.source)
        rec.observations.append(f.seen_on)
        for fld in ("name", "country", "status", "address", "website"):
            rec.set(fld, getattr(f, fld), f.source)
    return res


def id_claims_report(res: MatchResult) -> dict:
    """Everything that is not a plain 'held' claim, for a human. Plain held claims are in the records."""
    return {
        "records": [{"record": r.canonical_id, "assigned_ids": dict(r.ids), "claims": r.claims}
                    for r in res.records.values() if any(c["status"] != "held" for c in r.claims)],
        "unassigned": res.unassigned,
        "contested_ids": sorted(res.contested),
    }


def resolve(res: MatchResult, firm_key: str) -> str:
    """Maps a source key (e.g. 'ch_number:123') to its canonical record ID."""
    if firm_key in res.contested:  # ambiguous between firms: never resolve a signal to a guess
        return firm_key
    return res.index.get(firm_key, firm_key)
