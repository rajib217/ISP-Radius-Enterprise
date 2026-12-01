"""OLT alarm engine: rules over what the collectors stored, one row per alarm, notifications without repeats.

How it works (state based, so it survives restarts and never double-counts):
  1. The collectors keep the current state in the database: OLT reachability / CPU / temperature (oltcollect),
     PON port status and busy time (oltcollect, pontraffic), ONU status / down cause / RX power (oltsync).
  2. evaluate() turns that state into the set of conditions that are true now, rule by rule, with the
     thresholds from Settings (alarm_rules). Values near a threshold use a margin to clear (hysteresis), so a reading
     that wobbles around the limit does not raise and clear every round.
  3. A condition that is new opens an alarm (one row; olt_alarms.open_key is UNIQUE while the alarm is open, so
     two workers can never open it twice). A condition that is gone closes its alarm: automatic recovery.
  4. Root cause first: ONUs of an OLT that is down, or on a PON port with a "many ONUs offline" alarm, get no
     alarm of their own.
  5. Notifications (Telegram, SMS through the panel's SMS gateway) go out once when an alarm opens and, if wanted,
     once when it clears. The same alarm re-opening within the cool-down is not sent again. Many alarms in one
     round become one Telegram message; SMS is capped per hour.
Nothing here needs Flask: the NOC service runs it every 30 seconds, the maintenance job every 5 minutes as a
fallback, and the web panel reads the same table.
"""
import json
from datetime import datetime, timedelta

SEVERITIES = [("critical", "Critical"), ("warning", "Warning"), ("info", "Information")]
SEV_RANK = {"critical": 0, "warning": 1, "info": 2}
ICON = {"critical": "🔴", "warning": "🟠", "info": "🔵"}

# rule key: (label, default severity, default params, default telegram, default sms, description)
RULES = {
    "olt_down": ("OLT unreachable", "critical", {}, True, True,
                 "The OLT stopped answering SNMP (2 failed checks in a row)."),
    "pon_down": ("PON port down", "critical", {}, True, True,
                 "A PON port that has ONUs reports link down."),
    "pon_mass": ("Many ONUs offline on one PON", "critical", {"min": 4, "pct": 50}, True, True,
                 "At least {min} ONUs and {pct}% of a PON port's ONUs are offline (fiber cut, splitter, power)."),
    "los": ("ONU LOS", "warning", {}, False, False,
            "An ONU is offline with loss of signal (no light: fiber or connector)."),
    "onu_rx": ("ONU low RX power", "warning", {"dbm": -27}, False, False,
               "An online ONU receives less than {dbm} dBm (clears 1 dB above)."),
    "olt_cpu": ("OLT high CPU", "warning", {"pct": 85}, True, False,
                "The busiest board of an OLT is at {pct}% CPU or more (clears 10 points lower)."),
    "olt_temp": ("OLT high temperature", "warning", {"c": 65}, True, False,
                 "The hottest sensor of an OLT is at {c} °C or more (clears 5 °C lower)."),
    "pon_util": ("High PON traffic", "warning", {"pct": 80}, True, False,
                 "A PON port has used {pct}% or more of its line rate for 5 minutes (clears 10 points lower)."),
    "dying_gasp": ("ONU Dying Gasp", "info", {}, False, False,
                   "An ONU went offline after reporting power loss (usually the customer's power)."),
    "onu_off": ("ONU offline", "info", {}, False, False,
                "An ONU is offline for another reason."),
}
ORDER = ["olt_down", "pon_down", "pon_mass", "los", "onu_rx", "olt_cpu", "olt_temp", "pon_util", "dying_gasp",
         "onu_off"]
PARAM_LIMITS = {("pon_mass", "min"): (2, 128), ("pon_mass", "pct"): (10, 100), ("onu_rx", "dbm"): (-40, -10),
                ("olt_cpu", "pct"): (30, 100), ("olt_temp", "c"): (30, 120), ("pon_util", "pct"): (10, 100)}
BUSY_FOR = 300
GROUP = "IF(o.pon_no <> '', CONCAT(o.slot_no, '/', o.pon_no), SUBSTRING_INDEX(o.pon_port, ':', 1))"


