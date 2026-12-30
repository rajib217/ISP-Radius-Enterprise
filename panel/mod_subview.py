"""Subscriber profile page: extra data for the tabs, balance, migration, service switches, photo, password."""
import tracelog
import os
import re
from datetime import date, datetime, timedelta

from flask import abort, flash, g, jsonify, redirect, request, send_file, url_for

import core
import radius
from core import audit, commit, get_db, insert, q, route, x

PHOTO_TYPES = {b"\x89PNG\r\n\x1a\n": ("png", "image/png"), b"\xff\xd8\xff": ("jpg", "image/jpeg")}
GB = 1024 ** 3


def _photo_path(sid):
    d = os.path.join(core.DATA_DIR, "photos")
    if os.path.isdir(d):
        for n in os.listdir(d):
            if n.startswith("%d." % sid):
                return os.path.join(d, n)
    return None


def _sub(sid):
    sub = q("SELECT * FROM subscribers WHERE id = %s", (sid,), one=True) or abort(404)
    names = core.my_downline()
    if names is not None and sub["created_by"] not in names:
        abort(403)
    return sub


def _plan(plan_id):
    return q("SELECT * FROM plans WHERE id = %s", (plan_id,), one=True) if plan_id else None


def _resync(sub, **over):
    """Rewrite the RADIUS rows from the current subscriber row (after changing a flag)."""
    row = q("SELECT * FROM subscribers WHERE id = %s", (sub["id"],), one=True)
    row.update(over)
    with get_db().cursor() as cur:
        radius.sync_subscriber(cur, row["username"], _plan(row["plan_id"]), row["status"], row["expiry_date"],
                               row["static_ip"])


PAY_METHODS = (("cash", "Cash"), ("bkash", "bKash"), ("nagad", "Nagad"), ("rocket", "Rocket"), ("bank", "Bank"))


def _back(sid, tab=""):
    return redirect(url_for("subscriber_view", sid=sid) + (("#" + tab) if tab else ""))


# ===================================================================== page data
def context(sub, sessions):
    sid, user = sub["id"], sub["username"]
    out = {}
    import mod_subs
    end = mod_subs.end_moment(sub, _plan(sub["plan_id"]))
    runs = bool(end and end > datetime.now())        # the Migration window: the present end, or empty for an ended account
    out["mig"] = {"date": end.strftime("%Y-%m-%d") if runs else "", "time": end.strftime("%H:%M") if runs else "",
                  "min": end.strftime("%Y-%m-%d") if runs else (date.today() + timedelta(days=1)).isoformat(), "start": None, "used": None}
    last = q("SELECT period_to, days_added FROM payments_live WHERE subscriber_id = %s AND days_added > 0 ORDER BY id DESC LIMIT 1", (sid,), one=True)
    if runs and last and last["period_to"] == sub["expiry_date"]:        # else the date was typed by hand: when it began is not known
        start = last["period_to"] - timedelta(days=int(last["days_added"]))
        if start <= date.today():
            out["mig"].update(start=start, used=(date.today() - start).days)
    out["photo"] = url_for("subscriber_photo", sid=sid, v=int(os.path.getmtime(_photo_path(sid)))) if _photo_path(sid) else ""
    out["due_charges"] = float(q("SELECT COALESCE(SUM(amount), 0) AS t FROM sub_charges WHERE subscriber_id = %s AND paid = 0",
                                 (sid,), one=True)["t"] or 0)
    # an expired package is owed too: its price less what is already in the balance (as Accounting > Dues counts it)
    out["due_package"] = 0.0
    if sub.get("status") != "suspended" and sub.get("expiry_date") and sub["expiry_date"] < date.today() and sub.get("plan_id"):
        out["due_package"] = round(max(float(sub.get("price") or 0) - float(sub.get("balance") or 0), 0), 2)
    out["due"] = round(out["due_charges"] + out["due_package"], 2)
    out["open_tickets"] = q("SELECT COUNT(*) AS c FROM tickets WHERE subscriber_id = %s AND status IN ('open', 'pending')",
                            (sid,), one=True)["c"]
    import mod_baki
    out["baki"] = mod_baki.owed(sid)
    out["quota_gb"] = sub.get("quota_total_gb")
    last = q("SELECT * FROM radacct WHERE username = %s ORDER BY radacctid DESC LIMIT 1", (user,), one=True)
    out["last"] = last
    nas_ip = (sessions[0]["nasipaddress"] if sessions else (last or {}).get("nasipaddress"))
    nas = q("SELECT shortname, nasname FROM nas WHERE nasname = %s LIMIT 1", (nas_ip,), one=True) if nas_ip else None
    out["nas_name"] = (nas["shortname"] if nas and nas.get("shortname") else nas_ip) or ""
    mac = (sessions[0]["callingstationid"] if sessions else (last or {}).get("callingstationid")) or ""
    out["mac_now"] = mac
    import mod_nas
    out["mac_vendor"] = mod_nas.vendor_of(mac)          # TP-Link, Tenda, ... from the MAC Vendor list
    out["groups"] = [r["groupname"] for r in q("SELECT groupname FROM radusergroup WHERE username = %s ORDER BY priority",
                                                (user,))]
    out["last_activation"] = q("SELECT paid_at FROM payments_live WHERE subscriber_id = %s AND days_added > 0 "
                               "ORDER BY id DESC LIMIT 1", (sid,), one=True)
    import mod_extras
    out["revert"] = mod_extras.revertable(sid) if core.can_fn("sub.revert") else None
    # what this customer actually pays for the package (their reseller's price and profit, plus taxes / fees)
    out["cust_price"] = None
    plan = _plan(sub["plan_id"]) if sub.get("plan_id") else None
    out["plan_auto_renew"] = bool(plan and plan.get("auto_renew"))   # the package renews everyone on it
    if plan:
        import mod_subs
        try:
            out["cust_price"] = mod_subs.customer_price(sub, plan)
        except Exception as _exc:
            tracelog.swallowed("mod_subview.context", _exc)
            out["cust_price"] = None
    out["isp_name"] = core.cfg()["isp_name"]
    out["interim_min"] = round(int(core.cfg()["interim_interval"] or 0) / 60, 2)
    return out


