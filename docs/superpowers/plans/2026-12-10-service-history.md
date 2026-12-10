# Service History Page Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The Lambda publishes `history.html`: new, removed and renamed services per tab with reason, successor and evidence.

**Architecture:** Pure history logic in `periodic/history.py` (diff against the state of the last run, two-run confirmation, guard, curated notes). `lambda_handler.py` reads the state `history.json` from the website bucket, feeds it the pruned tabs and the link-check removals, renders `history.mustache`, uploads `history.html` and writes `history.json` last. IAM and WAF allow exactly these files.

**Tech Stack:** Python 3 Lambda, boto3, pystache, pytest, CloudFormation.

**Spec:** `docs/superpowers/specs/2026-12-10-service-history-design.md`

## Global Constraints

- State key `history.json`, page key `history.html`, notes file `periodic/history_notes.json`, template `periodic/history.mustache`.
- Tabs recorded: `global` = Directory data, `esc` = ESC data. Scrape is not recorded.
- Identity of a tile: `match_key(full_name)`; identity of a page: `_page(link)`.
- `change` values: `new`, `removed`, `renamed`. Dates UTC `YYYY-MM-DD`, never in the future.
- Guard: more than `MAX_PRUNE_SHARE` (0.15) of a tab's previous tiles changing in one run -> `WARNING: history change too large`, tab neither recorded nor its state updated.
- History must never fail the run: read errors other than NoSuchKey -> `WARNING: history unavailable`, skip; upload errors -> `WARNING: history upload failed`, `history.json` not written.
- `history.json` written last and only after `publish_html` succeeded and `history.html` was uploaded.
- Page: English, self-contained (embedded font, no external requests), Cache-Control `public, max-age=0, s-maxage=3600`, gzip like the tab pages.
- Curated notes always carry `evidence`. Statuses as AWS states them; no invented dates.
- Every commit: `python3 -m pytest tests` green. Deploy and push only with the user's go.

## Review Focus

- Directory API drops a tile for one run: no entry at all (pending, then back). Test in Task 2.
- Prefix or abbreviation changes ("Amazon EC2" vs "Amazon Elastic Compute Cloud"): no entry. Test in Task 2.
- First run (NoSuchKey) and missing ListBucket (AccessDenied): baseline only on NoSuchKey, AccessDenied skips. Test in Task 4.
- A tile removed by the link check whose redirect target is no tile: removed without successor, never a guessed one. Test in Task 1.
- Note for a service that also gets an automatic entry the same run: one row, note fields win. Test in Task 3.

---

### Task 1: prune_services reports what it removed

**Files:**
- Modify: `periodic/lambda_handler.py` (`prune_services`, ~line 925)
- Test: the test file that already tests `prune_services` (grep `prune_services` in tests)

**Interfaces:**
- Produces: `prune_services(periodic, resolved) -> dict[str, dict]`, keyed by `match_key(full_name)`, value `{'reason': str, 'successor': str | None, 'successor_link': str | None}`. Empty dict when the guard skips or nothing is removed. Reasons: `'HTTP 404'`/`'HTTP 410'`, `'page redirects to <successor full_name>'`, `'product page redirects to the generic page <url>'`.

- [ ] **Step 1: Failing test** `test_prune_reports_removed_services_with_successor`: tiles A (`https://aws.amazon.com/a/`), B (`https://aws.amazon.com/b/`), C (404); `resolved` maps A's link to `(200, 'https://aws.amazon.com/b/?trk=x')`. Assert result `== {match_key('A'): {'reason': 'page redirects to B', 'successor': 'B', 'successor_link': 'https://aws.amazon.com/b/'}, match_key('C'): {'reason': 'HTTP 404', 'successor': None, 'successor_link': None}}`. Second test `test_prune_reports_nothing_when_guard_skips`: removals above 15 % -> `{}`.
- [ ] **Step 2:** `python3 -m pytest tests -k prune -q` -> FAIL (returns None).
- [ ] **Step 3:** Build `page -> service` map once; on redirect-to-tile set successor from it; keep the existing log line; return the dict.
- [ ] **Step 4:** `python3 -m pytest tests -q` -> all pass.
- [ ] **Step 5:** Commit `feat(lambda): prune_services reports removals and successors`.

### Task 2: history diff (`periodic/history.py`)

