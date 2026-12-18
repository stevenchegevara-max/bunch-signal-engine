# bunch signal engine

Public data in, one trusted record per firm, and a seller notification people can act on.

## About this project (read first)

- **What it is:** a portfolio prototype of a sales-signal pipeline for fund-services firms. It reads regulator registers, spots changes (new firms, job ads, filings), merges them into one trusted record per firm, and writes a short Monday brief per seller.
- **Fictional data:** everything in the demo comes from `fixtures/`. All firms are made up and every name ends in "(example)".
- **Offline only:** `python run.py --demo` needs no network, no keys and no accounts. It writes to `out_demo/` and uses a temporary folder for snapshots.
- **Not production:** this is a prototype. It has not been run against real customers, real CRM data or a real HubSpot account.
- **Not live yet:** the FCA, Companies House and CSSF sources are written but not verified against the live services (they need API keys or an export, and several field names are marked "TO VERIFY"). Fund details and people enrichment are placeholders. HubSpot is dry run only: nothing is written unless `HUBSPOT_WRITE=true`, and the write path has only been exercised in tests, not against a real account.

Originally built as a prototype for bunch's GTM Engineer role.

Every module maps to a layer of the case study.

| Case study layer | Module | Status |
| --- | --- | --- |
| 1. Registers | `engine/sources/fca.py` (UK), `engine/sources/cssf.py` (Luxembourg) | Code ready, needs keys / export |
| 2. Signals | `engine/signals/diff.py`, `engine/sources/companies_house.py`, `engine/sources/jobs.py` | Code ready |
| 3. Fund details | `engine/enrich/funds.py` | Placeholder |
| 4. People | `engine/enrich/people.py` | Placeholder |
| 5. HubSpot | `engine/crm/hubspot.py` | Dry run by default |
| Trust layer | `engine/trust/match.py`, `engine/trust/health.py` | Working, tested |
| Seller output | `engine/notify/brief.py` | Working |

## Run it

Python 3.9 or newer works (tests and demo verified on 3.9.6 and 3.14.11). Prefer 3.14 from python.org: it ships OpenSSL 3, while the macOS system Python 3.9 uses LibreSSL 2.8.3 and makes urllib3 print a warning.

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env        # add keys when you have them

python run.py --demo        # full run on example data, no keys needed
python run.py --check       # check keys and sources
python run.py --live        # real public data
python -m pytest -q         # the trust rules as tests
```

Outputs: Monday briefs per seller, `health_report.md`, `hubspot_plan.json`, `signals.json`, `review_queue.json`.
`--live` writes them to `out/`. `--demo` writes them to `out_demo/` and keeps its snapshots in a fresh temporary folder that is removed afterwards, so the demo never reads, deletes or overwrites live snapshots (`data/`) or live outputs (`out/`). It refuses to run if its output folder exists and is not a demo folder.

## Trust rules (config/rules.yaml)

1. One ID per firm: regulator ID first, then company number, then domain.
2. Merge only on an exact ID match. A name match alone goes to review.
3. When sources disagree, the register wins. The losing value is kept in history.
4. Records not confirmed in 90 days are stale and never create seller tasks (see "Freshness" below).
5. Alert if a run fails or finds zero signals.
6. Public sources only. No LinkedIn scraping. Personal data only from providers with a GDPR basis.

## Safety

Before any live use, follow OPERATOR_CHECKLIST.md.

- Nothing is written to HubSpot unless `HUBSPOT_WRITE=true`. Use a free HubSpot developer test account.
- The demo data in `fixtures/` is fictional. Every firm name ends in "(example)".
- Fields marked "TO VERIFY" in the source files must be checked against the live APIs on the first run.

## Freshness (stale-record rule)

Enforced in routing by `engine/trust/freshness.py`, using `stale_after_days` and `stale_records_create_tasks` from `config/rules.yaml` (unchanged).

- Only `Firm.seen_on` counts: the day a source successfully returned that one record. A snapshot file date or run date is never used. A record's freshness is the newest valid `seen_on` among the source records merged into it.
- Exactly 90 days old is fresh. 91 days is stale. This is the same boundary as the health report.
- A missing, unparseable or future date means freshness is unknown. Unknown never creates a task, even if `stale_records_create_tasks` were set to true.
- Blocked signals go to `out/review_queue.json` with the reason, so they are visible, not lost.

Assumptions and data gaps:

- FCA and Companies House set `seen_on` when the API returns the record. The exact field names are still TO VERIFY. The registers may expose their own "last updated" date, which would be a better evidence of freshness.
- CSSF rows have no `seen_on`, because the export format is unknown. Until a real per-row date is mapped, Luxembourg records are unknown and create no tasks live. The demo fixtures carry fictional dates.
- Demo fixtures got fictional `seen_on` dates equal to their snapshot dates. The demo runs "as of" 2026-12-14 so it stays reproducible.
- A job ad or Companies House signal on a firm whose register record is stale or unknown is blocked, because the gate looks at the matched record.
- The health report (`engine/trust/health.py`) works on the CRM export's `last_confirmed` and uses today's date, so its stale percentage in the demo will drift over time.

## Zero-signal alert

`alerts.fail_if_zero_signals_after_runs` (config/rules.yaml) is enforced by `engine/alerts.py`, with a run log at `data/state/run_log.json`.

- A run that compared two snapshots and found zero signals counts as a zero run. A run with any signal resets the count.
- A first run with nothing to compare (baseline) and a failed run (an exception, or no source returned data) are neutral: they neither count as zero nor reset the count. A failed run exits with code 1.
- One entry per mode and date, so a same-day re-run replaces its entry. Demo and live entries are kept apart, and the demo uses its own temporary folder anyway.
- If the log file is unreadable or has an unexpected shape, the run refuses to overwrite it and says so.
- The demo and its health report use one as-of date (2026-12-14) for routing, health, briefs and signal dates.
- Source checks return an explicit `(usable, message)` pair. Only a literal `True` allows a live fetch.

## Example output

- [Monday brief (AE UK)](docs/sample_output/monday_brief_ae_uk.md)
- [Health report](docs/sample_output/health_report.md)
