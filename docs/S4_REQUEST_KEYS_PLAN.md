# S4 plan: request keys (idempotency) for every money form

**Status: IMPLEMENTED on the branch (uncommitted) on 2026-12-22; see section 13 for what differs from this plan.** Written 2026-12-22 from the code at commit `81268d7` and section 5.5 of the historical plan (`docs/ACCOUNTING_COLLECTION_REMEDIATION_PLAN.md`, design still valid, owner-approval parts superseded). No owner decision, name or approval is needed for any item below.

## 1. What exists today

* Only the bill-collection form has a key: `form_token`, a hidden field (`collect_form.html:70`) stored in `collections.form_token` with `UNIQUE KEY uq_token`. It is safe for the same form sent twice (test `B1c` passes) but not for two forms or two actors.
* Every other money route books the same request again if it is posted twice (test `E13.double_submit`: Renew, Add Balance and Payments > add each booked twice). Failing test `D2` is the same cause: a manual Renew does not check that the package was just renewed.
* Every HTML form already carries one shared hidden field from one helper: `csrf_input()` (`app.py:301`, used by 226 template places). That is the natural place to add a second hidden field.

## 2. Operations that need a key

All routes that record money (the same list as the Administrator-only rule, `docs/REMEDIATION_POLICY.md` section 2), plus the two reversals that are easy to double-click:

| Route (function) | Form template | Mass? |
|---|---|---|
| `/collect/<id>` (`collect_one`) | `collect_form.html` | no (has `form_token`; keep it and add the key) |
| `/subscribers/<id>/renew` (`subscriber_renew`) | `subscriber_view.html:317` | no |
| `/subscribers/activate` (`subscriber_activate`) | `_activation_form.html` (+ `activation.js`) | no |
| `/subscribers/mass-activate`, `/subscribers/mass-payment`, `/subscribers/bulk` (renew) | `subscribers.html` dialogs | yes: one key row per customer |
| `/subscribers/<id>/balance` (`subscriber_balance`) | `subscriber_view.html:366`, `subscribers.html` pay dialog | no |
| `/payments/add` (`payment_add`) | `payments.html:83` | no |
| `/subscribers/charges/<id>/paid`, `/subscribers/charges/bulk` | `charges.html` | bulk: one key row per charge |
| `/bkash-payments/add`, `/admins/balance` | `bkash_payments.html:69`, `_balance_dialog.html` | no |
| `/collect/deposit`, `/my-users/balance`, `/cashflow/topup/<id>/correct`, `/subscribers/<id>/revert` | their templates | no (not payment entry, but a double click books twice) |

Not needed: bKash/SMS/portal settle (their own row and `uq_trx` are the key), auto renew (the expiry date read under the lock).

## 3. Table

```sql
CREATE TABLE IF NOT EXISTS op_requests (
  op_key       CHAR(32)      NOT NULL,            -- 32 hex characters, one per form instance
  item         INT UNSIGNED  NOT NULL DEFAULT 0,  -- customer or charge id inside a mass action, else 0
  action       VARCHAR(32)   NOT NULL,
  actor_id     INT UNSIGNED  NOT NULL,
  payload_ver  SMALLINT UNSIGNED NOT NULL,
  payload_hash CHAR(64)      NOT NULL,            -- SHA-256 of the canonical fields (plan 5.5.1)
  state        VARCHAR(12)   NOT NULL DEFAULT 'done',   -- done / cancelled
  result_kind  VARCHAR(16)   NOT NULL DEFAULT '',
  result_id    INT UNSIGNED  NULL,
  created_at   DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (op_key, item),
  KEY idx_created (created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
```

The unique constraint is the PRIMARY KEY (`op_key`, `item`). It stops a second row; the stored `actor_id`, `action` and `payload_hash` stop a different user, a different action and a changed amount from reusing the key.

## 4. Transaction boundary and lock order

1. The key row is inserted **first, inside the same transaction as the money** (step 0 of the lock order, before the customer lock): `INSERT ... ON DUPLICATE KEY UPDATE op_key = op_key`, then `SELECT ... FOR UPDATE`. (A plain INSERT that meets a duplicate takes a shared lock and can deadlock when three requests race.)
2. New key: do the booking, fill `result_kind`/`result_id` as the last write, commit. Money and key commit together, so a saved key always has its result.
3. Key already there: **do not book**. Same actor and same hash: show the existing receipt ("already saved at hh:mm"). Another actor, action or hash: refuse with a message; nothing is booked.
4. A booking refused by a rule (low balance, owes nothing) rolls back, so the key is free and the corrected form can be sent again.
5. `core.money_retry` re-runs the whole function after a deadlock; the rollback also removed the key row, so the retry inserts it again. No outside call (SMS, router) is made before the commit, so a retry repeats nothing outside the database.

## 5. How a form gets its key (the one real design point)

* The key is created when the page is **rendered**: a Jinja helper next to `csrf_input()` writes `<input type="hidden" name="op_key" value="...">`. It is signed with the panel's secret (itsdangerous, already used by Flask sessions) over: key, user id, action, `session_epoch`, issue time. No new package.
* **Valid for 12 hours.** The signature and age are checked before any booking begins. The signature carries `session_epoch`, which changes at every restore, so every form opened before a restore is refused automatically (the restore needs no special rule for this table).
* **Problem to solve in code, not by anyone's decision:** some pages reuse one dialog for many submissions without reloading (`app.js:73` sets `form.action` of the Add-Balance dialog; `activation.js` posts in place). One key per page load would then refuse the second, legitimate payment. So the key must be renewed per submission: the script puts a fresh key into the form every time a dialog opens, from a small endpoint `GET /op-key?action=...` (signed, same rules). Forms that reload the page after posting get a new key from the render. Test I9/E13 and a new "two different payments from one open dialog" test prove a valid second payment is not blocked.
* A request **without** a key is refused with HTTP 400 and the text "Open the page again" before booking. After the release, pages opened by the old code (no key) fail once until reloaded; this is acceptable and tested.

