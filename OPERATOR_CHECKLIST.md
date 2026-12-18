# Operator checklist: before any live use

Status of the code: offline behaviour is tested (1129 tests, Python 3.9.6 and 3.14.11). No live API has ever been called. Everything under "Verify" below is unconfirmed until you do it.

## 1. You must supply

| What | Where | Why |
| --- | --- | --- |
| FCA register API email and key | `.env` (`FCA_API_EMAIL`, `FCA_API_KEY`) | FCA live run |
| 5 to 10 real FRNs of UK fund managers to watch | `config/watchlist.yaml` > `fca.firm_reference_numbers` | Without them the FCA fetch relies on search terms only |
| Companies House API key | `.env` (`COMPANIES_HOUSE_API_KEY`) | New fund entities |
| HubSpot developer TEST account, private app token (companies, tasks, associations scopes) | `.env` (`HUBSPOT_TOKEN`) | Task write test |
| Custom company property `regulator_id` in that test account | HubSpot settings | Company lookup |
| Real owner names per country, and their HubSpot owner IDs | `config/rules.yaml` > `owners` (a trust policy file: change it yourself, deliberately) | Today tasks carry the owner as text only; no owner is assigned in HubSpot |
| CSSF entity list export (CSV) and its column names | `data/cssf/latest.csv`, `COLUMN_MAP` in `engine/sources/cssf.py` | Luxembourg |
| Terms of use check for each public source | outside the code | Production use |

Keys go only in `.env` (git-ignored). Never paste them into chat or config files.

## 2. Verify on the first live call (all TO VERIFY)

1. **FCA:** base URL, auth header names, response field names in `engine/sources/fca.py`. Save one real response (no secrets) and add a test from it. Check whether the register exposes a "last updated" date per firm. If it does, use it for `seen_on`, which is better evidence than the fetch day. Check whether firms can be listed or only looked up, and whether the principal firm of an appointed representative is exposed.
2. **Companies House:** advanced search parameters, company types, SIC codes. Decide how a new fund LP links to its manager (not decided).
3. **HubSpot:** the task to company association type ID (code uses 192), the `regulator_id` property name, and that the token belongs to the TEST account (the code cannot check this).
4. **CSSF:** a genuine per-row date. Until one is mapped, Luxembourg records have unknown freshness and create no tasks. That is intended.
5. Confirm by hand on the FCA website that your chosen demo firm and change are real.

## 3. Order of operations (each step is reversible or dry run)

1. Copy `data/` and `out/` somewhere safe first (a plain Finder copy). Nothing in the code deletes them, but the live run adds `data/state/` and snapshots.
2. `python run.py --check`: reports missing keys, makes no write.
3. Put only the FCA key in `.env`. Run `python run.py --live` with `HUBSPOT_WRITE` unset. This is a dry run: it saves a snapshot and plans tasks in `out/hubspot_plan.json`.
4. Run it again on a later day (or compare against a saved earlier snapshot). Signals only appear when two snapshots differ. The first run is a baseline and creates none.
5. Read `out/hubspot_plan.json` and `out/review_queue.json` line by line.
6. Only then, in the test account, set `HUBSPOT_WRITE=true` (exactly lowercase) in `.env` and run `--live` once. `--demo` can never write to HubSpot, even with that flag.
7. Open the task in HubSpot and check subject, body, source link and company association.

## 4. Safety gates already in the code (verified by tests)

- HubSpot writes need all of: live mode, `HUBSPOT_WRITE` exactly `true`, a token. Otherwise a dry run, with no network call.
- Live writes are idempotent per task (`data/state/hubspot_pushed.json`), stop at the first error, and keep a record of what succeeded. Re-running does not duplicate tasks.
- Demo uses a temporary data folder and `out_demo/`. It never reads, overwrites or deletes `data/` or `out/`, and refuses overlapping paths.
- A stale record (over 90 days) or unknown freshness never creates a task. Blocked signals go to the review queue.
- An empty FCA result is never saved as a snapshot (it would fake "removed from register" signals). A run where no source returned data is recorded as failed and exits 1.
- The zero-signal alert counts only comparable runs. Baseline and failed runs are neutral.

## 4b. Added protections (verified offline)

