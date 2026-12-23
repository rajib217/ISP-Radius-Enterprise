"""bKash Tokenized Checkout (v1.2.0-beta): the one place the panel talks to bKash.

Used by the customer portal (renewals, mod_portal.py) and Add Balance (reseller top-ups, mod_topup.py).

Money rules:
  * A payment is credited only by settle_portal() / settle_topup(), and only by the UPDATE that flips the row
    from 'pending' to 'completed' (the database row lock makes that happen once, even when the callback and the
    background check arrive together). The renewal or balance change runs in the same transaction.
  * confirm() never guesses. When execute times out or is refused, it asks bKash for the payment's status.
    When bKash cannot be reached at all, the row stays 'pending' and sweep() asks again later.
  * Every request and answer is written to gateway_logs, with secrets and tokens removed."""
import tracelog
import json
import time
import urllib.error
import urllib.request

import pymysql
from flask import g

import core
import db

BASE = {"sandbox": "https://tokenized.sandbox.bka.sh/v1.2.0-beta/tokenized/checkout/",
        "live": "https://tokenized.pay.bka.sh/v1.2.0-beta/tokenized/checkout/"}
TIMEOUT = 25                 # seconds for one bKash request
TOKEN_LIFE = 50 * 60         # bKash id_tokens last 60 minutes; reuse for 50
REFRESH_LIFE = 27 * 86400    # refresh_tokens last 28 days
SWEEP_AFTER = 15             # minutes: leave a payment alone while the customer may still be on the bKash page
SWEEP_EVERY = 10             # minutes between background checks of one payment
SWEEP_DAYS = 3               # stop asking after this; staff can still see the row
EXPIRE_WAITING = 60          # minutes: an unpaid ("Initiated") payment older than this is marked failed
SECRET_FIELDS = ("app_secret", "app_key", "password", "id_token", "refresh_token", "authorization")
TABLES = {"portal": "portal_payments", "topup": "topups"}


class BkashError(Exception):
    def __init__(self, message, lost=False):
        super().__init__(message)
        self.lost = lost      # True: the request may have reached bKash but its answer did not reach us


def configured():
    s = core.cfg()
    return s.get("bkash_on") == "1" and all(s.get(k) for k in ("bkash_key", "bkash_secret", "bkash_user", "bkash_pass"))


def fee_for(amount):
    s = core.cfg()
    try:
        fee = float(s.get("bkash_fee") or 0)
    except ValueError:
        fee = 0.0
    return round(amount * fee / 100.0 if s.get("bkash_fee_type") != "fixed" else fee, 2)


def base_url():
    return BASE["sandbox" if core.cfg().get("bkash_mode") == "sandbox" else "live"]


