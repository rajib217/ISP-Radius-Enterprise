"""S6: the void functions (docs/S6_VOID_MODEL_PLAN.md).

void_payment(pid, reason) and void_collection(cid, reason) undo money completely and keep every row: a payment is MARKED
(payments.voided_at, void_id), a payment_voids record and its void_lines name everything the void wrote, and nothing is deleted.
They run inside the caller's transaction and never commit (the caller commits, or rolls back on VoidRefused), in the panel's lock
order: the customer row first, then the TrxID claim, then the people (seller, upline), then ledgers. Rules (Revert Last Invoice's,
without its 48-hour limit for the Administrator, decision D-S6-4; a caller may pass max_age_hours for other people):

  * a renewal is voided only while no later payment of the customer (that is not void) exists, and only while the expiry is still the one
    it set; what the void gives back to the customer's balance must not have been spent;
  * a renewal made before the undo data was kept (prev_status NULL) is refused (decision D-S6-3);
  * a payment made by a collection receipt is voided with its receipt (void_collection); a collection made after this release names its
    rows by id (collections.links_exact = 1); an older receipt is voided by its unique receipt number in the rows' notes, and only
    when every row is found and the amounts add up (owner decision 2026-12-23); a charge that only the charge's name identifies is refused;
  * a bKash renewal made online or by SMS (E3, decision D-S6-2): the amount the customer paid goes into the customer's balance and the
    seller's credit for it is taken back; its TrxID stays booked (the money is now the customer's balance). A seller credit that cannot
    be found by its exact link (made before this release) is refused;
  * the bKash TrxID of a hand entry or a collection is released with the void (decision D-S6-1); a collection's POS slip too.

void_collection may raise VoidRefused after it has written some rows: the caller MUST roll back (the routes do). void_payment raises
before it writes. Needs a Flask request context with g.me set."""
import re
from datetime import date, datetime, timedelta

from flask import g

import core
import db
import radius


class VoidRefused(Exception):
    """The void is not allowed or not safe. The caller rolls back."""


def _line(void_id, table, row_id, amount, effect):
    core.x("INSERT INTO void_lines (void_id, table_name, row_id, amount, effect) VALUES (%s, %s, %s, %s, %s)",
           (void_id, table, int(row_id or 0), round(float(amount or 0), 2), effect[:64]))


def _who():
    return ((g.me or {}).get("username") or "?")[:64]


def _gateway_of(pid):
    """('portal', row) / ('sms', row) when this payment was made by bKash online or by an SMS booking, else None."""
    row = core.q("SELECT * FROM portal_payments WHERE payment_ref = %s LIMIT 1", (pid,), one=True)
    if row:
        return "portal", row
    row = core.q("SELECT * FROM sms_payments WHERE payment_id = %s LIMIT 1", (pid,), one=True)
    return ("sms", row) if row else None


def _prepare(p, sub, max_age_hours=None, in_collection=False, refund_outside=False):
    """All the checks for voiding payment row p, and what the void will touch. Raises VoidRefused; writes nothing."""
    pid, sid = p["id"], p["subscriber_id"]
    plan = {"renewal": int(p["days_added"] or 0) > 0 or bool(p.get("swap_days")), "fb": 0.0, "gateway": None, "gw_credit": None, "deposit": None, "credits": [], "claims": [],
            "refund_outside": bool(refund_outside)}
    if p.get("voided_at") or core.q("SELECT 1 AS x FROM payment_voids WHERE source_table = 'payments' AND source_id = %s", (pid,), one=True):
        raise VoidRefused("This payment is already void.")
    if not in_collection and (p.get("collection_id") or "receipt CR-" in (p.get("note") or "")):
        raise VoidRefused("This payment belongs to a collection receipt: void the receipt (Collections) instead.")
    if plan["renewal"]:
        if p.get("prev_status") is None:
            raise VoidRefused("This renewal was made before the undo data was kept, so it cannot be voided exactly. Use an ordinary correction.")
        if not sub:
            raise VoidRefused("The customer of this renewal no longer exists.")
        later = core.q("SELECT id FROM payments WHERE subscriber_id = %s AND id > %s AND voided_at IS NULL AND (collection_id IS NULL OR collection_id <> %s) "
                       "ORDER BY id LIMIT 1", (sid, pid, p.get("collection_id") or 0), one=True)
        if later:
            raise VoidRefused("The customer was renewed or paid again after it (payment #%d): void the later one first." % later["id"])
        if sub.get("expiry_date") != p["period_to"]:
            raise VoidRefused("The customer's expiry was changed after this renewal.")
        if max_age_hours and p["paid_at"] < datetime.now() - timedelta(hours=max_age_hours):
            raise VoidRefused("This renewal is older than %d hours: only the Administrator can void it." % max_age_hours)
        plan["fb"] = float(p["from_balance"] or 0)
        gw = _gateway_of(pid)
        if gw:
            plan["gateway"] = gw
            owner = core.q("SELECT id FROM panel_admins WHERE username = %s AND role IN (%s)" % ("%s", ",".join(["%s"] * len(core.SELLER_ROLES))),
                           [sub.get("created_by") or ""] + list(core.SELLER_ROLES), one=True)
            plan["gw_credit"] = core.q("SELECT id, user_id, amount FROM user_ledger WHERE payment_id = %s AND amount > 0 ORDER BY id LIMIT 1", (pid,), one=True)
            if owner and not plan["gw_credit"] and not gw[1].get("held_at"):     # held_at: an SMS that credited no seller
                raise VoidRefused("The seller's credit for this bKash renewal cannot be found by its exact link (made before this release). "
                                  "Use an ordinary correction.")
        # an online payment becomes the customer's balance; an SMS goes back to 'Needs a match' instead (never both)
        extra = float(p["amount"] or 0) if (gw and gw[0] == "portal" and not refund_outside) else 0.0
        if round(float(sub["balance"] or 0) + plan["fb"] + extra, 2) < 0:
            raise VoidRefused("The money this renewal added to the customer's balance (%.2f) has already been spent." % -plan["fb"])
        # cash beyond the price that the seller paid into the customer's balance (mod_subs.deposit_extra)
        plan["deposit"] = core.q("SELECT id, user_id, amount FROM user_ledger WHERE payment_id = %s AND method = 'transfer' AND amount < 0 LIMIT 1", (pid,), one=True)
        plan["credits"] = core.q("SELECT id, user_id, amount FROM payment_credits WHERE payment_id = %s AND voided_at IS NULL", (pid,))
    plan["claims"] = core.q("SELECT trx_norm FROM trx_claims WHERE source = 'payment' AND source_id = %s AND state = 'booked' FOR UPDATE", (pid,))
    return plan