def tabs(sub, sessions):
    sid, user = sub["id"], sub["username"]
    t = {}
    t["payments"] = q("SELECT * FROM payments_live WHERE subscriber_id = %s ORDER BY id DESC LIMIT 300", (sid,))
    t["charges"] = q("SELECT * FROM sub_charges WHERE subscriber_id = %s ORDER BY id DESC LIMIT 300", (sid,))
    try:
        t["notifs"] = q("SELECT kind, title, body, created_by, created_at, read_at FROM sub_notifications "
                        "WHERE subscriber_id = %s ORDER BY id DESC LIMIT 50", (sid,))
    except Exception as _exc:
        tracelog.swallowed("mod_subview.tabs", _exc)
        t["notifs"] = []
    t["messages"] = q("SELECT channel, to_addr, subject, body, status, error, created_at, sent_at FROM outbox "
                      "WHERE subscriber_id = %s ORDER BY id DESC LIMIT 50", (sid,))
    import msglib
    for m in t["messages"]:             # one-time codes and login links are never shown back in the panel
        m["body"] = msglib.mask_secrets(m["body"])
    try:
        t["online_pay"] = q("SELECT id, amount, fee, days, status, payment_id, trx_id, message, created_at FROM portal_payments "
                            "WHERE subscriber_id = %s ORDER BY id DESC LIMIT 100", (sid,))
    except Exception as _exc:
        tracelog.swallowed("mod_subview.tabs", _exc)
        t["online_pay"] = []
    attrs = []
    for table in ("radcheck", "radreply"):
        for r in q("SELECT attribute, op, value FROM %s WHERE username = %%s ORDER BY id" % table, (user,)):
            val = "••••••••" if r["attribute"].lower().endswith("password") else r["value"]
            attrs.append({"table": "Check" if table == "radcheck" else "Reply", "attribute": r["attribute"],
                          "op": r["op"], "value": val})
    t["attrs"] = attrs
    t["macs"] = q("SELECT callingstationid AS mac, COUNT(*) AS n, MAX(acctstarttime) AS last FROM radacct "
                  "WHERE username = %s AND callingstationid <> '' GROUP BY callingstationid ORDER BY last DESC LIMIT 20",
                  (user,))
    t["logins"] = q("SELECT reply, authdate, reason, nas_ip, mac FROM radpostauth WHERE username = %s ORDER BY id DESC LIMIT 50", (user,))
    t["sessions"] = q("SELECT acctstarttime, acctstoptime, acctsessiontime, acctinputoctets, acctoutputoctets, "
                      "framedipaddress, callingstationid, acctterminatecause FROM radacct WHERE username = %s "
                      "ORDER BY radacctid DESC LIMIT 50", (user,))
    t["coa"] = q("SELECT c.nas_ip, c.ok, c.message, c.created_by, c.created_at, n.shortname AS nas_name FROM coa_log c "
                 "LEFT JOIN nas n ON n.nasname = c.nas_ip WHERE c.username = %s ORDER BY c.id DESC LIMIT 50", (user,))
    if core.my_downline() is not None:   # resellers see the router's name, never the office network's addresses
        for c in t["coa"]:
            if c["nas_ip"]:
                c["message"] = (c["message"] or "").replace(c["nas_ip"], c["nas_name"] or "the router")
    t["activity"] = q("SELECT admin, action, detail, created_at FROM audit_log WHERE target = %s ORDER BY id DESC LIMIT 50",
                      (user,))
    t["tickets"] = q("SELECT id, subject, status, priority, updated_at FROM tickets WHERE subscriber_id = %s "
                     "ORDER BY id DESC LIMIT 30", (sid,))
    t["months"] = q("SELECT DATE_FORMAT(acctstarttime, '%%Y-%%m') AS m, COALESCE(SUM(acctoutputoctets), 0) AS down, "
                    "COALESCE(SUM(acctinputoctets), 0) AS up, COUNT(*) AS sessions, COALESCE(SUM(acctsessiontime), 0) AS secs "
                    "FROM radacct WHERE username = %s AND acctstarttime >= %s GROUP BY m ORDER BY m DESC",
                    (user, (date.today().replace(day=1) - timedelta(days=150)).replace(day=1)))
    t["fees"] = q("SELECT f.name, f.kind, f.mode, f.value FROM fees f JOIN plan_fees pf ON pf.fee_id = f.id "
                  "WHERE f.active = 1 AND pf.plan_id = %s ORDER BY f.name", (sub["plan_id"],)) if sub["plan_id"] else []
    balance_rows = q("SELECT id, amount, balance_after, note, created_by, created_at, kind, reversed_at FROM sub_ledger WHERE subscriber_id = %s "
                     "ORDER BY id DESC LIMIT 300", (sid,))
    t["invoices"] = invoices(t["payments"], t["charges"])
    t["ledger"] = ledger(sub, t["payments"], t["charges"], balance_rows)
    return t


