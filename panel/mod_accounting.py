"""Accounting: payments, receipts, cashflow (income and expenses), income vs expense, dues, receive payment."""
import csv
import io
import json
from datetime import date, timedelta

from flask import Response, abort, flash, g, redirect, render_template, request, url_for

import core
import db
from core import admin_required, audit, commit, insert, pager, parse_date, q, route, x

METHODS = ["cash", "bkash", "nagad", "rocket", "bank", "other"]


def _company_only():
    """Expenses and the income summary are the company's own books: a reseller / sub-reseller / retailer never sees them."""
    if core.my_downline() is not None:
        abort(403)


def _in(names):
    return "(" + ",".join(["%s"] * len(names)) + ")"


PROFILE_TYPES = [("own", "Own Reports"), ("reseller", "Resellers"), ("subreseller", "Subresellers"), ("retailer", "Retailers")]


def _profiles():
    """Payments filter > Profile Type: the resellers / sub-resellers / retailers the viewer may pick, by type.
    A seller sees only the people below them."""
    names = core.my_downline()
    rows = q("SELECT id, username, full_name, role FROM panel_admins WHERE role IN ('reseller', 'subreseller', 'retailer') "
             "ORDER BY username")
    out = {k: [] for k, _ in PROFILE_TYPES if k != "own"}
    for r in rows:
        if names is not None and (r["username"] not in names or r["username"] == g.me["username"]):
            continue
        out[r["role"]].append(r)
    return out


def _pay_filters(args):
    where, params = [], []
    names = core.my_downline()
    if names is not None:
        # a seller sees the payments they took, the ones taken by people below them, and any payment of their customers
        where.append("(p.received_by IN " + _in(names) + " OR p.subscriber_id IN (SELECT id FROM subscribers "
                     "WHERE created_by IN " + _in(names) + "))")
        params += list(names) * 2
    text = args.get("q", "").strip()
    if text:
        where.append("(p.username LIKE %s OR p.note LIKE %s)")
        params += ["%" + text + "%"] * 2
    if args.get("method"):
        where.append("p.method = %s")
        params.append(args["method"])
    if args.get("by"):
        where.append("p.received_by = %s")
        params.append(args["by"])
    # Profile Type: whose customers paid. Own = the company's own customers (a seller: the ones they made themselves);
    # a type alone = customers of anyone of that type; a type and a person = that person's customers and their downline's
    ptype, owner = args.get("ptype", ""), (args.get("owner") or "").strip()
    sellers = "SELECT username FROM panel_admins WHERE role IN ('reseller', 'subreseller', 'retailer')"
    if ptype == "own":
        if names is None:
            where.append("(p.subscriber_id IS NULL OR p.subscriber_id NOT IN (SELECT id FROM subscribers WHERE created_by IN ("
                         + sellers + ")))")
        else:
            where.append("p.subscriber_id IN (SELECT id FROM subscribers WHERE created_by = %s)")
            params.append(g.me["username"])
    elif ptype in ("reseller", "subreseller", "retailer"):
        person = owner and q("SELECT id, username FROM panel_admins WHERE username = %s AND role = %s", (owner, ptype), one=True)
        if person and (names is None or person["username"] in names):
            under = core.downline_of(person["id"], person["username"])
            where.append("p.subscriber_id IN (SELECT id FROM subscribers WHERE created_by IN " + _in(under) + ")")
            params += under
        elif owner:
            where.append("1 = 0")              # a name that is not of that type (or not below this seller): nothing
        else:
            where.append("p.subscriber_id IN (SELECT id FROM subscribers WHERE created_by IN (SELECT username FROM "
                         "panel_admins WHERE role = %s))")
            params.append(ptype)
    try:
        start, end = parse_date(args.get("from")), parse_date(args.get("to"))
    except ValueError:
        start = end = None
    if start:
        where.append("p.paid_at >= %s")
        params.append(start)
    if end:
        where.append("p.paid_at < %s + INTERVAL 1 DAY")
        params.append(end)
    return (" WHERE " + " AND ".join(where)) if where else "", params


# ===================================================================== payments
@route("/payments", module="accounting")
def payments():
    where, params = _pay_filters(request.args)
    tot = q("SELECT COUNT(*) AS c, COALESCE(SUM(p.amount), 0) AS total FROM payments_live p" + where, params, one=True)
    pg = pager(tot["c"])
    rows = q("SELECT p.*, s.full_name, s.id AS sid FROM payments_live p LEFT JOIN subscribers s "
             "ON s.id = p.subscriber_id" + where + " ORDER BY p.id DESC LIMIT %s OFFSET %s",
             params + [pg["per"], pg["offset"]])
    methods = METHODS if core.my_downline() is not None else sorted(
        set(METHODS) | {r["method"] for r in q("SELECT DISTINCT method FROM payments_live")})
    names = core.my_downline()
    staff = [r["received_by"] for r in q("SELECT DISTINCT received_by FROM payments_live WHERE received_by <> ''" +
                                         ("" if names is None else " AND received_by IN " + _in(names)) +
                                         " ORDER BY received_by", [] if names is None else list(names))]
    keep = {k: v for k, v in request.args.items() if k != "page" and v}
    return render_template("payments.html", rows=rows, tot=tot, pg=pg, methods=methods, staff=staff, keep=keep,
                           method_list=METHODS, profiles=_profiles(), profile_types=PROFILE_TYPES,
                           active=[k for k in ("q", "from", "to", "ptype", "owner", "method", "by") if request.args.get(k)])


