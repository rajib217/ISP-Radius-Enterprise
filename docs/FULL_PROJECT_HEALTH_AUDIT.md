# Full Project Health Audit and Implementation Readiness Assessment

> **NOTICE (2026-12-22): owner-decision requirements are SUPERSEDED.** Wherever this audit mentions owner decisions D1-D27, N-D1 to N-D5, the decision worksheet, approvals, named people or "OWNER DECISION REQUIRED", that is the state on 2026-12-20 and is **no longer an active requirement**. The active policy is `docs/REMEDIATION_POLICY.md` (practical defaults, administrator-only payment entry, genuine technical prerequisites only). The findings and their evidence are unchanged.

**Project:** ISP RADIUS Enterprise panel (Flask, MariaDB, FreeRADIUS, MikroTik)
**Audited commit:** `d14f67ceb48c27fb7e3e55d869bb3243973cc9ce` (2026-12-13, "radius login"), branch `main`, equal to `origin/main`
**Audit date:** 2026-12-20
**Type:** AUDIT ONLY. No application code, schema, migration, test, configuration, workflow or data was changed. Nothing was committed, pushed, merged or deployed. Production was not accessed.
**This document is not an approval to implement anything.** Each fix needs the owner's explicit written approval.

### How to read this document

| Word | Meaning |
|---|---|
| **Experimentally confirmed** | A script or test was run in this audit on a throw-away local database or process, and its output was seen |
| **Static** | Read in the code or configuration; not run |
| **Unverified** | The repository cannot show it. It may be true or false in production |
| **Not executed** | A check that exists or was planned but was not run in this audit. Nothing here claims it passed |

Severity words for **new** findings are this audit's judgement from the code and the isolated runs. Likelihood in production is never measured: **no row in this document says that something has happened in production.** Every earlier finding keeps its original ID and its original severity (section 11); this audit does not downgrade, replace or close any of them.

---

## 1. Executive Summary

**Verdict.** The panel is a large, actively maintained application with a strong set of guards in several places (CSRF on every POST, per-endpoint permissions, seller scoping, parameterised SQL, guarded balance updates, a 427-line page suite that passes). **It is not ready for new financial features, and it is not safe to treat its money paths as internally consistent.** Every money defect found in the earlier audit is still present in the current code. Several were reproduced again today. One new, more serious security finding (N-01) was found in how customer passwords reach FreeRADIUS.

**Is the software ready for controlled remediation?** Yes for *starting* remediation of the money paths, **after** the owner approves a specific step and the missing tests are written first (section 16). No for anything that changes production data, schema or restore behaviour without a rehearsal on a restored copy.

| Measure | Result |
|---|---|
| Earlier findings carried into this audit | **52** (A1-A4, B1-B3, B6, C1-C6, E1-E26, plus 10 that the earlier text described without an ID) |
| Earlier findings by status | OPEN **41**, UNVERIFIED **8**, OWNER DECISION REQUIRED **3**, PARTIALLY FIXED **0**, FIXED **0**, TEST PENDING **0** |
| Earlier findings that still reproduce today on the isolated database | **19 scenarios re-run; 18 defects still reproduce** (A1, A1b, A2, A3, A4, B1, B2, B3, B6, C1-C6, E1, E2, E3); the 19th, B1c (the same form twice), is correctly refused |
| New findings in this audit | **16**: Critical 1, High 5, Medium 3, Low 7 |
| Tests actually executed | Four existing test files, all exit 0 (section 2.4); 19 reproduction scenarios; 1 private FreeRADIUS experiment |
| Tests not executed | Three shell checks that need root on a throw-away machine, the net-snmp part of the SNMP test, anything on production |
| Code or database changes | **None** (git status shows only the two untracked documents) |

**Five things the owner should know first**

1. **Money paths (P0).** TrxID duplication, concurrent collection, payment deletion, cash deposit, recharge correction and bKash renewal reversal are all still open and still reproduce. None has a fix; the proposed designs in the earlier plan have **not** been implemented and no regression test exists for any of them (N-11).
2. **Customer password handling (N-01).** A stored password written between back quotes is evaluated by FreeRADIUS, and its database account can write to every table (N-02). This was confirmed only on a private local FreeRADIUS test, not on production. It needs a code rule and a read-only scan, and it deserves to be decided before the money work.
3. **bKash SMS booking (N-03)** trusts text whose secret token is part of the web address that is logged.
4. **Backup and restore (E7, E12, E19-E26)** remain the largest recovery risk: a failed dump can pass, restores do not stop payments, backups are not encrypted, and no restore of a full backup is tested in CI.
5. **0 of 27 owner decisions (D1-D27) have been answered.** Many fixes cannot start without them (section 14).

---

## 2. Repository Baseline

### 2.1 Version control

| Item | Value |
|---|---|
| Branch | `main`, equal to `origin/main` |
| Commit | `d14f67ceb48c27fb7e3e55d869bb3243973cc9ce`, 2026-12-13, "radius login" |
| Recent commits | f294bab "@@ fix", 5842e6b "search", 3d40c17 "activation page", 5eb4cb1 "click booked" |
| Working tree at the start | `?? docs/ACCOUNTING_COLLECTION_REMEDIATION_PLAN.md` only (a document, untracked, preserved as it was) |
| Working tree now | The same file, plus this document |
| Tracked files | 281 (panel 248, tests 9, sql 7, deploy 8, docs 2, one workflow) |

The commit is the same commit the earlier audit used. **No application file changed between the earlier audit and this one**, so the earlier line references still apply, and a finding cannot have been fixed by a later commit.

### 2.2 Size and structure

| Item | Value |
|---|---|
| Python modules in `panel/` | 65, about 25,998 lines (largest: `app.py` 2,062, `mod_people.py` 1,773, `mod_tickets.py` 958, `mod_subs.py` 916, `core.py` 887, `backuplib.py` 843, `mod_nas.py` 797, `maintenance.py` 790, `mod_collect.py` 768) |
| Templates | 149 |
| Routes | 361 view functions (363 route decorators, 209 with POST) |
| Database | `sql/panel_schema.sql` 1,319 lines, idempotent, 85 tables when loaded on top of the FreeRADIUS schema; migrations 0001-0006 |
| Dependencies | Ubuntu packages (`install.sh:244-246`): python3-flask, pymysql, werkzeug, cryptography, pil, gunicorn. No `requirements.txt`, no version pins |
| Services | `isp-panel` (gunicorn 4 workers x 8 threads, `install.sh:667`), `-sender`, `-noc`, `-gsm`; timers `-maint` (5 min), `-backup` (10 min check), `-fwsync` (1 min); Caddy in front; FreeRADIUS and MariaDB from Ubuntu |
| CI | One workflow (`deploy.yml`): check, pages (real MariaDB 10.11), freeradius, firewall, autodeploy, then **deploy to production on every push to `main`**, gated on all five jobs (`deploy.yml:177`) |

No abandoned module was found. The directory `isp-radius-panel` named as an extra folder in the session no longer exists in the repository. Duplicated logic found: the due and price calculation exists in Python (`mod_subs.customer_price`, `mod_collect.due_of`) **and** in SQL (`db.CUSTOMER_PRICE`, `db.DUE_SQL`); a code comment says they must stay equal, and no test compares them (section 15).

### 2.3 Method and limits

* Code read in full or in part for: `app.py` (gate, login, renew, bulk), `core.py`, `db.py`, `radius.py`, `noc.py`, `maintenance.py` (renewal, plan states, usage), `mod_subs.py`, `mod_collect.py`, `mod_accounting.py`, `mod_bksms.py`, `bkash.py`, `mod_bkash_report.py`, `mod_extras.py`, `mod_people.py`, `mod_portal.py`, `mod_subview.py`, `mod_reports.py`, `dailyreport.py`, `mod_ops.py`, `mod_backup.py`, `backuplib.py` (restore and prune), `mod_documents.py`, `mod_settings.py` (upload), install and update scripts, workflow, Caddy template, systemd units, sudoers.
* Modules **not** read line by line: tickets, field, inventory, OLT/SNMP libraries, GSM, push, notices, PWA. They are covered only by pattern scans (SQL built from text, `|safe`, `innerHTML`, shell and upload use) and by the existing tests.
* All runs used an isolated MariaDB 10.11.10 (REPEATABLE-READ, +06:00) on `127.0.0.1:3307` in WSL, fresh schemas loaded from an exported copy of the audited commit. The WSL MySQL on port 3306 was not touched. No connection to production, no real customer or payment data.
* The isolated setup is close to the Ubuntu 24.04 package versions but is not production. Production settings (MariaDB version and grants, log retention, Drive backups, bKash and SMS device setup) are **Unverified**.

### 2.4 Tests actually executed

| Test | How | Result |
|---|---|---|
| `tests/test_pages.py` (6,371 lines, 420 `check(` calls) | Run from Windows against the isolated MariaDB with the same environment as CI (TZ Asia/Dhaka, DB time zone +06:00), 365 s | **Exit 0, 427 `ok` lines, "all rules hold"** |
| `tests/test_oltcollect.py` | Run | Exit 0, "all OLT collector checks hold" |
| `tests/test_pontraffic.py` | Run | Exit 0, "all PON traffic checks hold" |
| `tests/test_snmpv3.py` | Run | Exit 0; the net-snmp part reports **SKIP** (`snmpget` is not installed here) |
| Reproduction scripts of the earlier audit (`audit_repro.py`, outside the repository) | Run on two fresh isolated databases in parallel: A1, A1b, A2, A3, A4, B1, B1c, B2, B3, B4(E1), B5(E2), B6, C1-C7 | 19 scenarios run: 18 defects reproduced again (section 11); B1c correct |
| Private FreeRADIUS 3.2.5 experiment (SQLite stand-in, temporary folder) | Run | N-01 and N-16 confirmed |
| `tests/check_freeradius_config.sh`, `check_firewall_rules.sh`, `check_auto_deploy.sh` | **Not executed**: they edit `/etc/freeradius`, UFW and sshd and must run as root on a throw-away machine | Unknown here (CI runs them) |
| `tests/demo_server.py`, `tests/snmp_agent.py` | Not executed (helpers) | - |
| A page test on **Windows** needed small shims for `fcntl`, `pwd`, `grp`, `resource` (the test file adds them); it is not byte-identical to the Linux CI run | - | Noted |

A green `test_pages.py` means pages open and the rules it checks hold. **It contains no concurrency test, no payment-deletion test and no restore test** (N-11), so it says nothing about the findings in section 11.

---

## 3. Architecture Assessment

**Shape.** One Flask app with feature modules that register routes with `@route` into `core.ROUTES`, attached by `core.attach(app)`. Permissions come from two layers: a module level (`core.ENDPOINT_MODULE`, none/view/edit) and a function tick (`permcatalog.ENDPOINT_FN`). Sellers are scoped by `core.my_downline()`. State is MariaDB (InnoDB) shared with FreeRADIUS; background work runs as separate systemd services and timers using the same tables.

**Strengths**

* One request, one connection, `autocommit` off; most writes commit once at the end. Errors roll back because the connection is closed without a commit.
* Balance changes mostly use guarded relative updates (`UPDATE ... SET balance = balance - x WHERE balance >= x`), for example `core.seller_pays`, `mod_subs.charge_seller`, `mod_people.admin_balance`.
* The schema file is idempotent and additive; `update.sh` backs up, applies the schema, switches code, health-checks and can roll back.
* CI is a real gate for deployment.

**Weaknesses**

* **No integrity in the database** (N-04): 0 foreign keys, 0 CHECK constraints; money tables are plain mutable rows; payments can be deleted by an ordinary button (C1).
* **Two truths for balances**: cached balance columns and ledger tables, with no reconciliation (N-05).
* **Inconsistent concurrency**: some paths lock first and re-read (`do_renew`, `undo_renewal`, auto renew), others read first and lock later or not at all (E1, E2, B1-B3, E4). Lock order differs between workflows (B6).
* **Money logic is spread**: renewal, charge, ledger and notification code is reached from many modules (`app.py`, `mod_subs`, `mod_collect`, `mod_extras`, `mod_bksms`, `bkash`, `maintenance`). The same price rule exists in Python and SQL.
* **Shared database account** for FreeRADIUS and the panel (N-02).
* **Swallowed errors** (N-13): 102 `except Exception` blocks, 15 ending in pass/continue.
* **Deploy on every push** with schema changes applied before the code switch: safe only because the schema is additive; any destructive migration would need a different path.

---

## 4. Accounting Audit

| Area | Finding |
|---|---|
| Collection and customer balances | Renewal and activation (`mod_subs.activate_one`, `do_renew`) lock the customer (`FOR UPDATE`) **after** charging the seller, and write ledger lines in the same transaction: consistent when run alone, deadlock-prone against auto renew (B6). Renew from balance writes back a stale balance (E4) |
| Due and package price | Computed twice (Python and SQL); no test keeps them equal |
| Cash, bank, bKash | There is a `method` text on payments and collections; no cash/bank account ledger, no daily cash closing. The collector deposit flow exists and is affected by E1 |
| Reversals and deletions | `payment_delete` hard-deletes with no reversal (C1, C2, C3-C5); `undo_renewal` and `_undo` reverse correctly in the cases they handle but delete rows and match by note text (E22) |
| Journal and ledger | `sub_ledger`, `user_ledger`, `payment_credits` are mutable rows, not a journal; no link from a ledger line to its payment (E22) |
| Reseller balances | Guarded updates are good; the profit and margin credit (`credit_upline`) is not reversed by delete (C2) |
| Income and expenses | Cashflow keeps `expenses` rows by hand; company income = own customers' payments + reseller top-ups after corrections; both are views of mutable rows (N-05) |
| Daily closing and profit | The daily report and dashboards sum `payments` live; past days change when a payment is deleted (C1). No closing flag exists |
| Transaction consistency | Reasonable inside one request; cross-process (maintenance vs web) and cross-entry-point duplication are not protected (A, B, E11) |

Cash deposit (E1) and recharge correction (E2) were **experimentally confirmed again**. Money entered with no TrxID (U-01) cannot be deduplicated.

---

## 5. Collection Audit

* **Concurrent collection:** two collectors, one customer, two forms: two receipts and two renewals (B1); one charge paid twice (B2); the daily limit exceeded (B3). The same form submitted twice is correctly refused (B1c).
* **Duplicate submissions on other forms:** Renew, Activation, Add Balance, Payments, Mass Payment, user balance and transfers accept a second post (E13).
* **Unpaid charges:** mass 'paid' twice at once creates two payments (C4); mass 'unpaid' leaves the receipt and payment (C3); void matches same-named charges by text (C5).
* **Renewal, expiry, package change:** `activate_one` checks the mid-period package change permission and the customer's balance with a guarded update; time-only changes charge nothing. Expiry is moved with a `FOR UPDATE` re-read (good).
* **Disconnect and reconnect:** `sync_subscriber` queues a coa_queue row when a customer leaves a restricted group; a failure to insert is swallowed (E6).
* **Refunds and adjustments:** recharge correction (E2), revert (E3, E14), void (C1-C6) are the open problems.
* **Mass renewal:** one transaction for the whole batch (E8).

---

## 6. Payment Integrity Audit

* **TrxID uniqueness:** only per table (`uq_trx` on `topups`, `portal_payments`, `sms_payments`, `collections`). A cross-table check `trx_used()` is a plain read that swallows errors (A3). Result: A1, A1b, A2 reproduced again.
* **Entry points:** six TrxID-taking paths (collector, by-hand top-up, SMS phone or modem, unmatched SMS booked by an administrator, portal checkout, seller top-up checkout) plus entry points that take bKash money with **no** TrxID (U-01).
* **Idempotency:** only the collection form carries a token; every other money form does not (E13).
* **Status transitions:** portal and top-up rows go pending -> completed/failed/cancelled; pending older than 3 days is dropped from checking (E18); a portal payment for a deleted customer can never settle (E10); an SMS row left `working` can block a TrxID (U-03).
* **Reversal and void:** see section 4; a voided bKash receipt keeps its TrxID blocked (C6).
* **Historical reconciliation:** no job exists (N-05). The earlier plan's read-only preflight queries (Appendix G of that document) have **not** been run against any data.
* **bKash SMS trust:** N-03.

---

## 7. Security Audit

### 7.1 Findings

| ID | Severity | Summary |
|---|---|---|
| N-01 | Critical | Password written between back quotes is evaluated by FreeRADIUS (experimentally confirmed on an isolated FreeRADIUS) |
| N-02 | High | FreeRADIUS database account can write to every table |
| N-03 | High | bKash SMS endpoint: token in URL (logged) and unauthenticated text |
| N-06 | Medium | Switched sessions are logged under the switched-in user |
| N-07 | Medium | Customer password = PPPoE password, clear text, 4-6 character minimum |
| N-08, N-09, N-10 | Low | Non-atomic limits, secret-key fallback, request size |
| N-16 | Low | Quote-wrapped passwords lock the customer out |

### 7.2 What was checked and found sound (static, pattern scan; not a proof)