# ===================================================================== invoices and the customer's ledger
# balance lines that are only the other half of a package payment (already shown as that invoice's payment)
_PACKAGE_BALANCE = ("Activation +", "Mass activation +", "Auto renew +", "Renewal +",
                    "Extra from activation payment", "Rest of activation from balance")
_RECEIVED = re.compile(r"Received ([0-9]+(?:\.[0-9]+)?)")


def _f(v):
    return round(float(v or 0), 2)


def bought(p):
    """'Package +30 days', or 'Package change (20 days left)' when only the package was changed (mod_subs.plan_switch)."""
    n = p.get("swap_days") or p["days_added"]
    return ("Package change (%d day%s left)" if p.get("swap_days") else "Package +%d day%s") % (n, "" if n == 1 else "s")


def invoices(payments, charges):
    """Every bill of the customer, newest first: each package activation / renewal (a payment row with days) and each
    extra service charge."""
    out = []
    for p in payments:
        if not (p["days_added"] or p.get("swap_days")):
            continue
        paid_by = "customer balance" if p["method"] == "balance" else p["method"]
        out.append({"no": "INV-%d" % p["id"], "at": p["paid_at"], "kind": "package",
                    "text": bought(p)
                            + (" (until %s)" % p["period_to"].strftime("%d %b %Y") if p["period_to"] else ""),
                    "amount": _f(p["amount"]), "paid": True, "via": paid_by, "note": p["note"] or "",
                    "receipt": p["id"], "charge": None, "by": p["received_by"]})
    for c in charges:
        out.append({"no": "CHG-%d" % c["id"], "at": c["created_at"], "kind": "charge", "text": c["name"],
                    "amount": _f(c["amount"]), "paid": bool(c["paid"]), "via": "", "note": c["note"] or "",
                    "receipt": None, "charge": c["id"], "by": c["created_by"]})
    return sorted(out, key=lambda e: e["at"], reverse=True)


def ledger(sub, payments, charges, balance_rows):
    """The customer's account, newest first, with Debit (bills, money taken off) and Credit (money in) and the
    running balance. The balance is what the customer has in hand: their stored balance minus unpaid extra charges
    (negative = they owe). It is worked out backwards from today's figure, so the newest line always matches it.

      package invoice  debit  = the price;  its payment credit = the money received (none when paid from the balance)
      extra charge     debit  = the charge; paying it later is a credit (a payment without days)
      balance top-up / deduct (Add Balance, Mass Payment, ...)  credit / debit
    Balance lines written as the other half of a package payment are not repeated."""
    rows = []
    for p in payments:
        amt = _f(p["amount"])
        if p["days_added"] or p.get("swap_days"):
            rows.append({"at": p["paid_at"], "seq": 1, "kind": "Invoice", "no": "INV-%d" % p["id"],
                         "text": "%s%s%s" % (bought(p),
                                                          " until %s" % p["period_to"].strftime("%d %b %Y") if p["period_to"] else "",
                                                          ", paid from the balance" if p["method"] == "balance" else ""),
                         "debit": amt, "credit": 0.0, "by": p["received_by"]})
            if p["method"] != "balance":
                m = _RECEIVED.search(p["note"] or "")
                got = _f(m.group(1)) if m else amt
                rows.append({"at": p["paid_at"], "seq": 2, "kind": "Payment", "no": "INV-%d" % p["id"],
                             "text": "Received by %s%s" % (p["method"], (" · " + p["note"]) if p["note"] else ""),
                             "debit": 0.0, "credit": got, "by": p["received_by"]})
        else:
            rows.append({"at": p["paid_at"], "seq": 2, "kind": "Payment", "no": "PAY-%d" % p["id"],
                         "text": "Received by %s%s" % (p["method"], (" · " + p["note"]) if p["note"] else ""),
                         "debit": 0.0, "credit": amt, "by": p["received_by"]})
    for c in charges:
        rows.append({"at": c["created_at"], "seq": 0, "kind": "Invoice", "no": "CHG-%d" % c["id"],
                     "text": c["name"] + ("" if c["paid"] else " (unpaid)"), "debit": _f(c["amount"]), "credit": 0.0,
                     "by": c["created_by"]})
    for b in balance_rows:
        note = b["note"] or ""
        if note.startswith(_PACKAGE_BALANCE):
            continue
        amt = _f(b["amount"])
        rows.append({"at": b["created_at"], "seq": 3, "kind": "Balance top-up" if amt >= 0 else "Balance deduct",
                     "no": "", "text": note or ("Balance added" if amt >= 0 else "Balance taken off"),
                     "debit": -amt if amt < 0 else 0.0, "credit": amt if amt > 0 else 0.0, "by": b["created_by"],
                     # a top-up made by hand, not undone yet: the administrator may reverse it (subscriber_ledger_reverse)
                     "lid": b["id"] if b.get("kind") == "topup" and amt > 0 and not b.get("reversed_at") else None,
                     "reversed": bool(b.get("reversed_at"))})
    rows.sort(key=lambda e: (e["at"], e["seq"]), reverse=True)
    due = sum(_f(c["amount"]) for c in charges if not c["paid"])
    running = round(_f(sub["balance"]) - due, 2)
    for r in rows:
        r["balance"] = running
        running = round(running - r["credit"] + r["debit"], 2)
    return rows[:200]


