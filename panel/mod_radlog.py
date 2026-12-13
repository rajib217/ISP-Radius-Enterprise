"""Logs > RADIUS logins: every login the RADIUS server answered, why it was refused, with filters and live updates.

radpostauth grows fast (a router retries a refused customer every few seconds), so nothing here counts all rows: the
list reads the newest ones from the authdate index and offers Newer / Older; live updates only ask for ids above the
last one shown.
"""
import re
from datetime import date, datetime, time, timedelta

from flask import abort, make_response, render_template, request

import core
from core import q, route

PER = (50, 100, 200)
LIVE_ROWS = 100
CSV_ROWS = 20000
# why a login was refused (the Reason filter); KIND_SQL and explain() below decide it the same way, in the same order
KINDS = [("password", "Wrong password"), ("expired", "Expired"), ("unknown", "Unknown user"),
         ("mac", "MAC mismatch"), ("online", "Already online"), ("off", "Suspended / internet disabled"),
         ("format", "Username not allowed"), ("nopass", "No password set"), ("other", "Other reason")]
_HEX = "REGEXP_REPLACE(UPPER(COALESCE(%s, '')), '[^0-9A-F]', '')"
_LOW = "LOWER(p.reason)"


def _has(*words):
    return "(" + " OR ".join(_LOW + " LIKE '%%" + w + "%%'" for w in words) + ")"     # %% = one % after pymysql


KIND_SQL = ("(CASE WHEN s.id IS NULL THEN 'unknown' WHEN TRIM(" + _LOW + ") LIKE 'rejected:%%' THEN 'format'"
            " WHEN " + _has("expired", "expiration") + " THEN 'expired'"
            " WHEN " + _HEX % "s.mac_bind" + " <> '' AND " + _HEX % "p.mac" + " <> '' AND "
            + _HEX % "s.mac_bind" + " <> " + _HEX % "p.mac" + " THEN 'mac'"
            " WHEN " + _has("multiple logins", "simultaneous") + " THEN 'online'"
            " WHEN s.status = 'suspended' OR s.net_disabled = 1 THEN 'off'"
            " WHEN " + _has('no "known good" password') + " THEN 'nopass'"
            " WHEN " + _has("password", "chap", "does not match", "incorrect") + " THEN 'password'"
            " WHEN IF(s.grace_until > s.expiry_date, s.grace_until, s.expiry_date) < DATE(p.authdate) THEN 'expired'"
            " WHEN " + _has("not found") + " THEN 'nopass' ELSE 'other' END)")
SELECT = ("SELECT p.id, p.username, p.reply, p.authdate, p.reason, p.nas_ip, p.mac, s.id AS sub_id, s.status, s.expiry_date, "
          "s.grace_until, s.mac_bind, s.net_disabled")
FROM = " FROM radpostauth p LEFT JOIN subscribers s ON s.username = p.username"


def _norm_mac(text):
    return re.sub(r"[^0-9A-F]", "", (text or "").upper())


def explain(r):
    """(kind, text, tone) for one row of SELECT: FreeRADIUS's own message when it is clear, and the customer's record
    to tell the common cases apart (MAC lock, expiry, suspension) when it is vague."""
    if r["reply"] == "Access-Accept":
        return "ok", "", "ok"
    raw = (r["reason"] or "").strip()
    low = raw.lower()
    if not r["sub_id"]:
        return "unknown", "Unknown user (not in the panel)", "bad"
    if low.startswith("rejected:"):
        return "format", "Username not allowed: " + raw[9:].strip()[:110], "bad"
    exp, grace = r["expiry_date"], r["grace_until"]
    if grace and exp and grace > exp:
        exp = grace
    bound, seen = _norm_mac(r["mac_bind"]), _norm_mac(r["mac"])
    if "expired" in low or "expiration" in low:
        return "expired", "Expired", "warn"
    if bound and seen and bound != seen:
        return "mac", "MAC mismatch (locked to %s)" % r["mac_bind"], "bad"
    if "multiple logins" in low or "simultaneous" in low:
        return "online", "Already online (device limit)", "warn"
    if r["status"] == "suspended" or r["net_disabled"]:
        return "off", "Suspended / internet disabled", "bad"
    if 'no "known good" password' in low:
        return "nopass", "No password set for this user", "bad"
    if any(k in low for k in ("password", "chap", "does not match", "incorrect")):
        return "password", "Wrong password", "bad"
    if exp and exp < (r["authdate"].date() if r["authdate"] else date.today()):
        return "expired", "Expired", "warn"
    if "not found" in low:
        return "nopass", "No password set for this user", "bad"
    return "other", raw[:120] or "Refused", "bad"


