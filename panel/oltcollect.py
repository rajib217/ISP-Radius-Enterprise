"""SNMP collector for OLTs: system information, health (uptime, CPU, memory, temperature), PON port discovery and
whether the OLT still answers. The ONU list itself is read by oltsync.poll.

Which OIDs are read comes from oltprofiles (one map per vendor and PON type). Safety rules:
  * read-only: only GET / GETNEXT / GETBULK are sent (snmplib has no SET);
  * bounded: every table walk stops at MAX_ROWS, and one OLT gets at most BUDGET_S seconds before the optional
    reads are skipped, so one slow OLT cannot hold up the others;
  * replies are matched by request id on a connected socket, numbers are range-checked, text is stripped of
    control characters and cut to the column size before it is stored;
  * credentials stay encrypted in the database and are decrypted only in memory (oltsync.cfg_of);
  * an OLT counts as down after DOWN_AFTER failed checks in a row, so one lost packet raises no alarm.
Nothing here needs Flask: the web panel and the maintenance job share it.
"""
import re
import time
from datetime import datetime

import oltprofiles as P
import oltsync
import snmplib

MAX_ROWS = 2000
BUDGET_S = 90
DOWN_AFTER = 2
_CTRL = re.compile(r"[\x00-\x1f\x7f]+")
LIMITS = {"cpu": (0, 100), "mem": (0, 100), "temp": (-40, 150)}
OVERRIDE = {"cpu": "oid_cpu", "mem": "oid_mem", "temp": "oid_olt_temp"}


def clean(value, size):
    """Text for storage: bytes decoded as UTF-8 (bad bytes replaced), control characters removed, cut to size."""
    if isinstance(value, (bytes, bytearray)):
        value = bytes(value).decode("utf-8", "replace")
    return _CTRL.sub(" ", snmplib.text(value)).strip()[:size]


def _key(suffix):
    return ".".join(str(a) for a in suffix)[:32]


class _Run:
    def __init__(self, client):
        self.c, self.deadline, self.warnings = client, time.monotonic() + BUDGET_S, []

    def walk(self, oid):
        """{index suffix: value} under oid; {} when the OLT does not have it."""
        if time.monotonic() > self.deadline:
            if not any("time limit" in w for w in self.warnings):
                self.warnings.append("Some readings were skipped: the OLT answered too slowly (time limit %d s)."
                                     % BUDGET_S)
            return {}
        base = snmplib.parse_oid(oid)
        try:
            return {o[len(base):]: v for o, v in self.c.walk(oid, max_rows=MAX_ROWS)}
        except snmplib.SnmpError:
            return {}

    def get(self, oid):
        try:
            return self.c.get(oid)
        except snmplib.SnmpError:
            return None


def _health(run, prof, cfg):
    """Busiest board's CPU and memory, hottest sensor. None = the OLT (or its profile) does not report it."""
    out = {}
    for key in ("cpu", "mem", "temp"):
        spec = prof.get(key)
        custom = (cfg.get(OVERRIDE[key]) or "").strip()
        if custom:
            lo, hi = LIMITS[key]
            spec = P.metric(custom, lo=lo, hi=hi, src="custom OID")
        if not spec:
            out[key] = None
            continue
        rows = run.walk(spec["oid"])
        if not rows:                               # a scalar such as ...x.0 has nothing under it
            v = run.get(spec["oid"])
            rows = {(): v} if v is not None else {}
        vals = [r for r in (P.reading(spec, v) for v in rows.values()) if r is not None]
        out[key] = max(vals) if vals else None
    return out


_OWN_IF = re.compile(r"(?i)^[gx]?e?pon\s*0/0*(\d+)(?:\s|$)")   # VSOL "GPON0/1 ..." -> PON 1 (not "GPON01ONU1")


def _nat(text):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", text)]