# ===================================================================== actions
@route("/subscribers/<int:sid>/transfer", module="subscribers", methods=["POST"])
@core.money_retry
def subscriber_transfer(sid):
    """Move this one customer to another reseller or the office: the same rules as Subscribers > tick > Transfer to... (the Transfer
    Subscribers permission, only the signed-in person's own customers, only to people they may give customers to, the new owner's customer
    limit, open tickets follow). The customer row is locked first, so a payment being booked finishes before the owner changes."""
    import mod_extras
    if not core.can("subscribers", "edit") or not core.can_fn("usr.transfer"):
        abort(403)
    _sub(sid)
    core.lock_customer(sid)
    sub = _sub(sid)
    to_user = request.form.get("to_user", "")
    ask = mod_extras.transfer_question([sub], to_user)          # profit would move with the customer: shown first
    if ask:
        get_db().rollback()
        return ask
    moved, why = mod_extras.transfer([sub], to_user)
    if why:
        get_db().rollback()
        flash(why, "error")
        return _back(sid)
    commit()
    flash("%s now belongs to %s." % (sub["username"], to_user), "success")
    return _back(sid)


@route("/subscribers/<int:sid>/migrate", module="subscribers", methods=["POST"])
@core.money_retry
def subscriber_migrate(sid):
    """Change the package. A package that still runs costs the difference for the days left (mod_subs.change_package)."""
    import mod_subs
    _sub(sid)
    if not core.can_fn("svc.packages"):
        flash("You are not allowed to change packages (Service Settings > Packages).", "error")
        return _back(sid)
    pid = request.form.get("plan_id", "")
    plan = _plan(int(pid)) if pid.isdigit() else None
    if not plan:
        flash("Choose a package.", "error")
        return _back(sid)
    allowed = core.allowed_plan_ids()
    if allowed is not None and plan["id"] not in allowed:
        abort(403)
    core.lock_customer(sid) or abort(404)
    sub = _sub(sid)                    # as it is now, and still theirs
    if plan["id"] == sub["plan_id"]:   # also a form that was sent twice: nothing is charged again
        get_db().rollback()
        flash("%s already has %s. Nothing was changed." % (sub["username"], plan["label"] or plan["name"]), "warn")
        return _back(sid)
    terms = mod_subs.migration_terms(sub, plan, request.form.get("expiry"), request.form.get("expiry_time"))
    if terms.get("error"):
        get_db().rollback()
        flash(terms["error"] + " Nothing was changed.", "error")
        return _back(sid)
    if (terms["extra"] or terms["at"]) and not core.can_fn("sub.custom_expiry"):
        get_db().rollback()
        flash("You do not have permission to set a custom expiry date. Nothing was changed.", "error")
        return _back(sid)
    left, extra, price = terms["left"], terms["extra"], terms["price"]
    seen = request.form.get("seen_price", "")
    if seen and seen != "%.2f" % price:            # what the window showed is not what would be charged now
        get_db().rollback()
        flash("The price changed while this window was open: it is now %.2f. Nothing was changed: open Migration again." % price, "error")
        return _back(sid)
    res = mod_subs.change_package(sub, plan, from_balance=request.form.get("method") != "cash", cover=True, extra=extra, at=terms["at"])
    if not res["ok"]:
        get_db().rollback()
        flash(res["error"], "error")
        return _back(sid)
    paid_for = " and ".join(t for t in ("%d days left" % left if left else "", "%d more days" % extra if extra else "") if t)
    audit("migrated", sub["username"], "to %s%s%s" % (plan["name"], ", %.2f for %s" % (price, paid_for) if paid_for else "",
                                                      ", ends %s" % terms["ends"] if extra or terms["at"] else ""))
    commit()
    flash("%s moved to %s.%s The new speed applies at the next login." % (
        sub["username"], plan["label"] or plan["name"], (" %.2f charged for the %s. It ends %s." % (price, paid_for, terms["ends"]) if paid_for else "")
        + mod_subs.short_text(res["short"], res["who"])), "success")
    return _back(sid)


