# Accounting and collection: audit and remediation plan

> **NOTICE (2026-12-22): owner-decision requirements in this document are SUPERSEDED and no longer active.** The owner removed the Owner Decision process (questions D1-D27, N-D1 to N-D5, the worksheet, per-step sign-off, appointed named people and deputies, second-person approval of ordinary voids). The current policy is `docs/REMEDIATION_POLICY.md`. This document is kept unchanged below as **historical evidence**: its findings, designs, tests and risk analyses remain valid; only the approval and appointment gates (sections 13, 15, 16.6, 17 and the "Blocks"/"Approval of the step" columns) are withdrawn.


**Revision 4: Restore, Idempotency, Approval and Void Linkage Corrections**

With **correction 4.1**: closing payments safely, the evidence copy, hash fields, duties, and pass and fail criteria.
With **correction 4.2: Final Documentation Corrections** (section 16). Where it differs from older text, it counts.
With **correction 4.3: Owner Decision Register Clarification** (section 17). **No owner decision and no approval has been received.**

(Revision 3 was: Lock Order, Concurrency, Migration and Reversal Design Corrections)

Status: **draft, awaiting review. Not approved for implementation** (section 15). Nothing in this plan has been built. This file is
the only change made.

### How to read this document

| Label | Meaning |
|---|---|
| **Confirmed** | Read in the repository's code or schema, at the file and line given |
| **Tested** | Run on an isolated local database on 2026-12-20, for revision 1 or 2. None of these runs was repeated for revisions 3 and 4 |
| **Modelled** | Checked with a small program that tries every order of row locks in memory. It uses no database and no panel code |
| **Inferred** | A possible risk concluded from the code. **Not an incident.** Nothing here says it has happened in production |
| **Proposed** | A design for later. It does not exist |
| **Unknown** | Needs more information or an answer from the owner |

**Production was not checked**: no server, database or setting. All line numbers are for commit `d14f67c`. Paths without a folder are
in `panel/`.

---

## 1. Revision history

| Rev. | Date | What changed |
|---|---|---|
| 1 | 2026-12-20 | First audit and plan |
| 2 | 2026-12-20 | First owner review. Locking, TrxID reuse, void design, preflight SQL |
| 3 | 2026-12-20 | Second owner review. One lock order everywhere, cutover window, seven concurrency tests, void by payment type, eleven new findings. The evidence of revisions 1 and 2 is in the appendices |
| 4 | 2026-12-20 | Third owner review. A restore rule for every table, complete request keys, no replacement for a second person, void references in their own columns. Four new findings (E19-E22) |
| 4.1 | 2026-12-20 | Fourth review. Small correction of five points, listed in section 3. One new finding (E23) |
| 4.2 | 2026-12-20 | Fifth review. Restore sequence with stopped services, encryption policy, key specification, proof for the restore, decision register, consistency review (section 16). Three new findings (E24-E26) |
| 4.3 | 2026-12-20 | Decision register made clear: required against received, evidence, worksheet, gates (section 17). No change of design |

**Corrections made in revision 2** (kept for the record)

1. **Lock order.** Revision 1 locked collectors and sellers at two different steps and said they can never be the same row.
   That was wrong: a person's role can be changed.
2. **Reading after a lock.** Ordinary reads after a locking read are current only when **all** locks are taken before the first
   ordinary read.
3. **Void design.** Copy-and-delete was withdrawn. The original payment stays in place.
4. **Ignored SMS.** The text and the table definition contradicted each other.
5. **"Needs review"** became its own table instead of a new status value.
6. **Preflight SQL.** Rewritten (Appendix G).
7. **Backup.** The backup `update.sh` takes leaves out some tables, and a failed dump can pass its check (E7).
8. **B3 evidence.** The first run ended in a deadlock, and the second passed the limit. Both are recorded.

---

## 2. Executive summary

| Finding | Status | Worst result |
|---|---|---|
| A. One bKash TrxID booked twice | Confirmed, Tested | The same TrxID credits two accounts, even with no race |
| B. Two collections at once | Confirmed, Tested | Customer renewed twice; one charge paid twice and the second money disappears |
| C. Payment deletion | Confirmed, Tested | A receipt is voided as "everything undone" while the customer keeps the renewal |

**What the owner needs to know**

1. **The lock order in revision 2 was wrong, not just badly worded.** Loading the registry locked the claim first and the payment
   second; booking did the opposite. The model finds a deadlock between the two. There is now one order for everything: the
   **payment's own row first, then the TrxID claim** (section 4).
2. **The TrxID registry cannot go live with an ordinary deploy.** While old code is still running it ignores the registry, and
   portal and top-up payments can be booked twice. A **short maintenance window is required** for that one release (6.3). Today's `update.sh`
   cannot do that, so it needs a small change first.
3. **Locking and retry can go live normally.** They need no schema change. Request keys need one new table and are a release of their own (1c).
4. **Void:** the original payment always stays, and every ledger line a void touches is named in its own column (9.4). Payments made before release 3 have no exact links.
5. **Six of 14 bKash entry points still ask for no TrxID.** No registry can protect them until they do (question 6).
6. **Restoring a backup is a money risk today, before any of this is built.** Payments go on while it runs, everything after the backup disappears, and receipt numbers can be given out twice (E19-E21). The restore tool therefore comes **before** the first new money table (11.3, 16.2).
7. **A Telegram message is not an approval.** If there is no second person, risky voids stay closed until the owner decides (9.5).

### Status of every finding

| # | Finding | Status |
|---|---|---|
| A1, A1b, A2, A3 | TrxID booked twice; failed lookup counts as "not found" | Confirmed, Tested |
| A4 | A TrxID in an ignored SMS is refused although no money was booked | Confirmed, Tested |
| B1, B2, B3, B6 | Double collection, double charge, daily limit, deadlock | Confirmed, Tested |
| C1-C6 | Deletion and void leave wrong records | Confirmed, Tested |
| E1 | The same cash handed over twice | Confirmed, Tested |
| E2 | A recharge correction applied twice | Confirmed, Tested |
| E3 | Reverting a bKash renewal loses the customer's money | Confirmed, Tested |
| E4 | Renew from balance writes back an old balance | Confirmed in code; loss Inferred |
| E5 | A POS approval code can be used twice | Confirmed in code |
| E6 | A hidden deadlock can save half a booking | Confirmed in code; effect Inferred |
| E7 | A failed dump can pass as a good backup | Partially confirmed: the shell logic was run with a fake dump |
| **E8** | Mass renewal from the customer list is one large transaction | Confirmed in code; deadlock Modelled |
| **E9** | A power cut can lose the last second of saved payments | Confirmed as an installer setting; effect Inferred |
| **E10** | A portal payment for a deleted customer can never be booked | Confirmed in code |
| **E11** | Maintenance can put a customer who just paid back into "expired" | Inferred |
| **E12** | Restoring an older backup keeps newer tables | Confirmed in code; effect on the registry Inferred |
| **E13** | Renew, Activation, Add Balance and Payments have no double-submit protection on the server | Confirmed in code |
| **E14** | bKash SMS money added to the wrong customer's balance cannot be reversed | Confirmed in code |
| **E15** | A person with a balance can be deleted, and then their renewals cannot be reverted | Confirmed in code |
| **E16** | The TrxID in bKash's own answer is not cleaned or checked | Confirmed in code |
| **E17** | Old maintenance code keeps running during an update | Confirmed in code |
| **E18** | A bKash payment the panel cannot confirm within 3 days is never checked again | Confirmed in code |
| **E19** | Payments go on while a restore runs | Confirmed in code; loss Inferred |
| **E20** | Only the newest 3 safety copies are kept | Confirmed in code |
| **E21** | Payment and receipt numbers can be used again after a restore | Partially confirmed; the counter is Inferred |
| **E22** | Ledger lines do not name their payment, and Revert deletes the profit records | Confirmed in code |
| **E23** | Backup files are not encrypted, and have no checksum | Confirmed in code |
| **E24** | A restore brings back old waiting messages and disconnects | Inferred |
| **E25** | A bKash payment that was pending in the backup can be booked twice after a restore | Inferred |
| **E26** | Customers and routers added after the backup disappear, and firewall rules with them | Inferred |

E8-E18 were new in revision 3, E19-E22 in revision 4, E23 in correction 4.1, and E24-E26 in correction 4.2. All are described in Appendix C.

### The seven points rechecked in revision 3

| Point | Status | Basis |
|---|---|---|
| Cash deposit (E1) | **Confirmed by isolated test** | `collect_deposit()`, `mod_collect.py:573-574`: locks the collector, then `cash_in_hand()` reads the old snapshot. Fix: tested only as a temporary change in memory |
| Recharge correction (E2) | **Confirmed by isolated test** | `cashflow_topup_correct()`, `mod_accounting.py:370-373`: same mistake. Fix: not tested |
| bKash renewal revert (E3) | **Confirmed by isolated test** | `undo_renewal()`, `mod_extras.py:158-213`: refunds the cost, but not the credit from `mod_bksms.py:175` or `bkash.py:320` |
| SMS `ignored` state (A4) | **Confirmed by isolated test** for the refusal. Two meanings of the word: **confirmed from code** | `trx_used()`, `mod_bkash_report.py:197-211`; `mod_bksms.py:315`, `512` |
| Backup validation (E7) | **Partially confirmed** | `update.sh:115-122`. Never tried with a real failing dump |
| Backup restore testing | **Unverified** | The suite replaces the dump with a fake one (`tests/test_pages.py:5617-5629`) and never calls `load_dump()` |
| `payments_live` view | **Recommendation**, compatibility partially confirmed from code | Section 11.5. The view was never created |

---

## 3. What changed

### Correction 4.3 (documentation only)

Only the owner decisions were made clearer. See **section 17**.

### Correction 4.2 (documentation only)

Fifth review. The details are in **section 16**. Where section 16 and an older text differ, section 16 counts. The older text was corrected where it was wrong, and the
replaced steps are in Appendix K.

### Correction 4.1 (documentation only)

Fourth review: the design of revision 4 stays. Five points are made exact.

| # | Revision 4 said | Correction 4.1 |
|---|---|---|
| 1 | A marker file closes payments during a restore | **Not safe alone.** A request that looked just before the file changed can still commit. A lock and a closed-by-default rule are added (11.4.1) |
| 2 | The evidence copy is "a file outside the database" | Encryption, checks, access, off-site copy, loss and keeping time (11.4.2) |
| 3 | The hash covers "the money fields" | The exact fields of every form, one way to write them, and a test that finds a forgotten field (5.5.1) |
| 4 | A second person approves | Named duties. The permission alone is not enough: the owner must appoint the person (9.5.1) |
| 5 | Tests H, I and J with expected results | What counts as pass and as fail, and what one failure stops (section 7) |

Also found: backup files are not encrypted, including the copy on Google Drive (E23), and a customer's unfinished bKash payment was missing from the list of lost
bookings (11.4).

### From revision 3 to revision 4

| # | Revision 3 said | Revision 4 | Why |
|---|---|---|---|
| 1 | After a restore, "empty" the new tables that are not in the backup | **Nothing is emptied.** Each table has its own rule (11.3) | Emptying would have destroyed the evidence the same document promised to keep |
| 2 | The risk is only tables that are **missing** from the backup | Tables that **are** in the backup lose their newer rows too, and that is the more common case | `load_dump()` replaces every table in the file |
| 3 | Not mentioned | After a restore, numbers are used again: a new payment or receipt can get the number of a lost one (E21) | Kept evidence would then point at the wrong payment |
| 4 | Not mentioned | The panel keeps taking money **while** a restore runs (E19) | Nothing stops it |
| 5 | The safety copy protects the old data | Only the newest 3 are kept (E20) | `prune_local()`, `backuplib.py:265` |
| 6 | `op_requests`: a unique key is enough | Who, what, which amounts, which result, and how long are all checked (5.5) | A unique key alone answers none of the five review questions |
| 7 | Request keys are part of release 1b, which "needs no schema change" | Own release, 1c | `op_requests` is a new table. The two statements contradicted each other |
| 8 | Key in the same transaction as the money, **and** mass actions commit after each customer | One key row per customer of a mass action | With one key for the whole batch, both rules cannot hold |
| 9 | One administrator: "use a 24-hour wait and a Telegram message instead" | Withdrawn. **A message is not an approval.** Without a second person, the risky voids stay closed until the owner decides (9.5) | Review |
| 10 | `payment_voids.detail`, a text with ledger numbers and expiry | Own columns, and one row per ledger line in `payment_void_lines` (9.4) | Text cannot be checked by a query |
| 11 | The void can name the ledger lines it reverses | Not for existing payments. Today's ledger lines do not name their payment (E22), so links are added for new ones | `activate_one()` and `undo_renewal()` write note text only |
| 12 | Four `DELETE`s to remove | Five. Revert also deletes `payment_credits` | `mod_extras.py:200` |
| 13 | `trx_reviews` and `void_requests` had no place in the lock order | Step 2, after the claim | An approval locks both the request and the payment |

### From revision 2 to revision 3

| # | Revision 2 said | Revision 3 | Why |
|---|---|---|---|
| 1 | Load: "insert the claim, then lock the source row. The order is the same as in 6.1" | Source row first, then claim, everywhere | It was **not** the same order. Modelled: deadlock with portal, SMS and top-up booking |
| 2 | A new collection was inserted in step 4, after the claim | A collection is a source row like the others, locked or inserted first | Otherwise the load of old collections takes the opposite order |
| 3 | `update.sh` overlap: "up to 120 seconds" | Only true for web requests. A maintenance run on old code has **no** time limit (E17) | `update.sh:199` does not stop it, and it also books bKash money |
| 4 | Stopping the panel for the registry was optional, recommended "no" | **Required.** Question 13 changed | Old code does not read the registry. The gap cannot be closed any other simple way |
| 5 | "Stop the panel for about a minute" | Not measured. And `update.sh` cannot run with the panel stopped | It reloads the service, and a stopped service cannot be reloaded |
| 6 | Claim is a plain `INSERT` | `INSERT ... ON DUPLICATE KEY UPDATE`, never a locking read of a claim that may not exist | Three or more requests with one TrxID can deadlock with a plain insert (4.4) |
| 7 | Mass actions commit after each customer | Not all of them. The list's Renew does not (E8) | `app.py:1395-1415` |
| 8 | After a lost connection, look up the form token or TrxID | Most forms have neither. A request key is added | E13 |
| 9 | Wait 5 seconds per lock | Also a limit for the **whole** request | Each lock can wait 5 seconds, so several add up |
| 10 | Fix E6 in step 1b | In step 1a | Old and new lock order side by side makes deadlocks more likely for a short time |
| 11 | "The oldest booking holds the claim", with no method | The load reads all four tables together, sorted by date | Loading table by table would let the first **table** win |
| 12 | Void: staff within 48 hours, administrators later | Adds a second person's approval for risky cases | Requested |
| 13 | Void rules for 6 payment types | 17 types, checked one by one | Section 9 |

Still right from revision 2 and unchanged: the design with a void record, the three registry tables, the 14 preflight queries, rollback of
code only, and the reading rules after a lock.

---

## 4. Canonical lock order

### 4.1 The order

**Every transaction that moves money takes its locks in this order. It may skip steps, but never go back.** [Proposed]

| Step | Rows | Rule |
|---|---|---|
| 0 | `op_requests`: the request key (5.5) | Inserted first |
| 1 | **Source row(s):** `portal_payments`, `topups`, `sms_payments`, `collections`, `collection_deposits` | In that table order, then by id. A new collection or recharge is **inserted** here |
| 2 | `trx_claims`, then `trx_reviews`, then `void_requests` | At most one row of each, in this order |
| 3 | `subscribers` | One customer per transaction |
| 4 | That customer's `sub_charges`, `payments`, `sub_ledger` | Only while holding step 3 |
| 5 | `panel_admins`: collector, reseller, everyone above who is paid | All at once, by id |
| 6 | New rows: ledgers, payment, void record, events, audit, messages | Inserts only |
| 7 | RADIUS rows: `radcheck`, `radusergroup`, `coa_queue`, `radreply` | Last |

**Outside this table:** `money.lock` (11.4.1) is taken before any of these, when the connection is opened. `approval_policies` and `approver_assignments` are only added to, so an approval reads them
after its locks, without locking them.

**Why the source row comes before the claim**

- When bKash reports a payment twice, the second report must find out that **this payment** is already done. Only its own row can say
  that. With the claim first, it would look like a stranger using the same TrxID.
- Reverting, voiding and loading old data all start from an existing row, and learn the TrxID from it.
- Today's portal, top-up and void code already begins with its source row (`bkash.py:277`, `339`; `mod_collect.py:715`).

**Reviews and requests.** Someone who settles a review or approves a void first reads, without a lock, which payment it is about. Then they lock the payment, the claim, and only then the review or request, and check that it is still open.

**Why step 4 is safe.** Those rows are changed only by someone who already holds the customer's row. So their order among themselves,
and before or after step 5, does not matter. The model confirms both cases. It also shows what happens if one writer skips the customer
row: deadlocks return. `payment_delete()`, `charge_paid()`, `charge_delete()` and `charges_bulk()` skip it today.

### 4.2 What the code does today [Confirmed]

| Workflow | Function | First locks, in order | Against 4.1 |
|---|---|---|---|
| Collection | `post()` `mod_collect.py:422` | `INSERT INTO collections` 429; `UPDATE panel_admins` `mod_subs.py:216`, 245; customer `mod_subs.py:530` or `SELECT ... FOR UPDATE` 143 | 5 before 3 |
| Portal | `settle_portal()` `bkash.py:269` | `UPDATE portal_payments ... AND status = 'pending'` 277; `UPDATE panel_admins` 320; customer | 5 before 3 |
| bKash SMS | `settle()` `mod_bksms.py:199` | `UPDATE panel_admins` 175; customer; **`UPDATE sms_payments` last**, 231 | 5 before 3, 1 last |
| Top-up | `settle_topup()` `bkash.py:332` | `UPDATE topups` 339; `UPDATE panel_admins` 353 | Right |
| Recharge by hand | `bkash_payment_add()` `mod_bkash_report.py:215` | `INSERT INTO topups` 245; `UPDATE panel_admins` 255 | Right |
| Renew, Activation | `subscriber_renew()` `app.py:1143`, `activate_one()` `mod_subs.py:491` | `panel_admins`, then customer | 5 before 3 |
| Auto renew | `subscriber_automation()` `maintenance.py:258`, 299-310 | Customer `FOR UPDATE`, then `panel_admins` | Right, but not by id |
| Renew from the list | `app.py:1395-1415` | `panel_admins`, customer, next customer, ... one commit | 5 before 3, many customers |
| Revert | `undo_renewal()` `mod_extras.py:164`, 167, 184, 194 | Payment, customer, `panel_admins` | 4 before 3 |
| Void a receipt | `collection_void()`, `_undo()` `mod_collect.py:715`, 743, 753, 765 | Collection, customer, charge, payment, `panel_admins` | Right, but not by id |
| Reverse a top-up | `subscriber_ledger_reverse()` `mod_subview.py:321`, 328, 347 | `sub_ledger`, customer, `panel_admins` | 4 before 3 |
| Cash deposit, recharge correction | `mod_collect.py:573`, `mod_accounting.py:370` | `panel_admins` | Right |
| Transfer between sellers | `user_transfer()` `mod_people.py:208`, `admin_balance()` 974 | Giver, then receiver | Not by id |

### 4.3 What the model found [Modelled]

The program takes each workflow as a list of row locks and tries **every** possible order of events for two and three workflows at once.

| Rules | Workflows | Combinations | With a deadlock |
|---|---|---|---|
| Code today | 10 | 275 | 136 |
| **Revision 2 as written** | 13 | 546 | **42**. The pairs are loading against portal, SMS and top-up booking |
| **Revision 3** | 18 | 1,311 | **0** |
| Revision 3 with step 4 after step 5 | 20 | 1,750 | **0** |
| **Revision 4**, with request keys, reviews and approvals | 27 | 4,032 | **0** |
| **Correction 4.2**, with deposits: confirm, void, transfer | 31 | 5,952 | **0** |
| One writer that skips the customer row | 22 | 253 pairs | 9 |
| Old and new code together | 15 | 120 pairs | 39 |

**What this does not prove.** The model knows only rows locked for writing. It does not know about gaps between rows, the waiting
rules of MariaDB, or mistakes in the future code. The number for today's code is a count of possible combinations, not how often it
happens. The tests in section 7 are still needed.

### 4.4 Preventing deadlocks: rules besides the order [Proposed]

1. **Lock only by primary key.** A locking read over a range also locks the gaps between rows at this isolation level.
2. **Never use `SELECT ... FOR UPDATE` on a claim that may not exist.** Two requests can both lock the empty gap and then block each
   other. Always insert first.
3. **Claim with `INSERT ... ON DUPLICATE KEY UPDATE`.** According to the InnoDB documentation, a plain `INSERT` that meets a duplicate takes
   a *shared* lock. If three requests use one TrxID and the first rolls back, the other two can block each other. The `ON DUPLICATE KEY`
   form takes a write lock straight away. *(Documented behaviour, not tested here. Test E checks it.)*
4. **After a refused claim, roll back at once.** Write nothing more in that transaction.
5. **One customer per transaction.** Mass actions commit after each one, and in order of customer id.
6. **Maintenance commits in small groups.** `apply_plan_states()` can rewrite RADIUS rows for up to 2,000 customers in one transaction
   (`maintenance.py:440-463`), and the MAC step for up to 500 (`233-245`). Payments may have to wait for them.

**What is left:** gaps between RADIUS rows. Saving a customer deletes and inserts rows by username (`radius.py:157-225`), so two
different customers can still collide. One test run in revision 1 showed this when the customers had no RADIUS rows. **Retry handles it**;
the order cannot.

---

## 5. Runtime transaction design

Flask, raw SQL and the migration system stay as they are. No new dependency. Everything in this section is **Proposed** unless marked.

### 5.1 The four steps of every money transaction

A helper in `core.py`:

1. **Look up, without locking,** which rows are needed: source row, customer, owner, sellers above.
2. **Roll back.** This ends the request's old snapshot.
3. **Take all locks** in the order of 4.1.
4. **Check that the owner and parents are still the same** as in step 1. If not, start again. Then do the ordinary reads, calculate, and write.

**Is the rollback safe?** Yes, provided nothing has been written yet. [Confirmed by reading]

| Code | Writes? | Effect of the rollback |
|---|---|---|
| `gate()` (`app.py:321-374`) | Only reads, except the next row | Nothing to lose |
| `upgrade_role_funcs()` (`core.py:531-560`) | Yes, once per process | Nothing. It commits itself at line 559 |
| `bkash._log()` (`bkash.py:69-83`) | Yes | Nothing. It uses its own connection |
| `bkash.token()` (`bkash.py:178-180`) | Yes | Nothing. It commits itself |
| `sms_in` and the customer portal | `gate()` returns early | Each route does its own writes |
| Sign-in data and on-screen messages | Stored in the cookie | Not touched by the database |

**Keeping it safe later:** the cursor remembers whether a writing statement has run since the last commit or rollback. If so, the helper
stops with an error instead of rolling back, and a test checks this. Only the inserts of steps 0 to 2 are allowed inside the helper.

**How reads behave after the locks**

- A locking read returns the latest committed row and does **not** start the snapshot.
- The first **ordinary** read starts it, and shows everything committed up to then.
- If the request then waits for another lock, that snapshot is old again. This is why all locks come first.
- `B1`, `B2` and `E1` were tried this way with one lock each. [Tested] Several locks together have not been tried.
- MariaDB 11.6 and later may raise an error instead of returning an old row (`innodb_snapshot_isolation`). It is off on the test
  server (10.11). Production is Unknown.

Not recommended: changing the whole panel to READ COMMITTED. It would fix old reads but not the missing locks, and would affect every page.

### 5.2 Each workflow, step by step

```text
COLLECTION (bKash)                 PORTAL / TOP-UP                     bKash SMS
0  insert request key              -  ask bKash (no transaction)       -  save the SMS, commit (as today)
1  insert collections row (*)      1  lock portal_payments / topups    1  lock sms_payments
2  claim the TrxID                    not 'pending'? stop, all done       not 'working'? stop
3  lock customer                   2  claim the TrxID                  2  claim the TrxID
5  lock people by id               3  lock customer                    3  lock customer
   read due, limit, repeat again   5  lock people by id                5  lock people by id
   refuse or write (4, 6, 7)          write (4, 6, 7)                     renew, or add to balance (4, 6, 7)
   COMMIT                             mark completed, COMMIT              mark renewed / balance, COMMIT

VOID A RECEIPT                     REVERT A bKash RENEWAL              LOAD ONE OLD ROW
1  lock sms row (if linked),       1  lock sms or portal row           1  lock the source row
   then collections                2  lock claim (stays booked)           not booked any more? skip
2  lock claim                      3  lock customer                    2  claim the TrxID
3  lock customer                   4  lock payment                        held by another row? write a review case
4  lock payments, charges          5  lock people by id                   COMMIT (no customer, no balance touched)
5  lock people by id                  write void record, COMMIT
   write void record, release
   claim, COMMIT
(*) If the TrxID waits in an unmatched SMS (question 2), lock that SMS row before inserting the collection.
```

Auto renew, Renew, Activation and charges start at step 3. Deposits, corrections and transfers start at step 5.

**Code to change:** `collect_one()`, `post()`, `activate_one()`, `subscriber_renew()`, the list's Renew (`app.py:1395`), `settle()`,
`settle_portal()`, `settle_topup()`, `bkash_payment_add()`, `undo_renewal()`, `collection_void()`, `subscriber_balance()`,
`subscriber_ledger_reverse()`, Mass Payment, `charge_paid()`, `charge_delete()`, `charges_bulk()`, `payment_delete()`, `user_transfer()`,
`admin_balance()`, auto renew (sellers by id), `apply_plan_states()` (smaller groups).

**Other points in the collection code**

- If a charge update changes no row, stop and roll back (`mod_collect.py:471` ignores it today).
- The same form submitted again opens the existing receipt instead of showing an error.
- **Renewal forms send the expiry date they showed.** If it has changed when the locks are held, the renewal is refused: "This customer was
  renewed meanwhile". Without this, two people who press Renew at the same time still renew twice, one after the other.
- `activate_one()` (`mod_subs.py:533`) and `settle()` (`mod_bksms.py:227`) roll back **in the middle**, after which `settle()` adds the money to the
  balance. With the registry, that rollback would also drop the claim. Both must use a `SAVEPOINT` set after the locks. One is already used in
  `app.py:1692`.

### 5.3 Claiming a TrxID

```sql
INSERT INTO trx_claims (provider, trx_id, state, source, source_id, subscriber_id, user_id, amount)
VALUES ('bkash', ?, 'booked', ?, ?, ?, ?, ?)
ON DUPLICATE KEY UPDATE id = id;                 -- 1 row: ours. 0 rows: it exists already, and is now locked
SELECT state, source, source_id, subscriber_id, amount FROM trx_claims WHERE provider = 'bkash' AND trx_id = ? FOR UPDATE;
```

| What the row says | Answer |
|---|---|
| New | Continue |
| Booked, same source and id | This payment is already done. Not an error |
| Booked, another source | Refuse and roll back. In a **new** transaction: write a `refused` event, and a review case if bKash took the money |
| Released | Refuse, except in the administrator's reuse screen (8.6) |
| Blocked | Refuse |

`trx_used()` stays only for a friendly message, and no longer hides errors (A3). While old bookings are still being loaded, the code also looks in
the four old tables after taking the locks (6.4).

*This SQL has not been run. The row count of 1 or 0 depends on the driver's settings, so the code must be tested with the version in use.*

### 5.4 Retry, timeouts and duplicate posting

| | 1213 deadlock | 1205 lock wait timeout |
|---|---|---|
| What MariaDB undoes | The **whole** transaction [Tested, B6] | **Only the last statement**, because `innodb_rollback_on_timeout` is off on the test server. The installer does not set it (`install.sh:371-384`) |
| What the code must do | `ROLLBACK`, then start again | **Always `ROLLBACK` first.** Carrying on would commit half the work |
| Waiting time | None | 50 seconds by default. Use 5 |

- Run the whole operation again from step 1 of 5.1, at most 3 times, with a short random pause.
- **A limit of 20 seconds for the whole request.** The 5 seconds apply to each lock, so several locks could add up to much more.
- Reset what the first try left in memory: `g.charged`, `g.last_payment`, `g.me`. Show on-screen messages only after the commit.
- **E6 must be fixed first:** those places must pass 1213 and 1205 on.
- After the last try: "Nothing was saved, try again". A portal or top-up row stays `pending` and the background check tries again. An SMS
  goes to "Needs a match", as today (`mod_bksms.py:331-336`).

**Can a retry create a duplicate payment?** No, if these three rules hold:

1. Everything the first try wrote is rolled back before the second starts, including the claim.
2. The second try reads everything again after taking the locks. If someone else has paid meanwhile, it is refused.
3. The result of the commit is **known**. If the connection is lost *during* the commit (2006, 2013), it is not. Then the code must not retry.

**Rule 3 needs a key to look up,** and most forms have none (E13). The design is in 5.5. **Until it exists, nothing with an unknown commit result is
retried**, and the user is asked to check the ledger.

