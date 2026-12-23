# Remediation policy (current)

**This is the active policy for the remediation work. It replaces the Owner Decision process.**

On 2026-12-22 the owner removed the "owner decision" paperwork: the questions D1-D27 and N-D1 to N-D5, the Owner Decision Worksheet, per-step owner sign-off, named-person and deputy appointments, and second-person approval for ordinary void and reversal. Everything below is the practical replacement. The old documents stay in the repository as **history only** (see "What is history").

## 1. Rules now

1. **No decision form, no per-step sign-off.** Work proceeds step by step on the remediation branch. A step is blocked only by a real technical prerequisite, named in section 5, never by a missing name or approval.
2. **Practical defaults** (section 3) stand in for the old questions. They are ordinary application behaviour with ordinary administrator control.
3. **Nothing is invented.** No names, server addresses, keys, production settings or business limits are made up. If a feature cannot run safely without an outside value, only that feature stays off and the exact reason is written (section 5).
4. **Secrets never go into code or documents** (passwords, encryption keys, recovery phrases).
5. **Financial safeguards stay** (section 4). Removing paperwork does not remove duplicate-money, lost-money or unauthorised-entry protection.
6. **No push, merge or deploy** without the owner's explicit instruction at that time. Production was not accessed by any of this work.
7. **Statuses are earned by tests.** A finding is FIXED only when its regression test passed (and, for money findings, the reconciliation on the isolated data succeeded). Production is never reported as verified.

## 2. Payment entry: Administrator only, and sellers for their own customers

**Changed 2026-12-23 (owner, after the first production update):** a reseller, sub-reseller or retailer may again record a payment on THEIR OWN customers: renew, activate, Mass Activation, Mass Payment, bulk renew, Add Balance (positive) and Mark As Paid on one charge (`core.require_seller_payment_entry`, decorator `core.seller_enters_payments`). The route's own scope rules still decide whose customers those are, and the package must be one the seller may sell. Collectors, staff and every other role are still refused. Everything that records money received by the company stays Administrator-only: Payments > add, bill collection, a seller's bKash recharge, a seller's balance recharge, the gateway reconcile. The invoice bulk tool (Accounting module) was never a seller tool and stays refused. The table below shows the routes as first written (all Administrator-only); rows 3 to 9 are now also open to sellers as just described.


**Rule:** only the Administrator role may create, enter or record a payment. It is enforced on the server in the route itself (`core.require_admin_payment_entry`, decorator `core.admin_enters_payments`). A hidden button is not relied on. Anyone else gets HTTP 403 and nothing is written. Reading is unchanged: payment history, receipts and reports keep their existing permissions.

Switched profile ("Switch profile") counts as the account switched into, so an administrator who switched into a reseller is refused until they switch back.

### Every path that creates a payment or records received money