* **CSRF:** every POST except `sms_in` needs the session token (`app.py:328`). A scan for GET routes that write flagged nine; the ones read (downloads, which write an audit row; `/portal/link/<token>`, which marks a one-time link used; the portal notification list, which marks notifications read) are harmless. The other flagged ones (`btrc_xlsx`, `ticket_nearby_techs`, the push-key routes) were **not** read line by line (Unverified).
* **Authentication:** password hash check, per-IP and per-account failure limits, TOTP with replay protection, 2FA pending state 5 minutes, session version invalidation after password change, `session_epoch` invalidation after restore, staff session 12 hours.
* **Authorization:** the gate enforces a module level and a function tick per endpoint. This audit listed all 361 routes; the 85 without a decorator-level guard were classified: login/portal/PWA/public (by design), `_users_gate` pages, and pages with their own role checks. Reviewed by reading: dashboard, statements (office or seller-scoped), collect receipt, collection void (admin), deposits confirm. **No missing authorization was confirmed**, but the review of the other pages with in-function checks (`pgw_log`, `admin_package_remove`, `coa_log`, `ledger`, `bkash_payments`, `tech_map`) was by pattern, not line by line (Unverified).
* **Privilege escalation:** `_within_mine()` stops staff giving a role stronger than their own; sellers cannot open package pages; `_reach_or_403` guards edits of other accounts. Role-management pages are admin or tick-gated.
* **SQL injection:** all queries use placeholders; pattern scan of string-built SQL found fragments built from constants, column lists and placeholder strings, not user text. Not a formal proof.
* **XSS:** Jinja autoescape on; three `|safe` uses and the JavaScript `innerHTML` sites were found by search and sampled, not traced one by one; the ones sampled use an escape helper or build the text from server-made values. No XSS confirmed (not a proof of absence). No Content-Security-Policy is set (acknowledged in code; 82 inline scripts).
* **Uploads:** documents check extension, magic bytes and store under a random name; images are checked by header; backup upload is admin only and the restore needs the admin's password and the word RESTORE.
* **Secrets:** panel secret settings are encrypted with `PANEL_SETTINGS_KEY` when `python3-cryptography` is present; `radclient` uses a private temp file for the router secret.
* **Audit log:** exists for money and admin actions; it is deletable and purged after 365 days (U-05), and it does not name the real person in a switched session (N-06).

---

## 8. RADIUS and MikroTik Integration Audit

| Area | Result |
|---|---|
| Authentication | Customer rows (`Cleartext-Password`, `Expiration`, `Simultaneous-Use`, `Auth-Type Reject`, MAC) are rewritten by `radius.sync_subscriber`; **N-01 and N-16** concern the password value |
| Accounting | FreeRADIUS writes `radacct`; maintenance closes stale sessions with a re-check; a trigger reverts a stale close when an interim update arrives |
| Expiry sync | `Expiration` attribute plus `noc.py` disconnects customers whose package ended while online and rewrites their rows first; expired-notice group and a time limit exist |
| Disconnect/reconnect | Disconnect-Request via `radclient` with a private secret file; failed kicks back off in memory; queue rows older than one day are deleted (N-15); renewal queues a reconnect |
| Router failures | `noc.py` probes by ping and SNMP, alerts after 3 rounds, closes sessions that died with a router restart; a router or OLT problem does not stop the other loop |
| Duplicate sessions | `Simultaneous-Use` from the plan; stale-session closing |
| CoA | Per-router switch and port; log table with a retention setting; no CoA authenticity issue found |
| Recovery | After a restore the queues return (E24), the firewall sync may remove router rules (E26) |
| Not verified | Production FreeRADIUS configuration and grants, HA, router-side configuration. `tests/check_freeradius_config.sh` was not executed here (CI runs it) |

---

## 9. Backup and Recovery Audit

* **Update backup:** `update.sh:115-122` dumps with `--single-transaction`, then `gzip -t`; the dump command's own failure is lost behind `true` (E7). Only the newest update backups are kept.
* **Panel backup (`backuplib.py`):** database dump plus file folders in a `.tar`, checked for an end marker, optional Drive copy (`drive.file` scope), local keep 7 and Drive keep 14 by setting.
* **Completeness:** all tables are in the dump; **a restore of a full production-size backup is not tested** in CI (the suite replaces the dump with a fake one).
* **Encryption and integrity:** none and no checksum (E23). Secret settings inside the database are encrypted if the key exists; the key is not in the backup (good) and must be kept separately.
* **Restore:** admin, password and typed confirmation; a safety copy is made first and the previous data is put back if the load fails (good). It does **not** stop payments (E19), keeps newer tables (E12), prunes safety copies to 3 (E20), may reuse numbers (E21), brings back queues (E24) and pending payments (E25), and removes later customers and routers (E26).
* **Permissions and archives:** download and restore are admin only; backup files are written by the panel user; no archive security beyond file mode.

---

## 10. Performance and Reliability Audit

* **Error handling:** N-13; E6.
* **Transactions:** one commit per request; long ones: mass renewal (E8), maintenance batches of up to 2,000 customers (E11).
* **Connections:** one connection per request, `max_connections = 500`, 32 gunicorn threads, background services each hold a connection; no pooling problem was seen.
* **Deadlocks:** B6 reproduced.
* **Logging:** gunicorn access log to the journal and Caddy log with five 20 MiB files; application errors print tracebacks; the maintenance run history is shown on the dashboard.
* **Indexes:** N-12 (payments).
* **Queries per page:** every page makes several settings and permission queries; sellers load the whole `panel_admins` table to compute the downline; acceptable at the sizes in the tests, **production table sizes are Unverified**.
* **Duplicate logic and inconsistent validation:** price in Python and SQL; password rules differ between staff (8), customer set by staff (4-64) and portal (6-64); TrxID formats differ (U-02).
* **Broken workflows:** a portal payment for a deleted customer (E10); pending bKash after 3 days (E18).
* **Dependencies:** N-14.


---

## 11. Previous Remediation Findings Status

### 11.1 Rules followed

* Sources: the original Accounting and Collection audit (findings A, B, C), revision 2, revision 3, revision 4 and corrections 4.1, 4.2, 4.3. They are one document (`docs/ACCOUNTING_COLLECTION_REMEDIATION_PLAN.md`, left unchanged); every finding ID it contains is below: A1, A1b, A2, A3, A4, B1, B2, B3, B6, C1-C6, E1-E26. IDs `U-01` to `U-10` are problems the earlier text described **without an ID**; the ID is new, the finding is not. `B3d` is a scenario the earlier work ran separately.
* No finding was discarded, replaced, downgraded or closed. **No status changed**: the code is the same commit, nothing was fixed, and the only change is more evidence (18 reproductions today).
* A design in the earlier plan is **not** a fix. No finding has a fix, so no finding is FIXED, PARTIALLY FIXED or TEST PENDING.
* "Original severity" is what the earlier document's risk table (its section 14) says. Where it rated nothing, the entry says so; this audit's own priority is in the last column.
* The earlier statuses 'Confirmed, Tested' mean the earlier audit reproduced the defect on a throw-away database; they are repeated here as OPEN with the new date.

### 11.2 Status summary

| Status | Count | Findings |
|---|---|---|
| OPEN (Confirmed issue still exists) | 41 | A1, A1b, A2, A3, A4, B1, B2, B3, B6, C1, C2, C3, C4, C5, C6, E1, E2, E3, E4, E5, E6, E7, E8, E10, E12, E13, E14, E15, E16, E17, E19, E20, E22, E23, U-01, U-02, U-04, U-07, U-08, U-09, U-10 |
| PARTIALLY FIXED (Some parts are fixed) | 0 | - |
| FIXED (Code correction verified) | 0 | - |
| TEST PENDING (Code appears fixed, required tests incomplete) | 0 | - |
| UNVERIFIED (Evidence insufficient) | 8 | B3d, E11, E21, E24, E25, E26, U-03, U-06 |
| OWNER DECISION REQUIRED (Needs explicit owner approval) | 3 | E9, E18, U-05 |

### 11.3 Classification of the earlier findings (Phase 3 categories)

| Category | Findings |
|---|---|
| 1. Confirmed and still present | A1, A1b, A2, A3, A4, B1, B2, B3, B6, C1, C2, C3, C4, C5, C6, E1, E2, E3, E4, E5, E6, E7, E8, E10, E12, E13, E14, E15, E16, E17, E19, E20, E22, E23, U-01, U-02, U-04, U-07, U-08, U-09, U-10 |
| 2. Already fixed in code | None |
| 3. Partially fixed | None. Pre-existing partial protections that are not fixes: one form token per collection form (B1c), `uq_trx` per table, double revert refused (`tests/test_pages.py:2625-2648`) |
| 4. Not reproducible from available evidence | Two earlier *claims* were not reproduced and stay as the earlier document recorded: a TrxID bypass with case or trailing spaces (both collations ignore them), and the NULL-versus-empty TrxID bypass is only partial |
| 5. Design recommendation only | The TrxID registry, the void model, request keys, the restore tool, encrypted backups: **proposals in the earlier plan, none implemented** |
| 6. Requires isolated testing | B3d, E11, E21, E24, E25, E26, U-03 (and the whole of plan tests A-J, H17-H24) |
| 7. Requires owner decision | E9, E18, U-05, and decisions D1-D27 that gate C6, E3, E14, E23, U-01 and the whole void and restore design |

**Does the current code contradict any earlier document?** For every item re-read today the code matches what the earlier document states (line numbers included). Items not re-read today (E10, E16, E17, E24-E26 line numbers) rest on the earlier check at the same commit. One earlier sentence needs a caution: the document says the page test "covers" payment behaviour; the suite has no concurrency or deletion test (N-11). No other contradiction was found.

### 11.4 Consolidated finding register

Columns: 1 original ID, 2 original description, 3 original severity, 4 original evidence, 5 current code status, 6 still exists?, 7 fix exists?, 8 fix tested?, 9 remaining risk, 10 required remediation, 11 required regression tests, 12 implementation priority. The status keyword is shown first in column 5.