def _people(p, plan):
    ids = []
    if plan["renewal"] and p.get("payer_id"):
        ids.append(p["payer_id"])
    ids += [c["user_id"] for c in plan["credits"]]
    if plan["deposit"]:
        ids.append(plan["deposit"]["user_id"])
    if plan["gw_credit"]:
        ids.append(plan["gw_credit"]["user_id"])
    return ids


def _give_back(uid, amount, note):
    """Put `amount` back into a seller's balance, with a line in their ledger. Returns the line's id."""
    with core.get_db().cursor() as cur:
        cur.execute("UPDATE panel_admins SET balance = balance + %s WHERE id = %s", (amount, uid))
        cur.execute("SELECT balance FROM panel_admins WHERE id = %s", (uid,))
        after = cur.fetchone()["balance"]
        cur.execute("INSERT INTO user_ledger (user_id, amount, balance_after, method, note, created_by) VALUES (%s, %s, %s, 'transfer', %s, %s)",
                    (uid, amount, after, note[:255], _who()))
        return cur.lastrowid


def _seller_used(sid, lines):
    """How much of the money that pays the seller's cost these lines of the customer's ledger used (mod_subs.seller_money)."""
    import mod_subs
    with core.get_db().cursor() as cur:
        used = mod_subs.seller_money(cur, sid)[1]
    return round(sum(used.get(i, 0) for i in lines), 2)


