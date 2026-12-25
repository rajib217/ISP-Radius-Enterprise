"""Customer Baki, and the list of renewals a seller paid for twice.

  /baki                   what customers owe the reseller / sub-reseller / retailer who put in the money their balance lacked for
                          a renewal by hand (mod_subs.add_due). A seller sees their own list, the administrator every seller's.
  /baki/<id>/received     the customer paid (part of) it back to the seller by hand. Nothing else in the panel moves: the seller
                          already paid the company, and this cash is theirs.
  /double-charges         administrator only, read only: renewals by hand from before 2026-12-25 that were taken from the seller
                          although they had already paid the same money in as the customer's balance. Nothing is refunded here.
"""
import io
from datetime import timedelta

from flask import Response, abort, flash, g, redirect, render_template, request, url_for

import core
from core import audit, commit, get_db, q, route, x

LIST_CAP = 5000


def allowed():
    return g.me["role"] == "admin" or g.me["role"] in core.SELLER_ROLES


def owed(sid):
    """What this customer still owes the signed-in seller (the administrator: any seller)."""
    if not allowed():
        return 0.0
    sql, args = "SELECT COALESCE(SUM(amount - received), 0) AS t FROM seller_dues WHERE subscriber_id = %s AND closed_at IS NULL AND voided_at IS NULL", [sid]
    if g.me["role"] != "admin":
        sql += " AND seller_id = %s"
        args.append(g.me["id"])
    return round(float(q(sql, args, one=True)["t"] or 0), 2)


@route("/baki")
def baki():
    if not allowed():
        abort(403)
    f = {"q": (request.args.get("q") or "").strip()[:64], "seller": (request.args.get("seller") or "").strip()[:64],
         "state": request.args.get("state") if request.args.get("state") in ("paid", "all") else ""}
    where, args = ["d.voided_at IS NULL"], []
    if g.me["role"] != "admin":
        where.append("d.seller_id = %s")
        args.append(g.me["id"])
    elif f["seller"]:
        where.append("a.username = %s")
        args.append(f["seller"])
    if f["state"] != "all":
        where.append("d.closed_at IS %sNULL" % ("NOT " if f["state"] == "paid" else ""))
    if f["q"]:
        like = "%" + f["q"].replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        where.append("(d.username LIKE %s OR s.full_name LIKE %s OR s.phone LIKE %s)")
        args += [like] * 3
    frm = ("FROM seller_dues d LEFT JOIN panel_admins a ON a.id = d.seller_id LEFT JOIN subscribers s ON s.id = d.subscriber_id WHERE "
           + " AND ".join(where))
    tot = q("SELECT COUNT(*) AS c, COALESCE(SUM(IF(d.closed_at IS NULL, d.amount - d.received, 0)), 0) AS owed " + frm, args, one=True)
    pg = core.pager(tot["c"])
    rows = q("SELECT d.*, a.username AS seller, s.id AS live_id, s.full_name, s.phone " + frm + " ORDER BY d.id DESC LIMIT %s OFFSET %s",
             args + [pg["per"], pg["offset"]])
    sellers = q("SELECT DISTINCT a.username FROM seller_dues d JOIN panel_admins a ON a.id = d.seller_id ORDER BY a.username") if g.me["role"] == "admin" else []
    return render_template("baki.html", rows=rows, tot=tot, pg=pg, f=f, sellers=sellers, keep={k: v for k, v in request.args.items() if k != "page" and v})


@route("/baki/<int:did>/received", methods=["POST"])
@core.money_retry
@core.idempotent("baki_received", target=lambda k: k["did"], immediate=True)
def baki_received(did):
    if not allowed():
        abort(403)
    d = q("SELECT * FROM seller_dues WHERE id = %s FOR UPDATE", (did,), one=True) or abort(404)
    if g.me["role"] != "admin" and d["seller_id"] != g.me["id"]:
        abort(403)
    back = redirect(core.safe_next(request.form.get("next")) or url_for("baki"))
    left = round(float(d["amount"]) - float(d["received"]), 2)
    if d["voided_at"] or d["closed_at"]:
        get_db().rollback()
        flash("This one is already closed.", "warn")
        return back
    try:
        amount = round(float(request.form.get("amount") or 0), 2)
    except ValueError:
        amount = 0
    if not 0 < amount <= left:
        get_db().rollback()
        flash("Enter an amount above 0 and not above the %.2f still owed." % left, "error")
        return back
    done = amount >= left
    x("UPDATE seller_dues SET received = received + %s, closed_at = IF(%s, NOW(), NULL), closed_by = %s WHERE id = %s",
      (amount, 1 if done else 0, g.me["username"] if done else "", did))
    audit("baki_received", d["username"], "%.2f of %.2f (renewal payment #%d)" % (amount, float(d["amount"]), d["payment_id"]))
    commit()
    flash("%.2f received from %s. %s" % (amount, d["username"], "Nothing is owed for that renewal any more." if done else "%.2f is still owed." % (left - amount)), "success")
    return back


