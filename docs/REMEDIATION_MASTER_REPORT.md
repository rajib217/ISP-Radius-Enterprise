# Remediation master report

**Project:** ISP RADIUS Enterprise panel. **Branch:** `remediation/s0-s1-password-safety-and-tests` (local; never pushed, never merged).
**Authority:** owner message of 2026-12-21, "Full Remediation Authorization, S0 to S12". It authorises the work and the documented recommended defaults
for owner decisions. It does **not** authorise a merge, a push to `main` or any production deployment, and it does not supply names, signatures,
monetary limits, retention facts or server details. Those are on the BLOCKED list (section 4).
**CI note:** `.github/workflows/deploy.yml` runs only on a push to `main` (or by hand) and deploys production after its five jobs pass. Nothing was pushed, so nothing ran
on GitHub and nothing deployed. The same checks were run locally (see each release).
**Production:** not accessed or modified by any release below.

---

## 1. Rules followed in every release

Dedicated branch, never `main`. Tests before the change, shown failing on the defective baseline and passing after. Isolated MariaDB (`race_*`) only. Original finding IDs
kept. No payment or ledger hard deletion in new code; void and reversal records are append-only and linked. Financial errors are not swallowed. One lock order. Every migration
reviewed for backward compatibility and rollback; money-table changes rehearsed on a restored backup (an isolated copy) before they are called ready. A finding is FIXED only after
its regression tests pass and the reconciliation checks that apply to it succeed. One release at a time; stop before deployment.

## 2. Execution plan

| Phase | Scope | Findings | Depends on | Status |
|---|---|---|---|---|
| S0 | FreeRADIUS password security | N-01, N-16, N-02 (review) | - | DONE in R1 (production grants step BLOCKED: server details) |
| S1 | Regression and concurrency tests | N-11 and tests for every money finding | S0 | DONE in R1; more tests added with each phase (blocked plan tests listed in 11.13) |
| Recon | Historical reconciliation of the seven documents | all 52 historical findings | - | DONE in R2 (documentation; commit below) |
| S2 | Backup and restore safety | E7, E12, E19, E20, E21, E23, E24, E25, E26, U-06 | plan 0 code part: none. 0a: D22, D24. 0b: D11, D19, D20, D22, D25, D26 and a whole test machine | PARTLY ALLOWED: E7 + interim protections (R3). **0a (encryption) and 0b (restore tool) BLOCKED** |
| S3 | Collection and transaction consistency (plan 1a, 1b) | B1, B2, B3, B3d, B6, C4, E1, E2, E4, E6, E8, E11, A3, U-07, U-08, U-09 | plan 0 code part; query 0 (production settings: Unknown) | ALLOWED (isolated database) |
| S4 | Idempotency for all money forms (plan 1c) | E13 | plan: 0b and 1b, D11 (name), D21 | **BLOCKED by plan 0b / D11** |
| S5 | Global TrxID registry and bKash security (plan 2a, 2b) | A1, A1b, A2, A4, C6, E16, U-01, U-02, U-03, N-03 | plan: 0b, 1c; D7, D10, D11 (names); D13 (window time) | **BLOCKED** |
| S6 | Payment void and ledger reversal (plan 3, 4) | C1, C2, C3, C5, U-04, U-10, E3, E14, E15, E22 | 3: 1b and D8. 4: 1c, 2a, 3; D4 amount, D11, D15 (names) | plan step 3 (links, view) ALLOWED after S3; **step 4 (void, approval) BLOCKED** |
| S7 | Reconciliation and database constraints (plan 5, nightly check) | N-04, N-05, U-05, E5 | 5: 2a, 4 | Read-only checks may be written early; constraints and reports wait for S5/S6 |
| S8 | Portal, gateway and maintenance edge cases | E8, E10, E11, E17, E18, U-03 | D7, D10 (names) | PARTLY ALLOWED (E8, E11, E17 with S3/S2); review lists BLOCKED |
| S9 | Database durability | E9 | D17 (adopted) | ALLOWED on the isolated database; production setting only at deployment |
| S10 | Restore side effects | E24, E26 | inside plan 0b | Interim protections with S2 |
| S11 | Audit attribution and password policy | N-06, N-07, N-13 | N-D5 (values) | Audit attribution ALLOWED; password values BLOCKED |
| S12 | Performance and reliability | N-08, N-09, N-10, N-12, N-14, N-15 | - | ALLOWED |

## 3. Decision register (D1-D27 and N-D1 to N-D5)

Evidence of approval for every ADOPTED row: Owner message of 2026-12-21: 'Use the explicitly documented recommended defaults for decisions where a recommended default exists' (blanket; no per-decision signature). A decision that needs a name, signature, monetary limit, location or other fact the owner has not supplied is **BLOCKED**
for that part; the code is built so it works safely without it (for example voids that need approval stay closed until approvers are named).