def rules(s):
    """Effective rule settings: defaults overlaid with Settings > OLT alarms (setting alarm_rules, JSON)."""
    try:
        saved = json.loads(s.get("alarm_rules") or "{}")
    except (TypeError, ValueError):
        saved = {}
    out = {}
    for key in ORDER:
        label, sev, params, tg, sms, _ = RULES[key]
        mine = saved.get(key) or {}
        p = dict(params)
        for k, v in (mine.get("params") or {}).items():
            if (key, k) in PARAM_LIMITS:
                lo, hi = PARAM_LIMITS[(key, k)]
                try:
                    p[k] = max(min(int(v), hi), lo)
                except (TypeError, ValueError):
                    pass
        if key == "pon_util" and "params" not in mine and s.get("pon_util_pct"):
            try:
                p["pct"] = int(s["pon_util_pct"])
            except ValueError:
                pass
        out[key] = {"key": key, "label": label, "on": bool(mine.get("on", True)),
                    "severity": mine.get("severity") if mine.get("severity") in SEV_RANK else sev,
                    "telegram": bool(mine.get("telegram", tg)), "sms": bool(mine.get("sms", sms)), "params": p,
                    "help": RULES[key][5].format(**p)}
    return out


def _cond(conds, key, rule, olt, msg, value="", pon_id=None, onu_id=None, pon=""):
    conds[key] = {"rule": rule, "olt_id": olt["id"] if olt else None, "olt_name": olt["name"] if olt else "",
                  "pon_id": pon_id, "onu_id": onu_id, "pon": pon[:64], "msg": msg[:255], "value": str(value)[:32]}


