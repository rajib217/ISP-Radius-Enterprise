# Remediation master report

**Project:** ISP RADIUS Enterprise panel. **Branch:** `remediation/s0-s1-password-safety-and-tests` (local; never pushed, never merged).
**Authority and policy:** the owner's messages of 2026-12-21 and 2026-12-22. On 2026-12-22 the owner **removed the Owner Decision process** (D1-D27, N-D1 to N-D5, the worksheet, per-step sign-off, named appointments, second-person approval). The active rules are in `docs/REMEDIATION_POLICY.md`. Nothing here authorises a merge, a push to `main` or a production deployment.
**CI note:** `.github/workflows/deploy.yml` runs only on a push to `main` (or by hand) and deploys production after its five jobs pass. Nothing was pushed, so nothing ran
on GitHub and nothing deployed. The same checks were run locally (see each release).
**Production:** not accessed or modified by any release below.

---

## 1. Rules followed in every release

Dedicated branch, never `main`. Tests before the change, shown failing on the defective baseline and passing after. Isolated MariaDB (`race_*`) only. Original finding IDs
kept. No payment or ledger hard deletion in new code; void and reversal records are append-only and linked. Financial errors are not swallowed. One lock order. Every migration
reviewed for backward compatibility and rollback; money-table changes rehearsed on a restored backup (an isolated copy) before they are called ready. A finding is FIXED only after
its regression tests pass and the reconciliation checks that apply to it succeed. One release at a time; stop before deployment.

## 2. Active remediation plan (technical prerequisites only)

Replaces the earlier plan and its decision and BLOCKED tables (they were owner-decision based and are withdrawn; the history is in git and in the superseded sections of the audit documents). The practical default that replaced each old question is in `docs/REMEDIATION_POLICY.md` section 3.

| Phase | Scope | Findings | Real technical prerequisite | Status |
|---|---|---|---|---|
| S0 | FreeRADIUS password security | N-01, N-16, N-02 | applying the grants on a live server is a server task (see the grants review) | DONE on the branch (R1) |
| S1 | Regression and concurrency tests | N-11, all money findings | isolated database | DONE (R1, extended each release) |
| S2 | Backup and restore safety | E7, E12, E19-E21, E23-E26, U-06 | encryption needs a key file outside the backups; the full restore tool needs a systemd test machine | E7, E21 FIXED; others PARTIAL (interim protections, R3) |
| S3 | Collection and transaction consistency | A3, B1, B2, B3, B3d, B6, C4, E1, E2, E4, E6, E8, E11, U-07-U-09 | none | DONE (R4, R5) |
| PAY | Administrator-only payment entry | (new rule) | none | DONE (R7) |
| S4 | Idempotency for every money form | E13 | a new table `op_requests` with its restore rule | NEXT |
| S5 | TrxID registry and bKash controls | A1, A1b, A2, A4, C6, E16, E5, U-01-U-03, N-03 | a short panel stop during that one release | after S4 |
| S6 | Void and reversal model | C1, C2, C3, C5, E3, E14, E15, E22, U-04, U-10 | after S4 and S5 (it reuses their locks and keys); plan step 3 view and readers need a before/after totals comparison | partly done (links, deletion guards) |
| S7 | Reconciliation job and constraints | N-04, N-05, U-05 | after S6 | later |
| S8 | Portal, gateway and maintenance edge cases | E10, E17, E18 | after S5 | later |
| S9 | Durability | E9 | applying it to a live server is a server task | DONE in the installer (R5); production UNVERIFIED |
| S10 | Restore side effects | E24, E26 | same as S2 | partial |
| S11 | Audit attribution and password policy | N-06, N-07, N-13 | none | N-06 done; password minimum (8) to do |
| S12 | Performance and reliability | N-08, N-09, N-10, N-12, N-14, N-15 | none | N-09, N-12 done; rest to do |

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
* **Six outstanding money tests (dependencies, not weakened):** A.pairs, A2, A4, A.no_trxid need the TrxID registry (S5, plan 2a); E13 needs request keys (S4, plan 1c); E5 needs a POS-code uniqueness rule (S5/S7). All of S4/S5 wait for plan step 0b (restore tool) and the names in `docs/OWNER_DECISION_WORKSHEET.md` (removed in R7; superseded).
* **Production:** not accessed. No push, merge or deploy.

### Release R7: owner-decision process removed; Administrator-only payment entry

