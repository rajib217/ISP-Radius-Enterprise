# S1 test coverage: which plan tests exist now, which cannot yet

> **Note (2026-12-22):** references to owner decisions (D-numbers) in this file are historical; those requirements are superseded by `docs/REMEDIATION_POLICY.md`. Cases listed as 'Decision' are now governed by the practical defaults there.

Scope of this file: step S1 of `docs/FULL_PROJECT_HEALTH_AUDIT.md` (section 13). Written on branch `remediation/s0-s1-password-safety-and-tests`.
It maps every test of `docs/ACCOUNTING_COLLECTION_REMEDIATION_PLAN.md` (tests A-J, H17-H24 and the "Tests to add" list) to what was
written, or says why it could not be written yet. **Nothing here fixes a money finding.** Every earlier finding stays OPEN (or
UNVERIFIED); a test that exists and is red is the proof that the finding is still there, and it is the test the later fix must turn green.

## 1. What was added

| File | What it is |
|---|---|
| `tests/test_money_integrity.py` | 30 tests with real threads and separate connections, held at fixed points. 26 are `defect` tests (they describe the **correct** behaviour and fail today), 4 are `control` tests (already correct, must stay green). `--expect-baseline` proves that |
| `tests/race_db_up.sh` | Makes a fresh disposable database named `race_*` with the FreeRADIUS and panel schemas and a marker row. The money test refuses to run without that marker, on any host except 127.0.0.1/localhost, or on a database whose name does not start with `race_` (plan 7.1) |
| `tests/test_password_safety.py` | S0 password tests (also called from `tests/test_pages.py`, so CI runs them) |
| `tests/test_freeradius_password_literal.py` | Live check with a real FreeRADIUS on a random local port (skips when FreeRADIUS is not installed) |
| `tests/check_freeradius_grants.sh` | Proves the proposed least-privilege FreeRADIUS grants on a disposable database (`docs/FREERADIUS_DB_GRANTS_REVIEW.md`) |

**Not wired into `.github/workflows/deploy.yml`.** `test_money_integrity.py` is red by design until the money fixes exist, and the workflow
deploys production when its jobs are green. Adding it now would block every deploy; adding it only after the fixes is the owner's decision.
`test_password_safety.py` needs no workflow change: `tests/test_pages.py` calls it, and the `pages` job runs that file.

How to run (on the machine with the throw-away MariaDB):

```
bash tests/race_db_up.sh race_money
DB_HOST=127.0.0.1 DB_PORT=3307 DB_USER=radius_panel DB_PASS=ci-test DB_NAME=race_money \
  RACE_DUMP_CMD="<command that dumps race_money>" RACE_LOAD_CMD="<command that loads into race_money>" \
  python tests/test_money_integrity.py --expect-baseline      # before the fixes: every defect test fails, every control passes
  python tests/test_money_integrity.py                        # after all fixes: every test passes
```

## 2. Result on the known defective baseline (2026-12-21, MariaDB 10.11.10, isolated)

Run twice, on a fresh database each time: on the branch (S0 code changes do not touch money) and on a pure `git archive` of the audited commit
`d14f67c` with only the new test files added. Both runs: **26 of 26 defect tests failed, 4 of 4 control tests passed, 0 not run.** Every failure is
an assertion about the money (no test crashed on its own).

| Test | Findings | Kind | Baseline | What the failing assertion said |
|---|---|---|---|---|
| `A.pairs` | A1, A1b, A2 | defect | FAIL | the portal and seller top-up checkouts book a TrxID that another entry point already booked (any order) |
| `A.same_source` | A1 | control | PASS | the same entry point twice is refused (per-table `uq_trx`) |
| `A2` | A2 | defect | FAIL | collector and SMS at once: 2 payments, expiry +60 |
| `A3` | A3 | defect | FAIL | a database error during the TrxID check answers "free" |
| `A4` | A4 | defect | FAIL | a TrxID that is only in an ignored SMS is refused to the collector |
| `A.no_trxid` | E16 | defect | FAIL | an answer without a TrxID is booked as completed |
| `B1` | B1 | defect | FAIL | 2 and 3 collectors: 2 and 3 receipts, expiry +60 and +90 |
| `B1c` | B1c | control | PASS | the same form twice makes one receipt |
| `B2` | B2 | defect | FAIL | 2 and 3 collectors: 2 and 3 receipts and payments for one charge |
| `B3` | B3 | defect | FAIL | limit 600 per day, 1,000 taken |
| `C.chain`, `C.low_balance` | plan C1, C2 | control | PASS | reseller balance chain and a too-low balance behave |
| `C1.delete_payment` | C1 | defect | FAIL | payment deleted, 30 days kept, receipt still posted |
| `C2.delete_reseller_renewal` | C2 | defect | FAIL | reseller cost not refunded (4,600 instead of 5,000) |
| `C3.mass_unpaid` | C3 | defect | FAIL | charge unpaid again while payment and receipt remain |
| `C4.mass_paid_race` | C4 | defect | FAIL | one 100 charge, 2 payments |
| `C5.void_same_name` | C5 | defect | FAIL | voiding the 100 receipt unpaid the 250 charge |
| `D2` | plan D2 | defect | FAIL | collector and Renew at once: 2 renewals, expiry +60 |
| `E1.deposit` | E1 | defect | FAIL | holds 500, 1,000 handed over |
| `E2.correction` | E2 | defect | FAIL | 3,800 instead of 4,400, two correction lines |
| `E4.stale_balance` | E4 | defect | FAIL | 500 - 500 + 300 left 0 (the added 300 was overwritten) |
| `E5.pos_code` | E5 | defect | FAIL | one POS approval code booked twice |
| `E7.failed_dump` | E7 | defect | FAIL | `update.sh` goes on with a backup made from a dump that failed (exit 0, file kept) |
| `E13.double_submit` | E13 | defect | FAIL | Renew, Add Balance and Payments > Add sent twice booked twice |
| `E15.delete_with_balance` | E15 | defect | FAIL | a person with a balance of 250 was deleted |
| `E19.payments_during_restore` | E19 | defect | FAIL | a collection was booked while a restore was marked running |
| `E21.numbers_after_restore` | E21 | defect | FAIL | after loading an older backup the next receipt number (CR-000040) was already used before (up to CR-000041) |
| `F1` | B6 | defect | FAIL | error 1213 (deadlock) reached a request |
| `F5` | E6 | defect | FAIL | after a swallowed rollback the collector is shown a receipt although nothing was saved |
| `U04.delete_paid_charge` | U-04 | defect | FAIL | a paid charge with payment and receipt was deleted |