**Files:**
- Create: `periodic/history.py`
- Test: `tests/test_history.py`

**Interfaces:**
- `history.py` does not import `lambda_handler` (it is imported by it): `key`, `page`, `max_share` are arguments.
- Produces: `update_history(state: dict | None, tiles: dict[str, list[dict]], removals: dict[str, dict], today: str, key, page, max_share) -> dict`.
  - `tiles`: `{'global': [{'full_name', 'link'}...], 'esc': [...]}`; `removals`: Task 1 output of all tabs merged.
  - `state` None -> baseline: `{'tabs': {tab: {k: {'name','link'}}}, 'pending': {tab: {}}, 'last_run': {tab: today}, 'entries': []}`.
  - Entry: `{'date', 'tab', 'service', 'change', 'reason', 'successor', 'successor_link', 'old_name'}` (unused fields None).

- [ ] **Step 1: Failing tests** (today `'2026-12-10'`):
  - `test_first_run_is_a_baseline`: entries `[]`, `tabs['global']` holds the tiles.
  - `test_new_tile_is_recorded_at_once`: change `'new'`, service = full_name.
  - `test_tile_removed_by_link_check_is_recorded_at_once_with_successor`: `removed`, reason/successor from `removals`.
  - `test_tile_missing_once_is_pending_then_removed`: run 1 no entry, key in `pending['global']` with `missing_since`; run 2 still missing -> `removed`, reason `'no longer listed by the AWS Directory API'` (esc: `'no longer listed on docs.aws.eu'`), pending empty.
  - `test_tile_back_after_one_run_leaves_no_trace`: missing, then back -> entries `[]`, pending empty.
  - `test_same_page_new_name_is_renamed`: prev `AWS DevOps Agent` link X, now `AWS Ops Agent` link X -> one `renamed` entry, `old_name='AWS DevOps Agent'`, `service='AWS Ops Agent'`.
  - `test_prefix_and_abbreviation_are_no_change`: prev `Amazon EC2`, now `Amazon Elastic Compute Cloud (EC2)` -> no entry.
  - `test_too_many_changes_skip_the_tab`: 20 prev tiles, 4 missing -> no entry, `tabs['global']` unchanged, `WARNING: history change too large` printed.
- [ ] **Step 2:** `python3 -m pytest tests/test_history.py -q` -> FAIL (module missing).
- [ ] **Step 3:** Implement. Order per tab: renamed (page in prev and now under different keys) -> back from pending -> new -> removed by link check -> newly missing to pending -> pending still missing to removed. Guard counts new + removed + newly pending against `len(prev)`.
- [ ] **Step 4:** `python3 -m pytest tests -q` -> pass.
- [ ] **Step 5:** Commit `feat(lambda): service history diff with two-run confirmation`.

### Task 3: curated notes and rows for the page

**Files:**
- Create: `periodic/history_notes.json` (the 8 seed rows of the spec table, `date` `2026-12-10`, `change` `"removed"`)
- Modify: `periodic/history.py`
- Test: `tests/test_history.py`

**Interfaces:**
- Note: `{"service", "tab", "date", "change", "status", "successor", "successor_link", "evidence"}`; `change` defaults to `removed`; `tab` `global`/`esc`/`all`.
- Produces: `history_rows(entries, notes, key) -> list[dict]`: a note matches an entry by `key(service)` and tab (`all` matches both) and overrides `status`, `successor`, `successor_link`, `evidence`, `date`; unmatched notes become rows. Sorted date descending, then service. Row adds `tab_label` (`Global`/`ESC`), `change_label` (`New`/`Removed`/`Renamed`), `month` (`December 2026`).

- [ ] **Step 1: Failing tests**: `test_note_overrides_matching_entry` (one row, note fields win), `test_note_without_entry_is_its_own_row`, `test_every_note_has_evidence_and_a_past_date` (real file; `evidence` starts with `https://`, `date <= today`), `test_seed_notes_cover_the_removals_of_2026_12_10` (the 8 names of the spec).
- [ ] **Step 2:** run -> FAIL.
- [ ] **Step 3:** Implement `history_rows`; write `history_notes.json` from the spec table verbatim.
- [ ] **Step 4:** `python3 -m pytest tests -q` -> pass.
- [ ] **Step 5:** Commit `feat(lambda): curated history notes with evidence`.