| 1 ID | 2 Original description | 3 Original severity | 4 Original evidence | 5 Current code status | 6 Still exists? | 7 Fix exists? | 8 Fix tested? | 9 Remaining risk | 10 Required remediation | 11 Required regression tests | 12 Priority | Source (document, section) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| **A1** | A bKash TrxID entered by hand as a reseller top-up can be credited again when the portal confirms the same TrxID later (no race needed) | High (risk table s.14) | Appendix B/C, scenario A1 run 2026-12-20 (rev 1/2); code `bkash.py:269-306`, `uq_trx` per table `sql/panel_schema.sql:787,805,998,1264` | **OPEN**. Unchanged since d14f67c. Re-run today on the isolated DB: reseller 5000 -> 5500 by hand, then portal settle credited again and renewed the customer 30 days | Yes (reproduced again 2026-12-20) | No | n/a (no fix exists) | Same bKash money credited twice (reseller balance and customer renewal) | One global claim table keyed on normalised TrxID, claimed inside the money transaction by every entry point (plan s.8); until then no change | Test A (same TrxID, two entry points, sequential and concurrent); portal settle after manual top-up must refuse | **P0** | Doc 1/2: plan s2 (A), App. B Finding A, App. C.A, App. D; rechecked in doc 3 (s2 'seven points') |
| **A1b** | A collector books TrxID T; a seller top-up checkout later settles with the same T and both are booked | High (grouped with A1) | Scenario A1b run 2026-12-20; `bkash.py:332-362` | **OPEN**. Unchanged. Re-run today: collector 302 (booked), then top-up settle credited reseller 5500 -> 6000 | Yes (reproduced again 2026-12-20) | No | n/a (no fix exists) | Double credit of one payment | As A1 | Test A | **P0** | Doc 1/2: plan s2 (A), App. B Finding A, App. C.A, App. D; rechecked in doc 3 (s2 'seven points') |
| **A2** | Collector and bKash SMS race on one TrxID: expiry +60 days from one payment | High | Scenario A2 run 2026-12-20 (rev 1/2); `mod_collect.py:372-380,429`, `mod_bksms.py:289-337` | **OPEN**. Unchanged. Re-run today: two payments of 500 'bKash', expiry +60 days, one collection receipt and one SMS 'renewed' | Yes (reproduced again 2026-12-20) | No | n/a (no fix exists) | Free extra month or balance; two payment rows for one real payment | As A1, plus lock the customer before the claim | Test A concurrent; Test E (rollback releases the claim) | **P0** | Doc 1/2: plan s2 (A), App. B Finding A, App. C.A, App. D; rechecked in doc 3 (s2 'seven points') |
| **A3** | `trx_used()` swallows every exception, so a failed lookup counts as 'not found' | High (grouped with A) | Scenario A3 run 2026-12-20; `mod_bkash_report.py:197-211` | **OPEN**. Unchanged. Re-run today: with the collections lookup failing, `trx_used()` returned '' (free) | Yes (reproduced again 2026-12-20) | No | n/a (no fix exists) | A database error silently disables the duplicate check | Fail closed: an error in the lookup refuses the booking | Test A with a forced lookup error; must refuse and book nothing | **P0** | Doc 1/2: plan s2 (A), App. B Finding A, App. C.A, App. D; rechecked in doc 3 (s2 'seven points') |
| **A4** | A TrxID that only sits in an `ignored`/`unmatched` SMS row is refused as 'already booked' though no money was booked | Not rated separately | Scenario A4 run 2026-12-20; `mod_bkash_report.py:197-211`, `mod_bksms.py:315,512` | **OPEN**. Unchanged. Re-run today: collector refused (HTTP 200 with error), no payment, customer still expired | Yes (reproduced again 2026-12-20) | No | n/a (no fix exists) | Real payment of that TrxID cannot be booked by a collector | Registry states: only booked states block; ignored/unmatched do not (plan s.8.5); owner decision D2 | Test A state matrix | **P0** | Doc 1/2: plan s2 (A), App. B Finding A, App. C.A, App. D; rechecked in doc 3 (s2 'seven points') |
| **B1** | Two collectors collect from one expired customer at once: two receipts, +60 days | High | Scenario B1 run 2026-12-20; `mod_collect.py:341-342,398` | **OPEN**. Unchanged. Re-run today: two receipts CR-000005/6, two payments, expiry +60 days. (B1c, the same form submitted twice, correctly gives one receipt) | Yes (reproduced again 2026-12-20) | Partial protection only: one form token per form (`uq_token`), safe for the same form (B1c); not a fix | n/a (no fix exists) | Customer overcharged or given double time; money not matched to service | Lock the customer row first and re-read the due after the lock (plan s.4, 5.1) | Test B (two collectors, two forms); B1c must still pass | **P0** | Doc 1/2: plan s2 (B), App. B Finding B, App. C.B (lock table), App. D; B3 evidence note: doc 2 correction 8 |
| **B2** | Two collectors pay one unpaid charge at once: second money credited to nothing | High | Scenario B2 run 2026-12-20; affected-row count ignored at `mod_collect.py:471` | **OPEN**. Unchanged. Re-run today: two receipts and two payments of 300 for one 300 charge | Yes (reproduced again 2026-12-20) | No | n/a (no fix exists) | Customer pays twice for one charge | Check the rowcount of the claim UPDATE; lock first | Test B (charge) | **P0** | Doc 1/2: plan s2 (B), App. B Finding B, App. C.B (lock table), App. D; B3 evidence note: doc 2 correction 8 |
| **B3** | Daily collection limit is not safe under concurrency | Not rated separately (grouped with B1/B2: High) | Scenario B3 run 2026-12-20 (a deadlock in an earlier run); `mod_collect.py:caps()` | **OPEN**. Unchanged. Re-run today: limit 600, two 500 collections both accepted, 1,000 taken | Yes (reproduced again 2026-12-20) | No | n/a (no fix exists) | Collector exceeds the cash limit the owner set | Lock the collector row and read the day total after the lock | Test B3 (limit) | **P0** | Doc 1/2: plan s2 (B), App. B Finding B, App. C.B (lock table), App. D; B3 evidence note: doc 2 correction 8 |
| **B6** | Lock order differs between workflows (seller then customer, against customer then seller): deadlock | High (E6 related) | Scenario B6 run 2026-12-20; plan Appendix C.B lock table | **OPEN**. Unchanged. Re-run today: one request completed, the other raised `OperationalError 1213 Deadlock` (a panel user would see an error page) | Yes (reproduced again 2026-12-20) | No | n/a (no fix exists) | Rolled-back booking shown as an error; with E6 a hidden half-booking | One canonical lock order everywhere (plan s.4.1), then retry | Test C/D (lock order); no deadlock in the 31-workflow model and in live tests | **P0** | Doc 1/2: plan s2 (B), App. B Finding B, App. C.B (lock table), App. D; B3 evidence note: doc 2 correction 8 |
| **B3d** | Deadlock between collections of different customers that already have RADIUS rows | Not rated separately | Earlier run (rev 1/2); scenario `b3d` | **UNVERIFIED**. Not re-run today (the scenario takes several minutes) | Unknown | No | n/a (no fix exists) | Deadlocks in ordinary use | Run Test C on an isolated database before remediation | Test C | **P1** | Doc 1/2: plan App. D scenario b3d ('an earlier run ended in a deadlock') |
| **C1** | Payment deleted, then the receipt voided: receipt says everything undone, expiry stays +30 days; payment delete leaves expiry, cost, upline profit, charges and receipts as they were | High | Scenario C1 run 2026-12-20; `mod_accounting.py:176-185`, `mod_collect.py:714-768`, plan Appendix C table 'What Delete payment leaves behind' | **OPEN**. Unchanged. Re-run today: delete 302 -> payments [], expiry +30; void 302 -> receipt void, expiry still +30; audit has only username and amount | Yes (reproduced again 2026-12-20) | No | n/a (no fix exists) | Free service, wrong reports for past periods, weak evidence (audit purged after 365 days) | Replace Delete by void by payment type with linked reversal; quick protection first: refuse to delete a payment that came from a renewal, charge or collection (plan s.14 note) | Test J (void by type); C1 must refuse deletion and show the void path | **P0** | Doc 1/2: plan s2 (C), App. B Finding C, App. C ('Delete payment' table), App. D, s9 |
| **C2** | Deleting a reseller customer's renewal does not refund the reseller cost and keeps the upline margin; orphan `payment_credits` | Medium | Scenario C2 run 2026-12-20; `mod_accounting.py:181`, `mod_reports.py:163` | **OPEN**. Unchanged. Re-run today: balances [5050, 4550] before and after delete, credit row 50 left with no payment | Yes (reproduced again 2026-12-20) | No | n/a (no fix exists) | Wrong reseller balances and profit report | As C1 (void reverses cost and credits) | Test J reseller case | **P0** | Doc 1/2: plan s2 (C), App. B Finding C, App. C ('Delete payment' table), App. D, s9 |
| **C3** | Mass 'unpaid' on a collected charge makes the charge due again while receipt and payment remain | Not rated separately | Scenario C3 run 2026-12-20; `mod_extras.py:333-374` | **OPEN**. Unchanged. Re-run today: charge unpaid again, 200 payment and receipt still posted | Yes (reproduced again 2026-12-20) | No | n/a (no fix exists) | Customer can be charged again; cash in hand stays | Mass status changes refuse charges that have a payment | Test C3 | **P0** | Doc 1/2: plan s2 (C), App. B Finding C, App. C ('Delete payment' table), App. D, s9 |
| **C4** | Mass 'paid' twice at once creates two payments for one charge | Not rated separately | Scenario C4 run 2026-12-20; `mod_extras.py:333-374` | **OPEN**. Unchanged. Re-run today: two payments of 100 for one 100 charge | Yes (reproduced again 2026-12-20) | No | n/a (no fix exists) | Revenue double counted | Claim the charge with a checked UPDATE | Test C4 | **P0** | Doc 1/2: plan s2 (C), App. B Finding C, App. C ('Delete payment' table), App. D, s9 |
| **C5** | Voiding the receipt of a charge matches charges by name, so a different same-name charge becomes unpaid | Not rated separately | Scenario C5 run 2026-12-20; `mod_collect.py:733-768` (searches note text) | **OPEN**. Unchanged. Re-run today: voided the 100 receipt, the 250 charge became unpaid and the 100 charge stayed paid | Yes (reproduced again 2026-12-20) | No | n/a (no fix exists) | Wrong charge reversed | Link payments to charges by id, not by note text (plan s.9.2, E22) | Test C5 | **P0** | Doc 1/2: plan s2 (C), App. B Finding C, App. C ('Delete payment' table), App. D, s9 |
| **C6** | A void bKash receipt keeps its TrxID blocked for ever | Not rated separately | Scenario C6 run 2026-12-20; `uq_trx` on `collections` | **OPEN**. Unchanged. Re-run today: same TrxID for the right customer refused | Yes (reproduced again 2026-12-20) | No | n/a (no fix exists) | Real payment cannot be booked for the right customer | Release rule for a voided TrxID (owner decisions D1, D9, D12) | Test A release and reuse | **P0** | Doc 1/2: plan s2 (C), App. B Finding C, App. C ('Delete payment' table), App. D, s9 |
| **E1** | Cash deposit: the collector row is locked but the next read uses the old snapshot, so the same cash is handed over twice | High | Scenario E1 run 2026-12-20; `mod_collect.py:570-580` | **OPEN**. Unchanged. Re-run today: cash 500, two deposits of 500 both 'pending' | Yes (reproduced again 2026-12-20) | No. A fix (fresh read after the lock) was only tried as an in-memory change, not shipped | Design proof only (in-memory), not a shipped fix | Wrong cash in hand | Read cash in hand after the lock (end the snapshot first) | Test E1 (double deposit) | **P0** | Doc 1/2: plan App. C 'Related problems'; App. D; rechecked in doc 3 (s2 'seven points') |
| **E2** | Recharge correction applied twice by two requests (same stale-snapshot mistake) | High | Scenario E2 run 2026-12-20; `mod_accounting.py:367-390` | **OPEN**. Unchanged. Re-run today: 1000 corrected to 400 twice at once: balance 3800, two lines of -600 (should be 4400) | Yes (reproduced again 2026-12-20) | No | n/a (no fix exists) | Reseller balance wrong by the difference | Re-read the earlier corrections after taking the lock | Test E2 (double correction) | **P0** | Doc 1/2: plan App. C 'Related problems'; App. D; rechecked in doc 3 (s2 'seven points') |
| **E3** | Reverting a bKash renewal loses the customer's money (credit of `mod_bksms.py:175` / `bkash.py:320` not refunded) | High | Scenario C7 run 2026-12-20; `mod_extras.py:158-213` | **OPEN**. Unchanged. Re-run today: after revert the customer has no renewal and no balance (0, payment gone) while the reseller was refunded 400 | Yes (reproduced again 2026-12-20) | No | n/a (no fix exists) | Customer dispute; money in neither place | Revert returns the money to the customer's balance and takes the reseller credit back (owner decision D3) | Test E3 (revert of SMS and portal renewals) | **P0** | Doc 1/2: plan App. C 'Related problems'; App. D; rechecked in doc 3 (s2 'seven points') |
| **E4** | Renew from balance writes back a balance read earlier (`UPDATE subscribers SET balance = %s`) | Not rated separately | `app.py:1159-1163` (read, not run) | **OPEN**. Unchanged; re-read today at app.py:1159-1163. The write is absolute, not `balance - amount`, and the read was made before the lock | Yes (static; loss still not demonstrated) | No | n/a (no fix exists) | A payment into the balance between read and write can be lost | Use a relative, guarded UPDATE after locking | Test: renew from balance concurrent with Add Balance | **P0** | Doc 1/2: plan App. C 'Related problems' (read, not run) |
| **E5** | POS approval codes have no uniqueness check; one slip can be used twice | Not rated separately | `mod_collect.py:363-371`, `pos_ref VARCHAR(64) NULL` `sql/panel_schema.sql:1254` (read, not run) | **OPEN**. Unchanged; `pos_ref` has no unique key | Yes (static) | No | n/a (no fix exists) | Same POS slip booked twice | Unique key or registry entry for the POS approval code (owner decision on scope) | Test A style for POS codes | **P1** | Doc 1/2: plan App. C 'Related problems' (read, not run) |
| **E6** | Four places swallow every error, so a deadlock there can leave half a booking saved and a success shown | High (very low likelihood) | `appnotify.py:25`, `radius.py:213`, `mod_extras.py:209`, `mod_bksms.py:194` (read, not run) | **OPEN**. Unchanged. This audit counted 102 `except Exception` blocks, 15 of them ending at once in pass/continue | Yes (static) | No | n/a (no fix exists) | Unseen half-booking after a deadlock; blocks any safe retry design | Let database errors propagate in those four places before adding retry | Fault-injection test per place (raise 1213 inside the call, assert nothing is committed) | **P0** | Doc 1/2: plan App. C 'Related problems' (read, not run) |
| **E7** | A failed database dump can pass as a good update backup (`true` ends the command group) | High | `update.sh:115-122`; shell logic run with a fake failing dump (rev 4) | **OPEN**. Unchanged. Re-read today: the group ends with `true`, `gzip -t` only checks compression | Yes | No | n/a (no fix exists) | No usable way back after a bad update | Check the dump's exit status and end marker as the panel's own backup does (`backuplib.py:201-204`) | Test H (fake failing dump must stop the update) | **P0** | Doc 2 correction 7; plan App. C; doc 3 s2 'seven points'; update.sh:115-122 |
| **E8** | Mass renewal from the customer list is one large transaction | Medium | `app.py:1395-1415` | **OPEN**. Unchanged. Re-read today: locks seller, customers one after another, commits once at the end | Yes (static; deadlock modelled only) | No | n/a (no fix exists) | Long waits for others; one deadlock undoes the whole batch | One customer per transaction | Test: mass renew of 50 customers with one deadlock injected | **P1** | Doc 3: plan s2 status table, App. C 'New findings in revision 3' |
| **E9** | InnoDB `innodb_flush_log_at_trx_commit = 2` can lose the last second of saved payments after a power cut | High (very low likelihood) | `install.sh:379` | **OWNER DECISION REQUIRED**. Unchanged. Re-read today: the value is 2 | Yes (installer setting) | No | n/a (no fix exists) | Receipt given, booking lost after OS or power failure | Change to 1 after measuring speed (owner decision D17) | Config check test in the installer job | **P1** | Doc 3: plan s2 status table, App. C 'New findings in revision 3' |
| **E10** | A portal payment for a deleted customer can never be booked (error, rollback, retried for ever) | Medium | `bkash.py:292-294` | **OPEN**. Unchanged (read in earlier audit; commit unchanged) | Yes (static) | No | n/a (no fix exists) | bKash holds the money and nobody is told | Move such payments to a review list (owner decision D10) | Test: settle for a deleted subscriber | **P1** | Doc 3: plan s2 status table, App. C 'New findings in revision 3' |
| **E11** | Maintenance can put a customer who just paid back into the expired group (stale snapshot in one transaction) | Medium (very low likelihood) | `maintenance.py:420-463` | **UNVERIFIED**. Unchanged; `_resync` re-reads each row, but the group decision uses the batch snapshot (not run) | Unknown | No | n/a (no fix exists) | Customer offline after paying | Isolated test, then small groups with a fresh read per customer | Test: payment during `apply_plan_states` | **P1** | Doc 3: plan s2 status table, App. C 'New findings in revision 3' |
| **E12** | Restoring an older backup keeps tables that are newer than the dump | High (none until the registry exists) | `backuplib.py:240-257` | **OPEN**. Unchanged. Re-read today: restore drops and recreates tables in the dump only | Yes (code; effect on a future registry inferred) | No | n/a (no fix exists) | Stale claims that block real payments | Restore rule per table (plan s.11.3) | Test H (restore with an extra table) | **P0** | Doc 3: plan s2 status table, App. C 'New findings in revision 3' |
| **E13** | No server-side double-submit protection on Renew, Activation, Add Balance, Payments, Mass Payment, user balance, transfers | High | `app.py:1143`, `mod_subview.py:263`, `mod_accounting.py:138`, `mod_subs.py:683`, `mod_people.py:974,208` | **OPEN**. Unchanged. Re-read today (Renew, Add Balance, Payments add): each posts again if submitted twice | Yes | Partial: the collection form has a token (`collect_form.html:70`) and the Activation button disables in the browser; not server protection | n/a (no fix exists) | Two renewals or credits from one double click | Request keys on every money form (plan s.5.5) | Test I (request keys) | **P0** | Doc 3: plan s2 status table, App. C 'New findings in revision 3' |
| **E14** | bKash SMS money added to the wrong customer's balance cannot be reversed (ledger line has no `kind`) | Not rated separately | `mod_bksms.py:189`, `mod_subview.py:323` | **OPEN**. Unchanged. Re-read today: reverse only accepts `kind = topup` | Yes | No | n/a (no fix exists) | Manual correction without link; reseller credit stays | Link ledger lines to payments; allow a reversal (owner decision D16) | Test E3 variants | **P0** | Doc 3: plan s2 status table, App. C 'New findings in revision 3' |
| **E15** | A person with a balance can be deleted; their renewals can no longer be reverted | Not rated separately | `mod_people.py:1392-1408` (compare `my_user_delete`, line 532) | **OPEN**. Unchanged. Re-read today: `admin_delete` does not check balance | Yes | No | n/a (no fix exists) | Balance disappears; revert fails | Refuse deletion while balance or history exists; disable instead | Test: delete with balance | **P1** | Doc 3: plan s2 status table, App. C 'New findings in revision 3' |
| **E16** | The TrxID in bKash's own answer is not cleaned or checked (only cut to 64) | Not rated separately | `bkash.py:274,336` | **OPEN**. Unchanged (read in earlier audit) | Yes (static) | No | n/a (no fix exists) | An answer without a TrxID is credited with no TrxID | Refuse to settle without a valid TrxID | Test A with empty and odd trxID | **P0** | Doc 3: plan s2 status table, App. C 'New findings in revision 3' |
| **E17** | Old maintenance code keeps running during an update | Not rated separately | `update.sh:199` | **OPEN**. Unchanged (read in earlier audit) | Yes (static) | No | n/a (no fix exists) | Old code writes during the switch | Window mode in `update.sh` (plan s.6.3) | Test: update with a running maintenance job | **P1** | Doc 3: plan s2 status table, App. C 'New findings in revision 3' |
| **E18** | A bKash payment not confirmed within 3 days is never checked again (row stays `pending`) | Medium | `bkash.py:30,401-411` | **OWNER DECISION REQUIRED**. Unchanged (read in earlier audit) | Yes (static) | No | n/a (no fix exists) | bKash has the money, nobody is told | Review list and named reviewer (decision D10) | Test: pending older than 3 days appears in the review list | **P1** | Doc 3: plan s2 status table, App. C 'New findings in revision 3' |
| **E19** | Payments go on while a restore runs | High (only when someone restores) | `backuplib.py:723-770,143-148` | **OPEN**. Unchanged. Re-read today: restore is a separate process, nothing stops payments | Yes (code; loss inferred) | No | n/a (no fix exists) | Money booked during the restore is in neither the safety copy nor the restored data | Hold the panel and lock the database account during restore (plan s.16.2) | Test H17-H24 | **P0** | Doc 4: plan App. C 'New findings in revision 4', s11 |
| **E20** | Only the newest 3 safety copies are kept | High (only when someone restores) | `backuplib.py:260-270` | **OPEN**. Unchanged. Re-read today: `prune_local` keeps 3 pre-restore copies | Yes | No | n/a (no fix exists) | The only evidence of earlier bookings can be deleted | Keep evidence copies off-site and unpruned | Test H | **P0** | Doc 4: plan App. C 'New findings in revision 4', s11 |
| **E21** | Receipt and payment numbers can be given out again after loading an older dump | High (only when someone restores) | `mod_collect.py:442` (number from row id) | **UNVERIFIED**. Unchanged; the counter behaviour on load is not tested | Unknown (code path confirmed, counter inferred) | No | n/a (no fix exists) | Two customers with one receipt number | Test H3, then a numbering rule independent of the row counter | Test H3 | **P0** | Doc 4: plan App. C 'New findings in revision 4', s11 |
| **E22** | Ledger lines do not name their payment; Revert deletes the profit records; links live in note text | Not rated separately | `mod_extras.py:178-179,200`, `mod_subs.py:544`, `mod_accounting.py:387` | **OPEN**. Unchanged | Yes | No | n/a (no fix exists) | Void and reconciliation depend on text matching (see C5) | Link ids on payments and ledgers (plan step 3) | Test C1, C3, C5 and totals identical before/after | **P0** | Doc 4: plan App. C 'New findings in revision 4', s11 |
| **E23** | Backups are not encrypted and have no checksum | High (likelihood unknown) | `backuplib.py:8-15,598-620` | **OPEN**. Unchanged. Re-read today: tar of the dump and files, copied to Drive as is | Yes | No | n/a (no fix exists) | Customer data and PPPoE passwords exposed if a copy leaks | Encrypted backups with key policy (plan s.16.3-16.4) | Test H24 | **P0** | Doc 5 (correction 4.1): plan s3, App. C |
| **E24** | A restore brings back old waiting messages and disconnects (`outbox`, `coa_queue`) | Medium | `backuplib.py:479-499`, `sender.py:47` | **UNVERIFIED**. Unchanged | Unknown (inferred) | No | n/a (no fix exists) | Old SMS sent again | Purge or mark queues after restore | Test H | **P1** | Doc 6 (correction 4.2): plan s16, App. C |
| **E25** | A bKash payment pending in the backup can be booked twice after a restore | High (only when someone restores) | `bkash.py:401-411` | **UNVERIFIED**. Unchanged | Unknown (inferred) | No | n/a (no fix exists) | Double credit | Reconcile pending rows against bKash after restore | Test H | **P0** | Doc 6 (correction 4.2): plan s16, App. C |
| **E26** | Customers, staff and routers added after the backup disappear; `isp-panel-fwsync` then removes their firewall rules | Medium | `deploy/isp-panel-fwsync:74-75` | **UNVERIFIED**. Unchanged. Re-read today: `have - want` rules are deleted | Unknown (inferred) | No | n/a (no fix exists) | Routers locked out of RADIUS after a restore | List what is lost, hold fwsync during restore | Test H | **P1** | Doc 6 (correction 4.2): plan s16, App. C |
| **U-01** | bKash money can be entered with no TrxID at all (Payments add, customer balance, Mass Payment, Activation/Renew, reseller balance) | Medium (risk table: 'bKash entered with no TrxID') | Appendix C.A list | **OPEN**. Unchanged | Yes | No | n/a (no fix exists) | Duplicates cannot be detected | Ask for a TrxID at those entry points (decisions D6, D14) | Test A entry-point matrix | **P0** | Doc 1-3: plan App. C.A (entry points with no TrxID); s14 risk 'bKash entered with no TrxID'; s13 question 6 |
| **U-02** | Accepted TrxID lengths differ by entry point (collector 8-12, by hand 6-20, SMS 6-20) | Not rated | Appendix C.A | **OPEN**. Unchanged | Yes | No | n/a (no fix exists) | Same payment in two spellings | One normaliser and one format rule | Test A format | **P1** | Doc 1-3: plan App. C.A ('Accepted lengths differ') |
| **U-03** | A `working` SMS row left by a stopped service hides and blocks that TrxID | Not rated | Appendix C.A (read, not run) | **UNVERIFIED**. Unchanged | Unknown | No | n/a (no fix exists) | Blocked real payment | Timeout and review for `working` rows | Test: stop between the two SMS transactions | **P1** | Doc 1-3: plan App. C.A (last bullet, `working` SMS row) |
| **U-04** | `charge_delete` and mass 'delete' remove charges that are already paid | Not rated | `mod_subs.py:909-916`, `mod_extras.py:333-374` | **OPEN**. Unchanged | Yes (static) | No | n/a (no fix exists) | Paid history removed | Refuse deletion of paid charges | Test C3 | **P0** | Doc 1-3: plan App. C ('Other places that delete or change financial history') |
| **U-05** | Audit trail for deletion is weak (username and amount only) and audit rows are purged after 365 days | Not rated | `maintenance.py:743`, C table | **OWNER DECISION REQUIRED**. Unchanged. Re-read today: purge still present | Yes | No | n/a (no fix exists) | Evidence lost before disputes or tax review | Keep void records and evidence (decision: retention, question 20) | Test J | **P1** | Doc 1/2: plan App. B Finding C ('Audit evidence remains: weak'); s16.7 retention table |
| **U-06** | The backup that update.sh takes leaves out some tables (the history tables are ignored), so it is not a complete way back | Not rated | Doc 2 correction 7; update.sh HISTORY_TABLES | **UNVERIFIED**. Unchanged | Unknown (which tables, and whether intended, is not checked) | No | n/a (no fix exists) | An update backup may miss history data | State which tables are left out and why; the restore check of plan step 0 (data part) | Test H (restore of an update backup) | **P1** | Doc 2 correction 7 (plan s1); update.sh HISTORY_TABLES |
| **U-07** | Four writers skip the customer row (payment_delete, charge_paid, charge_delete, charges_bulk): deadlocks return when they mix with other workflows | Not rated (modelled: 9 deadlock pairs of 253) | Doc 3: plan s4.1, s4.3 | **OPEN**. Unchanged; row-lock behaviour modelled, not reproduced | Yes (static, modelled) | No | n/a (no fix exists) | Deadlock between deletion and booking | Lock the customer first in all four (plan step 1b) | Test C/D and F1 with these writers | **P0** | Doc 3: plan s4.1 'Why step 4 is safe', s4.3 |
| **U-08** | Seller-to-seller transfers (user_transfer, admin_balance) and auto renew lock rows in an order that is not by id | Not rated | Doc 4/5: plan s4.2 table | **OPEN**. Unchanged | Yes (static) | No | n/a (no fix exists) | Deadlock between two transfers | Lock all people rows together, by id (plan 4.1 step 5) | Test: two opposite transfers at once | **P1** | Doc 4/5: plan s4.2 table |
| **U-09** | A person can be a seller in old records and a collector now: voiding an old renewal can refund a collector, and one row is locked at two different steps | Not rated | Doc 2: plan App. I; 'Tests to add' (former seller now a collector) | **OPEN**. Unchanged | Yes (static) | No | n/a (no fix exists) | Deadlock or refund to the wrong role | Lock all people rows in one step, by id; test with a role change | Test 'former seller, now a collector' (NOT YET WRITTEN) | **P1** | Doc 2: plan App. I ('Why collectors and sellers are locked in one step'); 'Tests to add' |
| **U-10** | Old payments without exact links (links_complete = 0) cannot be voided when their notes do not add up: they need an ordinary correction | Not rated ('Open risk' in 16.7) | Doc 6: plan s16.7 | **OPEN**. Unchanged; no void model exists | Yes (design risk) | No | n/a (no fix exists) | Some old payments can never be undone by a void | Link ids for new payments (step 3); an ordinary correction path for old ones | Test J5 | **P2** | Doc 6: plan s16.7 ('Open risk') |