- Validate one provider at a time, read-only: `python run.py --check --only fca` (or `companies_house`, `cssf`, `hubspot`). Production writes stay off during checks.
- Every record carries an origin (`live`, `export`, `fixture`). Live runs ignore snapshots with no origin or a fixture origin (the older demo files in `data/snapshots/` are left alone, not deleted). Demo runs use fixtures only.
- A snapshot is refused if a record has no id or name, a date that is not real or lies after the snapshot day, or mixed origins. The refused data and the reason are kept in `data/quarantine/<source>/` for review. Quarantine files are never overwritten.
- Event date (when something happened) is kept apart from observed date (when we saw it). A badly dated event creates no task. An old event is only blocked if you set `event_max_age_days` in `config/rules.yaml`. There is no default, see decisions below.
- HubSpot live writes refuse any task that did not pass every upstream gate.
- Dated relationships (`engine/trust/relationships.py`) link records and never merge them. Nothing fills them automatically yet.

## 5. Rollback

- **Code and data:** restore the copy from step 1 of section 3. The Downloads ZIP still holds the original project.
- **HubSpot tasks:** the code never deletes anything. Remove test tasks by hand in HubSpot (filter by the `[Signal]` subject prefix). Then remove the matching entries from `data/state/hubspot_pushed.json` (or move the file aside), otherwise those signals will not be pushed again.
- **Bad snapshot:** move the newest file in `data/snapshots/<source>/` aside by hand. The next run then compares against the one before it.
- **Alert state wrong:** move `data/state/run_log.json` aside. The streak restarts from zero.
- **Key exposed:** revoke it at the provider and replace it in `.env`.

## 6. Known limits

- An identical repeat change on the same firm (same text and source link) is not notified twice. This is the price of duplicate protection.
- Fund details and people lookup are placeholders. Briefs say "not connected".
- Owner shown in a task is text, not a HubSpot owner assignment.
- Every task uses the label "Why it matters" and date-free wording, and every task has priority MEDIUM. Confidence is shown as "How sure we are in the data (not urgency)". Sellers cannot sort by priority until you define a rule. Which priority values your HubSpot test account accepts is UNVERIFIED: check on the first test write.
- Health report staleness is judged against the CRM export's `last_confirmed`, and needs a real `data/crm_export.json` live.
- No `--story` mode yet. It needs your real chosen firm.

## 6b. Search and result-size limits (offline safeguards, completeness UNVERIFIED)

- FCA firms found only by a search term are tagged `discovered_via: search`. If one is missing from a later snapshot, no removal signal is raised, and it is listed in `review_queue.json`. A firm that comes back is `returned_to_register` (no task).
- A firm that first appears through a search may have been registered long ago. We cannot tell, so it still raises `new_firm`. This needs a rule from you once the real search behaviour is known.
- Companies House: a result as large as the size we ask for is flagged as possibly cut off. We do not know the real page cap or whether results can be paged. A response with content but no `items` is refused, and a blank response is noted, not treated as zero results.
- Verify on the first real calls: FCA search paging and result limits, whether search results are stable between runs, and Companies House's real cap, paging and empty-result shape.

## 6c. Watch settings (offline safeguard)

- Each FCA snapshot now has a sidecar `snapshots/fca_register/_watch/<date>.json` recording the FRN list, the search terms, and which term found which firm. Snapshot files themselves are unchanged, and a same-day snapshot with different settings is refused rather than overwriting the record.
- A firm that appears only because an FRN or search term was added is `added_to_watch`: no task, review only. If it was also found by an already watched route, it stays `new_firm`.
- A firm that is missing only because its FRN or all of its search terms were removed is "no longer watched", not a removal.
- Snapshots from before this change have no recorded settings. Appearances and direct-lookup absences against them are flagged with a caution and keep the current task policy. Nothing is guessed or hidden. The settings of those old snapshots can never be recovered, so the first run after migration may show some cautioned signals.
- Seller-facing labels no longer say "new firm" or "new fund entity": they say "firm first seen in register data" and "entity found in Companies House results".

## 6d. Wording rules (audited)

- We only state what the data shows: a firm appears in a snapshot, or does not. We never say a firm was newly authorised or registered, or that it was removed from the register. A search appearance, an unknown watch scope, a search dropout or a missing direct lookup does not prove either.
- Signal type keys in `config/rules.yaml` are unchanged. `signals.json` now also carries a plain `label` for each signal, and HubSpot subjects use the same labels.
- The wording is pinned by tests, which also scan every output file for overstatements.