def conditions(cur, cfg, active):
    """{alarm key: condition} for everything that is wrong right now. `active` (keys of open alarms) only decides
    which side of a hysteresis margin applies."""
    conds = {}
    on = lambda r: cfg[r]["on"]
    cur.execute("SELECT d.id, d.name, d.ip, s.down_since, s.cpu_pct, s.olt_temp_c FROM net_devices d "
                "JOIN olt_snmp s ON s.device_id = d.id WHERE d.kind = 'olt' AND s.auto_poll = 1")
    olts = {o["id"]: o for o in cur.fetchall()}
    down = {i for i, o in olts.items() if o["down_since"]}
    for o in olts.values():
        if o["down_since"]:
            if on("olt_down"):
                _cond(conds, "olt_down:%d" % o["id"], "olt_down", o,
                      "%s (%s) does not answer SNMP since %s" % (o["name"], o["ip"], o["down_since"]))
            continue
        if on("olt_cpu") and o["cpu_pct"] is not None:
            k, lim = "olt_cpu:%d" % o["id"], cfg["olt_cpu"]["params"]["pct"]
            if float(o["cpu_pct"]) >= (lim - 10 if k in active else lim):
                _cond(conds, k, "olt_cpu", o, "%s CPU at %g%%" % (o["name"], float(o["cpu_pct"])), "%g%%" % float(o["cpu_pct"]))
        if on("olt_temp") and o["olt_temp_c"] is not None:
            k, lim = "olt_temp:%d" % o["id"], cfg["olt_temp"]["params"]["c"]
            if float(o["olt_temp_c"]) >= (lim - 5 if k in active else lim):
                _cond(conds, k, "olt_temp", o, "%s temperature %g °C" % (o["name"], float(o["olt_temp_c"])),
                      "%g °C" % float(o["olt_temp_c"]))
    live = [i for i in olts if i not in down]
    if not live:
        return conds
    marks = ",".join(["%s"] * len(live))

    # PON ports: down (only ports that have ONUs), busy
    cur.execute("SELECT * FROM olt_pon_ports WHERE olt_id IN (%s)" % marks, live)
    now = datetime.now()
    for p in cur.fetchall():
        o = olts[p["olt_id"]]
        if on("pon_down") and p["status"] == "down" and (p["onu_total"] or 0) > 0:
            _cond(conds, "pon_down:%d" % p["id"], "pon_down", o, "%s %s is down (%d ONUs)" % (o["name"], p["name"], p["onu_total"]),
                  pon_id=p["id"], pon=p["name"])
        if on("pon_util") and p["busy_since"] and (now - p["busy_since"]).total_seconds() >= BUSY_FOR:
            u = max(float(p["util_out"] or 0), float(p["util_in"] or 0))
            _cond(conds, "pon_util:%d" % p["id"], "pon_util", o, "%s %s at %g%% of its line rate" % (o["name"], p["name"], u),
                  "%g%%" % u, pon_id=p["id"], pon=p["name"])

    # many ONUs offline on one PON port (root cause for the ONUs on it)
    mass = set()
    if on("pon_mass"):
        mn, pct = cfg["pon_mass"]["params"]["min"], cfg["pon_mass"]["params"]["pct"]
        cur.execute("SELECT o.olt_id, %s AS grp, COUNT(*) AS total, SUM(o.status <> 'online') AS off, "
                    "SUM(o.status <> 'online' AND o.down_cause = 'los') AS los FROM onus o "
                    "WHERE o.source = 'snmp' AND o.olt_id IN (%s) GROUP BY o.olt_id, grp" % (GROUP, marks), live)
        for g in cur.fetchall():
            off, total = int(g["off"] or 0), int(g["total"] or 0)
            k = "pon_mass:%d:%s" % (g["olt_id"], g["grp"])
            need = (mn // 2 if k in active else mn), (pct - 10 if k in active else pct)
            if g["grp"] and off >= max(need[0], 1) and total and off * 100.0 / total >= need[1]:
                o = olts[g["olt_id"]]
                mass.add((g["olt_id"], g["grp"]))
                _cond(conds, k, "pon_mass", o, "%s PON %s: %d of %d ONUs offline%s" % (
                    o["name"], g["grp"], off, total, " (%d LOS)" % g["los"] if g["los"] else ""),
                    "%d/%d" % (off, total), pon=str(g["grp"]))

    # single ONUs: offline (LOS / Dying Gasp / other) and low RX power
    want = [r for r in ("los", "dying_gasp", "onu_off", "onu_rx") if on(r)]
    if want:
        thr = cfg["onu_rx"]["params"]["dbm"]
        cur.execute("SELECT o.id, o.olt_id, o.name, o.serial, o.mac, o.username, o.status, o.down_cause, o.rx_dbm, "
                    "%s AS grp FROM onus o WHERE o.source = 'snmp' AND o.olt_id IN (%s) "
                    "AND (o.status <> 'online' OR o.rx_dbm < %%s)" % (GROUP, marks), live + [thr + 1])
        for u in cur.fetchall():
            o = olts[u["olt_id"]]
            who = u["username"] or u["serial"] or u["mac"] or u["name"] or "#%d" % u["id"]
            if u["status"] != "online":
                if (u["olt_id"], u["grp"]) in mass:
                    continue                       # the PON alarm explains it
                rule = "los" if (u["status"] == "los" or u["down_cause"] == "los") else (
                    "dying_gasp" if u["down_cause"] == "dying_gasp" else "onu_off")
                if on(rule):
                    _cond(conds, "%s:%d" % (rule, u["id"]), rule, o, "ONU %s on %s PON %s: %s" % (
                        who, o["name"], u["grp"] or "?", RULES[rule][0].replace("ONU ", "")), onu_id=u["id"],
                        pon=str(u["grp"] or ""))
            elif on("onu_rx") and u["rx_dbm"] is not None:
                k, rx = "onu_rx:%d" % u["id"], float(u["rx_dbm"])
                if rx < (thr + 1 if k in active else thr):
                    _cond(conds, k, "onu_rx", o, "ONU %s on %s PON %s: RX %.2f dBm" % (who, o["name"], u["grp"] or "?", rx),
                          "%.2f dBm" % rx, onu_id=u["id"], pon=str(u["grp"] or ""))
    return conds


def evaluate(cur, s, now=None):
    """Open new alarms, keep open ones, close recovered ones. Returns (opened rows, closed rows). The caller commits."""
    now = (now or datetime.now()).replace(microsecond=0)
    cfg = rules(s)
    cur.execute("SELECT * FROM olt_alarms WHERE open_key IS NOT NULL")
    active = {a["open_key"]: a for a in cur.fetchall()}
    conds = conditions(cur, cfg, set(active))
    opened, closed = [], []
    for key, c in conds.items():
        if key in active:
            continue
        sev = cfg[c["rule"]]["severity"]
        cur.execute("INSERT IGNORE INTO olt_alarms (open_key, akey, rule, severity, olt_id, pon_id, onu_id, pon, message, "
                    "value, raised_at, last_seen) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (key, key, c["rule"], sev, c["olt_id"], c["pon_id"], c["onu_id"], c["pon"], c["msg"], c["value"], now, now))
        if cur.rowcount:
            opened.append(dict(c, id=cur.lastrowid, akey=key, severity=sev, raised_at=now))
    keep = [a["id"] for k, a in active.items() if k in conds]
    for i in range(0, len(keep), 500):
        part = keep[i:i + 500]
        cur.execute("UPDATE olt_alarms SET last_seen = %%s WHERE id IN (%s)" % ",".join(["%s"] * len(part)), [now] + part)
    for k, a in active.items():                    # update the text / value of open alarms (CPU 87% -> 91%)
        if k in conds and (conds[k]["msg"] != a["message"] or conds[k]["value"] != a["value"]):
            cur.execute("UPDATE olt_alarms SET message = %s, value = %s WHERE id = %s", (conds[k]["msg"], conds[k]["value"], a["id"]))
    for k, a in active.items():
        if k not in conds:
            cur.execute("UPDATE olt_alarms SET open_key = NULL, cleared_at = %s WHERE id = %s AND open_key IS NOT NULL",
                        (now, a["id"]))
            if cur.rowcount:
                closed.append(dict(a, cleared_at=now))
    return opened, closed


def _cooldown_hit(cur, akey, since, exclude):
    cur.execute("SELECT 1 FROM olt_alarms WHERE akey = %s AND notified_at >= %s AND id <> %s LIMIT 1", (akey, since, exclude))
    return cur.fetchone() is not None


def notify(cur, s, opened, closed, now=None):
    """Telegram / SMS for what evaluate() opened and closed, once each. Returns (telegram messages, SMS queued)."""
    now = now or datetime.now()
    cfg = rules(s)
    try:
        cool = max(int(s.get("alarm_cooldown_min") or 30), 0)
    except ValueError:
        cool = 30
    tg_on = s.get("tg_on") == "1" and s.get("tg_token") and s.get("tg_chat") and s.get("alarm_tg", "1") == "1"
    phones = [p.strip() for p in (s.get("alarm_sms_to") or "").replace(";", ",").split(",") if p.strip()][:10]
    tg_lines, sms = [], []
    for a in sorted(opened, key=lambda a: SEV_RANK.get(a["severity"], 3)):
        r = cfg.get(a["rule"])
        if not r or not (r["telegram"] or r["sms"]):
            continue
        if cool and _cooldown_hit(cur, a["akey"], now - timedelta(minutes=cool), a["id"]):
            continue                               # the same alarm flapped back: already told recently
        line = "%s %s: %s" % (ICON.get(a["severity"], ""), r["label"], a["msg"])
        sent = False
        if r["telegram"] and tg_on:
            tg_lines.append(line)
            sent = True
        if r["sms"] and phones:
            sms.append((a, "%s: %s" % (r["label"], a["msg"])))
            sent = True
        if sent:
            cur.execute("UPDATE olt_alarms SET notified_at = %s WHERE id = %s", (now, a["id"]))
    if s.get("alarm_notify_clear", "1") == "1":
        for a in closed:
            r = cfg.get(a["rule"])
            if a.get("notified_at") and r and r["telegram"] and tg_on:
                tg_lines.append("✅ Recovered: %s: %s" % (r["label"], a["message"]))
    sent_tg = 0
    if tg_lines:
        import alertlib
        head = "%s OLT alarms" % (s.get("isp_name") or "")
        chunks = [tg_lines[i:i + 25] for i in range(0, len(tg_lines), 25)][:4]
        for i, part in enumerate(chunks):
            extra = "\n…and %d more on the Alarms page." % (len(tg_lines) - 100) if i == len(chunks) - 1 and len(tg_lines) > 100 else ""
            ok, _ = alertlib.send(s, head.strip() + "\n" + "\n".join(part) + extra)
            sent_tg += bool(ok)
    queued = 0
    if sms and phones:
        try:
            cap = max(int(s.get("alarm_sms_hour") or 10), 0)
        except ValueError:
            cap = 10
        cur.execute("SELECT COUNT(*) AS n FROM outbox WHERE channel = 'sms' AND dedupe LIKE %s "
                    "AND created_at >= NOW() - INTERVAL 1 HOUR", ("oltalarm:%",))
        room = max(cap - int(cur.fetchone()["n"] or 0), 0)
        import msglib
        for a, text in sms:
            for ph in phones:
                if room <= 0:
                    break
                n = msglib.enqueue(cur, "sms", ph, text[:300], dedupe="oltalarm:%d:%s" % (a["id"], ph[-12:]), by="alarms")
                queued += n
                room -= n
    return sent_tg, queued


def run(conn, cur, s):
    """One worker round: evaluate, commit, notify, commit. Returns (opened, closed) counts."""
    opened, closed = evaluate(cur, s)
    conn.commit()
    if opened or closed:
        notify(cur, s, opened, closed)
        conn.commit()
    return len(opened), len(closed)


def cleanup(cur, days=180):
    cur.execute("DELETE FROM olt_alarms WHERE open_key IS NULL AND cleared_at < NOW() - INTERVAL %d DAY" % int(days))