## 6. Mass actions and retries

One transaction and one key row per customer (item = customer id); the hash covers the whole list. If the batch stops half way (deadlock skip, closed browser), sending the same form again skips the customers already done and continues with the rest. This matches the one-customer-per-transaction Mass Renew already built (E8).

## 7. "Seen values" (fixes `D2`)

The Renew/Activation/Collection form also carries the expiry the user saw. Under the customer lock the server compares it with the current expiry; if it moved (another renewal won the race) the request is refused with "renewed meanwhile, nothing was saved". This is what turns `D2` green; it must not be claimed fixed before S4 exists.

## 8. Backup and restore

* `op_requests` is an ordinary table in the dump. After a restore the table holds the keys of the backup's time; forms from before the restore are already refused (epoch). Rows older than 30 days are deleted by maintenance (the 12-hour validity means a deleted key can never be replayed).
* Nothing is emptied by a restore, and no row is copied back from the safety copy: a booking lost by a restore is listed in the restore result (existing), and its form is dead anyway.

## 9. Migration, rollback, deployment

* Migration: one `CREATE TABLE IF NOT EXISTS` in `sql/panel_schema.sql` (idempotent; applied by install, update and restore as for every table). No existing table changes.
* Rollback: revert the code. The old code ignores the table and the hidden field. Dropping the table is optional.
* Deployment: ordinary rolling reload (no panel stop). Pages open during the reload fail once with "Open the page again". Test machine rehearsal: restore a copy, apply schema twice, run the S4 tests.

## 10. Tests to write first (red on the current code)

`E13.double_submit` (exists, red), `D2` (exists, flaky red), and new: same key twice at once gives one booking; same key after a lost answer shows the existing receipt; another user with the same key refused; same key with a different amount refused; key older than 12 hours refused; no key refused; two different payments from one open dialog both book; mass action stopped half way and re-sent books the rest only; deadlock retry keeps one booking; schema applied twice.

## 11. Files that will change

`sql/panel_schema.sql`, `panel/core.py` (key helper, `begin_op`, signing, cleanup), `panel/app.py` (Jinja helper, `/op-key`), `panel/maintenance.py` (30-day clean-up), the route files of section 2 (`app.py`, `mod_subs.py`, `mod_subview.py`, `mod_accounting.py`, `mod_bkash_report.py`, `mod_people.py`, `mod_extras.py`, `mod_collect.py`), templates in section 2, `static/js/app.js` and `activation.js`, `tests/test_money_integrity.py`, `tests/test_pages.py`.

## 12. Why it was not implemented in this pass

It touches about ten routes, about ten templates and two scripts, and the dialog-reuse problem in section 5 needs a design that is checked in a real browser page (the rule here is not to run localhost/browser checks). The plan is complete enough to implement next; stopping here keeps the review of `81268d7` separate from a large change.

## 13. As built (differences from sections 3 to 11)

* **Table:** `op_requests` has, besides the plan's columns, `target_id`, `amount`, `nonce` and `completed_at`. PRIMARY KEY `(op_key, item)`. `nonce` tells a request whether it wrote the row itself (new) or found it (already saved).
* **Key creation:** inside `csrf_input()` (every form, 226 places), signed with the app secret (itsdangerous), covering key, user and `session_epoch`. **No `/op-key` endpoint and no JavaScript change was needed**: every money form submits with a normal POST and the page reloads, so the next page has a new key. Back-button resubmission and double click send the same key and are answered "Already saved".
* **Claim point:** the key row is written right **after** the customer row is locked (inside `lock_customer`/`lock_customers`), not before it, because locking ends the old snapshot with a rollback that would remove an earlier row. Two requests with one key and different customers cannot wait for each other, so no new deadlock is possible. Routes that lock no customer (`/payments/add`, `/bkash-payments/add`, `/admins/balance`) claim at once.
* **Routes with a key:** collection (POST), renew, activation, Add Balance, charge paid, bulk charges, payments/add, bKash recharge, reseller recharge, and per customer in mass-activate, mass-payment and bulk renew. Not keyed (not payment entry, unchanged): `/collect/deposit`, `/my-users/balance`, recharge correction, revert.
* **Refusals (HTTP 400, nothing booked):** no key, bad signature, another user's key, key older than 12 hours, key made before a restore, and the same key with different content.
* **D2:** the Renew form now also carries `seen_expiry`; under the customer lock a different current expiry refuses the request ("renewed meanwhile"). This is enforced **only when the field is sent**: the real form always sends it; a hand-made request without it is not protected against this particular race (it is still protected against double submission by its key).
* **Result reference:** stored (`result_kind`/`result_id`) for `/payments/add` so that "Already saved" opens the receipt; other routes answer with the previous page and the message.
* **Maintenance** deletes rows older than 30 days.
* **Not verified:** behaviour in a real browser (no browser check was run); the dialog reuse analysis in section 5 rests on reading the scripts.