## 7. Decisions needed from you

1. **How old may an event be and still be urgent?** No limit exists. Set `event_max_age_days` or leave it open. Old events are currently blocked only if you set it, and then go to review, not to HubSpot.
2. **Events with no date (decided):** they stay eligible. They are shown as `Event date: unknown (the source does not say when this happened)`, with no claim about recency or urgency, and the observed and detected dates are shown separately. Revisit only if sellers report noise.
3. **Clash rule scope (decided, user approved for now):** keep the broad guard. No merge between different values of one ID type (FRN, CSSF ID, company number). Company IDs are needed, so they are never dropped: see section 8.

## 8. ID claims (decision recorded)

- Every ID a source record asserts (FRN, CSSF ID, company number, domain) is kept on the record that made the claim, with source, source ID, firm name, observed date and origin, and a status: `held`, `contested` or `held_elsewhere`.
- A contested ID is assigned to no record and never used to merge or route a signal. Neither the first nor the last claimant keeps it by default.
- A source record that joins no record is kept whole in the `unassigned` list. Nothing is deleted.
- Each run writes `id_claims.json` next to `review_queue.json`. It is rebuilt each run from the snapshots, so the raw snapshots stay the permanent record. The HubSpot plan shows each company's claims for review. Claims are never sent to HubSpot.

## 9. FCA request pacing, throttling and historical records (offline safeguards, live use UNVERIFIED)

- **Source of the limit:** the figure of 50 requests per 10 seconds comes from your reading of the FCA Register Extract Service Subscribers' Handbook (April 2026, sections 1.14-1.18). I have not seen it. TO VERIFY. No endpoint or response schema was inferred from it.
- **Limiter:** `engine/sources/ratelimit.py`. At most 40 attempts per rolling 10 seconds per process, on a monotonic clock. Every attempt is counted before it is sent, so timeouts, errors and rejected requests count. The cap can only be lowered, with `FCA_MAX_REQUESTS_PER_10S` in `.env` (blank, invalid or above 40 means 40). The old fixed 0.25 s pause was replaced by this.
- **Restriction:** the count lives in one process. It does NOT protect against two copies running at once, other machines, or other clients sharing the same account or key.
- **429 or 5xx:** the FCA fetch stops at once, with no retry and no further FRN lookups. What was read is kept in `data/quarantine/` for review only. No snapshot is written or replaced, and no removals are inferred. Other providers still run. `Retry-After` is not read or assumed.
- **Not decided (yours):** a per-run request budget, and whether to cap or turn off search expansion. Search configuration is unchanged. Each FRN costs 2 requests, and each search term costs 1 plus 2 per firm it returns.
- **Snapshots on read:** a snapshot file is re-checked when read. A corrupt file, a file with mixed origins, or one that fails the write-time checks stops the run (file left untouched). A file that is wholly one explicit origin this run does not accept (fixture, historical, or the old unlabelled kind) is left alone and reported, never used as a baseline.
- **Historical origin:** `engine/historical.py` is a test-only route, imported by nothing in the pipeline. It requires provenance (https source URL, transcribed by, transcribed on, as-of date, what was copied), is refused by live and demo runs, and cannot be saved as a snapshot. No historical fixture exists. These fields are typed labels and do not prove the records are authentic.

## 10. FCA search-dropout policy (approved, offline, live behaviour UNVERIFIED)

- **Repeated search miss:** a search-found firm missing from this snapshot and the previous one is listed in `review_queue.json` as a last-seen reference: its original observation date, the snapshot it came from, the days since, `current: false`, `fresh: false`. It is derived from snapshots already on disk. Nothing is written back, so snapshots and their dates are untouched. It is never matched, routed or sent to HubSpot, and it creates no signal, no task and no removal. There is no automatic expiry.
- **Three kinds:** `search_miss` (still watched), `unwatched` (every way it was found was removed from the watch settings, a deliberate change) and `scope_unknown` (watch settings not recorded for its last observation or this run, so a miss cannot be told from a deliberate change; flagged).
- **Return:** a return alone is not an event (`returned_to_register`, no task). If a status, name or permission differs from the last valid observation, the change is reported as detected between two observations, with no event date, and goes through the usual freshness and confidence gates and the undated-event policy. `name_changed` stays review-only, as configured.
- **Not applied** when FCA was not fetched in the run, to directly looked-up FRNs, or to CSSF.
- **Isolation:** only live or export snapshots count. Historical, fixture and unlabelled files are left alone. A corrupt, mixed or invalid file stops the run.
- **Cost:** the review queue grows by one item per missing firm per run, forever, until you decide on expiry. Each run re-reads every usable FCA snapshot.
- **Open product points:** whether a long gap should weaken the task for a changed return, and whether to expire references.

