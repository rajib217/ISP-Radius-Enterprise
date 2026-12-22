"""S6 part 2: the void function (docs/S6_VOID_MODEL_PLAN.md).

void_payment(pid, reason) undoes one payment completely and keeps every row: the payment is MARKED (payments.voided_at, void_id),
a payment_voids record and its void_lines name everything the void wrote, and nothing is deleted. It runs inside the caller's
transaction (it never commits; the caller commits or rolls back) in the panel's lock order: the customer row first, then the TrxID
claim, then the people (seller, upline), then ledgers. Anything that makes the undo unsafe raises VoidRefused before a row is written
(the caller rolls back); the rules are those of Revert Last Invoice, without its 48-hour limit (decision D-S6-4):

  * only the customer's last renewal that is not void, and only while the expiry is still the one it set;
  * a renewal made before the revert data existed (prev_status NULL) is refused: no guessing from notes (decision D-S6-3);
  * what the void gives back to the customer's balance must not have been spent;
  * payments made by a collection receipt, or through bKash online / SMS, are refused here: they are voided with their receipt or
    their gateway row (S6 parts 3 and 4).

Effects of a renewal: expiry, status, package and RADIUS back; the money it took from the balance back, with a ledger line; the
seller's cost refunded and the upline profit taken back, each with a ledger line; the profit rows marked (not deleted); a paid
charge it was linked to reopened by id; the bKash TrxID of a hand entry released (decision D-S6-1). Needs a Flask request context
with g.me set (the person who voids is recorded)."""
from datetime import date

from flask import g

import core
import db
import radius


class VoidRefused(Exception):
    """The void is not allowed or not safe. Nothing was written by the function."""


def _line(void_id, table, row_id, amount, effect):
    core.x("INSERT INTO void_lines (void_id, table_name, row_id, amount, effect) VALUES (%s, %s, %s, %s, %s)",
           (void_id, table, int(row_id or 0), round(float(amount or 0), 2), effect[:64]))