New evidence from S1: **E21 is now experimentally confirmed** (the earlier documents called it Inferred): the receipt number is made from the
`collections` row number, and loading an older dump gives the same number again. E7 was reproduced with the real text of `update.sh`.

## 3. Plan tests: written, or why not

"Blocked" means the test would have to assert something about a table, tool or rule that does not exist until a later step. Writing it now would
mean inventing the design, so it is listed here and not faked.

| Plan test | Status | Test id / reason |
|---|---|---|
| A (same TrxID, all sources, both orders) | **Written** for 5 of the 6 sources | `A.pairs`, `A.same_source`, `A2`, `A3`, `A4`, `A.no_trxid`. Missing: "SMS matched by an administrator" (needs the unmatched-SMS screen), and the event/refusal records of the registry (S5) |
| B1, B2 | **Written** (2 and 3 at once) | `B1`, `B2`, control `B1c`. "Winner's cash in hand" needs a stable cash report: not asserted |
| C1, C2, C3 | **Written** | `C.chain`, `C.low_balance`, `B3`. Not written: customers without RADIUS rows (gap collision), former seller turned collector |
| D1, D3 | Not written | need maintenance (auto renew) or revert racing a collection; D2 is written (`D2`) |
| E1-E4 (claims, rollback releases, three at once, cut off) | **Blocked** | needs the TrxID registry (S5) |
| F1 | **Written** (weaker form: no deadlock may reach the user; the retry itself is S3) | `F1` |
| F2, F3 | Not written | need a controlled lock-wait timeout; possible, deferred |
| F4 (connection lost during commit) | **Blocked** | needs request keys (S4) |
| F5 | **Written** | `F5` (the rollback of the whole transaction is injected where `appnotify.add` swallows errors) |
| G1-G5 | **Blocked** | loading old TrxIDs into the registry (S5) |
| H1, H2, H4-H16 | **Blocked** | need the archive, evidence tables, the restore command and its state file/lock (S2, plan 16.2) |
| H3 | **Written** | `E21.numbers_after_restore` (real dump and load with `RACE_DUMP_CMD` / `RACE_LOAD_CMD`) |
| H17-H24 | **Not applicable here** | plan 16.5: they need a whole test machine with systemd, old workers kept running, a reboot, and the new restore tool and encryption. This setup (Windows with a portable MariaDB in WSL) cannot run them, and a result "of the first kind" never counts as a pass. They stay **NOT RUN** |
| H-lite: payments refused while a restore runs | **Written** | `E19.payments_during_restore` uses the panel's present restore state (`backuplib` status). The state file of plan 11.4.1 will replace it; only `_restore_hold()` in the test must change |
| I1-I15 (request keys) | **Partly** | `E13.double_submit` is plan I2 (the same form sent again) for Renew, Add Balance and Payments > Add. Everything about keys (I1 concurrent, I3-I15) is blocked until S4 |
| J1-J12 (void links and approval) | **Blocked** | needs the void model (S6). The current deletion defects are covered by `C1`-`C5`, `U04` |
| Unit: TrxID clean-up, lock helper | **Blocked** | the functions do not exist |
| Retry 1213 / 1205 / lost connection, side effects, claim failure | **Blocked** | there is no retry or claim code yet |
| TrxID reuse after void (C6) | **Decision** | needs owner decisions D1, D9, D12: not asserted |
| Revert of a bKash renewal (E3) | **Decision** | where the money goes is decision D3: not asserted. The behaviour was reproduced in the audit (C7) |
| Backup: dump that fails | **Written** | `E7.failed_dump`. "Restore of a database with the view": no view exists yet |
| Permissions (void) | **Blocked** | needs S6 |
| Regression: full existing suite | **Run** | see the completion report |

## 4. Findings that still have no automated test, and why

E8 (mass renewal in one transaction; modelled only), E9 (installer setting; decision D17), E10, E18 (decision D10), E11 (needs maintenance racing a
payment), E12, E20, E23 (restore and encryption design), E14, E22 (need the link ids of S6), E17 (update window), E24, E25, E26 (need the restore tool and a bKash
simulator), C6 and E3 (owner decisions), U-01, U-02, U-03, U-05 (decisions and design). They keep their status; none is closed by S1.

## 5. Rules kept

No existing test was removed or loosened. The only change to `tests/test_pages.py` is a call to the new S0 checks at the end of `check_rules()`.
No finding is marked FIXED because a test exists; a finding changes status only when its own regression test passes after its own fix.