## 11. Coverage and market counts (offline, case study: Coverage criterion and strategy numbers)

- `engine/trust/coverage.py` writes `coverage_report.json` and `.md` whenever a CRM or provider list is supplied. It counts how many of the firms we watch are held, by exact regulator ID only (never by name), by country and by register, with the share of register and holding records seen in the last 90 days. Unknown dates are never counted fresh. A domain-only match is listed for review and not counted.
- **It is not a register total.** FCA is looked up firm by firm and the CSSF export format is unconfirmed, so `coverage_pct` stays empty and a "decision needed" line is shown. **Decision for you:** what evidence makes a reference list complete (for example an official full export), and who may assert it.
- To run the case study's 200-account test you still need the provider's export with regulator IDs, which the engine does not have. Provider schemas are not assumed.

## 12. Campaign list (offline, firm-level) and source evidence notes

- `engine/notify/lists.py` writes `campaign_list.json` and `.csv` on each run. It lists only records that are fresh (same 90-day gate as tasks), have a clean identity (no contested or shared identifier), a name and a country. Everything else is kept in `held_back` with the reason. It has no people, no fund type, no email or phone, because the engine holds none. Cells that start with `=`, `+`, `-` or `@` are prefixed so they stay text. **Decision for you:** whether stale or unknown records may ever be listed (default: held back), and where fund type and role would come from.
- **Coverage report audit (section 11):** completeness now needs a literal `True`; conflicting reference rows or malformed holdings withhold the figure; counts are labelled as register entries, not unique managers; the report cannot fail a run.
- **BaFin (observation by the user, 15 Dec 2026, not imported):** the official company database showed 714 results for a blank KVG search; a detail page showed BaFin ID, BAK number, name, address, type and activities, with issue and end dates blank; BaFin says only active InvG/KAGB permits are displayed, without issue dates. That does not establish complete coverage, an API, an export format or permission for automated polling. **Needed before any BaFin source:** a documented export or API (or written permission), which of BaFin ID or BAK number is the register ID, and a per-record date source. Because only active permits are shown, a missing firm would not show removal, and with no dates freshness would be unknown, so tasks would fail closed.
- **German Publications Platform:** its XML/XBRL bulk interface is described as for submitting annual accounts and reports, not retrieving them. Not a retrieval source. **Luxembourg RCS (Guichet):** the public can consult filed annual accounts; that establishes neither an API nor polling rights. The LBR consult help page returned an error. No contract, schema or coverage is inferred from any of these. No code was written for them.
- **CSV formulas:** quoting does not stop a spreadsheet evaluating a cell, so every cell is also prefixed with an apostrophe when it starts with a tab or carriage return, or when its first significant character (after any whitespace, control or invisible characters, with full-width look-alikes folded) is `=`, `+`, `-` or `@`. Tested separately in `tests/test_campaign_csv_sanitizer.py` on both Pythons. **Assumption, not tested:** common spreadsheet apps show the apostrophe as a text marker and do not evaluate the cell. A plain CSV parser keeps the apostrophe, so use `campaign_list.json` for exact values.
- **CSSF eDesk (user observation, not fetched):** Search Entities searches authorised or registered entities, and an AIFM AUT result page showed an Export as CSV button. The CSSF terms allow consultation, download, save and print unless otherwise specified, but say published data must not be changed and reproduction or distribution needs prior written consent. Whether that applies to eDesk, and to our transformation and use, is unverified. **Needed before any CSSF export is used:** written confirmation of reuse and automation rights, the column list and a per-record date source. Nothing was fetched, imported or assumed.
- **Companies House (user reading of official docs, not fetched):** `items_per_page`, `start_index` and `total_results` are optional search fields, and the rate limit is 600 requests per 5 minutes per application. A 1000-hit cap appears only in forum claims and is not assumed. The code is unchanged: it still requests 500 per page and notes possible truncation. **Needed:** a real response to confirm paging fields before relying on completeness.

