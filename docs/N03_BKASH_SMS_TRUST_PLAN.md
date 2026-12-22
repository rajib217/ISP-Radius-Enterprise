# N-03 plan: bKash SMS booking trusts unauthenticated text; token is in the URL

Status: parts 1, 2, 3, 4 and 6 BUILT on the branch (release R21, uncommitted). Part 5 not built. Deviations from this plan: new installs also start with the address form ON (not set = on); the wrong-token lock is 10 in 15 minutes, 429 until they age out, and a locked address adds no audit rows; the daily limit counts only what the phone and modem booked by themselves. Branch `remediation/s0-s1-password-safety-and-tests`.

## 1. What the code does today (read from `panel/mod_bksms.py`, `panel/app.py`, `panel/gsmd.py`)

* `POST /sms-in/<token>` and `POST /sms-in` (`mod_bksms.sms_in`). The token may come from the path, from `X-Token`, or from
  `Authorization: Bearer`. It is compared with `secrets.compare_digest`. **Header mode already works**; nothing forces it.
* The path form puts the token in the request line. Caddy (`deploy/Caddyfile.tmpl`) and gunicorn (`--access-logfile -`, journal)
  record that line. The settings page also shows the full address with the token.
* CSRF is skipped for this endpoint (`app.py:351`) and it is open without sign-in (`app.py:355`), as it must be.
* The sender name (`sender_ok`) and the SMS text both come from the request body, so whoever holds the token decides both.
* `ingest()` books by itself when the Reference holds a valid subscriber ID. **No amount limit, no daily limit, no check that
  the SMS time is recent, no throttle or audit of wrong tokens.** TrxID uniqueness (S5) stops the same TrxID twice, but a forger
  just invents a new TrxID.
* The modem path (`gsmd.py` -> `ingest(..., "modem")`) does not use the token; its trust is the SIM. A spoofed sender SMS to the
  modem is possible in principle (unverified).

## 2. What a leaked token allows

Post any "You have received Tk ... Ref RN1234 ... TrxID XXXX" text and the panel renews that customer or credits balance with no
bKash money behind it. Found only by a manual comparison with the bKash statement.

## 3. Plan

**Part 1: take the token out of the URL.**
* New setting `bksms_path_token` ("Accept the token in the address"). Existing installs keep it ON at upgrade, so the phone does not
  stop working; new installs get OFF.
* With it OFF, `/sms-in/<token>` answers 403 (and is audited once per hour, not per request). Only the header forms work.
* Settings page: show the address WITHOUT the token and the token separately (shown on the page for the administrator, never in a
  URL), with a "Switch to header mode and make a new token" button. Rotating the token after the switch kills every token that
  was ever logged.
* No Caddy or gunicorn filter is added: with header mode on, the token is never in a logged line.
* Needs from you: confirm the forwarder app on the office phone can send a custom header (`X-Token` or `Authorization: Bearer`).

**Part 2: limits on automatic booking.** (settings, `0` = no limit)
* `bksms_max_each`: an SMS above this amount is stored under Needs a match, never booked by itself.
* `bksms_max_day`: total auto-booked from SMS per day; the rest wait under Needs a match.
* Applies to both phone and modem. The office books the held ones with the existing one-click Apply.
* Needs from you: the numbers (decision D-N03-2), or ship with `0` and set them yourself.

**Part 3: freshness of the SMS.** If the SMS carries its own time (`paid_at`), refuse auto-booking when it is more than 48 hours old
or in the future (goes to Needs a match). Stops replay of an old real SMS. No time in the SMS: unchanged.

**Part 4: wrong-token handling.** Count wrong tokens per IP in memory/DB; after 10 in 10 minutes answer 429 for 15 minutes; audit
`bkash_sms_badtoken` (IP, never the token sent), at most once per minute. Uses the real client address as the panel already does.

**Part 5: comparison with the bKash statement (the audit's reconciliation).**
* Cheap part now: the Accounting > Reconcile page (S7) gets a section "SMS bookings by day" (count, total, how many came by phone vs
  modem, how many above the limit) so a person can compare with the bKash app daily.
* Real matching (each booked SMS payment must appear in the merchant statement by TrxID and amount) needs a statement file import.
  **I will not build the import without a real statement sample** (format unverified). Until then this stays open as N-03(b).

**Part 6: tests** (isolated `race_*` DB, `tests/test_money_integrity.py`, `tests/test_pages.py`):
* path token 403 with header mode on; header token works; wrong token 403; rotation kills the old token;
* amount above `bksms_max_each` -> unmatched, nothing booked; daily total cap, concurrent posts cannot exceed it (lock);
* old / future SMS time -> unmatched; no time -> as before;
* 10 wrong tokens -> 429, audited, correct token after the pause works; the token is never written to the audit log;
* settings page never prints the token inside a URL; existing flows (S5 TrxID registry, modem path) unchanged.
* Page check of Settings > bKash SMS in the browser (light/dark/phone).

## 4. Order, size, risk

Parts 1, 2, 3, 4, 6 are one small change (about 3 files + schema keys in `settings`, no new tables, no migration of money data).
Part 5 (cheap half) is a small addition to `reconcile.py`/template. No deploy window needed; the only operational step is on the
office phone (switch the forwarder app to a header, then rotate the token).

Risk: if the forwarder app cannot send a header, switching it OFF would stop auto-renew. That is why existing installs stay ON and
the switch is a button the administrator presses, with the old behaviour one click back.

## 5. Decisions needed

| ID | Question | Recommended |
|---|---|---|
| D-N03-1 | Can the forwarder app send a custom header? | check on the phone, then press the switch |
| D-N03-2 | Per-SMS and per-day limits (Tk)? | your numbers; `0` until you say |
| D-N03-3 | Real bKash merchant statement sample for matching (Part 5b) | send one with names/numbers hidden |
| D-N03-4 | Part 3 age limit 48 hours | accept |

## 6. Not covered

A spoofed SMS arriving at the modem from a forged sender (no cryptographic check exists in SMS); only the limits, the freshness
check and the daily statement comparison reduce that risk. Production log retention and the phone setup are unverified.