def _like(text):
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def filters():
    """(what is chosen, WHERE, params) from the page's own address; the CSV takes the same ones."""
    a = request.args
    start, end = core.date_range(0)
    f = {"from": start, "to": end, "q": (a.get("q") or "").strip()[:64],
         "result": a.get("result") if a.get("result") in ("accept", "reject") else "",
         "reason": a.get("reason") if a.get("reason") in dict(KINDS) else "",
         "nas": (a.get("nas") or "").strip()[:45], "view": "customer" if a.get("view") == "customer" else ""}
    if f["reason"]:
        f["result"] = "reject"               # a reason only exists on a refused login
    w = " WHERE p.authdate >= %s AND p.authdate < %s"
    args = [datetime.combine(start, time.min), datetime.combine(end + timedelta(days=1), time.min)]
    if f["q"]:
        likes = [f["q"]]
        mac = _norm_mac(f["q"])
        if len(mac) == 12 and len(re.sub(r"[\s:.\-]", "", f["q"])) == 12:      # a MAC typed in any style
            likes += [":".join(mac[i:i + 2] for i in range(0, 12, 2)), "-".join(mac[i:i + 2] for i in range(0, 12, 2)), mac]
        w += " AND (p.username LIKE %s" + " OR p.mac LIKE %s" * len(likes) + ")"
        args += [_like(f["q"])] + [_like(v) for v in likes]
    if f["result"]:
        w += " AND p.reply " + ("=" if f["result"] == "accept" else "<>") + " 'Access-Accept'"
    if f["nas"]:
        w += " AND p.nas_ip = %s"
        args.append(f["nas"])
    if f["reason"]:
        w += " AND " + KIND_SQL + " = %s"
        args.append(f["reason"])
    return f, w, args


def _finish(rows):
    names = {n["nasname"]: n["shortname"] for n in q("SELECT nasname, shortname FROM nas")}
    for r in rows:
        r["ok"] = r["reply"] == "Access-Accept"
        r["kind"], r["why"], r["tone"] = explain(r)
        r["router"] = names.get(r["nas_ip"]) or r["nas_ip"] or ""
    return rows


def _allowed(key):
    if core.my_downline() is not None or not core.can_fn(key):     # sellers would see other sellers' customers here
        abort(403)


@route("/logs/radius-logins", module="logs")
def radius_logins():
    _allowed("log.login")
    f, w, args = filters()
    last = int(q("SELECT COALESCE(MAX(id), 0) AS m FROM radpostauth", one=True)["m"])
    order = " ORDER BY p.authdate DESC, p.id DESC LIMIT %s"
    after = request.args.get("after", "")
    if after.isdigit():                       # live: only what came in since the page (or the last answer)
        rows = _finish(q(SELECT + FROM + w + " AND p.id > %s" + order, args + [int(after), LIVE_ROWS]))
        resp = make_response(render_template("_radius_login_rows.html", rows=rows, fresh=True))
        resp.headers["X-Last-Id"] = str(last)
        return resp
    per = request.args.get("per", type=int)
    per = per if per in PER else PER[0]
    page = core.page_number()
    cut = [per + 1, (page - 1) * per]
    if f["view"]:                             # one line per customer: how often they tried, and their last try
        tops = q("SELECT MAX(p.id) AS id, COUNT(*) AS n" + FROM + w +
                 " GROUP BY p.username ORDER BY n DESC, id DESC LIMIT %s OFFSET %s", args + cut)
        more = len(tops) > per
        tops = tops[:per]
        byid = {r["id"]: r for r in _finish(q(SELECT + FROM + " WHERE p.id IN (%s)" % ",".join(["%s"] * len(tops)),
                                              [t["id"] for t in tops]))} if tops else {}
        rows = [dict(byid[t["id"]], n=int(t["n"])) for t in tops if t["id"] in byid]
    else:
        rows = q(SELECT + FROM + w + order + " OFFSET %s", args + cut)
        more = len(rows) > per
        rows = _finish(rows[:per])
    keep = {k: v for k, v in request.args.items() if k != "page"}
    return render_template("radius_logins.html", rows=rows, f=f, per=per, pers=PER, page=page, more=more, keep=keep, kinds=KINDS,
                           routers=q("SELECT nasname, shortname FROM nas ORDER BY shortname"), last=last,
                           live=page == 1 and not f["view"] and f["to"] >= date.today(), today=date.today(), day=timedelta(days=1))


def csv_rows():
    """Logs > RADIUS logins > CSV (mod_extras.logs_export checks who may): the same filters, newest first."""
    _, w, args = filters()
    return [(r["authdate"], r["username"], "accepted" if r["ok"] else "refused", r["why"], r["router"], r["mac"])
            for r in _finish(q(SELECT + FROM + w + " ORDER BY p.authdate DESC, p.id DESC LIMIT %s", args + [CSV_ROWS]))]
