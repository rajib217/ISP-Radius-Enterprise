# Plans: S5b (TrxID on every bKash entry), E5 (POS approval code), S6 (void and reversal model)

Status: **plans only, nothing implemented, nothing committed.** Written after S5 step 4. Each part needs its own approval; tests are written first and shown red, as for S4 and S5. Sources: `docs/REMEDIATION_MASTER_REPORT.md`, `docs/FULL_PROJECT_HEALTH_AUDIT.md`, `docs/S5_TRXID_REGISTRY_PLAN.md`, `docs/REMEDIATION_POLICY.md`.

## 1. S5b: a TrxID wherever bKash money is entered (U-01) (DONE 2026-12-23, see report R14; text below kept as the plan)

**Problem.** bKash money can be entered with no TrxID at all, so it cannot be checked against the registry: Payments add, customer balance add, Mass Payment, Activation / Renew, reseller balance add (`mod_people.BALANCE_METHODS`, `mod_subview.PAY_METHODS`, `mod_accounting.METHODS`, Activation and Renew forms).

**Rule (policy defaults D6 / D14, already in the policy file).** When the method is bKash, a TrxID is required, normalised by `core.norm_trx`, and claimed with `core.claim_trx` inside the booking transaction; the claim comes after the customer lock and before the people, as in S5. Mass Payment loses the bKash method (one TrxID cannot pay many customers).

**Steps.** (1) Inventory of every route and form that takes a method; list them with a test each (a table in the report). (2) Tests red: each route refuses bKash without a TrxID, refuses a taken one, books once with a new one; Mass Payment refuses bKash. (3) Server side: a shared helper `core.require_bkash_trx(form)`; each route calls it right after its lock. (4) Forms: a TrxID field that appears when bKash is chosen (the collection form already does this), wording, the validation message. (5) Existing bKash rows without TrxID stay as they are (reported by `deploy/scan-trx-backfill.sql`, third SELECT). (6) Browser check of every changed form. 

**Risks.** Many forms and wording change at once; a customer-support routine that records "bKash" without a TrxID stops working (that is the point, but it must be announced). The real TrxID format is still unverified (S5 limit): a too narrow rule would block real payments.

**Needs from you.** Approval; confirmation that Mass Payment may lose bKash (D14); whether an Administrator may still record a bKash payment without a TrxID with a typed reason (not in the defaults: I would NOT allow it).

## 2. E5: POS approval code used twice (DONE 2026-12-23 with rule A, see report R13; text below kept as the decision record)

**Problem.** `collections.pos_ref` ("APPROVALCODE / ****last4") has no uniqueness check; one slip can be booked twice.

**This is a business rule I must not guess.** POS approval codes are short (4-12 letters or digits), come from the bank terminal, and can repeat across days, terminals and banks. A global unique key could refuse a real payment. Options:
* A. Unique on (approval code, last 4 digits, amount, calendar day): refuses the same slip typed twice the same day. Misses a re-typed slip on another day.
* B. Unique on (approval code, last 4 digits) only: strongest, may refuse a real repeat after the code cycles.
* C. A warning only (the form asks "this slip was booked on ... by ...; book anyway?"), with an Administrator-typed reason, no hard stop.

**Recommendation:** A, implemented like the TrxID registry (a claim row, `source = 'pos'`) so it is taken in the booking transaction after the customer lock; B/C are one-line changes of the key.

**Needs from you:** which option, and whether the key should include the terminal or the collector (the form does not ask for the terminal today).

## 3. S6: void and reversal model

**Findings:** C1, C2, C3, C5, E3, E14, E15, E22, U-04, U-10, and C6 (a voided bKash receipt keeps its TrxID blocked for ever). Master report section 6 has the text of each; I have not re-read the code for this plan, so the work below starts with step 1.

**Direction already in the policy:** append-only void records with ledger links, no hard deletes; voids reuse the S4 request keys and the S5 lock order; plan step 3 (a view of live payments and readers switched to it) needs a before/after totals comparison.

**Steps.** (1) Read and list every existing void / refund / correction route and what each touches (payments, collections, ledgers, charges, expiry, claims). (2) Design: `payment_voids` (who, when, reason, original ids, the ledger lines it reverses), a view `payments_live`, and the claim rule: voiding a bKash booking sets its `trx_claims.state = 'released'` only by an Administrator action with a reason (never automatically; this is the C6 decision you reserved). (3) Tests red per finding. (4) Implement route by route, each with the lock order customer, key, claim, people. (5) Switch the readers to the view with a before/after totals comparison on a copy of data (needs real or realistic data from you). (6) Browser check; report.

**Risks.** It touches every total and report; wrong order or a missed reader changes money figures. It is the largest remaining phase and should be split into several approvals (void routes first, readers last).

**Needs from you:** approval of the direction; the decision on when a TrxID may be released; a data copy for the totals comparison.

## 4. Order I suggest
E5 decision (one question) -> S5b (after the Mass Payment and no-TrxID answers) -> S6 in parts. None of them needs a panel stop except the S6 reader switch, which needs a short maintenance window.