@route("/payments/export.csv", module="accounting")
def payments_export():
    where, params = _pay_filters(request.args)
    rows = q("SELECT p.id, p.paid_at, p.username, s.full_name, p.amount, p.method, p.days_added, p.period_to, "
             "p.received_by, p.note FROM payments_live p LEFT JOIN subscribers s ON s.id = p.subscriber_id" + where +
             " ORDER BY p.id DESC LIMIT 100000", params)
    out = io.StringIO()
    out.write("﻿")
    w = core.csv_writer(out)
    w.writerow(["receipt", "paid_at", "username", "name", "amount", "method", "days_added", "valid_until",
                "received_by", "note"])
    for r in rows:
        w.writerow([r["id"], r["paid_at"], r["username"], r["full_name"] or "", r["amount"], r["method"],
                    r["days_added"], r["period_to"] or "", r["received_by"], r["note"]])
    audit("export", "payments", "%d rows" % len(rows))
    commit()
    return Response(out.getvalue(), mimetype="text/csv; charset=utf-8", headers={
        "Content-Disposition": "attachment; filename=payments-%s.csv" % date.today().isoformat()})


@route("/payments/add", module="accounting", methods=["POST"])
@core.admin_enters_payments
@core.money_retry
@core.idempotent("payment_add", immediate=True)
def payment_add():
    """Record money that does not renew the connection (installation fee, device sale, old dues)."""
    f = request.form
    sub = q("SELECT id, username, created_by FROM subscribers WHERE username = %s", (f.get("username", "").strip(),), one=True)
    if sub and core.my_downline() is not None and sub["created_by"] not in core.my_downline():
        abort(403)
    try:
        amount = round(float(f.get("amount", "0")), 2)
        assert 0 < amount < 10 ** 8
    except (ValueError, AssertionError):
        flash("Enter an amount greater than zero.", "error")
        return redirect(url_for("payments"))
    if not sub:
        flash("No subscriber has that username.", "error")
        return redirect(url_for("payments"))
    note = f.get("note", "")
    try:                               # S5b: bKash money needs its TrxID (no customer lock here: the request key serialises the form)
        trx = core.bkash_pre_claim(f.get("method", "cash"), "payment")
    except core.TrxRefused as e:
        core.get_db().rollback()
        flash("%s Nothing was recorded." % e, "error")
        return redirect(url_for("payments"))
    if trx:
        note = ("bKash TrxID %s. %s" % (trx, note)).strip()
    pid = insert("INSERT INTO payments (subscriber_id, username, amount, days_added, method, note, received_by, seller_id) "
                 "VALUES (%s, %s, %s, 0, %s, %s, %s, " + db.PAY_SELLER + ")",
                 (sub["id"], sub["username"], amount, f.get("method", "cash")[:32], note[:255],
                  g.me["username"], sub["id"]))
    core.hold_payment(pid, amount if core.company_bkash(sub, trx) else 0)
    try:
        core.bkash_bind(trx, "payment", pid, amount)
    except core.TrxRefused as e:
        core.get_db().rollback()
        flash("%s Nothing was recorded." % e, "error")
        return redirect(url_for("payments"))
    audit("payment_added", sub["username"], "%s" % amount)
    core.op_result("payment", pid)
    commit()
    flash("Payment recorded (receipt #%d)." % pid, "success")
    return redirect(url_for("receipt", pid=pid))


@route("/payments/<int:pid>/receipt", module=("subscribers", "accounting"))
def receipt(pid):
    p = q("SELECT p.*, s.full_name, s.phone, s.address, s.area, s.created_by AS owner, pl.label AS plan_label FROM payments_live p "
          "LEFT JOIN subscribers s ON s.id = p.subscriber_id LEFT JOIN plans pl ON pl.id = s.plan_id "
          "WHERE p.id = %s", (pid,), one=True) or abort(404)
    names = core.my_downline()
    if names is not None and p["received_by"] not in names and p.get("owner") not in names:
        abort(403)
    inv = q("SELECT inv_name, inv_address, inv_phone, inv_footer FROM panel_admins WHERE username = %s", (p.get("owner") or "",),
            one=True) or {}
    return render_template("receipt.html", p=p, inv=inv)


@route("/payments/<int:pid>/delete", module="accounting", methods=["POST"])
@core.money_retry
@core.idempotent("payment_void", target=lambda k: k["pid"])
def payment_delete(pid):
    """Void a payment (the URL keeps its old name). Nothing is deleted: the payment is marked void and a void record names every row the
    void wrote (voidlib.void_payment). A plain payment (an installation fee, a device sale) may be voided by the person who could delete it
    before; a renewal, a bKash renewal or anything that moved a balance only by the Administrator. A reason is required."""
    import voidlib
    if core.my_downline() is not None:
        abort(403)
    p = q("SELECT id, days_added, swap_days, collection_id, payer_id FROM payments_live WHERE id = %s", (pid,), one=True) or abort(404)
    if (int(p["days_added"] or 0) > 0 or p["swap_days"] or p.get("payer_id")) and g.me["role"] != "admin":
        abort(403)
    reason = request.form.get("reason", "").strip()
    try:
        voidlib.void_payment(pid, reason, max_age_hours=None if g.me["role"] == "admin" else 48)
    except voidlib.VoidRefused as e:
        core.get_db().rollback()
        flash("Not voided: %s Nothing was changed." % e, "error")
        return redirect(url_for("payments"))
    commit()
    flash("Payment #%d is void. Nothing was deleted: the payment is marked and what it did is undone." % pid, "success")
    return redirect(url_for("payments"))


@route("/payments/correct", module="accounting", methods=["GET", "POST"])
@core.money_retry
@core.idempotent("payment_correct", target=lambda k: int(request.form.get("payment_id") or 0))
def payment_correct():
    """Administrator only (U-10): the ordinary correction of an old payment that cannot be voided exactly. See voidlib.correct_payment."""
    import voidlib
    if g.me["role"] != "admin":
        abort(403)
    if request.method == "POST":
        f = request.form
        try:
            pid = int(f.get("payment_id", ""))
        except ValueError:
            flash("Write the payment number. Nothing was changed.", "error")
            return redirect(url_for("payment_correct"))
        try:
            voidlib.correct_payment(pid, f.get("reason", ""), f.get("amount", ""), f.get("effect", ""))
        except voidlib.VoidRefused as e:
            core.get_db().rollback()
            flash("Not corrected: %s Nothing was changed." % e, "error")
            return redirect(url_for("payment_correct"))
        commit()
        flash("Payment #%d corrected. It stays in the payments list as it was; the correction is on the Voids page." % pid, "success")
        return redirect(url_for("payment_voids"))
    return render_template("payment_correct.html")