def void_payment(pid, reason):
    """Void payment `pid`. Returns the payment_voids id. Raises VoidRefused."""
    reason = (reason or "").strip()[:255]
    if len(reason) < 3:
        raise VoidRefused("Write why the payment is void (a few words).")
    by = (g.me or {}).get("username") or "?"
    first = core.q("SELECT subscriber_id FROM payments WHERE id = %s", (pid,), one=True)
    if not first:
        raise VoidRefused("This payment does not exist.")
    sid = first["subscriber_id"]
    sub = core.lock_customer(sid) if sid else None               # step 1: the customer (it also ends the old snapshot)
    p = core.q("SELECT * FROM payments WHERE id = %s FOR UPDATE", (pid,), one=True)
    if not p:
        raise VoidRefused("This payment does not exist.")
    if p.get("voided_at") or core.q("SELECT 1 AS x FROM payment_voids WHERE source_table = 'payments' AND source_id = %s", (pid,), one=True):
        raise VoidRefused("This payment is already void.")
    note = p.get("note") or ""
    if p.get("collection_id") or "receipt CR-" in note:
        raise VoidRefused("This payment belongs to a collection receipt: void the receipt (Collections) instead.")
    if (core.q("SELECT 1 AS x FROM portal_payments WHERE payment_ref = %s LIMIT 1", (pid,), one=True)
            or core.q("SELECT 1 AS x FROM sms_payments WHERE payment_id = %s LIMIT 1", (pid,), one=True)):
        raise VoidRefused("This payment was made through bKash online or an SMS booking: its void comes with the gateway void, "
                          "which is not available yet.")
    renewal = int(p["days_added"] or 0) > 0
    fb = 0.0
    if renewal:
        if p.get("prev_status") is None:
            raise VoidRefused("This renewal was made before the undo data was kept, so it cannot be voided exactly. Use an ordinary correction.")
        if not sub:
            raise VoidRefused("The customer of this renewal no longer exists.")
        last = core.q("SELECT id FROM payments WHERE subscriber_id = %s AND days_added > 0 AND voided_at IS NULL ORDER BY id DESC LIMIT 1",
                      (sid,), one=True)
        if not last or last["id"] != pid:
            raise VoidRefused("This is not the customer's last renewal: void the later one first.")
        if sub.get("expiry_date") != p["period_to"]:
            raise VoidRefused("The customer's expiry was changed after this renewal.")
        fb = float(p["from_balance"] or 0)
        if round(float(sub["balance"] or 0) + fb, 2) < 0:
            raise VoidRefused("The money this renewal added to the customer's balance (%.2f) has already been spent." % -fb)
    # step 2: the TrxID claim of a hand entry (S5b): released with the void (D-S6-1), before any seller row is touched
    claims = core.q("SELECT trx_norm FROM trx_claims WHERE source = 'payment' AND source_id = %s AND state = 'booked' FOR UPDATE", (pid,))
    credits = core.q("SELECT id, user_id, amount FROM payment_credits WHERE payment_id = %s AND voided_at IS NULL", (pid,)) if renewal else []
    people = ([p["payer_id"]] if (renewal and p.get("payer_id")) else []) + [c["user_id"] for c in credits]
    if people:
        core.lock_people(people)                                  # step 3: the people, all at once in id order (audit U-08)
    # ---- every check has passed: write ----
    try:
        vid = core.insert("INSERT INTO payment_voids (source_table, source_id, kind, customer_id, reason, voided_by, trx_released) "
                          "VALUES ('payments', %s, %s, %s, %s, %s, %s)",
                          (pid, "renewal" if renewal else "payment", sid, reason, by[:64], claims[0]["trx_norm"] if claims else None))
    except Exception as exc:                                      # the UNIQUE KEY: another request voided it first
        if getattr(exc, "args", None) and exc.args and exc.args[0] == 1062:
            raise VoidRefused("This payment is already void.")
        raise
    for c in claims:
        core.x("UPDATE trx_claims SET state = 'released' WHERE trx_norm = %s", (c["trx_norm"],))
        _line(vid, "trx_claims", 0, p["amount"], "TrxID %s released" % c["trx_norm"])
    if p.get("charge_id"):
        core.x("UPDATE sub_charges SET paid = 0, paid_at = NULL WHERE id = %s AND paid = 1", (p["charge_id"],))
        _line(vid, "sub_charges", p["charge_id"], p["amount"], "charge reopened")
    if renewal:
        new_bal = round(float(sub["balance"] or 0) + fb, 2)
        plan_id = p["prev_plan_id"] or sub["plan_id"]
        core.x("UPDATE subscribers SET expiry_date = %s, expiry_time = %s, status = %s, plan_id = %s, balance = %s WHERE id = %s",
               (p["prev_expiry"], p["prev_expiry_time"], p["prev_status"] or "active", plan_id, new_bal, sid))
        _line(vid, "subscribers", sid, 0, "expiry, status and package restored")
        if fb:
            lid = core.insert("INSERT INTO sub_ledger (subscriber_id, amount, balance_after, note, created_by) VALUES (%s, %s, %s, %s, %s)",
                              (sid, fb, new_bal, "Void of renewal #%d" % pid, by[:64]))
            _line(vid, "sub_ledger", lid, fb, "balance restored")
        if p.get("payer_id") and p.get("cost") and p.get("cost_paid", 1):
            refund = float(p["cost"])
            with core.get_db().cursor() as cur:
                cur.execute("UPDATE panel_admins SET balance = balance + %s WHERE id = %s", (refund, p["payer_id"]))
                cur.execute("SELECT balance FROM panel_admins WHERE id = %s", (p["payer_id"],))
                after = cur.fetchone()["balance"]
                cur.execute("INSERT INTO user_ledger (user_id, amount, balance_after, method, note, created_by) VALUES (%s, %s, %s, 'activation', %s, %s)",
                            (p["payer_id"], refund, after, ("Void of renewal of %s" % sub["username"])[:255], by[:64]))
                ulid = cur.lastrowid
            _line(vid, "user_ledger", ulid, refund, "seller cost refunded")
        for c in credits:
            with core.get_db().cursor() as cur:
                cur.execute("UPDATE panel_admins SET balance = balance - %s WHERE id = %s", (c["amount"], c["user_id"]))
                cur.execute("SELECT balance FROM panel_admins WHERE id = %s", (c["user_id"],))
                after = float(cur.fetchone()["balance"])
                cur.execute("INSERT INTO user_ledger (user_id, amount, balance_after, method, note, created_by) VALUES (%s, %s, %s, 'profit', %s, %s)",
                            (c["user_id"], -float(c["amount"]), after, ("Void of renewal: profit of %s" % sub["username"])[:255], by[:64]))
                ulid = cur.lastrowid
                cur.execute("UPDATE payment_credits SET voided_at = NOW() WHERE id = %s", (c["id"],))
            _line(vid, "user_ledger", ulid, -float(c["amount"]), "upline profit taken back")
            _line(vid, "payment_credits", c["id"], c["amount"], "profit row marked void")
        plan = core.q("SELECT * FROM plans WHERE id = %s", (plan_id,), one=True)
        with core.get_db().cursor() as cur:
            radius.sync_subscriber(cur, sub["username"], plan, p["prev_status"] or "active", p["prev_expiry"], sub["static_ip"])
            if p["prev_expiry"] and p["prev_expiry"] < date.today():
                try:                  # back to expired: the live session drops to the expired policy / is refused
                    cur.execute("INSERT INTO coa_queue (username, reason, created_by) VALUES (%s, 'void', %s)", (sub["username"], by[:64]))
                except Exception as exc:
                    if db.is_lock_error(exc):        # a rolled-back transaction must not be carried on (audit E6)
                        raise
    core.x("UPDATE payments SET voided_at = NOW(), void_id = %s WHERE id = %s", (vid, pid))
    _line(vid, "payments", pid, p["amount"], "payment marked void")
    core.audit("payment_voided", p["username"], "payment #%d %.2f: %s" % (pid, float(p["amount"] or 0), reason), who=by[:64])
    return vid