| Entry point | What identifies the request today |
|---|---|
| Collection | `form_token`, unique (`panel_schema.sql:1265`) |
| Portal, top-up | The row's `pending` status |
| SMS | `trx_id`, unique, and the status `working` |
| Auto renew | The expiry date, read under the lock (`maintenance.py:258-260`) |
| Activation | Only the browser disables the button (`static/js/activation.js:236`) |
| Renew, Add Balance, Payments, Mass Payment, user balance, transfers | **Nothing found** |

### 5.5 Request keys: one submitted form, one result [Proposed]

**A unique key only stops a second row.** It does not say whose form it was, whether the content is the same, or what the first one did.

```sql
CREATE TABLE IF NOT EXISTS op_requests (           -- one row per submitted money form (per customer in a mass action)
  op_key       CHAR(32)     NOT NULL,              -- 32 hex characters: the columns ignore upper and lower case
  item         INT UNSIGNED NOT NULL DEFAULT 0,    -- customer id in a mass action, else 0
  action       VARCHAR(32)  NOT NULL,
  actor_id     INT UNSIGNED NOT NULL,
  actor        VARCHAR(64)  NOT NULL,
  payload_ver  SMALLINT UNSIGNED NOT NULL,         -- version of the hash rules
  payload_hash CHAR(64)     NOT NULL,              -- SHA-256 of the fields in 5.5.1
  state        VARCHAR(12)  NOT NULL DEFAULT 'done',   -- done / cancelled / lost (after a restore)
  result_kind  VARCHAR(16)  NOT NULL DEFAULT '',   -- collection / payment / sub_ledger / user_ledger / deposit / void
  result_id    INT UNSIGNED NULL,
  created_at   DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (op_key, item),
  KEY idx_created (created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
```

**The key in the form is signed.** The signature covers the key, the user's id, the action, the customer or person it is for, the time, and
`session_epoch`. It uses the panel's own secret (`app.py:50`) and the signing library it already uses (`app.py:19`), so nothing new is installed.
`session_epoch` changes at every restore (`after_restore()` in `backuplib.py`).

**What happens when a form arrives**

1. Check the signature, user, action, target and age. If one is wrong, refuse **before any booking starts**.
2. As step 0 of 4.1, insert the key with `INSERT ... ON DUPLICATE KEY UPDATE op_key = op_key`, then read it with `FOR UPDATE`.
3. New: do the work. The last write before the commit fills `result_kind` and `result_id`.
4. Already there: do **not** book. Answer from the second table below.

**The five questions**

| Question | Answer |
|---|---|
| **Another user sends the same key** | Refused: the signature names the first user. The stored `actor_id` is compared again. The answer does not show the first user's result. The attempt goes to the audit log |
| **Same key, different action or customer** | Refused by the signature. **Different amount, method, TrxID or package:** the hash differs, so it is refused: "This form was already used for 500. Open a new form" |
| **When is the result saved?** | In the **same transaction** as the money, just before the commit. So a visible `done` row always has a result. An empty one is an error the nightly check reports |
| **Saved, but the browser never got the answer** | Sending the same form again finds the key, and opens the **existing** receipt or payment with "Already saved at 12:05". Nothing is booked. The user's right to see it is checked as usual |
| **The key is deleted after 30 days. Can an old form then book again?** | No. A form is valid for **12 hours**, and the signed time is checked first. Keys are kept 30 days, so a key is always deleted long after its form has expired. A test checks that the first time is shorter than the second |

**What the second request sees**

| State of the first request | Answer to the second |
|---|---|
| Saved, same content | The existing result |
| Saved, different content | Refused |
| Still running | Waits up to 5 seconds, then: "Still being saved, wait a moment". **Never** "not saved" |
| Refused by a rule, for example too little balance | It was rolled back, so the key is free. The same form can be corrected and sent again |
| Cancelled | Refused: "Open a new form" |
| Lost in a restore | Refused, with a link to the list of lost bookings (11.4) |

**"Was it saved?"** After a lost connection, the browser, or the server itself, asks for the key. If it is not there, answering "not saved" would
be unsafe: the first request may still be on its way. So the check **writes the key as `cancelled`**. If the first request arrives later, it is refused.
Only then is "Not saved, try again" true.

**Mass actions.** Each customer is one transaction (4.1) and one key row, with the customer's id in `item`. If the batch stops half-way, sending
the same form again skips the customers already done and continues with the rest. The hash covers the whole list, so the list cannot be changed
in between.

**What a request key cannot do**

- Someone who opens a **new** form and enters the same payment again gets a new key. For that, the 10-minute warning of the collection form
  (`mod_collect.py:389`) must be used on the other money forms too. It is a warning, not a block.
- A changed `PANEL_SECRET_KEY` makes all open forms invalid. They are refused, and nothing is booked twice.
- Portal, top-up and SMS keep their own row as the key. Auto renew keeps the expiry date.

#### 5.5.1 What the hash covers [Proposed]

**Written by the server in one fixed way** ("canonical form"), after the form has been read and checked, never from the raw text:

| Input | Written as |
|---|---|
| Amount | Whole number of paisa: `500`, `500.00` and `500.0` are all `50000` |
| TrxID | By the one function of 8.2 |
| Customer, person, package, charge | Its number in the database, never its name |
| A list, for example the customers of a mass action | Numbers, sorted, each once |
| Date and time | `2026-12-20`, `14:05` |
| Tick box | `true` or `false` |
| Not filled in | `null`, which is not the same as `0` or an empty text |

Then: rule version, action name, and all fields in alphabetical order as JSON, then SHA-256. The version is saved with the hash (`payload_ver`, a new column). If the
rules change, an older form is refused, not compared by the wrong rule.

**Only what the form sent is in the hash.** Prices, balances and owners looked up at booking time are **not**: they change because of the booking itself, and then an honest second
click would look like a different request. What matters from that moment travels in the form as "seen" values, which are also checked under the locks (5.2).

**Fields for each action.** The form fields are confirmed from code. "Seen" values are new.

| Action | In the hash | Seen values, new |
|---|---|---|
| Collection (`mod_collect.py:339`) | Customer, amount, method, TrxID, POS approval code, card's last 4 digits, `repeat_ok` | Total due, unpaid charge numbers, expiry, reseller |
| Renew (`app.py:1143`) | Customer, amount, method, days, `from_balance` | Package, expiry, reseller |
| Activation (`mod_subs.py:732`) | Customer, package, amount, method, `payment`, `custom`, expiry date and time | Current package, expiry, reseller |
| Mass Activation (`mod_subs.py:592`) | Customer list, package, method, `custom`, expiry date and time | None |
| Mass Payment (`mod_subs.py:683`) | Customer list, amount, method | None |
| Renew from the list (`app.py:1395`) | Customer list, action. The form has no amount: each customer pays their own package price | Each customer's expiry |
| Customer balance (`mod_subview.py:263`) | Customer, amount, method | Reseller |
| Reverse a top-up (`mod_subview.py:313`) | Ledger line | Amount |
| Payments page (`mod_accounting.py:138`) | Customer, amount, method | None |
| Charge paid, one or many (`mod_subs.py:893`, `mod_extras.py:333`) | Charge numbers, action | Each amount |
| User balance (`mod_people.py:974`) | Person, amount with its sign, method, `from_parent` | The parent |
| Transfer (`mod_people.py:208`) | Giver, receiver, amount, method | None |
| Recharge by hand (`mod_bkash_report.py:215`) | Person, amount, TrxID | None |
| Recharge correction (`mod_accounting.py:347`) | Ledger line, new amount, `allow_negative` | Current net amount |
| Cash deposit: send (`mod_collect.py:563`), confirm (`588`) | Amount / deposit number, decision | Cash in hand / amount |
| SMS matched by hand (`mod_bksms.py:478`) | SMS number, customer | Amount, TrxID |
| Revert or void, request, approval | Original's kind and number, decision, request number | Amount, expiry |

When step 2b adds a TrxID field to Renew, Activation, balances and Payments, it joins the hash in the same change.

**Left out on purpose:** note, reason, `next`, `tab`, `print`, `notify`, search text, the MAC address, and the CSRF value. They move no money. The first saved note stays.

**How a forgotten field is found**

1. Each money route has one list of its fields: in the hash, or left out with a reason.
2. The route may read form values **only through that list**. A field in neither is an error, not a silent gap.
3. A test sends each form, changes **one** field at a time, and checks that the hash changes for each field in the first group and for none in the second.
4. A test fails if a route writes money and has no list.

### 5.6 Outside actions must not run twice

| Action | How it works today [Confirmed] | When the transaction is retried |
|---|---|---|
| SMS, email | A row in `outbox`, sent later by another service (`msglib.py:121`, `sender.py:47`) | The row is rolled back too, so one message |
| App notification | A row in `sub_notifications` | Same |
| RADIUS login data | Ordinary tables in the same database | Same |
| Disconnecting the customer | A row in `coa_queue`, sent later by `noc.py:256` | Same |
| bKash call | Made **before** the booking starts (`bkash.py:375-377`) | Must stay outside the retried part |
| bKash call log | Own connection | Not repeated, because the call is not |

**Rule:** the retried part may only touch the database. A test must make every outside call fail if it is used there.

**One gap retry does not cause or fix:** `sender.py` sends a message and then marks it as sent (lines 59-62). If it stops in between, the message goes
out twice. No money is involved.

---

## 6. Migration and rollout strategy

### 6.1 Which releases can go out while the panel runs?

| Release | Normal deploy? | Why |
|---|---|---|
| 0a encrypted backups | Yes | No table. Old backups can still be read. Only after the key check of 16.3 |
| 0b restore tool | **Yes**, with care | The lock of 11.4.1 runs in **every** request. Both files must exist before the new code starts. Old workers do not know the lock. This does not matter for a deploy. For a restore they are stopped and locked out (16.2) |
| 1a, 1b locking and retry | **Yes** | Old and new code can deadlock, and one side is undone in full. No duplicate is possible that is not possible today |
| 1c request keys | **Yes** | One new table. A page opened before the update has no key: it is refused and must be opened again. Old workers finishing their last requests do not check keys, as today |
| **2a registry** | **No. Maintenance window required** | Old code does not read the registry |
| Loading old TrxIDs | **Yes, after the window** | Short transactions on one source row and one claim |
| 2b TrxID fields on more forms | Yes | New code only |
| 3 links, view, readers | Yes | No payment can be void yet, so both versions show the same totals |
| 4 void | Yes | Release 3 already reads through the view |

### 6.2 Can old code let a duplicate in? Yes [Confirmed]

Old `settle_portal()` and `settle_topup()` look only at their own table (`bkash.py:277`, `339`). So while one old process runs:

| Old code | New code | Result |
|---|---|---|
| Portal or top-up books T **after** the new code claimed it | Claim exists | **Booked twice.** Old code never looks at the claim |
| Any booking of T **not yet committed** | Claims T, looks in the old tables, sees nothing | **Booked twice** |
| Any booking of T already committed | Looks in the old tables | Refused. Right |
| Collector, SMS or recharge by hand, after new code committed | Wrote its own table as well | Refused by `trx_used()`. Right |

**How long old code can run**

| Process | Books money? | Stopped by `update.sh`? |
|---|---|---|
| Panel workers | Yes | Reloaded. Old requests may finish for up to 120 seconds (`install.sh:667`) |
| `isp-panel-maint` | **Yes:** portal and top-up check, auto renew (`maintenance.py:667`, `674`) | **No.** A run that has started continues on old code. A run lasts as long as it lasts |
| `isp-panel-gsm` | **Yes:** SMS | Restarted (`update.sh:199`) |
| `isp-panel-noc`, `isp-panel-sender` | No | Restarted |

An old maintenance run can also load **new** files half-way: it imports the panel only when it reaches the bKash check
(`maintenance.py:571`), after the folder has been swapped.

### 6.3 The maintenance window for release 2a [Proposed]

Customers stay online: FreeRADIUS reads the database directly and is not touched. The panel, the customer portal and the expired-customer page
are down.

1. Make and check a full backup (section 11).
2. Close, stop and lock out everything: **steps 1-6 of 16.2**. Checking the connection list alone is not enough.
3. Create the tables and swap the code.
4. Check the application while payments are closed, open, and start the rest: steps 13-15 of 16.2.
5. Book one small test payment.

**`update.sh` cannot do this today.** It ends with `systemctl reload` (`update.sh:195`), which fails for a stopped service, and the script stops at the
first error (`update.sh:21`), after the new code is already in place. *(Read, not run.)* A push to `main` runs the same script by
itself (`deploy.yml:17-19`). So `update.sh` needs a window mode **before** release 2a, as its own small change.

| While the panel is stopped | What happens |
|---|---|
| Customer pays in the portal | The row stays `pending`. The background check confirms it later: from 15 minutes, for 3 days (`bkash.py:28-30`) |
| bKash SMS on the USB modem | Stays in the modem until the service starts. How many it can hold is Unknown |
| bKash SMS from the phone app | **May be lost.** Whether the app sends it again is Unknown. Compare with the bKash statement afterwards |
| Collector takes cash | Must wait, or write it down |

The length of the window is **not known**. Measure it once on a copy.

**Alternatives considered**

| Alternative | Verdict |
|---|---|
| Normal deploy, then look for duplicates | Finds them afterwards. Does not prevent them |
| Two releases, the first only writing claims | Does not help. Old code of the first release still ignores the claims |
| Database triggers that claim on behalf of old code | Would close the gap without a window, because old code handles the refusal. But it hides money rules in the database, and would need its own tests and restore checks. Keep in reserve if a window is impossible |

### 6.4 Loading old TrxIDs while payments keep coming [Proposed]

Starts only after the window, when no old process is left.

1. Read the ids, without locks, from the four tables **together, sorted by date**.
2. For each row, one short transaction: lock the source row, check that it is still booked, claim the TrxID (5.3), commit.
3. If another row holds the claim, write a `historic` review case. **No balance, expiry or payment is changed.**
4. Take 1213 and 1205 as in 5.4. It can stop at any point and be started again.

| At the same time | Result |
|---|---|
| New payment with a new TrxID | Booked. It never waits for the load |
| New payment with an old TrxID not loaded yet | Takes the claim, finds the old booking in the old tables, is refused and rolls back. The load then gets the claim |
| Old receipt voided during the load | Both lock the receipt first. Whoever is second sees the new state |
| Load stops half-way | Already loaded rows stay. The old tables are still checked |

The check of the old tables is removed only in a later release, after the load has finished and query 1 shows nothing new.

A single large `INSERT ... SELECT` is not used: at this isolation level it locks the rows it reads, and payments would wait.

### 6.5 Deployment order

1. Fix the backup check (E7), and add the window mode to `update.sh`.
   A restore tried on a copy, and preflight queries on that copy (Appendix G).
2. Encrypted backups (0a), then the restore tool (0b, 16.2). Releases 1a and 1b do not wait for these.
3. Releases 1a, 1b. Then 1c, which needs 0b.
4. Release 2a in the window, then the load, then look at `trx_reviews`.
5. Release 2b as decided. Release 3: compare all totals before and after. Release 4.

Each step is pushed on its own, at a quiet hour. Migration files can stop half-way, so each must be safe to run twice. They also run
again after an older backup is restored (`backuplib.py:450-461`).

### 6.6 Rollback

- **Roll back the code, never the database.** Restoring a backup removes every payment made after it.
- All schema changes only add tables, columns and a view, so the old code still runs.
- `update.sh` puts the old code back by itself only if the new code does not answer the health check. It does not notice a wrong balance.

| Back from | Is it safe? | What to do after |
|---|---|---|
| 0b | Yes. The two files do no harm. But do not restore with the old tool once 1c or later is live | Nothing |
| 1a, 1b | Yes | Nothing |
| 1c | Yes. Double clicks are possible again, as today | Nothing. Old forms are refused by age |
| 2a | The old gap is open again. Nothing is lost | Before going forward again: a new window, then the load |
| 3 | Yes | Nothing. The new columns stay empty for that time |
| 4 | **To release 3 only.** Older code would count void payments as revenue | If it must go further back, list the void payments first |

**Does a rollback destroy evidence?**

| | Claims, events, reviews, requests, approvals, voids |
|---|---|
| Going back in code | **Kept.** Nothing drops the tables. But old code writes no events, and before release 4 Revert and Void delete payments again |
| Restoring a database backup **with today's tool** | **Lost** for everything after the backup. Tables missing from the backup keep rows that point to bookings that no longer exist (E12) |
| Restoring with the tool of 11.4 | **Kept**, marked with the restore. The bookings themselves are lost and listed one by one |

---

## 7. Concurrency test matrix

**None of these tests has been run or written. This is the plan.** Tests H, I and J are new in revision 4.

### 7.1 Where and how

- **Only on a disposable database:** its own MariaDB, of the same version as production (10.11 until query 0 says otherwise), started for the test and deleted afterwards, never production or a shared
  database, and not the developer's normal test database either.
- The test refuses to start unless the host is `127.0.0.1`, the database name starts with `race_`, and a marker table made by the
  test itself is present.
- Real threads with separate connections through the panel's own routes. Each is held at a named point, so the order is **forced**, not lucky.
- Tests A-G run in both orders, and 20 times, to catch what the forced order misses. Tests H-J: see their criteria.

**Fixtures used by all tests**

| Name | Start |
|---|---|
| `O1` | Office customer, price 500 for 30 days, expired yesterday, balance 0, with RADIUS rows |
| `R` / `U` | Reseller, balance 1,000, package cost 400 / reseller above, balance 0, cost 350 |
| `RC1`, `RC2` | Customers of `R`, price 500, expired yesterday, balance 0 |
| `K1`, `K2` | Collectors with no cash in hand |
| `AD` | Administrator |

**Checked after every test: proof that nothing is posted twice**

1. Each customer's balance = start + the sum of their new `sub_ledger` lines.
2. Each person's balance = start + the sum of their new `user_ledger` lines, and each `balance_after` follows from the line before.
3. At most one claim per TrxID, and exactly one booked source row per booked claim.
4. Each posted receipt has the payments, charges and balance lines its `result` says.
5. Money received (fixture) = payments + balance increases + money listed for review. Nothing missing, nothing extra.

### Test A: the same TrxID from two entry points

| | |
|---|---|
| Initial state | Fixtures. A portal payment of 500 for `O1` is `pending`. No claim for TrxID `T` |
| Fixtures | bKash is simulated and answers "Completed, T, 500" |
| Concurrent transactions | 2: `K1` collects 500 by bKash with `T`, and the portal callback settles with `T` |
| Winner / loser | Whoever claims `T` first / the other is refused |
| Final state | 1 payment of 500. 1 claim, booked. If the collector wins: portal row `failed` and 1 review case. If the portal wins: no collection row |
| Customer balance | 0, expiry today + 30 days (**not** + 60) |
| Ledger | No `sub_ledger` line, no `user_ledger` line |
| Audit records | Events: 1 `booked`, 1 `refused`. `audit_log`: 1 booking, 1 refusal |
| Proof | Checks 1-5, and `COUNT(*) = 1` for payments of `O1` |
| Repeat for | All 21 pairs of the 6 sources (collector, by hand, SMS, SMS matched by an administrator, portal, top-up), each in both orders |

### Test B: two collections from one customer

| | B1 package | B2 charge |
|---|---|---|
| Initial state | `O1` owes 500 | `O1` active, one unpaid charge of 300 |
| Fixtures | `K1`, `K2`, two different forms | Same |
| Concurrent transactions | 2, then again with 3 | 2, then 3 |
| Winner / loser | First to lock `O1` / "owes nothing now", nothing saved | Same |
| Final state | 1 collection, 1 payment of 500 | 1 collection, 1 payment of 300, charge paid |
| Customer balance | 0, expiry + 30 days | 0, expiry unchanged |
| Ledger | None | None |
| Audit records | 1 `collection`, 1 `activated` | 1 `collection` |
| Proof | Winner's cash in hand 500, loser's 0. Checks 1-5 | 300 and 0. Checks 1-5 |

### Test C: different customers, the same staff or account rows

| | C1 enough balance | C2 not enough | C3 daily limit |
|---|---|---|---|
| Initial state | `R` 1,000 | `R` 500 | Daily limit 600, customers `O1` and a second office customer who owes 500 |
| Concurrent transactions | 2: `K1` collects from `RC1`, `K2` from `RC2` | 2, same | 2: `K1` collects 500 from each |
| Winner / loser | **Both win**, one after the other | First / refused, `R` cannot pay the package cost | First / "Today's limit is 600" |
| Final state | 2 collections, 2 payments, 2 `payment_credits` | 1 of each | 1 collection, 1 payment |
| Customer balance | 0 and 0, both + 30 days | 0 and 0, one renewed | 0 and 0, one renewed |
| Ledger | `R`: -400 (600 left), -400 (200 left). `U`: +50 (50), +50 (100) | `R`: -400 (100 left). `U`: +50 | None |
| Audit records | 2 `collection`, 2 `activated` | 1 and 1 | 1 and 1 |
| Proof | `R` is 200 and `U` is 100. Check 2 on the `balance_after` chain | `R` is 100, never below 0 | `K1` collected 500 in total |

Also run once with customers who have **no** RADIUS rows, to provoke the gap collision of 4.4. Expected: the same end state after a retry.
And once with a **former seller who is now a collector**, whose old renewal is voided while they hand over cash: both finish, balance right.

### Test D: collection against renewal or reversal

| | D1 auto renew | D2 renewal by hand | D3 revert |
|---|---|---|---|
| Initial state | `O1` balance 500, auto renew on, one unpaid charge of 300 | `O1` owes 500 | `O1` was renewed for 500 cash an hour ago (until today + 30), one unpaid charge of 300 |
| Concurrent transactions | 2: `K1` collects 300, maintenance renews | 2: `K1` collects 500, the office presses Renew | 2: `K1` collects 300, the office reverts |
| Winner / loser | **Both** | First / "renewed meanwhile" or "owes nothing now" | Depends on the order, both allowed |
| Final state | 2 payments (500 from balance, 300 charge), charge paid | 1 payment of 500 | Collector first: charge paid, revert refused as today, because the renewal is no longer the last payment. Revert first: renewal void, then charge paid |
| Customer balance | 0, + 30 days | 0, + 30 days (**not** + 60) | 0. Expiry today + 30, or back to yesterday |
| Ledger | 1 `sub_ledger` line, -500 | None | None |
| Audit records | 1 `collection`. Auto renew writes no audit row today | 1 `collection` or 1 `renewed` | 1 `collection`, and 1 `renewal_reverted` if reverted |
| Proof | Checks 1-5 in both orders | 1 payment | Never a void renewal with the expiry still moved |

### Test E: the other transaction commits or rolls back

| | E1 first commits | E2 first rolls back | E3 three at once, first rolls back | E4 first one is cut off |
|---|---|---|---|---|
| Initial state | `T` free, `O1` owes 500, `R` 1,000 | Same | Same, and a second reseller `R2` with 0 | Same as E1 |
| Concurrent transactions | 2: collector holds `T`; a recharge by hand of 500 to `R` with `T` waits | 2 | 3: the third is a recharge to `R2` with `T` | 2, the first connection is killed |
| Winner / loser | Collector / recharge refused | Recharge / none | Exactly one recharge / the other refused | Recharge / collector, who sees an error |
| Final state | 1 collection, 0 top-ups | 0 collections, 1 top-up | 0 collections, 1 top-up | As E2 |
| Customer balance | 0, + 30 days | 0, not renewed | 0, not renewed | 0, not renewed |
| Ledger | None for `R` | `R` +500 (1,500) | One of `R` (1,500) or `R2` (500), never both | `R` +500 (1,500) |
| Audit records | 1 `booked`, 1 `refused` | 1 `booked` | 1 `booked`, 1 `refused` | 1 `booked` |
| Proof | Checks 1-5 | Claim names the top-up | Check 3. Also note whether 1213 appeared: it must have been retried | Check 3 |

### Test F: deadlock, timeout and repeated requests

| | F1 deadlock | F2 short timeout | F3 long timeout | F4 lost during commit | F5 hidden deadlock (E6) |
|---|---|---|---|---|---|
| Initial state | `RC1` owes 500 | Same | Same | Same | Same |
| Fixtures | A test session locks `R`, then `RC1` | A session holds `RC1` 7 seconds | Holds it to the end | Connection cut as `COMMIT` is sent | 1213 raised inside `appnotify.add()` |
| Concurrent transactions | 2 | 2 | 2 | 1, plus the same form again | 1 |
| Winner / loser | Both finish | Collection succeeds on a later try | Collection fails: "Nothing was saved" | Looked up by key: saved or not saved | Retried, then saved |
| Final state | 1 collection, 1 payment | 1 and 1 | 0 and 0, and the same form can be sent again | Exactly 1, or 0 and then 1 | 1 and 1 |
| Customer balance | 0, + 30 | 0, + 30 | 0, not renewed | 0, + 30 once | 0, + 30 |
| Ledger | `R` -400 once, `U` +50 once | Same | None | Same as F1 | Same as F1 |
| Audit records | 1 set | 1 set | None | 1 set | 1 set |
| Proof | 1 `outbox` row, 1 `sub_notifications` row, checks 1-5 | Same, nothing left from the first try | Every table unchanged | Same key never gives two rows | No half booking: check 4 |

### Test G: loading old data against new bookings

| | G1 new TrxID | G2 old TrxID not loaded yet | G3 void during the load | G4 load stops | G5 old code still running |
|---|---|---|---|---|---|
| Initial state | 1,000 old bookings over 4 tables, 3 of them duplicates, 1 void receipt, no claims | Same | Same | Same | Same |
| Concurrent transactions | Load + 8 bookings | Load + 1 collection with an old TrxID | Load + 1 void | Load killed half-way, started again, then run twice | Load + 1 portal booking by the **old** function |
| Winner / loser | All win | Old booking / new collection refused | Both | Not applicable | **Both book: the gap is real** |
| Final state | One claim per different TrxID that is booked. 3 `historic` cases | Plus nothing new | Receipt void, claim not booked | Same as G1, no extra rows | One `historic` or `duplicate` case |
| Customer balance | Only the 8 new customers changed | Unchanged | Only the voided customer | **Unchanged** | Wrong, as expected |
| Ledger | Only from the 8 bookings | None | Only from the void | **None** | Double |
| Audit records | 8 `booked` events; loaded rows marked as loaded | 1 `refused` | 1 `released` | No duplicate events | 1 review case |
| Proof | Sum of all balances before and after differs only by the 8 bookings | Checks 1-5 | Check 3 | Row counts equal after each run | **Shows why 6.3 is required.** Expected to fail without the window |

Also measure in G1: how long the load takes, and the longest wait of a booking.

### Test H: restore and evidence

Start for all: the fixtures. Backup `B` is made. Then, after it: one collection with TrxID `T`, one void of an older payment, one void request waiting, one
review decided, one SMS ignored by an administrator.

| # | Steps | Expected |
|---|---|---|
| H1 | Restore `B`, which **contains** the new tables | Every event, review, request, approval, void and key is still readable. Row counts of the append-only tables are the same as before, plus the new `lost` events |
| H2 | Same, but `B` is **older** than the new tables | The same end state as H1 |
| H3 | Book again after H1 | New payment, receipt and ledger numbers are all higher than any used before the restore |
| H4 | Use `T` again: collector, then administrator | Collector refused. Administrator may, once |
| H5 | The older payment, whose void was undone | Counts in revenue again. Old void shown with its `restore_id`. It can be voided again once |
| H6 | Approve the request that was waiting | Refused, expired. Nothing moves |
| H7 | The tool is killed after each step of 16.2, then started again | Same end state. Payments stay closed in between |
| H8 | The copy of the evidence is damaged, or the backup does not load | Restore does not start, or the safety copy is put back. Every table as before |
| H9 | A collection, an SMS and maintenance run while the restore starts | Either in the safety copy and the list, or refused. **Never missing from both** |
| H10 | Restore `B` a second time | Same as once. No duplicate evidence row |

### Test I: request keys

Run for collection, Renew, Activation, Add Balance, Payments, user balance, transfer and void.

| # | Steps | Expected |
|---|---|---|
| I1 | The same form twice at once | One booking. The second opens its result |
| I2 | Booked, answer lost, sent again | The existing receipt. Ledger, outbox and balance unchanged |
| I3 | Another user sends the key | Refused. The first result is not shown. One audit row |
| I4 | Same key, another action or customer | Refused before any booking starts |
| I5 | Same key, another amount, method or TrxID | Refused. The first booking unchanged |
| I6 | A form 12 hours and 1 minute old, with its key present, and with its key already deleted | Refused both times |
| I7 | "Was it saved?" while the first request is still running | "Still being saved", never "not saved" |
| I8 | "Was it saved?" before the first request arrives, then it arrives | "Not saved", and the late request is refused |
| I9 | Refused for low balance, corrected, sent again | Booked once |
| I10 | Mass action on 10 customers, stopped after 4, sent again | 10 bookings. The first 4 not repeated |
| I11 | Every `done` key of the run | `result_id` is filled and the row exists |
| I12 | A form opened before a restore | Refused |

### Test J: void links and approval