@route("/accounting/reconcile", module="accounting", methods=["GET", "POST"])
@core.money_retry
def reconcile_page():
    """Administrator only: the latest reconciliation run (balances against ledgers, voids, links, TrxID claims) and a button to run it now.
    It reports; it never changes a balance (S7, decision D-S7-4)."""
    import reconcile
    if g.me["role"] != "admin":
        abort(403)
    if request.method == "POST":
        core.get_db().rollback()
        with core.get_db().cursor() as cur:
            res = reconcile.run(cur, g.me["username"])
        commit()
        flash("Reconciliation done: %d mismatch%s, %d open item%s." % (res["errors"], "" if res["errors"] == 1 else "es", res["notes"], "" if res["notes"] == 1 else "s"),
              "success" if not res["errors"] else "warn")
        return redirect(url_for("reconcile_page"))
    runs = q("SELECT * FROM reconcile_runs ORDER BY id DESC LIMIT 15")
    last = runs[0] if runs else None
    findings = q("SELECT * FROM reconcile_findings WHERE run_id = %s ORDER BY severity, check_name, id", (last["id"],)) if last else []
    groups = {}
    for f in findings:
        groups.setdefault((f["check_name"], f["severity"]), []).append(f)
    try:
        totals = json.loads(last["totals"]) if last and last.get("totals") else {}
    except ValueError:
        totals = {}
    return render_template("reconcile.html", runs=runs, last=last, groups=groups, totals=totals)


@route("/payments/voids", module="accounting")
def payment_voids():
    """Administrator only: every void, newest first, with who, why, what it wrote, a refund still owed and a released TrxID."""
    if g.me["role"] != "admin":
        abort(403)
    kind = request.args.get("kind", "")
    text = request.args.get("q", "").strip()[:64]
    where, params = [], []
    if kind in ("renewal", "payment", "collection", "sms_balance", "topup", "correction"):
        where.append("v.kind = %s")
        params.append(kind)
    if text:
        where.append("(v.reason LIKE %s OR v.voided_by LIKE %s OR s.username LIKE %s OR v.trx_released LIKE %s)")
        params += ["%" + text + "%"] * 4
    rows = q("SELECT v.*, s.username AS customer FROM payment_voids v LEFT JOIN subscribers s ON s.id = v.customer_id" +
             ((" WHERE " + " AND ".join(where)) if where else "") + " ORDER BY v.id DESC LIMIT 500", params)
    effects = {}
    if rows:
        ids = [r["id"] for r in rows]
        for e in q("SELECT void_id, GROUP_CONCAT(effect ORDER BY id SEPARATOR '; ') AS fx FROM void_lines WHERE void_id IN (%s) GROUP BY void_id"
                   % ",".join(["%s"] * len(ids)), ids):
            effects[e["void_id"]] = e["fx"]
    return render_template("voids.html", rows=rows, effects=effects, kind=kind, text=text)


# ===================================================================== cashflow
# The company's own book: income and expenses written by hand (table expenses, column kind), plus the money resellers /
# sub-resellers / retailers pay in for balance (their balance topups: bKash, or balance added by staff), which shows on
# its own as Income > User Payment. Expenses written before Cashflow existed are its Expense rows.
KINDS = [("income", "Income"), ("expense", "Expense")]
INCOME_CATEGORIES = ["User Payment", "Installation fee", "Device sale", "Other income"]
TOPUP_CATEGORY = "User Payment"
SELLERS_SQL = "SELECT username FROM panel_admins WHERE role IN ('reseller', 'subreseller', 'retailer')"


def _categories(kind=None):
    rows = q("SELECT id, kind, name, note, created_by, created_at FROM cashflow_categories" +
             (" WHERE kind = %s" if kind else "") + " ORDER BY kind DESC, name", (kind,) if kind else ())
    return rows


SELLER_TYPES = [("reseller", "Resellers"), ("subreseller", "Subresellers"), ("retailer", "Retailers")]
# a balance topup the company received: money in for a reseller / sub-reseller / retailer (bKash, or added by staff),
# not one seller passing balance to another, not a package cost, not a seller's profit on a renewal and not a correction (corrections hang on their topup)
TOPUP_WHERE = ("ul.amount > 0 AND ul.method NOT IN ('activation', 'correction', 'transfer', 'profit') AND a.role IN ('reseller', 'subreseller', 'retailer') "
               "AND (ul.method = 'bkash' OR ul.created_by NOT IN (" + SELLERS_SQL + "))")
# what each topup comes to after its corrections
CORRECTIONS = ("LEFT JOIN (SELECT ref_id, SUM(amount) AS adj, COUNT(*) AS n FROM user_ledger WHERE method = 'correction' "
               "AND ref_id IS NOT NULL GROUP BY ref_id) cr ON cr.ref_id = ul.id")
LEDGER_FROM = "2000-01-01"          # an account's ledger link opens its whole history


def _cf_filters(args):
    today = date.today()
    try:
        start, end = parse_date(args.get("from")), parse_date(args.get("to"))
    except ValueError:
        start = end = None
    kind = args.get("type") if args.get("type") in ("income", "expense") else ""
    src = args.get("src") if args.get("src") in ("manual", "auto") else ""
    ptype = args.get("ptype") if args.get("ptype") in dict(SELLER_TYPES) else ""
    owner = (args.get("owner") or "").strip()[:64] if ptype else ""
    return {"from": start, "to": end, "type": kind, "src": src, "category": (args.get("category") or "").strip()[:64],
            "q": (args.get("q") or "").strip()[:64], "today": today, "ptype": ptype, "owner": owner}


