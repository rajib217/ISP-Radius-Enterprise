"""Features behind permission ticks that used to be saved but did nothing (Users > Roles > Set Permission).

  Transfer Subscribers   (usr.transfer)    Subscribers list > tick > "Transfer to" another reseller / the office
  Login Link             (sub.login_link)  subscriber page > a one-time link that signs the customer in to the portal
  Revert Last Invoice    (sub.revert)      subscriber page > undo the last renewal (expiry, package, balances)
  Exports                (log.*_x, doc.export, itm.export, cfc.export, log.pgw_x)   CSV of those pages
  Invoice mass actions   (inv.mark_paid, inv.mass_status, inv.mass_delete)          Extra Service list > tick
  User Packages > Delete (usr.pkg_delete)  remove one package from a user
  Subscriber Limitation  (usr.sublimit)    the most customers a reseller may have (panel_admins.max_subs)
  PGW Transactions       (log.pgw)         the payment gateway (bKash) call log, Logs > Payment gateway
"""
import tracelog
import csv
import hashlib
import io
import secrets
from datetime import date, datetime, timedelta

from flask import Response, abort, flash, g, redirect, render_template, request, session, url_for

import db
import core
import radius
from core import audit, commit, get_db, insert, q, route, x

REVERT_HOURS = 48           # a renewal can be reverted for this long after it was made
FULL_SHARE_DAYS = 3         # a customer transferred this soon after the paid period began: the new seller gets the whole profit
LINK_HOURS = 24             # a login link works this long (and only once)


def _seller():
    return g.me["role"] in core.SELLER_ROLES


