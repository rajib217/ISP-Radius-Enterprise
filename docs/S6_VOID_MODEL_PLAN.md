# S6: void and reversal model (plan only)

Status: **plan only, nothing implemented.** Written 2026-12-23 after S5, E5 and S5b. Facts below were read from the code at commit `1c1fb13` (routes, `mod_extras.undo_renewal`, `mod_collect._undo`, `mod_accounting.payment_delete`, `mod_subview.subscriber_ledger_reverse`); counts were made with grep. Rules as before: tests first and shown red, one approval per part, no commit without a say-so, nothing on production.

## 1. What exists today (inventory)

| Route | What it does | Problem |
|---|---|---|
| `POST /payments/<id>/delete` (`mod_accounting.payment_delete`) | Hard `DELETE` of a payment row, only for plain payments (refused for anything a workflow made, since R5) | The row is gone for good; no record who removed what |
| `POST /subscribers/<id>/revert` (`mod_extras.undo_renewal`) | Reverts the last renewal (within `REVERT_HOURS` = 48): expiry, balance, reseller cost refunded, upline profit taken back | Hard-deletes the `payments` row and its `payment_credits`; E3: for a bKash renewal the customer's money (and the seller credit) is not handled; the TrxID stays booked |
| `POST /collections/<id>/void` (`mod_collect._undo`) | Marks the receipt `void` (row kept, good), undoes balance, charges and renewal | Finds its ledger lines by a regular expression over note text (E22, U-10); hard-deletes the charge payments; the TrxID stays blocked by `collections.uq_trx` and by its claim (C6) |
| `POST /subscribers/<id>/ledger/<lid>/reverse` | Reverses a balance top-up: `reversed_at` plus a new `reversal` line | The one route that is already append-only (the model to copy). E14: an SMS-booked balance line has no `kind`, so it cannot use it |
| `POST /cashflow/topup/<lid>/correct` | Correction of a reseller recharge: new `correction` ledger line | Append-only already |
| gateway payments (`topups`, `portal_payments` completed) | No void at all | A wrong gateway booking can only be undone by Revert (portal) or by hand |
| `POST /cashflow/<id>/delete` | Hard delete of an income / expense line | Out of the payment chain; see 5 |

Size: 61 places read `payments` (`FROM payments` / `JOIN payments`) in 15 modules (dashboard 7, reports 9, accounting 12, people 6, extras 6, daily report 4, ...); 5 hard `DELETE` statements on `payments` / `payment_credits` (accounting 1, collect 1, extras 3). `payments` has no `voided_at`, no view for live rows; `payments.charge_id` and `collection_id` exist since R5 but old rows have no links (`links_complete` is not a column; E22 / U-10).

## 2. Findings and what closes each