def _perform(vid, p, sub, plan, reason):
    """Write the effects of voiding payment row p. The checks of _prepare() have passed."""
    pid, sid, by = p["id"], p["subscriber_id"], _who()
    for c in plan["claims"]:
        core.x("UPDATE trx_claims SET state = 'released' WHERE trx_norm = %s", (c["trx_norm"],))
        _line(vid, "trx_claims", 0, p["amount"], "TrxID %s released" % c["trx_norm"])
    if p.get("charge_id"):
        core.x("UPDATE sub_charges SET paid = 0, paid_at = NULL WHERE id = %s AND paid = 1", (p["charge_id"],))
        _line(vid, "sub_charges", p["charge_id"], p["amount"], "charge reopened")
    if plan["renewal"]:
        fb, gw = plan["fb"], plan["gateway"]
        extra = float(p["amount"] or 0) if (gw and gw[0] == "portal" and not plan["refund_outside"]) else 0.0
        plan_id = p["prev_plan_id"] or sub["plan_id"]
        with core.get_db().cursor() as cur:
            cur.execute("UPDATE subscribers SET expiry_date = %s, expiry_time = %s, status = %s, plan_id = %s, balance = balance + %s "
                        "WHERE id = %s AND balance + %s >= 0",
                        (p["prev_expiry"], p["prev_expiry_time"], p["prev_status"] or "active", plan_id, fb + extra, sid, fb + extra))
            if cur.rowcount != 1:
                raise VoidRefused("The customer's balance changed meanwhile: the money this void returns would take it below zero.")
            cur.execute("SELECT balance FROM subscribers WHERE id = %s", (sid,))
            now_bal = float(cur.fetchone()["balance"])
        _line(vid, "subscribers", sid, 0, "expiry, status and package restored")
        if fb:
            # (mod_subs.seller_money reads this note: what the renewal used of the counted money counts again)
            # the extra it had put in goes out as the same kind of money
            sms = fb < 0 and (p.get("held_at") or (gw and gw[0] == "sms" and gw[1].get("held_at")))      # the company's bKash money
            lid = core.insert("INSERT INTO sub_ledger (subscriber_id, amount, balance_after, note, created_by, seller_part, direct_part) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                              (sid, fb, round(now_bal - extra, 2), "Void of renewal #%d" % pid, by,
                               fb if sms or plan["deposit"] else None, fb if sms else None))
            _line(vid, "sub_ledger", lid, fb, "balance restored")
        if extra:
            lid = core.insert("INSERT INTO sub_ledger (subscriber_id, amount, balance_after, note, created_by, seller_part, direct_part) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                              (sid, extra, now_bal, ("Void of bKash renewal #%d: the money paid on bKash is now the balance" % pid)[:255], by, extra, extra))
            _line(vid, "sub_ledger", lid, extra, "bKash payment moved to the balance")
        if gw:
            _line(vid, "trx_claims", 0, p["amount"], "TrxID stays booked: the money was received on bKash")
            if plan["refund_outside"]:
                core.x("UPDATE payment_voids SET refund_due = %s WHERE id = %s", (float(p["amount"] or 0), vid))
                _line(vid, "payment_voids", vid, p["amount"], "refund due: the customer is repaid outside the panel")
            if plan["gw_credit"]:
                cr = plan["gw_credit"]
                with core.get_db().cursor() as cur:
                    cur.execute("UPDATE panel_admins SET balance = balance - %s WHERE id = %s AND balance - %s >= 0", (cr["amount"], cr["user_id"], cr["amount"]))
                    if cur.rowcount != 1:
                        raise VoidRefused("The seller has already used the %.2f credited for this bKash payment." % float(cr["amount"]))
                    cur.execute("SELECT balance FROM panel_admins WHERE id = %s", (cr["user_id"],))
                    after = float(cur.fetchone()["balance"])
                    cur.execute("INSERT INTO user_ledger (user_id, amount, balance_after, method, note, created_by, payment_id) "
                                "VALUES (%s, %s, %s, 'bkash', %s, %s, %s)",
                                (cr["user_id"], -float(cr["amount"]), after, ("Void of bKash renewal of %s" % sub["username"])[:255], by, pid))
                    ulid = cur.lastrowid
                _line(vid, "user_ledger", ulid, -float(cr["amount"]), "seller credit taken back")
            kind, grow = gw
            msg = ("Voided (%s)%s" % (reason, "; refund due %.2f outside the panel" % float(p["amount"] or 0) if plan["refund_outside"] else ""))[:255]
            if kind == "portal":
                core.x("UPDATE portal_payments SET status = 'voided', message = %s, held_at = IF(%s, NULL, held_at) WHERE id = %s",
                       (msg, 1 if plan["refund_outside"] else 0, grow["id"]))
                _line(vid, "portal_payments", grow["id"], p["amount"], "gateway payment marked void")
            else:                  # an SMS booking goes back under 'Needs a match': it can be booked for the right customer
                core.x("UPDATE sms_payments SET status = 'unmatched', subscriber_id = NULL, username = '', payment_id = NULL, held_at = NULL, seller_id = NULL, message = %s WHERE id = %s",
                       (msg, grow["id"]))
                _line(vid, "sms_payments", grow["id"], p["amount"], "SMS returned to 'Needs a match'")
        if p.get("payer_id") and p.get("cost") and p.get("cost_paid", 1):
            refund = float(p["cost"])
            with core.get_db().cursor() as cur:
                cur.execute("UPDATE panel_admins SET balance = balance + %s WHERE id = %s", (refund, p["payer_id"]))
                cur.execute("SELECT balance FROM panel_admins WHERE id = %s", (p["payer_id"],))
                after = cur.fetchone()["balance"]
                cur.execute("INSERT INTO user_ledger (user_id, amount, balance_after, method, note, created_by) VALUES (%s, %s, %s, 'activation', %s, %s)",
                            (p["payer_id"], refund, after, ("Void of renewal of %s" % sub["username"])[:255], by))
                ulid = cur.lastrowid
            _line(vid, "user_ledger", ulid, refund, "seller cost refunded")
        if plan["deposit"]:
            lid = _give_back(plan["deposit"]["user_id"], -float(plan["deposit"]["amount"]), "Void of renewal of %s: its extra cash" % sub["username"])
            _line(vid, "user_ledger", lid, -float(plan["deposit"]["amount"]), "extra cash returned to the seller")
        if core.x("UPDATE seller_dues SET voided_at = NOW() WHERE payment_id = %s AND voided_at IS NULL", (pid,)):
            _line(vid, "seller_dues", pid, 0, "the customer owes the seller nothing for it any more")
        for c in plan["credits"]:
            with core.get_db().cursor() as cur:
                cur.execute("UPDATE panel_admins SET balance = balance - %s WHERE id = %s", (c["amount"], c["user_id"]))
                cur.execute("SELECT balance FROM panel_admins WHERE id = %s", (c["user_id"],))
                after = float(cur.fetchone()["balance"])
                cur.execute("INSERT INTO user_ledger (user_id, amount, balance_after, method, note, created_by) VALUES (%s, %s, %s, 'profit', %s, %s)",
                            (c["user_id"], -float(c["amount"]), after, ("Void of renewal: profit of %s" % sub["username"])[:255], by))
                ulid = cur.lastrowid
                cur.execute("UPDATE payment_credits SET voided_at = NOW() WHERE id = %s", (c["id"],))
            _line(vid, "user_ledger", ulid, -float(c["amount"]), "upline profit taken back")
            _line(vid, "payment_credits", c["id"], c["amount"], "profit row marked void")
        pl = core.q("SELECT * FROM plans WHERE id = %s", (plan_id,), one=True)
        with core.get_db().cursor() as cur:
            radius.sync_subscriber(cur, sub["username"], pl, p["prev_status"] or "active", p["prev_expiry"], sub["static_ip"])
            if p["prev_expiry"] and p["prev_expiry"] < date.today():
                try:                  # back to expired: the live session drops to the expired policy / is refused
                    cur.execute("INSERT INTO coa_queue (username, reason, created_by) VALUES (%s, 'void', %s)", (sub["username"], by))
                except Exception as exc:
                    if db.is_lock_error(exc):        # a rolled-back transaction must not be carried on (audit E6)
                        raise
    core.x("UPDATE payments SET voided_at = NOW(), void_id = %s WHERE id = %s", (vid, pid))
    _line(vid, "payments", pid, p["amount"], "payment marked void")


def _new_void(source_table, source_id, kind, sid, reason, trx=None):
    try:
        return core.insert("INSERT INTO payment_voids (source_table, source_id, kind, customer_id, reason, voided_by, trx_released) "
                           "VALUES (%s, %s, %s, %s, %s, %s, %s)", (source_table, source_id, kind, sid, reason, _who(), trx))
    except Exception as exc:                                      # the UNIQUE KEY: another request voided it first
        if getattr(exc, "args", None) and exc.args and exc.args[0] == 1062:
            raise VoidRefused("This is already void.")
        raise


def _need_reason(reason):
    reason = (reason or "").strip()[:255]
    if len(reason) < 3:
        raise VoidRefused("Write why it is void (a few words).")
    return reason


def void_payment(pid, reason, max_age_hours=None, locked=False, refund_outside=False):
    """Void payment `pid`. Returns the payment_voids id. Raises VoidRefused (before any row is written). locked=True: the caller has
    already locked the customer inside a transaction with other writes (a bulk action), so the lock call, which ends the old snapshot
    with a rollback, is skipped."""
    reason = _need_reason(reason)
    first = core.q("SELECT subscriber_id FROM payments WHERE id = %s", (pid,), one=True)
    if not first:
        raise VoidRefused("This payment does not exist.")
    sid = first["subscriber_id"]
    if locked:
        sub = core.q("SELECT * FROM subscribers WHERE id = %s FOR UPDATE", (sid,), one=True) if sid else None
    else:
        sub = core.lock_customer(sid) if sid else None           # step 1: the customer (it also ends the old snapshot)
    p = core.q("SELECT * FROM payments WHERE id = %s FOR UPDATE", (pid,), one=True)
    if not p:
        raise VoidRefused("This payment does not exist.")
    plan = _prepare(p, sub, max_age_hours, refund_outside=refund_outside)        # steps 2: checks and the TrxID claim lock
    people = _people(p, plan)
    if people:
        core.lock_people(people)                                  # step 3: the people, all at once in id order (audit U-08)
    vid = _new_void("payments", pid, "renewal" if plan["renewal"] else "payment", sid, reason,
                    plan["claims"][0]["trx_norm"] if plan["claims"] else None)
    _perform(vid, p, sub, plan, reason)
    core.audit("payment_voided", p["username"], "payment #%d %.2f: %s" % (pid, float(p["amount"] or 0), reason), who=_who())
    return vid


def correct_payment(pid, reason, amount, effect):
    """U-10 (decision D-S6-3, rules of 2026-12-23): the ordinary correction of an OLD payment that void_payment refuses because its undo data or
    links were not kept ("Use an ordinary correction"). It does not delete or mark the payment, does not touch the customer's expiry, status,
    package, the seller's balance or the TrxID: it writes ONE record (payment_voids, kind 'correction', one per payment) and ONE money effect
    that the Administrator chose:
      * 'record'   : nothing moves in the panel; the record says the customer is owed `amount` outside the panel (refund_due);
      * 'customer' : `amount` is added to the customer's balance, with a ledger line.
    `amount` must be above 0 and not above the payment. A payment that can be voided exactly is refused: void it instead. Returns the
    payment_voids id. Raises VoidRefused (before any row is written). Runs in the caller's transaction and never commits."""
    reason = _need_reason(reason)
    if effect not in ("record", "customer"):
        raise VoidRefused("Choose what the correction does: record only, or add the money to the customer's balance.")
    try:
        amount = round(float(amount), 2)
    except (TypeError, ValueError):
        raise VoidRefused("Write the amount to correct as a number.")
    first = core.q("SELECT subscriber_id FROM payments WHERE id = %s", (pid,), one=True)
    if not first:
        raise VoidRefused("This payment does not exist.")
    sid = first["subscriber_id"]
    sub = core.lock_customer(sid) if sid else None
    p = core.q("SELECT * FROM payments WHERE id = %s FOR UPDATE", (pid,), one=True)
    if not p:
        raise VoidRefused("This payment does not exist.")
    if p.get("voided_at") or core.q("SELECT 1 AS x FROM payment_voids WHERE source_table = 'payments' AND source_id = %s", (pid,), one=True):
        raise VoidRefused("This payment already has a void or a correction.")
    if not 0 < amount <= round(float(p["amount"] or 0), 2):
        raise VoidRefused("The amount must be above 0 and not above the payment (%.2f)." % float(p["amount"] or 0))
    if effect == "customer" and not sub:
        raise VoidRefused("The customer of this payment no longer exists: use 'record only'.")
    try:
        _prepare(p, sub)
    except VoidRefused as e:
        if "ordinary correction" not in str(e):
            raise
    else:
        raise VoidRefused("This payment can be voided exactly: void it instead of correcting it.")
    vid = _new_void("payments", pid, "correction", sid, reason)
    by = _who()
    if effect == "customer":
        with core.get_db().cursor() as cur:
            cur.execute("UPDATE subscribers SET balance = balance + %s WHERE id = %s", (amount, sid))
            cur.execute("SELECT balance FROM subscribers WHERE id = %s", (sid,))
            now_bal = float(cur.fetchone()["balance"])
        lid = core.insert("INSERT INTO sub_ledger (subscriber_id, amount, balance_after, note, created_by) VALUES (%s, %s, %s, %s, %s)",
                          (sid, amount, now_bal, ("Correction of payment #%d: %s" % (pid, reason))[:255], by))
        _line(vid, "subscribers", sid, amount, "balance raised by the correction")
        _line(vid, "sub_ledger", lid, amount, "ledger line of the correction")
    else:
        core.x("UPDATE payment_voids SET refund_due = %s WHERE id = %s", (amount, vid))
        _line(vid, "payment_voids", vid, amount, "refund due: the customer is repaid outside the panel")
    _line(vid, "payments", pid, amount, "payment corrected (it stays as it is: not marked void, expiry and package untouched)")
    core.audit("payment_corrected", p["username"], "payment #%d: %.2f (%s): %s" % (pid, amount, effect, reason), who=by)
    return vid


def void_collection(cid, reason):
    """Void a posted collection receipt and undo what it did: the renewal, the charges it paid (reopened by id), the money it left in
    the balance, its bKash TrxID or POS slip (released). Returns the payment_voids id. Raises VoidRefused, possibly after some rows were
    written: the caller must roll back."""
    reason = _need_reason(reason)
    first = core.q("SELECT subscriber_id FROM collections WHERE id = %s", (cid,), one=True)
    if not first:
        raise VoidRefused("This receipt does not exist.")
    sid = first["subscriber_id"]
    sub = core.lock_customer(sid)                                # step 1: the customer
    c = core.q("SELECT * FROM collections WHERE id = %s FOR UPDATE", (cid,), one=True)
    if not c or c["status"] != "posted":
        raise VoidRefused("Already void.")
    exact = bool(c.get("links_exact"))
    tag = r"receipt %s([^0-9]|$)" % re.escape(c["receipt_no"])
    if exact:
        ledger = core.q("SELECT id, amount, seller_part, seller_id, direct_part FROM sub_ledger WHERE subscriber_id = %s AND collection_id = %s", (sid, cid))
        pays = core.q("SELECT * FROM payments WHERE subscriber_id = %s AND collection_id = %s AND voided_at IS NULL ORDER BY id", (sid, cid))
    else:                                                          # made before this release: by the unique receipt number
        ledger = core.q("SELECT id, amount, seller_part, seller_id, direct_part FROM sub_ledger WHERE subscriber_id = %s AND note REGEXP %s", (sid, tag))
        pays = core.q("SELECT * FROM payments WHERE subscriber_id = %s AND voided_at IS NULL AND (collection_id = %s OR (collection_id IS NULL AND note REGEXP %s)) ORDER BY id",
                      (sid, cid, tag))
    plans = []
    for p in pays:
        if p["days_added"] == 0 and not p.get("charge_id") and (p.get("note") or "").startswith("Extra fee:"):
            raise VoidRefused("A charge payment of this receipt is identified only by the charge's name (made before ids were kept). "
                              "Use an ordinary correction.")
        plans.append((p, _prepare(p, sub, in_collection=True)))
    claims = core.q("SELECT trx_norm FROM trx_claims WHERE source = 'collection' AND source_id = %s AND state = 'booked' FOR UPDATE", (cid,))
    people = []
    for p, plan in plans:
        people += _people(p, plan)
    paid_in = [r for r in ledger if r["seller_id"] and float(r["amount"]) > 0 and r["seller_part"] is not None]     # by the seller
    people += [r["seller_id"] for r in paid_in]
    if people:
        core.lock_people(people)
    trx = claims[0]["trx_norm"] if claims else None
    vid = _new_void("collections", cid, "collection", sid, reason, trx)
    for k in claims:
        core.x("UPDATE trx_claims SET state = 'released' WHERE trx_norm = %s", (k["trx_norm"],))
        _line(vid, "trx_claims", 0, c["amount"], "TrxID %s released" % k["trx_norm"])
    if c.get("trx_id"):                       # the row's own copy blocks the TrxID (UNIQUE KEY, old-code check): the void record keeps it
        core.x("UPDATE collections SET trx_id = NULL WHERE id = %s", (cid,))
        _line(vid, "collections", cid, 0, "TrxID %s taken off the receipt" % c["trx_id"])
        if not trx:
            core.x("UPDATE payment_voids SET trx_released = %s WHERE id = %s", (str(c["trx_id"])[:64], vid))
    freed = core.q("SELECT pos_key FROM pos_claims WHERE source_id = %s", (cid,))
    if freed:
        core.x("DELETE FROM pos_claims WHERE source_id = %s", (cid,))
        _line(vid, "pos_claims", cid, c["amount"], "POS slip released")
    net = round(sum(float(r["amount"] or 0) for r in ledger), 2)
    if net:
        with core.get_db().cursor() as cur:
            cur.execute("UPDATE subscribers SET balance = balance - %s WHERE id = %s AND balance - %s >= 0", (net, sid, net))
            if cur.rowcount != 1:
                raise VoidRefused("The %.2f it put into the customer's balance has already been spent." % net)
            cur.execute("SELECT balance FROM subscribers WHERE id = %s", (sid,))
            after = float(cur.fetchone()["balance"])
        direct = round(sum(float(r["direct_part"] or 0) for r in ledger), 2)         # bKash on the company's number (core.company_bkash)
        lid = core.insert("INSERT INTO sub_ledger (subscriber_id, amount, balance_after, note, created_by, collection_id, seller_part, direct_part) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                          (sid, -net, after, "Void receipt %s" % c["receipt_no"], _who(), cid,
                           round(_seller_used(sid, [r["id"] for r in ledger]) - sum(float(r["seller_part"]) for r in paid_in) - direct, 2), -direct or None))
        _line(vid, "sub_ledger", lid, -net, "balance of the receipt taken back")
    for r in paid_in:
        ulid = _give_back(r["seller_id"], float(r["amount"]), "Void of receipt %s: the balance of %s" % (c["receipt_no"], c["username"]))
        _line(vid, "user_ledger", ulid, r["amount"], "returned to the seller who paid it in")
    # the customer row as it is now (the balance changed above): the renewal's checks and effects use it
    sub_now = core.q("SELECT * FROM subscribers WHERE id = %s", (sid,), one=True)
    for p, plan in plans:
        _perform(vid, p, sub_now, plan, reason)
    core.x("UPDATE collections SET status = 'void', void_by = %s, void_reason = %s, void_at = NOW() WHERE id = %s AND status = 'posted'",
           (_who(), reason, cid))
    _line(vid, "collections", cid, c["amount"], "receipt marked void")
    core.audit("collection_void", c["username"], "%s %.2f: %s" % (c["receipt_no"], float(c["amount"]), reason), who=_who())
    return vid