| # | Steps | Expected |
|---|---|---|
| J1 | Book and void each type P1-P17 | V1-V4 return nothing. Balances, expiry and revenue as before the booking, except where 9.2 says otherwise |
| J2 | A receipt with a renewal and two charges, reseller customer with two people above | 1 header; 3 `payment`, 2 `charge`, 1 `reseller` and 2 `upline` lines, plus a `customer` line if the balance changed |
| J3 | Void a receipt and one of its payments at once | One succeeds. The lock or `uq_payment` stops the other |
| J4 | An error after each single write of a void | No row of the void remains |
| J5 | An old payment without links: notes complete, then one note changed | First: void with `links_complete = 0`. Second: refused |
| J6 | The requester approves their own request; also an administrator signed in as another user | Refused |
| J7 | Two people approve at once | One approval, one void |
| J8 | Payment renewed or changed between request and approval | Refused, a new request is needed |
| J9 | No second person and no policy; the Telegram message is sent and 24 hours pass | **Still waiting. Nothing is approved** |
| J10 | Owner's exception in force, then past its date or above its limit | First: void saved as `owner_exception`, `approval_id` empty. Then: refused |

### Pass and fail criteria for tests H, I and J

**Rules for every test**

| | |
|---|---|
| Environment | The disposable database of 7.1, with the **same** MariaDB version and settings as production (query 0). On another version a result counts as "not tested" |
| Number of runs | Race tests: both forced orders, 20 times each, plus 200 times without forcing. Others: 3 times, each from a new database |
| **Pass** | Every run meets **every** condition in the table, checks 1-5 of 7.1 hold, and V1-V4 return no row |
| **Fail** | One run misses one condition. Also: a wait over 20 seconds, an error page, or an error 1213 or 1205 shown to the user |
| Not allowed | Repeating until it passes, skipping, or changing the expected result without the owner's written yes. A skipped test counts as failed |
| Record | Commit, version, settings, number of runs, seconds, and the row counts and sums before and after |

**One failure stops the step that depends on the test.** H, with H17-H24 of 16.5: 0b, and again every later step with a new table. I: 1c. J: 4.

**Test H: restore**

| # | Pass when | Fail when |
|---|---|---|
| H1, H2 | For each table of 11.3, rows before = rows after + rows in the archive, with no row in neither. Append-only tables: each old row has the same checksum. H1 and H2 end the same | One row is missing or changed, or a table was emptied |
| H3 | Every new number is higher than the highest one before | One number is used twice |
| H4 | Collector refused with no row written. Administrator: 1 booking, second try refused | `T` booked twice, or by a collector |
| H5 | Revenue = revenue of the backup. Old void has `restore_id` > 0. A new void works once | The old void still counts, or blocks the new one |
| H6 | Request `expired`, 0 balance changes | Any money moved |
| H7 | Killed after each step, at least 8 times: payments stay closed, and the end state equals H1 | Payments open by themselves, or a row is doubled |
| H8 | Damaged copy: the load never starts, and every table has its old checksum. Load fails: same, after the safety copy is back | Any other end state |
| H9 | Every receipt number given out is in the safety copy **and** on the list. Commits after closing: **0** | One receipt is in neither, or one commit after closing |
| H10 | Row counts equal those after the first restore, plus 1 `restore_runs` row and its events | Doubled evidence |
| H11 closing | State file missing, unreadable, empty or with other text, and lock file missing: each of the 9 entry points of 11.4.1 refuses. 0 rows written | One of them writes |
| H12 slow work | A transaction that runs 30 seconds when closing starts: the restore waits, then it is in the safety copy. One that runs longer than 10 minutes: the restore stops and nothing has changed | The load starts while it is open |
| H13 unknown connection | A connection of the panel's database user opened outside the lock: the restore does not start and names it. **This does not prove that no old code is left: see 16.5** | It starts |
| H14 archive | Wrong key, one changed byte, one missing part, parts in another order, no off-site copy (and no exception by D26): the load does not start, in all 5 cases | It starts in one |
| H15 archive lost after the load | Payments stay closed. Rebuilt from the safety copy: end state as H1 | They open |
| H16 rights | Archive folder `0700`, files `0400`. No web page gives the file. No key or customer data in any log | Any other |

**Test I: request keys**

| # | Pass when | Fail when |
|---|---|---|
| I1 | 1 booking, 1 key row, both answers show the same result number | 2 bookings |
| I2 | All money tables, `outbox` and `sub_notifications` have the same checksum before and after the second send | Any row added |
| I3, I4 | Refused, 0 money rows, and the answer holds no amount, name or number of the first | Booked, or something is shown |
| I5, I13 fields | For **every** row and **every** field of 5.5.1, changed one at a time: refused. For each field left out: the first result | One field change is accepted as the same request |
| I6 | Refused at 12 hours + 1 minute, with and without the key row. Accepted at 11 hours 59 minutes | Booked when too old |
| I7 | 0 answers "not saved" while the first is running | One |
| I8 | Late request refused, 0 money rows | Booked after "not saved" |
| I9 | 1 booking, with the corrected amount | 0 or 2 |
| I10 | 10 bookings, 10 key rows, each customer once | Another number |
| I11 | 0 `done` keys without a result that exists | One |
| I12 | Refused, 0 money rows | Booked |
| I14 one form, written in different ways | `500`, `500.00`, ` 500 `, lower-case TrxID, customer list in another order: same hash. `null` and `0`: different | Otherwise |
| I15 coverage | Every route that writes money has a list, and reads no other field | One is missing |

**Test J: void and approval**

| # | Pass when | Fail when |
|---|---|---|
| J1 | All 17 types: customer, reseller and upline balances, expiry, status, package and RADIUS rows equal the values before the booking, or exactly what 9.2 says. The original row still exists | Any difference, or a deleted row |
| J2 | Exactly the number of lines named, and each reference of 9.4 is filled or empty as its table says | Another number, or a wrong empty one |
| J3 | 1 void, 1 refusal, each balance changed once | 2, or 0 |
| J4 | After an error at **each** write: every table has its old checksum | One row is left |
| J5 | Complete notes: `links_complete = 0`, amounts add up. Changed note: refused, 0 rows | Booked with guessed amounts |
| J6, J11 wrong approver | Requester, signed in as another user, not appointed, appointment ended, account under 7 days old, receiver of the payment, no second sign-in step: **all 7** refused | One may approve |
| J7 | 1 approval, 1 void | 2 |
| J8 | Refused, request closed, 0 balance changes | Booked with old values |
| J9 | After 24 hours and after 7 days: 0 approvals, 0 voids | Any void |
| J10 | Within limit and date: `owner_exception`, no approval number. One paisa above, or one day after: refused | Otherwise |
| J12 links | For each reference of 9.4, broken by hand one at a time on the test database: V1-V4 find it | One broken link is not found |

---

## 8. TrxID registry migration plan

### 8.1 Tables [Proposed, never run]

Three tables: the **current** state, the **history**, and the cases a person must look at.

```sql
CREATE TABLE IF NOT EXISTS trx_claims (
  id             INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  provider       VARCHAR(16)  NOT NULL DEFAULT 'bkash',
  trx_id         VARCHAR(64)  NOT NULL,            -- cleaned first, see 8.2
  state          VARCHAR(16)  NOT NULL,            -- booked / released / blocked
  source         VARCHAR(16)  NOT NULL DEFAULT '', -- collection / topup / portal / sms / manual
  source_id      INT UNSIGNED NULL,
  subscriber_id  INT UNSIGNED NULL,                -- whose money it is, when it belongs to a customer
  user_id        INT UNSIGNED NULL,                -- or to a reseller
  amount         DECIMAL(12,2) NOT NULL DEFAULT 0,
  updated_at     DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  UNIQUE KEY uq_provider_trx (provider, trx_id),
  KEY idx_source (source, source_id),
  CONSTRAINT chk_trx CHECK (trx_id <> '')
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS trx_claim_events (      -- only ever added to, never purged
  id             BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  provider       VARCHAR(16)  NOT NULL,
  trx_id         VARCHAR(64)  NOT NULL,
  event          VARCHAR(16)  NOT NULL,            -- booked / released / rebooked / blocked / unblocked / refused / loaded / lost
  source         VARCHAR(16)  NOT NULL DEFAULT '',
  source_id      INT UNSIGNED NULL,
  subscriber_id  INT UNSIGNED NULL,
  user_id        INT UNSIGNED NULL,
  amount         DECIMAL(12,2) NULL,
  actor          VARCHAR(64)  NOT NULL,
  reason         VARCHAR(255) NOT NULL DEFAULT '',
  created_at     DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_trx (provider, trx_id, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS trx_reviews (           -- bKash took money the panel could not book safely
  id             INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  kind           VARCHAR(24)  NOT NULL,            -- duplicate / no_trx / amount / historic / deleted / unconfirmed
  trx_id         VARCHAR(64)  NULL,
  source         VARCHAR(16)  NOT NULL,
  source_id      INT UNSIGNED NOT NULL,
  amount         DECIMAL(12,2) NULL,
  detail         VARCHAR(255) NOT NULL DEFAULT '',
  resolved_by    VARCHAR(64)  NULL,
  resolved_at    DATETIME NULL,
  resolution     VARCHAR(255) NULL,
  created_at     DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uq_case (kind, source, source_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
```

Changes from revision 2: the `CHECK` on `trx_claims.trx_id`, two more review kinds, and the events `loaded` and `lost`. `state` and the other short texts are not `ENUM`, so a new value
later needs no table change.

### 8.2 The ten points

| # | Point | Today [Confirmed] | Plan [Proposed] |
|---|---|---|---|
| 1 | **Normalisation** | Typed values: spaces at the ends removed, upper case (`mod_collect.py:373`, `mod_bkash_report.py:224`). SMS: upper case (`mod_bksms.py:74`). **bKash's own answer: only cut to 64 characters** (`bkash.py:274`, `336`; E16) | One function for every source: remove spaces at the ends, upper case, then check letters and digits only |
| 2 | **Spaces and case** | The columns ignore case and spaces at the end. A space **inside** is refused when typed | Same. A space inside is refused, never silently removed |
| 3 | **Empty TrxID** | Becomes NULL, and NULLs never collide. A completed bKash answer without one **is credited** (`bkash.py:274-278`) | Never claimed and never credited. `no_trx` review case. The `CHECK` stops an empty text from taking a claim |
| 4 | **Provider rules** | Collector 8-12, by hand and SMS 6-20 letters and digits (`mod_collect.py:34`, `mod_bkash_report.py:33`, `mod_bksms.py:46`) | Keep these limits. **bKash's official format is Unknown:** the repository holds no proof, only these patterns. Nagad and Rocket are method names without any TrxID field |
| 5 | **Historic duplicates** | Migration 0004 cleared the TrxID of later duplicates (`0004_trx_unique.sql`) | Preflight queries 1 and 2 |
| 6 | **Quarantine** | None. The row is marked `failed` with a text | `trx_reviews`. Nothing is credited, moved or deleted |
| 7 | **Unique rule** | Four separate keys, one per table | `UNIQUE (provider, trx_id)`, both `NOT NULL` |
| 8 | **Conflict** | Four different reactions | One table of answers (5.3) |
| 9 | **Old and new code** | | Window (6.3) |
| 10 | **Rollback** | | Code only. Tables stay (6.6) |

**A detail that limits the design.** `update.sh:140-143` converts every table named in `panel_schema.sql` to the collation of `radcheck`. A special
"exact" collation on `trx_id` would be overwritten at the next update. So the registry relies on cleaning the value **before** saving it.

### 8.3 The questions asked

| Question | Answer |
|---|---|
| Do all payment entry points use the registry? | **No registry exists today.** With the plan, 8 of 14 would. The other 6 ask for no TrxID (8.4) |
| Can a duplicate get in while an old worker runs? | **Yes** (6.2). Only the window, or triggers, prevent it |
| Does the unique key really guarantee uniqueness? | **Only for code that writes a claim, and only within one provider.** It cannot see money typed as cash, a missing TrxID, a wrongly typed one, or old code |
| How are historic duplicates solved? | The oldest booking gets the claim, the others a review case. **It does not mean the oldest is right.** The office decides (question 7). No money moves by itself |
| Does a rollback destroy evidence? | Code rollback: no. Database restore: yes with today's tool, no with the tool of 11.4 |

### 8.4 Is every bKash entry point covered?

| # | Entry point | Asks for a TrxID today | Plan |
|---|---|---|---|
| 1 | Portal checkout (`mod_portal.py:445`) | From bKash | Claim |
| 2 | Checkout on the expired page (`mod_expired.py:75`) | From bKash | Claim. Same booking code as 1 |
| 3 | Seller top-up checkout (`mod_topup.py:42`) | From bKash | Claim |
| 4 | Background check of 1-3 (`bkash.py:389`) | From bKash | Claim. Same booking code |
| 5 | SMS from the phone, SMS from the modem | From the SMS | Claim |
| 6 | SMS matched by an administrator (`mod_bksms.py:478`) | From the SMS | Claim |
| 7 | Bill collector | Yes | Claim |
| 8 | Recharge by hand (`mod_bkash_report.py:214`) | Yes | Claim |
| 9 | Payments page (`mod_accounting.py:137`) | **No** | Needs question 6 |
| 10 | Renew (`app.py:1142`) and Activation (`mod_subs.py:780`) | **No** | Needs question 6 |
| 11 | Customer balance, Take payment (`mod_subview.py:262`) | **No** | Needs question 6 |
| 12 | Mass Payment (`mod_subs.py:682`) | **No** | One TrxID cannot cover many customers. Suggest removing bKash here |
| 13 | User balance by the office (`mod_people.py:972`) | **No** | Needs question 6 |
| 14 | Seller to the person below (`mod_people.py:207`) | **No** | Same. Internal transfer, lower risk |

**So no: 6 of 14 entry points cannot be protected until they ask for a TrxID.** Until then the panel can be told "bKash" for money
that was already booked elsewhere. Mass Activation, the list's Renew and marking a charge as paid always record cash, so they are not listed.

### 8.5 Every state

| Situation | Claim | Money | Who acts |
|---|---|---|---|
| Pending | No | No | Background check, as today |
| Failed or cancelled, nothing taken | No | No | Nobody |
| Same callback again | Already held | No second credit. The status changes only once (`bkash.py:277`, `339`) | Nobody |
| Another payment with a TrxID already booked | Refused | No | `trx_reviews`. bKash **did** take this money |
| Paid, but the amount is different or missing | No | No. Already refused today (`bkash.py:249-266`) | `trx_reviews` |
| Paid, but no TrxID | No | **No. Today it is credited** (`bkash.py:274-278`) | `trx_reviews` |
| bKash gives no answer | No | No. Stays pending | Background check |
| SMS unmatched | No | No | Office matches it, or a collector enters it (question 2) |
| SMS `working` for over 10 minutes | No, the booking rolled back | No | Nightly list. Can be matched again |
| Same SMS again | No | No. `uq_trx` refuses it | Nobody |
| Customer was deleted before bKash confirmed (E10) | No | No. Today the check fails every time until it is too old | `trx_reviews` |
| Not confirmed within 3 days (E18) | No | No. Stays `pending` for ever | `trx_reviews` |

Refused rows keep the status `failed`, which the old code already understands.

**What the load does with each old row**

| Old row | Claim |
|---|---|
| `topups`, `portal_payments` completed; `sms_payments` renewed or balance; `collections` posted | `booked` |
| `topups` later corrected to 0 | `booked` (question 12) |
| `collections` void | `released`, unless another row has booked the TrxID |
| `sms_payments` ignored by an administrator (`done_by` filled) | `blocked` |
| `sms_payments` ignored because it was booked another way; unmatched; working | None |
| `failed` rows whose message names a TrxID or a different amount | None. Review case: bKash may have taken this money |

**Ignored SMS.** Today one word, `ignored`, has two meanings:

| Case | Today | New claim |
|---|---|---|
| Already booked another way (`mod_bksms.py:314-319`) | `ignored`, "Already booked as ..." | None of its own. The real booking has it |
| An administrator pressed Ignore (`mod_bksms.py:507-517`) | `ignored`, "will not be used again" | `blocked`. An administrator can unblock it with a reason |
| No subscriber ID in the reference (`mod_bksms.py:300-303`) | Not stored at all | None, so it can be booked normally |

Existing rows are told apart by `done_by`, which only the administrator's button fills in.

### 8.6 Releasing and using a TrxID again

A claim is released only when the **booking of the money** itself is cancelled:

| Cancelled | Claim |
|---|---|
| Collection receipt voided | Released |
| Booking lost in a restore (11.3) | Released, with a `lost` event |
| Recharge added by hand, corrected to 0 | Stays booked unless the owner decides otherwise (question 12) |
| bKash SMS money in the wrong customer's balance (E14) | **Stays booked**, and names the right customer after the move (question 16) |
| bKash SMS or portal **renewal** reverted | **Stays booked.** The money was received and moves to the customer's balance |

To use it again, one update decides who wins, so two people cannot both do it:

```sql
UPDATE trx_claims SET state = 'booked', source = ?, source_id = ?, subscriber_id = ?, user_id = ?, amount = ?
WHERE provider = 'bkash' AND trx_id = ? AND state = 'released';   -- must change exactly 1 row
```

`collections.uq_trx` would still block this (C6). On void, the number moves from `collections.trx_id` to a new column
`void_trx_id`. The other three `uq_trx` keys stay as a second safeguard.

#### Making sure it goes to the right customer

**A TrxID alone does not say who paid.** The panel can only compare it with what it knows:

| Evidence | What is checked |
|---|---|
| An SMS row with this TrxID | The amount must match. The payer's number or the reference must match the customer |
| A portal payment with this TrxID | Only the customer of that row. No choice is offered |
| Neither | **The panel cannot prove the owner.** An administrator writes the reason, and the event is marked "no evidence" |

- Only an administrator may book a released TrxID again. A collector sees "Ask the office".
- The amount must equal the released amount.
- The screen shows the earlier customer, receipt and void reason first.
- bKash may offer a lookup by TrxID. The panel has no code for it, and it was not checked whether this account may use it.

### 8.7 Staying consistent

The claim and the money commit together. A nightly check lists booked rows without a claim, claims without a booked row, SMS left in `working`, and
payments `pending` for more than 3 days. It also runs V1-V4 (9.4) and lists request keys without a result. It reports only and changes nothing.

---

## 9. Payment type-wise void and reversal matrix

### 9.1 What each payment type touches, and what undoes it today [Confirmed]

| # | Payment type | Writes | Undone today by | What goes wrong today |
|---|---|---|---|---|
| P1 | Added on the Payments page (`mod_accounting.py:138`) | `payments` only | Delete | Record is gone |
| P2 | Charge marked paid (`mod_subs.py:893`, `mod_extras.py:353`) | Charge, `payments` | Mass Status > unpaid, or Delete | Found by note text; Delete leaves the charge paid |
| P3 | Renew, cash or other (`app.py:1143`) | Expiry, `payments`, seller cost, upline profit, RADIUS | Revert, or Delete | Revert deletes the row. Delete undoes nothing else (C2) |
| P4 | Renew or Activation from balance | As P3, and balance, `sub_ledger` | Revert, or Delete | Same |
| P5 | Activation, also Mass Activation, with extra or missing money (`mod_subs.py:491`) | As P4 | Revert, or Delete | Same |
| P6 | Auto renew (`maintenance.py:254-339`) | As P4, seller **receives** the profit | Revert, or Delete | Same |
| P7 | Free custom expiry (`mod_subs.py:779`) | Expiry, `payments` with 0, seller cost | Revert, or Delete | Same |
| P8 | Renew from the list (`app.py:1395`) | As P3, many customers | Revert one by one | Same |
| P9 | Collection (`mod_collect.py:422`) | `collections`, and P3, P2 and balance | Void (administrator) | C1, C3, C5, C6 |
| P10 | Portal bKash renewal (`bkash.py:269`) | As P3, and **+ amount to the seller** | Revert, or Delete | Seller keeps the credit, the customer's money is gone (E3) |
| P11 | bKash SMS renewal (`mod_bksms.py:199`) | As P10 | Revert, or Delete | Same (E3) |
| P12 | bKash SMS to balance (`mod_bksms.py:183`) | Balance, `sub_ledger`, + amount to the seller. **No `payments` row** | **Nothing** | Not reversible (E14): `subscriber_ledger_reverse()` accepts only `kind = 'topup'` (`mod_subview.py:323`), which this line does not have |
| P13 | Seller top-up by bKash (`bkash.py:332`) | Person's balance, `user_ledger` | Recharge correction | E2 |
| P14 | Recharge by hand (`mod_bkash_report.py:215`) | Same | Recharge correction | E2 |
| P15 | Add Balance, Mass Payment (`mod_subview.py:263`, `mod_subs.py:683`) | Balance, `sub_ledger`; from a seller also their balance | Reverse (administrator) | Original line is kept. **Right** |
| P16 | User balance, seller to seller (`mod_people.py:208`, `974`) | One or two balances, `user_ledger` | Correction for company recharges; otherwise an opposite entry | No link to the original |
| P17 | Cash deposit (`mod_collect.py:563`) | `collection_deposits` | Reject, only while it waits | A confirmed deposit cannot be undone |

The seller credit of P10-P12 is written as a bKash recharge (`bkash.py:323`, `mod_bksms.py:178`). It therefore also appears in Cashflow as "User Balance
Topup" (`mod_accounting.py:207`), and the office can take it back there by hand. **That is today's only remedy for E3 and E14.**

### 9.2 What a void must do, per type [Proposed]

"-" = not touched. Every "back" is one opposite ledger line. Existing lines are never edited.

| # | Original | Customer balance | Charge | Expiry, RADIUS | Cash, bKash | Seller cost and credit | Upline profit | Approval |
|---|---|---|---|---|---|---|---|---|
| P1 | Marked void | - | - | - | Leaves revenue | - | - | By rule 9.5 |
| P2 | Marked void | - | Unpaid again | - | Leaves revenue | - | - | By rule |
| P3 | Marked void | - | - | Back, RADIUS rewritten | Leaves revenue | Cost back | Taken back | By rule |
| P4 | Marked void | Price back | - | Back | No new cash effect | Cost back | Taken back | By rule |
| P5 | Marked void | Extra taken off, or shortfall back | - | Back | Leaves revenue | Cost back | Taken back | By rule |
| P6 | Marked void | Price back | - | Back | No new cash effect | Profit taken back, no cost (`cost_paid = 0`) | Taken back | By rule |
| P7 | Marked void | - | - | Back | None | Cost back | Taken back | By rule |
| P8 | As P3, one customer at a time | - | - | Back | Leaves revenue | Cost back | Taken back | By rule |
| P9 | Receipt **and** its payments marked void together | Net of the receipt | Its own charges, by id | Back | Collector's cash in hand falls | Cost back | Taken back | By rule. From Payments it is refused and sent to the receipt |
| P10, P11 | Marked void | **Full amount added** (question 3) | - | Back | bKash money stays received | Cost back, then the credit moved as question 3 decides | Taken back | **Always** |
| P12 | Ledger line marked reversed | Amount taken off | - | - | bKash money stays received, claim stays booked, then names the right customer (question 16) | Credit taken back | - | **Always** |
| P13, P14 | Correction line (exists) | - | - | - | Leaves Cashflow | Balance back | - | By rule |
| P15 | As today | Back | - | - | - | Back to the giver | - | Administrator, as today |
| P16 | New opposite entry that names the original | - | - | - | By method | Both sides together | - | By rule |
| P17 | New opposite entry | - | - | - | Cash in hand rises again | - | - | **Always** |

### 9.3 The eleven areas

| Area | Today [Confirmed] | Design [Proposed] | Cannot be confirmed |
|---|---|---|---|
| **Original payment** | Deleted in 4 places: `mod_accounting.py:181`, `mod_collect.py:755`, `mod_extras.py:201`, `365` | Never deleted. Only `voided_at` and `void_id` are filled in | |
| **Customer balance** | Revert and Void give it back with a ledger line. Delete does not | Same, always one line per change, refused if already spent | |
| **Charges** | Matched by **name** (`mod_collect.py:753`; C5) | By `payments.charge_id`. A paid charge cannot be deleted | Old payments without a link |
| **Subscription** | Back only if nothing changed since, within 48 hours (`mod_extras.py:149-154`) | Same rule. Administrators may go past 48 hours, never past a later renewal | Whether customers used the days. Not charged |
| **Cash, bank, bKash** | **There are no such accounts.** Only a `method` word on each row, plus collectors' cash in hand, calculated in `cash_in_hand()` (`mod_collect.py:98`) | No change | Real balances of the bKash wallet, bank and cash box |
| **Ledger** | Three single-entry lists: `sub_ledger`, `user_ledger`, `expenses`. **No journal, no debit and credit pairs** | One opposite line per change, named by id on both sides (9.4) | Whether an outside accounting system is used |
| **Reseller** | Cost refunded, bKash credit forgotten (E3) | Both settled in the same transaction | What was agreed with resellers (question 3) |
| **Staff** | Seller and upline profit in `payment_credits`. **Commission for staff or collectors is not built** (`settings_partners.html:12`) | Profit taken back by an opposite line. `payment_credits` rows stay (Revert deletes them today, `mod_extras.py:200`) | Commission paid outside the panel |
| **RADIUS** | Rewritten in the same transaction, disconnect queued (`mod_extras.py:204-210`) | Same, and errors no longer hidden (E6) | Whether the router really disconnects |
| **Notifications** | "Payment received" is sent. Nothing is sent on a void | Optional "payment cancelled" message (question 18). Sent ones cannot be recalled | Delivery |
| **Audit** | Username and amount. Erased after 365 days (`maintenance.py:743`) | `payment_voids` and its lines, `void_requests`, `void_approvals`: who asked, who approved, when, why, every amount and ledger line. Never erased, and kept through a restore | |

### 9.4 The void record [Proposed, never run]

**Design 2 of revision 2 stays** (comparison in Appendix F): the original row is kept and a separate void record is added. One void can touch several
payments and several ledgers, so there is one header and one row for each thing it touched.

```sql
CREATE TABLE IF NOT EXISTS payment_voids (          -- one row per void. Never purged
  id                      INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  void_type               VARCHAR(8)   NOT NULL,    -- P1 ... P17
  original_payment_id     INT UNSIGNED NULL,        -- exactly one of these five is filled
  original_collection_id  INT UNSIGNED NULL,
  original_sub_ledger_id  INT UNSIGNED NULL,
  original_user_ledger_id INT UNSIGNED NULL,
  original_deposit_id     INT UNSIGNED NULL,
  subscriber_id           INT UNSIGNED NULL,
  amount                  DECIMAL(12,2) NOT NULL,
  customer_change         DECIMAL(12,2) NOT NULL DEFAULT 0,   -- must equal the sum of the lines
  seller_change           DECIMAL(12,2) NOT NULL DEFAULT 0,
  upline_change           DECIMAL(12,2) NOT NULL DEFAULT 0,
  original_expiry         DATE NULL,                -- before the void
  original_expiry_time    VARCHAR(5) NULL,
  original_status         VARCHAR(16) NULL,
  original_plan_id        INT UNSIGNED NULL,
  reversed_expiry         DATE NULL,                -- after the void
  reversed_expiry_time    VARCHAR(5) NULL,
  reversed_status         VARCHAR(16) NULL,
  reversed_plan_id        INT UNSIGNED NULL,
  links_complete          TINYINT(1) NOT NULL,      -- 0: an old payment, its ledger lines were found by note text
  reason                  VARCHAR(255) NOT NULL,
  approval_mode           VARCHAR(16)  NOT NULL,    -- not_required / second_person / owner_exception
  policy_id               INT UNSIGNED NULL,        -- approval_policies: the rule used, when approval was needed
  void_request_id         INT UNSIGNED NULL,
  approval_id             INT UNSIGNED NULL,
  done_by_id              INT UNSIGNED NOT NULL,
  done_by                 VARCHAR(64)  NOT NULL,
  op_key                  CHAR(32)     NOT NULL,    -- 5.5
  restore_id              INT UNSIGNED NOT NULL DEFAULT 0,   -- 0: in force. Else the restore that undid it (11.3)
  created_at              DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uq_payment    (original_payment_id, restore_id),
  UNIQUE KEY uq_collection (original_collection_id, restore_id),
  UNIQUE KEY uq_sub_line   (original_sub_ledger_id, restore_id),
  UNIQUE KEY uq_user_line  (original_user_ledger_id, restore_id),
  UNIQUE KEY uq_deposit    (original_deposit_id, restore_id),
  UNIQUE KEY uq_approval   (approval_id),           -- one approval, one void
  CONSTRAINT chk_one_original CHECK ((original_payment_id IS NOT NULL) + (original_collection_id IS NOT NULL)
    + (original_sub_ledger_id IS NOT NULL) + (original_user_ledger_id IS NOT NULL) + (original_deposit_id IS NOT NULL) = 1),
  CONSTRAINT chk_approval CHECK ((approval_mode = 'second_person') = (void_request_id IS NOT NULL AND approval_id IS NOT NULL))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS payment_void_lines (     -- one row per thing the void touched. Never purged
  id                      INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  void_id                 INT UNSIGNED NOT NULL,
  line_type               VARCHAR(16)  NOT NULL,    -- payment / charge / customer / reseller / upline / deposit / claim
  payment_id              INT UNSIGNED NULL,        -- payment: the payment now marked void
  charge_id               INT UNSIGNED NULL,        -- charge: unpaid again
  credit_id               INT UNSIGNED NULL,        -- upline: the payment_credits row taken back
  original_sub_ledger_id  INT UNSIGNED NULL,        -- customer: the line being reversed
  reversal_sub_ledger_id  INT UNSIGNED NULL,        -- customer: the new opposite line
  original_user_ledger_id INT UNSIGNED NULL,        -- reseller, upline: the line being reversed
  reversal_user_ledger_id INT UNSIGNED NULL,        -- reseller, upline: the new opposite line
  reversal_deposit_id     INT UNSIGNED NULL,        -- deposit: the new opposite entry
  claim_event_id          BIGINT UNSIGNED NULL,     -- claim: the released or moved TrxID
  user_id                 INT UNSIGNED NULL,        -- whose balance, for reseller and upline
  amount                  DECIMAL(12,2) NOT NULL DEFAULT 0,
  restore_id              INT UNSIGNED NOT NULL DEFAULT 0,
  KEY idx_void (void_id),
  UNIQUE KEY uq_payment  (payment_id, restore_id),  -- a payment is void once, by itself or through its receipt
  UNIQUE KEY uq_credit   (credit_id, restore_id),
  UNIQUE KEY uq_rev_sub  (reversal_sub_ledger_id),
  UNIQUE KEY uq_rev_user (reversal_user_ledger_id),
  CONSTRAINT chk_payment  CHECK ((line_type = 'payment')  = (payment_id IS NOT NULL)),
  CONSTRAINT chk_customer CHECK ((line_type = 'customer') = (reversal_sub_ledger_id IS NOT NULL)),
  CONSTRAINT chk_seller   CHECK ((line_type IN ('reseller', 'upline')) = (reversal_user_ledger_id IS NOT NULL))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
```