**Priority meaning.** P0 = critical financial integrity or security, before any new feature. P1 = high-risk operational. P2 = important reliability and consistency. P3 = performance and maintainability. The mandatory areas (TrxID uniqueness, concurrent collection and charge settlement, payment deletion, cash deposit, recharge correction, bKash renewal reversal, idempotency, void and ledger reversal, backup and restore) are all P0 above.

### 11.5 Where a status could change later

A finding becomes FIXED only when (a) the code change is reviewed, (b) its listed regression test exists and passes in CI and on an isolated database, and (c) for money tables, a rehearsal on a restored copy shows totals identical before and after. Until then it stays OPEN.

### 11.6 Owner decisions D1-D27 carried over unchanged

> **Superseded 2026-12-22 (historical):** no longer an active requirement; see `docs/REMEDIATION_POLICY.md` section 3 for the practical default that replaced each question.


**Update 2026-12-21:** the owner's message adopted the documented recommended defaults as a blanket (no answer per decision, no names or values). Names, signatures, monetary limits and facts are still missing: see the master report (section 3 and 4). The table below is the earlier document's wording, unchanged, with its 'not received' columns as they were on 2026-12-20.

| ID | Question | Approval required | Decision received | Actual decision | Evidence of approval | Recommended default | Blocked step |
|---|---|---|---|---|---|---|---|
| D1 | May the TrxID of a void receipt be used again for the right customer? | Written | **NO** | None | NOT PROVIDED | Yes, by an administrator only | 4 |
| D2 | May a collector use a TrxID that waits as an unmatched SMS? | Written | **NO** | None | NOT PROVIDED | Yes, if the amount is the same | 2a |
| D3 | Where does the money go when a bKash renewal is reverted? | Written | **NO** | None | NOT PROVIDED | To the customer's balance, and the reseller's credit is taken back | 4 |
| D4 | Who may void, and up to what amount? | Written | **NO** | None | NOT PROVIDED | Staff with the tick within 48 hours, administrators after that. The amount limit is the owner's to set | 4 |
| D5 | May voiding a payment change a closed month? | Written | **NO** | None | NOT PROVIDED | No | 4 |
| D6 | Where is a TrxID required? | Written | **NO** | None | NOT PROVIDED | For customer and reseller balance. Optional for Activation at first | 2b |
| D7 | Who reviews the old errors, and who corrects them? | Written, with names | **NO** | None | NOT PROVIDED | One named person | 0 (data part), 2a |
| D8 | Payments are never deleted, only marked void? | Written | **NO** | None | NOT PROVIDED | Yes | 3 |
| D9 | May a TrxID be used again when the payer cannot be proven? | Written | **NO** | None | NOT PROVIDED | Yes, by an administrator with a reason, marked "no evidence" | 4 |
| D10 | Who handles payments bKash took but the panel could not book? | Written, with names | **NO** | None | NOT PROVIDED | One named person, daily. Refunds outside the panel | 2a |
| D11 | Who restores a backup on a separate server, and where? | Written, with names | **NO** | None | NOT PROVIDED | One named person, on a server without connection to production | 0 (data part), 0b, 1c, 2a, 4 |
| D12 | Is a TrxID free again after a recharge is corrected to 0? | Written | **NO** | None | NOT PROVIDED | No | 2a |
| D13 | May the panel be stopped for release 2a? | Written | **NO** | None | NOT PROVIDED | Yes, required | 2a |
| D14 | Remove bKash from Mass Payment? | Written | **NO** | None | NOT PROVIDED | Yes | 2b |
| D15 | Who is the second person, and who the deputy? | Written and **signed**, with names | **NO** | None | NOT PROVIDED | Two real people, named by the owner (option A) | 4 |
| D16 | May SMS money in the wrong balance be moved? | Written | **NO** | None | NOT PROVIDED | Only what is still there | 4 |
| D17 | Safer setting against power cuts (E9)? | Written | **NO** | None | NOT PROVIDED | Yes, after measuring the speed | Its own change only |
| D18 | Message to the customer after a void? | Written | **NO** | None | NOT PROVIDED | App message only | 4 |
| D19 | Who enters lost bookings again after a restore? | Written, with names | **NO** | None | NOT PROVIDED | One named person, who did not take that money | 0b |
| D20 | Is restoring by hand, outside the tool, forbidden once the tool exists? | Written | **NO** | None | NOT PROVIDED | Yes | 0b |
| D21 | How long is a money form valid? | Written | **NO** | None | NOT PROVIDED | 12 hours | 1c |
| D22 | Who keeps the keys, and which second place can the panel not delete? | Written, with names | **NO** | None | NOT PROVIDED | Two copies of each key with different people or places. A USB disk or another server as second place | 0a, 0b |
| D23 | How long is evidence kept? | Written | **NO** | None | NOT PROVIDED | 5 years after the list of lost bookings is settled, unless the accountant says longer | Any deletion of evidence |
| D24 | Encrypt all ordinary backups, and what happens to the existing readable files? | Written | **NO** | None | NOT PROVIDED | Encrypt new ones. Delete the old ones after a new one has been restored as a test | 0a |
| D25 | Who runs a restore, and who checks it independently? | Written, with names | **NO** | None | NOT PROVIDED | Two different named people | 0b |
| D26 | May a restore go ahead without an off-site copy? | Written | **NO** | None | NOT PROVIDED | No. An exception only in writing for that one restore | 0b |
| D27 | Does a void of a receipt or recharge paid by bKash always need approval (P9, P13, P14)? | Written | **NO** | None | NOT PROVIDED | Yes | 4 |

### 11.7 Earlier 'Remaining unknowns' (25 items) that still apply

None of the 25 has been answered by this audit. The ones this audit could have answered from the repository and could not: production grants (4), isolation level and MariaDB version in production (2), whether Drive copies are on (18), disk encryption and root access (23). Items 6-9 (SMS phone retry, bKash TrxID format, lookup by TrxID) need the owner or bKash. They remain **Unverified**.


### 11.8 The seven documents and where their text is

The owner's scope clarification (2026-12-21) names seven documents. They are **one file**, `docs/ACCOUNTING_COLLECTION_REMEDIATION_PLAN.md`, which was rewritten at each revision. Documents 1, 2, 3 and 5 no longer exist as separate texts; what
survives of them is the revision history, the tables of changes, the appendices of withdrawn text (I, J, K) and the evidence carried forward. All of that was read for this reconciliation. Nothing was assumed from memory.

| # | Document | Where its text is in the file |
|---|---|---|
| 1 | Original Accounting and Collection Audit (revision 1) | No separate file. Its text survives as Findings A, B, C (plan App. B), the evidence of App. C and D, and row 1 of the revision history (plan section 1) |
| 2 | Revision 2 | Withdrawn text in plan App. I and part of App. J; 'Corrections made in revision 2' (plan section 1, 8 items); changes in section 3 'From revision 2 to revision 3' |
| 3 | Revision 3 | Withdrawn text in plan App. J; section 3 table 'From revision 2 to revision 3' (13 rows); new findings E8-E18 (App. C) |
| 4 | Revision 4 | The body of the plan (sections 2-15); section 3 table 'From revision 3 to revision 4' (13 rows); E19-E22 |
| 5 | Correction 4.1 | Section 3 table 'Correction 4.1' (5 rows); withdrawn text in App. K; E23 |
| 6 | Correction 4.2 | Section 16 (16.1 table, 16.2-16.9); E24-E26 |
| 7 | Correction 4.3 | Section 17 (17.1 table, 17.2 evidence, 17.3 worksheet, 17.4 gates, 17.5) |

**Rule used:** a later document cancels an earlier finding only when it says so explicitly and gives evidence. Searching all seven for such a statement found **no finding that was explicitly resolved or cancelled**:
the later documents changed *designs* (section 3 tables) and *documentation contradictions* (16.7, 17.1), not whether a finding is true. So every finding below stays.