# ===================================================================== audit log
def redact(obj):
    if isinstance(obj, dict):
        return {k: ("***" if str(k).lower() in SECRET_FIELDS else redact(v)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [redact(v) for v in obj]
    return obj


def _log(step, flow, ref, payment_id, http, ms, ok, body, answer, error=""):
    """Write one gateway call on its own connection, so the record survives even if the caller rolls back."""
    try:
        conn = db.connect()
        try:
            with conn.cursor() as cur:
                cur.execute("INSERT INTO gateway_logs (gateway, flow, ref_id, payment_id, step, http_status, ms, ok, "
                            "request, response, error) VALUES ('bkash', %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                            (flow[:16], int(ref or 0), (payment_id or "")[:64], step[:32], http, ms, 1 if ok else 0,
                             json.dumps(redact(body or {}))[:8000], json.dumps(redact(answer or {}))[:8000], error[:255]))
            conn.commit()
        finally:
            conn.close()
    except Exception as exc:          # the table may be missing until install.sh is re-run; never break a payment for a log
        core.swallowed("bkash gateway log", exc)


# ===================================================================== HTTP
def call(step, body, flow="", ref=0, payment_id="", token=None):
    """POST one Tokenized Checkout step and return bKash's JSON answer (a dict). Raises BkashError."""
    s = core.cfg()
    if step.startswith("token/"):
        headers = {"username": s["bkash_user"], "password": s["bkash_pass"]}
    else:
        headers = {"authorization": token, "x-app-key": s["bkash_key"]}
    headers.update({"Content-Type": "application/json", "Accept": "application/json",
                    "User-Agent": "Mozilla/5.0 (compatible; ISP-RADIUS-Panel)"})
    req = urllib.request.Request(base_url() + step, data=json.dumps(body).encode(), method="POST", headers=headers)
    started = time.time()
    payment_id = payment_id or str(body.get("paymentID", ""))
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            raw = r.read().decode() or "{}"
            http = r.status
        try:
            answer = json.loads(raw)
        except ValueError:
            answer = {"_raw": raw[:500]}
        ms = int((time.time() - started) * 1000)
        ok = str(answer.get("statusCode", "0000")) == "0000"
        _log(step, flow, ref, payment_id or str(answer.get("paymentID", "")), http, ms, ok, body, answer)
        if "_raw" in answer:
            raise BkashError("bKash sent an answer that is not JSON.", lost=True)
        return answer
    except urllib.error.HTTPError as e:
        ms = int((time.time() - started) * 1000)
        try:
            answer = json.loads(e.read().decode() or "{}")
        except (ValueError, OSError):
            answer = {}
        detail = " ".join(str(v) for v in answer.values() if v and not isinstance(v, (dict, list)))[:160]
        _log(step, flow, ref, payment_id, e.code, ms, False, body, answer, "HTTP %s" % e.code)
        hint = ""
        if e.code in (401, 403):
            drop_token()
            hint = (" Common causes: Live mode with test credentials (or the reverse), a wrong Key/Secret/Username/"
                    "Password, or this server's IP address is not whitelisted by bKash.")
        raise BkashError("bKash refused the %s request (HTTP %s)%s.%s" % (step, e.code, (": " + detail) if detail else "", hint),
                         lost=e.code >= 500)
    except (urllib.error.URLError, OSError) as e:
        ms = int((time.time() - started) * 1000)
        _log(step, flow, ref, payment_id, None, ms, False, body, {}, "no answer: %s" % e)
        raise BkashError("Could not reach bKash. Try again in a moment.", lost=True)


# ===================================================================== token
def _cache():
    row = core.q("SELECT svalue FROM settings WHERE skey = 'bkash_token_cache'", one=True)
    try:
        return json.loads(db.decrypt_value(row["svalue"])) if row else {}
    except (ValueError, TypeError):
        return {}


def drop_token():
    try:
        core.x("DELETE FROM settings WHERE skey = 'bkash_token_cache'")
        core.commit()
    except Exception as exc:
        core.swallowed("bkash token cache drop", exc)


def token():
    """An id_token: the cached one for 50 minutes, then a refresh with refresh_token, then a new grant."""
    s = core.cfg()
    sig = "%s|%s|%s" % (s.get("bkash_mode"), s.get("bkash_key"), s.get("bkash_user"))
    cached, now = _cache(), time.time()
    if cached.get("sig") != sig:
        cached = {}
    if cached.get("token") and cached.get("exp", 0) > now:
        return cached["token"]
    keys = {"app_key": s["bkash_key"], "app_secret": s["bkash_secret"]}
    data = None
    if cached.get("refresh") and cached.get("rexp", 0) > now:
        try:
            data = call("token/refresh", dict(keys, refresh_token=cached["refresh"]), flow="token")
        except BkashError:
            data = None
        if data and not data.get("id_token"):
            data = None
    fresh_grant = data is None
    if fresh_grant:
        data = call("token/grant", keys, flow="token")
    if not data.get("id_token"):
        reply = json.dumps({k: v for k, v in data.items() if "token" not in k.lower()})[:220]
        raise BkashError("bKash did not give a token. Its reply was: %s" % reply)
    new = {"sig": sig, "token": data["id_token"], "exp": now + TOKEN_LIFE,
           "refresh": data.get("refresh_token") or cached.get("refresh", ""),
           "rexp": (now + REFRESH_LIFE) if (fresh_grant or data.get("refresh_token")) else cached.get("rexp", 0)}
    with core.get_db().cursor() as cur:
        db.save_setting(cur, "bkash_token_cache", json.dumps(new))
    core.commit()
    return data["id_token"]


# ===================================================================== payment steps
def create(flow, ref, amount, payer, callback, invoice):
    """Start a payment. Returns bKash's answer, which always has paymentID and bkashURL. Raises BkashError."""
    data = call("create", {"mode": "0011", "payerReference": str(payer)[:50], "callbackURL": callback,
                           "amount": "%.2f" % amount, "currency": "BDT", "intent": "sale",
                           "merchantInvoiceNumber": invoice}, flow=flow, ref=ref, token=token())
    if not data.get("bkashURL") or not data.get("paymentID"):
        raise BkashError(str(data.get("statusMessage") or data.get("errorMessage") or "bKash did not start the payment."))
    return data


def query(payment_id, flow="", ref=0):
    return call("payment/status", {"paymentID": payment_id}, flow=flow, ref=ref, token=token())


def _msg(data, default):
    return str((data or {}).get("statusMessage") or (data or {}).get("errorMessage") or default)


def confirm(payment_id, flow="", ref=0):
    """Finish a payment the customer approved. Returns (state, data):
    'completed' (money taken, data has trxID and amount), 'failed' (nothing taken), 'waiting' (the customer has not
    approved it yet) or 'unknown' (bKash could not be asked; try again later)."""
    answer, lost = None, False
    try:
        answer = call("execute", {"paymentID": payment_id}, flow=flow, ref=ref, token=token())
        if str(answer.get("statusCode")) == "0000" and str(answer.get("transactionStatus", "")) == "Completed" \
                and _paid(answer) > 0:
            return "completed", answer
        # Completed but without an amount: fall through and ask for the status (which carries the
        # amount) instead of crediting a payment whose amount was never verified.
    except BkashError:
        lost = True          # timeout or HTTP error: execute may or may not have gone through
    # already executed, refused, or the answer was lost: ask bKash what state the payment is in
    try:
        st = query(payment_id, flow, ref)
    except BkashError:
        return "unknown", answer or {}
    ts = str(st.get("transactionStatus", ""))
    if str(st.get("statusCode")) == "0000" and ts == "Completed":
        return "completed", st
    if ts in ("Initiated", "Authorized", "Pending Authorized"):
        if answer is not None and not lost:          # execute gave a clear refusal (wrong PIN, low balance, ...)
            return "failed", dict(st, statusMessage=_msg(answer, "bKash refused the payment."))
        return ("unknown" if lost else "waiting"), st
    if not ts and str(st.get("statusCode")) != "0000" and lost:
        return "unknown", st
    return "failed", dict(st, statusMessage=_msg(st, _msg(answer, "bKash did not complete the payment.")))


# ===================================================================== crediting (once)
def _paid(data):
    try:
        return float((data or {}).get("amount") or 0)
    except (TypeError, ValueError):
        return 0.0


def mark(flow, row_id, status, message):
    """Close a pending row without crediting anything (only while it is still pending)."""
    core.x("UPDATE %s SET status = %%s, message = %%s, checked_at = NOW() WHERE id = %%s AND status = 'pending'" % TABLES[flow],
           (status, str(message)[:255], row_id))
    core.commit()


def _amount_ok(flow, row, data):
    """True only when bKash reports paying exactly amount + fee. Fails closed: a missing, unreadable
    or zero amount marks the row failed for a manual check instead of crediting an unverified payment."""
    want = float(row["amount"]) + float(row["fee"])
    paid = _paid(data)
    if paid <= 0:
        mark(flow, row["id"], "failed", "BKASH CONFIRMED THIS PAYMENT WITHOUT AN AMOUNT (trx %s, %.2f WAS EXPECTED): "
             "check this payment by hand." % ((data or {}).get("trxID", "?"), want))
        core.audit("bkash_amount_missing", row.get("payment_id", ""), "no amount in bKash answer, expected %.2f" % want, who="bkash")
        core.commit()
        return False
    if abs(paid - want) > 0.01:
        mark(flow, row["id"], "failed", "PAID %.2f BUT %.2f WAS EXPECTED (trx %s): check this payment by hand."
             % (paid, want, data.get("trxID", "?")))
        core.audit("bkash_amount_mismatch", row.get("payment_id", ""), "paid %.2f expected %.2f" % (paid, want), who="bkash")
        core.commit()
        return False
    return True


def _raw_trx(data):
    v = (data or {}).get("trxID")
    return None if v is None else str(v)


def _hold(flow, row, data, why):
    """bKash says the money was taken, but the TrxID is missing or not usable (or the booking cannot be made yet). Paying and renewing
    are two separate events: the payment is KEPT, not failed and not lost. Status pending_reconciliation, bKash's own answer stored on
    the row and in gateway_logs, no renewal, no balance change, NO claim. Only an Administrator can book it (reconcile)."""
    core.get_db().rollback()
    answer = json.dumps(redact(data or {}))[:8000]
    msg = ("bKash reports this payment as paid but it cannot be booked (%s). NOT booked. An Administrator must check it on bKash "
           "and reconcile it. Payment ID %s." % (why, row.get("payment_id") or "?"))[:255]
    core.x("UPDATE %s SET status = 'pending_reconciliation', message = %%s, gateway_response = %%s, checked_at = NOW() "
           "WHERE id = %%s AND status = 'pending'" % TABLES[flow], (msg, answer, row["id"]))
    core.audit("bkash_pending_reconciliation", row.get("payment_id", "") or str(row["id"]), "%s #%s: %s" % (flow, row["id"], why), who="bkash")
    core.commit()
    _log("reconcile_hold", flow, row["id"], row.get("payment_id", ""), 200, 0, False, {"hold": why}, data, why)
    return False


def _reconciled(table, row_id, by, trx):
    """Part of the booking transaction: who reconciled it, and the audit line."""
    if by:
        core.x("UPDATE %s SET reconciled_by = %%s, reconciled_at = NOW() WHERE id = %%s" % table, (by[:64], row_id))
        core.audit("bkash_reconciled", trx, "%s #%s booked as bKash %s by %s" % (table, row_id, trx, by), who=by)


def _book_portal(row, data, trx_raw, from_status, by=None):
    """Book a paid portal payment: customer lock, the row, the TrxID claim, then the seller and the renewal, all in one transaction
    and the commit. Raises core.TrxRefused (nothing changed) when the TrxID is not acceptable or already booked."""
    import mod_subs
    sub = core.lock_customer(row["subscriber_id"])
    cur_row = core.q("SELECT status FROM portal_payments WHERE id = %s FOR UPDATE", (row["id"],), one=True)
    if cur_row and cur_row["status"] == from_status and not sub:
        # E10: bKash holds the money of a customer who no longer exists. Booking can never work, and "no change" would make the sweep try
        # again for ever: keep it for an Administrator (pending_reconciliation), who decides what to do with the money
        if from_status == "pending":
            _hold("portal", row, data, "the customer of this payment no longer exists")
            return False
        raise core.TrxRefused("The customer of this payment no longer exists, so it cannot be booked. Nothing was changed.")
    if not sub or not cur_row or cur_row["status"] != from_status:
        core.commit()
        return False
    trx = core.claim_trx(trx_raw, "portal", row["id"], float(row["amount"]))
    try:
        with core.get_db().cursor() as cur:
            cur.execute("UPDATE portal_payments SET status = 'completed', trx_id = %s, message = '', checked_at = NOW() "
                        "WHERE id = %s AND status = %s", (trx, row["id"], from_status))
            first = cur.rowcount == 1
    except pymysql.err.IntegrityError:
        core.get_db().rollback()
        raise core.TrxRefused("Trx %s is already booked in the portal payments." % trx)
    if not first:
        core.commit()
        return False
    old_me = getattr(g, "me", None)
    g.me = {"username": "portal:" + sub["username"], "role": "staff", "id": 0}     # "received by"; never a seller
    try:
        credit_id = _credit_seller(sub, row, trx)
        mod_subs.do_renew(sub, int(row["days"]), float(row["amount"]), "bkash", ("bKash %s" % trx)[:255])
        core.x("UPDATE portal_payments SET payment_ref = %s WHERE id = %s", (g.get("last_payment"), row["id"]))
        if credit_id and g.get("last_payment"):
            core.x("UPDATE user_ledger SET payment_id = %s WHERE id = %s", (g.last_payment, credit_id))    # S6: a revert takes exactly this back
        core.audit("portal_payment", sub["username"], "%.2f bKash %s" % (float(row["amount"]), trx), who=sub["username"])
        _reconciled("portal_payments", row["id"], by, trx)
    finally:
        if old_me is None:
            g.pop("me", None)
        else:
            g.me = old_me
    core.commit()
    return True


def settle_portal(row, data):
    """Renew the customer for a completed portal payment. Returns True when this call did the renewal."""
    if not _amount_ok("portal", row, data):
        return False
    if core.norm_trx(_raw_trx(data)) is None:
        return _hold("portal", row, data, "TrxID %r" % (_raw_trx(data) or "")[:40])
    try:
        return _book_portal(row, data, _raw_trx(data), "pending")
    except core.TrxRefused as e:
        # The TrxID was already booked somewhere else: close this row as failed instead of crashing the callback / sweep,
        # so the office can check it by hand. The money was never credited here.
        core.get_db().rollback()
        mark("portal", row["id"], "failed", "Trx %s is already booked somewhere else: check this payment by hand." % ((_raw_trx(data) or "?")[:40]))
        core.audit("bkash_trx_duplicate", row.get("payment_id", ""), "Trx %s already booked (%s)" % ((_raw_trx(data) or "?")[:40], e), who="bkash")
        core.commit()
        return False


def _credit_seller(sub, row, trx):
    """A reseller's customer paid in the portal: the money (without the bKash fee) goes into the seller's balance,
    then the seller's own package price is taken from it, as when the seller activates the customer themself.
    If the seller's price is above what is in their balance even after the credit, the customer is still renewed
    (they paid) and the shortfall is written in the audit log for the office."""
    import mod_subs
    owner = core.q("SELECT id, username, role FROM panel_admins WHERE username = %s", (sub.get("created_by") or "",), one=True)
    if not owner or owner["role"] not in core.SELLER_ROLES:
        return None
    amount = float(row["amount"])
    with core.get_db().cursor() as cur:
        cur.execute("UPDATE panel_admins SET balance = balance + %s WHERE id = %s", (amount, owner["id"]))
        cur.execute("SELECT balance FROM panel_admins WHERE id = %s", (owner["id"],))
        after = cur.fetchone()["balance"]
        cur.execute("INSERT INTO user_ledger (user_id, amount, balance_after, method, note, created_by) "
                    "VALUES (%s, %s, %s, 'bkash', %s, %s)",
                    (owner["id"], amount, after, ("Customer %s paid in the portal, bKash %s" % (sub["username"], trx))[:255],
                     "portal:" + sub["username"][:56]))
        credit_id = cur.lastrowid
    why = mod_subs.charge_me(sub, "Portal bKash renewal %s +%d days" % (sub["username"], int(row["days"])), int(row["days"]))
    if why:
        core.audit("portal_seller_short", sub["username"], why[:500], who="bkash")
    return credit_id


def _book_topup(row, data, trx_raw, from_status, by=None):
    """Book a paid seller top-up: the row, the TrxID claim, then the seller's balance, in one transaction. Commits. Raises
    core.TrxRefused (nothing changed) when the TrxID is not acceptable or already booked."""
    core.get_db().rollback()
    core.claim_op()                      # the Administrator's form key, if any, is written now (a top-up locks no customer)
    cur_row = core.q("SELECT status FROM topups WHERE id = %s FOR UPDATE", (row["id"],), one=True)
    if not cur_row or cur_row["status"] != from_status:
        core.commit()
        return False
    trx = core.claim_trx(trx_raw, "topup", row["id"], float(row["amount"]))
    try:
        with core.get_db().cursor() as cur:
            cur.execute("UPDATE topups SET status = 'completed', trx_id = %s, message = '', checked_at = NOW() "
                        "WHERE id = %s AND status = %s", (trx, row["id"], from_status))
            if cur.rowcount != 1:
                core.commit()
                return False
    except pymysql.err.IntegrityError:
        core.get_db().rollback()
        raise core.TrxRefused("Trx %s is already booked in the top-ups." % trx)
    with core.get_db().cursor() as cur:
        cur.execute("UPDATE panel_admins SET balance = balance + %s WHERE id = %s", (row["amount"], row["user_id"]))
        cur.execute("SELECT username, balance FROM panel_admins WHERE id = %s", (row["user_id"],))
        who = cur.fetchone() or {"username": "?", "balance": 0}
        cur.execute("INSERT INTO user_ledger (user_id, amount, balance_after, method, note, created_by) "
                    "VALUES (%s, %s, %s, 'bkash', %s, %s)",
                    (row["user_id"], row["amount"], who["balance"], ("bKash %s %s" % (trx, row["note"])).strip()[:255],
                     who["username"]))
        cur.execute("UPDATE topups SET ledger_id = %s WHERE id = %s", (cur.lastrowid, row["id"]))      # S6: the void finds the ledger line by id
    core.audit("balance_topup", who["username"], "%.2f bKash %s" % (float(row["amount"]), trx), who=who["username"])
    _reconciled("topups", row["id"], by, trx)
    core.commit()
    return True


def settle_topup(row, data):
    """Add a completed top-up to the seller's balance. Returns True when this call added it."""
    if not _amount_ok("topup", row, data):
        return False
    if core.norm_trx(_raw_trx(data)) is None:
        return _hold("topup", row, data, "TrxID %r" % (_raw_trx(data) or "")[:40])
    try:
        return _book_topup(row, data, _raw_trx(data), "pending")
    except core.TrxRefused as e:
        core.get_db().rollback()
        mark("topup", row["id"], "failed", "Trx %s is already booked somewhere else: check this payment by hand." % ((_raw_trx(data) or "?")[:40]))
        core.audit("bkash_trx_duplicate", row.get("payment_id", ""), "Trx %s already booked (%s)" % ((_raw_trx(data) or "?")[:40], e), who="bkash")
        core.commit()
        return False


def reconcile(flow, row_id, trx_raw, admin_name):
    """An Administrator books a payment that is waiting in pending_reconciliation, after checking its TrxID on bKash. Returns
    (ok, message). Checks first, against what bKash itself said (stored on the row): it is the same payment (paymentID), it was
    Completed, and the amount is exactly amount + fee. The TrxID the Administrator typed then goes through the same claim as every
    booking. Whatever fails, the row stays exactly as it was, still waiting; a booked row cannot be booked again."""
    if flow not in TABLES:
        return False, "Unknown payment type."
    core.get_db().rollback()
    row = core.q("SELECT * FROM %s WHERE id = %%s" % TABLES[flow], (row_id,), one=True)
    if not row or row["status"] != "pending_reconciliation":
        return False, "This payment is not waiting for reconciliation (it may have been booked already)."
    try:
        stored = json.loads(row.get("gateway_response") or "")
    except ValueError:
        stored = None
    if not isinstance(stored, dict) or not stored:
        return False, "bKash's original answer is not stored for this payment, so it cannot be checked here. Nothing was booked."
    if not row.get("payment_id") or str(stored.get("paymentID") or "") != str(row["payment_id"]):
        return False, "bKash's stored answer is for another payment ID (%s, this payment is %s). Nothing was booked." % (
            stored.get("paymentID") or "none", row.get("payment_id") or "none")
    if str(stored.get("transactionStatus", "")) != "Completed":
        return False, "bKash's stored answer does not say Completed. Nothing was booked."
    want = float(row["amount"]) + float(row["fee"])
    if abs(_paid(stored) - want) > 0.01:
        return False, "bKash's stored amount (%.2f) is not the payment's amount (%.2f). Nothing was booked." % (_paid(stored), want)
    if core.norm_trx(trx_raw) is None:
        return False, "Enter the bKash TrxID as bKash shows it: 6 to 32 letters and digits. Nothing was booked."
    data = dict(stored, trxID=(trx_raw or "").strip())
    try:
        ok = (_book_portal if flow == "portal" else _book_topup)(row, data, data["trxID"], "pending_reconciliation", admin_name)
    except core.TrxRefused as e:
        core.get_db().rollback()
        return False, "%s Nothing was booked; the payment is still waiting." % e
    if not ok:
        return False, "This payment was booked or changed by someone else meanwhile. Nothing was booked twice."
    return True, "Booked as bKash %s." % core.norm_trx(trx_raw)


SETTLE = {"portal": settle_portal, "topup": settle_topup}


def check(flow, row):
    """Confirm one pending row with bKash and credit it if paid. Returns the row's state afterwards:
    'completed', 'failed', 'waiting' or 'unknown'."""
    if row["status"] != "pending":
        return row["status"]
    if not row.get("payment_id"):
        return "unknown"
    state, data = confirm(row["payment_id"], flow, row["id"])
    if state == "completed":
        SETTLE[flow](row, data)
        fresh = core.q("SELECT status FROM %s WHERE id = %%s" % TABLES[flow], (row["id"],), one=True)
        return fresh["status"] if fresh else "completed"
    if state == "failed":
        mark(flow, row["id"], "failed", _msg(data, "bKash did not complete the payment."))
        return "failed"
    msg = ("Waiting for bKash to confirm." if state == "unknown" else "Not paid on bKash yet.")
    core.x("UPDATE %s SET checked_at = NOW(), message = %%s WHERE id = %%s AND status = 'pending'" % TABLES[flow], (msg, row["id"]))
    core.commit()
    return state


def hold_stale():
    """E18 (decision: hold after SWEEP_DAYS): a payment that bKash started but never answered for, still pending after SWEEP_DAYS, is no
    longer checked, and used to stay 'pending' for ever. It now goes to pending_reconciliation with a message: nothing is booked or
    lost, and an Administrator can ask bKash again (recheck) or close it as not paid (close_unpaid). Returns how many were held."""
    held = 0
    for flow, table in TABLES.items():
        rows = core.q("SELECT id, payment_id FROM %s WHERE status = 'pending' AND payment_id <> '' AND created_at < NOW() - INTERVAL %d DAY "
                      "ORDER BY id LIMIT 200" % (table, SWEEP_DAYS))
        for r in rows:
            n = core.x("UPDATE %s SET status = 'pending_reconciliation', checked_at = NOW(), message = %%s WHERE id = %%s AND status = 'pending'" % table,
                       (("bKash did not confirm this payment in %d days, so it is no longer checked. An Administrator must look it up on bKash: "
                         "ask bKash again, or close it as not paid. Payment ID %s." % (SWEEP_DAYS, r["payment_id"]))[:255], r["id"]))
            if n:
                core.audit("bkash_held_unconfirmed", r["payment_id"], "%s #%s not confirmed in %d days" % (flow, r["id"], SWEEP_DAYS), who="bkash")
                held += 1
    core.commit()
    return held


def recheck(flow, row_id, admin_name):
    """The Administrator asks bKash again about a held payment that has no stored answer. Returns (ok, message). A completed payment is
    booked through the normal code (which may hold it again for a missing TrxID); a failed one is closed; no answer changes nothing."""
    if flow not in TABLES:
        return False, "Unknown payment type."
    core.get_db().rollback()
    row = core.q("SELECT * FROM %s WHERE id = %%s" % TABLES[flow], (row_id,), one=True)
    if not row or row["status"] != "pending_reconciliation" or not row.get("payment_id"):
        return False, "This payment is not waiting for a check."
    if row.get("gateway_response"):
        return False, "bKash already answered for this payment (stored): enter its TrxID to book it."
    if not configured():
        return False, "bKash is not set up, so it cannot be asked."
    state, data = confirm(row["payment_id"], flow, row["id"])
    if state == "completed":
        if core.x("UPDATE %s SET status = 'pending', message = '' WHERE id = %%s AND status = 'pending_reconciliation'" % TABLES[flow], (row_id,)) != 1:
            core.get_db().rollback()
            return False, "This payment changed meanwhile. Nothing was done."
        core.commit()
        row = core.q("SELECT * FROM %s WHERE id = %%s" % TABLES[flow], (row_id,), one=True)
        SETTLE[flow](row, data)
        fresh = core.q("SELECT status FROM %s WHERE id = %%s" % TABLES[flow], (row_id,), one=True)
        core.audit("bkash_rechecked", row.get("payment_id", ""), "%s #%s asked again by %s: %s" % (flow, row_id, admin_name, fresh["status"]), who=admin_name)
        core.commit()
        return True, ("bKash confirms the payment: it is now %s." % fresh["status"].replace("_", " "))
    if state == "failed":
        mark_held_failed(flow, row_id, "bKash says the payment did not complete: %s" % _msg(data, "no reason given"), admin_name)
        return True, "bKash says it did not complete. The payment is closed as failed."
    return False, "bKash still gives no answer for this payment. It stays on the list."


def mark_held_failed(flow, row_id, message, admin_name):
    n = core.x("UPDATE %s SET status = 'failed', message = %%s, checked_at = NOW() WHERE id = %%s AND status = 'pending_reconciliation'" % TABLES[flow],
               (str(message)[:255], row_id))
    if n:
        core.audit("bkash_held_closed", str(row_id), "%s #%s: %s (%s)" % (flow, row_id, message[:200], admin_name), who=admin_name)
    core.commit()
    return n


def close_unpaid(flow, row_id, reason, admin_name):
    """The Administrator closes a held payment as NOT PAID (looked up on bKash). Refused when bKash's stored answer says it was paid: such
    a payment must be booked with its TrxID, never closed. Returns (ok, message)."""
    if flow not in TABLES:
        return False, "Unknown payment type."
    reason = (reason or "").strip()
    if len(reason) < 3:
        return False, "Write why it is closed (for example: not found on bKash)."
    core.get_db().rollback()
    row = core.q("SELECT * FROM %s WHERE id = %%s FOR UPDATE" % TABLES[flow], (row_id,), one=True)
    if not row or row["status"] != "pending_reconciliation":
        core.get_db().rollback()
        return False, "This payment is not waiting for a check."
    try:
        stored = json.loads(row.get("gateway_response") or "") if row.get("gateway_response") else {}
    except ValueError:
        stored = {}
    if isinstance(stored, dict) and str(stored.get("transactionStatus", "")) == "Completed":
        core.get_db().rollback()
        return False, "bKash said this payment was paid: it must be booked with its TrxID, not closed."
    n = mark_held_failed(flow, row_id, "Closed by %s as not paid: %s" % (admin_name, reason), admin_name)
    return (True, "Closed as not paid.") if n else (False, "This payment changed meanwhile. Nothing was done.")


def sweep(limit=20):
    """Background check of payments whose callback never arrived or could not be confirmed (run by maintenance.py
    inside a Flask request context). Returns how many rows changed state."""
    try:                       # keep 400 days of gateway history (disputes can come months later)
        core.x("DELETE FROM gateway_logs WHERE created_at < NOW() - INTERVAL 400 DAY LIMIT 5000")
        core.commit()
    except Exception as _exc:
        tracelog.swallowed("bkash.sweep", _exc)
        core.get_db().rollback()
    changed = hold_stale()
    if not configured():
        return changed
    for flow, table in TABLES.items():
        rows = core.q("SELECT * FROM %s WHERE status = 'pending' AND created_at < NOW() - INTERVAL %d MINUTE "
                      "AND created_at > NOW() - INTERVAL %d DAY "
                      "AND (checked_at IS NULL OR checked_at < NOW() - INTERVAL %d MINUTE) ORDER BY id LIMIT %d"
                      % (table, SWEEP_AFTER, SWEEP_DAYS, SWEEP_EVERY, limit))
        for row in rows:
            if not row.get("payment_id"):          # bKash never started it, so nothing can have been paid
                mark(flow, row["id"], "failed", "bKash never started this payment.")
                changed += 1
                continue
            try:
                state = check(flow, row)
            except Exception as exc:               # one broken row must not stop the others
                core.get_db().rollback()
                print("bKash check of %s #%s failed: %s" % (table, row["id"], exc))
                continue
            if state == "waiting":
                age = core.q("SELECT TIMESTAMPDIFF(MINUTE, created_at, NOW()) AS m FROM %s WHERE id = %%s" % table,
                             (row["id"],), one=True)
                if age and age["m"] >= EXPIRE_WAITING:
                    mark(flow, row["id"], "failed", "The customer did not finish paying on bKash.")
                    state = "failed"
            if state in ("completed", "failed"):
                changed += 1
    return changed
