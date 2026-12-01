"""Network > Alarms: open OLT / PON / ONU alarms (live), acknowledgement, history, and the alarm rule settings.
The alarms themselves are opened and closed by oltalarms.py in the background workers."""
import json
import re
from datetime import datetime

from flask import flash, g, jsonify, redirect, render_template, request, url_for

import core
import db
import oltalarms
from core import admin_required, audit, commit, get_db, pager, q, route, x

PHONE_RE = re.compile(r"^\+?\d{8,15}$")


def _filters(args, history=False):
    """WHERE parts for the alarm list: open (or cleared) alarms this person may see, with the page's filters."""
    where, params = ["a.open_key IS %s NULL" % ("" if history else "NOT")], []
    sc, sp = core.olt_scope("d")
    if sc or sp:
        where.append("a.olt_id IN (SELECT d.id FROM net_devices d WHERE d.kind = 'olt'%s)" % sc)
        params += sp
    if args.get("severity") in oltalarms.SEV_RANK:
        where.append("a.severity = %s")
        params.append(args["severity"])
    if args.get("rule") in oltalarms.RULES:
        where.append("a.rule = %s")
        params.append(args["rule"])
    if args.get("olt", "").isdigit():
        where.append("a.olt_id = %s")
        params.append(int(args["olt"]))
    if args.get("ack") == "no":
        where.append("a.ack_at IS NULL")
    elif args.get("ack") == "yes":
        where.append("a.ack_at IS NOT NULL")
    text = args.get("q", "").strip()[:64]
    if text:
        where.append("a.message LIKE %s")
        params.append("%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
    return " WHERE " + " AND ".join(where), params


def _counts():
    sc, sp = core.olt_scope("d")
    scope = (" AND a.olt_id IN (SELECT d.id FROM net_devices d WHERE d.kind = 'olt'%s)" % sc) if (sc or sp) else ""
    r = q("SELECT COUNT(*) AS total, COALESCE(SUM(a.severity = 'critical'), 0) AS critical, "
          "COALESCE(SUM(a.severity = 'warning'), 0) AS warning, COALESCE(SUM(a.severity = 'info'), 0) AS info, "
          "COALESCE(SUM(a.ack_at IS NULL), 0) AS unacked FROM olt_alarms a WHERE a.open_key IS NOT NULL" + scope,
          sp, one=True)
    return {k: int(r[k]) for k in ("total", "critical", "warning", "info", "unacked")}


_ORDER = "FIELD(a.severity, 'critical', 'warning', 'info'), a.raised_at DESC"
_COLS = ("SELECT a.*, d.name AS olt_name FROM olt_alarms a LEFT JOIN net_devices d ON d.id = a.olt_id")


def _row(a, now, labels):
    end = a["cleared_at"] or now
    return {"id": a["id"], "severity": a["severity"], "rule": a["rule"], "rule_label": labels.get(a["rule"], a["rule"]),
            "message": a["message"], "value": a["value"], "olt": a["olt_name"] or "", "olt_id": a["olt_id"],
            "onu_id": a["onu_id"], "pon_id": a["pon_id"],
            "raised": a["raised_at"].strftime("%Y-%m-%d %H:%M:%S"), "for": _dur((end - a["raised_at"]).total_seconds()),
            "cleared": a["cleared_at"].strftime("%Y-%m-%d %H:%M:%S") if a["cleared_at"] else None,
            "ack_by": a["ack_by"] or None, "ack_at": a["ack_at"].strftime("%Y-%m-%d %H:%M") if a["ack_at"] else None,
            "ack_note": a["ack_note"] or ""}


def _dur(seconds):
    import oltcollect
    return oltcollect.duration(seconds)


def _labels():
    return {k: v[0] for k, v in oltalarms.RULES.items()}


@route("/alarms", module="network")
def alarms():
    history = request.args.get("view") == "history"
    cond, params = _filters(request.args, history)
    total = q("SELECT COUNT(*) AS c FROM olt_alarms a" + cond, params, one=True)["c"]
    pg = pager(total)
    rows = q(_COLS + cond + " ORDER BY " + ("a.cleared_at DESC" if history else _ORDER) + " LIMIT %s OFFSET %s",
             params + [pg["per"], pg["offset"]])
    now, labels = datetime.now(), _labels()
    sc, sp = core.olt_scope("d")
    olts = q("SELECT d.id, d.name FROM net_devices d WHERE d.kind = 'olt'" + sc + " ORDER BY d.name", sp)
    keep = {k: v for k, v in request.args.items() if k != "page"}
    return render_template("alarms.html", rows=[_row(a, now, labels) for a in rows], pg=pg, keep=keep, history=history,
                           counts=_counts(), severities=oltalarms.SEVERITIES, rules=[(k, labels[k]) for k in oltalarms.ORDER],
                           olts=olts)


@route("/api/alarms", module="network")
def api_alarms():
    """Open alarms (same filters as the page, at most 200) and the counters; the page asks every 30 seconds."""
    cond, params = _filters(request.args)
    rows = q(_COLS + cond + " ORDER BY " + _ORDER + " LIMIT 200", params)
    now, labels = datetime.now(), _labels()
    return jsonify(counts=_counts(), alarms=[_row(a, now, labels) for a in rows], time=now.strftime("%H:%M:%S"))


@route("/alarms/ack", module="network", methods=["POST"])
def alarm_ack():
    """Acknowledge one or more open alarms (somebody is on it). They stay open until the problem is gone."""
    ids = [int(i) for i in request.form.getlist("id") if i.isdigit()][:500]
    note = request.form.get("note", "").strip()[:255]
    back = core.safe_next(request.form.get("next")) or url_for("alarms")
    if not ids:
        flash("Choose the alarms to acknowledge.", "error")
        return redirect(back)
    cond, params = _filters({})
    mine = [r["id"] for r in q("SELECT a.id FROM olt_alarms a" + cond + " AND a.ack_at IS NULL AND a.id IN (%s)"
                                % ",".join(["%s"] * len(ids)), params + ids)]
    if mine:
        x("UPDATE olt_alarms SET ack_by = %s, ack_at = NOW(), ack_note = %s WHERE id IN (%s)"
          % ("%s", "%s", ",".join(["%s"] * len(mine))), [g.me["username"], note] + mine)
        audit("alarm_ack", "%d alarm(s)" % len(mine), note)
        commit()
    flash("%d alarm(s) acknowledged." % len(mine) if mine else "Nothing to acknowledge (already done or cleared).",
          "success" if mine else "warn")
    return redirect(back)


@route("/alarms/settings", methods=["GET", "POST"])
@admin_required
def alarm_settings():
    s = core.cfg()
    if request.method == "POST":
        f = request.form
        out = {}
        for key in oltalarms.ORDER:
            params = {}
            for (rk, pk), (lo, hi) in oltalarms.PARAM_LIMITS.items():
                if rk == key:
                    try:
                        params[pk] = max(min(int(f.get("%s_%s" % (key, pk), "")), hi), lo)
                    except ValueError:
                        params[pk] = oltalarms.RULES[key][2][pk]
            out[key] = {"on": f.get(key + "_on") == "1", "telegram": f.get(key + "_tg") == "1",
                        "sms": f.get(key + "_sms") == "1", "params": params,
                        "severity": f.get(key + "_sev") if f.get(key + "_sev") in oltalarms.SEV_RANK else oltalarms.RULES[key][1]}
        phones = [p.strip() for p in f.get("alarm_sms_to", "").replace(";", ",").split(",") if p.strip()]
        bad = [p for p in phones if not PHONE_RE.match(p)]
        if bad or len(phones) > 10:
            flash("SMS numbers: up to 10 phone numbers with digits only (%s)." % ", ".join(bad[:3]) if bad
                  else "SMS numbers: up to 10.", "error")
            return redirect(url_for("alarm_settings"))
        try:
            cool = max(min(int(f.get("alarm_cooldown_min") or 30), 1440), 0)
            cap = max(min(int(f.get("alarm_sms_hour") or 10), 200), 0)
        except ValueError:
            flash("Cool-down and SMS per hour are whole numbers.", "error")
            return redirect(url_for("alarm_settings"))
        with get_db().cursor() as cur:
            db.save_setting(cur, "alarm_rules", json.dumps(out, separators=(",", ":")))
            db.save_setting(cur, "pon_util_pct", out["pon_util"]["params"]["pct"])   # the traffic sampler's busy mark
            db.save_setting(cur, "alarm_sms_to", ", ".join(phones))
            db.save_setting(cur, "alarm_cooldown_min", cool)
            db.save_setting(cur, "alarm_sms_hour", cap)
            db.save_setting(cur, "alarm_notify_clear", "1" if f.get("alarm_notify_clear") == "1" else "0")
            db.save_setting(cur, "alarm_tg", "1" if f.get("alarm_tg") == "1" else "0")
        audit("alarm_settings_saved")
        commit()
        flash("Alarm settings saved. The next round (within 30 seconds) uses them.", "success")
        return redirect(url_for("alarm_settings"))
    return render_template("alarm_settings.html", s=s, rules=oltalarms.rules(s), order=oltalarms.ORDER,
                           severities=oltalarms.SEVERITIES, limits=oltalarms.PARAM_LIMITS,
                           tg_ready=bool(s.get("tg_on") == "1" and s.get("tg_token") and s.get("tg_chat")),
                           sms_ready=bool(s.get("sms_url")))