## 13. Output failure handling and further source notes (offline)

- **Campaign list and coverage report on failure (`engine/notify/outputs.py`):** the main files become a stub (`"produced": false`) so an older file cannot look current. The last valid copy is first kept as `*.last_good.*`, unmistakably marked NOT CURRENT (JSON: `current: false`, `produced: false`, a notice, original and kept dates; CSV: a `NOT_CURRENT` column; Markdown: a banner). A second or later failed run never replaces `last_good` with a stub or partial file. Pairs are written to temp files first and rolled back if a replace fails part way. The CSV has a `list_as_of` column so a mismatched pair is visible, and a mismatched pair is never backed up.
- **Tradeoff you should know:** if the backup cannot be written, the valid main files are left as they are (not replaced by a stub), and the run says loudly that they are OUT OF DATE. The same applies if the stub cannot be written. Stale-but-intact was chosen over losing data, because this code never deletes. A process killed between the two replaces can still leave a mismatched pair; the date column shows it. Leftover `*.tmp` files are harmless and are overwritten next time.
- **Notes only (no code, nothing fetched):**
  - The FCA Developer portal page said "under construction" at 11:45 on the day you checked. That is not an API availability test.
  - Companies House Officer Appointments (officer ID and key needed; `appointed_on`, `resigned_on`, `appointed_to.company_number`): statutory appointments, not employment or a contact changing firm, with sensitive personal fields. Person identity across companies, coverage, timeliness and lawful minimised use are not established.
  - GLEIF: the Fund Management Entity relationship definition and the API (`entity.category=FUND`, pagination, 60 requests per minute per user, a fund-to-manager lookup if reported). Fuzzy matching is statistical. Fund-relationship reporting is optional, so an absent relationship proves neither absence nor completeness. LEI ROC's 20 May 2019 policy says collection is optional except for qualifying relationships, and it excludes delegated managers; it is not a completeness estimate. GLEIF's terms say the data are CC0, free, access through its offered service, no circumvention, no implied association, and no guarantee of service. These are documentation claims, not a tested schema or authorisation.
  - **Evidence needed before any of these becomes a source:** a real response, the exact fields used, rate limits in force, permitted use, and a rule for what an event would mean. None is implemented.

## 14. Output integrity: what is and is not guaranteed (offline-tested only)

- **What is checked:** each output pair (JSON plus CSV, or JSON plus Markdown) is written with a manifest of SHA-256 hashes, last. A pair is "verified" only if every file still matches it. This catches a half-written pair, a CSV from one run next to a JSON from another (even with the same date), empty lists, and two overlapping writers. The CSV also carries `list_id` and `list_as_of` columns, which a standalone reader can compare with the JSON, but a CSV alone cannot detect a mismatch, and an empty (header-only) CSV carries no id at all.
- **On a failed run:** the last valid pair is copied to `*.last_good.*`, marked NOT CURRENT, only if it verified. The bytes that were verified are the bytes copied (read once), the copy is verified on disk afterwards, and an earlier verified last-good is put back from memory if the new copy does not verify. A pair that does not match is never last-good: it is set aside as `*.unverified.*`, marked NOT VERIFIED, so the data is not lost. The stub JSON says which happened (`previous_outputs`), and the review line and console line say it with exception type names only.
- **If the main files change while a run handles them** (another writer), the run overwrites nothing and says another writer changed them.
- **Not guaranteed:** atomic visibility of two files, a lock between writers (none is taken, because a lock file could be left behind forever and this code never deletes), or authenticity (a deliberately edited file with a rebuilt manifest passes). A change landing in the instant between the last re-check and a write is still possible. If a second writer interferes with a backup and there is no earlier verified copy, the interfered last-good is left on disk as an unverified mix, reported as a failure and not counted as kept. Run only one copy of the engine at a time. Legacy files from before the manifest cannot be verified: they are kept but marked `pair_verified: false`.
- **Unreadable files fail closed:** a file that exists but cannot be read (permission, I/O) is never treated as absent. A publish that meets one writes nothing; the failure path leaves the main files exactly as they are and says they are OUT OF DATE. Only a genuinely missing file counts as "no previous copy".
- **Manifests must be complete:** a pair is verified only if its manifest lists the JSON, lists exactly the files that are present (an unlisted file next to it, or a listed file that is missing, makes it a mismatch), matches their bytes, and, where the caller names the files, lists exactly those. A manifest that omits a CSV or JSON cannot verify a pair and cannot promote it to last-good.