def void_sms(smsid, reason, refund_outside=False):
    """Undo an SMS booking (Administrator): a renewal is voided through void_payment, a balance booking (E14) gives the customer's balance
    and the seller's credit back; either way the SMS goes back under 'Needs a match' and can be booked again. Returns the payment_voids id."""
    reason = _need_reason(reason)
    row = core.q("SELECT * FROM sms_payments WHERE id = %s", (smsid,), one=True)
    if not row:
        raise VoidRefused("This SMS payment does not exist.")
    if row["status"] == "renewed" and row.get("payment_id"):
        return void_payment(row["payment_id"], reason, refund_outside=refund_outside)
    if row["status"] != "balance" or not row.get("subscriber_id"):
        raise VoidRefused("Only a booked SMS payment can be voided (this one is %s)." % row["status"])
    sid = row["subscriber_id"]
    sub = core.lock_customer(sid)
    row = core.q("SELECT * FROM sms_payments WHERE id = %s FOR UPDATE", (smsid,), one=True)
    if not row or row["status"] != "balance":
        raise VoidRefused("This SMS payment is already void or changed.")
    trx = row["trx_id"]
    amount = float(row["amount"])
    like = "%" + trx.replace("%", "").replace("_", "") + "%"
    lines = core.q("SELECT id, amount, seller_part FROM sub_ledger WHERE subscriber_id = %s AND sms_id = %s AND reversed_at IS NULL", (sid, smsid))
    if not lines:                                       # an older booking: the unique TrxID in its note, and exactly one such line
        lines = core.q("SELECT id, amount, seller_part FROM sub_ledger WHERE subscriber_id = %s AND amount > 0 AND reversed_at IS NULL AND sms_id IS NULL "
                       "AND note LIKE %s AND note LIKE '%%(SMS)%%'", (sid, like))
    if len(lines) != 1 or abs(float(lines[0]["amount"]) - amount) > 0.005:
        raise VoidRefused("The balance line of this SMS booking cannot be found exactly (%d candidates). Use an ordinary correction." % len(lines))
    owner = core.q("SELECT id FROM panel_admins WHERE username = %s AND role IN (%s)" % ("%s", ",".join(["%s"] * len(core.SELLER_ROLES))),
                   [sub.get("created_by") or ""] + list(core.SELLER_ROLES), one=True)
    credit = core.q("SELECT id, user_id, amount FROM user_ledger WHERE sms_id = %s AND amount > 0 ORDER BY id LIMIT 1", (smsid,), one=True)
    held = lines[0]["seller_part"] is not None               # booked for the customer only: no seller was credited
    if not credit and owner and not held:
        cands = core.q("SELECT id, user_id, amount FROM user_ledger WHERE user_id = %s AND amount > 0 AND sms_id IS NULL AND payment_id IS NULL "
                       "AND method = 'bkash' AND note LIKE %s AND note LIKE '%%(SMS)%%'", (owner["id"], like))
        if len(cands) != 1:
            raise VoidRefused("The seller's credit for this SMS booking cannot be found exactly (%d candidates). Use an ordinary correction." % len(cands))
        credit = cands[0]
    if credit:
        core.lock_people([credit["user_id"]])
    by = _who()
    vid = _new_void("sub_ledger", lines[0]["id"], "sms_balance", sid, reason)
    with core.get_db().cursor() as cur:
        cur.execute("UPDATE subscribers SET balance = balance - %s WHERE id = %s AND balance - %s >= 0", (amount, sid, amount))
        if cur.rowcount != 1:
            raise VoidRefused("The %.2f this SMS put into the customer's balance has already been spent." % amount)
        cur.execute("SELECT balance FROM subscribers WHERE id = %s", (sid,))
        after = float(cur.fetchone()["balance"])
    lid = core.insert("INSERT INTO sub_ledger (subscriber_id, amount, balance_after, note, created_by, kind, sms_id, seller_part, direct_part) VALUES (%s, %s, %s, %s, %s, 'reversal', %s, %s, %s)",
                      (sid, -amount, after, ("Void of the SMS booking %s: %s" % (trx, reason))[:255], by, smsid, -amount if held else 0, -amount if held else 0))
    core.x("UPDATE sub_ledger SET reversed_at = NOW() WHERE id = %s", (lines[0]["id"],))
    _line(vid, "sub_ledger", lid, -amount, "balance of the SMS booking taken back")
    if credit:
        with core.get_db().cursor() as cur:
            cur.execute("UPDATE panel_admins SET balance = balance - %s WHERE id = %s AND balance - %s >= 0", (credit["amount"], credit["user_id"], credit["amount"]))
            if cur.rowcount != 1:
                raise VoidRefused("The seller has already used the %.2f credited for this SMS payment." % float(credit["amount"]))
            cur.execute("SELECT balance FROM panel_admins WHERE id = %s", (credit["user_id"],))
            sb = float(cur.fetchone()["balance"])
            cur.execute("INSERT INTO user_ledger (user_id, amount, balance_after, method, note, created_by, sms_id) VALUES (%s, %s, %s, 'bkash', %s, %s, %s)",
                        (credit["user_id"], -float(credit["amount"]), sb, ("Void of the SMS booking %s for %s" % (trx, sub["username"]))[:255], by, smsid))
            ulid = cur.lastrowid
        _line(vid, "user_ledger", ulid, -float(credit["amount"]), "seller credit taken back")
    if refund_outside:
        core.x("UPDATE payment_voids SET refund_due = %s WHERE id = %s", (amount, vid))
        _line(vid, "payment_voids", vid, amount, "refund due: the customer is repaid outside the panel")
    msg = ("Voided (%s)%s" % (reason, "; refund due %.2f outside the panel" % amount if refund_outside else ""))[:255]
    core.x("UPDATE sms_payments SET status = 'unmatched', subscriber_id = NULL, username = '', payment_id = NULL, held_at = NULL, seller_id = NULL, message = %s WHERE id = %s", (msg, smsid))
    _line(vid, "sms_payments", smsid, amount, "SMS returned to 'Needs a match'")
    core.audit("sms_voided", sub["username"], "SMS-%d %s %.2f: %s" % (smsid, trx, amount, reason), who=by)
    return vid


