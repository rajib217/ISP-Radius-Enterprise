# S5 plan: one registry for every bKash TrxID

**Status: steps 1-3 are done (tests; registry table, normaliser, atomic claim, backfill and report; the six entry points, pending_reconciliation, the Administrator's reconcile route, SMS and portal lock order). Section 8 is the as-built record. Not committed, not pushed, not deployed. See section 7 (revision of 2026-12-22), which replaces the statements it contradicts in sections 2.2, 2.5 and 3.** Written 2026-12-22 from the code at commit `c372cf3`. It follows `docs/REMEDIATION_POLICY.md` (no owner decision, name or approval is needed for anything below). E5 (POS approval code) and the void/release of a TrxID (C6, plan step S6) are **not** part of this plan.

Findings it addresses: **A1, A1b, A2, A3 (fail-closed part already done in S3), A4, E16, U-01 (partly), U-02, U-03, C6 (only the "never blocked by a record that booked no money" half)**. Tests that must turn green: `A.pairs`, `A2`, `A4`, `A.no_trxid` (today red).

## 1. What exists today (checked in the code)

| Entry point | Code | TrxID rule | Duplicate protection today |
|---|---|---|---|
| Collector / Administrator collection | `mod_collect.py:383` (`TRX_RE` 8-12), insert at `:440` into `collections` | typed, upper-cased | `trx_used()` read, then `UNIQUE uq_trx` on `collections` |
| Reseller recharge by hand | `mod_bkash_report.py:229-250` (`TRX_RE` 6-20), `topups` | typed | `trx_used()` read, `uq_trx` on `topups` |
| bKash SMS (phone or modem) | `mod_bksms.py:310` `INSERT IGNORE INTO sms_payments`, then `trx_used()`, `settle()` | parsed from the SMS | `uq_trx` on `sms_payments`; the SMS row itself blocks the TrxID for everyone, even when it was ignored or unmatched (A4) |
| Unmatched SMS booked by an administrator | `mod_bksms.py:495` `bksms_apply` | the SMS row's | `trx_used()` only |
| Portal checkout return | `bkash.py:269` `settle_portal` | gateway answer, cut to 64, **empty accepted** (E16) | `uq_trx` on `portal_payments` only (never reads the other tables) |
| Seller top-up checkout return | `bkash.py:332` `settle_topup` | same | `uq_trx` on `topups` only |

* `uq_trx` exists on four tables (`collections` VARCHAR(32), `sms_payments` VARCHAR(32) NOT NULL, `topups` and `portal_payments` VARCHAR(64) NULL), so two tables never see each other: A1, A1b, A2.
* Collations differ (`collections` and `sms_payments` general_ci, `topups` and `portal_payments` unicode_ci): all case-insensitive, so a lower-case value collides inside a table; nothing normalises across tables.
* `trx_used()` (`mod_bkash_report.py:197`) was made fail-closed in S3 (A3). It still treats **any** SMS row as booked (A4) and ignores the customer's other TrxID-less money entries (U-01).
* Accepted formats differ per entry point (8-12, 6-20, anything up to 64) (U-02).
* Operations around the claim already built: customer row lock (`core.lock_customer`), request keys (`op_requests`, S4), `money_retry`, one lock order "customer, then people".

## 2. Design

### 2.1 One table: `trx_claims`
```sql
CREATE TABLE IF NOT EXISTS trx_claims (
  trx_norm    VARCHAR(64)  CHARACTER SET ascii COLLATE ascii_bin NOT NULL,   -- the canonical TrxID (2.2)
  source      VARCHAR(16)  NOT NULL,       -- collection / topup / portal / sms
  source_id   INT UNSIGNED NOT NULL,       -- id in the source table
  amount      DECIMAL(12,2) NULL,
  state       VARCHAR(12)  NOT NULL DEFAULT 'booked',   -- 'booked' (S5); 'released' arrives with the void model (S6)
  actor       VARCHAR(64)  NOT NULL DEFAULT '',
  created_at  DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (trx_norm),
  KEY idx_source (source, source_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
```
The PRIMARY KEY is the one database-wide uniqueness rule. A claim exists **only for money that was actually booked**: an SMS that is `ignored`, `unmatched` or `working`, a pending portal or top-up row, and a refused attempt create none. (`trx_events`, the append-only history of the plan, is left out: the audit log and the source rows already say who booked what. It can be added with S6 if needed.)

### 2.2 One normaliser and one rule: `core.norm_trx(raw)`
Strip, upper-case, keep as is only if it matches `^[A-Z0-9]{6,32}$`; otherwise it is **invalid** and the booking is refused (not shortened, not cut to 64). Human entry points keep their own stricter length (collector 8-12 stays) but always pass through `norm_trx`. The gateway's answer is treated as opaque by the panel, so a gateway TrxID outside this rule is not booked with a guess. **What happens to such a payment is replaced by section 7.1 (it is kept as `pending_reconciliation`, not `failed`).** **bKash's official TrxID format is not documented in the repository (an old "unknown 7"); 6-32 letters and digits is the safe superset of everything the panel accepts today and must be confirmed against real bKash answers before release.**

### 2.3 Claim inside the money transaction: `core.claim_trx(trx, source, source_id, amount)`
1. Normalise; invalid or empty: raise `TrxRefused("...")` before any write (this is `A.no_trxid`).
2. `INSERT INTO trx_claims ... ON DUPLICATE KEY UPDATE trx_norm = trx_norm`, then `SELECT ... FOR UPDATE`. A request that finds a row owned by another source/id raises `TrxRefused("already booked as <source> #<id>")`. (`ON DUPLICATE KEY UPDATE` takes the write lock at once; a plain INSERT would take a shared lock and three requests with one TrxID could deadlock; same rule as the request keys.)
3. A request that races another one with the same TrxID **waits** on the primary key until the first commits (then it is refused) or rolls back (then it wins). No outcome depends on timing.
4. Legacy second line, kept permanently and fail-closed: `trx_used()` still looks in the four tables, now counting `sms_payments` rows only in the states that booked money (`renewed`, `balance`). This covers rows written by old code or before the claim table existed.
5. The claim row commits or rolls back with the booking. Nothing outside the database (SMS, router, gateway) is touched before the commit, so `money_retry` after a deadlock repeats nothing.

Callers turn `TrxRefused` into the answer each entry point already gives for "already booked" (a flash message, `status: duplicate` for SMS, `failed` for gateway rows). A refusal rolls back, so it writes nothing, keeps no key and no claim.

### 2.4 Where the claim goes (lock order)
The panel's order is **customer, then claim, then people (sellers, collectors)**. This is the only order that cannot deadlock between a collector and a portal payment of the same customer with the same TrxID (claim-first on one side and customer-first on the other would). So:

| Entry point | Change |
|---|---|
| Collection | in `mod_collect.post()`, right after the `collections` insert and before `activate_one` (the customer is already locked by `collect_one`) |
| Reseller recharge by hand | in `bkash_payment_add`, before the balance update (no customer; claim, then seller) |
| SMS | in `mod_bksms.settle()` after the customer is locked and before `_credit_seller`/`activate_one`/`_to_balance`; intake stops treating the SMS row as a booking (A4) |
| Unmatched SMS booked by an administrator | `bksms_apply` goes through `settle()`, so the same claim |
| Portal checkout return | `settle_portal` is re-ordered: customer lock first, then the claim, then the `pending -> completed` update and the seller credit (today the seller is touched first, which is also the B6-type order) |
| Seller top-up checkout return | `settle_topup`: claim, then the `pending -> completed` update and the balance |

### 2.5 Old data (compatibility)
* **Backfill, idempotent, inside `sql/panel_schema.sql`** (it already runs at install, update and after a restore): `INSERT IGNORE INTO trx_claims` from the four tables, oldest first (`ORDER BY created_at, id`), only booked rows (`collections.status='posted'`, `topups.status='completed'`, `portal_payments.status='completed'`, `sms_payments.status IN ('renewed','balance')`), normalised in SQL. A TrxID booked twice in the past keeps the claim of the oldest booking; the later row stays booked and is not touched (no balance, expiry or payment changes). Such historic duplicates are listed by a read-only query file (`deploy/scan-duplicate-trx.sql`), not fixed automatically.
* Because the backfill runs on every schema apply, **restore needs no special rule**: after `apply_schema()` the claims are rebuilt from the restored source tables, so a restore of an older backup cannot leave a claim for a booking that no longer exists, and cannot lose one that exists.
* `uq_trx` on the four tables stays (second line of defence). One known leftover: `collections.uq_trx` keeps blocking a TrxID after a receipt is voided (C6); that is the void model (S6) and is **not** changed here.

### 2.6 Deployment
Old workers do not read the registry. The gap between "new code booked" and "old code did not look" is closed only if no old code books: the policy's **short panel stop** for this one release (the update procedure stops and starts the service; maintenance job and SMS/modem services stop first). Everything else is an ordinary reload. The layer in 2.3 step 4 keeps old rows protected throughout.

### 2.7 Rollback
Revert the code: the table and backfilled rows are harmless, the four `uq_trx` keys and the legacy `trx_used()` check of the old code still work. Drop `trx_claims` only if wanted. Nothing in the schema change is destructive; no existing column changes.

## 3. Tests (written first, red on the current code)

Existing, must turn green: `A.pairs` (five sources against each other, both orders), `A2` (collector against SMS at the same moment), `A4` (an ignored SMS does not block a real booking), `A.no_trxid`.
New:
1. Same TrxID, any two sources, **concurrent**, repeated 20 times with the start order alternated: exactly one booking, the other refused, balances and expiry as for one payment.
2. Three requests, one TrxID, the first rolls back (forced error after the claim): exactly one wins; no claim left by the rolled-back one.
3. Refusal leaves nothing: no payment, ledger, receipt, key or claim.
4. Normalisation: lower case, spaces, tab, a trailing newline refer to the same TrxID; punctuation or a 33-character value is refused for every entry point.
5. Gateway answer without a TrxID (empty, only spaces, with punctuation): not booked, row `failed` with a message, audit entry.
6. SMS states: `ignored`, `unmatched`, `working` rows hold no claim; a collector can book the same TrxID; an administrator can still book an unmatched SMS afterwards; the same SMS twice is booked once.
7. Legacy rows: a row in each of the four tables with no claim still blocks every other entry point (second line of defence).
8. Backfill: idempotent (applied three times, same rows); oldest booking owns a historic duplicate; ignored/pending/void rows get no claim; the scan query lists the duplicate.
9. Lock order: collector and portal on the **same customer, same TrxID** at once (the claim-first deadlock case) and on the same customer with different TrxIDs: no 1213 reaches a user, one booking for the same TrxID, two for different ones.
10. Restore: dump taken, a TrxID booked, `job_restore` of the older dump: after the restore the claim of the lost booking is gone and the TrxID can be booked again; claims of surviving bookings are present (rebuilt by the backfill).
11. Rollback of the release: the previous code run against a database that has the table: all existing tests of the previous code pass.
12. Schema applied three times without error; old-to-new upgrade from the audited schema.
13. Every existing suite (pages, money, PAY, S4 request-key tests, OLT, PON, SNMPv3) stays as it is; any test that books the same TrxID in several places must be adapted only where it relied on the SMS-row-blocks-everyone behaviour (A4), and each such change is listed in the report.

## 4. Steps, in order
1. Write tests 1-13 (red). 2. Schema: `trx_claims`, backfill, duplicate scan file. 3. `core.norm_trx`, `core.claim_trx`, `TrxRefused`; `trx_used()` counts only booked SMS states. 4. Wire the six entry points in the order of 2.4, one commit-sized change at a time with its tests. 5. Gateway TrxID refusal (E16). 6. Backup/restore and migration tests. 7. Full regression on isolated databases and a clean export of the commit; browser check of the collection, recharge and unmatched-SMS screens.

**Separate step "S5b" (not in the first pass):** U-01. Ask for a TrxID wherever the method is bKash and none is asked today (Add Balance, Payments add, Activation, Renew), and remove bKash from Mass Payment (policy defaults D6/D14). This changes several forms and their wording, so it is planned apart and verified in the browser.

## 5. Risks and limits (stated now)
* **bKash TrxID format is not confirmed** (2.2). A too narrow rule would refuse a real gateway payment; the plan therefore keeps the rule wide (6-32 letters and digits) and refuses only what cannot be a TrxID. It must be checked against real answers before release; it cannot be checked from the repository.
* A payment typed without a TrxID, or with a wrong one in the right format, cannot be detected (U-01 limit stays until S5b).
* A TrxID voided by a receipt void stays blocked by `collections.uq_trx` until S6.
* Old code running while the new code is live is a gap; the short stop closes it. It cannot be closed by tests on one machine.
* The portal/SMS paths still take the seller before the customer in places (B6-type). The re-order in 2.4 fixes `settle_portal`; `settle()` for SMS is checked by test 9.
* Not verified until built: the exact SQL of the backfill on a production-size table (it is one pass per table; it must be timed on a restored copy).

## 6. Files expected to change
`sql/panel_schema.sql`, `panel/core.py` (normaliser, claim, exception), `panel/mod_bkash_report.py` (`trx_used`, recharge), `panel/mod_collect.py`, `panel/mod_bksms.py`, `panel/bkash.py`, `deploy/scan-duplicate-trx.sql` (new), `tests/test_money_integrity.py`, `tests/test_pages.py` (only if a test relied on A4), `docs/REMEDIATION_MASTER_REPORT.md`, `docs/S5_TRXID_REGISTRY_PLAN.md` (as-built section).


## 7. Revision of 2026-12-22

### 7.1 Gateway success without a usable TrxID (owner rule; replaces "marked failed")
The gateway's payment success and the customer's service renewal are two separate events. When the gateway reports success but the TrxID is missing or not acceptable (`core.norm_trx` returns None):
1. The payment is kept in its row (`portal_payments` or `topups`) and the gateway's **original answer and references are stored** (`gateway_logs`, flow, row id, payment id, response).
2. Its status becomes `pending_reconciliation` (a new value of the status column of both tables; added with the entry-point wiring, because it changes the column definition).
3. **No renewal, activation or balance change** happens, and **no claim** is written.
4. An administrator checks the payment and matches it (a reconcile action: part of the wiring, not built yet). Until then the row stays as it is.
5. The same row cannot be booked again by itself: a later gateway answer, the background sweep or a retry does not move a `pending_reconciliation` row to completed; only the administrator's reconcile action can, and that action takes the claim like any other booking.
The test `S5.gateway_bad_trxid` was rewritten to this rule (it is red until the wiring).

### 7.2 The four review corrections
1. **Backfill collisions.** A TrxID booked more than once in the old tables keeps its claim with the **oldest** booking. Nothing is changed or deleted, and nothing is dropped silently: `deploy/scan-trx-backfill.sql` (three read-only SELECTs) lists (a) every collision with table, id and time of each booking, (b) every claim owner, (c) every booked bKash row whose TrxID is empty or not in canonical form. Test `S5.backfill_collisions` proves the owner, that the four tables are untouched, and that every valid booked TrxID is a claim owner or appears in the collision list.
2. **Cost of the backfill and restore.** Idempotent and incremental: per source table the highest id already looked at is stored in `settings` (`trx_backfill_collections`, `_topups`, `_portal_payments`, `_sms_payments`); a run reads rows above it, up to the highest id read at its start. Measured on 400,050 historic rows (isolated database): first run 10.9 s, a run with nothing new 1.7 s, a run with 1,000 new rows 1.05 s (the second figure is the schema file's own cost). An empty registry with marks above zero is rebuilt from scratch. After a restore the registry and its marks come from the same dump, so they match the restored tables; a dump from before the registry has neither and is rebuilt in full. Known limit: a row that was pending when the marks passed it and completes later (by old code) is not claimed by the backfill; new code claims it at completion, and the legacy `trx_used()` second line covers old code in between.
3. **Lock order, all six paths** (analysis below).
4. **Gateway format.** The bKash TrxID format is **not known** from the repository. `[A-Z0-9]{6,32}` after strip and upper-case is the widest rule that covers everything the panel accepts today; it must be checked against real gateway answers before production. Until then the failure mode is safe: a real payment with an unexpected TrxID is held in `pending_reconciliation` for an administrator, never lost and never booked twice. If real TrxIDs turn out to contain other characters or exceed 32, only `core.norm_trx` and the two SQL patterns change.

### 7.3 Lock-order analysis of the six entry points (read from the code at this commit)
Rule for every booking: **customer row, then request key, then claim, then the people rows (seller, collector), then ledgers and RADIUS rows.** Top-ups have no customer: key, claim, then the seller.

| Entry point | Order today | Order needed | Change |
|---|---|---|---|
| Collection (`collect_one`/`post`) | customer lock, request key, **collector row lock**, `collections` insert, `activate_one` (customer again, seller, ledgers) | claim after the `collections` insert, before `activate_one` | add the claim; the collector-row lock stays before it: only this collector's own requests take that row and they all take it first, so no other transaction can hold a claim while waiting for it |
| Reseller recharge by hand (`bkash_payment_add`) | request key (immediate), `topups` insert, seller balance | claim between the insert and the balance update | add the claim |
| SMS (`settle`) | reads the customer **without a lock**, then `_credit_seller` (**seller first**), then `activate_one` (customer lock, then seller again), `sms_payments` update last | `lock_customer` at the top of `settle`, claim, then seller | **re-order**: this path is customer-after-seller today, the opposite of every web route |
| Unmatched SMS booked by an administrator | same function | same | same change |
| Portal checkout return (`settle_portal`) | `portal_payments` pending to completed, `_credit_seller` (**seller first**), `do_renew` (customer) | `lock_customer`, claim, then the row transition, seller, renewal | **re-order** |
| Seller top-up checkout return (`settle_topup`) | `topups` pending to completed, seller balance, ledger | claim, then the transition and the seller | add the claim |

Why no cycle can form with this order: every claim is taken after the customer lock and before any seller or collector lock; no path takes a seller or collector row and then waits for a claim or a customer; top-ups never wait for a customer. Two requests with one TrxID are serialised on the claim row (the second waits for the first's commit, then is refused, or inherits it on rollback; tested in `S5.claim_atomic_concurrent` and `S5.claim_rollback_releases`). Two requests with different TrxIDs on the same customer are serialised on the customer row. Today's SMS and portal paths violate the order (seller before customer), which is an existing risk of the B6 kind independent of S5. `S5.lock_order_all_paths` (all 21 pairs, same and different TrxID, same customer and reseller) must pass after the wiring.

### 7.4 Step 2 as built
* `sql/panel_schema.sql`: table `trx_claims` and the backfill (additive; the four old `uq_trx` keys stay). Upgrade from the audited schema, applied three times: no error.
* `panel/core.py`: `norm_trx`, `TrxRefused`, `claim_trx`.
* `deploy/scan-trx-backfill.sql`: the report.
* Tests: `S5.norm_trx`, `S5.claim_basics`, `S5.claim_database_unique`, `S5.claim_atomic_concurrent`, `S5.claim_rollback_releases`, `S5.backfill_collisions`, `S5.backfill_incremental` pass; the entry-point tests stay red until the wiring.


## 8. Step 3 as built (2026-12-22)

### 8.1 The six entry points: transaction flow
Order everywhere: **customer lock (with the form's request key), then claim, then people (seller / collector), then ledgers.** Every claim and its booking are one transaction: a rollback removes both. The legacy `trx_used()` check stays as the second line (now also inside the gateway booking, after the claim); an SMS row that is not booked (ignored, unmatched, working) no longer blocks.

| Path | Flow now |
|---|---|
| Collector (`collect_one` / `post`) | request key, `lock_customer`, early claim with source_id 0 (before the collector's own row is locked), collector row lock, checks, `collections` insert, claim completed with the receipt id, activation, commit |
| Manual top-up (`bkash_payment_add`) | request key, `topups` insert, claim, seller balance and ledger, commit |
| bKash SMS and admin SMS match (`settle`) | `lock_customer` (was: no lock, seller first), claim, seller credit, activation or balance, sms row update, commit. If activation fails, the rollback is followed by lock and claim again, in the same order |
| Portal checkout (`settle_portal`) | amount check, TrxID check (unusable: hold), `lock_customer`, row lock, claim, legacy check, row to completed, seller credit, renewal, commit (was: seller before customer) |
| Seller top-up checkout (`settle_topup`) | as above without a customer: row lock, claim, legacy check, seller balance, commit |
| Reconcile (Administrator) | see 8.2 |

A refused TrxID: collector, manual and admin SMS show the message and book nothing; SMS from the phone is marked ignored (duplicate); a gateway payment whose TrxID is already booked is closed `failed` for a hand check, as before.

### 8.2 pending_reconciliation and the reconcile route
* `settle_portal` / `settle_topup`: when bKash says Completed with the right amount but `trxID` is missing or fails `core.norm_trx`, the row becomes `pending_reconciliation`: bKash's answer (secrets removed) is stored on the row (`gateway_response`) and in `gateway_logs`, the message says why, an audit line is written. No renewal, no balance change, no claim. The sweep and the callback do not touch it again (`check()` and `mark()` act on `pending` only), and a later answer with a good TrxID does not book it.
* `POST /settings/gateway/reconcile/<portal|topup>/<id>` (Administrator only: `admin_enters_payments`, request key, `money_retry`). The Administrator types the TrxID from bKash. `bkash.reconcile` first checks the stored answer against the row (same payment ID, Completed, amount + fee), then books through the normal booking code (`from_status = pending_reconciliation`) with the claim. Any failure rolls back and the row stays exactly as it was; a booked row cannot be booked again; two held payments reconciled with one TrxID book only one. Who reconciled it and when is stored (`reconciled_by`, `reconciled_at`) and audited. The page: Settings, Gateway, bKash, "Waiting for bKash / Needs reconciliation".
* It does not ask bKash again (no network call in the route): the check is against the answer bKash gave at the time, which is stored. An Administrator who wants more can look the payment up in the bKash merchant panel before typing the TrxID.
* Payment history and report viewing is unchanged; the new status appears there as text (`pending_reconciliation`).
* Schema: status value `pending_reconciliation` appended to both ENUMs; columns `gateway_response`, `reconciled_by`, `reconciled_at` on `topups` and `portal_payments` (additive, idempotent).

### 8.3 Backfill gap and the release order (corrected 2026-12-23 after review)
A payment that was pending when the backfill passed it and was booked later by old code has no claim, and the watermark never looks back.

**Legacy look in every path.** `core.claim_trx` itself now runs `trx_used()` after the claim is held (skipping only the caller's own table, which has its own UNIQUE KEY), so all six paths have it, inside the booking transaction and after the claim in the lock order. Before this correction only the collector, the manual top-up and the two SMS paths looked (before their claim, outside the lock), and the gateway paths had it through a private helper. The early looks stay for a clear message.

| Path | Early look before the claim | Look inside `claim_trx` (after the claim, same transaction) |
|---|---|---|
| Collector | `collect_one` | yes (when the receipt id completes the claim) |
| Manual top-up | `bkash_payment_add` | yes |
| bKash SMS | `ingest` | yes (`settle` -> `_begin` -> `claim_trx`) |
| Administrator unmatched-SMS match | `bksms_apply` | yes (same `settle`) |
| Portal checkout | none | yes (`_book_portal`) |
| Seller top-up checkout | none | yes (`_book_topup`) |
| Reconcile (Administrator) | none | yes (same two functions) |

The manual top-up now claims BEFORE it inserts its row (it used to insert first): the top-up checkout claims and then writes the same table's TrxID key, so the old order could deadlock (found by `S5.lock_order_all_paths`, which failed once in four runs).

**Release sequence** (only the update that has not yet completed the registry: the settings key `trx_registry_final` is missing; a restore of an older dump has no key, a failed attempt leaves none, so the update tries again). The earlier "wait 12 seconds" was removed: it proved nothing. The mechanism that the old gunicorn reload gave (HUP, old workers finish for up to 120 s) does not stop old code writing, and `isp-panel-gsm` (SMS modem) and the `isp-panel-maint` timer (settles bKash payments) are separate writers. Now `deploy/trx-registry-final.sh` (called by update.sh after the code swap, instead of `reload_panel`):
1. Stop `isp-panel-maint.timer`, `isp-panel-maint.service`, then `isp-panel`, `-gsm`, `-sender`, `-noc` (`systemctl stop` blocks until each has stopped; gunicorn drains its requests, systemd kills what is left at its stop timeout; MariaDB rolls back the open transaction of a killed request).
2. Prove it, for up to 150 s: no unit active, no process matching gunicorn / gsmd / maintenance / sender / noc, and no non-sleeping connection of the panel's database user. Otherwise stop with code 12 (nothing scanned).
3. Delete the `trx_backfill_*` marks, apply `panel_schema.sql` (a full scan; existing claims stay), run `deploy/verify-trx-claims.sql`: any row (a booked TrxID without a claim) stops with code 16. Only then write `trx_registry_final`.
4. Only after success start the new code (`trx_start_all`) and run the health check as before. On any failure the previous code is put back and started, and the update stops with the code. Nothing is lost: the scan only adds claims, the old code ignores them.
Cost: the panel is down for the stop (up to about 2 minutes) plus the scan (about 11 s per 400,000 bookings). bKash callbacks in that time fail and are found by the sweep (3 days); SMS received while the modem service is down stay on the SIM or in the modem. RADIUS, PPPoE, MariaDB and Caddy are not touched.
Operational requirement: run it in a quiet period, and read the code of a failed stop. Not run here: `update.sh` itself (only `bash -n`) and anything on a real server; the sequence (`trx_registry_finalize`) was executed against a disposable database with stand-ins for `systemctl` and `pgrep` by `tests/test_update_trx_final.sh` (a late booking during the stop gets its claim; a live process or a busy panel connection stops it before any scan; a failed gate, an unreadable gate and a failed schema pass stop it without the done-mark). The real `systemctl stop` timing, real gunicorn draining and the `update.sh` failure branch (swap back, start old code) are not covered by an execution test.

### 8.4 Decisions kept
* Void: a TrxID is never released automatically; the present rule stands until C6/S6.
* Gateway TrxID format: `[A-Z0-9]{6,32}` is still an assumption and is **not production-verified**. A real TrxID outside it is held for an Administrator, never lost, never booked twice.
* Not started: E5 POS code, S5b.