def _pons(run, prof):
    p = prof["pon"]
    ports, descr = {}, None

    def if_descr():
        nonlocal descr
        if descr is None:
            descr = {o[-1]: clean(v, 64) for o, v in run.walk(P.IF_DESCR).items() if len(o) == 1}
        return descr

    def port(key, if_index=None, name=""):
        return ports.setdefault(key, {"key": key, "if_index": if_index, "name": name, "status": "unknown",
                                      "onu_total": None, "onu_online": None, "onu_offline": None, "tx": None,
                                      "temp": None})

    if p.get("list"):
        for suffix, v in run.walk(p["list"]).items():
            if p["index"] == "own":
                port(_key(suffix), None, clean(v, 64))
            elif len(suffix) == 1:
                port(_key(suffix), suffix[0], if_descr().get(suffix[0], ""))
    else:
        rx = re.compile(p["names_re"])
        oper = {o[-1]: v for o, v in run.walk(P.IF_OPER).items() if len(o) == 1}
        for idx, name in if_descr().items():
            if rx.search(name):
                port(str(idx), idx, name)["status"] = {1: "up", 2: "down"}.get(oper.get(idx), "unknown")

    if p["index"] == "own" and ports:
        for idx, name in if_descr().items():
            m = _OWN_IF.search(name)
            if m and str(int(m.group(1))) in ports and ports[str(int(m.group(1)))]["if_index"] is None:
                ports[str(int(m.group(1)))]["if_index"] = idx

    if p.get("status"):
        oid, values = p["status"]
        for suffix, v in run.walk(oid).items():
            k, n = _key(suffix), P.number(v)
            if k in ports and n is not None:
                ports[k]["status"] = values.get(int(n), "unknown")

    for col in ("onu_total", "onu_online", "onu_offline", "tx", "temp"):
        spec = p.get(col)
        if not spec:
            continue
        for suffix, v in run.walk(spec["oid"]).items():
            k = _key(suffix)
            if k not in ports:
                if col in ("tx", "temp"):
                    continue                       # optics tables also list uplink ports: PON ports only
                port(k, None, "PON index %s" % k)
            ports[k][col] = P.reading(spec, v)

    out = []
    for r in ports.values():
        if r["onu_total"] is None and r["onu_online"] is not None and r["onu_offline"] is not None:
            r["onu_total"] = int(r["onu_online"] + r["onu_offline"])
        for k in ("onu_total", "onu_online"):
            r[k] = int(r[k]) if r[k] is not None else None
        r["name"] = r["name"] or "PON %s" % r["key"]
        out.append(r)
    return sorted(out, key=lambda r: _nat(r["name"]))