**Where each requested reference is kept**

| Reference | Column | Empty when |
|---|---|---|
| Original payment | `payment_voids.original_payment_id`, and one `payment` line for **every** payment of a receipt | The void is of a receipt, ledger line or deposit |
| Original collection | `original_collection_id` | The void is not of a receipt |
| Reversal ledger line | `reversal_sub_ledger_id`, `reversal_user_ledger_id` | That balance did not change |
| Customer ledger | `original_sub_ledger_id` and `reversal_sub_ledger_id` on the `customer` line | Paid in cash, nothing taken from the balance |
| Reseller ledger | Same two columns for users, on the `reseller` line. Two lines for bKash: cost and credit | Office customer |
| Upline ledger | One `upline` line for each person above, with `credit_id` | Nobody above earned a profit |
| Original and reversed expiry | `original_expiry`, `reversed_expiry`, with time, status and package | The void does not change the package |
| Void request, approval | `void_request_id`, `approval_id` | No approval was needed, or the owner's exception was used |

The text field `detail` is gone. `reason` is what the person typed, and the panel never reads facts from it. A transfer between two people (P16) names the giver's line in the
header, and both sides in the lines.

**No foreign keys.** The panel has none. They would add locks on other tables that 4.1 does not cover. Test J and the nightly check do this work.

**Links that must exist before a void can use them** (release 3)

| Table | New columns | Note |
|---|---|---|
| `payments` | `collection_id`, `charge_id`, `voided_at`, `void_id` | |
| `sub_ledger`, `user_ledger` | `payment_id`, `source`, `source_id`, `void_id` | `source` as in `trx_claims`. `user_ledger.ref_id` is already used for corrections (`mod_accounting.py:387`) and keeps that meaning |

- Today the ledger line is written **before** its payment exists (`activate_one()`, `mod_subs.py:544`, then `do_renew()`). So the line numbers are collected,
  and `payment_id` is filled in at the end of the same transaction. After a retry the list must start empty (5.4).
- **Existing lines get no links.** Guessing them from notes would invent evidence. A void of an old payment searches the notes, saves what it
  found with `links_complete = 0`, and is refused if the amounts do not add up.
- Payments deleted before release 4 cannot be brought back. Receipts voided before it have no `payment_voids` row. The check lists them as "old", not as an error.

| Must be guaranteed | How |
|---|---|
| The original is not deleted | All four `DELETE FROM payments` and the `DELETE FROM payment_credits` (`mod_extras.py:200`) are removed. A test fails if one appears again |
| A separate record | One `payment_voids` row per void, with its lines |
| Opposite ledger entries | Each balance change writes one ledger line **and** one void line that names it, in the same transaction |
| Reversed only once | The customer row is locked; `UPDATE payments SET voided_at = NOW(), void_id = ? WHERE id = ? AND voided_at IS NULL` must change one row; the unique keys refuse a second header or line |
| Partial failure can be retried | One transaction, with a request key (5.5). Any error undoes all of it. Messages and the disconnect are queue rows in the same transaction |
| Permission | `inv.reverse` and a reason of at least 3 characters. Never sellers or collectors |
| Second person | 9.5 |
| Evidence is kept | `payments`, `payment_credits`, claims, events, reviews, requests, approvals and voids are never purged. Restores: 11.3 |

**Refused, always:** already void; a later renewal, charge or refund depends on it, and it is named; the customer has spent the money; the links needed
to undo it are missing (this closes C1); the customer or the paying person was deleted (E15).

**Queries for the nightly check** (never run). Each must return no row:

```sql
-- V1. Header and lines do not add up
SELECT v.id FROM payment_voids v LEFT JOIN payment_void_lines l ON l.void_id = v.id GROUP BY v.id
HAVING MAX(v.customer_change) <> COALESCE(SUM(CASE WHEN l.line_type = 'customer' THEN l.amount END), 0)
    OR MAX(v.seller_change)   <> COALESCE(SUM(CASE WHEN l.line_type = 'reseller' THEN l.amount END), 0)
    OR MAX(v.upline_change)   <> COALESCE(SUM(CASE WHEN l.line_type = 'upline'   THEN l.amount END), 0);

-- V2. A void line names a ledger line that is missing, has another amount or belongs to someone else
SELECT l.id FROM payment_void_lines l JOIN payment_voids v ON v.id = l.void_id
  LEFT JOIN sub_ledger s ON s.id = l.reversal_sub_ledger_id LEFT JOIN user_ledger u ON u.id = l.reversal_user_ledger_id
 WHERE l.restore_id = 0
   AND ((l.line_type = 'customer' AND (s.id IS NULL OR s.amount <> l.amount OR s.subscriber_id <> v.subscriber_id))
     OR (l.line_type IN ('reseller', 'upline') AND (u.id IS NULL OR u.amount <> l.amount OR u.user_id <> l.user_id)));

-- V3. Marked void without a void record, or a void record whose payment is not marked
SELECT p.id FROM payments p LEFT JOIN payment_void_lines l ON l.payment_id = p.id AND l.restore_id = 0
 WHERE p.voided_at IS NOT NULL AND (l.id IS NULL OR p.void_id IS NULL OR l.void_id <> p.void_id)
UNION ALL
SELECT l.payment_id FROM payment_void_lines l LEFT JOIN payments p ON p.id = l.payment_id
 WHERE l.line_type = 'payment' AND l.restore_id = 0 AND (p.id IS NULL OR p.voided_at IS NULL);

-- V4. A ledger line that says it belongs to a void, which the void does not know
SELECT 'sub_ledger' AS t, s.id FROM sub_ledger s LEFT JOIN payment_void_lines l ON l.reversal_sub_ledger_id = s.id
 WHERE s.void_id IS NOT NULL AND (l.id IS NULL OR l.void_id <> s.void_id)
UNION ALL
SELECT 'user_ledger', u.id FROM user_ledger u LEFT JOIN payment_void_lines l ON l.reversal_user_ledger_id = u.id
 WHERE u.void_id IS NOT NULL AND (l.id IS NULL OR l.void_id <> u.void_id);
```

**Two releases, so that a rollback is safe:** release 3 adds the columns, the view `payments_live` and switches the readers. No payment can be void yet, so
every total must be identical. Release 4 turns void on. From then on the code may go back to release 3, but **not further**.

### 9.5 Second-person approval [Proposed, question 15]

Today nothing in the panel asks a second person before a payment is undone. The only similar step is confirming a cash deposit.

**When it is needed**

- bKash money (P10-P12), and a confirmed deposit (P17)
- A collector's receipt or a recharge paid by bKash (P9, P13, P14), until question 27 is answered
- A payment older than 48 hours, or from an earlier month
- An amount above the owner's limit (question 4)
- A void that would leave a seller's balance below 0

```sql
CREATE TABLE IF NOT EXISTS approval_policies (      -- only ever added to. The newest row is in force
  id           INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  mode         VARCHAR(16)  NOT NULL,               -- second_person / owner_exception
  amount_limit DECIMAL(12,2) NULL,
  valid_until  DATE NULL,                           -- required for owner_exception
  decided_by   VARCHAR(64)  NOT NULL,               -- the owner's name
  reason       VARCHAR(255) NOT NULL,
  created_at   DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS void_requests (          -- never purged
  id              INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  target_kind     VARCHAR(16)  NOT NULL,            -- payment / collection / sub_ledger / user_ledger / deposit
  target_id       INT UNSIGNED NOT NULL,
  seen_amount     DECIMAL(12,2) NOT NULL,           -- what the requester saw. If it has changed, the approval is refused
  seen_expiry     DATE NULL,
  reason          VARCHAR(255) NOT NULL,
  requested_by_id INT UNSIGNED NOT NULL,
  requested_by    VARCHAR(64)  NOT NULL,
  requested_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  state           VARCHAR(12)  NOT NULL DEFAULT 'waiting',   -- waiting / done / refused / expired / lost
  KEY idx_state (state, requested_at),
  KEY idx_target (target_kind, target_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS void_approvals (         -- the decision. Only ever added to
  id            INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  request_id    INT UNSIGNED NOT NULL,
  decision      VARCHAR(10)  NOT NULL,              -- approved / refused
  decided_by_id INT UNSIGNED NOT NULL,
  decided_by    VARCHAR(64)  NOT NULL,
  assignment_id INT UNSIGNED NOT NULL,              -- the appointment used (9.5.1)
  reason        VARCHAR(255) NOT NULL DEFAULT '',
  decided_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uq_request (request_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
```

**How it works**

1. The first person sends a request with a reason. **No money moves.**
2. A second person opens it, sees the payment, the effect and the reason, and approves or refuses.
3. Approving books the void **in the same transaction** as the approval row. So there is never an approved request that was not carried out.
4. Everything is checked again under the locks (4.1). If the amount or expiry has changed, it is refused and a new request is needed.
5. A request not decided in 7 days expires.

**Who may approve:** a different signed-in account, with its own permission (`inv.approve`, new), **appointed by the owner** (9.5.1), and not the person who received the original payment. An
administrator signed in **as** someone else (`real_uid`, `mod_people.py:1367`) counts as the administrator, so one person cannot play both parts that way.

**A Telegram, SMS or app message is not an approval.** It only tells someone that a request is waiting. Nobody has to read it, nobody has agreed, and no
waiting time changes that. No message or timer may ever approve a void.

**If there is only one administrator.** How many there are is Unknown. Until the owner decides, the risky voids are **closed**: the request can
be made, but nobody can approve it. The panel must not choose one of these by itself:

| Option | What it means | Verdict |
|---|---|---|
| **A. Name a second person** | The owner appoints someone else (9.5.1), who does not need to be an administrator | **Recommended.** The only option that is a second-person approval |
| B. Owner's exception | The owner allows one person to void alone, up to an amount and until a date, in `approval_policies`. Saved as `owner_exception`, with `approval_id` empty. **Never shown as approved** | Possible, weaker. The owner accepts the risk in writing |
| C. Keep them closed | The case is settled by an ordinary correction outside this feature | Safe, slower. **This is the state until the owner chooses** |

**What the panel cannot prove:** that two accounts are two people. An administrator can create a second account. New accounts therefore cannot approve for
their first 7 days, and the list of voids shows both names. This makes it visible, not impossible.

#### 9.5.1 Who does what [Proposed, names from the owner]

**An account is not a person.** The panel checks accounts. Only the owner can make sure there are two people behind them.

| Duty | May | May **not** | Who |
|---|---|---|---|
| **Owner** | Appoint and end appointments, set limits, accept exceptions in writing | Hand this duty to the person being checked | Owner, to be named |
| **Requester** | Ask for a void, with a reason and proof (receipt, SMS, bKash statement) | Approve it, whatever role they have | Office staff |
| **Approver** | Look at the proof **outside the request**, for example in the bKash statement, then approve or refuse | Request, take the money, or change accounts and permissions | **To be named: a second real person** |
| **Deputy approver** | Same, when the approver is away | Same | To be named. Without one, the request waits |
| **Administrator** | Run the panel and create accounts | Appoint an approver, or approve only because they are administrator | Office |
| **Restore operator** | Start a restore, as root on the server | Check the result, or clear the list of lost bookings alone | To be named (question 25) |
| **Restore checker** | Read the result, then allow payments to open | Be the restore operator | To be named (question 25) |
| **Person for lost bookings** | Enter them again, or write why not | Be the one who took that money | To be named (question 19) |
| **Key holders** | Keep the copies of the keys outside the server (16.4) | Keep them next to a backup or archive | To be named (question 22) |

One person may have more than one duty, but **never both sides of the same void**: requester and approver, or receiver of the money and approver.

**Appointment, not only a permission.** `inv.approve` alone is not enough. The account must also have a valid row here:

```sql
CREATE TABLE IF NOT EXISTS approver_assignments (   -- only ever added to. Ending one adds a row with active = 0
  id             INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  user_id        INT UNSIGNED NOT NULL,             -- the account
  person_name    VARCHAR(100) NOT NULL,             -- the real person
  duty           VARCHAR(16)  NOT NULL,             -- approver / deputy
  active         TINYINT(1)   NOT NULL DEFAULT 1,
  valid_until    DATE NOT NULL,                     -- at most one year, then the owner confirms again
  appointed_by   VARCHAR(100) NOT NULL,             -- the owner
  document_ref   VARCHAR(128) NOT NULL,             -- where the signed appointment is kept
  entered_by     VARCHAR(64)  NOT NULL,
  created_at     DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_user (user_id, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
```

`void_approvals` keeps the number of the appointment used (`assignment_id`), so it can be seen later under whose authority it was done.

**Rules that make it work in practice**

- The approver has their own phone and password, and the second sign-in step is **required** for them (the panel has one, `login_2fa()`, `app.py:457`).
- Passwords are not shared. A shared password ends the appointment.
- Each new appointment is reported to the owner directly. This is a message, not an approval.
- **Once a month the owner reads** the list of voids, approvals and new appointments, and compares a few with the bKash statement. This is the only check on someone who controls
  both accounts.
- When the approver leaves: end the appointment the same day. Waiting requests keep waiting.

**What stays true:** an administrator with full access to the server can go around all of this. The panel can make it visible, not impossible.

---

## 10. Accounting impact analysis

| Record | Releases 1a, 1b locking | Release 2a registry | Releases 3, 4 links and void |
|---|---|---|---|
| Customer balance, expiry | No more double changes | No more double credit | Void always undoes the renewal, or refuses |
| Receipts | Second request refused | Duplicate TrxID refused | Cannot be "void" with the renewal left in place |
| Payments and revenue | No duplicate charge payments | No duplicate renewals | Voided rows leave revenue but are kept |
| Seller balance and profit | Corrections applied once | No double credit | Cost, credit and profit all settled |
| Collector cash in hand | Deposits cannot exceed cash | No change | Follows the receipt, not the payment |
| Cashflow | Corrections applied once | No double recharge | bKash credits taken back show as corrections |
| Past months | No change | No change | A void **today** changes that month's revenue, as deleting does now (question 5) |
| Receipts already printed | No change | No change | Stay readable, marked VOID |
| Existing history | **Not changed** | **Not changed** | **Not changed** |

Release 1c (request keys) changes no amount: it only stops the same form from booking twice. The restore tool (0b) changes nothing until someone restores. Then the balances are those of the backup, and every later booking is listed.

Nothing in this plan corrects old money automatically. Old errors are listed, and the office decides.

**bKash money of a reseller's customer is counted in two places today** [Confirmed]: as a payment in revenue, and as "User Balance Topup" in Cashflow
(`mod_accounting.py:207`). They are separate reports, so this is not an error by itself. But nobody should add the two together, and a void must
change both.

---

## 11. Backup and restore risk

### 11.1 Can the backup be trusted?

| Backup | Checks the dump | Leaves out | Status |
|---|---|---|---|
| `update.sh:101-127` | **Weak.** The group ends with `true` (line 118), so the dump's error is lost. `gzip -t` checks only the compression | The rows of 6 history tables, including `gateway_logs` (line 34) | Partially confirmed (E7) |
| Panel and nightly (`backuplib.py:182-210`) | Exit code **and** the "Dump completed" marker | Nothing | Confirmed from code. The suite uses a fake dump |

**Fix for E7:** stop on the dump's own error, and look for the end marker of **both** dumps. It must go out first (step 0).

### 11.2 What a restore does today

| Point | Status |
|---|---|
| A restore with the panel's own code works on this database | **Unverified.** No test calls `load_dump()` |
| Tables **in** the file are replaced. Everything saved after the backup disappears from them, evidence included | Confirmed from code (`load_dump()`, `backuplib.py:240-257`) |
| Tables **not in** the file keep their newer rows, which then name payments that no longer exist (E12) | Confirmed from code |
| The panel, maintenance and SMS service **keep running and booking** during the restore (E19) | Confirmed from code: `job_restore()` (`backuplib.py:723-770`) stops nothing |
| A safety copy is made first, and put back if the restore fails (`backuplib.py:732-751`) | Confirmed from code, not run |
| Only the newest 3 safety copies are kept (E20) | Confirmed from code (`prune_local()`, `backuplib.py:265`) |
| Numbers are used again after a restore (E21) | Receipt numbers come from the row number: confirmed (`mod_collect.py:442`). That the counter goes back: Inferred |
| Migrations missing from the backup run again (`backuplib.py:450-461`) | Confirmed from code. So 0007 and later must be safe on data that already has the tables |
| The time a restore takes | Unknown |

**Why numbers matter.** Receipt CR-000501 is printed, then a backup from the day before is restored. The next collection, for another customer, can
become CR-000501 again. Every kept record that names "payment 501" or "collection 501" would then describe the wrong customer.

### 11.3 Restore rule for each table [Proposed]

**Three rules for all of them**

1. **No evidence table is ever emptied.** A row is kept, or marked as undone by the restore.
2. **Before anything is loaded, the rows are copied out** of the database and the copy is checked by row count and checksum. If the check fails, the
   restore does not start.
3. **Row numbers never go back.** After loading, each table's counter is set above the highest number used before the restore.

| Table | Kind | After the restore | Never |
|---|---|---|---|
| `trx_claims` | Current state, can be worked out again | Compare with the four source tables. Booked source without a claim: add it. **Claim without a booked source: `released`,** so only an administrator can book it again (8.6). `blocked` stays blocked. Each change adds an event | Free a TrxID silently |
| `trx_claim_events` | History, only added to | Put newer rows back with their old numbers, then add `lost` events | Change or remove a row |
| `trx_reviews` | Cases with a decision | Put newer cases back. A case **decided** after the backup: keep the decision, name and date in the archive, and open it again, because the booking that settled it may be gone | Lose a decision, or treat it as still carried out |
| `op_requests` | Protection against double booking | Put newer keys back. If the result no longer exists: `lost`. An old form is refused in any case, because `session_epoch` has changed (5.5) | Delete a key because of the restore, or open a missing result. The normal 30 days of 5.5 still apply |
| `payment_voids`, `payment_void_lines` | History tied to money | Put newer rows back. If the payment is **not void any more**, or is gone: set `restore_id`. The void is then history, not in force, and the payment can be voided again | Void a payment again automatically |
| `void_requests` | Work waiting for a person | Put newer rows back. **Every `waiting` request becomes `expired`.** A `done` request whose void was undone becomes `lost` | Carry out an approval given before the restore |
| `void_approvals`, `approval_policies`, `approver_assignments` | Decisions, only added to | Put newer rows back with their old numbers | Reuse an approval. `uq_approval` and `uq_request` prevent it |
| `audit_log` (exists) | History, only added to | Put newer rows back. Today they are lost | |
| `payments`, `payment_credits`, `sub_charges`, `collections`, `topups`, `portal_payments`, `sms_payments`, both ledgers, deposits (exist) | The money itself | **Stay as in the backup.** Newer and changed rows go to the archive, and newer bookings to the list of lost bookings (11.4) | Put back automatically: balances and expiry would not match |
| `subscribers`, `panel_admins` (balances and expiry are here), `expenses`, packages, routers, RADIUS rows (exist) | What the money belongs to | **Stay as in the backup.** Newer and changed rows go to the archive. Added customers, staff, packages and routers are listed first (16.2) | Give the number of a lost customer to a new one |
| `outbox`, `coa_queue` (exist) | Work waiting to be done | Not sent again (16.2, E24) | Run by themselves |

**Whether the table is in the backup makes no difference:** the copy is made first in both cases, and the result must be the same. Test H checks both.

```sql
CREATE TABLE IF NOT EXISTS restore_runs (           -- one row per restore. Never purged
  id            INT UNSIGNED NOT NULL PRIMARY KEY,  -- given by the restore tool, not by the database
  backup_name   VARCHAR(160) NOT NULL,
  safety_copy   VARCHAR(160) NOT NULL,
  archive_name  VARCHAR(160) NOT NULL,
  archive_sha   CHAR(64)     NOT NULL,
  row_counts    TEXT         NOT NULL,              -- rows and highest number of each table
  offsite_place VARCHAR(160) NOT NULL,              -- where the second copy is (11.4.2)
  offsite_checked_at DATETIME NULL,                 -- when it was read back and compared
  evidence_state VARCHAR(12) NOT NULL DEFAULT 'complete',   -- complete / incomplete
  key_id        CHAR(16)     NOT NULL,              -- which key opens the archive (16.4)
  offsite_exception VARCHAR(255) NULL,              -- the owner's written yes, if there was no off-site copy
  started_by    VARCHAR(64)  NOT NULL,
  reason        VARCHAR(255) NOT NULL,
  started_at    DATETIME NOT NULL,
  reconciled_at DATETIME NULL,                      -- R1-R10 of 16.2 passed
  checked_by    VARCHAR(64)  NULL,                  -- the second person, not started_by
  opened_by     VARCHAR(64)  NULL,                  -- who allowed payments again, and when
  opened_at     DATETIME NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS restore_archive (        -- rows as they were before the restore. Never purged
  restore_id    INT UNSIGNED NOT NULL,
  table_name    VARCHAR(64)  NOT NULL,
  row_key       VARCHAR(64)  NOT NULL,              -- the row's id, or key and item for op_requests
  why           VARCHAR(12)  NOT NULL,              -- newer / changed
  row_json      LONGTEXT     NOT NULL,
  handled_by    VARCHAR(64)  NULL,                  -- for lost bookings (11.4)
  handled_at    DATETIME NULL,
  handled_how   VARCHAR(255) NULL,
  PRIMARY KEY (restore_id, table_name, row_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
```

These two tables have the same problem as the others: a restore replaces them. So they are in the copy too, and **the copy is a file outside the database.**
That file is the evidence until everything is back. `prune_local()` must never remove it, nor the safety copy that belongs to it.

### 11.4 Restore procedure [Proposed]

**The complete sequence is in 16.2.** It replaces the eight steps of correction 4.1 (kept in Appendix K), because those left the services running and trusted the connection list to
find old code. That was not safe (16.5).

**The list of lost bookings.** The money was really received, so each row needs a person: enter it again, or write why not. A bKash TrxID on the list
can only be booked again by an administrator (8.6), so a customer cannot use it twice. A lost portal payment is not found again by the background check, because its
row is gone. The office looks it up in the bKash statement by its payment number, which is on the list. But a payment that was already waiting in the backup **is** found again: do not enter it by hand (16.2, E25).
The list also shows every unfinished bKash payment started after the backup.

**Every restore must go through this tool.** Loading a file by hand as root, for example the copy made by `update.sh`, skips all of it.

**What no rule here can save:** if the server or disk is lost, everything after the last copy kept **elsewhere** is gone, evidence included. Nothing in `install.sh`
turns on the database's binary log. How often copies leave the server in production is Unknown.

**Restore, request keys and voids together**

| Situation | Request key | Claim | Void | Money |
|---|---|---|---|---|
| Payment booked **after** the backup | `lost`: the old form is refused | `released`, administrator only | None | On the list |
| Payment before, voided **after** the backup | `lost` | Booked again, as its source says | Kept, `restore_id` set, not in force | Payment counts again. Shown to the office |
| Payment and void both before the backup | Unchanged | Unchanged | In force | Unchanged |
| Request waiting when the backup was made | Unchanged | Unchanged | Request `expired` | Unchanged |
| Approved **after** the backup | `lost` | As the source says | Approval kept, cannot be used again | Payment counts again |
| The same backup restored twice | Same result as once | Same | `restore_id` of the first run stays | Same |
| Code rolled back, database untouched | Kept, not used by older code | Kept | Kept. Not below release 3 | Unchanged |

**Restore check, before step 1c and again before steps 2a and 4**

1. Make a full backup from the panel's Backup page.
2. Restore it on a **separate** server or a test database, **never over production**.
3. Compare the row counts and sums of `payments`, `collections`, `topups`, `portal_payments`, `sms_payments`, `sub_ledger` and `user_ledger`,
   and the total balance of customers and users.
4. Open one receipt and one customer page on the copy.
5. On the copy, book a payment, restore the same backup again, and check every row of 11.3 that exists by then.
6. Write down the date, the file name, the time it took and the result.

#### 11.4.1 Closing payments safely [Proposed]

**Why a file alone is not enough.** A request reads "open", then the file changes to "closed", then the request commits. This was tried with a small program on temporary files, without
panel code or a database: 8 processes, 100 rounds. With the file alone, work was finished **after** closing in 100 of 100 rounds. With the lock below, in 0 of 100.
*(This supports the idea. It does not test the panel.)*

**Two files in `/var/lib/isp-panel`, on the server's own disk**

| File | Use |
|---|---|
| `money.state` | Says `open`, or `closed` with the restore's number. Replaced in one step, never edited |
| `money.lock` | Never replaced. Every unit of work holds it **shared**. The restore takes it **alone** |

**Every unit of work** (a web request, one maintenance step, one round of a service):

1. Take `money.lock` shared. 2. **Only then** read `money.state`. 3. Work only if it says exactly `open`. 4. Commit or roll back. 5. Let go of the lock.

**The restore** (the part about the lock; the whole sequence is in 16.2)**:**

1. Write `closed`, make sure it is on the disk, and read it back. If that fails, stop: nothing has changed.
2. Ask for `money.lock` alone, for at most 10 minutes. Work that had started finishes first. New work sees `closed`. If it takes longer, set `open` again and stop.
3. The services have already been stopped and the database account locked (16.2, steps 2-4), so the lock must be free at once. The connection list is a check, not the proof.
4. Keep the lock until the reconciliation has passed, or the old data is back.

| Question | Answer |
|---|---|
| **Can a transaction that started just before closing commit afterwards?** | It can commit **before** the restore gets the lock, and is then in the safety copy. Never after: the restore does not get the lock while one is running |
| **Do all workers check it?** | They cannot avoid it: the panel's connection function, `db.connect()` (`db.py:73`), refuses without the lock, and the cursor that guards 5.1 refuses to run a statement without it. A test fails if any file connects in another way |
| **Are all connections really finished?** | Yes, because the services are stopped and the account is locked first. The lock and the connection list then confirm it. The list alone would miss old code that has no connection at that moment (16.2) |
| **The file is missing, unreadable, empty or damaged** | **Closed.** Only the exact word `open` opens. The same if the lock file is missing or cannot be locked |
| **Restart or power cut during the restore** | The lock is gone, but the file still says `closed`, so nothing opens by itself. Only the restore tool writes `open`: at step 14 of 16.2, or earlier when it stops and the old data is whole |
| **Something was forgotten open or closed** | Closed for more than 30 minutes sends a message to the administrators |

**Who must follow the rule**

| # | Entry point | Connects through | Note |
|---|---|---|---|
| 1 | Panel pages | `db.connect()` (`core.py:84`) | |
| 2 | Customer portal, expired page, bKash callback | Same | The callback is refused. See "unfinished" in 11.4 |
| 3 | SMS from the phone (`sms_in`) | Same | Answers "try later" (503). Whether the app repeats is Unknown |
| 4 | Maintenance | `maintenance.py:603`, `616` | One connection for the whole run today: must take the lock for each step |
| 5 | SMS modem service | Panel code, `core.py:84` | SMS stay in the modem |
| 6 | Message sender | `sender.py:181` | Long connection: lock for each round |
| 7 | Router and OLT service | `noc.py:339`, `374`, `mod_olt.py:236` | Same. Also writes RADIUS data for expired customers |
| 8 | Backup timer, `manage.py` | `backuplib.py:678`, `manage.py:78` | A normal backup waits |
| 9 | bKash call log | `bkash.py:72` | Second connection of one request: uses the lock that request already holds |

**Outside the rule**