def void_topup(lid, reason, allow_negative=False):
    """Cancel a bKash recharge of a seller (the ledger line `lid`, amount > 0) as a whole (Administrator): the seller's balance gets a
    correction line for what is left of it (the Cashflow page already nets corrections), the top-up row is marked void, and a hand-typed
    TrxID is released (a gateway top-up's stays booked: the money really arrived). Returns the payment_voids id."""
    reason = _need_reason(reason)
    first = core.q("SELECT user_id FROM user_ledger WHERE id = %s", (lid,), one=True)
    if not first:
        raise VoidRefused("This recharge does not exist.")
    core.get_db().rollback()
    core.claim_op()
    acct = core.q("SELECT id, username, balance FROM panel_admins WHERE id = %s FOR UPDATE", (first["user_id"],), one=True)
    top = core.q("SELECT * FROM user_ledger WHERE id = %s FOR UPDATE", (lid,), one=True)
    if not top or float(top["amount"]) <= 0 or top["method"] in ("activation", "correction", "transfer", "profit"):
        raise VoidRefused("This is not a recharge that can be cancelled.")
    adj = float(core.q("SELECT COALESCE(SUM(amount), 0) AS a FROM user_ledger WHERE method = 'correction' AND ref_id = %s", (lid,), one=True)["a"] or 0)
    net = round(float(top["amount"]) + adj, 2)
    if net <= 0:
        raise VoidRefused("This recharge is already cancelled.")
    row = core.q("SELECT * FROM topups WHERE ledger_id = %s AND status = 'completed' FOR UPDATE", (lid,), one=True)
    if not row and top["method"] == "bkash":              # an older recharge: the unique TrxID is in the ledger note, and exactly one top-up matches
        cands = [t for t in core.q("SELECT * FROM topups WHERE user_id = %s AND status = 'completed' AND ledger_id IS NULL AND amount = %s", (top["user_id"], top["amount"]))
                 if t.get("trx_id") and t["trx_id"] in (top["note"] or "")]
        if len(cands) == 1:
            row = cands[0]
    bal = round(float(acct["balance"] or 0), 2)
    if round(bal - net, 2) < 0 and not allow_negative:
        raise VoidRefused("%s has only %.2f left (the rest is spent), so taking back %.2f leaves %.2f. Tick \"Allow the balance to go below zero\" to do it anyway." % (
            acct["username"], bal, net, round(bal - net, 2)))
    by = _who()
    manual = bool(row and row.get("payment_id") == "manual")
    trx = (row.get("trx_id") if row else None)
    claim = core.q("SELECT trx_norm FROM trx_claims WHERE source = 'topup' AND source_id = %s AND state = 'booked' FOR UPDATE", (row["id"],), one=True) if row else None
    vid = _new_void("user_ledger", lid, "topup", None, reason, (claim["trx_norm"] if (claim and manual) else None))
    new = round(bal - net, 2)
    core.x("UPDATE panel_admins SET balance = %s WHERE id = %s", (new, acct["id"]))
    cid = core.insert("INSERT INTO user_ledger (user_id, amount, balance_after, method, note, created_by, ref_id) VALUES (%s, %s, %s, 'correction', %s, %s, %s)",
                      (acct["id"], -net, new, ("Void of TOP%d: %.2f -> 0.00. %s" % (lid, net, reason))[:255], by, lid))
    _line(vid, "user_ledger", cid, -net, "recharge cancelled by a correction line")
    if row:
        core.x("UPDATE topups SET status = 'voided', message = %s WHERE id = %s", (("Voided (%s)" % reason)[:255], row["id"]))
        _line(vid, "topups", row["id"], net, "top-up marked void")
        if manual and claim:
            core.x("UPDATE trx_claims SET state = 'released' WHERE trx_norm = %s", (claim["trx_norm"],))
            core.x("UPDATE topups SET trx_id = NULL WHERE id = %s", (row["id"],))
            _line(vid, "trx_claims", 0, net, "TrxID %s released" % claim["trx_norm"])
            core.x("UPDATE payment_voids SET trx_released = %s WHERE id = %s", (claim["trx_norm"], vid))
        elif trx:
            _line(vid, "trx_claims", 0, net, "TrxID stays booked: the money arrived on bKash")
    core.audit("topup_voided", acct["username"], "TOP%d %.2f, balance %.2f -> %.2f: %s" % (lid, net, bal, new, reason), who=by)
    return vid