* **Commit:** see the git log (message "Remove the owner-decision process; Administrator-only payment entry").
* **Documentation:** `docs/OWNER_DECISION_WORKSHEET.md` deleted (it stays in git history). New `docs/REMEDIATION_POLICY.md` (practical defaults, the payment-entry route map, safeguards that stay, genuine technical prerequisites, simplified sequence). The historical plan and the audit now start with a notice that their owner-decision requirements are superseded; their findings, evidence and designs are unchanged. This report's decision register and BLOCKED list were replaced by section 2 (technical prerequisites only). Code comments that cited decision numbers were reworded.
* **Code:** `core.require_admin_payment_entry()` and `@core.admin_enters_payments`; applied to `/payments/add`, `/collect/<id>` (POST), `/subscribers/<id>/renew`, `/subscribers/activate`, mass-activate, mass-payment, bulk renew, Add Balance (positive amount), charge paid (single and bulk), `/bkash-payments/add`, `/admins/balance` (positive amount). Administrator may post a collection (previously only the collector role could). Trusted callbacks, SMS intake, portal self-activation and auto renew are not human-role checks and were not changed.
* **Tests:** new money tests PAY.non_admin_denied (red before: reseller, sub-reseller, collector and staff could record payments on most routes), PAY.admin_allowed, PAY.system_paths_work, PAY.reads_unchanged; 5 checks added to `tests/test_pages.py`. The legacy accounting block of `test_pages.py` (reseller/collector flows written when they could enter payments) now runs with the entry gate lifted, because it checks accounting arithmetic, not who may enter; the gate is tested separately and back in force before the S0 and payment-entry checks. Money tests that used collectors to post collections now use administrator accounts (`mk_collector`), and the cash-in-hand tests insert a collection directly (`give_cash`). No test was removed or relaxed to pass.
* **Results (fresh isolated databases):** `tests/test_pages.py` 455 ok, 0 failed; money suite 51 tests: 45 passed, 6 failed (A.pairs, A2, A4, A.no_trxid, E13.double_submit, E5.pos_code: the same six outstanding tests of S4/S5). The plan test `D2` (a manual Renew racing a collection) passed in this run and failed in an earlier one: it depends on which request wins, because a manual Renew does not check whether the package was just renewed. It stays a defect test; the fix belongs with request keys (S4).
* **Not changed:** read permissions of payment history, receipts and reports. `/my-users/balance` (a seller moving their own balance) and `/collect/deposit` are not payment entry and are unchanged.
* **Production:** not accessed or changed. No push, merge or deploy.

## 6. Findings register: current status

Statuses use the audit's words. A finding not listed in a release stays as it was in the audit: OPEN or UNVERIFIED. Original severities are in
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
| E18 | A bKash payment not confirmed within 3 days is never checked again (row stays `pending`) | Medium | **OPEN** | - | No change yet |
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
| U-05 | Audit trail for deletion is weak (username and amount only) and audit rows are purged after 365 days | Not rated | **OPEN** | - | No change yet |
| U-06 | The backup that update.sh takes leaves out some tables (the history tables are ignored), so it is not a complete way back | Not rated | **UNVERIFIED** | - | No change yet |
| U-07 | Four writers skip the customer row (payment_delete, charge_paid, charge_delete, charges_bulk): deadlocks return when they mix with other workflows | Not rated (modelled: 9 deadlock pairs of 253) | **FIXED (branch only, not deployed)** | R5 | Charge paid/delete/bulk and payment delete lock the customer first; test U07.bulk_vs_collect: 2 payments for one charge on d14f67c and on the previous commit, 1 now. A deadlock between these writers was NOT reproduced; the double payment was. |
| U-08 | Seller-to-seller transfers (user_transfer, admin_balance) and auto renew lock rows in an order that is not by id | Not rated | **UNVERIFIED** | R5 | Defensive fix (people rows locked together in id order in user_transfer and admin_balance). A deadlock was NOT reproduced on the baseline; test U08.transfers_conserve is a control (money conserved, no error) and passes both before and after. |
| U-09 | A person can be a seller in old records and a collector now: voiding an old renewal can refund a collector, and one row is locked at two different ste | Not rated | **UNVERIFIED** | R5 | Not reproduced: test U09.former_seller_collector passes on the baseline too, so it is a guard only. |
| U-10 | Old payments without exact links (links_complete = 0) cannot be voided when their notes do not add up: they need an ordinary correction | Not rated ('Open risk' in 16.7) | **OPEN** | - | No change yet |
| N-01 | A stored customer password written between back quotes is run by FreeRADIUS as an expression (including its SQL function) | Critical (audit) | **FIXED (branch only, not deployed)** | R1 | S0 tests 23/23 pass inside test_pages and standalone; live FreeRADIUS test passes. Existing data on production NOT scanned (owner runs deploy/scan-unsafe-radius-passwords.sql). |
| N-02 | The FreeRADIUS database account has write access to every table of the panel database | High (audit) | **OPEN** | R1 | Least-privilege grants proven on the isolated database; production grants not changed (server details missing). |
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