def _csv(name, header, rows):
    """A CSV download (Excel-friendly BOM); cells that would start a formula are defused."""
    buf = io.StringIO()
    w = core.csv_writer(buf)
    w.writerow(header)
    for r in rows:
        w.writerow([("'" + v) if isinstance(v, str) and v[:1] in ("=", "+", "-", "@") else ("" if v is None else v) for v in r])
    return Response("﻿" + buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=%s-%s.csv" % (name, date.today().isoformat())})


# ===================================================================== Subscriber Limitation
def room_for(username, adding=1):
    """'' when this owner may take `adding` more customers, otherwise why not (their Subscriber limit)."""
    r = q("SELECT username, role, max_subs FROM panel_admins WHERE username = %s", (username,), one=True)
    if not r or r["role"] not in core.SELLER_ROLES or r.get("max_subs") is None:
        return ""
    have = q("SELECT COUNT(*) AS c FROM subscribers WHERE created_by = %s", (username,), one=True)["c"]
    if have + adding > int(r["max_subs"]):
        return "%s may have at most %d customer%s (has %d)." % (username, int(r["max_subs"]), "" if r["max_subs"] == 1 else "s", have)
    return ""


# ===================================================================== Transfer Subscribers
def transfer_targets():
    """Who customers can be moved to: the office (administrator) and every reseller; a seller, their own downline."""
    if not core.can_fn("usr.transfer"):
        return []
    names = core.my_downline()
    if names is None:
        return q("SELECT id, username, full_name, role FROM panel_admins WHERE is_active = 1 AND role IN "
                 "('admin', 'reseller', 'subreseller', 'retailer') ORDER BY role = 'admin' DESC, role, username")
    # the seller and the resellers below them; never their own technicians / bill collectors (they own no customers)
    return q("SELECT id, username, full_name, role FROM panel_admins WHERE is_active = 1 AND username IN (%s) "
             "AND role IN ('reseller', 'subreseller', 'retailer') ORDER BY role, username"
             % ",".join(["%s"] * len(names)), list(names))


def running_profit(subs, target):
    """What of the profit of the running period moves with each of these customers to `target` (a panel_admins row). Owner's rule,
    2026-12-25: transferred within FULL_SHARE_DAYS days of the start of the paid period, the new seller gets the whole profit; later
    the two share it equally. Only the profit moves (what the customer paid less the seller's package price): the price itself is
    already with the company. Nothing moves to or from the office, for a period that has ended, for a renewal without profit, or
    while the customer still owes the seller for it (Customer Baki). A customer moved on once more takes along what the present seller
    holds of it; moved back within a day, a transfer is undone exactly.
    Returns [{sub, pid, giver, giver_id, days, profit, share}]."""
    if target["role"] not in core.SELLER_ROLES:
        return []
    today, out, sellers = date.today(), [], {}
    for s in subs:
        name = s["created_by"]
        if name == target["username"] or not s["expiry_date"] or s["expiry_date"] < today:
            continue
        if name not in sellers:
            sellers[name] = q("SELECT id, role FROM panel_admins WHERE username = %s", (name,), one=True)
        giver = sellers[name]
        if not giver or giver["role"] not in core.SELLER_ROLES:
            continue
        for p in q("SELECT id, payer_id, amount, cost, period_to, days_added, swap_days, paid_at FROM payments_live WHERE subscriber_id = %s AND (days_added > 0 OR swap_days > 0) "
                   "AND period_to >= %s AND NOT EXISTS (SELECT 1 FROM seller_dues d WHERE d.payment_id = payments_live.id AND d.closed_at IS NULL "
                   "AND d.voided_at IS NULL) ORDER BY id", (s["id"], today)):
            moves = q("SELECT user_id, amount, created_at FROM payment_credits_live WHERE payment_id = %s AND kind = 'transfer' ORDER BY id", (p["id"],))
            net = lambda uid: round(sum(float(m["amount"]) for m in moves if m["user_id"] == uid), 2)
            held = net(giver["id"])
            if p["payer_id"] == giver["id"] and p["cost"] is not None:
                held = round(held + float(p["amount"]) - float(p["cost"]), 2)
            start = p["paid_at"].date() if p["swap_days"] else p["period_to"] - timedelta(days=int(p["days_added"]))     # a package change pays from its own day
            days = max((today - start).days, 0)
            share = held if days <= FULL_SHARE_DAYS else round(held / 2, 2)
            gave = -net(target["id"])
            if gave > 0 and moves[-1]["user_id"] == giver["id"] and moves[-1]["created_at"] > datetime.now() - timedelta(days=1):
                share = min(held, gave)
            if share > 0:
                out.append({"sub": s, "pid": p["id"], "giver": name, "giver_id": giver["id"], "days": days, "profit": held, "share": share})
    return out


def transfer_question(subs, to_user):
    """The page that asks before any profit moves, or None when nothing would move or it was answered (form: share = yes / no, and with yes
    share_ok = the total the person saw, which must still be right). Everything the form sent is sent again with the answer."""
    answer, f = request.form.get("share"), request.form
    target = next((t for t in transfer_targets() if t["username"] == to_user), None)
    if not target or answer == "no":
        return None
    moves = running_profit(subs, target)
    total = round(sum(m["share"] for m in moves), 2)
    if not moves or (answer == "yes" and f.get("share_ok") == "%.2f" % total):
        return None
    givers = {}
    for m in moves:
        givers[m["giver"]] = round(givers.get(m["giver"], 0) + m["share"], 2)
    low = [r["username"] for r in q("SELECT username, balance FROM panel_admins WHERE username IN (%s)" % ",".join(["%s"] * len(givers)), list(givers))
           if float(r["balance"] or 0) < givers[r["username"]]]
    keep = [(k, v) for k in f for v in f.getlist(k) if k not in ("_csrf", "share", "share_ok")]
    return render_template("transfer_confirm.html", moves=moves, total=total, givers=givers, low=low, keep=keep, to_user=to_user, changed=answer == "yes",
                           full_days=FULL_SHARE_DAYS, back=core.safe_next(f.get("next")) or (url_for("subscriber_view", sid=subs[0]["id"]) if len(subs) == 1 else url_for("subscribers")))


def _move_profit(moves, target):
    """Write running_profit(): one line in each seller's ledger and two payment_credits rows per renewal. Returns '' or whose balance is too low."""
    core.lock_people([m["giver_id"] for m in moves] + [target["id"]])
    for m in moves:
        note = "Transfer of %s from %s to %s: %s of the profit of the running period (%.2f)" % (
            m["sub"]["username"], m["giver"], target["username"], "all" if m["share"] == m["profit"] else "a share", m["profit"])
        for uid, amount in ((m["giver_id"], -m["share"]), (target["id"], m["share"])):
            if not x("UPDATE panel_admins SET balance = balance + %s WHERE id = %s AND (%s >= 0 OR balance + %s >= 0)", (amount, uid, amount, amount)):
                return m["giver"]
            after = q("SELECT balance FROM panel_admins WHERE id = %s", (uid,), one=True)["balance"]
            x("INSERT INTO user_ledger (user_id, amount, balance_after, method, note, created_by) VALUES (%s, %s, %s, 'profit', %s, %s)",
              (uid, amount, after, note[:255], g.me["username"]))
            x("INSERT INTO payment_credits (payment_id, user_id, amount, kind) VALUES (%s, %s, %s, 'transfer')", (m["pid"], uid, amount))
    return ""


def transfer(subs, to_user):
    """Move these customers (already limited to the signed-in person's own, and locked) to another owner; with share = yes in the form
    (transfer_question) also the profit of their running period. Returns (moved, error); on an error the caller rolls back."""
    if not core.can_fn("usr.transfer"):
        abort(403)
    target = next((t for t in transfer_targets() if t["username"] == to_user), None)
    if not target:
        return 0, "Choose who gets the customers."
    moving = [s for s in subs if s["created_by"] != to_user]
    if not moving:
        return 0, "The selected customers already belong to %s." % to_user
    full = room_for(to_user, len(moving))
    if full:
        return 0, "Not moved. " + full
    seller = to_user if target["role"] in core.SELLER_ROLES else ""
    moves = running_profit(moving, target) if request.form.get("share") == "yes" else []
    low = _move_profit(moves, target) if moves else ""
    if low:
        return 0, "Not moved: %s's balance is too low to give the profit to %s. Add balance first, or transfer without moving the profit." % (low, to_user)
    for s in moving:
        x("UPDATE subscribers SET created_by = %s WHERE id = %s", (to_user, s["id"]))
        # open tickets follow the customer to the new reseller
        x("UPDATE tickets SET seller = %s WHERE subscriber_id = %s AND status IN ('open', 'pending')", (seller, s["id"]))
    audit("subscribers_transferred", to_user, (("profit moved %.2f; " % sum(m["share"] for m in moves) if moves else "") + ", ".join(s["username"] for s in moving))[:250])
    if moves:
        flash("Profit of the running period moved to %s: %.2f." % (to_user, sum(m["share"] for m in moves)), "success")
    return len(moving), ""


# ===================================================================== Login Link
@route("/subscribers/<int:sid>/login-link", module="subscribers", methods=["POST"])
def subscriber_login_link(sid):
    sub = q("SELECT id, username, full_name, phone, sms_on, expiry_date, created_by FROM subscribers WHERE id = %s", (sid,),
            one=True) or abort(404)
    s = core.cfg()
    if s.get("portal_on") != "1":
        flash("The customer portal is switched off (Settings > Subscriber > Customer Portal), so a login link would not work.", "error")
        return redirect(url_for("subscriber_view", sid=sid))
    token = secrets.token_urlsafe(24)
    x("INSERT INTO portal_login_links (subscriber_id, token_hash, expires_at, created_by) VALUES (%s, %s, %s, %s)",
      (sid, hashlib.sha256(token.encode()).hexdigest(), datetime.now() + timedelta(hours=LINK_HOURS), g.me["username"]))
    link = url_for("portal_link_login", token=token, _external=True)
    sent = 0
    if request.form.get("sms") == "1" and core.can("sms", "edit"):
        import msglib
        addr = msglib.normalize_phone(sub["phone"], s.get("sms_country_code", "880"), s.get("sms_number_format", "intl"))
        if addr:
            with get_db().cursor() as cur:
                sent = msglib.enqueue(cur, "sms", addr, "%s: open your account (works once, for %d hours): %s" % (
                    s.get("isp_name") or "Your ISP", LINK_HOURS, link), subscriber_id=sid)
    audit("portal_link_created", sub["username"], "sms" if sent else "")
    commit()
    return render_template("login_link.html", sub=sub, link=link, hours=LINK_HOURS, sent=sent)


@route("/portal/link/<token>")
def portal_link_login(token):
    """The customer opens the link: signed in to the portal once, without the password."""
    import mod_portal
    mod_portal._on()
    h = hashlib.sha256((token or "").encode()).hexdigest()
    row = q("SELECT * FROM portal_login_links WHERE token_hash = %s", (h,), one=True)
    if not row or row["used_at"] or row["expires_at"] < datetime.now():
        flash("এই লিংকটি আর কাজ করে না (একবারই ব্যবহার করা যায়, সময়ও শেষ হতে পারে)। Username আর password দিয়ে লগইন করুন।", "error")
        return redirect(url_for("portal_login"))
    with get_db().cursor() as cur:            # used once: two clicks at the same moment cannot both sign in
        cur.execute("UPDATE portal_login_links SET used_at = NOW() WHERE id = %s AND used_at IS NULL", (row["id"],))
        first = cur.rowcount == 1
    sub = q("SELECT id, username FROM subscribers WHERE id = %s", (row["subscriber_id"],), one=True)
    if not sub or not first:
        commit()
        return redirect(url_for("portal_login"))
    session["cid"] = sub["id"]
    session["cpw"] = mod_portal.pw_mark(sub["username"])
    audit("portal_link_used", sub["username"], who=sub["username"])
    commit()
    return redirect(url_for("portal"))


# ===================================================================== Revert Last Invoice
def revertable(sid, admin=None):
    """The customer's last payment that is not void, when it is a renewal, with the reason it cannot be voided in ['why'] ('' = it can). The Administrator has
    no time limit (decision D-S6-4); everybody else keeps REVERT_HOURS. None when the customer has no such renewal."""
    p = q("SELECT * FROM payments_live WHERE subscriber_id = %s ORDER BY id DESC LIMIT 1", (sid,), one=True)
    if not p or not (p["days_added"] or p["swap_days"]):
        return None
    if admin is None:
        admin = g.me["role"] == "admin"
    sub = q("SELECT expiry_date FROM subscribers WHERE id = %s", (sid,), one=True)
    if p["prev_status"] is None:
        return dict(p, why="made before this feature existed")
    if not admin and p["paid_at"] < datetime.now() - timedelta(hours=REVERT_HOURS):
        return dict(p, why="older than %d hours" % REVERT_HOURS)
    import voidlib
    gw = voidlib._gateway_of(p["id"])
    if not sub or sub["expiry_date"] != p["period_to"]:
        return dict(p, why="the expiry was changed after it", gateway=bool(gw))
    return dict(p, why="", gateway=bool(gw))


@route("/subscribers/<int:sid>/revert", module="subscribers", methods=["POST"])
@core.money_retry
@core.idempotent("revert", target=lambda k: k["sid"])
def subscriber_revert(sid):
    """Revert Last Invoice: voids the customer's last renewal through voidlib.void_payment. Nothing is deleted; a reason is required."""
    import voidlib
    if not core.can_fn("sub.revert"):
        abort(403)
    sub = q("SELECT * FROM subscribers WHERE id = %s", (sid,), one=True) or abort(404)
    names = core.my_downline()
    if names is not None and sub["created_by"] not in names:
        abort(403)
    back = redirect(url_for("subscriber_view", sid=sid))
    p = revertable(sid)
    if not p or p["why"]:
        flash("Nothing to revert%s." % ((": the last renewal was " + p["why"]) if p else ""), "error")
        return back
    if str(p["id"]) != request.form.get("payment_id", ""):
        flash("The last renewal changed meanwhile. Reload the page and try again.", "error")
        return back
    reason = (request.form.get("reason") or "").strip() or "Revert Last Invoice"
    try:
        voidlib.void_payment(p["id"], reason, max_age_hours=None if g.me["role"] == "admin" else REVERT_HOURS,
                             refund_outside=g.me["role"] == "admin" and request.form.get("refund_outside") == "1")   # only the office repays bKash
    except voidlib.VoidRefused as e:
        get_db().rollback()
        flash("Not reverted: %s" % e, "error")
        return back
    commit()
    flash("%s %s. Nothing was deleted: the payment is marked void." % (
        "Package change reverted: the old package is back, expiry" if p["swap_days"] else "Renewal reverted: expiry back to",
        p["prev_expiry"].strftime("%d %b %Y") if p["prev_expiry"] else "none"), "success")
    return back


# ===================================================================== exports
@route("/logs/export.csv", module="logs")
def logs_export():
    if _seller():
        abort(403)
    tab = "activity" if request.args.get("tab") == "activity" else "auth"
    if not core.can_fn("log.act_x" if tab == "activity" else "log.login_x"):
        abort(403)
    if tab == "activity":
        rows = q("SELECT created_at, admin, action, target, detail, ip FROM audit_log ORDER BY id DESC LIMIT 20000")
        return _csv("panel-activity", ["time", "who", "action", "target", "detail", "ip"],
                    [(r["created_at"], r["admin"], r["action"], r["target"], r["detail"], r["ip"]) for r in rows])
    import mod_radlog
    return _csv("radius-logins", ["time", "username", "result", "reason", "router", "mac"], mod_radlog.csv_rows())


@route("/logs/sessions.csv", module="logs")
def logs_sessions_export():
    if _seller() or not core.can_fn("log.sess_x"):
        abort(403)
    text = request.args.get("q", "").strip()
    rows = q("SELECT username, acctstarttime, acctstoptime, acctsessiontime, acctinputoctets, acctoutputoctets, framedipaddress, "
             "callingstationid, nasipaddress, acctterminatecause FROM radacct" + (" WHERE username LIKE %s" if text else "") +
             " ORDER BY radacctid DESC LIMIT 20000", (text + "%",) if text else ())
    return _csv("sessions", ["username", "start", "stop", "seconds", "upload_bytes", "download_bytes", "ip", "mac", "nas", "end_cause"],
                [(r["username"], r["acctstarttime"], r["acctstoptime"], r["acctsessiontime"], r["acctinputoctets"],
                  r["acctoutputoctets"], r["framedipaddress"], r["callingstationid"], r["nasipaddress"], r["acctterminatecause"])
                 for r in rows])


@route("/documents/export.csv", module="documents")
def documents_export():
    if not core.can_fn("doc.export"):
        abort(403)
    names = core.my_downline()
    rows = q("SELECT d.*, s.username FROM documents d LEFT JOIN subscribers s ON s.id = d.subscriber_id" +
             ("" if names is None else " WHERE s.created_by IN (%s)" % ",".join(["%s"] * len(names))) +
             " ORDER BY d.id DESC LIMIT 20000", [] if names is None else list(names))
    return _csv("documents", ["id", "title", "category", "customer", "file", "uploaded_by", "uploaded_at"],
                [(r.get("id"), r.get("title"), r.get("category"), r.get("username"), r.get("filename"),
                  r.get("uploaded_by") or r.get("created_by"), r.get("created_at")) for r in rows])


@route("/inventory/export.csv", module="inventory")
def inventory_export():
    if not core.can_fn("itm.export"):
        abort(403)
    rows = q("SELECT * FROM inventory_items ORDER BY category, name")
    return _csv("inventory", ["name", "category", "sku", "unit", "qty", "min_qty", "unit_cost", "location", "note"],
                [(r["name"], r["category"], r["sku"], r["unit"], r["qty"], r["min_qty"], r["unit_cost"], r["location"], r["note"])
                 for r in rows])


@route("/cashflow/categories.csv", module="accounting")
def cashflow_categories_export():
    if _seller() or not core.can_fn("cfc.export"):
        abort(403)
    rows = q("SELECT kind, name, note, created_by, created_at FROM cashflow_categories ORDER BY kind DESC, name")
    return _csv("cashflow-categories", ["kind", "name", "note", "created_by", "created_at"],
                [(r["kind"], r["name"], r["note"], r["created_by"], r["created_at"]) for r in rows])


# ===================================================================== PGW Transactions
@route("/logs/payments")      # the PGW Transactions tick alone decides (no Logs module needed)
def pgw_log():
    """Every call the panel made to the payment gateway (bKash): flow, step, answer and time."""
    if _seller() or not core.can_fn("log.pgw"):
        abort(403)
    where, params = [], []
    text = request.args.get("q", "").strip()
    if text:
        where.append("(payment_id LIKE %s OR CAST(ref_id AS CHAR) = %s OR step LIKE %s)")
        params += [text + "%", text, text + "%"]
    if request.args.get("ok") in ("0", "1"):
        where.append("ok = %s")
        params.append(int(request.args["ok"]))
    cond = (" WHERE " + " AND ".join(where)) if where else ""
    try:
        rows = q("SELECT created_at, flow, ref_id, payment_id, step, http_status, ms, ok, error FROM gateway_logs" + cond +
                 " ORDER BY id DESC LIMIT %s", params + [5000 if request.args.get("csv") == "1" else 300])
    except Exception as _exc:
        tracelog.swallowed("mod_extras.pgw_log", _exc)
        rows = []
    if request.args.get("csv") == "1":
        if not core.can_fn("log.pgw_x"):
            abort(403)
        return _csv("payment-gateway", ["time", "flow", "ref", "payment_id", "step", "http", "ms", "ok", "error"],
                    [(r["created_at"], r["flow"], r["ref_id"], r["payment_id"], r["step"], r["http_status"], r["ms"],
                      r["ok"], r["error"]) for r in rows])
    return render_template("pgw_log.html", rows=rows)


# ===================================================================== invoice (extra charge) mass actions
@route("/subscribers/charges/bulk", module="subscribers", methods=["POST"])
@core.money_retry
@core.idempotent("charges_bulk")
def charges_bulk():
    act = request.form.get("action", "")
    need = {"paid": "inv.mark_paid", "unpaid": "inv.mass_status", "delete": "inv.mass_delete"}.get(act)
    back = redirect(core.safe_next(request.form.get("next")) or url_for("charges"))
    if not need:
        flash("Pick what to do with the ticked charges.", "warn")
        return back
    if not core.can_fn(need):
        abort(403)
    if act == "paid":
        core.require_seller_payment_entry()       # marking a charge paid records a payment (the Administrator or a seller, own customers)
    ids = [int(i) for i in request.form.getlist("ids") if i.isdigit()][:1000]
    if not ids:
        flash("Tick one or more charges first.", "warn")
        return back
    names = core.my_downline()
    sql = ("SELECT c.*, s.username, s.created_by FROM sub_charges c JOIN subscribers s ON s.id = c.subscriber_id WHERE c.id IN (%s)"
           % ",".join(["%s"] * len(ids)))
    first = q(sql, ids)
    core.lock_customers(r["subscriber_id"] for r in first)       # customers in id order, before any write (audit U-07)
    rows = q(sql, ids)                                           # read again: what is paid NOW
    if names is not None:
        rows = [r for r in rows if r["created_by"] in names]
    n = 0
    for r in rows:
        if act == "paid" and not r["paid"]:
            if x("UPDATE sub_charges SET paid = 1, paid_at = NOW() WHERE id = %s AND paid = 0", (r["id"],)) != 1:
                continue                   # another request already marked it paid: no second payment (audit C4)
            insert("INSERT INTO payments (subscriber_id, username, amount, days_added, method, note, received_by, charge_id, seller_id) "
                   "VALUES (%s, %s, %s, 0, 'cash', %s, %s, %s, " + db.PAY_SELLER + ")",
                   (r["subscriber_id"], r["username"], r["amount"], "Extra fee: " + r["name"], g.me["username"], r["id"], r["subscriber_id"]))
            n += 1
        elif act == "unpaid" and r["paid"]:
            if q("SELECT 1 AS x FROM payments_live WHERE subscriber_id = %s AND days_added = 0 AND note LIKE %s AND note LIKE %s LIMIT 1",
                 (r["subscriber_id"], "Extra fee: " + r["name"].replace("%", "\\%").replace("_", "\\_") + "%", "%receipt CR-%")):
                continue                   # paid through a collection receipt: void the receipt instead (audit C3)
            # the payment that marking it paid wrote is found by the charge's id and VOIDED (marked, never deleted; the void reopens the
            # charge); a payment made before ids were kept is not guessed from its note: use an ordinary correction (S6, D-S6-3)
            import voidlib
            pay = q("SELECT id FROM payments_live WHERE charge_id = %s AND voided_at IS NULL ORDER BY id DESC LIMIT 1", (r["id"],), one=True)
            if not pay:
                continue
            try:
                voidlib.void_payment(pay["id"], "Charge marked unpaid", locked=True)
            except voidlib.VoidRefused:
                continue
            n += 1
        elif act == "delete":
            if r["paid"]:
                continue                   # a paid charge keeps its payment and receipt: not deleted (audit U-04)
            x("DELETE FROM sub_charges WHERE id = %s", (r["id"],))
            n += 1
    audit("charges_bulk", act, "%d charge(s)" % n)
    commit()
    flash("%d charge%s %s." % (n, "" if n == 1 else "s", {"paid": "marked paid and recorded as payments",
                                                          "unpaid": "marked unpaid", "delete": "deleted"}[act]), "success")
    return back


# ===================================================================== User Packages > Delete
@route("/admins/<int:aid>/packages/<int:pid>/remove", methods=["POST"])
def admin_package_remove(aid, pid):
    if not core.can_fn("usr.pkg_delete"):
        abort(403)
    u = q("SELECT id, username, role, parent_id FROM panel_admins WHERE id = %s", (aid,), one=True) or abort(404)
    names = core.my_downline()
    if names is not None and (u["username"] not in names or u["id"] == g.me["id"]):
        abort(403)
    import mod_people
    used = mod_people.plans_in_use_below(aid, u["username"], [pid]).get(pid, 0)
    plan = q("SELECT label, name FROM plans WHERE id = %s", (pid,), one=True) or abort(404)
    back = request.form.get("next") or url_for("admin_view", aid=aid)
    if used:
        flash("Not removed: %d customer%s of %s (or of the users below them) use %s. Move them to another package first." % (
            used, "" if used == 1 else "s", u["username"], plan["label"] or plan["name"]), "error")
        return redirect(core.safe_next(back) or url_for("admin_view", aid=aid))
    x("DELETE FROM user_plans WHERE user_id = %s AND plan_id = %s", (aid, pid))
    mod_people.sync_downline(aid)            # the users below lose it too
    audit("user_package_removed", u["username"], plan["name"])
    commit()
    flash("%s removed from %s's packages." % (plan["label"] or plan["name"], u["username"]), "success")
    return redirect(core.safe_next(back) or url_for("admin_view", aid=aid))
