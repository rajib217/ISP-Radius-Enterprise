# E25: a bKash payment pending in the backup can be booked twice after a restore (plan only)

Status: **parts 1, 2 and 4 built (2026-12-23); part 3 built 2026-12-23 in a simpler form: the newest money rows are remembered before the load and compared after it, no scratch schema (see master report R25). Result: the booking cases already passed because of S5; only the restore notice was wrong. See master report R20.** Written 2026-12-23 at commit `fcf59cc`. Facts read from `panel/backuplib.py` (`after_restore`, `job_restore`), `panel/bkash.py` (`sweep`, `check`, `settle_*`, `_book_*`) and the S5 tests.

## 1. What the finding says and what has changed since

The audit (doc 6, correction 4.2) feared: a bKash payment is `pending` in the backup, it is paid and booked after the backup, the restore rolls the database back, the row comes back as `pending`, the background check asks bKash (answer: paid) and books it **again**, while someone may also have booked it by hand: a double credit. The restore result only warns about it (`backuplib.after_restore`, E25 block). The register line still says the protection "is the TrxID registry (S5, BLOCKED)".

S5 is done. Today a TrxID can be booked **once** in the whole database: `core.claim_trx` is taken in every booking transaction (six paths, S5b hand entries, reconcile). A restore brings the claim table and the booking tables from the same dump (test `S5.restore_rebuilds`), so a claim and its booking are never apart. This changes the analysis:

| Case after a restore | What happens now (by the code, not yet by a test of this scenario) |
|---|---|
| The row is `pending`; bKash says paid; nothing else booked that TrxID | The sweep books it once and takes the claim. This is the **right** outcome: the restore lost that booking, this puts it back, once. |
| The same TrxID was booked by hand, by SMS or by a collector after the restore, then the sweep runs | The second booking asks for the claim, is refused, the gateway row is closed `failed` with "already booked somewhere else" and an audit line (`settle_portal`/`settle_topup`). No second credit. |
| The sweep books it first, then someone enters it by hand | The hand entry is refused by the claim (and by the legacy look). |
| The row was already `completed` in the backup | Nothing to do: it is booked and claimed. |
| The payment completed after the backup, and its row **did not exist** in the backup (a portal payment started after it) | The callback or sweep finds no row: the money is on bKash and nowhere in the panel. This is a **lost booking**, not a double booking; it is E12/E26's "lost bookings list" territory and is not solved by the registry. |

So the "booked twice" half of E25 is probably already closed by S5, and the honest remaining work is (a) to **prove** it with tests of exactly these cases, (b) to make the warning say what is true, and (c) to decide about the lost-booking half.

## 2. Plan

**Part 1: tests first (they may all pass already; that is a result, not a failure).** Using the existing dump/restore helpers (`_raw_dump_gz`, `_job_restore`) on the isolated database:
1. Pending in the backup, paid and booked after it, restore, sweep with a stand-in bKash answer "Completed": exactly one booking, one claim, one renewal, the seller credited once (portal flow, seller-owned customer) and a top-up flow variant.
2. As 1, but the same TrxID is first booked by an SMS, then by a collector, then by hand after the restore, in each order, then the sweep: exactly one booking in total; the gateway row ends `failed` with the "already booked" message, never `completed` a second time; no second seller credit.
3. As 1 with two sweeps and with the sweep running twice at the same moment: still one booking.
4. A pending row whose bKash answer is "failed" or "unknown" after the restore: unchanged or closed, nothing booked.
5. The restore result text names the right thing (below).

**Part 2: make the warning true.** `after_restore` currently says "the panel's background check may book it again". Replace it with: how many bKash payments came back `pending`; that the panel will ask bKash about each one and book it **once** (a TrxID cannot be booked twice); that a payment which was booked after the backup is lost by the restore and will be put back this way; and a short list (id, amount, payment id) so the Administrator can see them. No behaviour change in booking.

**Part 3 (only if you want it): the lost-bookings list.** After a restore, list what the restore removed: money rows (payments, collections, top-ups, gateway and SMS rows, ledger lines) that exist in the **safety copy** the restore makes first (kept 5 years, E20) but not in the restored database, by loading the safety copy into a scratch schema and comparing by table and id. It does not re-create anything; it gives the office the list to re-enter. This is larger (a scratch load of a whole dump, time and disk) and also closes part of E12 and E26; I would plan it as its own step.

**Part 4: report.** E25 `FIXED (branch only, not deployed)` if Part 1 passes for every case, with the lost-booking limit written next to it; the register line and its stale "BLOCKED" text corrected.

## 3. Decisions I need
* **D-E25-1:** Part 3 (the lost-bookings list) now, later, or never? Recommended: later, as a separate item.
* **D-E25-2:** after a restore, should a `pending` gateway row be settled by the normal 5-minute check (recommended: it is what happens today, and it books it once), or be held for the Administrator first (safer against surprises, slower, and customers who really paid wait)?

## 4. Risks and limits
* The tests use a stand-in for bKash's answer; the real gateway's answers after a restore were not seen.
* A restore is a rare, deliberate act; the double-booking risk this plan removes needed three things at once (a pending row, a booking after the backup, a manual re-entry).
* The lost-booking half stays open until Part 3.
* No production data was used; production not accessed.