| ID | Approved recommendation | Missing owner-supplied information | Implementation dependency | Evidence of approval | Status |
|---|---|---|---|---|---|
| D1 | A void bKash receipt's TrxID may be used again for the right customer, by an administrator only | - | S6 (void) and S5 (registry release) | Owner message 2026-12-21 (blanket default) | **ADOPTED** |
| D2 | A collector may use a TrxID that waits as an unmatched SMS, if the amount is the same | - | S5 | Owner message 2026-12-21 (blanket default) | **ADOPTED** |
| D3 | Reverting a bKash renewal puts the money in the customer's balance and takes the reseller's credit back | - | S6 | Owner message 2026-12-21 (blanket default) | **ADOPTED** |
| D4 | Staff with the tick may void within 48 hours, administrators after that | The amount limit above which a void needs more approval (a monetary threshold) | S6 | Owner message 2026-12-21 (blanket default) | **PARTLY ADOPTED, amount limit BLOCKED** |
| D5 | Voiding a payment may NOT change a closed month | The rule for when a month is 'closed' needs a month-close date or flag the owner confirms (default: a month closes when the owner or accountant marks it) | S6, S7 | Owner message 2026-12-21 (blanket default) | **ADOPTED (mechanism built, no month closed by code)** |
| D6 | TrxID required for customer and reseller balance; optional for Activation at first | - | S5 | Owner message 2026-12-21 (blanket default) | **ADOPTED** |
| D7 | One named person reviews and corrects old errors | The person's NAME | S5 (review list), data clean-up | None for the missing part | **BLOCKED: name** |
| D8 | Payments are never deleted, only marked void | - | S6 | Owner message 2026-12-21 (blanket default) | **ADOPTED** |
| D9 | A TrxID may be used again when the payer cannot be proven: administrator only, with a reason, marked 'no evidence' | - | S5, S6 | Owner message 2026-12-21 (blanket default) | **ADOPTED** |
| D10 | One named person handles payments bKash took but the panel could not book, daily; refunds outside the panel | The person's NAME | S8 (review list) | None for the missing part | **BLOCKED: name** |
| D11 | One named person restores a backup on a separate server with no connection to production | The person's NAME and the server's location/details | S2 (restore tool), rehearsals | None for the missing part | **BLOCKED: name, server** |
| D12 | A TrxID is NOT free again after a recharge is corrected to 0 | - | S5 | Owner message 2026-12-21 (blanket default) | **ADOPTED** |
| D13 | The panel may be stopped for the registry release (maintenance window) | The actual day, hour and length of the window | S5 deployment (not before the owner approves deployment) | Owner message 2026-12-21 (blanket default) | **ADOPTED in principle; window BLOCKED** |
| D14 | Remove bKash from Mass Payment | - | S5 | Owner message 2026-12-21 (blanket default) | **ADOPTED** |
| D15 | Two real people named by the owner as second approver and deputy (option A) | The names; signatures | S6 approvals | None for the missing part | **BLOCKED: names. Until given, voids that need approval stay closed (plan J9)** |
| D16 | SMS money in the wrong balance may be moved: only what is still there | - | S6 | Owner message 2026-12-21 (blanket default) | **ADOPTED** |
| D17 | Safer setting against power cuts (innodb_flush_log_at_trx_commit = 1), after measuring speed | - | S9 (measure on the isolated database; the setting reaches production only when the owner approves deployment) | Owner message 2026-12-21 (blanket default) | **ADOPTED** |
| D18 | Message to the customer after a void: in-app message only | - | S6 | Owner message 2026-12-21 (blanket default) | **ADOPTED** |
| D19 | One named person (not the one who took that money) enters lost bookings again after a restore | The person's NAME | S2 procedure | None for the missing part | **BLOCKED: name** |
| D20 | Restoring by hand, outside the tool, is forbidden once the tool exists | - | S2 | Owner message 2026-12-21 (blanket default) | **ADOPTED** |
| D21 | A money form is valid for 12 hours | - | S4 | Owner message 2026-12-21 (blanket default) | **ADOPTED** |
| D22 | Two copies of each key, held by different people or in different places (a USB disk or another server as second place) | WHO keeps the keys and WHERE the second copy is | S2 (encryption can only be switched on after this) | None for the missing part | **BLOCKED: people, places** |
| D23 | Evidence is kept 5 years after the list of lost bookings is settled, unless the accountant says longer | The accountant's confirmation (optional) | S2, S6 | Owner message 2026-12-21 (blanket default) | **ADOPTED (5 years)** |
| D24 | Encrypt new backups; delete the old readable ones only after a new one has been restored as a test | Key custody (D22) before it can be switched on; the deletion of old files is an operation for the owner | S2 | Owner message 2026-12-21 (blanket default) | **ADOPTED; switch-on BLOCKED by D22** |
| D25 | Two different named people: one runs a restore, one checks it independently | Both NAMES | S2 | None for the missing part | **BLOCKED: names** |
| D26 | A restore may NOT go ahead without an off-site copy; an exception only in writing for that one restore | Where the off-site copy lives | S2 | Owner message 2026-12-21 (blanket default) | **ADOPTED; off-site location BLOCKED** |
| D27 | A void of a receipt or recharge paid by bKash always needs approval | Needs D15 (names) to be usable | S6 | Owner message 2026-12-21 (blanket default) | **ADOPTED; usable only after D15** |
| N-D1 | Refuse passwords that start and end with a quote or back quote; list existing ones (usernames only) | - | S0 (done); the owner runs the scan on production | Owner message 2026-12-21 (blanket default) | **ADOPTED, code done in S0** |
| N-D2 | Limit the FreeRADIUS database account to the tables it needs | Who applies the grants on the server, when, and the FreeRADIUS account name there | S0 review done; installer change in S12/S9 release; production change is an operation | Owner message 2026-12-21 (blanket default) | **ADOPTED; production step BLOCKED: server details** |
| N-D3 | Move the bKash SMS token to a header; compare bookings with the bKash statement daily | The amount limit for auto-booking (a monetary threshold); whether the phone app can send a header; who compares the statement | S5 | Owner message 2026-12-21 (blanket default) | **PARTLY ADOPTED; limit and header support BLOCKED** |
| N-D4 | Backups: say whether Google Drive or another copy is used and who holds panel.env | The facts (is Drive on? who holds the settings key?) | S2 | None for the missing part | **BLOCKED: facts** |
| N-D5 | Longer minimum for new passwords; a separate portal login | The minimum length and the form of the portal login | S11 | None for the missing part | **BLOCKED: values** |