def _u8(expr):
    """One collation for a text column of a UNION: the tables were not all made with the same one."""
    return "CONVERT(" + expr + " USING utf8mb4) COLLATE utf8mb4_unicode_ci"


def _cf_parts(f):
    """(sql, params) of the whole book, newest first, already filtered. The same columns from both sources."""
    like = "%" + f["q"].replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%" if f["q"] else None
    parts = []
    if f["src"] in ("", "manual"):
        sql = ("SELECT 'M' AS src, e.id AS rid, e.kind AS kind, e.amount AS amount, NULL AS orig, e.category AS category, "
               "e.paid_to AS paid_to, e.note AS note, e.method AS method, e.profile AS profile, pa.role AS prole, "
               "pa.balance AS pbalance, e.created_by AS created_by, TIMESTAMP(e.spent_on, TIME(e.created_at)) AS at, e.spent_on AS day "
               "FROM expenses e LEFT JOIN panel_admins pa ON pa.username = e.profile WHERE 1 = 1")
        args = []
        if f["type"]:
            sql += " AND e.kind = %s"
            args.append(f["type"])
        if f["category"]:
            sql += " AND e.category = %s"
            args.append(f["category"])
        if f["from"]:
            sql += " AND e.spent_on >= %s"
            args.append(f["from"])
        if f["to"]:
            sql += " AND e.spent_on <= %s"
            args.append(f["to"])
        if f["owner"]:
            sql += " AND e.profile = %s AND pa.role = %s"
            args += [f["owner"], f["ptype"]]
        elif f["ptype"]:
            sql += " AND pa.role = %s"
            args.append(f["ptype"])
        if like:
            sql += " AND (e.category LIKE %s OR e.paid_to LIKE %s OR e.note LIKE %s OR e.profile LIKE %s OR e.created_by LIKE %s)"
            args += [like] * 5
        parts.append((sql, args))
    if f["src"] in ("", "auto") and f["type"] in ("", "income") and f["category"] in ("", TOPUP_CATEGORY):
        sql = ("SELECT 'T' AS src, ul.id AS rid, 'income' AS kind, ul.amount + COALESCE(cr.adj, 0) AS amount, "
               "IF(cr.n IS NULL, NULL, ul.amount) AS orig, '" + TOPUP_CATEGORY + "' AS category, "
               "'' AS paid_to, IF(ul.method = 'bkash', 'User Balance Topup (bKash)', 'User Balance Topup') AS note, "
               "ul.method AS method, a.username AS profile, a.role AS prole, a.balance AS pbalance, ul.created_by AS created_by, "
               "ul.created_at AS at, DATE(ul.created_at) AS day FROM user_ledger ul JOIN panel_admins a ON a.id = ul.user_id "
               + CORRECTIONS + " WHERE " + TOPUP_WHERE)
        args = []
        if f["from"]:
            sql += " AND ul.created_at >= %s"
            args.append(f["from"])
        if f["to"]:
            sql += " AND ul.created_at < %s + INTERVAL 1 DAY"
            args.append(f["to"])
        if f["owner"]:
            sql += " AND a.username = %s AND a.role = %s"
            args += [f["owner"], f["ptype"]]
        elif f["ptype"]:
            sql += " AND a.role = %s"
            args.append(f["ptype"])
        if like:
            sql += " AND (a.username LIKE %s OR ul.created_by LIKE %s OR ul.note LIKE %s)"
            args += [like] * 3
        parts.append((sql, args))
    if f["src"] in ("", "auto") and f["type"] in ("", "income") and f["category"] in ("", TOPUP_CATEGORY) and not f["ptype"]:
        # a seller's customer paid the company's own bKash (SMS, online in the portal, or booked by hand): no seller was recharged
        for src, text, table, name, by in (
                ("S", "bKash SMS", db.SMS_INCOME, "sp.username", "sp.done_by"),
                ("P", "online bKash", db.PORTAL_INCOME, "COALESCE(s.username, '?')", "'portal'"),
                ("B", "bKash by hand", db.PAY_INCOME, "sp.username", "sp.received_by"),
                ("C", "bKash collection", db.COLLECT_INCOME, "sp.username", "COALESCE(c.username, '?')")):
            joins = " JOIN panel_admins a ON a.id = sp.seller_id" + {"P": " LEFT JOIN subscribers s ON s.id = sp.subscriber_id",
                                                                      "C": " LEFT JOIN panel_admins c ON c.id = sp.collector_id"}.get(src, "")
            sql = ("SELECT '" + src + "' AS src, sp.id AS rid, 'income' AS kind, sp.amount AS amount, NULL AS orig, '" + TOPUP_CATEGORY + "' AS category, "
                   "'' AS paid_to, " + _u8("CONCAT('" + text + " from customer ', " + name + ", ' (', a.username, ')')") + " AS note, 'bkash' AS method, "
                   + _u8(name) + " AS profile, 'subscriber' AS prole, NULL AS pbalance, " + _u8(by) + " AS created_by, sp.held_at AS at, DATE(sp.held_at) AS day "
                   "FROM " + table.replace(" sp WHERE", " sp" + joins + " WHERE"))
            args = []
            if f["from"]:
                sql += " AND sp.held_at >= %s"
                args.append(f["from"])
            if f["to"]:
                sql += " AND sp.held_at < %s + INTERVAL 1 DAY"
                args.append(f["to"])
            if like:
                sql += " AND (a.username LIKE %s OR " + name + " LIKE %s OR sp.trx_id LIKE %s OR " + by + " LIKE %s)"
                args += [like] * 4
            parts.append((sql, args))
    if not parts:
        return None, []
    return " UNION ALL ".join("(%s)" % s for s, _ in parts), [a for _, args in parts for a in args]