def collect(device, cfg, pons=True):
    """Read one OLT. Returns {"ok", "error", "system", "health", "pons" (None when not read), "warnings", "at"}.
    Never raises for SNMP trouble: an OLT that does not answer comes back with ok False and the reason."""
    res = {"ok": False, "error": "", "system": {}, "health": {}, "pons": None, "warnings": [],
           "at": datetime.now().replace(microsecond=0)}
    prof = P.for_olt(cfg.get("vendor"), cfg.get("pon_type"))
    try:
        c = oltsync.client(device, cfg)
    except snmplib.SnmpError as exc:
        res["error"] = str(exc)
        return res
    try:
        try:
            descr = c.get(P.SYSTEM["descr"])
        except snmplib.SnmpError as exc:
            res["error"] = str(exc)
            return res
        run = _Run(c)
        up = run.get(P.SYSTEM["uptime"])
        res["system"] = {"descr": clean(descr, 255), "name": clean(run.get(P.SYSTEM["name"]), 128),
                         "location": clean(run.get(P.SYSTEM["location"]), 128),
                         "object_id": clean(run.get(P.SYSTEM["object_id"]), 64),
                         "uptime_s": up // 100 if isinstance(up, int) and up >= 0 else None}
        res["ok"] = True
        want, seen = cfg.get("vendor"), P.vendor_of(res["system"]["object_id"])
        if want in P.ENTERPRISE and res["system"]["object_id"] and seen != want:
            run.warnings.append("This OLT identifies as %s (sysObjectID %s), not %s, so the %s OIDs may not apply. "
                                "Check the vendor on the edit page."
                                % (P.VENDOR_NAMES.get(seen, "another brand"), res["system"]["object_id"],
                                   P.VENDOR_NAMES[want], P.VENDOR_NAMES[want]))
        res["health"] = _health(run, prof, cfg)
        if pons:
            res["pons"] = _pons(run, prof)
        res["warnings"] = run.warnings
    finally:
        c.close()
    return res


def save(cur, olt_id, res):
    """Store a collect() result and track reachability. Returns (change, since): change is "down" when the OLT has
    just been confirmed unreachable, "up" when it answers again after being down (since = when it went down)."""
    now = res["at"]
    cur.execute("SELECT fail_count, fail_since, down_since FROM olt_snmp WHERE device_id = %s", (olt_id,))
    row = cur.fetchone() or {"fail_count": 0, "fail_since": None, "down_since": None}
    if res["ok"]:
        s, h = res["system"], res["health"]
        cur.execute("UPDATE olt_snmp SET sys_name = %s, sys_descr = %s, sys_object = %s, sys_location = %s, "
                    "uptime_s = %s, cpu_pct = %s, mem_pct = %s, olt_temp_c = %s, health_at = %s, checked_at = %s, "
                    "health_msg = %s, fail_count = 0, fail_since = NULL, down_since = NULL WHERE device_id = %s",
                    (s["name"], s["descr"], s["object_id"], s["location"], s["uptime_s"], h.get("cpu"), h.get("mem"),
                     h.get("temp"), now, now, "; ".join(res["warnings"])[:255], olt_id))
        cur.execute("UPDATE net_devices SET last_status = 'up', last_checked = %s WHERE id = %s", (now, olt_id))
        if res["pons"]:                            # a read that found nothing keeps the ports already known
            for r in res["pons"]:
                cur.execute("INSERT INTO olt_pon_ports (olt_id, pon_key, if_index, name, status, onu_total, onu_online, "
                            "tx_dbm, temp_c, last_seen) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                            "ON DUPLICATE KEY UPDATE if_index = VALUES(if_index), name = VALUES(name), "
                            "status = VALUES(status), onu_total = VALUES(onu_total), onu_online = VALUES(onu_online), "
                            "tx_dbm = VALUES(tx_dbm), temp_c = VALUES(temp_c), last_seen = VALUES(last_seen)",
                            (olt_id, r["key"], r["if_index"], r["name"][:64], r["status"], r["onu_total"],
                             r["onu_online"], r["tx"], r["temp"], now))
            cur.execute("DELETE FROM olt_pon_ports WHERE olt_id = %s AND last_seen < %s", (olt_id, now))
        if row["down_since"]:
            cur.execute("INSERT INTO olt_events (olt_id, ts, kind, msg) VALUES (%s, %s, 'up', %s)",
                        (olt_id, now, "Answers SNMP again"))
            return "up", row["down_since"]
        return None, None
    fails = (row["fail_count"] or 0) + 1
    since = row["fail_since"] or now
    cur.execute("UPDATE olt_snmp SET fail_count = %s, fail_since = %s, checked_at = %s, health_msg = %s "
                "WHERE device_id = %s", (fails, since, now, res["error"][:255], olt_id))
    cur.execute("UPDATE net_devices SET last_status = 'down', last_checked = %s WHERE id = %s", (now, olt_id))
    if fails >= DOWN_AFTER and not row["down_since"]:
        cur.execute("UPDATE olt_snmp SET down_since = %s WHERE device_id = %s", (since, olt_id))
        cur.execute("INSERT INTO olt_events (olt_id, ts, kind, msg) VALUES (%s, %s, 'down', %s)",
                    (olt_id, since, res["error"][:255]))
        return "down", since
    return None, None


def duration(seconds):
    seconds = max(int(seconds or 0), 0)
    d, h, m = seconds // 86400, seconds % 86400 // 3600, seconds % 3600 // 60
    return "%dd %dh" % (d, h) if d else ("%dh %dm" % (h, m) if h else "%dm" % max(m, 1))


def alert_text(olt, res, change, since):
    label = "%s (%s)" % (olt["name"], olt["ip"])
    if change == "down":
        return "🔴 OLT DOWN: %s does not answer SNMP. %s" % (label, res["error"][:200])
    return "✅ OLT back up: %s answers SNMP again after %s." % (label, duration((res["at"] - since).total_seconds()))
