# Outstanding owner decisions: worksheet

For the owner to fill in. **This worksheet starts nothing.** Work that depends on a decision stays blocked until the answer is written here (or in your own words with the decision number, the answer and the date).

**Never write a password, an encryption key, a recovery phrase or any secret in this file or in a message.** Where a decision is about keys (D22), only say **who** keeps them and **where the second copy is kept**, never the key itself. Names of people are needed; their passwords never are.

Source of each question: `docs/ACCOUNTING_COLLECTION_REMEDIATION_PLAN.md` section 13 and 17.3, and the health audit. The default column is the plan's recommendation and your blanket adoption of recommended defaults (2026-12-21) already covers the part marked "adopted". The "still missing" column is what the repository cannot supply.

| ID | Question | Adopted default | Still missing from you | What stays blocked until it is given | Your answer | Date, where kept |
|---|---|---|---|---|---|---|
| D4 | Who may void a payment, and above what amount does a void need extra approval? | Staff with the tick within 48 hours; administrators after that | **The amount limit** (a number in taka), or "no limit" | Void rules (plan step 4, S6) | | |
| D7 | Who reviews and corrects the old errors found by the preflight lists? | One named person | **Name** (and whether that person may change data) | Reading the results of plan step 0 (data part); review list of the TrxID registry (S5) | | |
| D10 | Who handles payments that bKash took but the panel could not book, and how often? | One named person, daily; refunds stay outside the panel | **Name**; how often (default daily) | Review list for stuck portal and top-up payments (S8, S5) | | |
| D11 | Who restores a backup on a separate server, and where is that server? | One named person, on a server with no connection to production | **Name**; **which server** (address or description, no passwords) | Restore rehearsal, plan steps 0b, 1c, 2a, 4 (S2 restore tool, S4, S5, S6) | | |
| D15 | Who is the second person who approves risky voids, and who is the deputy? | Two real people appointed by you in writing | **Two names**; your written, signed appointment (a signature is yours to give; none is made up) | Approval of voids that need a second person (S6). Until then those voids stay closed | | |
| D19 | Who enters lost bookings again after a restore? | One named person who did not take that money | **Name** | Opening payments after a restore (S2 restore tool, plan 0b) | | |
| D22 | Who keeps the backup encryption keys, and where is the second copy kept (a place the panel cannot delete)? | Two copies of each key, held by different people or in different places; a USB disk or another server as the second place | **Who** holds each copy and **where** (the people and places only; **never the keys**) | Switching backup encryption on (S2, plan 0a), the encrypted evidence archive, the restore tool | | |
| D25 | Who runs a restore, and who independently checks the result and lets payments open? | Two different named people | **Two names** | Restore tool (plan 0b). Also needs D11 | | |
| N-D3 | bKash SMS: (a) what is the largest amount the panel may book automatically from an SMS? (b) can the phone's forwarder app send the token in a header instead of the web address? (c) who compares the day's SMS bookings with the bKash statement? | Move the token to a header; compare bookings with the bKash statement daily | **(a) an amount in taka**; **(b) yes/no after checking the app**; **(c) name** | SMS booking limits and token change (S5, N-03) | | |
| N-D5 | Customer passwords: minimum length for new passwords, and should the customer portal get its own login separate from the PPPoE password? | A longer minimum and a separate portal login (recommended) | **The minimum length (a number)**; **yes/no for a separate portal login** and, if yes, the form (e.g. one-time code by SMS) | Password policy (S11, N-07) | | |

## What each answer unlocks (so you can decide the order)

| Answer | Unlocks |
|---|---|
| D4 amount | Void amount rules |
| D11 + D19 + D25 + D22 | Plan steps 0a and 0b (encrypted backups, restore tool), which block S4, S5 and the void/approval part of S6 |
| D7 + D10 | Review lists for old errors and stuck payments |
| D15 | Void approvals (also needs 0b first) |
| N-D3 | bKash SMS controls |
| N-D5 | Password policy |

| Owner's name | |
|---|---|
| Date | |

Also still needed from you for work that is not a numbered decision: the day, hour and length of the maintenance window for the TrxID registry release (D13), whether Google Drive backups are on and who holds `panel.env` (N-D4), and the server details for the FreeRADIUS grants change (N-D2). Production deployment of anything needs your separate written authorization.