def _recharge_summary(f):
    """Filter > Profile type: each person of that type (or the one chosen) with what the company recharged them in the
    chosen dates (after corrections), how many times, the last time, and their balance now."""
    if not f["ptype"]:
        return None
    where, args = ["a.role = %s"], [f["ptype"]]
    if f["owner"]:
        where.append("a.username = %s")
        args.append(f["owner"])
    span, sargs = "", []
    if f["from"]:
        span += " AND ul.created_at >= %s"
        sargs.append(f["from"])
    if f["to"]:
        span += " AND ul.created_at < %s + INTERVAL 1 DAY"
        sargs.append(f["to"])
    rows = q("SELECT a.id, a.username, a.full_name, a.role, a.balance, COALESCE(t.total, 0) AS total, COALESCE(t.c, 0) AS c, t.last "
             "FROM panel_admins a LEFT JOIN (SELECT ul.user_id, SUM(ul.amount + COALESCE(cr.adj, 0)) AS total, COUNT(*) AS c, "
             "MAX(ul.created_at) AS last FROM user_ledger ul JOIN panel_admins a ON a.id = ul.user_id " + CORRECTIONS +
             " WHERE " + TOPUP_WHERE + span + " GROUP BY ul.user_id) t ON t.user_id = a.id WHERE " + " AND ".join(where) +
             " ORDER BY total DESC, a.username LIMIT 300", sargs + args)
    return {"rows": rows, "total": sum(float(r["total"] or 0) for r in rows),
            "balance": sum(float(r["balance"] or 0) for r in rows)}


def _cf_keep():
    return {k: v for k, v in request.args.items() if k not in ("page",) and v}


@route("/cashflow", module="accounting")
def cashflow():
    _company_only()
    f = _cf_filters(request.args)
    sql, params = _cf_parts(f)
    if sql:
        tot = q("SELECT COUNT(*) AS c, COALESCE(SUM(IF(kind = 'income', amount, 0)), 0) AS income, "
                "COALESCE(SUM(IF(kind = 'expense', amount, 0)), 0) AS expense FROM (" + sql + ") t", params, one=True)
    else:
        tot = {"c": 0, "income": 0, "expense": 0}
    pg = pager(tot["c"])
    rows = q("SELECT * FROM (" + sql + ") t ORDER BY at DESC, rid DESC LIMIT %s OFFSET %s",
             params + [pg["per"], pg["offset"]]) if sql and tot["c"] else []
    cats = _categories()
    used = {(r["kind"], r["category"]) for r in q("SELECT DISTINCT kind, category FROM expenses")}
    names = {(c["kind"], c["name"]) for c in cats}
    extra = sorted(u for u in used if u not in names)          # in use but not on the category list (kept as they are)
    people = q("SELECT username, full_name, role, balance FROM panel_admins WHERE role IN ('reseller', 'subreseller', 'retailer') "
               "ORDER BY username")
    return render_template("cashflow.html", rows=rows, tot=tot, pg=pg, f=f, keep=_cf_keep(), cats=cats, extra=extra,
                           kinds=KINDS, methods=METHODS, people=people, topup_category=TOPUP_CATEGORY,
                           seller_types=SELLER_TYPES, summary=_recharge_summary(f), ledger_from=LEDGER_FROM,
                           can_fix=core.can("accounting", "edit") and core.can_fn("cf.edit"),
                           can_export=g.me["role"] == "admin" or core.can_fn("cf.export"),
                           active=[k for k in ("q", "from", "to", "type", "category", "src", "ptype", "owner") if request.args.get(k)])


@route("/cashflow/topup/<int:lid>/correct", module="accounting", methods=["POST"])
@core.money_retry
def cashflow_topup_correct(lid):
    """A recharge given with the wrong amount. The recharge itself is never changed: a Correction line is added to the
    person's ledger, linked to it, for the difference (minus = taken back, plus = added). Their balance moves by that
    much at once, Cashflow shows the recharge at its corrected amount (with what it was), and the ledger keeps both lines,
    who corrected it, when and why. Setting 0 cancels a recharge given by mistake."""
    _company_only()
    top = q("SELECT ul.id, ul.user_id, ul.amount, a.username, a.role, ul.amount + COALESCE(cr.adj, 0) AS net "
            "FROM user_ledger ul JOIN panel_admins a ON a.id = ul.user_id " + CORRECTIONS + " WHERE ul.id = %s AND " + TOPUP_WHERE,
            (lid,), one=True) or abort(404)
    f = request.form
    try:
        right = round(float(f.get("amount", "")), 2)
        assert 0 <= right < 10 ** 8
    except (ValueError, AssertionError):
        flash("Enter the right amount (0 cancels the recharge). Nothing was changed.", "error")
        return _back()
    reason = f.get("reason", "").strip()
    if len(reason) < 3:
        flash("Write why it is being corrected (for example: typed 5000 instead of 500). Nothing was changed.", "error")
        return _back()
    if right == 0 and top["role"] in ("reseller", "subreseller", "retailer"):
        import voidlib                   # S6 part 4: cancelling a recharge entirely is a void (top-up row marked, hand-typed TrxID released)
        try:
            voidlib.void_topup(lid, reason, allow_negative=f.get("allow_negative") == "1")
        except voidlib.VoidRefused as e:
            core.get_db().rollback()
            flash("%s Nothing was changed." % e, "error")
            return _back()
        commit()
        flash("TOP%d is cancelled. %s's balance went down by what was left of it." % (lid, top["username"]), "success")
        return _back()
    core.get_db().rollback()     # end the old snapshot: what is read after the lock must be current (audit E2)
    with core.get_db().cursor() as cur:
        # every correction of this person's recharges locks their balance row first, so they run one after another and
        # each sees the ones before it (a double click does not take the difference twice)
        cur.execute("SELECT balance FROM panel_admins WHERE id = %s FOR UPDATE", (top["user_id"],))
        bal = round(float(cur.fetchone()["balance"] or 0), 2)
        cur.execute("SELECT COALESCE(SUM(amount), 0) AS adj FROM user_ledger WHERE method = 'correction' AND ref_id = %s", (lid,))
        net = round(float(top["amount"]) + float(cur.fetchone()["adj"] or 0), 2)
        diff = round(right - net, 2)
        if not diff:
            core.get_db().rollback()
            flash("TOP%d is already %.2f. Nothing was changed." % (lid, net), "info")
            return _back()
        new = round(bal + diff, 2)
        if new < 0 and f.get("allow_negative") != "1":
            core.get_db().rollback()
            flash("%s has only %.2f left (the rest is already spent), so taking back %.2f leaves %.2f. Tick \"Allow the "
                  "balance to go below zero\" to do it anyway, or take back less. Nothing was changed."
                  % (top["username"], bal, -diff, new), "error")
            return _back()
        cur.execute("UPDATE panel_admins SET balance = %s WHERE id = %s", (new, top["user_id"]))
        cur.execute("INSERT INTO user_ledger (user_id, amount, balance_after, method, note, created_by, ref_id) "
                    "VALUES (%s, %s, %s, 'correction', %s, %s, %s)",
                    (top["user_id"], diff, new, ("Correction of TOP%d: %.2f -> %.2f. %s" % (lid, net, right, reason))[:255],
                     g.me["username"], lid))
    audit("topup_corrected", top["username"], "TOP%d %.2f -> %.2f (%+.2f), balance %.2f -> %.2f: %s" % (lid, net, right, diff, bal, new, reason))
    commit()
    flash("TOP%d corrected from %.2f to %.2f. %s's balance is now %.2f (%+.2f)." % (lid, net, right, top["username"], new, diff),
          "success")
    return _back()


