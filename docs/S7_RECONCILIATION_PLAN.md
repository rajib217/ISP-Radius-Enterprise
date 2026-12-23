# S7: reconciliation job and database constraints (plan only)

Status: **decisions taken (2026-12-23) and parts 1-4 and 6 built; see section 6.** Written 2026-12-23 after S6. Findings: **N-04** (no foreign keys, no CHECK constraints, money tables are mutable rows), **N-05** (balances are cached numbers; nothing checks them against the ledgers; no period close), **U-05** (audit trail of deletions is weak and audit rows are purged after 365 days). Facts below were read from the code at commit `84bf2d9`.

## 1. What is true today

* `sql/panel_schema.sql` has **0 foreign keys and 0 CHECK constraints**. Balances are plain `DECIMAL` columns: `subscribers.balance` (10,2) and `panel_admins.balance` (12,2); each has a ledger (`sub_ledger`, `user_ledger`) whose rows carry `balance_after`.
* 24 statements in `panel/` change a balance directly (`balance = balance + ...`); every one is meant to write a ledger line beside it, but nothing checks that. The seller correction route (`mod_accounting`, `voidlib.void_topup`) writes `balance = <new>` with its own ledger line.
* Since S3 to S6 the booking paths lock rows and write void records; none of it is checked afterwards. `deploy/verify-trx-claims.sql` is the only integrity gate that exists (TrxID claims).
* `maintenance.py:760` deletes `audit_log` rows older than **365 days**; the policy default D23 asks for **5 years**. Deletions of money rows no longer exist (S6): a void is a record, so the "weak deletion trail" is already better; the retention is not.

## 2. Design

### 2.1 Reconciliation (N-05): report, never fix
A read-only job `panel/reconcile.py` (run by the maintenance timer once a day, and by an Administrator button) writes a run record and its findings; it changes no money row. Checks:
1. **Customer balance:** `subscribers.balance` equals the `balance_after` of the customer's newest `sub_ledger` line (and a customer with no lines has 0). Mismatch: finding with both numbers.
2. **Seller balance:** the same for `panel_admins.balance` and `user_ledger`.
3. **Ledger chain:** inside one customer's or seller's ledger, each line's `balance_after` equals the previous line's plus its amount (finds a line written without the balance, or a balance edited by hand).
4. **Void integrity:** every `payments.voided_at` row has a `payment_voids` record and lines; every void record's source row is marked; no payment is both live and listed in a void.
5. **Links:** every `collections` row with `links_exact = 1` has its payments and ledger lines by id; every paid charge has a live payment; every completed gateway or SMS booking has a claim; `deploy/verify-trx-claims.sql` returns nothing.
6. **Open items:** gateway payments waiting in `pending_reconciliation`, voids with `refund_due > 0`, pending payments older than the sweep window, claims with `source_id = 0`.
7. **Sums per day and per month** (payments, collections, recharges, voids) stored in the run, so two runs can be compared (this is the "snapshot" a period close would use).
Tables `reconcile_runs` (when, who, counts) and `reconcile_findings` (run, check, row, expected, found), append-only. A finding stays "open" until a later run no longer finds it. A dashboard alert and a page (Accounting > Reconcile, Administrator) list them.

### 2.2 Constraints (N-04)
Adding a constraint to a table with history fails when one old row breaks it, and an update must never fail. So:
* **Scan first:** a read-only `deploy/scan-integrity.sql` lists every row that would break a proposed constraint (orphans, negative or zero amounts, impossible dates, balances that do not match).
* **Guarded migration:** each constraint is added by a migration step that runs only when its scan is empty; otherwise the step is skipped and `update.sh` prints which constraint is waiting for which rows (it never stops the update). A constraint is therefore live exactly where the data is clean.
* **Proposed set (to be confirmed by the scan on real data):** CHECK `amount > 0` on `collections`, `topups`, `portal_payments`, `sms_payments`; CHECK `amount >= 0` on `payments`; CHECK `days_added >= 0`; foreign keys from `void_lines.void_id`, `payment_credits.payment_id`, `sub_ledger.subscriber_id`, `user_ledger.user_id`, `trx_claims` (none: its source is polymorphic), `payments.subscriber_id` (only if no orphan exists: customers can be deleted today).
* **Append-only at the database (optional, see D-S7-2):** triggers that refuse `UPDATE` and `DELETE` on `payment_voids` and `void_lines` (new tables, no history, no risk) and `DELETE` on `payments` and `collections`.

### 2.3 Audit retention (U-05)
`maintenance.py` keeps `audit_log` for 1825 days (5 years, policy D23) instead of 365; `olt_events` keeps its own 365. A restore keeps what the dump holds. No archive file now.

### 2.4 Period close (N-05, "no period close")
A month can be closed by the Administrator: the reconcile run for it must be clean (or its findings acknowledged with a reason), the month's totals are stored, and from then on a void or correction dated inside it is refused unless the month is reopened with a reason. This changes how the office can correct old months, so it is a business rule: **D-S7-1**.

## 3. Decisions I need
* **D-S7-1 (period close):** (a) not now: reconciliation reports only (recommended first step); (b) month close with the refusal rule above.
* **D-S7-2 (database enforcement):** (a) guarded CHECK and foreign keys only; (b) (a) plus append-only triggers on the two void tables only; (c) (b) plus a `DELETE` trigger on `payments` and `collections`. Recommended: (b); (c) later, after a trial on real data, because a trigger can block a restore, an import or a support clean-up.
* **D-S7-3 (audit retention):** 5 years as in D23 (recommended), or another number of years.
* **D-S7-4 (a mismatch):** report only, never change a balance by itself (recommended).

## 4. Parts (each its own approval; tests first)
1. **Read-only:** `deploy/scan-integrity.sql` and a first reconcile query set, run on generated data (real data needed from you for a true answer).
2. **Reconcile job:** tables, `panel/reconcile.py`, the daily run, the page and the dashboard alert; tests that plant each kind of mismatch and see it reported once, and the job changing nothing.
3. **Guarded constraints:** the migration steps and the `update.sh` message; tests on a database with and without violating rows.
4. **Retention and triggers** per D-S7-2 and D-S7-3.
5. **Period close** only if D-S7-1 is (b).
6. Full regression, browser check of the Reconcile page, report.

## 5. Risks and limits
* On real data the first run will probably report old mismatches (data from before ledgers or hand-edited balances): that is the point, and the list may be long; nothing is changed by it.
* A foreign key on `payments.subscriber_id` would stop deleting a customer who has payments; the plan keeps that one out unless you want customers to become undeletable once they have money history.
* Triggers are the strongest and the riskiest part (restore, import, support work); hence the split in D-S7-2.
* No real data was used; production not accessed.

## 6. Decisions and as built (2026-12-23)
D-S7-1 not now (no period close); D-S7-2 guarded constraints plus append-only triggers on the two void tables; D-S7-3 five years; D-S7-4 report only. Built: part 1 `deploy/scan-integrity.sql`; part 2 `panel/reconcile.py`, tables, page, daily call; part 3 `deploy/guarded-constraints.sh` (called by update.sh and install.sh); part 4 triggers and `maintenance.purge_audit`; part 6 regression and browser check. Part 5 (period close) not built. Seven constraints, not the longer list of 2.2: the foreign keys to customers and ledgers were left out because customers can be deleted. See master report R18.