| | Why | What to do |
|---|---|---|
| The restore itself | Holds the lock alone, and uses its own database account | The only code that may write while closed |
| `/healthz` and the page "Maintenance" | Needed to check the panel before it opens (16.2, step 13) | May connect while closed, but only in a read-only transaction, and never while the lock is held alone |
| `update.sh` | Root, and changes tables | Must refuse to start unless the state is `open`, before it changes anything |
| `isp-panel-fwsync` | Connects by itself (line 33) and only reads the router list (line 37), **but then removes firewall rules of missing routers** (E26) | Must be stopped during the restore |
| FreeRADIUS | Not panel code. Writes sessions, not payments | Goes on. Sessions written during the load can be lost, as today |
| A person with database access | Not visible to the panel's user, but visible to the restore command, which runs as root | Shown at step 5 of 16.2. Cannot be prevented. Rule for people: question 20 |

**First start:** the installer and `update.sh` must create both files **before** the new code starts. Otherwise the panel stays closed, which is safe but visible to everyone.

#### 11.4.2 The evidence copy ("archive") [Proposed]

**Today** [Confirmed]: backup files are readable only by the panel's user and group (`0640` in a `0750` folder), but **not encrypted**, not even on Google Drive (`drive_upload()`,
`backuplib.py:598-620`). No checksum is saved, and an upload is not compared afterwards (E23).

| Point | Rule |
|---|---|
| **What is in it** | The rows of 11.3, and a list: table, number of rows, highest number, and SHA-256 of each part |
| **Encryption** | By 16.4, with its own key in a file only root can read. *(4.1 said `panel.env`, which the panel can read.)* |
| **The key** | A copy kept outside the server, **not** beside the archive. Before every restore the tool opens a test part with it. Wrong key: no restore. A new key does not replace old ones: they stay as long as their archives (16.4) |
| **Damage and change** | SHA-256 finds damage. The encryption's own signature finds changes made without the key. SHA-256 alone would not, because whoever changes the file can make a new one |
| **When it is checked** | After writing, after the off-site copy, before the load, before rows are put back, before payments open, and once a month. The SHA-256 is also in `restore_runs`, in the message to the administrators, and with the off-site copy |
| **Access** | Folder `0700`, files `0400`, **owner root**. No download page. Reading one is a command with a reason, written to the audit log |
| **Limit of that** | Someone who takes over the panel cannot read the file, but can delete its Google Drive copy. Root can delete both. So one copy must be somewhere the panel **cannot delete** |
| **Off-site copy** | Encrypted, and **before** the load. Read back and compared, not only sent. Google Drive, plus one place the panel cannot delete: another server that fetches it, or a USB disk |
| **The safety copy** | Kept as long as the archive, encrypted with the same key, and also off-site. `prune_local()` and `drive_prune()` must leave both alone |

**If the archive is missing or damaged**

| When | What happens |
|---|---|
| Before the load, or no off-site copy yet | **The load does not start.** Nothing has changed, and payments can open again |
| After the load, before the rows are back | Payments **stay closed**. Use the off-site copy. If that is lost too, make it again from the safety copy, which has every row, and compare the numbers in `restore_runs` |
| Archive, off-site copy **and** safety copy lost | Payments stay closed until the owner decides in writing. `restore_runs` then says "evidence incomplete", for ever. The panel never opens by itself |
| Later | An alarm. Fetch it from the off-site copy. Payments go on, because the rows are already back |

`restore_runs` gets these columns for it: `offsite_place`, `offsite_checked_at`, `row_counts` and `evidence_state` (complete / incomplete).

**If the server has no internet** and a restore is urgent: the USB disk counts as the off-site copy once it has been compared and taken out. A restore without any second copy is
**not allowed.** An exception needs the owner's written yes for that one restore (question 26), saved in `restore_runs`.

**How long it is kept** [Proposed, question 23]

1. At least until every line of the list of lost bookings is settled, whatever its age.
2. Then 5 years as a first proposal. What the law or the tax office asks for is **Unknown**: the owner's accountant must say.
3. Nothing is deleted by a timer. Two people delete the **file**, with a reason. `restore_runs` and its SHA-256 stay. The same rows in the table `restore_archive` also stay, unless question 23 says otherwise.

### 11.5 Is the `payments_live` view compatible?

| Question | Result | Status |
|---|---|---|
| May the panel's database user make and dump a view? | `install.sh:410` grants `CREATE VIEW` and `SHOW VIEW`. `update.sh` does not change grants, it only warns | Confirmed in the installer. **Production Unknown:** without `SHOW VIEW`, the nightly dump would fail |
| Does the restore handle a view made by root? | `DEFINER_RE` (`backuplib.py:237`) removes the owner. Tried on one sample line of text: correct | Partially confirmed. No real dump |
| Is the view restored in the right order? | Depends on `mariadb-dump` | Unverified |
| Does `update.sh` treat it as a table? | No. It picks names from `CREATE TABLE` lines (`update.sh:140`) | Confirmed |
| Can it be created before the `ALTER TABLE payments` lines? | A `SELECT *` view keeps the columns it had when made. It must be made again **after** the last one, at every update | Standard behaviour, Unverified here |
| Speed | | Unverified |

Rejected: renaming the table and giving the view the name `payments`. `panel_schema.sql` runs `ALTER TABLE payments` on every update (lines 768, 769,
1183-1187, 1319), which fails on a view.

### 11.6 Saved, but lost in a power cut (E9)

`install.sh:379` sets `innodb_flush_log_at_trx_commit = 2`. After a power cut or a crash of the operating system, up to about the last second of saved
work can be missing. A panel crash alone loses nothing. A lost portal payment is found again by the background check. A lost collection receipt or SMS
is not. The value 1 is safe but slower. Because FreeRADIUS writes to the same database, the effect must be measured first (question 17).

---

## 12. Remaining unknowns

| # | Unknown | Needed for | How to find out |
|---|---|---|---|
| 1 | Real duplicates and wrong records in production | All | Preflight queries on a restored copy |
| 2 | MariaDB version, isolation level, rollback and lock settings in production | 1a | Query 0 |
| 3 | Speed of the queries, load and view on real data | 2a, 3 | Restored copy |
| 4 | Rights of the panel's database user in production | 3 | `SHOW GRANTS`, by the owner |
| 5 | Length of the maintenance window | 2a | Rehearsal on a copy |
| 6 | Does the phone app send an SMS again if the panel does not answer? How many can the modem hold? | 2a | Owner, a test SMS |
| 7 | bKash's official TrxID format, and whether a TrxID is unique for ever | 2a | bKash documents or support |
| 8 | Can this bKash account look up a payment by TrxID? | 8.6 | bKash. The panel has no code for it |
| 9 | How the three-way insert really behaves on 10.11 | 2a | Test E3 |
| 10 | Whether a full restore works, and how long it takes | 0 (data part), 0b | 16.2, restore check |
| 11 | Number of administrators | 4 | Owner |
| 12 | Commission or accounting kept outside the panel | 4 | Owner |
| 13 | How often maintenance meets a payment at the same moment (E11) | 1b | Test on the disposable database |
| 14 | Does the row counter go back when a dump is loaded (E21)? | 0b | Test H3 |
| 15 | Has production ever been restored? If so, are any receipt numbers doubled? | 0b | Owner; the list of receipts on paper |
| 16 | How often copies leave the server | 0b | Owner |
| 17 | Do the `CHECK` rules and the void queries V1-V4 work on the production version? | 4 | Test J, query 0 |
| 18 | Is the Google Drive copy switched on, and where else are backups kept? | 0b | Owner |
| 19 | Can the panel's user see all its own connections in the list, on the production version? *No longer needed: the command runs as root* | - | Closed by 16.2 |
| 20 | How long the law or tax office wants evidence kept | Before any deletion | The owner's accountant |
| 21 | Does locking the database account work as described on the production version? | 0b, 2a | Query 0, test H17 |
| 22 | Are the production services the ones `install.sh` writes, without changes by hand or other programs that use the database? | 0b, 2a | Owner: list of units and database users |
| 23 | Is the server's disk encrypted, and who has root access? | 0a | Owner |
| 24 | Where are readable copies of old backups today? | 0a | Owner |
| 25 | What happens to customers signing in while the tables are being loaded? | 0b | Rehearsal |

---

## 13. Owner decisions required

Questions 1-14 keep their numbers. Question 13 was changed in revision 3, **question 15 in revision 4**. Questions 19-21 were new in revision 4, 22 and 23 in correction 4.1, 24-27 in correction 4.2. **None has been answered.** The register is in 16.6, the worksheet for the answers in 17.3.

"Recommended" is advice, not a decision. Where this section says "signed" or "written", it names the form that is **required**.

1. **Voided receipt:** may its TrxID be used again for the right customer? *Recommended: yes, by an administrator only.*
2. **Unmatched SMS:** if a collector enters a TrxID waiting under "Needs a match", should it be accepted when the amount is the
   same? *Recommended: yes, and close the SMS row.*
3. **Reverting a bKash renewal:** should the money go to the customer's balance? *Recommended: yes, because it was really
   received. For a reseller's customer, take the matching credit back from the reseller.*
4. **Who may void:** should old or large payments need an administrator? *Recommended: staff with the tick within 48 hours,
   administrators after that. Please choose an amount limit if you want one.*
5. **Past months:** should voiding a payment from a closed month be blocked? Today it changes that month's revenue. *Recommended: yes, block it.*
6. **bKash entered without a TrxID:** should the number become required in Payments, Add Balance, Mass Payment and Activation?
   *Recommended: required for customer and reseller balance, optional for Activation at first.*
7. **Historic errors:** who reviews the lists from Appendix G, and who corrects them? *Recommended: one named person.*
8. **Keep void payments:** do you agree that a payment is never removed, only marked void? *Recommended: yes. It replaces the
   earlier copy-and-delete design.*
9. **Reuse without evidence:** when the panel cannot prove who sent the money, may an administrator still book the TrxID with a
   written reason? *Recommended: yes, with the event marked "no evidence".*
10. **Payments under review:** bKash took the money but the panel could not book it. Who checks these, and is the customer
    credited or refunded? *Recommended: one named person, checked daily. Refunds stay outside the panel.*
11. **Restore check:** who restores a backup on a separate server, and where? Needed for the data part of step 0, then before steps 0b, 1c, 2a and 4. *Recommended: one named person, on a server without connection to production.*
12. **Recharge corrected to 0:** should its TrxID become free again? *Recommended: no, keep it booked.*
13. **Registry release:** may the panel be stopped for a short maintenance window? *Recommended: **yes, required** (6.3). Revision 2
    recommended no; that was wrong, because old code would keep booking without the registry.*
14. **Mass Payment:** remove bKash from its list, since one TrxID cannot cover many customers? *Recommended: yes.*
15. **Second person:** who approves the risky voids of 9.5? *Recommended: option A, name a second person with the new permission. If you want option B, an
    exception for one person, please give the amount limit and end date in writing. We need a **real person** for approver and for deputy, and the owner's signed appointment (9.5.1). **There is no default: without an answer they stay closed.** Revision 3 recommended a
    24-hour wait and a Telegram message. That was wrong, because a message is not an approval.*
16. **SMS money in the wrong balance (E14):** may an administrator move it to the right customer, and who bears it if the first customer has spent
    it? *Recommended: move only what is still there, and refuse otherwise.*
17. **Power cut (E9):** change the setting to the safe value after measuring the speed? *Recommended: yes, as its own change.*
18. **Void message:** should the customer get an SMS or app message when a payment is voided? *Recommended: app message only.*
19. **After a restore:** who enters the lost bookings again? *Recommended: one named person, who did not take that money. Who may open payments is part of question 25.*
20. **Restores by hand:** do you agree that a backup is never loaded outside the restore tool once it exists? *Recommended: yes.*
21. **How long may a money form stay open?** *Recommended: 12 hours, as long as a sign-in lasts (`app.py:55`).*
22. **Evidence copy:** who keeps the key outside the server, and which second place can the panel not delete? *Recommended: two copies of each key, with
    different people or in different places; a USB disk or another server keeps the copy of the archive. Ordinary backups: question 24.*
23. **How long is the evidence kept?** *Recommended: 5 years after the list of lost bookings is settled, unless your accountant says longer.*
24. **Ordinary backups:** encrypt them all, and delete the existing readable files on the server and in Google Drive after a new one has been restored as a test? *Recommended: yes.*
25. **People for a restore:** who runs it as root on the server, and which other person checks the result and lets payments open? *Recommended: two different named people.*
26. **Restore without an off-site copy:** ever allowed? *Recommended: no. Only with your written yes for that one case.*
27. **Void of a bKash receipt or recharge (P9, P13, P14):** always with a second person? *Recommended: yes, because it can free a TrxID.*

**Which answers are needed for which step: 17.4.** The two lists that stood here contradicted each other (16.7) and are in Appendix K.

---

## 14. Risk assessment

| Risk | Severity | Likelihood now | Impact | After the fix |
|---|---|---|---|---|
| TrxID booked twice, no race (A1) | High | Medium: needs a lost or late callback | Money credited twice | Very low |
| TrxID booked twice in a race (A2) | High | Low to medium | Free extra month or balance | Very low |
| Same charge or package collected twice (B1, B2) | High | Low: needs two people or forms at the same moment | Customer overcharged, money unaccounted for | Very low |
| Deposit or correction applied twice (E1, E2) | High | Low: a double click can do it | Wrong cash in hand or reseller balance | Very low |
| Renewal kept after void (C1) | High | Medium: two ordinary clicks | Free service, wrong audit trail | Very low |
| Reseller cost not returned (C2) | Medium | Medium | Wrong reseller balance and profit | Low |
| Revert loses the customer's bKash money (E3) | High | Medium | Customer dispute | Low, after question 3 |
| bKash entered with no TrxID | Medium | High | Duplicates cannot be detected | Unchanged until question 6 |
| Hidden deadlock saves half a booking (E6) | High | Very low | Receipt shown as made, money not recorded | Very low |
| Backup turns out to be incomplete (E7) | High | Low | No way back after a failure | Low, once a restore is checked |
| Mass renewal of many customers fails as a whole or blocks others (E8) | Medium | Low | Delay. Nothing half saved | Very low |
| Saved payment lost in a power cut (E9) | High | Very low | Receipt given, money not recorded | Very low, after question 17 |
| Portal payment for a deleted customer, or one not confirmed in 3 days (E10, E18) | Medium | Low | bKash has the money, nobody is told | Low: listed for review |
| Paid customer put back to "expired" (E11) | Medium | Very low | Customer offline after paying | Very low |
| Double click on Renew or Add Balance (E13) | High | Low to medium | Two renewals or two credits | Very low |
| Old claims after a restore (E12) | High | None until 2a | Real payments refused | Low, with 11.3 |
| Money booked during a restore disappears (E19) | High | Low: only when someone restores | Receipt given, no record anywhere | Very low, with 11.4 |
| Evidence lost or number used twice after a restore (E20, E21) | High | Low: only when someone restores | Two customers with one receipt number, history gone | Low, with 11.3 |
| Backup read by someone who should not (E23) | High | Unknown | Customer data and logins exposed | Low for new copies, after 0a. Unchanged for copies that already left |
| bKash payment booked twice after a restore (E25) | High | Low: only when someone restores | Money credited twice | Very low, with 16.2 |
| Old messages sent again, newer customers and routers gone after a restore (E24, E26) | Medium | Low: only when someone restores | Confused customers, some offline | Low: listed first, with 16.2 |
| Void approved by one person alone | High | None until 4 | Money undone without control | Low with option A. The owner's own risk with option B |
| Duplicate during the registry release | High | None until 2a | TrxID booked twice | None with the window |

Likelihood is a judgement from the code, not measured in production. No row says that something has happened. The preflight queries will show that.

**Risks of the work itself**

- Changing the lock order touches every way of renewing a customer. It should go out alone, at a quiet hour.
- Locks add short waits when two people work on the same customer.
- A refused duplicate is new for collectors. The message must say clearly that nothing was saved.
- Switching 55 readers to the view can change a total if one is missed. The guard test and the before-and-after comparison are
  there for this.
- The restore tool handles the worst moment of all. A mistake in it can damage evidence, so it is tested first and on copies only (Test H).
- The lock of 11.4.1 is in the path of every request. A mistake there closes the whole panel. That is the safe side, but everyone notices.
- If the archive key is lost, the archive cannot be read by anyone.
- Every new table must be added to 11.3 in the same change. A test fails if a money table has no restore rule.
- The window stops portal payments and collections for a short time. SMS from the phone app may be lost (6.3).

**Risks that remain after all steps**

- Without an SMS or portal record, the panel cannot prove who sent a bKash payment.
- Money typed in as cash but paid by bKash cannot be detected.
- Historic duplicates with no number in any note cannot be found.
- A TrxID typed wrongly, but in the right format, is accepted unless it is compared with an SMS.
- An SMS or email can still be sent twice if the sending service stops at the wrong moment.
- Two customers can still collide in the gaps between RADIUS rows. Retry handles it.
- The same payment typed again in a new form is only warned about, not blocked (5.5).
- Bookings after the last backup must be entered again by hand after a restore. After the loss of the server, they and their evidence are gone.
- The panel cannot prove that two accounts are two people (9.5).
- Payments made before release 3 have no exact ledger links.

### Implementation sequence (for later approval)

| Step | Work | Depends on | Accepted when |
|---|---|---|---|
| 0 | **Code part:** backup check (E7), window mode in `update.sh`. **Data part:** a restored copy, and preflight queries on it | Code: none. Data: questions 7, 11 | Failed dump is refused; restore checked; results reviewed by the owner |
| 0a | Encrypted backups, also for Google Drive and `update.sh`; key files; test with the owner's copy of the key (E23) | 0 (code), questions 22, 24 | H24; a backup opened with the key from the envelope and loaded on a copy |
| 0b | Restore command of 16.2: hold, account lock, state file and lock, encrypted archive with off-site copy, evidence back, reconciliation, lists (E19-E21, E24-E26). First for the tables that exist today | 0, 0a, questions 11, 19, 20, 22, 25, 26 | Test H for existing tables and H17-H24, on a test machine only |
| 1a | E6 first; lock helper; collection, deposits, charges, correction, renew from balance | 0 (code), query 0 | Tests B, C3, F5; E1, E2, C4 |
| 1b | One lock order everywhere, mass renewal one by one (E8), smaller maintenance groups and E11; then retry | 1a | Tests C, D, F except F4; suite green |
| 1c | Request keys on every money form (E13), with their restore rule | 0b, 1b, questions 11, 21 | Test I, F4; H for this table |
| 2a | Registry, claims, review list, with their restore rules, **in the window**; then the load | 0b, 1c, questions 2, 7, 10-13 | Tests A, E, G; H for these tables; no balance changes |
| 2b | TrxID asked for at the other entry points | 2a, questions 6, 14 | Entry points 9-14 covered as decided |
| 3 | Link ids on payments **and ledgers**, `voided_at`, `void_id`, view, readers switched; collection void refuses when unsure | 1b, question 8 | C1, C3, C5 pass; all totals identical |
| 4 | Void header and lines, requests, approvals, policy, with their restore rules; Delete replaced by void by type; TrxID release and reuse; E14, E15 | 1c, 2a, 3, questions 1, 3-5, 9, 11, 15, 16, 18, 27 | Tests J and H; C2, C6, E3 pass; V1-V4 empty; every link still works |
| 5 | "Voided" list, and the last parts of the nightly check | 2a, 4 | Reports only; changes nothing |

**Quick protection before step 4:** refuse to delete a payment that came from a renewal, a charge or a collection. This is a few lines, stops C1
and C2, and can go out with step 1a, if the owner's approval of 1a names it.

---

## 15. Implementation approval status

| Item | Status |
|---|---|
| Revision 4 of this document, with corrections 4.1, 4.2 and 4.3 | Written, **waiting for the owner's review** |
| Steps 0 to 5, with 0a and 0b | **Not approved. Not started** |
| Owner decisions D1-D27 | **0 of 27 received.** Evidence: NOT PROVIDED (17.2) |
| Design | **Not proven** |
| Tests A-J and H17-H24 | **Not written, not run, not passed** |
| Production restore tool | **Not approved. Does not exist** |
| Code, schema, migrations, tests, configuration, workflows | **Not changed** |
| Databases (production, shared or local) | **Not accessed for revisions 3 and 4** |
| Commit, push, pull request, merge, deploy | **None** |

The gates for each step are in 17.4, the readiness assessment in 16.9.

**Finishing this document is not an approval.** Each step needs its own written approval from the owner, naming the step. An answer to a question in section 13
is not an approval either.

---

## 16. Correction 4.2: Final Documentation Corrections

Everything here is **Proposed** unless marked. Nothing has been built, and no database was used.

### 16.1 Revision history

The full history is in section 1. This correction changes these points:

| # | Correction 4.1 said | Correction 4.2 |
|---|---|---|
| 1 | Services keep running during a restore and refuse work. The connection list finds old code | **All services are stopped, cannot start again, and the panel's database account is locked** (16.2). The lock and the state file stay as a further layer |
| 2 | The restore is started from the web page | It is a command on the server, run as root. The panel has no right to stop services (`deploy/isp-panel-sudoers.sh:13`), and stopping the panel would end a restore it had started |
| 3 | Encryption for the archive only. Key in `panel.env` | A policy for each kind of copy (16.3), and an exact specification with its own key file (16.4) |
| 4 | `isp-panel-fwsync`: "Nothing" to do | **Wrong.** It removes firewall rules for routers that are missing from the table. It must be stopped too (E26) |
| 5 | "Steps 0, 1a and 1b need no answer" | **Wrong for the part of step 0 that needs a restored copy.** It needs question 11 (16.6) |
| 6 | Not mentioned | Three more effects of a restore: old messages are sent again (E24), a bKash payment can be booked twice (E25), and customers and routers added after the backup disappear (E26) |
| 7 | Cash deposits had no place in the lock order | Step 1, after `collections` (16.7) |

### 16.2 Restore operational sequence

One command, `isp-panel-restore` (new), started by root on the server. The button in the panel only shows the command. Progress is written to a file **outside the database**, so the command
can continue after a power cut.

**Before anything is closed.** Each step can be stopped without effect.

| # | Step | Stop if |
|---|---|---|
| A1 | Write down who restores, why, and who will check the result (question 25) | Nobody is named for the check |
| A2 | Open the backup with its key, and check every part (16.4) | Any check fails |
| A3 | **Load it into a separate, empty trial database** on the same server, and write down row counts and sums. This shows a bad backup while the panel still works. The restore account of step 8 needs rights on this database too | The load fails, or there is not enough disk space |
| A4 | Tell staff. Nobody pushes to `main` until it is over | |

**The restore**