def _back():
    return redirect(core.safe_next(request.form.get("next")) or url_for("cashflow"))


@route("/cashflow/save", module="accounting", methods=["POST"])
def cashflow_save():
    _company_only()
    f = request.form
    eid = int(f["id"]) if f.get("id", "").isdigit() else 0
    try:
        day = parse_date(f.get("spent_on")) or date.today()
        amount = round(float(f.get("amount", "0")), 2)
        kind = f.get("kind", "expense")
        category = f.get("category", "").strip()
        assert kind in ("income", "expense") and 0 < amount < 10 ** 8 and 1 <= len(category) <= 64
    except (ValueError, AssertionError):
        flash("Enter the type, a date, a category and an amount greater than zero.", "error")
        return _back()
    profile = f.get("profile", "").strip()[:64]
    if profile and not q("SELECT 1 FROM panel_admins WHERE username = %s", (profile,), one=True):
        flash("No user is called %s. Nothing was saved." % profile, "error")
        return _back()
    vals = (kind, day, category, amount, f.get("paid_to", "").strip()[:128], f.get("method", "cash")[:32],
            f.get("note", "").strip()[:255], profile)
    if eid:
        if not x("UPDATE expenses SET kind = %s, spent_on = %s, category = %s, amount = %s, paid_to = %s, method = %s, "
                 "note = %s, profile = %s WHERE id = %s", vals + (eid,)) and not q("SELECT 1 FROM expenses WHERE id = %s", (eid,), one=True):
            abort(404)
    else:
        eid = insert("INSERT INTO expenses (kind, spent_on, category, amount, paid_to, method, note, profile, created_by) "
                     "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)", vals + (g.me["username"],))
    x("INSERT IGNORE INTO cashflow_categories (kind, name, created_by) VALUES (%s, %s, %s)", (kind, category, g.me["username"]))
    audit("cashflow_saved", "%s #%d" % (kind, eid), "%s %s" % (category, amount))
    commit()
    flash("%s saved." % ("Income" if kind == "income" else "Expense"), "success")
    return _back()


@route("/cashflow/<int:eid>/delete", module="accounting", methods=["POST"])
def cashflow_delete(eid):
    _company_only()
    row = q("SELECT kind, category, amount FROM expenses WHERE id = %s", (eid,), one=True) or abort(404)
    x("DELETE FROM expenses WHERE id = %s", (eid,))
    audit("cashflow_deleted", "%s #%d" % (row["kind"], eid), "%s %s" % (row["category"], row["amount"]))
    commit()
    flash("Cashflow entry deleted.", "success")
    return _back()


def _cf_export():
    _company_only()
    f = _cf_filters(request.args)
    sql, params = _cf_parts(f)
    rows = q("SELECT * FROM (" + sql + ") t ORDER BY at DESC, rid DESC LIMIT 100000", params) if sql else []
    head = ["ID", "Date", "Type", "Category", "Amount", "Profile", "Paid to / from", "Method", "Description", "Created by", "Source"]
    data = [["%s%d" % ({"M": "CF", "S": "SMS", "P": "WEB"}.get(r["src"], "TOP"), r["rid"]), r["at"].strftime("%Y-%m-%d %H:%M") if r["at"] else "",
             r["kind"].capitalize(), r["category"], float(r["amount"]), r["profile"] or "", r["paid_to"] or "", r["method"] or "",
             (r["note"] or "") + (" (corrected, was %.2f)" % float(r["orig"]) if r.get("orig") is not None else ""),
             r["created_by"] or "", {"M": "Written", "S": "Customer bKash SMS", "P": "Customer online bKash"}.get(r["src"], "Balance topup")] for r in rows]
    audit("export", "cashflow", "%d rows" % len(rows))
    commit()
    return head, data