## 4. BLOCKED list (information the owner must supply)

Nothing below was invented. Each item says what is missing and which work waits for it. Independent work continues.

| # | Item | What is missing | Work that waits |
|---|---|---|---|
| 1 | D4 | The amount limit above which a void needs more approval (a monetary threshold) | S6 |
| 2 | D7 | The person's NAME | S5 (review list), data clean-up |
| 3 | D10 | The person's NAME | S8 (review list) |
| 4 | D11 | The person's NAME and the server's location/details | S2 (restore tool), rehearsals |
| 5 | D13 | The actual day, hour and length of the window | S5 deployment (not before the owner approves deployment) |
| 6 | D15 | The names; signatures | S6 approvals |
| 7 | D19 | The person's NAME | S2 procedure |
| 8 | D22 | WHO keeps the keys and WHERE the second copy is | S2 (encryption can only be switched on after this) |
| 9 | D24 | Key custody (D22) before it can be switched on; the deletion of old files is an operation for the owner | S2 |
| 10 | D25 | Both NAMES | S2 |
| 11 | D26 | Where the off-site copy lives | S2 |
| 12 | N-D2 | Who applies the grants on the server, when, and the FreeRADIUS account name there | S0 review done; installer change in S12/S9 release; production change is an operation |
| 13 | N-D3 | The amount limit for auto-booking (a monetary threshold); whether the phone app can send a header; who compares the statement | S5 |
| 14 | N-D4 | The facts (is Drive on? who holds the settings key?) | S2 |
| 15 | N-D5 | The minimum length and the form of the portal login | S11 |

## 5. Releases

### Release R1: S0 (password security) and S1 (regression tests)

* **Commit:** `da41b1e` on `remediation/s0-s1-password-safety-and-tests` (parent `d14f67c`).
* **Files changed:** `panel/radius.py`, `panel/app.py`, `panel/mod_subview.py`, `panel/mod_portal.py`, `tests/test_pages.py` (3 lines); new: `tests/test_password_safety.py`, `tests/test_freeradius_password_literal.py`, `tests/test_money_integrity.py`, `tests/race_db_up.sh`, `tests/check_freeradius_grants.sh`, `deploy/scan-unsafe-radius-passwords.sql`, `docs/FREERADIUS_DB_GRANTS_REVIEW.md`, `docs/S1_TEST_COVERAGE.md`.
* **Tests added:** 23 password checks (in `test_pages.py` and standalone), 7 live FreeRADIUS checks, 30 money tests (26 defect, 4 control), grants check.
* **Before the fix:** 14 of the password checks failed; live FreeRADIUS test failed (no rule); 26 of 26 defect tests failed on a pure snapshot of `d14f67c`, 4 of 4 controls passed.
* **After the fix:** password checks 23/23, live FreeRADIUS checks pass, full `test_pages.py` 450 ok / 0 failed on a fresh isolated database, the three unit test files pass. The 26 money defect tests stay red by design (their fixes are S2 onward).
* **Migration:** none. **Rollback:** revert the commit.
* **Security review:** closes the stored-password expression path (N-01, N-16). Production data not scanned; the read-only scan file is for the owner to run.
* **Known limit:** one existing "Backup" rule in `test_pages.py` failed once when a test data folder from an earlier run was reused; it passes on a fresh folder (CI always starts fresh). Not investigated further.

### Release R2: reconciliation of the seven historical documents (documentation only)

* **Commit:** see the git log of the remediation branch ("Reconcile the seven historical documents...").
* **Files changed:** `docs/FULL_PROJECT_HEALTH_AUDIT.md` (register now has a source column; new sections 11.8-11.18), `docs/REMEDIATION_MASTER_REPORT.md`, `docs/S1_TEST_COVERAGE.md` untouched. No code, schema, test or configuration changed.
* **What was reviewed:** all seven documents (they are one file, `docs/ACCOUNTING_COLLECTION_REMEDIATION_PLAN.md`; documents 1, 2, 3 and 5 survive only as revision history, change tables, withdrawn-text appendices I, J, K and carried-forward evidence). Every table of changes, every risk table, the 25 unknowns, the 27 questions, the test plan, the gates and the consistency review were read.
* **Totals (counted from the plan):** 41 numbered findings + 10 findings described without an ID (U-01 to U-10) + 1 scenario variant (B3d) = **52 historical findings**, all preserved with their original IDs, descriptions and severities and a source reference; 53 corrections; 51 risks; 46 test-requirement groups; 25 dependency/gate rows; 25 unknowns; 27 decisions.
* **Duplicates and conflicts found:** 13 conflicts between documents and 8 overlapping finding groups (audit doc 11.17). The main one: Appendix K 'safe default' versus 16.6/17.3 'recommended default'. No finding was cancelled by a later document.
* **Findings already fixed with test evidence (historical):** none. Only the new audit findings N-01 and N-16 are fixed (S0).
* **Gate result:** the plan's own gates were mapped onto S0-S12 (audit doc 11.14). Result: S4, S5 and the void/approval part of S6 are BLOCKED by plan step 0b (restore tool) and by names the owner has not given; S2's encryption and restore tool are BLOCKED. Allowed now: S3, the code part of S2, plan step 3, S9, S12, parts of S8/S11 and interim protections.