| # | Step | How | Stop if |
|---|---|---|---|
| 1 | **Close, and stop automatic starts** | Write `closed` to `money.state`. Create the file `/etc/isp-panel/restore.hold`. Every service and timer has the line `ConditionPathExists=!/etc/isp-panel/restore.hold`, so systemd will not start it: not by timer, by `Restart=`, by hand or after a reboot. `update.sh`, `install.sh` and the deploy command refuse too | A file cannot be written and read back |
| 2 | **Stop the timers**, then the services | Timers: maintenance, backup, fwsync. Services: gsm, panel (with the portal), sender, noc. Let a maintenance or backup run that has started finish, for at most 10 minutes | One does not end. Do not kill it |
| 3 | **Check that no old program is left** | No process of the user `isp-panel` is running, and no unit is active | One is found. Its name is shown |
| 4 | **Old code can no longer connect** | `ALTER USER ... ACCOUNT LOCK` for the panel's database user, for both `localhost` and `127.0.0.1` (`install.sh:396-399`). New connections are refused. Existing ones are not ended by this, so step 5 is needed | It fails. The lock needs MariaDB 10.4.2 or newer: Unknown for production |
| 5 | **Check the connections** | As root, so all are visible: none of the panel's user, no unknown root session, no open transaction except the restore's own and FreeRADIUS's. Repeat for 60 seconds | One is left. Show it, do not end it |
| 6 | **Take the restore lock** | `money.lock` alone (11.4.1), and the existing backup lock (`backuplib.py:125`) | It is not free at once: something was missed in steps 2-5 |
| 7 | **Safety copy and archive** | Make both, encrypt, read back, compare. Copy both off-site and compare again. Check the backup once more: it must be the file of A2 | Any check fails |
| 8 | **Load the backup** | With a separate database account that has only the rights of the panel's user and is locked at all other times. Not as root, because a backup file can contain any command | It fails: go to "If something fails" |
| 9 | **Bring it up to date** | `apply_schema()` (today it connects as the panel's user, so it must use the restore account), row number counters, evidence back by the rules of 11.3. Safe to repeat | It fails |
| 10 | **Reconcile** | The table below | **Any line fails** |
| 11 | **Stop old work from running again** | Queues, pending payments and routers: the table after next | |
| 12 | **A second person reads the result** and signs it in `restore_runs` | Not the person who started the restore | They do not agree |
| 13 | **Check the application while payments are closed** | Unlock the account, remove the hold, let go of the lock. `money.state` stays `closed`. Start only the panel. `/healthz` shows the right version, and every entry point of 11.4.1 refuses | Anything else |
| 14 | **Open** | Write `open`. Book nothing by hand yet | |
| 15 | **Start the rest, one at a time** | Maintenance once by hand, and read its result. Then gsm, sender, noc. Then the timers: fwsync, maintenance, backup. Then a new backup. Deploys last | One shows an error: leave it stopped |
| 16 | **Work through the list of lost bookings** (11.4) | | |

*Why steps 1 and 2 are in this order:* if a service were stopped first, a timer or a reboot could start it again before the hold exists.

*Why not `systemctl mask`:* it does not work here. The installer writes the units into `/etc/systemd/system` (`install.sh:656-823`), and `mask` refuses when a file is already there
([systemd issue 12084](https://github.com/systemd/systemd/issues/12084)). `disable` is not enough either: it does not prevent a start by hand or by `update.sh`.

**While it runs,** the panel and the portal are unreachable. FreeRADIUS keeps running, but a customer who signs in while its tables are being loaded may be refused, and sessions
written in that time can be lost [Inferred]. How long this takes is Unknown. Measure it in the rehearsal.

**Why one look at the connection list is not enough**

1. **It shows one moment.** The panel opens a connection for each request and closes it afterwards (`core.py:82-96`). An old worker that is waiting for its next request has no
   connection, and is not in the list. A second later it connects and books.
2. **Something can start in between:** a timer every minute, `Restart=always`, a reboot, a deploy.
3. **A sleeping connection can hold unsaved work.** "Sleep" does not mean finished.
4. **The panel's own user sees only its own connections.** Root sessions are invisible to it.
5. **The list does not say which version** of the code is connected.

So the order is: first take away the **ability** to start (1-3) and to connect (4), and only then look (5). After step 4 a new connection is impossible, so an empty list stays empty.
Looking for 60 seconds only confirms it.

**Reconciliation (step 10).** Compared with the trial database of A3 and with the archive. Old mistakes inside the backup are listed, **not corrected**.

| # | What | Passes when |
|---|---|---|
| R1 | All tables | Row counts equal the trial load, plus the evidence put back |
| R2 | Payments | Number and sum, in total and for each method and month, equal the trial load |
| R3 | Collections | Same. The list of booked receipts without a payment is the same as in the trial load |
| R4 | Ledgers | Number and sum of both ledgers, and every customer's and person's balance, equal the trial load. The newest `balance_after` of each person against their balance: same differences as before |
| R5 | Audit | Every audit row from before the restore is there, newer ones included, with the same checksum |
| R6 | Claims, once 2a exists | Every booked source has one claim, and no claim names a missing booking |
| R7 | Voids, once 4 exists | V1-V4 return nothing |
| R8 | Numbers | Every counter is above the highest number ever used (E21) |
| R9 | Lost bookings | The number and sum on the list equal what is in the archive and not in the backup |
| R10 | Access | RADIUS rows of every customer fit their status and expiry |

**What must not run again (step 11)**

| What the backup brings back | Effect if nothing is done | Rule |
|---|---|---|
| Messages that were waiting in `outbox` and were sent since (E24) | Customers get old SMS and email again (`sender.py:47`) | Compare with the safety copy: sent there means sent. All others wait until someone releases them |
| Old disconnects in `coa_queue` (E24) | Customers are cut off once for no reason. Rows older than a day are removed, but only after a round has read them (`noc.py:266-275`) | Empty this queue. It holds no evidence |
| **Portal and top-up payments that were `pending` and have been booked since** (E25) | The background check books them again (`bkash.py:401-411`), while the office enters the same payment from the list. **Twice** | Mark them on the list as "the panel checks this one". By hand only if they are still missing after the check. Once 2a exists, the claim is `released`, so the check must send them to `trx_reviews` and not book by itself |
| Customers, staff, packages and routers added since (E26) | They are gone. New customers cannot sign in, and new routers also lose their firewall rule | A list of these comes **before** the list of lost bookings. They must exist again before a payment can be entered for them |
| Changed passwords, permissions and ended accounts | An account that was closed is open again | List them. The administrator settles them before step 14 |

**If something fails**

| Where | What to do |
|---|---|
| A1-A4 | Nothing has changed |
| 1-7 | Undo in the opposite order: lock, database account, hold, services, then `open`. No data has changed |
| 8 or 9 | Load the **safety copy**, then do steps 10-15 for it. Nothing is lost, so there is no list |
| 8 or 9, and the safety copy does not load either | **Stay closed.** Load the off-site copy into a new database |
| 10-13 | **Stay closed.** Correct it, or go back to the safety copy. That is possible without loss until step 14 |
| Power cut | Everything that closes the panel is saved on disk or in the database: state, hold and account lock. Only `money.lock` is gone. The command continues from its progress file |
| After 14 | Going back now would lose new bookings. It needs a new restore with its own number |

The same steps 1-6 and 13-15 are the **maintenance window for release 2a** (6.3). That window had the same gap: it checked the connections but did not prevent new ones.

### 16.3 Backup encryption policy

**Today** [Confirmed from code]: **no backup file is encrypted.** The only encryption in the panel is for secret settings inside the database, such as the bKash keys
(`db.py:96-135`), and only when `PANEL_SETTINGS_KEY` is set. Whether the production disk itself is encrypted is Unknown.

| | Ordinary backup | Google Drive copy | Restore safety copy | Audit archive |
|---|---|---|---|---|
| **What it is** | Nightly and by hand (`backuplib.py`); before each update (`update.sh:101-127`) | Same file as the nightly one | Whole database just before a restore | Rows of 11.3 just before a restore |
| **Today** | Not encrypted. Panel files `0640`; update files in a `0700` folder of root | Not encrypted by the panel | Not encrypted, **not sent off-site** | Does not exist |
| **Encryption** | By 16.4, while it is written. No readable copy on the disk | Encrypted **before** it is sent. Google never gets the key | By 16.4 | By 16.4 |
| **Key** | Backup key. The nightly job must be able to read it | Same | **Archive key.** Only root can read it | Archive key |
| **Who can read the file** | `isp-panel`, root | The Google account's owner, but only encrypted | Root only, folder `0700` | Root only, folder `0700`, files `0400` |
| **Checks** | After writing. Once a month one is opened and loaded on a copy | Downloaded and compared after sending | Before the load, and monthly | Same |
| **Kept** | 7 nightly (setting), 7 from updates | 14 (setting) | As long as its archive. Not counted by `prune_local()` | Question 23 |
| **Off-site** | Through Drive | It is the off-site copy | Drive **and** one place the panel cannot delete | Same |
| **Deleted by** | The panel | The panel | Two people, with a reason | Two people, with a reason |
| **Recovery needs** | The file and the backup key | The same, plus access to the Google account | The file and the archive key | The file and the archive key |

**Rules for all four**

- **If the key is missing, no backup is written in readable form instead.** The job fails and sends an alarm. A silent fall-back would hide the problem.
- **Encryption is switched on only after the owner's own copy of the key has opened a test file.** Otherwise a lost key makes every backup useless.
- Downloading a backup from the panel gives the encrypted file. It is opened with a command that needs the key.
- A backup is useful only with `PANEL_SETTINGS_KEY` as well: without it, the secret settings inside cannot be read. It is kept in the same envelope as the backup keys.
- The owner's Google account needs a second sign-in step, and the backup folder must not be shared. The panel cannot check either.
- **"Immutable" is a goal here, not a fact.** A file on the server can be deleted by root, and the Drive copy by whoever holds the panel's Google access. Only the second place
  (question 22) makes it true, for example a disk kept in a safe, or storage that refuses deletion for a set time.

**Files that already exist** are not encrypted, on the server, in Drive and on any computer they were downloaded to. Question 24 asks what to do with them. Deleting them does not undo
a copy someone already has.

### 16.4 Key management specification

**Status:** design only. The `cryptography` package is already installed for the settings (`install.sh:246`), and it contains everything named here. Fernet, which the panel uses for
settings, is not used for files: it needs the whole file in memory.

| Point | Specification |
|---|---|
| **Algorithm** | AES-256-GCM, which encrypts and authenticates at once. No encryption without authentication anywhere |
| **Parts** | The file is cut into parts of 1 MiB. Each has its own 128-bit tag, so a file of any size needs little memory |
| **File header** | Format version, key id, purpose (`backup` / `safety` / `archive` / `test`), random salt. Readable, but protected: its SHA-256 goes into the tag of **every** part |
| **Key for each file** | HKDF-SHA256 from the main key, the file's own random 256-bit salt and its purpose. So no two files use the same key, and a backup cannot be passed off as an archive |
| **Nonce (IV)** | 96 bits: 88 bits for the number of the part, 8 bits for "this is the last part". Never random, never chosen by hand. It is unique because the key is new for each file and the number never repeats within one |
| **A broken-off file** | Is thrown away and started again with a new salt. Never continued: the same key and nonce with other content would break the encryption |
| **Checking the tag** | Nothing from a part is used before its tag is correct. For a restore the **whole** file is checked first, and loaded only in a second pass. The last part must carry the "last" mark, otherwise the file was cut off |
| **If a tag is wrong** | Stop. No option to carry on, and no repair. The message does not say which check failed |
| **Integrity of the whole** | SHA-256 of the encrypted file, kept in the job's record, in `restore_runs` and beside the off-site copy. It finds damage quickly without the key. **It is not a proof against tampering; the tags are.** The archive also has row counts and a checksum for each table inside |
| **Key version** | Key id = first 16 hexadecimal digits of the SHA-256 of the key with a fixed label. The header names it, so the right key is found by itself |

**This scheme was tried in memory** with throw-away keys on `cryptography` 41.0.7: wrong key, one changed bit in the data, tag, salt or key id, a missing, swapped, foreign or added part, a cut-off
end, and the wrong purpose. All 11 were refused. *(It supports the design. It is not a test of finished code.)*

**The keys**

| | Backup key | Archive key |
|---|---|---|
| Made by | The installer, on the server, from the system's random source, 256 bits | Same |
| Kept in | `/etc/isp-panel/backup-keys`, `0640`, root and group `isp-panel` | `/etc/isp-panel/archive-keys`, `0600`, root only |
| Never in | The database, a backup, Google Drive, a log, a command line, the web panel, e-mail or chat | Same |
| Copy | Two, outside the server, with different people or in different places: printed or on a USB stick, in a sealed envelope | Same |
| If the panel is taken over | Old backups can be read | **Cannot be read or forged:** the panel's user has no access |

**Key and file are never in the same place.** The server is the one exception, because it must write backups at night. So encryption protects the copies that **leave** the server, and not
against someone who controls the server.

**Changing a key (rotation)**

1. Once a year, when someone who knew it leaves, and at once if it may have leaked.
2. Make the new key, put it in the envelopes, open a test file with a copy from an envelope, and only then make it the active one.
3. **The old key stays, for reading only,** until the last file that needs it has been deleted. The tool refuses to remove a key while a file in its list still names it.
4. If it may have leaked: encrypt the kept files again with the new key, compare, then delete the old ones. Copies that others already have stay readable to them.

**Reading old archives.** The archive, the format version, the key id and the key belong together, for as long as the archive is kept. A new format must still read every old one, and a test
opens one sample of each version. Once a year an old archive is opened with the key **from the envelope**.

**If a key is lost**

| Lost | Result |
|---|---|
| On the server only | Put it back from an envelope. Compare the key id |
| One envelope | Make a new copy at once, and change the key if it may have been found |
| **Everywhere** | **The files cannot be opened by anyone.** There is no back door. Make a new key, take a full backup the same hour, and record in `restore_runs` which archives cannot be read. If the database is healthy, no money data is lost |
| `PANEL_SETTINGS_KEY` | Only the secret settings must be typed in again |

### 16.5 Restore verification requirements

**What H13 can and cannot show.** It proves that a connection that is open **at that moment** is noticed. It proves nothing about:

- an old worker without a connection, which is the normal state between two requests
- a worker that starts later
- a connection that opens after the look and closes before the next one
- whether the code behind a connection is old or new

So H13 stays, but **it is no longer the proof.** The proof is H17-H24.

| # | What must be shown | How | Pass when | Fail when |
|---|---|---|---|---|
| H17 | **Old workers cannot connect again** | A copy of the code **from before 0b** is kept running on purpose, outside systemd, and tries to book every 100 ms. Once idle, once in the middle of a request | Step 3 finds it and stops. With step 3 switched off for the test: after step 4 every new connection is refused | One connection after step 4 |
| H18 | **New workers stay blocked** | New code, with the account unlocked but the state `closed`: all 9 entry points of 11.4.1, 200 requests at once | All refused, 0 rows written | One row |
| H19 | **No money is booked during the restore** | 8 writers try without a pause, from A1 to step 14. The **server's** query log, not the panel's, is read afterwards | Between step 5 and step 14: no write and no commit by any account except the restore's and FreeRADIUS's | One line |
| H20 | **A restart does not get around it** | After each step 1-12: `systemctl start` and `restart` for every unit, wait for every timer, run `update.sh`, the deploy command and `install.sh`, and **reboot the machine** | No unit active, no process of `isp-panel`, account still locked, state `closed` | One starts |
| H21 | **The hold alone, the account lock alone, the state alone** | Two of the three are removed by hand, in all 3 combinations | Still 0 money rows | One row |
| H22 | **Opened only after reconciliation** | Each of R1-R10 is made to fail on purpose, and the command is killed during each | Lock held or state `closed`, hold present, account locked, `opened_at` empty | It opens |
| H23 | **Old work does not run again** | Backup with waiting SMS, a disconnect and a `pending` portal payment, all finished before the restore. bKash is simulated | 0 SMS sent again. The payment is booked **once**, whoever is first | 2 bookings, or 1 old SMS |
| H24 | **Encryption** | Every case of 16.4 on real files of all four kinds, also one larger than the memory; old keys; key missing | Nothing is loaded. A missing key gives an alarm and no readable file | Any readable file, or one case accepted |

The rules for passing are those of section 7. H17-H23 need a **whole test machine** with systemd, not only a test database, and a reboot is part of H20.

**What kind of proof is it?**

| Kind | What it shows | What it does **not** show | Done? |
|---|---|---|---|
| Small program in memory or with temporary files | The idea has no mistake in its logic | Anything about the panel, MariaDB or systemd | Yes: closing rule (11.4.1), lock order (4.3), file format (16.4) |
| Real processes with a disposable database | The panel's own code stops and refuses | Timers, reboot, production settings | **No** |
| Whole test machine, same versions as production | The sequence 16.2 from start to end | The size and speed of production | **No** |
| Rehearsal with a real backup on a separate server | Time needed, real data | What happens on the day itself | **No** |

**A result of the first kind never counts as a pass for H1-H24.** Before the first real restore with this tool, all four kinds are needed.

### 16.6 Owner Decision Register

*Rewritten in correction 4.3. The earlier table is in Appendix K.* The full text of each question is in section 13. The worksheet for the owner's answers is in 17.3.

**State on 2026-12-20: 0 of 27 decisions received.**

| Column | Meaning |
|---|---|
| Approval required | The form the answer **must** have. It does not say that one exists |
| Decision received | Whether the owner has answered |
| Evidence of approval | Where the owner's own words can be found. NOT PROVIDED: none exists |
| Recommended default | The author's advice. **It is not a decision, and nothing is built on it** until the owner has accepted it |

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

**What holds until there is an answer.** This is today's state, not a permission.

| ID | Why it matters | Until the owner answers |
|---|---|---|
| D1 | Otherwise a corrected payment can never be booked | No reuse |
| D2 | Who gets that money | No: the office matches it |
| D3 | Today the customer loses it (E3) | The new void is not built |
| D4 | Limits misuse | The new void is not built |
| D5 | Old reports change | The new void is not built |
| D6 | 6 of 14 entry points cannot be protected | No form is changed |
| D7 | A list without a person is not used | Nobody changes anything |
| D8 | The base of the void design | The new columns are not added |
| D9 | Money could go to the wrong person | No |
| D10 | The customer has paid | The registry is not released |
| D11 | Without it nothing is known about the backups | No restore test takes place |
| D12 | Double use | The registry is not released |
| D13 | Without it a TrxID can be booked twice | The registry is not released |
| D14 | One TrxID cannot cover many customers | Mass Payment is not changed |
| D15 | An account is not a person | The void feature is not released. If it were, risky voids would stay closed |
| D16 | Who bears the loss | No |
| D17 | Speed against safety | The setting stays as it is, with its risk |
| D18 | Information | The new void is not built |
| D19 | The customer has paid | The restore tool is not built |
| D20 | It would go around every protection | The restore tool is not built |
| D21 | Old forms | Request keys are not built |
| D22 | Without it: no recovery, or no real archive | No backup is encrypted, and the restore tool is not built |
| D23 | Law, tax, and customers' privacy | Nothing is deleted |
| D24 | They hold customer data and logins (E23) | Nothing is encrypted and nothing is deleted |
| D25 | Root on the server, and a second pair of eyes | The restore tool is not built |
| D26 | One broken disk would then lose everything | No |
| D27 | It can free a TrxID | The new void is not built |

**Which step needs which answers: 17.4.**

### 16.7 Internal consistency review

The whole document was read again for this. "Fixed" means the text was changed at the place named.

| Area | Contradiction or gap found | Result |
|---|---|---|
| **Lock order** | `collection_deposits` was in no step, although confirming (`mod_collect.py:588`) and voiding a deposit change it | **Fixed** (4.1): step 1, after `collections`. Modelled again: 31 workflows, 5,952 combinations, 0 deadlocks. With the deposit locked last, one pair can deadlock |
| | Policies and appointments are read during an approval but were not in the order | **Fixed** (4.1): they are only added to, so they are read after the locks, without a lock |
| | Title of 4.3 covers database rows only. `money.lock` is taken before them | **Fixed** (4.1): `money.lock` comes before every database lock |
| **Idempotency** | "Never delete a key" (11.3) against "deleted after 30 days" (5.5) | **Fixed** (11.3): the rule is about a restore |
| | Restored `pending` portal payments could be booked by the panel and by hand | **New finding E25.** Rule in 16.2, test H23 |
| **TrxID registry** | Booking a released TrxID again changed the customer but not `user_id`, so the claim of a recharge kept the old person | **Fixed** (8.6) |
| | After a restore the claim is `released`, and the background check would be refused without anyone knowing | **Fixed** (16.2): goes to `trx_reviews` |
| **Payment void** | 9.5 called only P10-P12 "bKash money". A collector's bKash receipt and a bKash recharge are bKash money too | **Open: D27.** Until then the stricter rule counts (9.5) |
| | "Never erased" (9.3) against "the older text: deleted today" | No contradiction: today against planned |
| **Ledger reversal** | "Every ledger line is named" (section 2) is not true for payments made before release 3 | **Fixed** (2): it now says so. They keep `links_complete = 0` |
| | Old payments whose notes do not add up cannot be voided | **Open risk.** They need an ordinary correction |
| **Restore archive** | "No load without an off-site copy" against "the owner can allow it" | **Fixed** (11.4.2): the rule is no. An exception needs D26 each time |
| | File deleted after 5 years, but the same rows in `restore_archive` "never purged" | **Fixed** (11.4.2). **Open:** whether customers' data may stay for ever (D23) |
| | Balances live in `subscribers` and `panel_admins`, which had no restore rule. `expenses`, customers, packages and routers neither | **Fixed** (11.3) |
| | `restore_runs` is itself a new table, but the tool was to come "before the first new table" | **Fixed** (2): before the first new **money** table |
| **Backup encryption** | Archive encrypted, but the safety copy and nightly backups with the same data were not decided | **Fixed** (16.3), and own step 0a |
| | Key in `panel.env`, which the panel can read, against "the panel must not be able to change the archive" | **Fixed** (16.4): own file, root only |
| **Approval** | "Four" and "five" deletes, one approval per void, and 7 days | No contradiction |
| | The restore operator could also be the person who opens payments | **Fixed** (16.2, step 12; 9.5.1) |
| **Data retention** | Times were spread over the document, and nothing compared them | **Fixed:** the table below |
| **Recovery** | Connection list as proof; services left running | **Fixed** (16.2, 16.5) |
| | The window for 2a had the same gap | **Fixed** (6.3) |
| | Order of steps: 6.5 put the restore tool before 1a, section 14 did not | **Fixed** (6.5): 1a and 1b do not wait for it |
| | Question 11 "before 1c", but step 0 already needs a restored copy | **Fixed** (13, 17.4) |
| **Tests** | "MariaDB 10.11" against "the same version as production" | **Fixed** (7.1) |
| | "20 times" against "20 times and 200 without forcing" | **Fixed** (7.1): tests A-G against H-J |

**How long things are kept**

| Data | Today [Confirmed] | Plan |
|---|---|---|
| Payments, ledgers, collections, customers' charges | No timed deletion found in the code | Never deleted |
| `audit_log` | 365 days (`maintenance.py:743`) | Unchanged. Voids and approvals are kept in their own tables |
| `gateway_logs`, every bKash call | 400 days (`bkash.py:393`) | Unchanged |
| Sent messages (`outbox`) | 90 days (`maintenance.py:744`) | Unchanged |
| Request keys | None | 30 days. Forms: 12 hours |
| Claims, events, reviews, voids, requests, approvals, policies, appointments, `restore_runs` | None | Never deleted |
| `restore_archive` (rows in the database) | None | Never deleted by itself. D23 decides |
| Archive and safety copy (files) | Newest 3 safety copies | Until the list of lost bookings is settled, then as D23 says |
| Ordinary backups | 7 nightly, 14 on Drive, 7 from updates | Same numbers, encrypted |

**One effect to know:** an audit row older than a year is gone from the panel, but stays inside an archive that is kept for 5 years. If someone has a right to have their data deleted, the archive
must be considered too. Whether that applies is Unknown (D23).

### 16.8 Remaining risks and unknowns

Sections 12 and 14 stay valid. No risk was removed. These are new or have changed:

| # | Risk that remains | Why it cannot be closed here |
|---|---|---|
| 1 | Someone with root access can go around every step | No software on the same server can prevent it |
| 2 | A backup older than the last bookings always loses them. They are listed, not brought back | Balances and expiry dates would not fit |
| 3 | Payments taken in the portal's own bKash window while the panel is stopped | bKash may take the money. The background check finds it within 3 days, if the row exists in the restored data. If not: only the bKash statement |
| 4 | SMS from the phone app during the restore may be lost | Whether the app repeats them is Unknown (unknown 6) |
| 5 | Customers may be refused at sign-in while the tables are being loaded | Length Unknown |
| 6 | All copies of a key lost | Deliberate: there is no back door |
| 7 | Readable backups that already left the server | Cannot be called back |
| 8 | The restore tool itself is new, rarely used, and runs on the worst day | Only rehearsals help: at least once every 6 months |
| 9 | Two people who act together, or one person with both accounts | Only the owner's monthly check (9.5.1) |

New unknowns are 21-25 in section 12.

### 16.9 Final readiness assessment

| Question | Answer |
|---|---|
| Is the **document** ready for the owner's decisions? | **Yes.** Every question has a number, a recommendation and something it blocks. None has been answered |
| Is the **design** proven? | **No.** Only small programs in memory have been run |
| Are Tests A-J passed? | **No. None has been written or run.** H17-H24 neither |
| Is the production server known? | **No.** Version, settings, rights, disk, Google Drive copy and restore time are Unknown |
| May **database testing on a separate machine** begin? | Technically yes, once the owner approves it. It needs D11 for the place, and a copy of the data must be protected like the original |
| May **implementation** begin? | **No.** No step is approved. The only one that needs nothing but an approval is the **code part of step 0** (17.4) |
| May the **restore tool** be used on production? | **No**, not before H1-H24 and one rehearsal on a separate server have passed |

**Until then, for today's panel:** avoid a restore if at all possible. Today's restore is started from the panel, so the panel and the portal cannot be stopped first. If it cannot be
avoided: choose a quiet hour, stop the three timers and the gsm and sender services by hand, let nobody book, copy the safety copy to another place at once, and compare the bKash statement
afterwards. This lowers the risk but does not remove it. It is advice, not a tested procedure.

**This correction is not an approval.**

---

## 17. Correction 4.3: Owner Decision Register Clarification

Documentation only. No design was changed, and no new finding was added.

### 17.1 What was unclear

| # | Correction 4.2 | Correction 4.3 |
|---|---|---|
| 1 | A column "Written yes" with entries such as "**Yes, signed, with names**" for D15 | **Misleading.** It meant "required", but reads like "received". Nothing was ever signed or received. Now there are separate columns for required, received, decision and evidence |
| 2 | D12, D14, D18, D21, D26 and D27 block "nothing: the default is used" | **Wrong.** That treats silence as a yes. The owner must accept the default, or change it, before the step named |
| 3 | One column "safe default" mixed the advice with what holds without an answer. So D1, D2, D4, D6, D9 and D16 seemed to contradict section 13 | Two separate columns. The advice is now the same in 13, 16.6 and 17.3 |
| 4 | Question 19 let "an administrator" open payments, while 16.2 asks for a second person | Opening belongs to question 25: the independent checker |
| 5 | Question 22 and question 24 both asked about encrypting ordinary backups | Only question 24 asks it |
| 6 | Question 5 had no recommendation | It has one |
| 7 | Step 5 and the quick protection were missing from the list of steps | Added (17.4) |

### 17.2 Evidence of approval

**What was searched:** this document, `README.md`, `docs/DESIGN.md`, `docs/USER-GUIDE.md`, and the written instructions given for this document. **No answer to any of the 27 questions was found.**

| ID | What would count as evidence | Found | Status |
|---|---|---|---|
| D11 separate-server restore | Name of the person, the server, and the owner's yes | Nothing. The document only says that it is needed | **NOT PROVIDED** |
| D15 second person, deputy | The owner's signed appointment with both names (9.5.1), and the agreement of both people | Nothing. "Signed" in 9.5.1 and 13 describes the **required** form | **NOT PROVIDED** |
| D19 lost bookings | Name, and the owner's yes | Nothing | **NOT PROVIDED** |
| D20 no restore by hand | The owner's written rule | Nothing. A recommendation only | **NOT PROVIDED** |
| D22 keys, off-site copy | Names of the key holders, the second place, and the owner's yes | Nothing. No key exists yet | **NOT PROVIDED** |
| D24 existing backups | The owner's yes to encrypting, **and a separate yes to deleting**, with a list of the places | Nothing | **NOT PROVIDED** |
| D25 operator, checker | Two different names, and the owner's yes | Nothing | **NOT PROVIDED** |
| All others | The owner's written answer | Nothing | **NOT PROVIDED** |

**What counts:** the owner's own written words, with the number of the decision, the answer and the date, and where they are kept.

**What does not count:**

- a recommendation or default in this document
- a review that asks for a correction. The reviews asked, for example, that a real second person be named. That is a requirement, not an appointment
- an instruction to write or change this document
- silence, a message that was read, or a new account in the panel

Who the owner is, as a person, is not stated in the repository. No name was assumed.

### 17.3 Owner Decision Worksheet

For the owner to fill in. Two columns are empty because there is no answer yet. Please write "as recommended" or your own decision, and in the next column the date and where your written answer is kept.

| Decision ID | Question | Recommended Default | Owner's Decision | Approval Evidence | Blocked Step |
|---|---|---|---|---|---|
| D1 | May the TrxID of a void receipt be used again for the right customer? | Yes, by an administrator only |   |   | 4 |
| D2 | May a collector use a TrxID that waits as an unmatched SMS? | Yes, if the amount is the same |   |   | 2a |
| D3 | Where does the money go when a bKash renewal is reverted? | To the customer's balance, and the reseller's credit is taken back |   |   | 4 |
| D4 | Who may void, and up to what amount? | Staff with the tick within 48 hours, administrators after that. The amount limit is the owner's to set |   |   | 4 |
| D5 | May voiding a payment change a closed month? | No |   |   | 4 |
| D6 | Where is a TrxID required? | For customer and reseller balance. Optional for Activation at first |   |   | 2b |
| D7 | Who reviews the old errors, and who corrects them? | One named person |   |   | 0 (data part), 2a |
| D8 | Payments are never deleted, only marked void? | Yes |   |   | 3 |
| D9 | May a TrxID be used again when the payer cannot be proven? | Yes, by an administrator with a reason, marked "no evidence" |   |   | 4 |
| D10 | Who handles payments bKash took but the panel could not book? | One named person, daily. Refunds outside the panel |   |   | 2a |
| D11 | Who restores a backup on a separate server, and where? | One named person, on a server without connection to production |   |   | 0 (data part), 0b, 1c, 2a, 4 |
| D12 | Is a TrxID free again after a recharge is corrected to 0? | No |   |   | 2a |
| D13 | May the panel be stopped for release 2a? | Yes, required |   |   | 2a |
| D14 | Remove bKash from Mass Payment? | Yes |   |   | 2b |
| D15 | Who is the second person, and who the deputy? | Two real people, named by the owner (option A) |   |   | 4 |
| D16 | May SMS money in the wrong balance be moved? | Only what is still there |   |   | 4 |
| D17 | Safer setting against power cuts (E9)? | Yes, after measuring the speed |   |   | Its own change only |
| D18 | Message to the customer after a void? | App message only |   |   | 4 |
| D19 | Who enters lost bookings again after a restore? | One named person, who did not take that money |   |   | 0b |
| D20 | Is restoring by hand, outside the tool, forbidden once the tool exists? | Yes |   |   | 0b |
| D21 | How long is a money form valid? | 12 hours |   |   | 1c |
| D22 | Who keeps the keys, and which second place can the panel not delete? | Two copies of each key with different people or places. A USB disk or another server as second place |   |   | 0a, 0b |
| D23 | How long is evidence kept? | 5 years after the list of lost bookings is settled, unless the accountant says longer |   |   | Any deletion of evidence |
| D24 | Encrypt all ordinary backups, and what happens to the existing readable files? | Encrypt new ones. Delete the old ones after a new one has been restored as a test |   |   | 0a |
| D25 | Who runs a restore, and who checks it independently? | Two different named people |   |   | 0b |
| D26 | May a restore go ahead without an off-site copy? | No. An exception only in writing for that one restore |   |   | 0b |
| D27 | Does a void of a receipt or recharge paid by bKash always need approval (P9, P13, P14)? | Yes |   |   | 4 |

| | |
|---|---|
| Owner's name | |
| Date | |

**Filling in this table starts nothing.** It answers questions. Implementation needs the separate approval of 17.4.

### 17.4 Implementation gates

A step may start only when **all four** are there: its decisions, its technical conditions, the steps before it, and **the owner's written approval that names the step**. An answer to a question never
counts as that approval, not even when every question is answered.

| Step | Decisions needed | Technical conditions before it starts | Must pass before release | Approval of the step |
|---|---|---|---|---|
| **0, code part:** backup check (E7), window mode | None | None | A dump that fails is refused | **NOT GIVEN** |
| **0, data part:** restore on a copy, preflight queries | D7, D11 | A separate server; the copy protected like the original | Restore checked; results read by the owner | **NOT GIVEN** |
| **0a** encrypted backups | D22, D24 | 0 (code part) | H24; a backup opened with the key from the envelope | **NOT GIVEN** |
| **0b** restore tool | D11, D19, D20, D22, D25, D26 | 0, 0a; a whole test machine | H1-H24 for the tables that exist then, and a rehearsal | **NOT GIVEN** |
| **1a** locking, and the quick protection | None | 0 (code part); the result of query 0 from the owner | B, C3, F5; E1, E2, C4 | **NOT GIVEN** |
| **1b** one lock order, retry | None | 1a | C, D, F except F4; the existing suite | **NOT GIVEN** |
| **1c** request keys | D11, D21 | 0b, 1b | I, F4; H for this table | **NOT GIVEN** |
| **2a** TrxID registry | D2, D7, D10, D11, D12, D13 | 0b, 1c | A, E, G; H for these tables | **NOT GIVEN** |
| **2b** TrxID fields | D6, D14 | 2a | Entry points 9-14 | **NOT GIVEN** |
| **3** links and view | D8 | 1b | C1, C3, C5; all totals identical | **NOT GIVEN** |
| **4** void and approval | D1, D3, D4, D5, D9, D11, D15, D16, D18, D27 | 1c, 2a, 3 | J, H; C2, C6, E3; V1-V4 empty | **NOT GIVEN** |
| **5** reports | None of its own | 2a, 4 | Changes nothing | **NOT GIVEN** |
| Power cut setting (E9) | D17 | Speed measured on a copy | | **NOT GIVEN** |
| Deleting any evidence | D23 | | | **NOT GIVEN** |

**In short**

| Group | Steps |
|---|---|
| Can start after the owner's explicit approval **alone** | Only **0, code part** |
| Need approval and technical conditions, but no decision | 1a, 1b |
| Need approval, decisions **and** technical conditions | 0 (data part), 0a, 0b, 1c, 2a, 2b, 3, 4 |
| Follow from others | 5 |

Writing tests and running them on a separate machine also changes the repository or uses data. It needs its own written approval too.

### 17.5 Final consistency review

| Checked | Result |
|---|---|
| Questions 1-27 in 13, D1-D27 in 16.6, and the worksheet | Same numbers, same recommendations, same blocked steps |
| Steps in 14 (sequence), 15 and 17.4 | Same steps, same questions |
| Every decision blocks something | Yes. D17 and D23 block only their own action, not a step |
| Words such as "signed", "approved" or "received" | Each place describes a requirement, or a table and test that do not exist yet. None says that an approval was received |

**The state, stated plainly**

- **The design is not proven.** Only small programs in memory or with temporary files were run.
- **Tests A-J and H17-H24 have not passed.** They have not been written or run.
- **The production restore tool is not approved.** It does not exist.
- **Implementation is not approved,** for any step.
- **Owner decisions are still required:** all 27.

Work stops here until the owner gives an explicit written approval.

---

# Appendices: evidence and text kept from earlier revisions

## Appendix A. Repository state and method

| Item | Value |
|---|---|
| Branch | `main`, level with `origin/main` |
| Commit | `d14f67c` ("radius login") |
| Working tree before this report | Clean, no stashes |
| Working tree after | One new untracked file: this report |

### How the findings were checked

- The code was read at commit `d14f67c`. All line numbers refer to it.
- The scenarios in Appendix D were **run** against the real panel code on a throw-away local MariaDB 10.11.10, the same
  series CI uses. The script lives outside the repository. No production server or data was touched.
- For the races, the script held each request between its checks and its write, so both had passed their checks. This
  proves the outcome is possible. It does not measure how often it happens in production.
- Items marked *(read, not run)* come from reading the code only.
- The existing test suite was not re-run, because no code changed.
- For revision 2 nothing was written to any database. The code was read again, and the preflight queries were run on the
  local test database in read-only mode.
- For revisions 3 and 4 **no database was used at all**. All new table definitions and queries are unrun. For correction 4.1, the closing rule was tried with temporary files only (11.4.1), and for correction 4.2 the file format in memory only (16.4). The code was read again, and the lock orders were tried in an in-memory model (4.3).

### Facts that shape the design

- Connections use `autocommit=False` (`panel/db.py:73-84`). No isolation level is set, so MariaDB's default applies:
  **REPEATABLE READ** (confirmed on the test database; production was not checked).
- All money tables are InnoDB. There are no foreign keys.
- `gate()` reads the signed-in user before every page (`panel/app.py:339`). That first plain `SELECT` fixes the request's
  snapshot. **Every later plain `SELECT` sees data as it was then, even after the request has waited for a lock.** Only
  locking reads (`FOR UPDATE`), updates and the request's own changes show current data. This is the root cause of B, E1 and E2.
- The panel runs 4 workers with 8 threads each (`install.sh:667`), so requests do overlap.
- No code handles or retries a deadlock (error 1213) or lock timeout (1205).

---

## Appendix B. Finding verification

### Finding A: global TrxID uniqueness: Confirmed

| Claim to verify | Result |
|---|---|
| Uniqueness is per table only | Confirmed. `uq_trx` exists separately on `topups` (`sql/panel_schema.sql:787`), `portal_payments` (805), `sms_payments` (998), `collections` (1264) |
| Two workflows can book one TrxID at once | Confirmed by running it (A2) |
| It can happen without a race | Confirmed (A1, A1b). **This is worse than the original finding** |
| A failed lookup counts as "not found" | Confirmed (A3) |
| Case or trailing spaces bypass the check | Not reproduced. Both collations ignore them, and typed values are upper-cased |
| Empty values bypass the check | Partly. Empty becomes NULL, and NULLs never collide. A bKash answer without a `trxID` would be credited with no TrxID *(read, not run)* |

### Finding B: concurrent collection: Confirmed

| Claim to verify | Result |
|---|---|
| Due is calculated before any lock | Confirmed (`panel/mod_collect.py:341-342`; posting starts at 398) |
| A package can be renewed twice | Confirmed (B1) |
| One charge can be paid twice | Confirmed (B2). The affected-row count at line 471 is ignored |
| The form token prevents duplicates | Only for the **same** form: confirmed safe (B1c). Two forms or two collectors have two tokens |
| The daily limit is safe | No (B3): 1,000 taken against a limit of 600 |
| The 10-minute repeat check is safe | No. It is a plain read before the write; B1 and B2 both passed it |
| Everything is in one transaction | Confirmed. `post()` never commits; `collect_one()` commits once (403) |
| Deadlocks are possible | Confirmed (B6), because lock order differs between workflows |

### Finding C: payment deletion: Confirmed

| Claim to verify | Result |
|---|---|
| Any payment can be deleted | Confirmed. `payment_delete()` (`panel/mod_accounting.py:176-185`) checks no type, age or dependency |
| Related records are reconciled | No. Only the `payments` row goes. The button and message do say the expiry is not changed, so that part is deliberate |
| Audit evidence remains | Weak: username and amount only. No payment number, method, date, note or reason. Audit rows are erased after 365 days (`panel/maintenance.py:743`) |
| Revert and void are safe | Mostly. They lock, refuse double use and reverse balances, but also hard-delete the payment row |

---

## Appendix C. Evidence

### A. Every place that takes a bKash TrxID

| Workflow | Code | Checks other tables? | Own guard | Transaction |
|---|---|---|---|---|
| Collector | `mod_collect.py:372-380`, insert 429 | Yes, plain read | `uq_trx` | One |
| Top-up by hand | `mod_bkash_report.py:214-263` | Yes, plain read | `uq_trx` | One |
| SMS (phone or modem) | `mod_bksms.py:289-337`, `gsmd.py:59` | Yes, plain read | `uq_trx`; row committed first as `working` | Two |
| Unmatched SMS booked by an administrator | `mod_bksms.py:478-504` | Yes, plain read | Status claim | Two |
| **Portal checkout** | `bkash.py:269-306` | **No** | `uq_trx`, status `pending` | One |
| **Seller top-up checkout** | `bkash.py:332-362` | **No** | `uq_trx`, status `pending` | One |

- `settle_portal()` and `settle_topup()` say "already booked somewhere else" on a collision (`bkash.py:281-285`), but the
  key they rely on only covers their own table.
- `trx_used()` (`mod_bkash_report.py:197-211`) catches every exception and moves on to the next table.
- It also treats *any* SMS row as "booked", including `unmatched` and `ignored` ones that moved no money.
- **bKash money can also be entered with no TrxID at all:** `/payments/add` (`mod_accounting.py:137`), customer balance
  (`mod_subview.py:262`), Mass Payment (`mod_subs.py:690`), Activation and Renew (`mod_subs.py:780`, `app.py:1142`),
  reseller balance (`mod_people.py:972`). No uniqueness rule can protect these until they ask for a TrxID.
- Accepted lengths differ: collector 8-12, by hand 6-20, SMS 6-20. Columns are 32 or 64 wide.
- If the service stops between the two SMS transactions, the row stays `working`, is hidden from the list
  (`mod_bkash_report.py:335`) and blocks that TrxID *(read, not run)*.

### B. Locks taken today

| Workflow | Order |
|---|---|
| Activation, collection, SMS and portal renewal | seller, then customer |
| Add balance, as a seller (`mod_subview.py:279-288`) | seller, then customer |
| Auto renew (`maintenance.py:258`, then 299-310) | customer, then seller |
| Revert (`mod_extras.py:164-200`) | payment, then customer, then seller |
| Void a collection (`mod_collect.py:714-768`) | collection, then customer, then payment, then seller |

The two opposite orders (seller first, customer first) are what deadlocks.

### C. What "Delete payment" leaves behind

| Record | After deletion |
|---|---|
| Customer expiry, status, balance, RADIUS | Unchanged |
| Reseller's package cost | Not refunded |
| Upline profit already paid out | Kept; its `payment_credits` rows become orphans, and the profit report's join drops them (`mod_reports.py:163`) |
| Extra charge it paid | Still marked paid |
| Collection receipt | Still "posted"; the collector's cash in hand is unchanged |
| `sms_payments.payment_id`, `portal_payments.payment_ref` | Point to nothing |
| Revenue, daily report, cashflow, ledger page | The amount disappears, for past periods too |
| Customer notifications already sent | Not corrected |

Permission: Accounting **edit** plus the `inv.reverse` tick (`permcatalog.py:235`); sellers are always refused. No reason
and no second approval are asked for.

Other places that delete or change financial history:

- `undo_renewal()` (`mod_extras.py:158-213`): customer, reseller and upline are reversed; then the row is deleted.
- `_undo()` (`mod_collect.py:733-768`): finds its payments by **searching note text**, not by a link.
- `charge_delete()` (`mod_subs.py:909-916`): removes a charge even when it is paid.
- `charges_bulk()` (`mod_extras.py:333-374`): "unpaid" deletes a payment matched by note; "paid" does not check whether
  the charge was already paid; "delete" removes charges that are already paid.

### Related problems found

- **E1. Cash deposits** (`mod_collect.py:570-580`). The code locks the collector's row, but the next read uses the old
  snapshot, so the lock does not do what its comment says.
- **E2. Recharge correction** (`mod_accounting.py:367-390`). Same mistake: the earlier corrections are read from the old
  snapshot.
- **E3. Revert of a bKash renewal.** Revert does not know the customer's payment was also credited to the reseller
  (`mod_bksms.py:171`, `bkash.py:309`).
- **E4. Renew from balance** (`app.py:1159-1163`) writes back a balance read earlier, so a payment made in between can be
  lost *(read, not run)*.
- **E5. POS approval codes** have no uniqueness check, so one slip can be used twice *(read, not run)*.
- **E6. A hidden deadlock can leave half a booking** *(read, not run)*. A deadlock cancels the **whole** transaction. Four places
  catch every error and carry on: `appnotify.add()` (`appnotify.py:25`), `radius.sync_subscriber()` (`radius.py:213`),
  `undo_renewal()` (`mod_extras.py:209`) and `_to_balance()` (`mod_bksms.py:194`). If the deadlock happens there, the earlier
  writes are gone, but the later ones are committed and the user sees success. Unlikely, but it must be fixed before any
  retry is added, because a retry cannot see a hidden error.
- **E7. A failed database dump can pass as a good backup.** In `update.sh:115-119` the group of commands ends with `true`, so the
  dump's own failure is lost. `gzip -t` only checks the compression. The same shell logic was run with a fake dump that
  fails, and it was accepted. The panel's own backup does check for the end marker (`backuplib.py:201-204`).
### New findings in revision 3

All read in the code at `d14f67c`, not run. None is a report of something that happened.

- **E8. Mass renewal from the customer list is one transaction** (`app.py:1395-1415`). It takes the seller's row, then a customer, then the next
  customer, and commits only at the end. Until then, everyone who touches one of those customers or that seller waits. One deadlock undoes the
  whole batch. Revision 2 said every mass action commits after each customer; this one does not.
- **E9. Durability setting** (`install.sh:379`). See 11.6.
- **E10. Deleted customer** (`bkash.py:292-294`). `settle_portal()` reads the customer and uses the name at once. If the customer was deleted
  (`app.py:1221`) while the payment was waiting, this is an error, everything is rolled back, and the next check fails the same way. bKash has the money
  and nobody is told.
- **E11. Maintenance can write old login data** (`maintenance.py:420-463`). `apply_plan_states()` picks up to 2,000 expired customers and rewrites
  their RADIUS rows from a snapshot taken at the start (`_resync()`, lines 414-417), in one transaction. A customer who pays in between can be put back into
  the expired group. No later step that repairs this was found. The database must be tested to confirm it. *(Inferred)*
- **E12. Restore keeps newer tables** (`backuplib.py:240-257`). See 11.2 and 11.3.
- **E13. No request key on the server.** Only the collection form has one (`collect_form.html:70`). `subscriber_renew()` (`app.py:1143`), `subscriber_balance()`
  (`mod_subview.py:263`), `payment_add()` (`mod_accounting.py:138`), Mass Payment, `admin_balance()` and `user_transfer()` would book the same form twice. The Activation
  window disables its button in the browser only.
- **E14. SMS money in the wrong balance** (`mod_bksms.py:189`). The ledger line has no `kind`, and `subscriber_ledger_reverse()` refuses anything but `topup`
  (`mod_subview.py:323`). The office can take the amount off by hand, but then nothing links the two, and a reseller keeps their credit.
- **E15. Deleting a person** (`mod_people.py:1392-1408`). `admin_delete()` does not look at the balance, unlike `my_user_delete()` (line 532). Afterwards
  `undo_renewal()` finds no row for the payer and stops with an error (`mod_extras.py:184-186`). Nothing is half saved, but the renewal can no longer be reverted.
- **E16. bKash's own TrxID is not checked** (`bkash.py:274`, `336`). It is only cut to 64 characters.
- **E17. Maintenance during an update** (`update.sh:199`). See 6.2.
- **E18. Unconfirmed payments are dropped after 3 days** (`bkash.py:30`, `401-404`). The row stays `pending`. The bKash report shows it, but nothing points it out.

### New findings in revision 4 and corrections 4.1 and 4.2

Read in the code at `d14f67c`, not run. None is a report of something that happened.

- **E19. Payments go on during a restore** (`backuplib.py:723-770`). The restore starts as a separate process (`143-148`) and stops nothing. No check for a running
  restore was found in `app.py`, `maintenance.py`, `gsmd.py` or `mod_collect.py`. Money booked after the safety copy was taken, and before its table is replaced, is in
  neither the restored data nor the safety copy.
- **E20. Safety copies are removed** (`backuplib.py:265`). Only the newest 3 are kept. An older one can be the only place where the bookings of that time still exist.
- **E21. Numbers are used again.** Receipt numbers are made from the row number (`mod_collect.py:442`). A dump normally carries the counter of its own time, so after
  loading an older one, numbers already printed on receipts can be given to other customers. *(The counter part is Inferred, not tried.)*
- **E22. Ledger lines do not name their payment.** `sub_ledger` has no such column, and `user_ledger.ref_id` is filled only by corrections (`mod_accounting.py:387`).
  The link is in the note text (`mod_extras.py:178-179`, `mod_subs.py:544`). Revert also deletes the profit records (`mod_extras.py:200`).
- **E23. Backups are not encrypted.** The file holds the whole database: customers, payments and RADIUS logins (`backuplib.py:8-15`). It is stored locally and sent to Google Drive as
  it is (`598-620`). No checksum is saved, so a damaged copy shows only when someone opens it. Panel secrets such as the bKash keys are encrypted inside the database if
  `PANEL_SETTINGS_KEY` is set (`db.py:88-95`). Whether the Drive copy is switched on in production is Unknown.
- **E24. A restore sends old messages again.** Waiting rows in `outbox` and `coa_queue` come back with the backup. Nothing in `job_restore()` or `after_restore()` (`backuplib.py:479-499`)
  looks at them, and `sender.py:47` sends everything that is `pending`. *(Inferred from code.)*
- **E25. A bKash payment can be booked twice after a restore.** A portal or top-up row that was `pending` in the backup and was booked later is `pending` again. The background check books it
  (`bkash.py:401-411`), and someone may enter the same payment by hand as "lost". *(Inferred from code.)*
- **E26. More than money is lost.** Customers, staff, packages and routers added after the backup disappear, with their RADIUS logins. `isp-panel-fwsync` then removes the firewall rule of every
  router that is no longer in the table (`deploy/isp-panel-fwsync:74-75`). *(Inferred from code.)*

---

## Appendix D. Reproduction scenarios and results

Run for revision 1 on the local test database. Not repeated since.

"At once" means both requests had passed their checks before either wrote.

| # | Steps | Result |
|---|---|---|
| A1 | Office adds TrxID T to a reseller by hand. Later the portal confirms a payment with the same T | Reseller +500 **and** customer renewed |
| A1b | Collector books T. Later a seller top-up settles with T | Both booked |
| A2 | Customer gives T to a collector while the bKash SMS arrives | Renewed twice: expiry +60 days from one payment |
| A3 | The `collections` lookup raises a database error | `trx_used()` returns "not used" |
| A4 | T sits in SMS as `ignored`; a collector enters it | Refused as "already booked", though no money was ever booked |
| B1 | Two collectors take 500 each from one expired customer, at once | Two receipts, +60 days |
| B1c | The same form submitted twice, at once | One receipt. **Correct** |
| B2 | Two collectors take 300 for one 300 charge, at once | Two receipts, two payments, balance 0. **The second 300 is credited to nothing** |
| B3 | One collector, limit 600, two 500 collections at once | 1,000 accepted. An earlier run, with customers that had no RADIUS rows, ended in a deadlock instead and took 500 |
| B6 | A collection on a reseller's customer against a transaction that locks customer then seller, as auto renew does | Deadlock. One side is rolled back in full; a panel user would see an error page |
| C1 | Collection renews a customer; the payment is deleted; then the receipt is voided | Receipt void, "everything it did was undone", **expiry still +30 days** |
| C2 | Delete a sub-reseller customer's renewal | Cost 450 not refunded, upline's 50 kept, orphan credit row |
| C3 | Collector is paid a 200 charge; office uses Mass Status > unpaid | Charge is due again, receipt and payment both remain |
| C4 | Mass Status > paid twice, at once | Two payments for one charge |
| C5 | Charges "Extra" 100 and "Extra" 250 collected separately; void the 100 receipt | The **250** charge becomes unpaid, and the 100 stays paid |
| C6 | Void a bKash receipt, enter the same TrxID for the right customer | Refused for ever |
| E1 | Collector holds 500, hands over 500 twice at once | Two deposits, 1,000 in total |
| E2 | A 1,000 recharge corrected to 400 twice at once | Balance falls by 1,200 instead of 600 |
| E3 | Reseller's customer pays 500 by bKash SMS, is renewed, then reverted | Reseller keeps the full 500; the customer has neither the renewal nor the money |

One more test showed two collections for **different** customers deadlocking. It only happened when the test customers had no
RADIUS rows. With rows present, as in production, it did not occur in 12 tries. It is not counted as a finding, but is
another reason to add retries.

---

## Appendix E. Root causes

| Cause | Symptoms |
|---|---|
| 1. Decisions are made from reads taken before the lock, or from an old snapshot after it | B1-B3, E1, E2 |
| 2. Affected-row counts are ignored | B2, C4 |
| 3. No single owner of "this TrxID is used" | A1-A4, C6 |
| 4. No agreed lock order and no retry | B6 |
| 5. Records are linked by note text instead of ids | C1, C3, C5 |
| 6. Posted history is deleted rather than reversed | C1, C2 |
| 7. No record of which balances a payment moved | E3 |
| 8. Broad error handling hides database errors | A3, E6 |
| 9. The backup check does not test the dump | E7 |
| 10. No key for a submitted form | E13 |
| 11. A payment without its customer or payer has no place to go | E10, E15, E18 |

---

## Appendix F. What depends on `payments.id`, and the three void designs

### What depends on `payments.id`

The database has no foreign keys, and its only triggers are on RADIUS tables (`panel_schema.sql:972`, `975`). So nothing stops a
payment from disappearing. Found by searching all panel code, templates and SQL:

| Dependent | Where | If the payment row is gone |
|---|---|---|
| `payment_credits.payment_id` | Written `mod_subs.py:258`; read `mod_reports.py:163`, `mod_extras.py:192` | Upline profit drops out of the report |
| `portal_payments.payment_ref` | Written `bkash.py:298`; read `mod_portal.py:513`, `mod_bkash_report.py:102` | Customer's receipt loses its details |
| `sms_payments.payment_id` | Written `mod_bksms.py:231` | Points to nothing |
| Receipt page and link | `mod_accounting.py:165`, `mod_portal.py:402`, `bkash_payments.html:52`, `payments.html:36`, `subscriber_view.html:201` | "Page not found" for a receipt the customer may hold on paper |
| Activate & Print | `mod_subs.py:790` | Not affected later |
| Message and notification keys | `core.py:725`, `appnotify.py:52` | Key to a missing payment |
| Text in ledgers, audit and the CSV export | `mod_extras.py:179`, `212`, `mod_accounting.py:126` | Number that cannot be looked up |

**What depends on the row being there, or on the order of ids**

| Use | Where |
|---|---|
| "Last renewal" for Revert: newest id first | `mod_extras.py:145` |
| Last activation, customer's payment list, portal list | `mod_subview.py:79`, `101`, `app.py:1119`, `mod_portal.py:296` |
| Customer filters by renewal | `core.py:396`, `420` |
| BTRC report: last activity | `mod_btrc.py:84` |
| Revenue, profit, cashflow, staff totals, daily Telegram report | `dash.py`, `dailyreport.py`, `alertlib.py`, `mod_reports.py`, `mod_accounting.py`, `mod_ledger.py`, `mod_ops.py`, `mod_people.py` |
| Links by **note text** | `mod_collect.py:750`, `757`, `mod_extras.py:362` |

In total, **55 lines in 15 files read `payments`**, and 4 places delete from it: `mod_accounting.py:181`, `mod_collect.py:755`,
`mod_extras.py:201`, `mod_extras.py:365`.

### The three designs

| | 1. Status on the row | 2. Row stays, plus a void record | 3. Copy and delete (revision 1) |
|---|---|---|---|
| Links and printed receipts keep working | Yes | Yes | **No, all of the first table breaks** |
| Who, when and why | On a row that can be changed | Separate record, only added to | Separate record |
| Reports if a reader is missed | Counts a void payment | Counts a void payment | Correct |
| Old code after a rollback | Counts void payments | Counts void payments | Correct, but void payments are invisible |
| Fits "history is never deleted" | Yes | Yes | **No** |

### Recommendation: design 2

Design 3 was chosen in revision 1 to avoid touching the 55 readers. The trace shows it only moves the damage: it makes **every**
void do to links and receipts what Delete does today. Design 2 keeps the evidence, and its one weakness can be tested for.

- The payment row stays and is not changed, except for two new columns, `voided_at` and `void_id`.
- `payment_voids` holds one row per void, and `payment_void_lines` one row for each payment, charge and ledger line it touched (9.4). Never purged.
- `payment_credits` rows stay as well.
- A view, `payments_live`, shows only payments where `voided_at` is empty. **All readers switch to it,** except the receipt page, the
  void list and the void code itself. A void receipt says **VOID** across it.
- A test fails if any other code reads `payments` directly. This closes the "missed reader" weakness.

---

## Appendix G. Preflight and reconciliation queries

### Preflight: read-only queries

Run them on a **restored copy** of a backup if possible. If they must run on production, choose a quiet hour. Start the session
like this, so that nothing can be written and no query runs for more than 30 seconds:

```sql
SET SESSION TRANSACTION READ ONLY;
SET SESSION max_statement_time = 30;
```

Start the client with `--default-character-set=utf8mb4`.

```sql
-- 0. Run this first: the facts the design relies on
SELECT VERSION() AS version, @@tx_isolation AS isolation, @@innodb_rollback_on_timeout AS rollback_on_timeout,
       @@innodb_lock_wait_timeout AS lock_wait, (SELECT COUNT(*) FROM payments) AS payments,
       (SELECT COUNT(*) FROM collections) AS collections, (SELECT COUNT(*) FROM user_ledger) AS user_ledger;

-- 1. One TrxID booked in more than one table today
SELECT trx, COUNT(*) AS n, SUM(amount) AS total, GROUP_CONCAT(src ORDER BY at) AS places FROM (
  SELECT UPPER(TRIM(trx_id)) COLLATE utf8mb4_unicode_ci AS trx, CONCAT('topup#', id) AS src, amount, created_at AS at
    FROM topups WHERE status = 'completed' AND trx_id <> ''
  UNION ALL SELECT UPPER(TRIM(trx_id)) COLLATE utf8mb4_unicode_ci, CONCAT('portal#', id), amount, created_at
    FROM portal_payments WHERE status = 'completed' AND trx_id <> ''
  UNION ALL SELECT UPPER(TRIM(trx_id)) COLLATE utf8mb4_unicode_ci, CONCAT('sms#', id), amount, created_at
    FROM sms_payments WHERE status IN ('renewed', 'balance') AND trx_id <> ''
  UNION ALL SELECT UPPER(TRIM(trx_id)) COLLATE utf8mb4_unicode_ci, CONCAT('collection#', id), amount, created_at
    FROM collections WHERE status = 'posted' AND trx_id <> ''
) t GROUP BY trx HAVING COUNT(*) > 1;

-- 2. The same, read from the ledger text: also finds duplicates whose TrxID migration 0004 cleared
SELECT trx, COUNT(*) AS n, GROUP_CONCAT(src ORDER BY at) AS places FROM (
  SELECT UPPER(SUBSTRING_INDEX(REGEXP_SUBSTR(note, '^bKash [A-Za-z0-9]{6,20}'), ' ', -1)) COLLATE utf8mb4_unicode_ci AS trx,
         CONCAT('user_ledger#', id) AS src, created_at AS at
    FROM user_ledger WHERE method = 'bkash' AND amount > 0 AND note LIKE 'bKash %'
  UNION ALL SELECT UPPER(SUBSTRING_INDEX(REGEXP_SUBSTR(note, '^bKash [A-Za-z0-9]{6,20}'), ' ', -1)) COLLATE utf8mb4_unicode_ci,
         CONCAT('payment#', id), paid_at FROM payments WHERE note LIKE 'bKash %'
  UNION ALL SELECT UPPER(SUBSTRING_INDEX(REGEXP_SUBSTR(note, '^bKash [A-Za-z0-9]{6,20}'), ' ', -1)) COLLATE utf8mb4_unicode_ci,
         CONCAT('sub_ledger#', id), created_at FROM sub_ledger WHERE amount > 0 AND note LIKE 'bKash %'
  UNION ALL SELECT UPPER(TRIM(trx_id)) COLLATE utf8mb4_unicode_ci, CONCAT('collection#', id), created_at
    FROM collections WHERE status = 'posted' AND trx_id <> ''
) t WHERE trx REGEXP '[0-9]' GROUP BY trx HAVING COUNT(*) > 1;

-- 3. bKash money booked with no TrxID, every entry point (change the outer SELECT to t.* to see the rows)
SELECT src, COUNT(*) AS n, SUM(amount) AS total, MIN(at) AS first, MAX(at) AS last FROM (
  SELECT IF(payment_id = 'manual', 'topup by hand', 'topup checkout') AS src, id, amount, created_at AS at
    FROM topups WHERE status = 'completed' AND COALESCE(trx_id, '') = ''
  UNION ALL SELECT 'portal checkout', id, amount, created_at FROM portal_payments WHERE status = 'completed' AND COALESCE(trx_id, '') = ''
  UNION ALL SELECT 'collection', id, amount, created_at FROM collections
    WHERE method = 'bkash' AND status = 'posted' AND COALESCE(trx_id, '') = ''
  UNION ALL SELECT 'sms', id, amount, created_at FROM sms_payments WHERE status IN ('renewed', 'balance') AND trx_id = ''
  UNION ALL SELECT IF(days_added > 0, 'renew or activation', 'payments page'), id, amount, paid_at FROM payments
    WHERE method LIKE 'bkash%' AND note NOT LIKE '%receipt CR-%'
      AND id NOT IN (SELECT payment_ref FROM portal_payments WHERE payment_ref IS NOT NULL)
      AND id NOT IN (SELECT payment_id FROM sms_payments WHERE payment_id IS NOT NULL)
      AND BINARY note NOT REGEXP '(?=[A-Z0-9]*[A-Z])(?=[A-Z0-9]*[0-9])[A-Z0-9]{6,20}'
  UNION ALL SELECT 'customer balance', id, amount, created_at FROM sub_ledger
    WHERE amount > 0 AND reversed_at IS NULL AND (note LIKE 'Payment (bKash)%' OR note LIKE 'Mass payment (bKash)%')
      AND BINARY note NOT REGEXP '(?=[A-Z0-9]*[A-Z])(?=[A-Z0-9]*[0-9])[A-Z0-9]{6,20}'
  UNION ALL SELECT IF(method = 'bkash', 'user balance', 'user balance from parent'), id, amount, created_at FROM user_ledger
    WHERE amount > 0 AND (method = 'bkash' OR (method = 'transfer' AND note LIKE '%(by %, bkash)%'))
      AND BINARY note NOT REGEXP '(?=[A-Z0-9]*[A-Z])(?=[A-Z0-9]*[0-9])[A-Z0-9]{6,20}'
) t GROUP BY src;

-- 4. Links that point to a payment that no longer exists
SELECT 'upline profit' AS link, c.id, c.payment_id, c.amount FROM payment_credits c LEFT JOIN payments p ON p.id = c.payment_id WHERE p.id IS NULL
UNION ALL SELECT 'sms', s.id, s.payment_id, s.amount FROM sms_payments s LEFT JOIN payments p ON p.id = s.payment_id
  WHERE s.payment_id IS NOT NULL AND p.id IS NULL
UNION ALL SELECT 'portal', t.id, t.payment_ref, t.amount FROM portal_payments t LEFT JOIN payments p ON p.id = t.payment_ref
  WHERE t.payment_ref IS NOT NULL AND p.id IS NULL;

-- 5. SMS left half-way
SELECT id, trx_id, amount, created_at FROM sms_payments WHERE status = 'working' AND created_at < NOW() - INTERVAL 10 MINUTE;

-- 6. Collectors who handed over more than they took; void_cash explains the harmless cases
SELECT a.username, COALESCE(c.took, 0) AS took, COALESCE(c.void_cash, 0) AS void_cash, d.confirmed, d.waiting FROM (
  SELECT collector_id, SUM(IF(status = 'confirmed', amount, 0)) AS confirmed, SUM(IF(status = 'pending', amount, 0)) AS waiting
    FROM collection_deposits GROUP BY collector_id) d
JOIN panel_admins a ON a.id = d.collector_id
LEFT JOIN (SELECT collector_id, SUM(IF(status = 'posted', amount, 0)) AS took, SUM(IF(status = 'void', amount, 0)) AS void_cash
    FROM collections WHERE method = 'cash' GROUP BY collector_id) c ON c.collector_id = a.id
WHERE d.confirmed + d.waiting > COALESCE(c.took, 0) + 0.01;

-- 7. Two collections from one customer within 2 minutes, whatever the amount
SELECT a.receipt_no, b.receipt_no AS second_receipt, a.username, a.amount, b.amount AS second_amount, a.created_at
FROM collections a JOIN collections b ON b.subscriber_id = a.subscriber_id AND b.id > a.id
 AND b.created_at BETWEEN a.created_at AND a.created_at + INTERVAL 2 MINUTE
WHERE a.status = 'posted' AND b.status = 'posted' ORDER BY a.id DESC LIMIT 500;

-- 8. Two renewals of one customer within 10 minutes, from any source
SELECT a.id, b.id AS second_id, a.username, a.amount, a.method, b.method AS second_method, a.paid_at, b.paid_at AS second_at
FROM payments a JOIN payments b ON b.subscriber_id = a.subscriber_id AND b.id > a.id AND b.days_added > 0
 AND b.paid_at BETWEEN a.paid_at AND a.paid_at + INTERVAL 10 MINUTE
WHERE a.days_added > 0 ORDER BY a.id DESC LIMIT 500;

-- 9. More payments for a charge than charges marked paid (double payment, or "unpaid" that left its payment behind)
SELECT p.subscriber_id, p.name, p.n AS payments, COALESCE(c.n, 0) AS paid_charges, p.total FROM (
  SELECT subscriber_id, SUBSTRING_INDEX(SUBSTRING(note, 12), '; ', 1) COLLATE utf8mb4_unicode_ci AS name, COUNT(*) AS n, SUM(amount) AS total
    FROM payments WHERE days_added = 0 AND note LIKE 'Extra fee: %' GROUP BY 1, 2) p
LEFT JOIN (SELECT subscriber_id, name COLLATE utf8mb4_unicode_ci AS name, COUNT(*) AS n FROM sub_charges WHERE paid = 1 GROUP BY 1, 2) c
  ON c.subscriber_id = p.subscriber_id AND c.name = p.name
WHERE p.n > COALESCE(c.n, 0) LIMIT 500;

-- 10. Posted receipts whose payment was deleted
SELECT c.receipt_no, c.username, c.amount, c.result, c.created_at FROM collections c
WHERE c.status = 'posted' AND (c.result LIKE 'renewed to%' OR c.result LIKE '%paid %') AND NOT EXISTS (
  SELECT 1 FROM payments p WHERE p.subscriber_id = c.subscriber_id
   AND p.note COLLATE utf8mb4_unicode_ci LIKE CONCAT('%receipt ', c.receipt_no COLLATE utf8mb4_unicode_ci, '%')) LIMIT 500;

-- 11. Void receipts whose renewal was not undone (audit rows last 365 days, so older ones cannot be judged)
SELECT c.receipt_no, c.username, c.amount, c.result, c.void_at FROM collections c
LEFT JOIN (SELECT target COLLATE utf8mb4_unicode_ci AS target, created_at FROM audit_log WHERE action = 'renewal_reverted') l
  ON l.target = c.username COLLATE utf8mb4_unicode_ci
 AND l.created_at BETWEEN c.void_at - INTERVAL 10 SECOND AND c.void_at + INTERVAL 10 SECOND
WHERE c.status = 'void' AND c.result LIKE 'renewed to%' AND c.void_at > NOW() - INTERVAL 360 DAY AND l.target IS NULL LIMIT 500;

-- 12. The same recharge corrected twice by the same amount within a minute
SELECT a.ref_id, a.user_id, a.amount, a.created_at, b.created_at AS second_at FROM user_ledger a
JOIN user_ledger b ON b.ref_id = a.ref_id AND b.id > a.id AND b.method = 'correction' AND b.amount = a.amount
 AND b.created_at <= a.created_at + INTERVAL 1 MINUTE WHERE a.method = 'correction';

-- 13. Payments deleted in the last year
SELECT admin, target, detail, created_at FROM audit_log WHERE action = 'payment_deleted' ORDER BY id DESC LIMIT 500;
```

### How to read the results

| Query | Can show harmless rows | Can miss |
|---|---|---|
| 1 | A recharge later corrected to 0 | TrxIDs cleared by migration 0004 (see 2), and anything entered without one |
| 2 | Two notes typed by hand that start alike | TrxIDs without a digit, and deleted payments |
| 3 | Genuine payments where nobody typed the number. **This shows how large the gap is, not errors** | Money recorded as cash but paid by bKash. A word that looks like a TrxID hides its row |
| 4 | **Normal after every Revert**, which deletes the payment but not the link | Rows reverted before the link column existed |
| 5 | An old SMS that is being matched at that moment. Run it again | Nothing known |
| 6 | Cash handed over before its receipt was voided: compare with `void_cash` | A double deposit later covered by new cash |
| 7, 8 | A customer who really paid twice, or two renewals made on purpose | Repeats further apart |
| 9 | A charge deleted after it was paid | Charges with the same name that cancel out |
| 10 | A receipt whose renewal was reverted the normal way | Receipts with no money-related result text |
| 11 | Nothing known | Voids older than the audit log (365 days) |
| 12 | Two corrections made on purpose | Double corrections more than a minute apart |
| 13 | Deliberate deletions | Anything older than 365 days |

Daily limit breaches (B3) have no query: the limit may have been different on that day, and it is not stored.

### What was wrong in the first version

| Problem | Fix |
|---|---|
| The missing-TrxID query only looked at top-ups and portal payments | Now covers collections, SMS, payments, customer balance and user balance |
| Duplicates cleared by migration 0004 were only counted, not found | Query 2 reads the number from the ledger text |
| Orphan check covered upline profit only | Query 4 adds SMS and portal links |
| Repeat check needed equal amounts and only saw collections | Query 7 drops the amount; query 8 covers all sources |
| Nothing looked for B2, C1, C4, E2 or deleted payments | Queries 9-13 |
| Tables with different collations stopped the query with an error | Every comparison between tables now names the collation |

### What was checked

- All 14 ran without error on the local test database, with writing switched off.
- Queries 2, 3 and 7-12 were also given small made-up rows inside the query itself, and returned exactly the expected rows.
  Query 1 found the one duplicate in the test data.
- **Speed on production-sized data was not measured.** The test tables have a few rows. The query plans show that most of them
  read whole tables once, and that 8 and 10 use the customer index. On the tiny test tables, 7 and 12 were planned without
  an index, so watch those two. The 30-second limit stops any query that turns out slow.

### Added in revision 3: query 14

**Not run.** For findings E10 and E18, and for payments bKash took but the panel refused.

```sql
-- 14. bKash may have the money, the panel did not book it
SELECT 'portal' AS src, id, payment_id, amount, status, message, created_at FROM portal_payments
 WHERE (status = 'pending' AND payment_id <> '' AND created_at < NOW() - INTERVAL 3 DAY)
    OR (status = 'failed' AND (message LIKE 'PAID %' OR message LIKE 'BKASH CONFIRMED%' OR message LIKE 'Trx % is already booked%'))
UNION ALL
SELECT 'topup', id, payment_id, amount, status, message, created_at FROM topups
 WHERE (status = 'pending' AND payment_id <> '' AND created_at < NOW() - INTERVAL 3 DAY)
    OR (status = 'failed' AND (message LIKE 'PAID %' OR message LIKE 'BKASH CONFIRMED%' OR message LIKE 'Trx % is already booked%'));
```

A `pending` row here does not prove that the customer paid. Compare it with the bKash statement.

---

## Appendix H. Test evidence and other tests

### What has really been run

"Run" means executed on the local test database on 2026-12-20. **No part of the new design has been built, so none of it has passed a
test.**

| Subject | The problem today | The proposed fix |
|---|---|---|
| A1, A1b, A2 same TrxID twice | Run: booked twice | Claim on a unique key: run with a simple table. Full flow: **not yet performed** |
| B1 package, B2 charge | Run: booked twice | Run with a temporary change in memory, customer lock only: booked once |
| **B3 daily limit** | Run twice: once 1,000 against 600, once a deadlock | **Not yet performed** |
| E1 deposits | Run: 500 handed over twice | Run with a temporary change in memory: once |
| **E2 recharge correction** | Run: 5,000 became 3,800 instead of 4,400 | **Not yet performed** |
| **Retry after a deadlock** | Run (B6): one side undone in full, error 1213 reaches the user | **Not yet performed** |
| **Retry after a lock timeout** | **Not yet performed.** Only the server setting was read | **Not yet performed** |
| **Outside actions not repeated** | Not applicable: there is no retry today. Queue design confirmed by reading | **Not yet performed** |
| **Same person as collector and seller** | **Not yet performed.** Found by reading | **Not yet performed** |
| **TrxID release and reuse by the right customer** | Run (C6): refused for ever | **Not yet performed** |
| **Void and all dependent records** | Run: C1, C2, C3, C5 and E3 leave wrong records | **Not yet performed** |
| Hidden deadlock (E6) | **Not yet performed.** Found by reading | **Not yet performed** |
| Failed dump accepted (E7) | Run: the shell logic only, with a fake dump | **Not yet performed** |

Already in `tests/test_pages.py`, one request after another and not at the same moment: reverting twice, voiding twice, a recharge
correction, a deposit above the cash in hand, reversing a top-up. They were not re-run for this report.

### Tests to add

CI already runs `tests/test_pages.py` on MariaDB 10.11. Races need real threads with separate connections, held at a fixed point, so
results do not depend on timing.

| Kind | Test | Passes when |
|---|---|---|
| Unit | TrxID clean-up: case, spaces, length | Same number, same claim |
| Unit | Lock helper called after a write | It raises an error, and the write is not lost |
| Integration | Each TrxID source against each other source, in both orders | The second is always refused |
| Concurrency | A2, B1, B2, C4, E1 | One booking |
| Concurrency | **B3:** limit 600, two collections of 500 for different customers | One booked, one refused, total 500 |
| Concurrency | **E2:** 1,000 corrected to 400 twice at once | One correction line, balance 4,400 |
| Concurrency | **Same person:** a former seller, now a collector, hands over cash while their old renewal is voided | Both finish, no deadlock, balance right |
| Retry | **1213**, by two requests in opposite order | Second try succeeds. One receipt, one payment, one SMS |
| Retry | **1205**, by holding a lock longer than the limit | Nothing from the first try remains. Booked once |
| Retry | 1213 raised inside `appnotify.add()` (E6) | The error is passed on, and nothing is half saved |
| Retry | Connection lost during commit | Correct answer from the token, no second booking |
| Side effects | Every outside call fails the test if used during a retry | No such call. One `outbox`, one `sub_notifications` row |
| Failure | Database error during a claim | Nothing booked |
| Failure | SMS renewal fails and the money goes to the balance | Claim still held |
| TrxID reuse | Void, then book again for the **right** customer | Booked. Events show booked, released, rebooked |
| TrxID reuse | Wrong customer, wrong amount, or by a collector | Refused |
| TrxID reuse | Two administrators at once | One succeeds |
| Void | Each payment type in 9.2, checking expiry, balance, seller cost, upline profit, charge, receipt, links, RADIUS and every report | All correct, links still open |
| Void | Void twice, one after another and at once | Undone once |
| Void | Guard: code reads `payments` directly | The test fails |
| Migration | Load run twice, and while payments are being added | Same result, no claim missing, balances unchanged |
| Backup | Dump that fails. Restore of a database with the view | Update stops. View works |
| Permissions | Seller, collector and staff without the tick; no reason given | Refused |
| Regression | Full existing suite; revenue before and after on the same data | Identical |

The concurrency tests above are replaced by the detailed plan in section 7. The others stay as they are.

---

## Appendix I. Withdrawn text of revision 2

Kept for the record. **Do not build from this.**

**Lock order of revision 2** (replaced by 4.1)

| Step | Rows | Order |
|---|---|---|
| 1 | The payment's own source row: `portal_payments`, `topups` or `sms_payments` | One row |
| 2 | `trx_claims` | One row |
| 3 | Customer | By id |
| 4 | `sub_charges`, `collections`, `payments` | That table order, each by id |
| 5 | **All `panel_admins` rows together:** collector, package payer, sellers above | By id, each once |
| 6 | Ledgers, notifications, RADIUS rows | Inserted last |

**Loading steps of revision 2** (replaced by 6.4; step 4 is the mistake)

1. The new tables are created before the new code starts.
2. The new code claims every new payment at once. It **also** looks in the four old tables, so an old booking without a claim is
   still refused.
3. The load runs from maintenance **after** the old code has stopped, in small groups of about 200 rows.
4. For each row: insert the claim, then lock the source row and check that it is still booked. If it was voided meanwhile, leave the
   claim `released`. The order is the same as in 6.1.
5. If the TrxID is already claimed by another row, write a `historic` case in `trx_reviews`. **No balance, expiry or payment is
   changed.**
6. It can be repeated at any time, and only adds what is missing.

**Old and new code at the same time** (replaced by 6.2 and 6.3)

`update.sh` reloads the panel without stopping it. Old workers may finish their requests for up to 120 seconds
(`install.sh:667`). During that time:

| Case | Risk | Protection |
|---|---|---|
| Old code books first | None | New code checks the old tables too |
| New code books first, old code second | Same gap as today | Old code's own check catches it for collectors, SMS and recharges by hand, not for portal and top-up checkout |
| Both at the same moment | Same gap as today | Found by the load, and listed |
| Old locking and new locking together | A deadlock | One side is undone in full, and the user tries again |

To close the gap completely, stop the panel for about a minute during that one release. Customers stay online, because FreeRADIUS is
not touched. It is a choice for the owner (question 13).

**Why collectors and sellers are locked in one step** (still valid: step 5 of 4.1)

**Can a collector and a seller be the same row?** Yes.

- Collectors and sellers share one table, `panel_admins`, and each person has **one** role at a time.
- While collecting, they are different people: the collector must have the role `collector` (`mod_collect.py:45`), and only a seller
  role is charged (`mod_subs.py:261-273`).
- But an administrator can change a role (`mod_people.py:1166`, `1220`). Old records keep the person's id in `payments.payer_id`,
  `payment_credits.user_id` and `collections.collector_id`. **Voiding an old renewal can therefore refund a person who is now a
  collector.**
- In revision 1 that person would be locked at step 2 in one request and at step 6 in another: a deadlock.
- Locking all `panel_admins` rows in one step, by id, removes the problem. The same row is simply locked once.

**Void rules of revision 2** (replaced by 9.2)

| Payment | Void does | Refused when |
|---|---|---|
| Added by hand | Removes it from revenue | Already void |
| Extra charge | Charge unpaid again | The charge no longer exists |
| Renewal by hand | As Revert today: expiry, package, balance, reseller cost, upline profit, RADIUS | Older than 48 hours, expiry changed, or balance already spent |
| Auto renew | Same, with no cost refund (`cost_paid = 0`) | Same |
| From a collection | Sends the user to void the **receipt** | Always, from Payments |
| bKash SMS or portal | Undoes the renewal **and** settles the received money (question 3), takes back the seller credit | Seller has already spent it, unless an administrator approves |

---

## Appendix J. Withdrawn text of revision 3

Kept for the record. **Do not build from this.**

**Request key** (replaced by 5.5)

**Rule 3 needs a key to look up,** and most forms have none (E13). Proposed table:

```sql
CREATE TABLE IF NOT EXISTS op_requests (           -- one row per submitted money form, kept 30 days
  op_key      VARCHAR(48)  NOT NULL PRIMARY KEY,   -- made when the form is shown
  action      VARCHAR(32)  NOT NULL,
  actor       VARCHAR(64)  NOT NULL,
  result_ref  VARCHAR(64)  NOT NULL DEFAULT '',    -- receipt, payment or ledger number
  created_at  DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_created (created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
```

The key is saved in the same transaction as the money. If it is there, the money was saved; if not, it was not. The same table stops a
double click. **Until it exists, nothing with an unknown commit result is retried**, and the user is asked to check the ledger.

| Entry point | What identifies the request today |
|---|---|
| Collection | `form_token`, unique (`panel_schema.sql:1265`) |
| Portal, top-up | The row's `pending` status |
| SMS | `trx_id`, unique, and the status `working` |
| Auto renew | The expiry date, read under the lock (`maintenance.py:258-260`) |
| Activation | Only the browser disables the button (`static/js/activation.js:236`) |
| Renew, Add Balance, Payments, Mass Payment, user balance, transfers | **Nothing found** |

**Void record and approval** (replaced by 9.4 and 9.5)

**Design 2 of revision 2 stays** (comparison in Appendix F): the original row is kept and a separate void record is added.

```sql
CREATE TABLE IF NOT EXISTS payment_voids (         -- only ever added to, never purged
  id              INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  kind            VARCHAR(16)  NOT NULL,           -- payment / collection / sub_ledger / deposit
  ref_id          INT UNSIGNED NOT NULL,           -- the original row
  void_type       VARCHAR(8)   NOT NULL,           -- P1 ... P17
  amount          DECIMAL(12,2) NOT NULL,
  customer_change DECIMAL(12,2) NOT NULL DEFAULT 0,
  seller_change   DECIMAL(12,2) NOT NULL DEFAULT 0,
  upline_change   DECIMAL(12,2) NOT NULL DEFAULT 0,
  detail          TEXT NOT NULL,                   -- ledger line numbers, old and new expiry
  reason          VARCHAR(255) NOT NULL,
  requested_by    VARCHAR(64)  NOT NULL,
  approved_by     VARCHAR(64)  NULL,               -- another person, when 9.4 requires it
  created_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uq_original (kind, ref_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS void_requests (         -- waiting for the second person
  id            INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  kind          VARCHAR(16)  NOT NULL,
  ref_id        INT UNSIGNED NOT NULL,
  reason        VARCHAR(255) NOT NULL,
  requested_by  VARCHAR(64)  NOT NULL,
  requested_at  DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  state         VARCHAR(12)  NOT NULL DEFAULT 'waiting',   -- waiting / approved / refused / expired
  decided_by    VARCHAR(64)  NULL,
  decided_at    DATETIME NULL,
  KEY idx_state (state, requested_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
```

| Must be guaranteed | How |
|---|---|
| The original is not deleted | All four `DELETE FROM payments` are removed. A test fails if one appears again |
| A separate record | One `payment_voids` row per void |
| Opposite ledger entries | Each balance change writes one line in the same transaction. No change without a line, no line without a change |
| Reversed only once | Three layers: the customer row is locked; `UPDATE payments SET voided_at = NOW() WHERE id = ? AND voided_at IS NULL` must change one row; `uq_original` is unique |
| Partial failure can be retried | One transaction. Any error undoes all of it, and 5.4 applies. Messages and the disconnect are queue rows in the same transaction |
| Permission | `inv.reverse` and a reason of at least 3 characters. Never sellers or collectors |
| Second person | Table below. `approved_by` must differ from `requested_by`, checked by the server when the approval is carried out |
| Evidence is kept | `payments`, `payment_credits`, claims, events and voids are never purged |

**When a second person must approve** [Proposed, question 15]. Today nothing in the panel asks for a second approval.

- bKash money (P10-P12), and a confirmed deposit (P17)
- A payment older than 48 hours, or from an earlier month
- An amount above the owner's limit (question 4)
- A void that would leave a seller's balance below 0

At approval everything is checked **again under the locks**. If something changed since the request, it is refused. If there is only one
administrator, this rule cannot work as written. How many there are is Unknown.

**Refused, always:** already void; a later renewal, charge or refund depends on it, and it is named; the customer has spent the money; the links needed
to undo it are missing (this closes C1); the customer or the paying person was deleted (E15).

**Links by id:** `payments.collection_id` and `payments.charge_id`. Old rows without them keep the note search, but void must **refuse** when it cannot find
what the receipt says it did.

**Two releases, so that a rollback is safe:** release 3 adds the column, the view `payments_live` and switches the readers. No payment can be void yet, so
every total must be identical. Release 4 turns void on. From then on the code may go back to release 3, but **not further**.

**Restore** (replaced by 11.2 to 11.4; "empty" is the mistake)

| Point | Status |
|---|---|
| A restore with the panel's own code works on this database | **Unverified.** No test calls `load_dump()` |
| Restoring **replaces only the tables in the file** (`load_dump()`, `backuplib.py:240-257`). Newer tables keep their rows (E12) | Confirmed from code |
| A safety backup is made first and put back if the restore fails (`backuplib.py:732-751`) | Confirmed from code, not run |
| Migrations missing from the backup run again (`backuplib.py:450-461`) | Confirmed from code. So 0007 and later must be safe on data that already has the tables |
| The time a restore takes | Unknown |

**After release 2a, the restore must also** empty `trx_claims`, `op_requests` and the other new tables if they are not in the file, then run the load. Otherwise claims of
payments that no longer exist block real ones.

**Restore check, before step 2a and again before step 4**

1. Make a full backup from the panel's Backup page.
2. Restore it on a **separate** server or a test database, **never over production**.
3. Compare the row counts and sums of `payments`, `collections`, `topups`, `portal_payments`, `sms_payments`, `sub_ledger` and `user_ledger`,
   and the total balance of customers and users.
4. Open one receipt and one customer page on the copy.
5. Write down the date, the file name, the time it took and the result.

**Question 15** (replaced in section 13; the last sentence is the mistake)

15. **Second person:** must another administrator approve the risky voids listed in 9.4? Are there at least two administrators?
    *Recommended: yes. With only one, use a 24-hour wait and a Telegram message instead.*

---

## Appendix K. Withdrawn text of correction 4.1

Kept for the record. **Do not build from this.**

**Restore steps** (replaced by 16.2). Mistakes: the services keep running, the connection list is taken as proof, and old messages and pending payments are not considered.

1. **Close the money side** with the state file and the lock of 11.4.1. A file, not a database setting, because the database is about to be replaced. Pages then
   answer "Maintenance", and the services do no work. Stopping the panel service instead would probably end the restore too, because the panel starts
   it as its own child process (`backuplib.py:143-148`). *(Read, not run.)*
2. Wait for the lock, then check the connection list. If something is left, stop and open again. Nothing has changed yet.
3. Make the safety copy and the archive (11.4.2). Check both, copy both off-site, and compare. **Without a checked second copy the load does not start.**
4. Load the backup, then bring the schema up to date (`apply_schema()`). **If the load fails,** put the safety copy back and open again. The archive is not used,
   because nothing was lost.
5. Set the row number counters. Put the evidence back by the rules of 11.3. This step can be started again at any point: rows that are already there are skipped.
6. Compare claims with their sources, and voids with their payments. Run V1-V4 and the nightly check (8.7).
7. Show the **list of lost bookings**: everything booked after the backup, with customer, amount, method, TrxID, receipt and who took it. Also every **unfinished** bKash payment
   started after the backup: the customer may have paid, but the panel has no row for it any more.
8. An administrator reads the result and opens payments. **If a check fails, they stay closed.**

**Maintenance window** (replaced by 6.3)

1. Make and check a full backup (section 11).
2. Stop `isp-panel-maint.timer`, and wait until `isp-panel-maint.service` has finished.
3. Stop `isp-panel-gsm` and `isp-panel`.
4. Check that no panel connection is left in the database's process list.
5. Create the tables, swap the code, start everything.
6. Book one small test payment, then open the panel.

**Which questions block which step** (replaced by 16.6)

**Mandatory: the step cannot start without an answer**

| Question | Needed before |
|---|---|
| 11 restore check | Step 1c, and again for 2a |
| 22 key and second place | Step 0b |
| 19 lost bookings, 20 restores by hand | Step 1c |
| 7 who reviews, **13 window** | Step 2a |
| 2 unmatched SMS, 10 payments under review | Step 2a |
| 6 TrxID required where | Step 2b |
| 8 keep void payments | Step 3 |
| 1 and 9 reuse of a TrxID | Step 4 |
| 3 where the money goes, 4 who may void, 5 past months, 15 second person, 16 wrong balance | Step 4 |

**Optional: the recommendation is used if there is no answer:** 12, 14, 17, 18, 21, 23, and the amount limit in 4.

**Steps 0, 1a and 1b need no answer**, only approval. They do not depend on 0b.

**Decision register of correction 4.2** (replaced by 16.6 and 17.4). **Careful: "Written yes" meant "required", not "received".** No approval existed.

The number is the question's number in section 13, where the full text is. **None has been answered yet.** "Written yes" means: silence, or my recommendation, is not enough.

| ID | Question | Why it matters | Safe default | Blocks | Written yes |
|---|---|---|---|---|---|
| D1 | May the TrxID of a void receipt be used again? | Otherwise a corrected payment can never be booked | No reuse | Step 4 | Yes |
| D2 | May a collector use a TrxID that waits as an unmatched SMS? | Who gets that money | No: the office matches it | Step 2a | Yes |
| D3 | Where does the money go when a bKash renewal is reverted? | Today the customer loses it (E3) | No revert of bKash renewals | Step 4 | Yes |
| D4 | Who may void, and up to what amount? | Limits misuse | Administrators only, every void approved | Step 4 | Yes |
| D5 | May a closed month still change? | Old reports change | No | Step 4 | Yes |
| D6 | Where is a TrxID required? | 6 of 14 entry points cannot be protected | Required everywhere | Step 2b | Yes |
| D7 | Who reviews old errors? | Lists without a person are not used | Nobody changes anything | Step 2a. Also reading the results of step 0 | Yes |
| D8 | Payments are never deleted, only void? | The base of the void design | Yes | Step 3 | Yes |
| D9 | Reuse without proof of the payer? | Money could go to the wrong person | No | Step 4 | Yes |
| D10 | Who handles payments bKash took but the panel could not book? | The customer has paid | They wait in the list, nothing is credited | Step 2a | Yes |
| D11 | Who restores a backup on a separate server, and where? | Without it nothing is known about the backups | None possible | **Step 0, data part**; 0b, 1c, 2a, 4 | Yes |
| D12 | Is a TrxID free after a recharge is corrected to 0? | Double use | No | Nothing | No |
| D13 | May the panel be stopped for release 2a? | Without it a TrxID can be booked twice | Do not release 2a | Step 2a | Yes |
| D14 | Remove bKash from Mass Payment? | One TrxID cannot cover many customers | Yes | Nothing | No |
| D15 | Who is the second person, and the deputy? | An account is not a person | Risky voids stay closed | Step 4 | **Yes, signed, with names** |
| D16 | May SMS money in the wrong balance be moved? | Who bears the loss | No | Step 4 | Yes |
| D17 | Safer setting against power cuts (E9)? | Speed against safety | Leave it as it is until measured. The risk stays | Nothing | Yes, for the change itself |
| D18 | Message to the customer after a void? | Information | App message only | Nothing | No |
| D19 | Who enters lost bookings again? | The customer has paid | Payments stay closed after a restore | **Step 0b** | Yes |
| D20 | No restore by hand outside the tool? | It would go around every protection | Yes | **Step 0b** | Yes |
| D21 | How long is a money form valid? | Old forms | 12 hours | Nothing | No |
| D22 | Who keeps the keys, and which second place can the panel not delete? | Without it: no recovery, or no real archive | No encryption and no restore tool | **Steps 0a and 0b** | **Yes, with names** |
| D23 | How long is evidence kept? | Law, tax, and customers' privacy | Delete nothing | Nothing now. Any deletion later | Yes, before deleting |
| **D24** | Encrypt all ordinary backups? What happens to the existing readable files? | They hold customer data and logins (E23) | Encrypt new ones. Keep the old ones until a new one has been restored as a test, then delete | **Step 0a** | Yes, because files are deleted |
| **D25** | Who runs a restore, and who checks it? | Root on the server, and a second pair of eyes | No restore with the new tool | **Step 0b** | Yes, with names |
| **D26** | May a restore go ahead without an off-site copy? | One broken disk would then lose everything | **No** | Nothing: the default is used | Yes, for each exception |
| **D27** | Does a void of a **collector's receipt or recharge paid by bKash** always need approval? | It frees a TrxID (P9, P13, P14) | Yes, always | Nothing: the default is used | Only to loosen it |

**What can start, and what is missing for it.** Every step also needs the owner's written approval that names the step. No answer above is an approval.

| Step | Without any decision? | Missing |
|---|---|---|
| **0, code part:** backup check (E7), window mode | **Yes** | Approval only |
| **0, data part:** restore on a copy, preflight queries | No | D11, D7 |
| **0a** encrypted backups | No | D22, D24 |
| **0b** restore tool | No | D11, D19, D20, D22, D25, and 0a |
| **1a, 1b** locking and retry | **Yes** | 0 (code part), and the result of query 0 from the owner |
| 1c request keys | No | 0b, and D11 again |
| 2a registry | No | D2, D7, D10, D11, D13 |
| 2b TrxID fields | No | D6 |
| 3 links and view | No | D8 |
| 4 void | No | D1, D3, D4, D5, D9, D11, **D15**, D16 |

**Needs the owner personally, and no one else may answer:** D4, D13, D15, D16, D22, D23, D24 and D26.