@route("/cashflow.csv", module="accounting")
def cashflow_csv():
    head, data = _cf_export()
    out = io.StringIO()
    out.write("﻿")
    w = core.csv_writer(out)
    w.writerow(head)
    for r in data:
        w.writerow([("'" + v) if isinstance(v, str) and v[:1] in ("=", "+", "-", "@") else v for v in r])
    return Response(out.getvalue(), mimetype="text/csv; charset=utf-8", headers={
        "Content-Disposition": "attachment; filename=cashflow-%s.csv" % date.today().isoformat()})


@route("/cashflow.xlsx", module="accounting")
def cashflow_xlsx():
    import mod_ledger
    head, data = _cf_export()
    return Response(mod_ledger._xlsx(head, data), mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": "attachment; filename=cashflow-%s.xlsx" % date.today().isoformat()})


@route("/expenses", module="accounting")
def expenses():
    """The old Expenses page is Cashflow's Expense list now."""
    return redirect(url_for("cashflow", type="expense"))


# ----------------------------------------------------------------------------- cashflow categories
@route("/cashflow/categories", module="accounting")
def cashflow_categories():
    _company_only()
    cats = _categories()
    use = {(r["kind"], r["category"]): r for r in q(
        "SELECT kind, category, COUNT(*) AS c, SUM(amount) AS total FROM expenses GROUP BY kind, category")}
    for c in cats:
        u = use.get((c["kind"], c["name"]))
        c["uses"], c["total"] = (u["c"], u["total"]) if u else (0, 0)
    return render_template("cashflow_categories.html", cats=cats, kinds=KINDS, topup_category=TOPUP_CATEGORY)


@route("/cashflow/categories/save", module="accounting", methods=["POST"])
def cashflow_category_save():
    _company_only()
    f = request.form
    cid = int(f["id"]) if f.get("id", "").isdigit() else 0
    kind, name = f.get("kind", ""), f.get("name", "").strip()
    if kind not in ("income", "expense") or not 1 <= len(name) <= 64:
        flash("Choose Income or Expense and give the category a name (up to 64 characters).", "error")
        return _back()
    clash = q("SELECT id FROM cashflow_categories WHERE kind = %s AND name = %s", (kind, name), one=True)
    if clash and clash["id"] != cid:
        flash("There is already a %s category called %s." % (kind, name), "error")
        return _back()
    if cid:
        old = q("SELECT kind, name FROM cashflow_categories WHERE id = %s", (cid,), one=True) or abort(404)
        if (old["kind"], old["name"]) == ("income", TOPUP_CATEGORY) and (kind, name) != (old["kind"], old["name"]):
            flash("%s holds every reseller balance topup, so it keeps its name and type. Only its note can change." % TOPUP_CATEGORY, "error")
            return _back()
        x("UPDATE cashflow_categories SET kind = %s, name = %s, note = %s WHERE id = %s", (kind, name, f.get("note", "").strip()[:255], cid))
        # entries keep up with a renamed category
        x("UPDATE expenses SET kind = %s, category = %s WHERE kind = %s AND category = %s", (kind, name, old["kind"], old["name"]))
    else:
        insert("INSERT INTO cashflow_categories (kind, name, note, created_by) VALUES (%s, %s, %s, %s)",
               (kind, name, f.get("note", "").strip()[:255], g.me["username"]))
    audit("cashflow_category_saved", name, kind)
    commit()
    flash("Category saved.", "success")
    return _back()


@route("/cashflow/categories/<int:cid>/delete", module="accounting", methods=["POST"])
def cashflow_category_delete(cid):
    _company_only()
    row = q("SELECT kind, name FROM cashflow_categories WHERE id = %s", (cid,), one=True) or abort(404)
    if (row["kind"], row["name"]) == ("income", TOPUP_CATEGORY):
        flash("%s holds every reseller balance topup and cannot be deleted." % TOPUP_CATEGORY, "error")
        return _back()
    used = q("SELECT COUNT(*) AS c FROM expenses WHERE kind = %s AND category = %s", (row["kind"], row["name"]), one=True)["c"]
    if used:
        flash("%s is used by %d entr%s. Move them to another category first." % (row["name"], used, "y" if used == 1 else "ies"), "error")
        return _back()
    x("DELETE FROM cashflow_categories WHERE id = %s", (cid,))
    audit("cashflow_category_deleted", row["name"], row["kind"])
    commit()
    flash("Category deleted.", "success")
    return _back()


# ===================================================================== income vs expense
@route("/accounting/summary", module="accounting")
def acct_summary():
    _company_only()
    today = date.today()
    months = []
    for back in range(11, -1, -1):
        y, m = today.year, today.month - back
        while m <= 0:
            m += 12
            y -= 1
        months.append((y, m))
    first = date(months[0][0], months[0][1], 1)
    # the company's income: payments of the office's own customers, the balance resellers buy (a reseller's customer
    # pays the reseller, not the company), and income written in Cashflow
    inc = {r["ym"]: float(r["t"] or 0) for r in q(
        "SELECT DATE_FORMAT(p.paid_at, '%%Y-%%m') AS ym, SUM(p.amount) AS t FROM payments_live p WHERE p.paid_at >= %s AND "
        + db.OWN_PAYMENT + " GROUP BY ym", (first,))}
    for r in q("SELECT DATE_FORMAT(ul.created_at, '%%Y-%%m') AS ym, SUM(" + db.TOPUP_AMOUNT + ") AS t " + db.TOPUP_FROM +
               " AND ul.created_at >= %s GROUP BY ym", (first,)):
        inc[r["ym"]] = inc.get(r["ym"], 0) + float(r["t"] or 0)
    for r in q("SELECT DATE_FORMAT(sp.held_at, '%%Y-%%m') AS ym, SUM(sp.amount) AS t " + db.DIRECT_INCOME_FROM + " AND sp.held_at >= %s GROUP BY ym", (first,)):
        inc[r["ym"]] = inc.get(r["ym"], 0) + float(r["t"] or 0)
    exp = {r["ym"]: float(r["t"] or 0) for r in q(
        "SELECT DATE_FORMAT(spent_on, '%%Y-%%m') AS ym, SUM(amount) AS t FROM expenses WHERE kind = 'expense' AND spent_on >= %s "
        "GROUP BY ym", (first,))}
    for r in q("SELECT DATE_FORMAT(spent_on, '%%Y-%%m') AS ym, SUM(amount) AS t FROM expenses WHERE kind = 'income' "
               "AND spent_on >= %s GROUP BY ym", (first,)):        # income written in Cashflow counts as income too
        inc[r["ym"]] = inc.get(r["ym"], 0) + float(r["t"] or 0)
    keys = ["%04d-%02d" % ym for ym in months]
    chart = {"labels": [date(y, m, 1).strftime("%b %y") for y, m in months],
             "series": [{"name": "Income", "values": [inc.get(k, 0) for k in keys]},
                        {"name": "Expenses", "values": [exp.get(k, 0) for k in keys]}],
             "unit": "money", "colors": ["--c1", "--c4"]}
    table = [{"label": chart["labels"][i], "income": inc.get(k, 0), "expense": exp.get(k, 0),
              "net": inc.get(k, 0) - exp.get(k, 0)} for i, k in enumerate(keys)]
    start, end = core.date_range(default_days=today.day - 1)
    span = (start, end)
    own = q("SELECT COALESCE(SUM(p.amount), 0) AS total, COUNT(*) AS c FROM payments_live p WHERE p.paid_at >= %s "
            "AND p.paid_at < %s + INTERVAL 1 DAY AND " + db.OWN_PAYMENT, span, one=True)
    tops = q("SELECT COALESCE(SUM(" + db.TOPUP_AMOUNT + "), 0) AS total, COUNT(*) AS c " + db.TOPUP_FROM +
             " AND ul.created_at >= %s AND ul.created_at < %s + INTERVAL 1 DAY", span, one=True)
    sms = q("SELECT COALESCE(SUM(sp.amount), 0) AS total, COUNT(*) AS c " + db.DIRECT_INCOME_FROM +
            " AND sp.held_at >= %s AND sp.held_at < %s + INTERVAL 1 DAY", span, one=True)
    tops = {"total": float(tops["total"] or 0) + float(sms["total"] or 0), "c": tops["c"] + sms["c"]}
    other = q("SELECT COALESCE(SUM(amount), 0) AS total, COUNT(*) AS c FROM expenses WHERE kind = 'income' AND spent_on >= %s "
              "AND spent_on <= %s", span, one=True)
    income = {"total": float(own["total"] or 0) + float(tops["total"] or 0) + float(other["total"] or 0),
              "c": own["c"] + tops["c"] + other["c"], "own": float(own["total"] or 0), "topups": float(tops["total"] or 0),
              "other": float(other["total"] or 0)}
    spent = q("SELECT COALESCE(SUM(amount), 0) AS total, COUNT(*) AS c FROM expenses WHERE kind = 'expense' AND spent_on >= %s "
              "AND spent_on <= %s", span, one=True)
    spent = {"total": float(spent["total"] or 0), "c": spent["c"]}
    by_cat = q("SELECT category, SUM(amount) AS total FROM expenses WHERE kind = 'expense' AND spent_on >= %s AND spent_on <= %s "
               "GROUP BY category ORDER BY total DESC", span)
    by_method = q("SELECT p.method, SUM(p.amount) AS total FROM payments_live p WHERE p.paid_at >= %s "
                  "AND p.paid_at < %s + INTERVAL 1 DAY AND " + db.OWN_PAYMENT + " GROUP BY p.method ORDER BY total DESC", span)
    if income["topups"]:
        by_method = list(by_method) + [{"method": "Reseller balance", "total": income["topups"]}]
    return render_template("acct_summary.html", chart=chart, table=table, income=income, spent=spent,
                           by_cat=by_cat, by_method=by_method, start=start, end=end)


# ===================================================================== dues
@route("/dues", module="accounting")
def dues():
    import mod_field
    import mod_ops
    where, params = mod_ops.dues_filter(request.args)      # the same filters choose who gets the reminder SMS
    cond = " WHERE " + " AND ".join(where)
    # what each one really owes: their own price (a reseller's price, taxes / fees) less their balance, plus unpaid
    # charges - the same amount their page and the bill collector show
    tot = q("SELECT COUNT(*) AS c, COALESCE(SUM(" + db.DUE_SQL + "), 0) AS amount FROM subscribers s "
            "LEFT JOIN plans p ON p.id = s.plan_id" + cond, params, one=True)
    pg = pager(tot["c"])
    rows = q("SELECT s.id, s.username, s.full_name, s.phone, s.area, s.expiry_date, p.label AS plan_label, p.price, "
             + db.DUE_SQL + " AS due, "
             "DATEDIFF(CURDATE(), s.expiry_date) AS days_over FROM subscribers s LEFT JOIN plans p "
             "ON p.id = s.plan_id" + cond + " ORDER BY s.expiry_date ASC, s.username LIMIT %s OFFSET %s",
             params + [pg["per"], pg["offset"]])
    plans = core.filter_plans(q("SELECT id, label FROM plans ORDER BY download_mbps, label"))
    keep = {k: v for k, v in request.args.items() if k != "page"}
    last = mod_field.last_calls([r["id"] for r in rows])
    for r in rows:
        r["code"] = core.sub_code(r["id"])
        r["last_call"] = last.get(r["id"])
    return render_template("dues.html", rows=rows, tot=tot, pg=pg, plans=plans, areas=core.area_names(), keep=keep,
                           outcomes=dict(mod_field.OUTCOMES), can_remind=core.can("sms", "edit"),
                           pay_ready=bool(mod_ops.pay_link(core.cfg(), 1)))