| # | Path | Kind | Behaviour |
|---|---|---|---|
| 1 | `POST /payments/add` (Payments > add) | interactive | Administrator only |
| 2 | `POST /collect/<id>` (bill collection, writes a receipt and payments) | interactive | Administrator only; a collector can still open the form and see the due |
| 3 | `POST /subscribers/<id>/renew` | interactive | Administrator only |
| 4 | `POST /subscribers/activate` (Activation window) | interactive | Administrator only |
| 5 | `POST /subscribers/mass-activate` | interactive | Administrator only |
| 6 | `POST /subscribers/mass-payment` | interactive | Administrator only |
| 7 | `POST /subscribers/bulk` with action `renew` | interactive | Administrator only for this action; the other bulk actions are unchanged |
| 8 | `POST /subscribers/<id>/balance` with a positive amount (Add Balance / Take payment) | interactive | Administrator only for adding money; taking money back is unchanged |
| 9 | `POST /subscribers/charges/<id>/paid` and `POST /subscribers/charges/bulk` action `paid` | interactive | Administrator only; "unpaid" and "delete" are unchanged |
| 10 | `POST /bkash-payments/add` (a reseller's bKash recharge) | interactive | Administrator only |
| 11 | `POST /admins/balance` with a positive amount (recharge of a reseller account) | interactive | Administrator only for adding; taking back is unchanged |
| 12 | bKash portal checkout callback (`settle_portal`) and seller top-up checkout callback (`settle_topup`) | trusted system callback | **Not a human role check.** Protected by the payment token, the gateway's own execute/query answer and the verified payment id; the bKash call is made by the panel itself, never trusted from the browser |
| 13 | bKash SMS intake (`/sms-in/<token>`, USB modem, `mod_bksms.ingest`) | trusted system callback | Protected by the secret token (phone) or the local modem; the sender must be in the allowed list; TrxID must be unused (see section 4). Cannot be used as a typed-in payment form: it takes an SMS text, not an amount |
| 14 | Customer portal pay (`/portal/pay`) | customer session | Starts a bKash checkout and writes a `pending` portal payment; **no money is recorded** until the verified callback (path 12) books it. The portal does not spend the customer's balance |
| 14b | Auto renew (`maintenance.py`) | background job | Renews from the customer's own balance (listed again below) |
| 15 | (see 14b) | | |
| 16 | CSV import | interactive | Creates customers only; **no payment is created** |
| 17 | `POST /my-users/balance` (a seller gives balance to someone below them) | interactive | A transfer of the seller's own balance, not a received payment; unchanged |
| 18 | `POST /collect/deposit` (a collector hands cash over) | interactive | Not a payment: it is cash handed to the office; unchanged |
| 19 | Corrections: recharge correction, revert last invoice, void a receipt, reverse a top-up | interactive | Reversals, not entries; their own permissions are unchanged |

**Consequence the owner should know:** resellers, sub-resellers, retailers, collectors and staff can no longer renew, activate, collect, add balance or recharge by themselves. A collector's bill-collection form can still be opened, but only an administrator can post the receipt. If the owner later wants a role to enter payments again, it is one line in one place (`core.require_admin_payment_entry`).

## 3. Practical defaults (what replaced each old question)

The old IDs are kept only so old documents still make sense.

| Old question | Default now |
|---|---|
| D1, D9 (reuse of a voided TrxID) | An administrator may release a voided TrxID and book it for the right customer, with a reason. If the payer cannot be proven, the event is marked "no evidence" |
| D2 (collector and an unmatched SMS) | A matching amount is accepted and the SMS row is closed |
| D3 (reverting a bKash renewal) | The money goes to the customer's balance; the reseller credit is taken back |
| D4, D15, D27 (who may void, approvals) | Void and reversal are Administrator-only (payment entry already is). No amount limit, no second person, no deputy. Every void is recorded with who, when and why |
| D5 (closed months) | A void is a reversal entry dated when it is made; past days are not rewritten |
| D6, D14 (TrxID required, mass payment) | A bKash TrxID is required for customer and reseller balance entries; bKash is removed from Mass Payment |
| D7, D10, D19 (reviewers, stuck payments, lost bookings) | The lists are shown to administrators on the existing bKash and payment pages. No named reviewer is required |
| D8 (never delete payments) | Payments are never hard-deleted once the void model exists; until then deleting a payment that a renewal, charge, collection or bKash made is refused |
| D11, D25 (who restores) | An administrator restores. A restore is first tried on a test database or restored copy; the restore result shows row counts and what was lost |
| D12 | A TrxID is not freed when a recharge is corrected to 0 |
| D13 (maintenance window for the registry) | A short stop of the panel during that one release, done by the update procedure at deploy time; the day and hour are chosen then |
| D16 (SMS money in the wrong balance) | An administrator may move only what is still there |
| D17 (durability) | Done: `innodb_flush_log_at_trx_commit = 1` in the installer |
| D18 | The customer gets an in-app message after a void |
| D20 | Once the restore tool exists a backup is restored through it, not by hand |
| D21 | A money form is valid for 12 hours |
| D22, D24 (keys, encryption) | New backups are encrypted only after a key file exists outside the backup (section 5); the old readable files are removed after a test restore. No key or phrase is ever stored in code or documents |
| D23 | Evidence copies are kept 5 years (already coded) |
| D26 | A restore always makes a local safety copy and checks the backup's checksum first; an off-site copy is advised and shown as a warning, not a blocker |
| N-D1 | Done (password rule) |
| N-D2 (FreeRADIUS database rights) | The proven minimal grants are in `docs/FREERADIUS_DB_GRANTS_REVIEW.md`; applying them is a normal server task for whoever runs the server, with the rollback line given there |
| N-D3 (bKash SMS controls) | Token moves to a header when the phone app supports it. **No automatic amount limit is invented**: the limit setting exists and is off until a value is entered |
| N-D4 | Not a decision: the backup page already shows whether Google Drive is on |
| N-D5 (passwords) | Minimum of 8 characters for new staff-set and portal passwords; separate portal login is not required |

## 4. Safeguards that stay (all still required)

Authentication and password hashing; server-side role checks; duplicate TrxID protection across every entry point; protection against double collection and double settlement; idempotency for repeated submissions; auditable financial history with no hard deletion where it would break balances, receipts, expiry, reseller cost or profit; correct void and reversal accounting with links between payments, charges, collections and ledger lines; one lock order and consistent transactions; backup integrity and verified restore; safe FreeRADIUS passwords and database rights.

## 5. Genuine technical prerequisites (the only blockers)

| Work | Prerequisite | Why |
|---|---|---|
| TrxID registry release (S5) | A short stop of the panel during that release | Old code that is still running does not read the registry; both would book the same TrxID. The update procedure does this; it cannot be done by a rolling reload |
| Request keys (S4) | A new table `op_requests` and its restore rule | The restore must not lose or reuse keys |
| Void and reversal model (S6) | Request keys and the registry first, then the new tables | Voids must name their payment and ledger lines; they reuse the same locks |
| Backup encryption | A key file on the server, outside the backups, created by the installer; a copy of it kept somewhere else by the administrator | Without the key an encrypted backup cannot be read. Encryption stays **off** until the key file exists |
| Full restore tool (root command that stops services and locks the database account) | A test machine with systemd to rehearse it | The in-panel hold already built is only a layer; the full tool needs a real service stop to be tested honestly |
| bKash SMS amount limit | A number entered in settings | No limit is invented; the setting stays off until set |
| FreeRADIUS grants on a live server | The server's own FreeRADIUS queries compared with the review | Table names can differ on an older install |
| Production verification of E9, N-09, N-12 | Access to production | Not done; reported as UNVERIFIED |

## 6. What is history

`docs/ACCOUNTING_COLLECTION_REMEDIATION_PLAN.md` (the seven documents), the decision tables and gates in `docs/FULL_PROJECT_HEALTH_AUDIT.md`, and the old worksheet text in git history are **historical evidence**. Their owner-decision requirements are **superseded and not active**. The findings, evidence, designs and risk analyses in them are still valid; only the approval and appointment requirements are withdrawn. Each such document starts with a notice saying so.

## 7. Simplified remediation sequence

| Order | Work | Status |
|---|---|---|
| done | S0 password safety; S1 tests; S2 interim restore protections and E7; S3 locking; S9; S11 attribution; S12 N-09, N-12; plan step 3 links (part); administrator-only payment entry | on the branch, tested on isolated databases |
| next 1 | Request keys for all money forms (S4): `op_requests`, restore rule, server-side double-submit refusal | needs only its own migration |
| next 2 | TrxID registry (S5): claims inside the money transaction, TrxID asked at the other entry points, SMS controls | needs the short panel stop at release |
| next 3 | Void and reversal model (S6): append-only void records with ledger links; no hard deletes | after 1 and 2 |
| next 4 | Reconciliation job and constraints (S7), edge cases (S8), password policy (S11) | after 3 |
| later | Backup encryption and the full restore tool | after the technical prerequisites in section 5 |