| Finding | Closed by |
|---|---|
| C1, C2 (deleting or voiding leaves expiry, cost, profit, charges behind) | One void function that undoes every effect from linked rows and writes a void record; hard deletes of money rows removed |
| C5, E22, U-10 (links in note text) | Links by id (`payment_id`, `ledger id`, `charge_id`, `collection_id`) stored in the void record; old rows without links get an explicit "ordinary correction" path, never a guess from text |
| E3 (bKash renewal revert loses the customer's money) | Decision D-S6-2 below |
| E14 (SMS balance line cannot be reversed) | Give every balance line a `kind` (migration for new rows; old SMS lines get a kind by their note pattern in a reviewed, read-only list first) |
| C6 (void bKash receipt keeps its TrxID blocked) | Decision D-S6-1 below; `trx_claims.state = 'released'` |
| C3, U-04, E15 | Already fixed in R5; the new tests must keep passing |

## 3. Design

1. **`payment_voids`** (append-only): `id, source_table, source_id, kind, reason (required), voided_by, voided_at, op_key (S4 request key), customer_id`, and **`void_lines`**: `void_id, table_name, row_id, amount, effect` (one line per reversing entry written: balance line, reseller refund, profit take-back, charge reopened, expiry change). Nothing is deleted; a void row is never changed.
2. **`payments.voided_at` / `void_id`** (additive columns): a voided payment stays as a row. A view `payments_live` (`WHERE voided_at IS NULL`) is what totals read; the 61 readers are switched to it **in the last part**, with a before/after totals comparison on a copy of data (equal figures before any void; the voided amount gone after).
3. **One function** `core.void_money(kind, id, reason)` used by every route above, run inside the S4/S5 lock order (customer, request key, claim, people), refusing (and changing nothing) when a later renewal or payment makes the undo unsafe, as Revert does today. The existing routes keep their URLs and permissions (Administrator only, as now) and call it.
4. **TrxID release (C6)**: only through the same function, only by the Administrator, with the reason, only when the booking is voided and no money from it remains; sets the claim `released`, so a later booking may use that TrxID. Never automatic.
5. **Request key and audit**: every void form carries an S4 key; every void writes the audit line and the void record in one transaction.
6. **Restore**: voids are normal rows in the dump; no extra rebuild rule.

## 4. Decisions I need from you (I will not guess these)

* **D-S6-1 (C6, TrxID after a void): DECIDED 2026-12-23, option (b):** the Administrator's void releases the TrxID, with the required reason, in the same transaction; never automatically, never by anyone else. (Options were: (a) never released, (b) released by the Administrator's void with a reason, (c) released only for hand-typed bookings.)
* *(original text of D-S6-1 follows)* (a) never released (today's rule), (b) released by the Administrator's void with a reason (recommended: a TrxID that was typed wrongly can then be booked correctly), (c) released only for hand-typed bookings, never for gateway ones.
* **D-S6-2 (E3, a bKash renewal that is reverted): DECIDED 2026-12-23, recommended option (b):** the revert puts the amount the customer paid into the customer's balance and takes the seller's credit back, in the same transaction; the void record marks "refund due" when the office must also repay the customer outside the panel (option (c) is shown, not enforced).
* *(original text of D-S6-2 follows)*
* **D-S6-2 (E3, a bKash renewal that is reverted):** the customer paid real money on bKash. Options: (a) refuse Revert for gateway-paid renewals and require a refund through bKash first, (b) revert and put the paid amount into the customer's balance, (c) revert and mark the payment "refund due" for the office to settle with bKash. Recommended: (b) for a fast fix, with the seller's credit taken back in the same step, and (c) shown on the void record when the office must also repay the customer outside the panel.
* **D-S6-3 (old rows, U-10): DECIDED 2026-12-23, recommended option:** a row without exact links is never voided by matching note text; the panel offers only an ordinary correction for it.
* *(original text of D-S6-3 follows)*
* **D-S6-3 (old rows, U-10):** rows without exact links: leave the note-text matching as it is (it already refuses when the notes do not add up), or refuse every void of an old row and offer only an ordinary correction (recommended; safer, more manual work).
* **D-S6-4 (window): DECIDED 2026-12-23:** no time limit for the Administrator: a renewal can be voided at any time while it is still the customer's last one (the 48-hour `REVERT_HOURS` limit is dropped for the Administrator; the check "the expiry is still the one this renewal set" stays). Nobody else can void.
* *(original text of D-S6-4 follows)*
* **D-S6-4 (window):** keep the 48-hour limit for Revert, or let the Administrator void a renewal at any time while it is still the customer's last one.

## 5. Parts (each its own approval; tests first)

1. **Read-only groundwork:** a report of every `payments` / ledger row that cannot be linked exactly (old rows), and the list of the 61 readers with what each sums. No change to code.
2. **Schema and function without routes:** `payment_voids`, `void_lines`, `payments.voided_at`, the function, unit tests on disposable data (every effect, every refusal, concurrency of two voids of one payment, rollback).
3. **Collection void and Revert on the function:** `collections/<id>/void`, `subscribers/<id>/revert`; hard deletes removed; E3 and C6 per the decisions; browser check.
4. **Gateway payments and SMS balance lines:** void for completed portal / top-up payments (new), E14 `kind`, Administrator-only; claim release per D-S6-1.
5. **Readers:** the view `payments_live` and the 61 readers, one module at a time, each with a before/after comparison; this part needs a short maintenance window only if a reader is wrong, not for the schema.
6. **Remove remaining hard deletes** (`payment_delete` for plain payments becomes a void with a reason) and the final regression (pages, money, PAY, S4, S5, update-sequence), browser check of every void screen, report.

## 6. Risks and limits

* It touches every total and report: a missed reader shows a voided payment as income. Part 5 is the dangerous one; the comparison test is mandatory.
* A void changes expiry and may disconnect a customer (RADIUS sync): tested through the existing `undo_renewal` path, but never run against a real router here.
* Old data (no links) cannot be voided exactly; the plan refuses rather than guesses.
* Production not accessed; the data copy for the comparison must come from you (or I use generated data and say so).

## 7. What I suggest first

D-S6-1 to D-S6-4 are decided (section 4). Next: approve part 1 (read-only groundwork) and part 2 (schema and function). Parts 3 to 6 follow one at a time.

## 8. Parts 1 and 2 as built (2026-12-23)

**Part 1 (read-only).** `deploy/scan-unlinked-money.sql` (four read-only SELECTs: a summary of the rows that cannot be voided exactly, the renewals without revert data, payments that name a receipt or charge only in their note, SMS balance lines without a `kind`) and `docs/S6_READERS.md` (the 61 readers of `payments` in 15 files, generated by grep with a rough guess of what each does: 31 sum or count money, 30 list rows). Test `S6.scan_unlinked` (the file is four SELECTs with no write word, and it lists a planted old renewal). The scan was not run on real data.

**Part 2 (schema and function, no route calls it yet).**
* `sql/panel_schema.sql`: tables `payment_voids` (unique key `uq_source (source_table, source_id)`: one void per row, enforced by the database) and `void_lines`; columns `payments.voided_at`, `payments.void_id`, `payment_credits.voided_at`. Additive, idempotent. **No view `payments_live` yet** (part 5): a view in the dump would change what backup, restore and the table lists see, and nothing reads it before the readers are switched.
* `panel/voidlib.py`: `void_payment(pid, reason)` and `VoidRefused`. It never commits. Order: customer (`lock_customer`), payment row, TrxID claim, people (`lock_people`), then ledgers. Refuses (writes nothing): reason under 3 letters; payment missing or already void; a collection's payment or one with `receipt CR-` in the note; a payment linked from a gateway or SMS row (parts 3 and 4); a renewal without revert data (D-S6-3); not the customer's last non-void renewal; expiry changed since; the balance money it returns was spent. The 48-hour limit is not applied (D-S6-4).
* Effects of a renewal: expiry, status, package, RADIUS (and the expired-session notice when it goes back to expired); the money it took from the balance back (`sub_ledger` line); the seller's cost refunded and the upline profit taken back (`user_ledger` lines); profit rows marked void, not deleted; a linked paid charge reopened by id; the bKash TrxID of a hand entry released (`trx_claims.state = 'released'`, recorded in `payment_voids.trx_released`); the payment marked void, not deleted; every row written is named in `void_lines`.
* `core.claim_trx` takes over a released claim for the next booking (under the same lock), so a voided TrxID can be booked again, not before.
* **Scope note:** the plan's part 2 listed the function for every kind; the effects of a collection receipt and of gateway rows are parts 3 and 4, and the function refuses them for now, so no unsafe partial void exists. `refund_due` exists in `payment_voids` but nothing sets it yet (it belongs to the gateway void, D-S6-2).
* **Tests (all new, red before):** `S6.void_schema`, `S6.void_renewal_effects`, `S6.void_reseller_effects`, `S6.void_balance_renewal`, `S6.void_refusals` (eight refusals, each changing nothing), `S6.void_plain_and_trxid`, `S6.void_concurrent` (four voids at once: one done, the reseller refunded once; twice), `S6.void_rollback` (no commit by itself; a simulated RADIUS failure leaves nothing).
* **Not done:** no route, no form, no browser check (nothing in the UI calls the function yet); the old Revert, receipt void and payment delete are unchanged and still delete rows (parts 3 and 6).

## 9. Part 3 as built (2026-12-23)

* **Routes on the functions:** `collections/<id>/void` -> `voidlib.void_collection` (Administrator only; money_retry; request key); `subscribers/<id>/revert` -> `voidlib.void_payment` (permission `sub.revert`, customer scope, a reason box; Administrator without the 48-hour limit; others keep it). The charges bulk "unpaid" voids the payment found by `charge_id` (`void_payment(..., locked=True)`); a payment without `charge_id` is left (ordinary correction). Removed: `mod_extras.undo_renewal`, `mod_collect._undo`.
* **Rules decided on the way (flagged to you):** an older receipt is voided by its unique receipt number (your answer); the "no later payment" rule is the old Revert rule kept (not only "last renewal"), so a later plain payment blocks the void until it is voided; a bKash renewal's TrxID stays booked when its money moves to the balance (releasing it would let one real payment be booked twice); a collection's TrxID and POS slip are released (the receipt's own TrxID copy is cleared because of `uq_trx`, the TrxID stays in the void record); `void_collection` may write some rows before it refuses, so the route rolls back.
* **Pulled forward from part 5:** the views `payments_live` / `payment_credits_live` and the switch of 55 readers (see report R15), because a void that keeps its rows would otherwise be counted in every total. Part 5 now only needs: a before/after totals comparison on real data, and a second reading of every reader for the "lists rows" kind.
* **Tests:** `S6.collection_void_effects`, `_old_receipt`, `_trxid_and_pos`, `_refusals`, `_concurrent`; `S6.revert_route`, `S6.revert_bkash_renewal`, `S6.charge_unpaid_voids`, `S6.no_hard_deletes_in_void_paths`, `S6.readers_exclude_void`; `S6.void_refusals` adapted (a seller-owned customer's gateway renewal without its credit link is refused; an admin-owned one is allowed).

## 10. Part 4 as built (2026-12-23)

Done differently from the first outline, to avoid two rules for one thing: (a) a bKash renewal paid online or by SMS is already voided through `void_payment` (part 3, E3), so part 4 adds to that function instead of a separate portal void: it marks the gateway row (`voided` / back to Needs a match) and takes `refund_outside`; (b) a seller's recharge was already cancellable through Cashflow's correction to 0, so that path now calls `void_topup`; (c) only the SMS balance booking needed a new function (`void_sms`). Details and the one reading of D-S6-2 (c) that I chose are in report R16. Voids by row: payments (`payments`), receipts (`collections`), SMS balance (`sub_ledger`), recharges (`user_ledger`): one void per source row, enforced by the unique key; a re-booked SMS can be voided again because each booking writes its own ledger line.

## 11. Parts 5 and 6 as built (2026-12-23)

Part 5: the readers were switched in part 3 (55 places, views `payments_live` / `payment_credits_live`); part 5 became the check: test `S6.totals_before_after` (generated data). Part 6: Payments > Delete is a void; the Voids page `/payments/voids`; no `DELETE FROM payments` / `payment_credits` is left in `panel/`. Open after S6: the real-data comparison (needs a copy), an in-panel way to make the "ordinary correction" for rows the void refuses (U-10), S7 (reconciliation job and constraints).