## 15. Trial scorecard fixes (offline)

- Account IDs must be `fca_frn:`, `cssf_id:` or `bafin_id:` (the engine's own regulator types) with a value that has no spaces or colons; `foo:bar`, `domain:` and `ch_number:` rows are not accounts. Pass `known_keys` (a register list) to also drop well-formed IDs that are not on it. Whether a number exists on a register is not checked otherwise.
- Only `True` or the words yes/y/true mean yes. `1`, `1.0`, lists, dicts and other values are not yes, and no value can crash the scorer.
- A contact flagged wrong is not usable and is not in the cost per usable contact. `complete_pct` still means a named decision maker plus a valid email (presence), as in the case study.
- A total cost belongs to a whole run: `compare()` withholds cost per usable contact when any account is left out of the comparison, instead of dividing a full-run cost by a subset. A cost must be a finite non-negative number.
- **The wrong-flag column (`flagged_wrong`) has four states, not two:** flagged (True or yes/y/true), clear (False or no/n/false: an explicit "not flagged"), unrecorded (missing or blank) and unreadable (1, 0, "maybe", a list, a dict, anything else). Only **clear** counts as usable by default. Unrecorded and unreadable flags are unknown, never good: they are counted (`flags`, `flags_unknown`) and the wrong-flag rate is flagged over accounts whose flag is known. "Not flagged" is not "confirmed correct": nobody verified the contact. **Decided (16 Dec 2026):** a blank stays unknown until the real input contract says what blank means. `blank_flag_means_clear=True` exists but is off, and nothing passes it. Unreadable values stay unknown either way. `named_decision_maker` already treats anything else as "no", which errs in the safe direction, and an untested email already counts as not working.

## 16. Source candidates for fundraise, team-change and contact data (research notes only, 16 Dec 2026)

Read-only research. Nothing here is integrated, called, priced or authorised, and none is established as Bunch's provider. The page text below is what the vendors claim, not a tested schema.

- **With Intelligence** (https://www.withintelligence.com/products/api/): advertises API data on fundraising activity, team changes, funds, managers and contacts, and claims continuous freshness. **TO VERIFY:** the exact first-close and move fields, EU GP coverage, latency, price, Bunch's access and the license.
- **People Data Labs** (https://docs.peopledatalabs.com/docs/using-changelogs): documents a Person Changelog API that compares consecutive releases. The ID changelog page (https://docs.peopledatalabs.com/docs/id-changelog) describes monthly or quarterly flat files. **TO VERIFY:** what counts as a "move", coverage of fund managers, and permission to use it this way.
- **PitchBook API** (https://pitchbook.com/help/PitchBook-api): requires a separate contract. Scope, fields and terms are unknown.
- **Needed before any of these is used:** a chosen provider, a signed agreement or key, a documented schema with a per-record date (otherwise freshness is unknown and tasks fail closed), the license terms for storing and acting on the data, and a match to our exact regulator IDs. Without an exact ID match, a record would be a review item, not a trusted one.

PDL follow-up (read-only, 16 Dec 2026): The Person Schema defines `job_company_id` as the current company's PDL ID. `job_last_changed` records when job information was updated in PDL's data and may lag the real-world event: https://docs.peopledatalabs.com/docs/fields#job_last_changed

The Person Changelog API permits updated-field filters on top-level Person Schema fields (https://docs.peopledatalabs.com/docs/input-parameters-person-changelog-api#fields_updated). Its documented updated response lists IDs and changed field names, not old/new employer values: https://docs.peopledatalabs.com/docs/output-response-person-changelog-api

A changed field is a review candidate, not proof of a firm move. Validate identity, event timing and target coverage with a permitted sample; verify access and license before integration.