### Release R3: S2 (backup and restore safety, the parts the plan's gates allow)

* **Commit:** see the git log of the remediation branch ("S2: ...").
* **Scope actually built:** the plan's step 0 code part (E7) and **interim protections** around the existing web-started restore. **Not built, BLOCKED:** plan step 0a (backup encryption: needs D22 key holders and places, D24 switch-on) and 0b (the restore tool: a root command that stops all services and locks the database account; needs D11, D19, D25 names, a whole test machine, and 0a). Findings E19, E23 and the H17-H24 tests therefore stay open or partial.
* **Files changed:** `update.sh` (dump failure and end-marker check), `panel/backuplib.py` (checksum, hold, drain, row-number counters, 5-year retention of safety copies, queue clean-up, kept tables), `panel/app.py` (503 while a restore runs), `panel/mod_bksms.py`, `panel/gsmd.py`, `panel/maintenance.py` (nothing booked or polled during a restore), `panel/mod_backup.py` (delete removes the checksum), `deploy/isp-panel-fwsync` (waits during a restore), `tests/test_money_integrity.py` (S2 tests; E7 harness defines NEW_DIR).
* **Tests:** 9 S2/restore tests written first and red on the current code, green after (E7, E19, S2.hold_during_restore, S2.checksum, S2.evidence_kept, S2.queues_after_restore, S2.fwsync_waits, S2.newer_tables_reported, E21). Full `tests/test_pages.py`: **450 ok, 0 failed** on a fresh isolated database.
* **Before / after evidence:** E7: old `update.sh` exit 0 and a backup file kept after a failing dump; new: stops (exit 7, no file). E21: after loading an older backup the next receipt was CR-000040 (already used); now the number is higher than any used. E19: a collection and a Renew were booked while `job_restore` loaded the database; now both are refused (HTTP 503).
* **Migration:** none (no schema change). **Rollback:** revert the commit; the `.sha256` files are harmless leftovers.
* **Backward compatibility:** older backups and uploads have no checksum: they restore as before and the result says so. The 5-year retention of pre-restore copies uses more disk (each is a full backup); the owner may lower it (D23).
* **Security review:** the hold refuses writes (not reads) while `backuplib` status says a restore is running; a worker that died stops holding after 15 minutes (`HOLD_STALE_SECONDS`). It is a layer, not a lock against someone with root.
* **Not run here:** the real `mariadb`/`mariadb-dump` client path of `load_dump`/`make_dump` (replaced in tests by the disposable database's own commands); a systemd reboot; H17-H24.

### Release R4: S3 (collection and transaction consistency; plan steps 1a, 1b in part)

* **Built:** customer-first locking and fresh reads (`core.lock_customer`) in Collection, Renew, Activation, Add Balance, list Mass Renew; collector row locked for the daily limit; `core.money_retry` (up to 2 retries on deadlock / lock timeout); deadlocks no longer swallowed in appnotify, radius, undo_renewal, mod_bksms, db.module_off; TrxID check fails closed; relative guarded balance update on Renew-from-balance; charge bulk "paid" claim; deposit and recharge correction read after the lock; quick protection against deleting workflow payments.
* **Tests (red on baseline, green now):** A3, B1, B2, B3, C1, C2, C4, E1, E2, E4, F1, F5. Controls B1c, C.chain, C.low_balance stay green. Full `tests/test_pages.py`: 450 ok, 0 failed (run before the last small db.py change; rerun needed).
* **Still red by design (later phases):** A1/A1b/A2/A4/E16 (S5), C3/C5/U-04/E15 (S6), D2/E13 (S4), E5 (S7).
* **NOT done in S3:** E11 (maintenance stale snapshot) and E8 have no test yet; `_resync` still reads a stale snapshot. B3d, U-07, U-08, U-09 not addressed.
* **Migration:** none. **Rollback:** revert the commit.

### Release R5: S3 completion, then S9, S11, S12 and plan step 3 (independent, approved parts)

* **Commit:** `b82ea89`. Earlier commits: R1 `da41b1e`, R2 `0a6b864`, S2 tests `d7e95d7`, R3 `4b7b45c`, R4 `2e63330`. All on the local branch; nothing pushed.
* **Phase 1 reconciliation:** all five earlier commits were inspected. The register already said C1 and C2 were PARTIALLY FIXED; the contradiction was only in the last progress message, which listed C1/C2 among tests that turned green. Distinction now written in the C1/C2 rows: a green test means the dangerous deletion is refused, not that the finding is resolved.
* **New tests (the money suite has 47 tests after this release):** E8, E11, B3d, U-07, U-08, U-09, S9, N-06, N-09, N-12, plan step 3 links. Red on the audited baseline `d14f67c` and green now: E8, E11, U-07, N-06, N-09, S9, plan step 3 links, C3, C5, E15. Not reproduced on the baseline (guards only): B3d, U-08, U-09.
* **Full runs on fresh isolated databases:** `tests/test_pages.py` **450 ok, 0 failed** (exit 0); money suite 47 tests: 41 pass, 6 fail. The 6 are open by design and belong to blocked phases: A.pairs, A2, A4, A.no_trxid (TrxID registry, S5), E13 (request keys, S4), E5 (POS code registry, S5/S7). The three other unit test files were not re-run in this release.
* **Migration:** schema file only, additive and idempotent: two keys on `payments`, two nullable columns `charge_id` and `collection_id` with keys. Rollback: drop those keys and columns (nothing reads them except the receipt void, which falls back to the note search when they are empty). Not applied to any production database.
* **Backward compatibility:** installer change (E9) applies to new installs only. gunicorn now refuses to start without `PANEL_SECRET_KEY` (install.sh always writes it). Deleting a paid charge, a person with a balance, or a workflow-made payment is now refused where it used to succeed.
* **Not done and why:** plan step 3 view `payments_live`, `voided_at` and switching the readers (large, touches all totals, needs before/after comparison); S12 items N-08, N-10, N-14, N-15; S8 items E10, E17, E18, U-03 (need names D7/D10 or the registry); S11 password policy (N-D5 values missing); S7 constraints and reconciliation job (wait for S5/S6). S4, S5 and the void/approval part of S6 stay BLOCKED by plan step 0b and missing owner names.
* **Test environment note:** the scratch folder with the earlier Python environment was cleared by the system; it was recreated (venv with flask, pymysql, cryptography, pillow, with the owner's approval). The disposable MariaDB was given SUPER for the throwaway test user only to measure the flush setting.
* **Production:** not accessed or changed.

### Release R6: status verification and decision worksheet (documentation only)

* **Verified 2026-12-21:** branch `remediation/s0-s1-password-safety-and-tests`, HEAD `8966ae4`, 8 commits on top of `f294bab`/`d14f67c` (da41b1e, 0a6b864, d7e95d7, 4b7b45c, 2e63330, b82ea89, 8966ae4 plus the audited base), working tree clean apart from older untracked screenshots and checklist files that are not mine. No history was rewritten.
* **Tests exist in the repository:** `tests/test_money_integrity.py` lists 47 tests (the ids named in this report are all present); `tests/test_password_safety.py`, `tests/test_freeradius_password_literal.py`, `tests/check_freeradius_grants.sh`, `tests/race_db_up.sh`. Last results: `test_pages.py` 450 ok / 0 failed; money suite 41 passed / 6 failed; unit files exit 0.
* **N-12:** confirmed in the real install, update and restore paths, and on an upgrade from the audited schema (see the N-12 row).
* **Statuses kept as instructed:** C1, C2, C5 PARTIALLY FIXED; B3d, U-08, U-09 UNVERIFIED; E9 and N-09 production deployment status UNVERIFIED.
* **Six outstanding money tests (dependencies, not weakened):** A.pairs, A2, A4, A.no_trxid need the TrxID registry (S5, plan 2a); E13 needs request keys (S4, plan 1c); E5 needs a POS-code uniqueness rule (S5/S7). All of S4/S5 wait for plan step 0b (restore tool) and the names in `docs/OWNER_DECISION_WORKSHEET.md`.
* **Production:** not accessed. No push, merge or deploy.

## 6. Findings register: current status

Statuses use the audit's words. A finding not listed in a release stays as it was in the audit: OPEN, UNVERIFIED or OWNER DECISION REQUIRED. Original severities are in
`docs/FULL_PROJECT_HEALTH_AUDIT.md` section 11.4 and are not changed.

| ID | Description | Original severity | Status now | Release | Evidence / note |
|---|---|---|---|---|---|
| A1 | A bKash TrxID entered by hand as a reseller top-up can be credited again when the portal confirms the same TrxID later (no race needed) | High (risk table s.14) | **OPEN** | - | No change yet |
| A1b | A collector books TrxID T; a seller top-up checkout later settles with the same T and both are booked | High (grouped with A1) | **OPEN** | - | No change yet |
| A2 | Collector and bKash SMS race on one TrxID: expiry +60 days from one payment | High | **OPEN** | - | No change yet |
| A3 | `trx_used()` swallows every exception, so a failed lookup counts as 'not found' | High (grouped with A) | **FIXED (branch only, not deployed)** | R4 | Regression test red on the audited baseline, green after the S3 change (isolated database). Reconciliation of production balances NOT done (production not accessed). |
| A4 | A TrxID that only sits in an `ignored`/`unmatched` SMS row is refused as 'already booked' though no money was booked | Not rated separately | **OPEN** | - | No change yet |
| B1 | Two collectors collect from one expired customer at once: two receipts, +60 days | High | **FIXED (branch only, not deployed)** | R4 | Regression test red on the audited baseline, green after the S3 change (isolated database). Reconciliation of production balances NOT done (production not accessed). |
| B2 | Two collectors pay one unpaid charge at once: second money credited to nothing | High | **FIXED (branch only, not deployed)** | R4 | Regression test red on the audited baseline, green after the S3 change (isolated database). Reconciliation of production balances NOT done (production not accessed). |
| B3 | Daily collection limit is not safe under concurrency | Not rated separately (grouped with B1/B2: High) | **FIXED (branch only, not deployed)** | R4 | Regression test red on the audited baseline, green after the S3 change (isolated database). Reconciliation of production balances NOT done (production not accessed). |
| B6 | Lock order differs between workflows (seller then customer, against customer then seller): deadlock | High (E6 related) | **FIXED (branch only, not deployed)** | R4 | Regression test red on the audited baseline, green after the S3 change (isolated database). Reconciliation of production balances NOT done (production not accessed). |
| B3d | Deadlock between collections of different customers that already have RADIUS rows | Not rated separately | **UNVERIFIED** | R5 | Not reproduced in 6 neighbouring-name pairs on d14f67c (test B3d.neighbour_deadlock passes before and after). Kept as a guard. |
| C1 | Payment deleted, then the receipt voided: receipt says everything undone, expiry stays +30 days; payment delete leaves expiry, cost, upline profit, ch | High | **PARTIALLY FIXED** | R5 | DISTINCTION (replaces the loose wording in the last progress message): the regression test C1.delete_payment is green because a payment made by a renewal, charge, collection or bKash can no longer be deleted (quick protection). That is only half of the finding: a payment added by hand can still be hard-deleted, and nothing reverses it. The required design (append-only void record with linked ledger lines, Test J) is plan step 4, BLOCKED. So C1 stays PARTIALLY FIXED, not FIXED. |
| C2 | Deleting a reseller customer's renewal does not refund the reseller cost and keeps the upline margin; orphan `payment_credits` | Medium | **PARTIALLY FIXED** | R5 | Same distinction as C1: test C2.delete_reseller_renewal is green because that deletion is refused. Refund of the reseller cost and upline profit through a void is plan step 4, BLOCKED. |
| C3 | Mass 'unpaid' on a collected charge makes the charge due again while receipt and payment remain | Not rated separately | **FIXED (branch only, not deployed)** | R5 | Test C3.mass_unpaid red on d14f67c, green now: 'unpaid' is refused for a charge paid through a collection receipt. Production reconciliation not done. |
| C4 | Mass 'paid' twice at once creates two payments for one charge | Not rated separately | **FIXED (branch only, not deployed)** | R4 | Regression test red on the audited baseline, green after the S3 change (isolated database). Reconciliation of production balances NOT done (production not accessed). |
| C5 | Voiding the receipt of a charge matches charges by name, so a different same-name charge becomes unpaid | Not rated separately | **PARTIALLY FIXED** | R5 | Test C5.void_same_name green: payments made from now on carry charge_id and collection_id and the receipt void uses them. Payments made before this release have no link and keep the note-text search (same-name risk remains for them). |
| C6 | A void bKash receipt keeps its TrxID blocked for ever | Not rated separately | **OPEN** | - | No change yet |
| E1 | Cash deposit: the collector row is locked but the next read uses the old snapshot, so the same cash is handed over twice | High | **FIXED (branch only, not deployed)** | R4 | Regression test red on the audited baseline, green after the S3 change (isolated database). Reconciliation of production balances NOT done (production not accessed). |
| E2 | Recharge correction applied twice by two requests (same stale-snapshot mistake) | High | **FIXED (branch only, not deployed)** | R4 | Regression test red on the audited baseline, green after the S3 change (isolated database). Reconciliation of production balances NOT done (production not accessed). |
| E3 | Reverting a bKash renewal loses the customer's money (credit of `mod_bksms.py:175` / `bkash.py:320` not refunded) | High | **OPEN** | - | No change yet |
| E4 | Renew from balance writes back a balance read earlier (`UPDATE subscribers SET balance = %s`) | Not rated separately | **FIXED (branch only, not deployed)** | R4 | Regression test red on the audited baseline, green after the S3 change (isolated database). Reconciliation of production balances NOT done (production not accessed). |
| E5 | POS approval codes have no uniqueness check; one slip can be used twice | Not rated separately | **OPEN** | - | No change yet |
| E6 | Four places swallow every error, so a deadlock there can leave half a booking saved and a success shown | High (very low likelihood) | **FIXED (branch only, not deployed)** | R4 | Regression test red on the audited baseline, green after the S3 change (isolated database). Reconciliation of production balances NOT done (production not accessed). |
| E7 | A failed database dump can pass as a good update backup (`true` ends the command group) | High | **FIXED (branch only, not deployed)** | R3 | Test E7.failed_dump: FAILS on the old update.sh (exit 0, backup kept), PASSES on the new one (stops with 'The database backup failed'). The real mariadb-dump was not run here (a fake failing dump was used). |
| E8 | Mass renewal from the customer list is one large transaction | Medium | **FIXED (branch only, not deployed)** | R5 | Test E8.mass_renew_one_by_one: ERROR 1213 reaches the user on d14f67c, passes now (a deadlock skips only that customer; the others stay renewed and charged once). |
| E9 | InnoDB `innodb_flush_log_at_trx_commit = 2` can lose the last second of saved payments after a power cut | High (very low likelihood) | **PARTIALLY FIXED** | R5 | install.sh now sets innodb_flush_log_at_trx_commit = 1 (test S9.durability red on d14f67c, green). Measured on the disposable MariaDB: about 3 ms vs 2.2-2.3 ms per commit (up to 4.1 ms in one run). A server that is already installed is not changed by the repository: the owner or operator must apply it there (not done; production not accessed). **Production deployment status: UNVERIFIED** (the live MariaDB setting was not read or changed). |
| E10 | A portal payment for a deleted customer can never be booked (error, rollback, retried for ever) | Medium | **OPEN** | - | No change yet |
| E11 | Maintenance can put a customer who just paid back into the expired group (stale snapshot in one transaction) | Medium (very low likelihood) | **FIXED (branch only, not deployed)** | R5 | Test E11.maintenance_stale: a customer who paid while the batch ran was put into the expired group on d14f67c; green now (the batch re-reads each customer under FOR UPDATE). |
| E12 | Restoring an older backup keeps tables that are newer than the dump | High (none until the registry exists) | **PARTIALLY FIXED** | R3 | A restore now keeps newer tables and names them in the result (S2.newer_tables_reported). The per-table restore rule of plan 11.3 for the future registry tables is not built. |
| E13 | No server-side double-submit protection on Renew, Activation, Add Balance, Payments, Mass Payment, user balance, transfers | High | **OPEN** | - | No change yet |
| E14 | bKash SMS money added to the wrong customer's balance cannot be reversed (ledger line has no `kind`) | Not rated separately | **OPEN** | - | No change yet |
| E15 | A person with a balance can be deleted; their renewals can no longer be reverted | Not rated separately | **FIXED (branch only, not deployed)** | R5 | Test E15.delete_with_balance red on d14f67c, green now (a person with a balance cannot be deleted). |
| E16 | The TrxID in bKash's own answer is not cleaned or checked (only cut to 64) | Not rated separately | **OPEN** | - | No change yet |
| E17 | Old maintenance code keeps running during an update | Not rated separately | **OPEN** | - | No change yet |
| E18 | A bKash payment not confirmed within 3 days is never checked again (row stays `pending`) | Medium | **OWNER DECISION REQUIRED** | - | No change yet |
| E19 | Payments go on while a restore runs | High (only when someone restores) | **PARTIALLY FIXED** | R3 | Interim hold: money requests, SMS intake, modem, maintenance refuse while a restore runs (S2.hold_during_restore, E19.payments_during_restore: red on baseline, green now; job_restore drains open transactions first). NOT the plan's design (stop all services, lock the database account, root command): H17-H24 NOT RUN. |
| E20 | Only the newest 3 safety copies are kept | High (only when someone restores) | **PARTIALLY FIXED** | R3 | Safety copies made before a restore are kept 5 years (D23) instead of the newest 3 (S2.evidence_kept). The off-site copy requirement (D22/D26) is not built. |
| E21 | Receipt and payment numbers can be given out again after loading an older dump | High (only when someone restores) | **FIXED (branch only, not deployed)** | R3 | job_restore captures every table's next row number and applies it after the load (E21.numbers_after_restore through the real job_restore, with a real dump and load: red on baseline, green now). The panel's own mariadb client path (load_dump) was replaced by the disposable database's command in the test. |
| E22 | Ledger lines do not name their payment; Revert deletes the profit records; links live in note text | Not rated separately | **PARTIALLY FIXED** | R5 | Plan step 3, first part only: payments.charge_id and collection_id exist and are written for charge payments of a collection. Not done: the view payments_live, voided_at, links for renewal payments, ledger-line links, switching the readers. |
| E23 | Backups are not encrypted and have no checksum | High (likelihood unknown) | **PARTIALLY FIXED** | R3 | A sha256 sidecar is written for every new backup and checked before a restore (S2.checksum). Encryption and key management are BLOCKED (D22 names/places). |
| E24 | A restore brings back old waiting messages and disconnects (`outbox`, `coa_queue`) | Medium | **PARTIALLY FIXED** | R3 | After a restore, pending outbox rows are held back and the disconnect queue is dropped (S2.queues_after_restore). Plan test H23 (end to end with bKash simulated) NOT RUN. |
| E25 | A bKash payment pending in the backup can be booked twice after a restore | High (only when someone restores) | **OPEN** | R3 | Only a warning was added: the restore result says how many unfinished bKash payments came back as pending. The double-booking protection is the TrxID registry (S5, BLOCKED). |
| E26 | Customers, staff and routers added after the backup disappear; `isp-panel-fwsync` then removes their firewall rules | Medium | **PARTIALLY FIXED** | R3 | The firewall sync leaves rules alone while a restore runs (S2.fwsync_waits). Customers and routers added after a backup are still lost by an older backup (unavoidable). |
| U-01 | bKash money can be entered with no TrxID at all (Payments add, customer balance, Mass Payment, Activation/Renew, reseller balance) | Medium (risk table: 'bKash entered with no TrxID') | **OPEN** | - | No change yet |
| U-02 | Accepted TrxID lengths differ by entry point (collector 8-12, by hand 6-20, SMS 6-20) | Not rated | **OPEN** | - | No change yet |
| U-03 | A `working` SMS row left by a stopped service hides and blocks that TrxID | Not rated | **UNVERIFIED** | - | No change yet |
| U-04 | `charge_delete` and mass 'delete' remove charges that are already paid | Not rated | **FIXED (branch only, not deployed)** | R5 | Test U04.delete_paid_charge red on d14f67c, green now (single and bulk delete refuse a paid charge). |
| U-05 | Audit trail for deletion is weak (username and amount only) and audit rows are purged after 365 days | Not rated | **OWNER DECISION REQUIRED** | - | No change yet |
| U-06 | The backup that update.sh takes leaves out some tables (the history tables are ignored), so it is not a complete way back | Not rated | **UNVERIFIED** | - | No change yet |
| U-07 | Four writers skip the customer row (payment_delete, charge_paid, charge_delete, charges_bulk): deadlocks return when they mix with other workflows | Not rated (modelled: 9 deadlock pairs of 253) | **FIXED (branch only, not deployed)** | R5 | Charge paid/delete/bulk and payment delete lock the customer first; test U07.bulk_vs_collect: 2 payments for one charge on d14f67c and on the previous commit, 1 now. A deadlock between these writers was NOT reproduced; the double payment was. |
| U-08 | Seller-to-seller transfers (user_transfer, admin_balance) and auto renew lock rows in an order that is not by id | Not rated | **UNVERIFIED** | R5 | Defensive fix (people rows locked together in id order in user_transfer and admin_balance). A deadlock was NOT reproduced on the baseline; test U08.transfers_conserve is a control (money conserved, no error) and passes both before and after. |
| U-09 | A person can be a seller in old records and a collector now: voiding an old renewal can refund a collector, and one row is locked at two different ste | Not rated | **UNVERIFIED** | R5 | Not reproduced: test U09.former_seller_collector passes on the baseline too, so it is a guard only. |
| U-10 | Old payments without exact links (links_complete = 0) cannot be voided when their notes do not add up: they need an ordinary correction | Not rated ('Open risk' in 16.7) | **OPEN** | - | No change yet |
| N-01 | A stored customer password written between back quotes is run by FreeRADIUS as an expression (including its SQL function) | Critical (audit) | **FIXED (branch only, not deployed)** | R1 | S0 tests 23/23 pass inside test_pages and standalone; live FreeRADIUS test passes. Existing data on production NOT scanned (owner runs deploy/scan-unsafe-radius-passwords.sql). |
| N-02 | The FreeRADIUS database account has write access to every table of the panel database | High (audit) | **OWNER DECISION REQUIRED** | R1 | Least-privilege grants proven on the isolated database; production grants not changed (server details missing). |
| N-03 | The bKash SMS booking path trusts unauthenticated text, and its secret token is part of the URL that web server and gunicorn logs record | High (audit) | **OPEN** | - | No change yet |
| N-04 | No database-level integrity: 0 foreign keys and 0 CHECK constraints in `sql/panel_schema.sql`; money tables are mutable rows | High (audit) | **OPEN** | - | No change yet |
| N-05 | No reconciliation, no period close: balances are cached numbers and nothing checks them against the ledger lines | High (audit) | **OPEN** | - | No change yet |
| N-06 | During 'Switch profile' every action is logged under the switched-in user; only one `switch_profile` row names the real person | Medium (audit) | **FIXED (branch only, not deployed)** | R5 | Test N06.switch_attribution red on d14f67c, green: audit detail now says who acted while switched. The audit row's admin column still shows the switched-into account. |
| N-07 | Customer passwords are the PPPoE passwords: stored in clear text, minimum 4 characters (staff-set) or 6 (portal), and the same secret opens the custom | Medium (audit) | **OPEN** | - | No change yet |
| N-08 | Small non-atomic checks: login failure count, 2FA backup-code use, and the switched session skips the password-change sign-out | Low (audit) | **OPEN** | - | No change yet |
| N-09 | `PANEL_SECRET_KEY` falls back to a random key per process; `update.sh` ensures `PANEL_SETTINGS_KEY` but not `PANEL_SECRET_KEY` | Low (audit) | **FIXED (branch only, not deployed)** | R5 | Test N09.secret_key red on d14f67c, green: gunicorn without PANEL_SECRET_KEY now stops at start-up. Installed servers already have the key (install.sh writes it); not verified on production. **Production deployment status: UNVERIFIED** (production was not accessed; whether the live service has PANEL_SECRET_KEY set was not checked). |
| N-10 | Request size limit is 4 GB in Flask; the 20 MB rule checks only `Content-Length` and relies on Caddy | Low (audit) | **OPEN** | - | No change yet |
| N-11 | The test suite has no concurrency, idempotency, deletion-integrity or restore test; 0 occurrences of Thread/concurrency in `tests/test_pages.py` | High (audit) | **PARTIALLY FIXED** | R1 | 30 money tests added (26 red on the baseline by design); blocked plan tests listed in docs/S1_TEST_COVERAGE.md. |
| N-12 | `payments` has no index on `received_by` or `payer_id`, which dashboards, profile pages and profit reports filter on | Low (audit) | **FIXED (branch only, not deployed)** | R5 | payments indexes idx_received and idx_payer added (schema, additive, idempotent). Test N12.payment_indexes: it passes on the 'baseline' run only because the test helper loaded the NEW schema into that database; the audited schema file has no such index (checked by reading sql/panel_schema.sql of d14f67c). No EXPLAIN on production-sized data. Verified 2026-12-21 on real paths: (a) fresh install path = `mariadb < sql/panel_schema.sql` (install.sh:420); (b) update path = same file (update.sh:137); (c) restore path = apply_schema() runs the same file (backuplib). Upgrade test: schema of d14f67c loaded, then the new file applied twice: idx_received (received_by, paid_at) and idx_payer (payer_id, paid_at) appear, second apply no error. No migration file is needed (the schema file is the idempotent baseline). |
| N-13 | 102 `except Exception` blocks, 15 of them end at once in pass/continue (E6 lists the four that matter for money) | Medium (audit) | **OPEN** | - | No change yet |
| N-14 | Dependencies are Ubuntu packages without version pins; secrets stay plaintext when `python3-cryptography` is missing | Low (audit) | **OPEN** | - | No change yet |
| N-15 | A queued disconnect is dropped after one day and the failed-kick back-off lives only in memory | Low (audit) | **OPEN** | - | No change yet |
| N-16 | A customer who sets a password wrapped in single or double quotes can no longer log in | Low (audit) | **FIXED (branch only, not deployed)** | R1 | Same rule and tests as N-01. |

## 7. Production, CI and deployment confirmation

* Production servers and databases: **not accessed**. No production data, grants or credentials were read or changed.
* No push, no pull request, no merge, no deployment. The remediation commits exist only in the local branch.
* CI on GitHub: **not run** (it runs on pushes to `main`). Local equivalents are listed per release.