# ===================================================================== renewals taken from the seller twice (old rule)
def double_charges():
    """Every renewal by hand (not void) whose package price was taken from the seller although some or all of what the customer
    paid came out of a balance that seller had already paid in. `back` is that part: with today's rule the seller would be better
    off by exactly this much. Worked out from the ledgers; assumes a renewal used the seller's money before any other."""
    pays = q("SELECT p.id, p.subscriber_id, p.username, p.paid_at, p.amount, p.cost, p.from_balance, p.received_by, p.payer_id, a.username AS seller "
             "FROM payments_live p JOIN panel_admins a ON a.id = p.payer_id WHERE p.from_balance > 0 AND p.cost > 0 AND p.cost_paid = 1 "
             "ORDER BY p.id")
    if not pays:
        return []
    by_sub = {}
    for p in pays:
        by_sub.setdefault(p["subscriber_id"], []).append(p)
    sellers = {r["username"] for r in q("SELECT username FROM panel_admins WHERE role IN (%s)" % ",".join(["%s"] * len(core.SELLER_ROLES)), core.SELLER_ROLES)}
    ids, out = sorted(i for i in by_sub if i), []
    for k in range(0, len(ids), 500):
        part = ids[k:k + 500]
        lines = {}
        for r in q("SELECT id, subscriber_id, amount, balance_after, kind, note, created_by, created_at, sms_id, collection_id, seller_id FROM sub_ledger "
                   "WHERE subscriber_id IN (%s) ORDER BY id" % ",".join(["%s"] * len(part)), part):
            lines.setdefault(r["subscriber_id"], []).append(r)
        for sid in part:
            out += _doubles(by_sub[sid], lines.get(sid, ()), sellers)
    return sorted(out, key=lambda r: -r["id"])


def _doubles(pays, lines, sellers):
    pool, out, todo = 0.0, [], list(pays)
    for r in lines:
        amount, note = round(float(r["amount"] or 0), 2), r["note"] or ""
        if amount < 0 and r["kind"] != "reversal":
            used = round(min(pool, -amount), 2)
            pool -= used
            # the debit and its payment are written in one transaction, seconds apart at most
            hit = next((p for p in todo if round(float(p["from_balance"]), 2) == -amount
                        and abs(p["paid_at"] - r["created_at"]) <= timedelta(seconds=10)), None)
            if hit:
                todo.remove(hit)
                if used > 0:
                    out.append(dict(hit, back=used))
        elif r["kind"] == "reversal":
            pool += amount
        elif r["sms_id"] or r["collection_id"] or note.startswith(("Extra from activation payment", "Collected by ", "Correction ", "Void ", "Reverted ")):
            pass
        elif r["seller_id"] if r["seller_id"] is not None else r["created_by"] in sellers:
            pool += amount
        pool = round(min(max(pool, 0.0), max(float(r["balance_after"] or 0), 0.0)), 2)
    return out


def _double_page():
    rows = double_charges()
    name = (request.args.get("seller") or "").strip()[:64]
    per = {}
    for r in rows:
        t = per.setdefault(r["seller"], {"seller": r["seller"], "n": 0, "back": 0.0})
        t["n"] += 1
        t["back"] = round(t["back"] + r["back"], 2)
    return [r for r in rows if not name or r["seller"] == name], sorted(per.values(), key=lambda t: -t["back"]), name


@route("/double-charges")
@core.admin_required
def double_charge_list():
    rows, per, name = _double_page()
    return render_template("double_charges.html", rows=rows[:LIST_CAP], n=len(rows), total=round(sum(r["back"] for r in rows), 2), per=per, name=name)


@route("/double-charges.csv")
@core.admin_required
def double_charge_csv():
    rows, _per, name = _double_page()
    clean = lambda v: str(v or "").lstrip("=+-@")
    buf = io.StringIO()
    w = core.csv_writer(buf)
    w.writerow(["payment", "date", "seller", "customer", "customer_paid", "from_balance", "seller_paid_again", "to_give_back", "renewed_by"])
    for r in rows:
        w.writerow([r["id"], r["paid_at"], clean(r["seller"]), clean(r["username"]), "%.2f" % float(r["amount"]), "%.2f" % float(r["from_balance"]),
                    "%.2f" % float(r["cost"]), "%.2f" % r["back"], clean(r["received_by"])])
    audit("export", "double charges", "%d rows%s" % (len(rows), ", " + name if name else ""))
    commit()
    return Response("\ufeff" + buf.getvalue(), mimetype="text/csv", headers={"Content-Disposition": "attachment; filename=double-charges.csv"})