**Five levels** used for every item (the owner's list): **D** design recommendation exists, **A** approved owner decision, **I** implemented code, **T** regression test passed, **V** verified resolution (T plus the reconciliation checks).
A design or a migration file existing is never counted as I, T or V.

### 11.9 Totals (counted from the plan, not typed)

| Kind | Count | Where |
|---|---|---|
| Numbered findings (A1, A1b, A2, A3, A4, B1, B2, B3, B6, C1-C6, E1-E26) | 41 | register 11.4 |
| Findings the text describes without an ID (given IDs U-01 to U-10 here) | 10 | 11.4 and 11.10 |
| Scenario variant kept as its own row (B3d) | 1 | 11.4 |
| **Historical findings in total** | **52** | |
| Corrections and changes listed in the documents (rev 2: 8, rev 2->3: 13, rev 3->4: 13, 4.1: 5, 4.2: 7, 4.3: 7) | 53 | 11.11 |
| Risks (s14 table: 23; 'risks of the work itself': 9; 'risks that remain': 10; 16.8: 9) | 51 | 11.12 |
| Test requirements (plan tests grouped as the plan groups them: 22; plus 'Tests to add': 24) | 46 | 11.13 |
| Dependencies and gates (implementation sequence: 11 steps; 17.4 gates: 14 rows) | 25 | 11.14 |
| Unknowns (s12) | 25 | 11.15 |
| Consistency-review items (16.7): all fixed in the documents except three that stay open (D27, old payments without links, D23) | 26 | plan s16.7; 11.17 |
| Owner decisions D1-D27 | 27 | 11.6 and the master report; **0 answered per decision, blanket defaults adopted** |

### 11.10 Every historical finding: source and the five levels

D = design, A = approved decision, I = implemented code, T = regression test passed, V = verified resolution. 'RED' means a test exists and fails because the defect is still there.

| ID | Source document and section | D | A | I | T | V |
|---|---|---|---|---|---|---|
| **A1** | Doc 1/2: plan s2 (A), App. B Finding A, App. C.A, App. D; rechecked in doc 3 (s2 'seven points') | yes | D1/D2/D12 (adopted, defaults) | no | test written, RED | NO |
| **A1b** | Doc 1/2: plan s2 (A), App. B Finding A, App. C.A, App. D; rechecked in doc 3 (s2 'seven points') | yes | none needed or none given | no | test written, RED | NO |
| **A2** | Doc 1/2: plan s2 (A), App. B Finding A, App. C.A, App. D; rechecked in doc 3 (s2 'seven points') | yes | none needed or none given | no | test written, RED | NO |
| **A3** | Doc 1/2: plan s2 (A), App. B Finding A, App. C.A, App. D; rechecked in doc 3 (s2 'seven points') | yes | none needed or none given | no | test written, RED | NO |
| **A4** | Doc 1/2: plan s2 (A), App. B Finding A, App. C.A, App. D; rechecked in doc 3 (s2 'seven points') | yes | none needed or none given | no | test written, RED | NO |
| **B1** | Doc 1/2: plan s2 (B), App. B Finding B, App. C.B (lock table), App. D; B3 evidence note: doc 2 correction 8 | yes | none needed or none given | no | test written, RED | NO |
| **B2** | Doc 1/2: plan s2 (B), App. B Finding B, App. C.B (lock table), App. D; B3 evidence note: doc 2 correction 8 | yes | none needed or none given | no | test written, RED | NO |
| **B3** | Doc 1/2: plan s2 (B), App. B Finding B, App. C.B (lock table), App. D; B3 evidence note: doc 2 correction 8 | yes | none needed or none given | no | test written, RED | NO |
| **B6** | Doc 1/2: plan s2 (B), App. B Finding B, App. C.B (lock table), App. D; B3 evidence note: doc 2 correction 8 | yes | none needed or none given | no | test written, RED | NO |
| **B3d** | Doc 1/2: plan App. D scenario b3d ('an earlier run ended in a deadlock') | yes | none needed or none given | no | no test yet | NO |
| **C1** | Doc 1/2: plan s2 (C), App. B Finding C, App. C ('Delete payment' table), App. D, s9 | yes | none needed or none given | no | test written, RED | NO |
| **C2** | Doc 1/2: plan s2 (C), App. B Finding C, App. C ('Delete payment' table), App. D, s9 | yes | none needed or none given | no | test written, RED | NO |
| **C3** | Doc 1/2: plan s2 (C), App. B Finding C, App. C ('Delete payment' table), App. D, s9 | yes | none needed or none given | no | test written, RED | NO |
| **C4** | Doc 1/2: plan s2 (C), App. B Finding C, App. C ('Delete payment' table), App. D, s9 | yes | none needed or none given | no | test written, RED | NO |
| **C5** | Doc 1/2: plan s2 (C), App. B Finding C, App. C ('Delete payment' table), App. D, s9 | yes | none needed or none given | no | test written, RED | NO |
| **C6** | Doc 1/2: plan s2 (C), App. B Finding C, App. C ('Delete payment' table), App. D, s9 | yes | D1/D9 (adopted) | no | no test yet | NO |
| **E1** | Doc 1/2: plan App. C 'Related problems'; App. D; rechecked in doc 3 (s2 'seven points') | yes | none needed or none given | no | test written, RED | NO |
| **E2** | Doc 1/2: plan App. C 'Related problems'; App. D; rechecked in doc 3 (s2 'seven points') | yes | none needed or none given | no | test written, RED | NO |
| **E3** | Doc 1/2: plan App. C 'Related problems'; App. D; rechecked in doc 3 (s2 'seven points') | yes | D3 (adopted) | no | no test yet | NO |
| **E4** | Doc 1/2: plan App. C 'Related problems' (read, not run) | yes | none needed or none given | no | test written, RED | NO |
| **E5** | Doc 1/2: plan App. C 'Related problems' (read, not run) | yes | none needed or none given | no | test written, RED | NO |
| **E6** | Doc 1/2: plan App. C 'Related problems' (read, not run) | yes | none needed or none given | no | test written, RED | NO |
| **E7** | Doc 2 correction 7; plan App. C; doc 3 s2 'seven points'; update.sh:115-122 | yes | none needed or none given | no | test written, RED | NO |
| **E8** | Doc 3: plan s2 status table, App. C 'New findings in revision 3' | yes | none needed or none given | no | no test yet | NO |
| **E9** | Doc 3: plan s2 status table, App. C 'New findings in revision 3' | yes | D17 (adopted) | no | no test yet | NO |
| **E10** | Doc 3: plan s2 status table, App. C 'New findings in revision 3' | yes | none needed or none given | no | no test yet | NO |
| **E11** | Doc 3: plan s2 status table, App. C 'New findings in revision 3' | yes | none needed or none given | no | no test yet | NO |
| **E12** | Doc 3: plan s2 status table, App. C 'New findings in revision 3' | yes | - | no | test written, RED | NO |
| **E13** | Doc 3: plan s2 status table, App. C 'New findings in revision 3' | yes | none needed or none given | no | test written, RED | NO |
| **E14** | Doc 3: plan s2 status table, App. C 'New findings in revision 3' | yes | D16 (adopted) | no | no test yet | NO |
| **E15** | Doc 3: plan s2 status table, App. C 'New findings in revision 3' | yes | none needed or none given | no | test written, RED | NO |
| **E16** | Doc 3: plan s2 status table, App. C 'New findings in revision 3' | yes | none needed or none given | no | test written, RED | NO |
| **E17** | Doc 3: plan s2 status table, App. C 'New findings in revision 3' | yes | none needed or none given | no | no test yet | NO |
| **E18** | Doc 3: plan s2 status table, App. C 'New findings in revision 3' | yes | D10 (name BLOCKED) | no | no test yet | NO |
| **E19** | Doc 4: plan App. C 'New findings in revision 4', s11 | yes | D20/D26 adopted; D11/D25 BLOCKED | no | test written, RED | NO |
| **E20** | Doc 4: plan App. C 'New findings in revision 4', s11 | yes | none needed or none given | no | test written, RED | NO |
| **E21** | Doc 4: plan App. C 'New findings in revision 4', s11 | yes | none needed or none given | no | test written, RED | NO |
| **E22** | Doc 4: plan App. C 'New findings in revision 4', s11 | yes | none needed or none given | no | no test yet | NO |
| **E23** | Doc 5 (correction 4.1): plan s3, App. C | yes | D24 adopted; D22 BLOCKED | no | test written, RED | NO |
| **E24** | Doc 6 (correction 4.2): plan s16, App. C | yes | none needed or none given | no | test written, RED | NO |
| **E25** | Doc 6 (correction 4.2): plan s16, App. C | yes | none needed or none given | no | no test yet | NO |
| **E26** | Doc 6 (correction 4.2): plan s16, App. C | yes | none needed or none given | no | test written, RED | NO |
| **U-01** | Doc 1-3: plan App. C.A (entry points with no TrxID); s14 risk 'bKash entered with no TrxID'; s13 question 6 | yes | D6/D14 (adopted) | no | no test yet | NO |
| **U-02** | Doc 1-3: plan App. C.A ('Accepted lengths differ') | yes | none needed or none given | no | no test yet | NO |
| **U-03** | Doc 1-3: plan App. C.A (last bullet, `working` SMS row) | yes | none needed or none given | no | no test yet | NO |
| **U-04** | Doc 1-3: plan App. C ('Other places that delete or change financial history') | yes | none needed or none given | no | test written, RED | NO |
| **U-05** | Doc 1/2: plan App. B Finding C ('Audit evidence remains: weak'); s16.7 retention table | yes | D23 adopted (5 y) | no | no test yet | NO |
| **U-06** | Doc 2 correction 7 (plan s1); update.sh HISTORY_TABLES | yes | none needed or none given | no | no test yet | NO |
| **U-07** | Doc 3: plan s4.1 'Why step 4 is safe', s4.3 | yes | none needed or none given | no | no test yet | NO |
| **U-08** | Doc 4/5: plan s4.2 table | yes | none needed or none given | no | no test yet | NO |
| **U-09** | Doc 2: plan App. I ('Why collectors and sellers are locked in one step'); 'Tests to add' | yes | none needed or none given | no | no test yet | NO |
| **U-10** | Doc 6: plan s16.7 ('Open risk') | yes | none needed or none given | no | no test yet | NO |

### 11.11 Corrections: what each did, and whether it resolved a finding

No correction below resolves a finding. Each changes a design, a recommendation or a contradiction in the text. 'Resolves a finding?' is **No** unless stated.

| Source | # | Earlier text | Correction | Resolves a finding? |
|---|---|---|---|---|
| Doc 2 (s1 'Corrections made in revision 2') | 1 | - | **Lock order.** Revision 1 locked collectors and sellers at two different steps and said they can never be the same row. | No (design/text) |
| Doc 2 (s1 'Corrections made in revision 2') | 2 | - | **Reading after a lock.** Ordinary reads after a locking read are current only when **all** locks are taken before the first | No (design/text) |
| Doc 2 (s1 'Corrections made in revision 2') | 3 | - | **Void design.** Copy-and-delete was withdrawn. The original payment stays in place. | No (design/text) |
| Doc 2 (s1 'Corrections made in revision 2') | 4 | - | **Ignored SMS.** The text and the table definition contradicted each other. | No (design/text) |
| Doc 2 (s1 'Corrections made in revision 2') | 5 | - | **"Needs review"** became its own table instead of a new status value. | No (design/text) |
| Doc 2 (s1 'Corrections made in revision 2') | 6 | - | **Preflight SQL.** Rewritten (Appendix G). | No (design/text) |
| Doc 2 (s1 'Corrections made in revision 2') | 7 | - | **Backup.** The backup `update.sh` takes leaves out some tables, and a failed dump can pass its check (E7). | No (design/text) |
| Doc 2 (s1 'Corrections made in revision 2') | 8 | - | **B3 evidence.** The first run ended in a deadlock, and the second passed the limit. Both are recorded. | No (design/text) |
| Doc 3 (s3 'From revision 2 to revision 3') | 1 | Load: "insert the claim, then lock the source row. The order is the same as in 6.1" | Source row first, then claim, everywhere | No (design) |
| Doc 3 (s3 'From revision 2 to revision 3') | 2 | A new collection was inserted in step 4, after the claim | A collection is a source row like the others, locked or inserted first | No (design) |
| Doc 3 (s3 'From revision 2 to revision 3') | 3 | `update.sh` overlap: "up to 120 seconds" | Only true for web requests. A maintenance run on old code has **no** time limit (E17) | No (design) |
| Doc 3 (s3 'From revision 2 to revision 3') | 4 | Stopping the panel for the registry was optional, recommended "no" | **Required.** Question 13 changed | No (design) |
| Doc 3 (s3 'From revision 2 to revision 3') | 5 | "Stop the panel for about a minute" | Not measured. And `update.sh` cannot run with the panel stopped | No (design) |
| Doc 3 (s3 'From revision 2 to revision 3') | 6 | Claim is a plain `INSERT` | `INSERT ... ON DUPLICATE KEY UPDATE`, never a locking read of a claim that may not exist | No (design) |
| Doc 3 (s3 'From revision 2 to revision 3') | 7 | Mass actions commit after each customer | Not all of them. The list's Renew does not (E8) | No (design) |
| Doc 3 (s3 'From revision 2 to revision 3') | 8 | After a lost connection, look up the form token or TrxID | Most forms have neither. A request key is added | No (design) |
| Doc 3 (s3 'From revision 2 to revision 3') | 9 | Wait 5 seconds per lock | Also a limit for the **whole** request | No (design) |
| Doc 3 (s3 'From revision 2 to revision 3') | 10 | Fix E6 in step 1b | In step 1a | No (design) |
| Doc 3 (s3 'From revision 2 to revision 3') | 11 | "The oldest booking holds the claim", with no method | The load reads all four tables together, sorted by date | No (design) |
| Doc 3 (s3 'From revision 2 to revision 3') | 12 | Void: staff within 48 hours, administrators later | Adds a second person's approval for risky cases | No (design) |
| Doc 3 (s3 'From revision 2 to revision 3') | 13 | Void rules for 6 payment types | 17 types, checked one by one | No (design) |
| Doc 4 (s3 'From revision 3 to revision 4') | 1 | After a restore, "empty" the new tables that are not in the backup | **Nothing is emptied.** Each table has its own rule (11.3) | No (design) |
| Doc 4 (s3 'From revision 3 to revision 4') | 2 | The risk is only tables that are **missing** from the backup | Tables that **are** in the backup lose their newer rows too, and that is the more common case | No (design) |
| Doc 4 (s3 'From revision 3 to revision 4') | 3 | Not mentioned | After a restore, numbers are used again: a new payment or receipt can get the number of a lost one (E21) | No (design) |
| Doc 4 (s3 'From revision 3 to revision 4') | 4 | Not mentioned | The panel keeps taking money **while** a restore runs (E19) | No (design) |
| Doc 4 (s3 'From revision 3 to revision 4') | 5 | The safety copy protects the old data | Only the newest 3 are kept (E20) | No (design) |
| Doc 4 (s3 'From revision 3 to revision 4') | 6 | `op_requests`: a unique key is enough | Who, what, which amounts, which result, and how long are all checked (5.5) | No (design) |
| Doc 4 (s3 'From revision 3 to revision 4') | 7 | Request keys are part of release 1b, which "needs no schema change" | Own release, 1c | No (design) |
| Doc 4 (s3 'From revision 3 to revision 4') | 8 | Key in the same transaction as the money, **and** mass actions commit after each customer | One key row per customer of a mass action | No (design) |
| Doc 4 (s3 'From revision 3 to revision 4') | 9 | One administrator: "use a 24-hour wait and a Telegram message instead" | Withdrawn. **A message is not an approval.** Without a second person, the risky voids stay closed until the owner decides (9.5) | No (design) |
| Doc 4 (s3 'From revision 3 to revision 4') | 10 | `payment_voids.detail`, a text with ledger numbers and expiry | Own columns, and one row per ledger line in `payment_void_lines` (9.4) | No (design) |
| Doc 4 (s3 'From revision 3 to revision 4') | 11 | The void can name the ledger lines it reverses | Not for existing payments. Today's ledger lines do not name their payment (E22), so links are added for new ones | No (design) |
| Doc 4 (s3 'From revision 3 to revision 4') | 12 | Four `DELETE`s to remove | Five. Revert also deletes `payment_credits` | No (design) |
| Doc 4 (s3 'From revision 3 to revision 4') | 13 | `trx_reviews` and `void_requests` had no place in the lock order | Step 2, after the claim | No (design) |
| Doc 5 (s3 'Correction 4.1') | 1 | A marker file closes payments during a restore | **Not safe alone.** A request that looked just before the file changed can still commit. A lock and a closed-by-default rule are added (11.4.1) | No (design); adds finding E23 |
| Doc 5 (s3 'Correction 4.1') | 2 | The evidence copy is "a file outside the database" | Encryption, checks, access, off-site copy, loss and keeping time (11.4.2) | No (design); adds finding E23 |
| Doc 5 (s3 'Correction 4.1') | 3 | The hash covers "the money fields" | The exact fields of every form, one way to write them, and a test that finds a forgotten field (5.5.1) | No (design); adds finding E23 |
| Doc 5 (s3 'Correction 4.1') | 4 | A second person approves | Named duties. The permission alone is not enough: the owner must appoint the person (9.5.1) | No (design); adds finding E23 |
| Doc 5 (s3 'Correction 4.1') | 5 | Tests H, I and J with expected results | What counts as pass and as fail, and what one failure stops (section 7) | No (design); adds finding E23 |
| Doc 6 (s16.1) | 1 | Services keep running during a restore and refuse work. The connection list finds old code | **All services are stopped, cannot start again, and the panel's database account is locked** (16.2). The lock and the state file stay as a further layer | No (design); adds E24-E26 |
| Doc 6 (s16.1) | 2 | The restore is started from the web page | It is a command on the server, run as root. The panel has no right to stop services (`deploy/isp-panel-sudoers.sh:13`), and stopping the panel would end a restore it had started | No (design); adds E24-E26 |
| Doc 6 (s16.1) | 3 | Encryption for the archive only. Key in `panel.env` | A policy for each kind of copy (16.3), and an exact specification with its own key file (16.4) | No (design); adds E24-E26 |
| Doc 6 (s16.1) | 4 | `isp-panel-fwsync`: "Nothing" to do | **Wrong.** It removes firewall rules for routers that are missing from the table. It must be stopped too (E26) | No (design); adds E24-E26 |
| Doc 6 (s16.1) | 5 | "Steps 0, 1a and 1b need no answer" | **Wrong for the part of step 0 that needs a restored copy.** It needs question 11 (16.6) | No (design); adds E24-E26 |
| Doc 6 (s16.1) | 6 | Not mentioned | Three more effects of a restore: old messages are sent again (E24), a bKash payment can be booked twice (E25), and customers and routers added after the backup disappear (E26) | No (design); adds E24-E26 |
| Doc 6 (s16.1) | 7 | Cash deposits had no place in the lock order | Step 1, after `collections` (16.7) | No (design); adds E24-E26 |
| Doc 7 (s17.1) | 1 | A column "Written yes" with entries such as "**Yes, signed, with names**" for D15 | **Misleading.** It meant "required", but reads like "received". Nothing was ever signed or received. Now there are separate columns for required, received, decision and evidence | No (documentation only) |
| Doc 7 (s17.1) | 2 | D12, D14, D18, D21, D26 and D27 block "nothing: the default is used" | **Wrong.** That treats silence as a yes. The owner must accept the default, or change it, before the step named | No (documentation only) |
| Doc 7 (s17.1) | 3 | One column "safe default" mixed the advice with what holds without an answer. So D1, D2, D4, D6, D9 and D16 seemed to contradict section 13 | Two separate columns. The advice is now the same in 13, 16.6 and 17.3 | No (documentation only) |
| Doc 7 (s17.1) | 4 | Question 19 let "an administrator" open payments, while 16.2 asks for a second person | Opening belongs to question 25: the independent checker | No (documentation only) |
| Doc 7 (s17.1) | 5 | Question 22 and question 24 both asked about encrypting ordinary backups | Only question 24 asks it | No (documentation only) |
| Doc 7 (s17.1) | 6 | Question 5 had no recommendation | It has one | No (documentation only) |
| Doc 7 (s17.1) | 7 | Step 5 and the quick protection were missing from the list of steps | Added (17.4) | No (documentation only) |

### 11.12 Risks (all of them kept; none is closed)

| # | Source | Risk | Severity / note | Status now |
|---|---|---|---|---|
| RK-01 | Doc 4+ s14 | TrxID booked twice, no race (A1) | High; likelihood Medium: needs a lost or late callback | OPEN: depends on the findings named; not measured in production |
| RK-02 | Doc 4+ s14 | TrxID booked twice in a race (A2) | High; likelihood Low to medium | OPEN: depends on the findings named; not measured in production |
| RK-03 | Doc 4+ s14 | Same charge or package collected twice (B1, B2) | High; likelihood Low: needs two people or forms at the same moment | OPEN: depends on the findings named; not measured in production |
| RK-04 | Doc 4+ s14 | Deposit or correction applied twice (E1, E2) | High; likelihood Low: a double click can do it | OPEN: depends on the findings named; not measured in production |
| RK-05 | Doc 4+ s14 | Renewal kept after void (C1) | High; likelihood Medium: two ordinary clicks | OPEN: depends on the findings named; not measured in production |
| RK-06 | Doc 4+ s14 | Reseller cost not returned (C2) | Medium; likelihood Medium | OPEN: depends on the findings named; not measured in production |
| RK-07 | Doc 4+ s14 | Revert loses the customer's bKash money (E3) | High; likelihood Medium | OPEN: depends on the findings named; not measured in production |
| RK-08 | Doc 4+ s14 | bKash entered with no TrxID | Medium; likelihood High | OPEN: depends on the findings named; not measured in production |
| RK-09 | Doc 4+ s14 | Hidden deadlock saves half a booking (E6) | High; likelihood Very low | OPEN: depends on the findings named; not measured in production |
| RK-10 | Doc 4+ s14 | Backup turns out to be incomplete (E7) | High; likelihood Low | OPEN: depends on the findings named; not measured in production |
| RK-11 | Doc 4+ s14 | Mass renewal of many customers fails as a whole or blocks others (E8) | Medium; likelihood Low | OPEN: depends on the findings named; not measured in production |
| RK-12 | Doc 4+ s14 | Saved payment lost in a power cut (E9) | High; likelihood Very low | OPEN: depends on the findings named; not measured in production |
| RK-13 | Doc 4+ s14 | Portal payment for a deleted customer, or one not confirmed in 3 days (E10, E18) | Medium; likelihood Low | OPEN: depends on the findings named; not measured in production |
| RK-14 | Doc 4+ s14 | Paid customer put back to "expired" (E11) | Medium; likelihood Very low | OPEN: depends on the findings named; not measured in production |
| RK-15 | Doc 4+ s14 | Double click on Renew or Add Balance (E13) | High; likelihood Low to medium | OPEN: depends on the findings named; not measured in production |
| RK-16 | Doc 4+ s14 | Old claims after a restore (E12) | High; likelihood None until 2a | OPEN: depends on the findings named; not measured in production |
| RK-17 | Doc 4+ s14 | Money booked during a restore disappears (E19) | High; likelihood Low: only when someone restores | OPEN: depends on the findings named; not measured in production |
| RK-18 | Doc 4+ s14 | Evidence lost or number used twice after a restore (E20, E21) | High; likelihood Low: only when someone restores | OPEN: depends on the findings named; not measured in production |
| RK-19 | Doc 4+ s14 | Backup read by someone who should not (E23) | High; likelihood Unknown | OPEN: depends on the findings named; not measured in production |
| RK-20 | Doc 4+ s14 | bKash payment booked twice after a restore (E25) | High; likelihood Low: only when someone restores | OPEN: depends on the findings named; not measured in production |
| RK-21 | Doc 4+ s14 | Old messages sent again, newer customers and routers gone after a restore (E24, E26) | Medium; likelihood Low: only when someone restores | OPEN: depends on the findings named; not measured in production |
| RK-22 | Doc 4+ s14 | Void approved by one person alone | High; likelihood None until 4 | OPEN: depends on the findings named; not measured in production |
| RK-23 | Doc 4+ s14 | Duplicate during the registry release | High; likelihood None until 2a | OPEN: depends on the findings named; not measured in production |
| RK-24 | Doc 4+ s14 'Risks of the work itself' | Changing the lock order touches every way of renewing a customer. It should go out alone, at a quiet hour. | - | OPEN (applies to the remediation work; see each release) |
| RK-25 | Doc 4+ s14 'Risks of the work itself' | Locks add short waits when two people work on the same customer. | - | OPEN (applies to the remediation work; see each release) |
| RK-26 | Doc 4+ s14 'Risks of the work itself' | A refused duplicate is new for collectors. The message must say clearly that nothing was saved. | - | OPEN (applies to the remediation work; see each release) |
| RK-27 | Doc 4+ s14 'Risks of the work itself' | Switching 55 readers to the view can change a total if one is missed. The guard test and the before-and-after comparison are | - | OPEN (applies to the remediation work; see each release) |
| RK-28 | Doc 4+ s14 'Risks of the work itself' | The restore tool handles the worst moment of all. A mistake in it can damage evidence, so it is tested first and on copies only (Test H). | - | OPEN (applies to the remediation work; see each release) |
| RK-29 | Doc 4+ s14 'Risks of the work itself' | The lock of 11.4.1 is in the path of every request. A mistake there closes the whole panel. That is the safe side, but everyone notices. | - | OPEN (applies to the remediation work; see each release) |
| RK-30 | Doc 4+ s14 'Risks of the work itself' | If the archive key is lost, the archive cannot be read by anyone. | - | OPEN (applies to the remediation work; see each release) |
| RK-31 | Doc 4+ s14 'Risks of the work itself' | Every new table must be added to 11.3 in the same change. A test fails if a money table has no restore rule. | - | OPEN (applies to the remediation work; see each release) |
| RK-32 | Doc 4+ s14 'Risks of the work itself' | The window stops portal payments and collections for a short time. SMS from the phone app may be lost (6.3). | - | OPEN (applies to the remediation work; see each release) |
| RK-33 | Doc 4+ s14 'Risks that remain after all steps' | Without an SMS or portal record, the panel cannot prove who sent a bKash payment. | - | ACCEPTED-BY-DESIGN until the owner decides; not removable by code |
| RK-34 | Doc 4+ s14 'Risks that remain after all steps' | Money typed in as cash but paid by bKash cannot be detected. | - | ACCEPTED-BY-DESIGN until the owner decides; not removable by code |
| RK-35 | Doc 4+ s14 'Risks that remain after all steps' | Historic duplicates with no number in any note cannot be found. | - | ACCEPTED-BY-DESIGN until the owner decides; not removable by code |
| RK-36 | Doc 4+ s14 'Risks that remain after all steps' | A TrxID typed wrongly, but in the right format, is accepted unless it is compared with an SMS. | - | ACCEPTED-BY-DESIGN until the owner decides; not removable by code |
| RK-37 | Doc 4+ s14 'Risks that remain after all steps' | An SMS or email can still be sent twice if the sending service stops at the wrong moment. | - | ACCEPTED-BY-DESIGN until the owner decides; not removable by code |
| RK-38 | Doc 4+ s14 'Risks that remain after all steps' | Two customers can still collide in the gaps between RADIUS rows. Retry handles it. | - | ACCEPTED-BY-DESIGN until the owner decides; not removable by code |
| RK-39 | Doc 4+ s14 'Risks that remain after all steps' | The same payment typed again in a new form is only warned about, not blocked (5.5). | - | ACCEPTED-BY-DESIGN until the owner decides; not removable by code |
| RK-40 | Doc 4+ s14 'Risks that remain after all steps' | Bookings after the last backup must be entered again by hand after a restore. After the loss of the server, they and their evidence are gone. | - | ACCEPTED-BY-DESIGN until the owner decides; not removable by code |
| RK-41 | Doc 4+ s14 'Risks that remain after all steps' | The panel cannot prove that two accounts are two people (9.5). | - | ACCEPTED-BY-DESIGN until the owner decides; not removable by code |
| RK-42 | Doc 4+ s14 'Risks that remain after all steps' | Payments made before release 3 have no exact ledger links. | - | ACCEPTED-BY-DESIGN until the owner decides; not removable by code |
| RK-43 | Doc 6 s16.8 | Someone with root access can go around every step | No software on the same server can prevent it | OPEN |
| RK-44 | Doc 6 s16.8 | A backup older than the last bookings always loses them. They are listed, not brought back | Balances and expiry dates would not fit | OPEN |
| RK-45 | Doc 6 s16.8 | Payments taken in the portal's own bKash window while the panel is stopped | bKash may take the money. The background check finds it within 3 days, if the row exists in the restored data. If not: only the bKash statement | OPEN |
| RK-46 | Doc 6 s16.8 | SMS from the phone app during the restore may be lost | Whether the app repeats them is Unknown (unknown 6) | OPEN |
| RK-47 | Doc 6 s16.8 | Customers may be refused at sign-in while the tables are being loaded | Length Unknown | OPEN |
| RK-48 | Doc 6 s16.8 | All copies of a key lost | Deliberate: there is no back door | OPEN |
| RK-49 | Doc 6 s16.8 | Readable backups that already left the server | Cannot be called back | OPEN |
| RK-50 | Doc 6 s16.8 | The restore tool itself is new, rarely used, and runs on the worst day | Only rehearsals help: at least once every 6 months | OPEN |
| RK-51 | Doc 6 s16.8 | Two people who act together, or one person with both accounts | Only the owner's monthly check (9.5.1) | OPEN |

### 11.13 Test requirements and their state

Status words: WRITTEN (red/green), PARTIAL, NOT WRITTEN, BLOCKED (needs something that does not exist or an owner fact), NOT APPLICABLE here. **No test is marked passed for a finding that is still open.**

| Plan test | What it must show | Source | Status | Test(s) in the repository |
|---|---|---|---|---|
| A | Same TrxID from two entry points (all pairs, both orders) | s7 Test A | PARTIAL: 5 of 6 sources (no 'SMS matched by an administrator'); registry events not yet exist | A.pairs, A.same_source, A2, A3, A4, A.no_trxid |
| B1 | Two (and three) collections, one package | s7 Test B | WRITTEN (red) | B1, control B1c |
| B2 | Two (and three) collections, one charge | s7 Test B | WRITTEN (red) | B2 |
| C1 | Different customers, same reseller, enough balance | s7 Test C | WRITTEN (control, green) | C.chain |
| C2 | Reseller balance too low | s7 Test C | WRITTEN (control, green) | C.low_balance |
| C3 | Daily limit under concurrency | s7 Test C | WRITTEN (red) | B3 |
| C-extra | Customers without RADIUS rows; former seller now a collector | s7 Test C / Tests to add | NOT WRITTEN | - |
| D1 | Collection against auto renew | s7 Test D | NOT WRITTEN | - |
| D2 | Collection against renewal by hand | s7 Test D | WRITTEN (red) | D2 |
| D3 | Collection against revert | s7 Test D | NOT WRITTEN | - |
| E1-E4 | Claim held / rolled back / three at once / connection cut | s7 Test E | BLOCKED: needs the TrxID registry (plan step 2a) | - |
| F1 | Deadlock, both finish (retry) | s7 Test F | PARTIAL: only 'no 1213 reaches the user' | F1 |
| F2, F3 | Short and long lock timeout | s7 Test F | NOT WRITTEN | - |
| F4 | Connection lost during commit | s7 Test F | BLOCKED: needs request keys (1c) | - |
| F5 | Hidden deadlock inside a swallowed step (E6) | s7 Test F | WRITTEN (red) | F5 |
| G1-G5 | Loading old data against new bookings | s7 Test G | BLOCKED: needs the registry load (2a) | - |
| H1, H2, H4-H10 | Restore and evidence (tables, claims, voids, requests) | s7 Test H | BLOCKED: new tables and the restore tool do not exist (0b) | - |
| H3 | Numbers after loading an older backup | s7 Test H | WRITTEN (red) | E21.numbers_after_restore (through job_restore) |
| H11-H16 | Closing rules, drain, unknown connection, archive, rights | s7 Test H | BLOCKED: restore tool and archive do not exist (0b) | - |
| H17-H24 | Old workers, new workers, no money during restore, restart, one-of-three, reconciliation, old work, encryption | s16.5 | NOT APPLICABLE on this machine: needs a whole test machine with systemd and a reboot, and the tool (0a/0b). NOT RUN | partial interim: S2.hold_during_restore |
| I1-I15 | Request keys | s7 Test I | BLOCKED: no request keys (1c). E13.double_submit covers I2 in spirit only | E13.double_submit |
| J1-J12 | Void links and approval | s7 Test J | BLOCKED: no void model (4); D15 names missing | - |
| TA | Unit: TrxID clean-up: case, spaces, length | 'Tests to add' (plan) | BLOCKED: the function does not exist yet | - |
| TA | Unit: Lock helper called after a write | 'Tests to add' (plan) | BLOCKED: the function does not exist yet | - |
| TA | Integration: Each TrxID source against each other source, in both orders | 'Tests to add' (plan) | see Test A | - |
| TA | Concurrency: A2, B1, B2, C4, E1 | 'Tests to add' (plan) | see Tests A, B, E; WRITTEN where possible | - |
| TA | Concurrency: **B3:** limit 600, two collections of 500 for different customers | 'Tests to add' (plan) | see Tests A, B, E; WRITTEN where possible | - |
| TA | Concurrency: **E2:** 1,000 corrected to 400 twice at once | 'Tests to add' (plan) | see Tests A, B, E; WRITTEN where possible | - |
| TA | Concurrency: **Same person:** a former seller, now a collector, hands over cash while their old renewal is voided | 'Tests to add' (plan) | see Tests A, B, E; WRITTEN where possible | - |
| TA | Retry: **1213**, by two requests in opposite order | 'Tests to add' (plan) | BLOCKED: no retry code yet | - |
| TA | Retry: **1205**, by holding a lock longer than the limit | 'Tests to add' (plan) | BLOCKED: no retry code yet | - |
| TA | Retry: 1213 raised inside `appnotify.add()` (E6) | 'Tests to add' (plan) | BLOCKED: no retry code yet | - |
| TA | Retry: Connection lost during commit | 'Tests to add' (plan) | BLOCKED: no retry code yet | - |
| TA | Side effects: Every outside call fails the test if used during a retry | 'Tests to add' (plan) | BLOCKED: no retry code yet | - |
| TA | Failure: Database error during a claim | 'Tests to add' (plan) | PARTIAL (A3) | - |
| TA | Failure: SMS renewal fails and the money goes to the balance | 'Tests to add' (plan) | PARTIAL (A3) | - |
| TA | TrxID reuse: Void, then book again for the **right** customer | 'Tests to add' (plan) | BLOCKED: D1/D9 and the registry | - |
| TA | TrxID reuse: Wrong customer, wrong amount, or by a collector | 'Tests to add' (plan) | BLOCKED: D1/D9 and the registry | - |
| TA | TrxID reuse: Two administrators at once | 'Tests to add' (plan) | BLOCKED: D1/D9 and the registry | - |
| TA | Void: Each payment type in 9.2, checking expiry, balance, seller cost, upline profit, charge, receipt, links, RADIUS and every report | 'Tests to add' (plan) | BLOCKED: no void model | - |
| TA | Void: Void twice, one after another and at once | 'Tests to add' (plan) | BLOCKED: no void model | - |
| TA | Void: Guard: code reads `payments` directly | 'Tests to add' (plan) | BLOCKED: no void model | - |
| TA | Migration: Load run twice, and while payments are being added | 'Tests to add' (plan) | BLOCKED: no registry load yet | - |
| TA | Backup: Dump that fails. Restore of a database with the view | 'Tests to add' (plan) | WRITTEN: E7.failed_dump (the view part: no view exists) | - |
| TA | Permissions: Seller, collector and staff without the tick; no reason given | 'Tests to add' (plan) | BLOCKED: no void | - |
| TA | Regression: Full existing suite; revenue before and after on the same data | 'Tests to add' (plan) | RUN: existing suite | - |

### 11.14 Dependencies and gates, and how the plan's steps map to the audit's phases S0-S12

The plan numbers its steps 0, 0a, 0b, 1a, 1b, 1c, 2a, 2b, 3, 4, 5 (plan s14, s17.4). The audit numbered its phases S0-S12. The owner's authorisation names S0-S12. This is the mapping, and the plan's own gates still apply to each:

| Audit phase | Plan step(s) | Decisions the plan needs | Technical conditions | Gate state |
|---|---|---|---|---|
| S0 | (new, from the health audit) | N-D1, N-D2 | - | DONE (R1) |
| S1 | 'Tests to add' and tests A-J, H17-H24 | none | isolated MariaDB | DONE as far as possible (11.13) |
| S2 | 0 (code part: E7, window mode); 0a (encrypted backups); 0b (restore tool) | 0 code: none. 0a: D22, D24. 0b: D11, D19, D20, D22, D25, D26 | 0b needs a whole test machine and 0a | 0 code part: allowed. **0a and 0b: BLOCKED** (D22 names, D11/D19/D25 names). Interim protections only (see master report) |
| S3 | 1a (locking, quick protection) and 1b (one lock order, retry) | none | 0 code part; query 0 result from the owner (production settings: Unknown) | Allowed on the isolated database; production settings Unverified |
| S4 | 1c (request keys) | D11, D21 | 0b and 1b | **BLOCKED by 0b** (and D11 name) |
| S5 | 2a (registry) and 2b (TrxID fields) | 2a: D2, D7, D10, D11, D12, D13. 2b: D6, D14 | 0b, 1c; a maintenance window | **BLOCKED by 0b, 1c, D7/D10/D11 names, D13 window** |
| S6 | 3 (links and view); 4 (void and approval) | 3: D8. 4: D1, D3, D4, D5, D9, D11, D15, D16, D18, D27 | 3: step 1b. 4: 1c, 2a, 3 | 3 allowed after 1b. **4 BLOCKED** (D15 names, D4 amount, 1c, 2a) |
| S7 | 5 (reports) and the nightly check; database constraints | none of its own | 2a, 4 | Read-only checks may be written early; constraints and reports **wait for 2a and 4** |
| S8 | inside 1b (E8 one by one, E11 smaller groups), 2a (review lists E10, E18, U-03), 0 (window mode, E17) | D7, D10 | see each | Parts allowed; review lists BLOCKED (names) |
| S9 | E9 (D17) | D17 (adopted) | speed measured on a copy | Allowed on the isolated database; production setting only at deployment |
| S10 | inside 0b (E24, E26) | as 0b | 0b | Interim protections only |
| S11 | (health audit N-06, N-07, N-13) | N-D5 | - | Audit attribution allowed; password values BLOCKED |
| S12 | (health audit performance items) | N-D2 for grants | - | Allowed |

**Plan implementation sequence and gates, as written** (plan s14 and 17.4; 'Approval of the step' there was NOT GIVEN; the owner's message of 2026-12-21 now gives written approval by audit phase name, S0-S12, subject to the rows above):

| Step | Decisions needed | Technical conditions | Must pass before release |
|---|---|---|---|
| **0, code part:** backup check (E7), window mode | None | None | A dump that fails is refused |
| **0, data part:** restore on a copy, preflight queries | D7, D11 | A separate server; the copy protected like the original | Restore checked; results read by the owner |
| **0a** encrypted backups | D22, D24 | 0 (code part) | H24; a backup opened with the key from the envelope |
| **0b** restore tool | D11, D19, D20, D22, D25, D26 | 0, 0a; a whole test machine | H1-H24 for the tables that exist then, and a rehearsal |
| **1a** locking, and the quick protection | None | 0 (code part); the result of query 0 from the owner | B, C3, F5; E1, E2, C4 |
| **1b** one lock order, retry | None | 1a | C, D, F except F4; the existing suite |
| **1c** request keys | D11, D21 | 0b, 1b | I, F4; H for this table |
| **2a** TrxID registry | D2, D7, D10, D11, D12, D13 | 0b, 1c | A, E, G; H for these tables |
| **2b** TrxID fields | D6, D14 | 2a | Entry points 9-14 |
| **3** links and view | D8 | 1b | C1, C3, C5; all totals identical |
| **4** void and approval | D1, D3, D4, D5, D9, D11, D15, D16, D18, D27 | 1c, 2a, 3 | J, H; C2, C6, E3; V1-V4 empty |
| **5** reports | None of its own | 2a, 4 | Changes nothing |
| Power cut setting (E9) | D17 | Speed measured on a copy |  |
| Deleting any evidence | D23 |  |  |

### 11.15 Unknowns (plan s12): none answered

| # | Unknown | Needed for | How to find out | Status |
|---|---|---|---|---|
| U1 | Real duplicates and wrong records in production | All | Preflight queries on a restored copy | UNKNOWN; still needs the owner or the production server |
| U2 | MariaDB version, isolation level, rollback and lock settings in production | 1a | Query 0 | UNKNOWN; still needs the owner or the production server |
| U3 | Speed of the queries, load and view on real data | 2a, 3 | Restored copy | UNKNOWN; still needs the owner or the production server |
| U4 | Rights of the panel's database user in production | 3 | `SHOW GRANTS`, by the owner | UNKNOWN; still needs the owner or the production server |
| U5 | Length of the maintenance window | 2a | Rehearsal on a copy | UNKNOWN; still needs the owner or the production server |
| U6 | Does the phone app send an SMS again if the panel does not answer? How many can the modem hold? | 2a | Owner, a test SMS | UNKNOWN; still needs the owner or the production server |
| U7 | bKash's official TrxID format, and whether a TrxID is unique for ever | 2a | bKash documents or support | UNKNOWN; still needs the owner or the production server |
| U8 | Can this bKash account look up a payment by TrxID? | 8.6 | bKash. The panel has no code for it | UNKNOWN; still needs the owner or the production server |
| U9 | How the three-way insert really behaves on 10.11 | 2a | Test E3 | UNKNOWN; still needs the owner or the production server |
| U10 | Whether a full restore works, and how long it takes | 0 (data part), 0b | 16.2, restore check | UNKNOWN; still needs the owner or the production server |
| U11 | Number of administrators | 4 | Owner | UNKNOWN; still needs the owner or the production server |
| U12 | Commission or accounting kept outside the panel | 4 | Owner | UNKNOWN; still needs the owner or the production server |
| U13 | How often maintenance meets a payment at the same moment (E11) | 1b | Test on the disposable database | UNKNOWN; still needs the owner or the production server |
| U14 | Does the row counter go back when a dump is loaded (E21)? | 0b | Test H3 | UNKNOWN; still needs the owner or the production server |
| U15 | Has production ever been restored? If so, are any receipt numbers doubled? | 0b | Owner; the list of receipts on paper | UNKNOWN; still needs the owner or the production server |
| U16 | How often copies leave the server | 0b | Owner | UNKNOWN; still needs the owner or the production server |
| U17 | Do the `CHECK` rules and the void queries V1-V4 work on the production version? | 4 | Test J, query 0 | UNKNOWN; still needs the owner or the production server |
| U18 | Is the Google Drive copy switched on, and where else are backups kept? | 0b | Owner | UNKNOWN; still needs the owner or the production server |
| U19 | Can the panel's user see all its own connections in the list, on the production version? *No longer needed: the command runs as root* | - | Closed by 16.2 | UNKNOWN; still needs the owner or the production server |
| U20 | How long the law or tax office wants evidence kept | Before any deletion | The owner's accountant | UNKNOWN; still needs the owner or the production server |
| U21 | Does locking the database account work as described on the production version? | 0b, 2a | Query 0, test H17 | UNKNOWN; still needs the owner or the production server |
| U22 | Are the production services the ones `install.sh` writes, without changes by hand or other programs that use the database? | 0b, 2a | Owner: list of units and database users | UNKNOWN; still needs the owner or the production server |
| U23 | Is the server's disk encrypted, and who has root access? | 0a | Owner | UNKNOWN; still needs the owner or the production server |
| U24 | Where are readable copies of old backups today? | 0a | Owner | UNKNOWN; still needs the owner or the production server |
| U25 | What happens to customers signing in while the tables are being loaded? | 0b | Rehearsal | UNKNOWN; still needs the owner or the production server |


### 11.16 The fourteen areas the owner asked to have reconciled

For each area: what the seven documents require (and which one said it), where they disagree or replace each other, the findings, and the state on the five levels (D design, A decision, I code, T test passed, V verified).
**In every area V is NO.** Nothing in this table is a finished fix.

| # | Area | What the documents require (source) | Replaced or contradicted inside the documents | Findings | D | A | I | T | V | Phase |
|---|---|---|---|---|---|---|---|---|---|---|
| 1 | **Global bKash TrxID uniqueness** | One registry of claims (`trx_claims`, events, `trx_reviews`) inside the money transaction; claim taken after the source row; `INSERT ... ON DUPLICATE KEY UPDATE`; every entry point (six sources, then all with a TrxID: D6/D14); old data loaded in a maintenance window; review lists with a named person (doc 2 s8, doc 3 s4/s6.3/s8, doc 4 s11.3) | Doc 2 loaded claim-first (deadlock, modelled): replaced by source-first in doc 3 (s3 row 1). Doc 2 said stopping the panel is optional; doc 3 says required (D13) | A1, A1b, A2, A3, A4, C6, E16, U-01, U-02, U-03 | yes | D2, D6, D12, D13, D14 adopted (blanket); D7, D10, D11 need names | no (A3 fail-closed planned in S3) | tests written, RED | NO | S5 (plan 2a/2b). **BLOCKED** by plan 0b, 1c and names |
| 2 | **Concurrent collection and unpaid-charge settlement** | One lock order for every money transaction (doc 3, 4.1, modelled 31 workflows / 5,952 combinations / 0 deadlocks); lock first, then read; claim a charge with a checked UPDATE; daily limit under the collector's lock; retry on 1213/1205 only after errors stop being swallowed (E6); mass actions one customer per transaction (doc 2-4, 4.4, 5.1-5.4) | Doc 1 said collectors and sellers are never the same row: wrong (doc 2 correction 1). Doc 2 placed E6 in 1b, doc 3 moved it to 1a (row 10) | B1, B2, B3, B3d, B6, C4, E4, E6, E8, E11, U-07, U-08, U-09 | yes | none needed | no | tests written, RED (B3d, E8, E11 not yet) | NO | S3 (plan 1a, 1b). Allowed |
| 3 | **Payment deletion and accounting integrity** | No hard delete; the original row stays; a separate void record; refuse deletion that leaves wrong records (quick protection first: refuse to delete a payment that came from a renewal, charge or collection); keep evidence (App. B/C, doc 2 design 2, doc 3 s9, doc 4) | Doc 2 'copy-and-delete' withdrawn (doc 2 correction 3) | C1, C2, C3, C4, C5, U-04, U-05, E15, E22 | yes | D8 (never delete) adopted | no | tests written, RED | NO | S6 (plan 3, 4); quick protection with S3 |
| 4 | **Cash deposit consistency** | Lock the collector, then read with a fresh snapshot; deposits are step 1 of the lock order, after `collections` (doc 4 E1, doc 6 16.7) | Doc 4: deposits had no place in the lock order; fixed in 4.1/4.2 | E1 | yes | none needed | no | test written, RED | NO | S3 (plan 1a) |
| 5 | **Recharge correction** | Same mistake as E1: read the earlier corrections after the lock (E2); D12: a recharge corrected to 0 keeps its TrxID booked | - | E2 | yes | D12 adopted | no | test written, RED | NO | S3 (plan 1a); D12 in S5 |
| 6 | **bKash renewal revert** | Revert must give the customer's bKash money back to the customer's balance and take the reseller's credit back (D3); owner decision needed first (doc 4 E3) | Safe default of doc 5/6 'no revert of bKash renewals' vs recommended default of doc 7 (see 11.17 row 1) | E3, E14 | yes | D3, D16 adopted (blanket) | no | reproduced (C7); no regression test asserts the destination, because it needs the void/ledger links of plan step 3-4 | NO | S6 (plan 4). BLOCKED by plan 1c, 2a, 3 and names |
| 7 | **`op_requests` idempotency** | A request key per money form and per customer of a mass action, a new table in its own release (1c); the key stores who, what, which amounts, result; forms valid 12 hours (D21); kept 30 days; the hash covers exact fields (4.1 5.5.1) (doc 3 App. J, doc 4 5.5, doc 5) | Doc 3: 'a unique key is enough' and 'needs no schema change': both contradicted and corrected in doc 4 (rows 6, 7, 8) | E13 (and Test F4, I1-I15) | yes | D21 adopted | no | `E13.double_submit` written, RED (covers I2 only) | NO | S4 (plan 1c). **BLOCKED**: plan says 1c needs 0b (restore rule for the new table) and D11 name |
| 8 | **Payment void and ledger reversal** | Void by 17 payment types, append-only, with opposite ledger lines in the same transaction, reversed once (3 layers); refuse when later records depend on it; old payments without links need an ordinary correction (doc 2 App. I, doc 3 App. J, doc 4 s9) | Doc 2's six void types replaced by 17 (doc 3 row 13); Doc 3's `detail` text replaced by structured lines (doc 4 row 10) | C1-C6, E3, E14, E22, U-10 | yes | D1, D3, D4 (amount limit missing), D5, D8, D9, D16, D18, D27 adopted; D15 names missing | no | tests C1-C5 RED; Test J1-J12 BLOCKED | NO | S6 (plan 4). **BLOCKED** |
| 9 | **Restore policies and audit evidence preservation** | A restore rule for every table; nothing emptied; evidence archive kept 5 years (D23); numbers never reused (E21); safety copies kept (E20); restore keeps newer tables and says so (E12); lost-bookings list; reconciliation before payments open (doc 4 s11, doc 5 11.4.2, doc 6 16.2) | Doc 3 'empty the new tables after a restore' withdrawn (doc 4 row 1) | E12, E19, E20, E21, E24, E25, E26, U-05, U-06 | yes | D19, D23 (5 y), D26 adopted; D11, D25 need names | **interim only** (see master report: counters, retention, hold, checksum, queue cleanup) | tests written, RED until S2 interim lands; Test H1-H16 BLOCKED | NO | S2 (plan 0b). Full tool **BLOCKED** |
| 10 | **Backup encryption and key management** | Encrypt archive, safety copy and ordinary backups; key in its own root-only file; two copies of each key in different hands/places; delete old readable files only after a test restore (doc 5 E23, doc 6 16.3-16.4; D22, D24) | Doc 5 'archive only, key in panel.env' replaced by doc 6 policy per kind and a separate key file | E23 | yes | D24 adopted (switch-on needs D22) | no (checksum only, as an integrity step) | Test H24 NOT APPLICABLE here | NO | S2 (plan 0a). **BLOCKED**: D22 names and places |
| 11 | **Restore locking and old-worker prevention** | Doc 5: a state file alone is not safe; add a lock and 'closed by default'. Doc 6: stop **all** services and timers, lock the panel's database account, run the restore as a root command on the server, not from the web page; old workers must not be able to connect again (H17-H22) | Doc 4's marker file and doc 5's 'services keep running and refuse work + connection list' replaced by doc 6 (rows 1-2); App. K holds the withdrawn steps | E17, E19, E26 | yes | D20 adopted; D25 needs names | **interim in-panel hold only; it is weaker than doc 6 and is NOT counted as the fix** | S2.hold_during_restore RED now; H17-H24 NOT RUN | NO | S2 (plan 0b). Full design **BLOCKED** |
| 12 | **Second-person approval** | A real second approver and a deputy, appointed by the owner in writing; approver duties; risky voids (bKash, older than 48 h, above the amount limit, would leave a seller below 0) need them; **without them the voids stay closed**; a message is not an approval (doc 3 row 12, doc 4 row 9, doc 5 row 4, 9.5/9.5.1) | Doc 3's '24-hour wait and a Telegram message' withdrawn (doc 4 row 9) | (design for C1-C6, E3 voids) | yes | D4, D27 adopted; **D15 names missing** | no | Test J6-J11 BLOCKED | NO | S6. **BLOCKED**: names |
| 13 | **Structured void ledger linkage** | Void references in their own columns, one row per ledger line (`payment_void_lines`); links by id (`payments.collection_id`, `charge_id`, `voided_at`) for new payments; old payments keep `links_complete = 0`; two releases so a rollback is safe (doc 4 rows 10-12, doc 3 App. J, 9.4) | Doc 3's `payment_voids.detail` text withdrawn (doc 4 row 10); doc 4 row 11: links cannot be added to old rows | E22, C5, U-10 | yes | D8 adopted | no | C5 RED; J12 BLOCKED | NO | S6 first part (plan 3: allowed after 1b) |
| 14 | **Owner decisions D1-D27** | 27 questions; written answer with the decision number, answer and date; recommended default is advice; names/signatures required for D7, D10, D11, D15, D19, D22, D25 (doc 7 17.2) | **Conflict**: App. K ('safe default' = what holds with no answer) vs 16.6/17.3 ('recommended default'). Doc 7 17.1 row 3 separated them. The owner's 2026-12-21 instruction adopts the recommended defaults. Doc 7 17.1 row 2 also says silence is not a yes: the owner's message is an explicit written adoption, but only as a blanket, not per decision | D1-D27 | yes | blanket adoption of recommended defaults on 2026-12-21; 9 names/values/facts missing (master report s4) | - | - | - | all |

### 11.17 Duplicate, overlapping and conflicting items

**Conflicts between the documents, and how each is reconciled**

| # | Conflict | Documents | Reconciliation |
|---|---|---|---|
| 1 | Decision defaults: 'safe default' (what holds without an answer: e.g. D1 'no reuse', D3 'no revert of bKash renewals', D4 'administrators only', D13 'do not release 2a', D22 'no encryption') versus 'recommended default' (e.g. D1 'yes, administrator only', D3 'to the customer's balance', D13 'yes, required') | App. K (doc 5/6 register, withdrawn) vs 16.6, 13 and 17.3 (doc 6/7) | Doc 7 17.1 row 3 explains the two columns were mixed. The owner's instruction 'use the explicitly documented recommended defaults' selects the **recommended** column. Where no answer exists (the BLOCKED parts) the **safe default** keeps applying: voids needing approval stay closed (D15), no encryption switch-on (D22), no production window (D13 window), no restore tool (D11/D25) |
| 2 | Registry release: doc 2 recommended 'no' to stopping the panel; doc 3 says required | doc 2 vs 3 | Explicit correction with evidence (old code does not read the registry; doc 3 s3 row 4). Treated as resolved **as design**; the window is BLOCKED (D13 time) |
| 3 | Second person: doc 3 'a 24-hour wait and Telegram message'; doc 4 'a message is not an approval' | doc 3 vs 4 | Explicit correction (doc 4 row 9). Withdrawn text is App. J |
| 4 | After a restore: doc 3 'empty the new tables'; doc 4 'nothing is emptied' | doc 3 vs 4 | Explicit correction with reason (evidence would be destroyed) |
| 5 | Request keys: doc 3 'unique key is enough' + 'needs no schema change' | doc 3 vs 4 (rows 6, 7) | Corrected: own table, own release 1c |
| 6 | Restore start: web page (docs 3-5) vs root command on the server with services stopped (doc 6) | docs 3-5 vs 6 (16.1 rows 1-2) | Doc 6 counts ('where it differs from older text, it counts'). The existing web restore is the thing to replace; **until then the S2 interim protections are only extra layers** |
| 7 | Marker file closes payments (doc 4) vs 'not safe alone' (doc 5) | doc 4 vs 5 | Doc 5 counts: lock plus closed-by-default plus (doc 6) account lock |
| 8 | Step order: s6.5 put the restore tool before 1a; s14 did not | doc 4 | Fixed in doc 5/6 (16.7): 1a and 1b do not wait for the restore tool |
| 9 | Question 11 needed 'before 1c' but step 0 data part already needs a restored copy | doc 5 | Fixed in 16.7/17.4 |
| 10 | Questions 19 vs 25 (who opens payments); 22 vs 24 (who encrypts ordinary backups) | doc 6 | Fixed in doc 7 17.1 rows 4, 5 |
| 11 | 'Written yes' column read as 'received'; silence treated as a yes for D12, D14, D18, D21, D26, D27 | doc 6 | Fixed in doc 7 17.1 rows 1, 2. **This reconciliation does not treat silence as a yes**; those six are adopted only because the owner's message adopts recommended defaults, and each is recorded as 'blanket' |
| 12 | Audit-phase names S0-S12 (health audit and the owner's message) vs plan step names 0, 0a, 0b, 1a-5 | audit vs plan | Mapped in 11.14. The plan's gates (decisions, conditions, steps before) still apply to each |
| 13 | ID namespaces overlap: finding E1-E26 vs plan Test E1-E4 (claims); decision D1-D27 vs plan Test D1-D3 (concurrency); finding A/B/C vs Test A/B/C | all | In this audit tests are always written 'plan Test X' and decisions 'D n'. No finding or decision was merged with a test |

**Duplicate or overlapping findings (kept as separate rows because the code paths differ)**

| Pair or group | Why they overlap |
|---|---|
| A1 / A1b / A2 | one cause (TrxID unique only per table); different entry points or timing |
| C3 / C4 / U-04 | all three are the charge-status functions in `mod_extras.charges_bulk` and `mod_subs.charge_delete` |
| C5 / E22 | both come from searching note text instead of links by id |
| E19 / E24 / E25 / E26 | all effects of a restore; E19 is the missing hold, the others are what a restore brings back or removes |
| E1 / E2 | same coding mistake (a lock followed by a read from the old snapshot) in two functions |
| E13 / Test I / Test F4 | the finding is the missing protection; the tests are what it must show |
| E4 / E6 / B6 | all three are lock-and-read order problems at different layers |
| U-07 / U-08 / U-09 | lock-order members of finding group B |

**Findings the later documents cancelled explicitly with evidence:** none. **Findings that changed wording or design:** E7 (doc 2: also the update.sh backup omits tables, U-06), A4 (doc 2: text and table definition contradicted), B3 (doc 2: evidence of two runs).

### 11.18 State of the historical findings

* **Fixed with test evidence (historical A-E, U): none.** The only items fixed with passing tests are the new audit findings N-01 and N-16 (S0).
* **Open, with a regression test that fails today because the defect is there (S1: 26 tests; S2 adds tests for E12, E20, E23, E24, E26):** A1, A1b, A2, A3, A4, B1, B2, B3, B6, C1-C5, E1, E2, E4, E5, E6, E7, E12, E13, E15, E16, E19, E20, E21, E23, E24, E26, U-04.
* **Open, no test yet (or the test is blocked):** B3d, C6, E3, E8, E9, E10, E11, E14, E17, E18, E22, E25, U-01 to U-03, U-05 to U-10.
* **Owner decision or blocked by names:** see 11.14 and the master report.


### 11.19 Remediation progress on the branch (update after releases R1-R5)

This section does not change any original description, severity or source in 11.4; it only records what the remediation branch `remediation/s0-s1-password-safety-and-tests` has done. The full per-finding table, evidence, migrations and commits are in `docs/REMEDIATION_MASTER_REPORT.md`. Nothing here is deployed; production was not accessed, so no finding is verified against production data.

| Status on the branch | Findings |
|---|---|
| FIXED (regression test red on `d14f67c`, green now; branch only, not deployed) | N-01, N-16, E7, E21, A3, B1, B2, B3, B6, C3, C4, E1, E2, E4, E6, E8, E11, E15, U-04, U-07, N-06, N-09, N-12 |
| PARTIALLY FIXED | C1, C2 (dangerous deletes refused; void model not built), C5 (links for new payments only), E9 (installer only), E12, E19, E20, E22, E23, E24, E26 |
| UNVERIFIED (not reproduced; guard test or defensive fix only) | B3d, U-08, U-09 |
| OPEN with a failing test that belongs to a blocked phase | A1, A1b, A2, A4, E13, E16, E5 |
| OPEN, no test yet, or blocked by an owner decision or by names | C6, E3, E10, E14, E17, E18, E25, U-01 to U-03, U-05, U-06, U-10, N-02 (production grants), N-03, N-04, N-05, N-07, N-08, N-10, N-13, N-14, N-15 |

**Update 2026-12-22:** the owner-decision process was removed (see `docs/REMEDIATION_POLICY.md`) and payment entry is now Administrator-only (R7). Finding statuses below are unchanged by that.

Verified 2026-12-21 (HEAD `8966ae4`): the 47 money tests exist; N-12 is created by the install, update and restore schema paths and by an upgrade from the audited schema; E9 and N-09 are fixed in the repository only and their production status is UNVERIFIED; C5 is PARTIALLY FIXED; the six outstanding money tests (A.pairs, A2, A4, A.no_trxid, E13, E5) remain as dependencies. Decisions still needed: `docs/OWNER_DECISION_WORKSHEET.md`.

C1 and C2 were reported inconsistently once in a progress message. They are PARTIALLY FIXED: a green test for them means a dangerous deletion is refused; it is not the void and reversal the plan requires (plan step 4, blocked by plan step 0b and by decisions D4 amount, D11 and D15 names).

---

## 12. Critical and High-Risk Findings

### 12.1 New findings of this audit

#### N-01 [Critical] A stored customer password written between back quotes is run by FreeRADIUS as an expression (including its SQL function)
* **Area:** Security / RADIUS. **Priority:** P0
* **Evidence type:** Experimentally confirmed on a private local FreeRADIUS 3.2.5 with a SQLite stand-in; production configuration Unverified
* **Files / tables:** Writers: `mod_portal.py:413-428` (customer changes own password: length 6-64 only, no character rule), `mod_subview.py:416-425`, `app.py:834-836,1697` (PASSWORD_RE `core.py:20` allows every printable character), CSV import. Stored by `radius.py:sync_subscriber` into `radcheck.Cleartext-Password`. FreeRADIUS source (`rlm_sql` `sql_fr_pair_list_afrom_str`, release 3.2.5): a value that starts and ends with a back quote is marked for expansion and expanded when the user is authorised
* **Reproduction scenario:** A customer (or staff member who can set a subscriber password) saves such a password; the next login attempt for that username makes FreeRADIUS evaluate it. In the isolated test, two canary rows in a throw-away SQLite file were changed by this route; no panel or production database was used
* **Impact:** FreeRADIUS evaluates it with its database account, which `install.sh:394-395` grants SELECT, INSERT, UPDATE and DELETE on the whole panel database (see N-02): payments, balances and staff accounts could be changed by one customer. Not yet shown on the real MariaDB driver or on production
* **Recommended correction:** Refuse passwords that start and end with a quote or back quote (and, defensively, contain `%{`) in every writer, including the portal; add a read-only scan of existing rows; reduce the FreeRADIUS database rights (N-02). Do not test against production
* **Required regression test:** Unit test of every password writer with a back-quoted value and a quote-wrapped value; a live FreeRADIUS test on an isolated machine proving the value is stored but never expanded; existing-data scan query returns no rows

#### N-02 [High] The FreeRADIUS database account has write access to every table of the panel database
* **Area:** Security / RADIUS. **Priority:** P0
* **Evidence type:** Static (install.sh) - production grants Unverified
* **Files / tables:** `install.sh:394-395` grants `SELECT, INSERT, UPDATE, DELETE ON radius.*` to the FreeRADIUS user; the panel and FreeRADIUS share one database
* **Reproduction scenario:** Any query FreeRADIUS runs, or an expression it evaluates (N-01), can use the account's rights on every table.
* **Impact:** Any flaw in FreeRADIUS configuration, a query, or N-01 can reach payments, balances, `panel_admins` password hashes and the audit log
* **Recommended correction:** A separate database for the panel, or column/table grants: FreeRADIUS needs SELECT on radcheck/radreply/radusergroup/radgroup*/nas and INSERT/UPDATE on radacct/radpostauth only. Owner/ops decision (changing grants on a live system is outside this audit)
* **Required regression test:** Test that the FreeRADIUS user cannot read or write `payments`, `panel_admins`, `user_ledger`; the freeradius CI job still passes

#### N-03 [High] The bKash SMS booking path trusts unauthenticated text, and its secret token is part of the URL that web server and gunicorn logs record
* **Area:** Security / Payments. **Priority:** P0
* **Evidence type:** Static code. Log retention and phone/modem setup in production Unverified
* **Files / tables:** `mod_bksms.py:275-286` accepts the token as `/sms-in/<token>`; `deploy/Caddyfile.tmpl` logs requests to `/var/log/caddy/isp-panel.log` (5 files of 20 MiB) and `install.sh:667` starts gunicorn with `--access-logfile -` (system journal). The CSRF check is skipped for this endpoint (`app.py:328`). The sender name comes from the same request (`sender_ok`)
* **Reproduction scenario:** Anyone who obtains the token from a log, a screenshot or the phone app can post a text that looks like a bKash received-payment SMS and renew a customer or credit a balance. A forged SMS reaching the modem with a spoofed sender is also possible in principle (Unverified)
* **Impact:** Money booked with no real bKash payment behind it; found only by a manual comparison with bKash statements
* **Recommended correction:** Send the token in a header, not the path; rotate it (Settings already supports a new token); compare each booked SMS payment with the bKash merchant statement (daily reconciliation); owner decision on auto-booking limits
* **Required regression test:** Test: path token is refused when header mode is on; amount above the limit goes to review; reconciliation query lists SMS bookings without a statement line

#### N-04 [High] No database-level integrity: 0 foreign keys and 0 CHECK constraints in `sql/panel_schema.sql`; money tables are mutable rows
* **Area:** Accounting / Design. **Priority:** P1
* **Evidence type:** Static (counted in the schema file and the 85 tables of the isolated copy)
* **Files / tables:** `sql/panel_schema.sql` (1,319 lines); `payments`, `user_ledger`, `sub_ledger`, `payment_credits` have only plain indexes. `DELETE FROM payments` is possible from the panel (C1) and from any database user with DELETE
* **Reproduction scenario:** Delete a payment from the panel (C1) or insert two bookings with the same TrxID: the database accepts both.
* **Impact:** Orphans (C2), duplicate bookings (A, B) and wrong balances are possible by design; correctness rests on application code alone
* **Recommended correction:** Unique and CHECK rules where cheap (non-negative balances), link ids, void instead of delete (plan steps 2-4). Needs a maintenance window for existing data (plan s.6)
* **Required regression test:** Schema test: money tables reject a negative balance and a duplicate claim; migration is idempotent (`panel_schema.sql` re-run twice)

#### N-05 [High] No reconciliation, no period close: balances are cached numbers and nothing checks them against the ledger lines
* **Area:** Accounting. **Priority:** P1
* **Evidence type:** Static (no job, page or query found: searched `reconcil`, closing, period lock)
* **Files / tables:** `subscribers.balance`, `panel_admins.balance` are updated beside `sub_ledger`/`user_ledger` inserts; the Monthly Statement (`mod_ops.py:55-113`) takes the opening and closing from the last ledger line, while the live balance comes from the column
* **Reproduction scenario:** A balance column is changed by hand or a booking half-fails: nothing flags the difference.
* **Impact:** A drift between the column and the ledger (from A-E findings, manual SQL, restore) is invisible; past months can change when a payment is deleted (C1)
* **Recommended correction:** A read-only nightly check (sum of ledger lines against balance, payments against ledger, payments against `portal_payments`/`sms_payments`/`collections`), an alert, and a month-close flag before any void is allowed (owner decision D5)
* **Required regression test:** Reconciliation queries (plan Appendix G) return zero rows on a clean database and flag a seeded difference

#### N-11 [High] The test suite has no concurrency, idempotency, deletion-integrity or restore test; 0 occurrences of Thread/concurrency in `tests/test_pages.py`
* **Area:** Testing. **Priority:** P0
* **Evidence type:** Measured by search
* **Files / tables:** `tests/test_pages.py` (6,371 lines, 420 `check(` calls, 427 `ok` lines in today's run); `tests/test_pages.py:5617-5629` replaces the dump with a fake one
* **Reproduction scenario:** Search the test file for Thread, barrier or concurrency: no match.
* **Impact:** Every finding in section 11 can regress unnoticed; CI is green while A-C still reproduce
* **Recommended correction:** Add the Tests A-J and H17-H24 of the earlier plan before any fix
* **Required regression test:** (this item is the test plan)

**N-01 read-only check for later (not run, production not accessed).** After the owner approves it, the following read-only query on the production database shows whether any stored password already starts and ends with a quote or back quote: `SELECT username FROM radcheck WHERE attribute = 'Cleartext-Password' AND CHAR_LENGTH(value) > 1 AND LEFT(value,1) IN ('\'','"','`') AND RIGHT(value,1) = LEFT(value,1);` It lists usernames only. Do not print the values anywhere.

### 12.2 Earlier P0 findings (details in section 11.4)

| Group | Findings | Why it matters |
|---|---|---|
| Global bKash TrxID | A1, A1b, A2, A3, A4, C6, E16, U-01, U-02 | The same real payment can be booked twice, or a real payment refused |
| Concurrent collection and charges | B1, B2, B3, B6, E4, E6, E13, C4 | Two clicks or two staff can double charge or double renew |
| Payment deletion, void and ledger | C1, C2, C3, C5, U-04, E22, E14 | Money disappears from reports and balances without a reversal |
| Cash deposit and recharge correction | E1, E2 | Reproduced again: 1,000 handed over against 500; 3,800 instead of 4,400 |
| bKash renewal reversal | E3 | Reproduced again: the customer ends with neither service nor money |
| Backup and restore | E7, E12, E19, E20, E21, E23, E25 | No safe way back after a bad update or restore; backups readable by anyone holding them |

---

## 13. Recommended Remediation Sequence

This is a **proposal**. Nothing here is approved. Each step needs its own written approval from the owner naming the step. The order keeps the earlier plan's logic (backup safety first, then locking, then request keys, then the TrxID registry, then void), and adds the new security items at the front where they are small and independent.

### 13.1 Prioritised roadmap

| Priority | Step | Addresses | Needs first |
|---|---|---|---|
| **P0** | S0: password rule for every writer, existing-data scan, FreeRADIUS grants review | N-01, N-02, N-16 | Owner approval; decision on grants |
| **P0** | S1: write the missing tests first (concurrency A-J, deletion, restore H, password writers) and run them red on an isolated database | N-11, every P0 finding | Test environment (exists) |
| **P0** | S2: backup safety (failed dump refused, encryption, restore holds payments), then restore tool | E7, E12, E19-E21, E23, E25 | D11, D19, D20, key policy |
| **P0** | S3: fail closed and stop swallowing errors in the four money places; one lock order; lock-first-then-read in collection, deposits, charges, recharge correction, renew from balance | B1, B2, B3, B6, C4, E1, E2, E4, E6, A3 | S1 |
| **P0** | S4: request keys on every money form | E13 | D21 |
| **P0** | S5: global TrxID registry in the money transaction, TrxID asked at the other entry points, SMS trust controls | A1, A1b, A2, A4, C6, E16, U-01, U-02, N-03 | D1, D2, D6, D12, D13, D14, maintenance window |
| **P0** | S6: link ids on payments and ledgers, void instead of delete, reversal by type; quick protection first: refuse deletion of a payment that came from a renewal, charge or collection | C1, C2, C3, C5, U-04, E3, E14, E22 | D3, D4, D5, D8, D15, D16 |
| **P1** | S7: reconciliation job and database constraints | N-04, N-05, U-05, E5, E15 | D5, retention (question 20) |
| **P1** | S8: portal and gateway edge cases (deleted customer, pending after 3 days, `working` SMS), mass renewal one by one, maintenance snapshot, update window | E8, E10, E11, E17, E18, U-03, B3d | D7, D10 |
| **P1** | S9: durability setting | E9 | D17 |
| **P1** | S10: restore side effects | E24, E26 | S2 |
| **P2** | S11: audit attribution, password policy, swallowed-error review | N-06, N-07, N-13, N-16 | - |
| **P3** | S12: indexes, atomic limits, key fallback, request size, dependency check, CoA queue | N-08, N-09, N-10, N-12, N-14, N-15 | measure on a copy |

### 13.2 How every earlier finding is addressed

| Earlier finding | Step | Earlier finding | Step |
|---|---|---|---|
| A1, A1b, A2, A4 | S5 | E8 | S8 |
| A3 | S3 and S5 | E9 | S9 |
| B1, B2, B3, B6 | S3 | E10, E11, E17, E18 | S8 |
| B3d | S1, S8 | E12, E19, E20, E21, E23, E25 | S2 |
| C1, C2, C3, C5, U-04 | S6 (quick protection first) | E13 | S4 |
| C4 | S3 | E14, E22 | S6 |
| C6 | S5 and S6 (D1, D9, D12) | E15, E5, U-05 | S7 |
| E1, E2, E4 | S3 | E16, U-01, U-02 | S5 |
| E3 | S6 (D3) | E24, E26 | S10 |
| E6 | S3 | E7 | S2 |
| U-03 | S8 | - | - |

Every one of the 52 earlier findings appears in this table or in 13.1.

### 13.3 Rules for the work itself

* Test first, red, then fix, green, on the isolated database; then a rehearsal on a restored copy of production for any step that touches money tables.
* One step per release, in a quiet hour; the TrxID registry step in a maintenance window (D13).
* A change is not a fix until its regression test passes (section 11.5).
* Do not combine security steps (S0) with money steps.


---

## 14. Required Owner Decisions

> **Superseded 2026-12-22 (historical):** no longer an active requirement; see `docs/REMEDIATION_POLICY.md` section 3 for the practical default that replaced each question.


**0 of 27 earlier decisions (D1-D27) are answered**; the text is in section 11.6. The audit adds these questions, which are new:

| # | Question | Blocks |
|---|---|---|
| N-D1 | May passwords starting and ending with a quote or back quote be refused for customers, and may existing ones be listed (usernames only) so the owner can ask those customers to change them? | S0 |
| N-D2 | May the FreeRADIUS database account be limited to the tables it needs (or the panel moved to its own database)? Who performs it on the server? | S0, N-02 |
| N-D3 | Should bKash SMS bookings be limited by amount, and should the token move from the web address to a header (the phone app must support it)? Is there a daily comparison with the bKash statement and who does it? | N-03 |
| N-D4 | Are production backups copied to Google Drive or anywhere else, and who holds `panel.env` (the settings key)? | E23 |
| N-D5 | Minimum length and form of customer passwords, and whether the portal may have its own login separate from PPPoE | N-07 |

Answers must be written, with names where the earlier register asks for names. A recommended default is not a decision.

---

## 15. Testing Gaps

| Gap | Detail |
|---|---|
| Concurrency | **0** concurrency tests in `tests/test_pages.py`; CI cannot see B1-B3, B6, E1, E2, C4 |
| Idempotency | No test posts a money form twice (E13); the one token case is untested for other forms |
| Deletion and void integrity | No test for payment delete, mass charge status, or void of a bKash receipt; one test (double revert) exists |
| TrxID | No cross-entry-point test; a lookup failure is never simulated |
| Restore | The suite replaces the dump with a fake and never loads a real dump; no test of E12, E19-E26 |
| Backup failure | No test that a failing dump stops `update.sh` (E7) |
| FreeRADIUS password handling | Nothing proves a stored value is never expanded (N-01); the CI FreeRADIUS job checks the config only |
| Price rules | No test that Python and SQL price and due calculations agree |
| Authorization matrix | No generated test that every route is denied to every role that should not have it |
| Error injection | No test that a database error inside a money step leaves nothing committed (E6) |
| Shell and installer | The three shell checks need root; they run only in CI |
| What the green suite does prove | Pages render for four roles, many rules (427 checks) hold, SNMP, OLT and PON parsers behave |

The earlier plan's Tests A-J and H17-H24 are **designed, not written, not run**.

---

## 16. Implementation Readiness Assessment

| Question | Answer |
|---|---|
| Is the application reliable, consistent, secure and ready for controlled remediation? | **Not yet consistent or fully secure.** Reliable for ordinary single-user work (the page suite passes); not reliable under concurrency or repeated submission |
| Is the earlier plan still valid? | Yes. Its findings reproduce; its designs are untested proposals |
| Can remediation start? | **Only after** (1) the owner approves a named step in writing, (2) the missing tests exist and fail first, (3) the owner answers the decisions that block that step |
| What can start with the least risk? | S1 (tests only, no behaviour change) and S0 (small password rule) |
| What must not start yet | Restore tool, TrxID registry, void model, any production-data change: they need decisions D1-D27, a rehearsal on a restored copy, and in two cases a maintenance window |
| Code or database changed by this audit | **None** |
| Missing evidence | Production MariaDB version, grants, table sizes; whether Drive backups are on; bKash and SMS device setup; production FreeRADIUS config; real duplicate data (the preflight queries were never run); a real restore |

**Final status: READY TO PLAN, NOT READY TO IMPLEMENT.** Stop here and wait for the owner's explicit approval before changing any software.

---

## Appendix A. Evidence log

| Item | What was done |
|---|---|
| Isolated database | `~/mariadb-ci` MariaDB 10.11.10 on 127.0.0.1:3307; the instance was wiped and rebuilt from an exported copy of the audited commit (outside the repository); two extra databases `audit1`, `audit2` for parallel runs |
| Existing tests | Section 2.4 |
| Reproductions | `audit_repro.py` (scratch folder, outside the repository), A1-C7 as listed; outputs kept in the scratch folder |
| FreeRADIUS experiment | Temporary folders under `/tmp` in WSL: one FreeRADIUS process with a SQLite file of five test users and two canary rows; stopped afterwards; no panel data, no production; it showed that a quote-wrapped value is stored literally, and a back-quote-wrapped value is expanded |
| Source check | The FreeRADIUS 3.2.5 source of `rlm_sql` was read through a fetch of its public files to explain the behaviour (the section that marks back-quoted values and the xlat function) |
| Static scans | Route inventory (361), SQL string-building pattern scan, `safe`-filter and `innerHTML` scan, shell and upload use scan, GET-with-write scan, `except Exception` count, index and constraint listing |
| Not done | No production access, no real restore, no run of the three shell checks, no load test, no formal penetration test, no change to the repository other than this file |