### Task 4: page, S3 state and handler wiring

**Files:**
- Create: `periodic/history.mustache`
- Modify: `periodic/lambda_handler.py`, `periodic/base_template.mustache` (footer link "What changed" to `/history.html`)
- Test: `tests/test_history.py`, `tests/test_frontend.py`

**Interfaces:**
- `load_history(client, bucket_name) -> dict | None`: None on `NoSuchKey`; raises otherwise (caller logs `WARNING: history unavailable`, skips).
- `render_history(rows, since: str) -> str`: pystache, same embedded font/logo/favicon as the tabs.
- `publish_history(client, bucket_name, html: str, state: dict) -> bool`: put `history.html` (gzip, `text/html`, pages' Cache-Control), invalidate `/history.html`, then put `history.json` (`application/json`, `CacheControl='no-store'`); any exception -> `WARNING: history upload failed`, False; no json if the page failed.
- Handler, after `publish_html` succeeded and `bucket` set: `load_history` -> `update_history(tiles={'global': tab_entries(dir_data), 'esc': tab_entries(esc_data)}, removals=<merged prune results>, today=UTC date)` -> `history_rows` -> `render_history` -> `publish_history`. Without bucket: write `history.html` locally.

- [ ] **Step 1: Failing tests**: `test_missing_state_is_a_baseline` (`ClientError` `NoSuchKey` -> None), `test_other_read_errors_are_raised` (`AccessDenied`), `test_history_json_is_written_last_and_only_after_the_page` (order `history.html` then `history.json`; page put raising -> no json put, False, no exception), `test_history_page_lists_rows_and_links_back` (names, successor link, evidence link, `href="/"`, `data-filter="new"`/`"removed"`, no external `src=`/`http://`), in `test_frontend.py` `test_tab_pages_link_to_the_history` (`href="/history.html"`).
- [ ] **Step 2:** run -> FAIL.
- [ ] **Step 3:** Implement. Page: logo header, `<h1>What changed</h1>`, "Changes are recorded from {{since}}.", buttons All/New/Removed (plain JS toggling `hidden` by `data-change`), rows grouped by month: date, tab badge, service (+ "formerly <old_name>"), change label/status, successor link, evidence link. Footer link on tab pages next to Impressum/Datenschutz (no layout shift).
- [ ] **Step 4:** `python3 -m pytest tests -q` -> pass; local run `cd debug && python3 test_local.py --source directory` also writes `history.html`; check it in the browser, no console errors.
- [ ] **Step 5:** Commit `feat(lambda): history.html page`.

### Task 5: IAM, WAF, docs

**Files:**
- Modify: `infrastructure/template.yaml` (PutObject + `history.html`, `history.json`; GetObject `${Bucket}/history.json`; ListBucket `arn:aws:s3:::${Bucket}` with `StringEquals: {s3:prefix: history.json}`)
- Modify: `infrastructure/cloudfront.yaml` (`OnlyServedPaths` allows `/history.html`, not `/history.json`)
- Modify: `CLAUDE.md` (Output Structure, IAM Constraints, Data Quality Rules: one line each)
- Test: `tests/test_monitoring.py`

- [ ] **Step 1: Failing tests**: `test_lambda_may_keep_its_history_state_and_nothing_more` (GetObject only `${Key}` and `history.json`; ListBucket only with prefix `history.json`; PutObject includes both history files); WAF test: `/history.html` served, `/history.json` blocked.
- [ ] **Step 2:** run -> FAIL.
- [ ] **Step 3:** Edit templates and CLAUDE.md.
- [ ] **Step 4:** `python3 -m pytest tests -q` -> pass.
- [ ] **Step 5:** Commit `feat(infra): IAM and WAF for history.html`.

### Task 6: deploy and verify (only after the user's go)

- [ ] Lambda stack: `AWS_PROFILE=tr-hosting ./deploy.sh 2>&1 | grep -viE 'email|@'` (first run = baseline).
- [ ] CloudFront stack: change set (`--no-execute-changeset`), review (Modify only, no Replacement), execute, wait `UPDATE_COMPLETE`.
- [ ] Verify: `/history.html` 200 with the 8 seed rows; `/history.json` 404 (table); Lambda log without `WARNING: history` and Traceback.
- [ ] Push.
