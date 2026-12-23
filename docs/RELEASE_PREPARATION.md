# Release preparation: remediation branch `remediation/s0-s1-password-safety-and-tests`

DRAFT for the person who deploys. Nothing here has been done: no push, no merge, no pull request, no deploy, no server touched.
A push to `main` deploys to production by itself (`deploy.yml`), so the order below must be followed by a person.
The facts and limits of each change are in `docs/REMEDIATION_MASTER_REPORT.md` (releases R1 to R26); the short list of steps for the deployer is `docs/RELEASE_CHECKLIST.md`; this file only says how to ship them.

## 1. Pull request text (draft; open it only when you decide to)

**Title:** Remediation S0-S8, E5, E9, E25, N-03: password safety, TrxID registry, void model, reconciliation, bKash SMS controls

**What it changes**
* S0/S1: RADIUS passwords that FreeRADIUS would evaluate are refused and found by a scan; money-integrity regression tests.
* S2-S3: backup / restore / retention / queue fixes, payment-entry rules (Administrator only), swallowed-error fixes.
* S4: request keys (a double click or a retried form books once).
* S5, S5b, E5: one registry of bKash TrxIDs and POS slips across every entry point; gateway payments without a usable TrxID wait as `pending_reconciliation`.
* S6: payments are voided, not deleted (`payment_voids`, `void_lines`, live views, Voids page).
* S7: daily report-only reconciliation (Accounting > Reconcile), guarded constraints, append-only void tables, audit log kept 5 years.
* S8: held payments for deleted customers and stale bKash rows, stuck SMS release, maintenance pause during an update.
* E9: MariaDB `innodb_flush_log_at_trx_commit = 1` (installer, and `deploy/apply-durability.sh` for a server already installed).
* E25: the restore notice about pending bKash payments tells the truth, and a restore writes a `lost-bookings-<time>.txt` list of the money rows it removed.
* E12: audit lines written after a backup are put back after a restore; N-13: every silent `except` is traced; N-14: warning when secrets are not encrypted.
* N-03: bKash SMS header mode, per-SMS and daily limits (0 = none until set), SMS age check, wrong-token lock.

**Size:** 29 commits ahead of `main`; 94 files.

**Tests** (isolated MariaDB databases only): money suite 164 tests passed (at R26); `tests/test_pages.py` 455 ok; OLT / PON / SNMPv3 tests and the three
shell tests of S5, S7, S8 passed at their release; `tests/test_apply_durability.sh` passed. Not run on production data.

## 2. Before it goes anywhere near production (these need YOUR environment)

1. **Rehearse `update.sh` on a disposable copy of the server** (a VM restored from a real backup). It has only run against stand-ins here.
   The first update after this release is the one that completes the TrxID registry: it STOPS the web panel, the SMS modem service, the sender,
   the noc service and the maintenance timer, proves them gone, scans, and only then starts the new code. Expect the panel to be down for the stop
   (up to about 2 minutes while requests finish) plus the scan (about 11 s per 400,000 bookings on the test machine; real data not timed).
   PPPoE, FreeRADIUS and Caddy are not touched.
2. **Real-data check of the registry backfill:** the gate must come back empty. If real data has one bKash TrxID on two bookings, the update
   stops, puts the previous code back and says which rows (`deploy/scan-trx-backfill.sql`). Decide those rows by hand first.
3. **Totals before and after:** run the S6 before/after totals check and the S7 reconcile report on the copy; compare with what the office knows.
4. **bKash:** a real TrxID sample from the live gateway and the live SMS (the format rules were tested on text I wrote, not on production text).
5. **Pick a quiet time** (night, few bKash payments in flight). bKash callbacks during the stop fail and are found again by the 5-minute check / the 3-day sweep.

## 3. Deploy order (first update)

1. Take your own backup and a copy of `/etc/isp-panel/panel.env` (the encryption key lives there). `update.sh` also takes a database dump into `/backups` (last 7 kept).
2. Merge to `main` ONLY when step 2 above is done. The merge triggers the deploy.
3. The update runs: stage and import test -> backup -> TrxID registry stop / prove / scan / gate -> schema (additive) -> constraints that fit the data
   (`WAIT` lines name the rows that do not) -> **durability setting** (`SET GLOBAL ... = 1`, no restart, and the config line) -> migrations -> swap and reload -> health check.
4. Read the update output for `WAIT`, `SKIP` and `c_warn` lines: constraints waiting for rows, durability file missing, FreeRADIUS settings.
5. Open Accounting > Reconcile and Voids; run the reconcile once and read it.
6. **Office phone (N-03):** the token in the address still works after the update (setting not set = on). When the forwarder app can send a header:
   Settings > bKash SMS > "Switch to header mode", copy the new token into the app's `X-Token` header, send a small test payment. If the app cannot
   send a header, leave it as it is. Set the limits there when you decide the numbers (0 = none).
7. Settings > bKash SMS: the age check is on (48 hours) from the update.

## 4. Behaviour changes your staff will notice

* Payments are voided with a reason, not deleted; Voids page shows them; money lists use the live views.
* A bKash TrxID cannot be booked twice, by any path; a gateway payment without a usable TrxID waits under Settings > Gateway for an Administrator.
* Payment entry is Administrator-only (server-side).
* An SMS with an old or future time, or above a limit you set, waits under Needs a match for one click.
* Restore shows a notice listing pending bKash payments, and the TrxIDs of claims released because the restore removed their booking.
* A new table `coa_failed` (disconnect back-off); sign-in under short database locks; 2FA backup codes cannot be used twice at once; every page but the backup upload refuses a body over 20 MB.

## 5. Rollback notes

* **Code:** `update.sh` puts the previous code back by itself if the import test, the registry gate or the health check fails (tested with stand-ins only).
* **Database:** the schema changes are additive (new tables, columns, views, triggers, constraints); the old code ignores them, so putting the old code back is safe
  for data that does not use them. Void rows, TrxID claims and the `payments.voided_at` column only mean something to the new code.
  A payment voided by the new code is still in `payments` (marked), so old code would show it as a normal payment: do not roll back the code after voids were made
  without checking `payment_voids` first.
* **Full rollback to before the update:** restore the dump taken by `update.sh` in `/backups` (the panel's Restore page or `mariadb` by hand) and the old code.
  Money entered after the dump is lost by that restore: after it, check the pending bKash list (E25 notice) and the bank / bKash statements.
* **Constraints:** `ALTER TABLE ... DROP CONSTRAINT <name>` for any of the seven in `deploy/guarded-constraints.sh`. The append-only void-table triggers can be dropped the same way.
* **Durability:** `SET GLOBAL innodb_flush_log_at_trx_commit = 2` and edit the one line in `/etc/mysql/mariadb.conf.d/99-isp-radius.cnf` (about 3 ms vs 2.2 ms per commit on the test machine).
* **Header mode:** "Allow the token in the address" in Settings > bKash SMS (makes another new token).
* **Not tested anywhere:** a rollback on a real server.

## 6. What stays open after this release (see the master report, section 6)

E12 (rest of the per-table restore rule), E19, E20, E23, E24, E26, N-03 (statement comparison, needs a real statement sample), N-07 (customer password minimum stays 4, by decision),
N-13 (the fallback value of each traced block not reviewed), N-14 (version pins), N-15 (the one-day drop is unchanged); unverified: B3d, U-06, U-08, U-09; U-10 open by decision. Production was never accessed, so nothing is reported as verified there.