@route("/subscribers/<int:sid>/balance", module="subscribers", methods=["POST"])
@core.money_retry
@core.idempotent("balance", target=lambda k: k["sid"])
def subscriber_balance(sid):
    """Add Balance (the customer's page) and Take payment (All Subscribers): the amount goes straight into the
    customer's balance. From the list it comes back to the list (next) with the method in the ledger note."""
    core.lock_customer(sid)               # the customer first, then the seller who pays (one order everywhere: audit B6)
    sub = _sub(sid)
    nxt = core.safe_next(request.form.get("next"))
    back = (lambda *_a: redirect(nxt)) if nxt else _back      # every answer returns to where the form was
    try:
        amount = round(float(request.form.get("amount", "0")), 2)
        assert 0 < abs(amount) < 10 ** 7
    except (ValueError, AssertionError):
        flash("Enter an amount (use a minus sign to take money off the balance).", "error")
        return back(sid)
    trx = None
    if amount > 0:
        core.require_seller_payment_entry()         # adding money to a customer's balance records a payment (the Administrator or a seller, own customers)
        try:                                        # S5b: bKash money needs its TrxID, claimed before the seller's balance is touched
            trx = core.bkash_pre_claim(request.form.get("method", ""), "subledger")
        except core.TrxRefused as e:
            get_db().rollback()
            flash("%s Nothing was changed." % e, "error")
            return back(sid)
    new = round(float(sub["balance"] or 0) + amount, 2)
    if new < 0:                       # nobody takes more than the customer has (office staff included)
        flash("The customer's balance cannot go below zero (it is %.2f)." % float(sub["balance"] or 0), "error")
        return back(sid)
    # the money comes out of a seller's balance (taking it back returns it to them): see core.balance_payer
    payer = core.balance_payer(sub)
    mine = bool(payer) and payer["id"] == g.me["id"]
    moves, parts = amount, (None, None)
    if payer and amount < 0:
        # only what a seller paid in goes back to them; the bKash money the customer sent to the company never does, and only
        # the Administrator may give it back to the customer (owner's rule, 2026-12-25). Taken in this order: the seller's
        # money, cash the seller already holds (nothing to give back), the bKash money
        import mod_subs
        with get_db().cursor() as cur:
            m = mod_subs.money_parts(cur, sid)
        have = round(float(sub["balance"] or 0), 2)
        if g.me["role"] != "admin" and -amount > have - m["direct"] + 0.001:
            get_db().rollback()
            flash("%.2f of this balance is bKash money the customer sent to the company. Only the administrator can give it back. "
                  "You can take off at most %.2f. Nothing was changed." % (m["direct"], max(have - m["direct"], 0)), "error")
            return back(sid)
        seller = round(min(-amount, m["part"] - m["direct"]), 2)
        direct = round(max(-amount - (have - m["direct"]), 0.0), 2)
        moves, parts = -seller, (-round(seller + direct, 2), -direct)
    if payer and moves:
        ok, have = core.seller_pays(moves, "Balance %s %s" % ("to" if amount > 0 else "back from", sub["username"]), uid=payer["id"])
        if not ok:
            get_db().rollback()
            if mine:
                flash("Your balance (%.2f) is lower than %.2f. Add balance to yourself first. Nothing was changed." % (have, amount), "error")
            else:
                flash("%s's balance (%.2f) is lower than %.2f. Add balance to %s first. Nothing was changed."
                      % (payer["username"], have, amount, payer["username"]), "error")
            return back(sid)
    # added in the database (not the balance read above written back): a renewal taking from it at the same moment is
    # never lost, and it never goes below zero
    with get_db().cursor() as cur:
        cur.execute("UPDATE subscribers SET balance = balance + %s WHERE id = %s AND balance + %s >= 0", (amount, sid, amount))
        if cur.rowcount != 1:
            get_db().rollback()
            flash("The customer's balance changed meanwhile. Nothing was changed; try again.", "error")
            return back(sid)
        cur.execute("SELECT balance FROM subscribers WHERE id = %s", (sid,))
        new = float(cur.fetchone()["balance"])
    note = request.form.get("note", "").strip()
    method = dict(PAY_METHODS).get(request.form.get("method", ""))
    if method:
        note = "%s (%s)%s%s" % ("Payment" if amount > 0 else "Taken back", method, (" · TrxID %s" % trx) if trx else "", (" · " + note) if note else "")
    lid = insert("INSERT INTO sub_ledger (subscriber_id, amount, balance_after, note, created_by, kind, seller_id, seller_part, direct_part) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                 (sid, amount, new, note[:255], g.me["username"], "topup" if amount > 0 else "", payer["id"] if payer and moves else 0) + parts)
    try:
        core.bkash_bind(trx, "subledger", lid, amount)
    except core.TrxRefused as e:
        get_db().rollback()
        flash("%s Nothing was changed." % e, "error")
        return back(sid)
    audit("balance_changed", sub["username"], "%+.2f -> %.2f" % (amount, new))
    if amount > 0:
        import appnotify
        with get_db().cursor() as cur:
            appnotify.balance(cur, sid, amount, new, core.cfg().get("currency"), "%s:%s" % (sid, q(
                "SELECT MAX(id) AS m FROM sub_ledger WHERE subscriber_id = %s", (sid,), one=True)["m"]), g.me["username"])
    commit()
    moved = "" if not payer or mine or not moves else (" %.2f %s %s's balance." % (abs(moves), "came from" if amount > 0 else "went back to", payer["username"]))
    if payer and amount < 0 and moves != amount:
        moved += " %.2f did not go to a reseller: it was not paid from their balance." % (abs(amount) - abs(moves))
    flash(("%s: balance is now %.2f." % (sub["username"], new) if nxt else "Balance is now %.2f." % new) + moved, "success")
    return back(sid, "ledgers")


@route("/subscribers/<int:sid>/ledger/<int:lid>/reverse", module="subscribers", methods=["POST"])
@core.money_retry
def subscriber_ledger_reverse(sid, lid):
    """Ledger > Reverse (administrator only): undo a balance top-up made by mistake. The amount comes off the customer's
    balance, and when it was taken from a reseller / sub-reseller / retailer's balance it goes back to them. A
    top-up is undone once, and never when the money is already spent (revert that invoice first). A bKash top-up's TrxID is
    released, so the money can be booked for the right customer."""
    import mod_subs
    if g.me["role"] != "admin":
        abort(403)
    core.lock_customer(sid)               # the customer first (one order everywhere: audit B6)
    sub = _sub(sid)
    with get_db().cursor() as cur:
        cur.execute("SELECT * FROM sub_ledger WHERE id = %s AND subscriber_id = %s FOR UPDATE", (lid, sid))
        row = cur.fetchone()
        if row and row.get("sms_id"):
            get_db().rollback()
            flash("This balance line came from an SMS payment: void the SMS payment (bKash SMS Payments) so the SMS can be booked again.", "error")
            return _back(sid, "ledgers")
        if not row or row["kind"] != "topup" or float(row["amount"]) <= 0 or row["reversed_at"]:
            get_db().rollback()
            flash("This line cannot be reversed: only a balance top-up made by hand, and only once.", "error")
            return _back(sid, "ledgers")
        amount = round(float(row["amount"]), 2)
        # who gets it back: the line says who paid (0: nobody); lines written before it did (NULL) were paid only when a seller made them
        if row.get("seller_id") is None:
            cur.execute("SELECT id, username, role FROM panel_admins WHERE username = %s", (row["created_by"],))
        else:
            cur.execute("SELECT id, username, role FROM panel_admins WHERE id = %s", (row["seller_id"],))
        giver = cur.fetchone()
        if giver and giver["role"] in core.SELLER_ROLES:
            # the bKash money the customer sent to the company is never paid out to a seller (owner's rule, 2026-12-25)
            direct = mod_subs.money_parts(cur, sid)["direct"]
            if direct and amount > round(float(sub["balance"] or 0) - direct, 2) + 0.001:
                get_db().rollback()
                flash("%.2f of this balance is bKash money the customer sent to the company, so this top-up of %.2f by %s is already used. "
                      "Revert that invoice first (Revert Last Invoice), then reverse the top-up. Nothing was changed."
                      % (direct, amount, giver["username"]), "error")
                return _back(sid, "ledgers")
        cur.execute("UPDATE subscribers SET balance = balance - %s WHERE id = %s AND balance >= %s", (amount, sid, amount))
        if cur.rowcount != 1:
            get_db().rollback()
            flash("The balance (%.2f) is lower than this top-up (%.2f): the money is already used. Revert that invoice "
                  "first (Revert Last Invoice), then reverse the top-up." % (float(sub["balance"] or 0), amount), "error")
            return _back(sid, "ledgers")
        cur.execute("UPDATE sub_ledger SET reversed_at = NOW() WHERE id = %s", (lid,))
        cur.execute("SELECT balance FROM subscribers WHERE id = %s", (sid,))
        left = float(cur.fetchone()["balance"])
        when = row["created_at"].strftime("%d %b %Y %H:%M")
        cur.execute("INSERT INTO sub_ledger (subscriber_id, amount, balance_after, note, created_by, kind) "
                    "VALUES (%s, %s, %s, %s, %s, 'reversal')",
                    (sid, -amount, left, ("Reversed top-up of %s (by %s)" % (when, row["created_by"] or "?"))[:255],
                     g.me["username"]))
        # its bKash TrxID (if any) is free again, as after a void
        cur.execute("UPDATE trx_claims SET state = 'released' WHERE source = 'subledger' AND source_id = %s", (lid,))
        # the money taken from a seller's balance goes back to them, with a line in their own ledger
        refunded = ""
        if giver and giver["role"] in core.SELLER_ROLES:
            cur.execute("UPDATE panel_admins SET balance = balance + %s WHERE id = %s", (amount, giver["id"]))
            cur.execute("SELECT balance FROM panel_admins WHERE id = %s", (giver["id"],))
            after = float(cur.fetchone()["balance"])
            cur.execute("INSERT INTO user_ledger (user_id, amount, balance_after, method, note, created_by) "
                        "VALUES (%s, %s, %s, 'transfer', %s, %s)",
                        (giver["id"], amount, after, ("Reversed: balance to %s of %s" % (sub["username"], when))[:255],
                         g.me["username"]))
            refunded = giver["username"]
    audit("balance_reversed", sub["username"], "-%.2f (top-up of %s by %s) -> %.2f%s" % (
        amount, when, row["created_by"] or "?", left, ", returned to %s" % refunded if refunded else ""))
    commit()
    flash("Top-up of %.2f reversed. Balance is now %.2f.%s" % (
        amount, left, " %.2f went back to %s." % (amount, refunded) if refunded else ""), "success")
    return _back(sid, "ledgers")


@route("/subscribers/<int:sid>/settings", module="subscribers", methods=["POST"])
def subscriber_settings(sid):
    sub = _sub(sid)
    keys = {"sms_on": "svc.sms", "email_on": "svc.email", "auto_mac": "svc.maclock", "auto_renew": "svc.skip_renew"}
    # a switch the person may not change keeps its saved value
    flags = {k: (1 if request.form.get(k) else 0) if core.can_fn(keys[k]) else (1 if sub[k] else 0) for k in keys}
    x("UPDATE subscribers SET sms_on = %s, email_on = %s, auto_mac = %s, auto_renew = %s WHERE id = %s",
      (flags["sms_on"], flags["email_on"], flags["auto_mac"], flags["auto_renew"], sid))
    audit("service_settings", sub["username"], ", ".join("%s=%d" % kv for kv in flags.items()))
    commit()
    flash("Service settings saved.", "success")
    return _back(sid)


@route("/subscribers/<int:sid>/net", module="subscribers", methods=["POST"])
def subscriber_net(sid):
    sub = _sub(sid)
    off = 0 if sub["net_disabled"] else 1
    if not core.can_fn("sub.net_off" if off else "sub.net_on"):    # each direction has its own tick
        abort(403)
    x("UPDATE subscribers SET net_disabled = %s WHERE id = %s", (off, sid))
    _resync(sub, net_disabled=off)
    audit("net_disabled" if off else "net_enabled", sub["username"])
    commit()
    if off:
        import app as appmod
        appmod.kick_user(sub["username"])
    flash("Internet %s for %s." % ("disabled" if off else "enabled", sub["username"]), "success")
    return _back(sid)


@route("/subscribers/<int:sid>/sync", module="subscribers", methods=["POST"])
def subscriber_sync(sid):
    sub = _sub(sid)
    _resync(sub)
    audit("synced", sub["username"])
    commit()
    flash("RADIUS rows rewritten for %s." % sub["username"], "success")
    return _back(sid)


@route("/subscribers/<int:sid>/reset-mac", module="subscribers", methods=["POST"])
def subscriber_reset_mac(sid):
    sub = _sub(sid)
    x("UPDATE subscribers SET mac_bind = '' WHERE id = %s", (sid,))
    _resync(sub, mac_bind="")
    audit("mac_unbound", sub["username"])
    commit()
    flash("MAC binding cleared. The next device that connects is accepted%s." %
          (" and locked automatically" if sub["auto_mac"] else ""), "success")
    return _back(sid, "mac")


@route("/subscribers/<int:sid>/password", module="subscribers", methods=["POST"])
def subscriber_password(sid):
    sub = _sub(sid)
    pw = request.form.get("password", "")
    if not core.PASSWORD_RE.match(pw):
        flash("The password must be 4 to 64 characters with no spaces.", "error")
        return _back(sid)
    why = radius.password_hazard(pw)                 # FreeRADIUS would evaluate or reshape such a value (N-01)
    if why:
        flash("This password cannot be used: %s. Nothing was changed." % why, "error")
        return _back(sid)
    with get_db().cursor() as cur:
        radius.sync_subscriber(cur, sub["username"], _plan(sub["plan_id"]), sub["status"], sub["expiry_date"],
                               sub["static_ip"], password=pw)
    audit("password_changed", sub["username"])
    commit()
    flash("Password changed. The customer's router must use the new one at the next login.", "success")
    return _back(sid)


@route("/subscribers/<int:sid>/invoice", module="subscribers", methods=["POST"])
def subscriber_invoice(sid):
    sub = _sub(sid)
    try:
        name = request.form.get("name", "").strip()
        amount = round(float(request.form.get("amount", "0")), 2)
        assert 1 <= len(name) <= 64 and 0 < amount < 10 ** 7
    except (ValueError, AssertionError):
        flash("Enter an invoice name and an amount above zero.", "error")
        return _back(sid)
    insert("INSERT INTO sub_charges (subscriber_id, name, amount, note, created_by) VALUES (%s, %s, %s, %s, %s)",
           (sid, name, amount, request.form.get("note", "").strip()[:255], g.me["username"]))
    audit("charge_added", sub["username"], "%s %s" % (name, amount))
    commit()
    flash("Invoice added.", "success")
    return _back(sid, "invoices")


@route("/subscribers/<int:sid>/photo", module="subscribers")
def subscriber_photo(sid):
    _sub(sid)
    f = _photo_path(sid)
    if not f:
        abort(404)
    resp = send_file(f, mimetype="image/png" if f.endswith(".png") else "image/jpeg", max_age=3600)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    return resp


def save_photo(sid, data):
    """Store a PNG / JPG profile photo for the customer. Returns an error sentence, or None when saved."""
    kind = next((v for k, v in PHOTO_TYPES.items() if data.startswith(k)), None)
    if not data or len(data) > 2 * 1024 * 1024 or not kind:
        return "Choose a PNG or JPG photo up to 2 MB."
    d = os.path.join(core.DATA_DIR, "photos")
    os.makedirs(d, exist_ok=True)
    old = _photo_path(sid)
    if old:
        os.remove(old)
    with open(os.path.join(d, "%d.%s" % (sid, kind[0])), "wb") as fh:
        fh.write(data)
    x("UPDATE subscribers SET photo = %s WHERE id = %s", (kind[0], sid))
    return None


@route("/subscribers/<int:sid>/photo/save", module="subscribers", methods=["POST"])
def subscriber_photo_save(sid):
    sub = _sub(sid)
    old = _photo_path(sid)
    if request.form.get("remove"):
        if old:
            os.remove(old)
        x("UPDATE subscribers SET photo = '' WHERE id = %s", (sid,))
        commit()
        flash("Photo removed.", "success")
        return _back(sid)
    up = request.files.get("file")
    why = save_photo(sid, up.read(2 * 1024 * 1024 + 1) if up else b"")
    if why:
        flash(why, "error")
        return _back(sid)
    audit("photo_saved", sub["username"])
    commit()
    flash("Photo saved.", "success")
    return _back(sid)


@route("/subscribers/<int:sid>/rate", module="subscribers")
def subscriber_rate(sid):
    """Current download / upload speed of one customer (JSON, polled by the live chart on their page).

    The speed is worked out by the 5-minute traffic job from the router's byte counters, and routers send new counters
    only at each interim update (5 minutes on MikroTik by default), so the value changes in steps, not every second."""
    sub = q("SELECT username FROM subscribers WHERE id = %s", (sid,), one=True) or abort(404)
    return rate_response(sub["username"])


def rate_response(username):
    """The live-speed JSON for one username (admin page and customer portal)."""
    sub = {"username": username}
    sessions = q("SELECT radacctid, COALESCE(acctupdatetime, acctstarttime) AS upd FROM radacct "
                 "WHERE username = %s AND acctstoptime IS NULL", (sub["username"],))
    down = up = 0
    known = False
    if sessions:
        try:
            ids = [r["radacctid"] for r in sessions]
            for t in q("SELECT down_bps, up_bps FROM traffic_last WHERE radacctid IN (%s)" % ",".join(["%s"] * len(ids)), ids):
                down += int(t["down_bps"] or 0)
                up += int(t["up_bps"] or 0)
                known = True
        except Exception as _exc:       # traffic_last appears after install.sh / update.sh has run
            tracelog.swallowed("mod_subview.rate_response", _exc)
            known = False
    newest = max((r["upd"] for r in sessions if r["upd"]), default=None)
    resp = jsonify(online=bool(sessions), known=known, down=down, up=up,
                   updated=newest.strftime("%H:%M") if newest else "")
    resp.headers["Cache-Control"] = "no-store"
    return resp


@route("/subscribers/<int:sid>/notify", module="subscribers", methods=["POST"])
def subscriber_notify(sid):
    """Send this customer an in-app notification (their portal / app shows it with the unread mark)."""
    sub = _sub(sid)
    title = request.form.get("title", "").strip()[:120]
    body = request.form.get("body", "").strip()[:600]
    if not title or not body:
        flash("Write a title and a message.", "error")
        return _back(sid, "notifications")
    import appnotify
    with get_db().cursor() as cur:
        appnotify.add(cur, sid, "custom", title, body, by=g.me["username"])
    audit("app_notification_sent", sub["username"], title)
    commit()
    flash("Notification sent to %s. It shows in their app%s." % (
        sub["username"], "" if core.cfg().get("portal_on") == "1" else " once the customer portal is switched on"), "success")
    return _back(sid, "notifications")
