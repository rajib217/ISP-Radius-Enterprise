"""PON port traffic from SNMP interface counters.

Every round (30 s from the NOC service, or 5 minutes from the maintenance job when the NOC service is not
running) the octet counters of each known PON port are read with one GET per OLT (IF-MIB, by the port's ifIndex)
and turned into bits per second from the counter difference and the time between the two readings:

  * 64-bit counters (ifHCInOctets / ifHCOutOctets) are used whenever the OLT has them; SNMP v1 or an OLT without
    IF-MIB's ifXTable falls back to the 32-bit ifInOctets / ifOutOctets.
  * A 32-bit counter that went down has wrapped once (2^32 added). A 64-bit counter that went down was reset.
  * No rate is made across an OLT restart (sysUpTime went back), an interface counter reset
    (ifCounterDiscontinuityTime changed), a change between 32- and 64-bit counters, a gap of more than 15 minutes,
    or a result faster than the port can carry: the reading only becomes the new starting point.
  * 32-bit counters wrap after 4 GiB, which a busy GPON port moves in about 14 seconds, so a second wrap within
    one interval cannot be seen: those ports are marked so the page can say so.

Direction: on an OLT PON port "out" is what the OLT sends to the ONUs (customers' download), "in" is upload.
Utilization is measured against the PON line rate of the port's PON type (GPON 2.488 / 1.244 Gbit/s ...), since
OLTs often report a meaningless ifSpeed for PON ports; other ports use ifHighSpeed / ifSpeed.
Nothing here needs Flask: noc.py, maintenance.py and the tests share it.
"""
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import oltsync
import snmplib

HC_IN, HC_OUT = "1.3.6.1.2.1.31.1.1.1.6", "1.3.6.1.2.1.31.1.1.1.10"
IN32, OUT32 = "1.3.6.1.2.1.2.2.1.10", "1.3.6.1.2.1.2.2.1.16"
OPER, DISC = "1.3.6.1.2.1.2.2.1.8", "1.3.6.1.2.1.31.1.1.1.19"
HIGH_SPEED, SPEED = "1.3.6.1.2.1.31.1.1.1.15", "1.3.6.1.2.1.2.2.1.5"
UPTIME = "1.3.6.1.2.1.1.3.0"
WRAP32 = 2 ** 32
MAX_GAP = 900                     # seconds: older starting points are not trusted
SPIKE = 1.25                      # a rate above line rate x this is a glitch, not traffic
CHUNK = 24                        # OIDs per GET request
# PON line rates in bit/s: (downstream = OLT -> ONU, upstream)
CAPACITY = {"GPON": (2488320000, 1244160000), "EPON": (1000000000, 1000000000),
            "XGS-PON": (9953280000, 9953280000), "XG-PON": (9953280000, 2488320000)}
BUSY_FOR = 300                    # seconds over the threshold before an alert
CLEAR_BELOW = 10                  # percentage points under the threshold before "back to normal"


def rate(prev, cur, bits, cap):
    """Bits per second between two readings of one counter, or (None, reason).
    prev / cur: {"c": counter, "t": unix time, "up": sysUpTime ticks or None, "disc": discontinuity ticks or None,
    "bits": 32 or 64}. cap: the most the port can carry in bit/s (0 = unknown)."""
    if not prev or prev.get("c") is None or cur.get("c") is None:
        return None, "first reading"
    if prev.get("bits") != bits:
        return None, "counter type changed"
    dt = cur["t"] - prev["t"]
    if dt <= 0 or dt > MAX_GAP:
        return None, "gap"
    if cur.get("up") is not None and prev.get("up") is not None and cur["up"] < prev["up"]:
        return None, "OLT restarted"
    if cur.get("disc") is not None and prev.get("disc") is not None and cur["disc"] != prev["disc"]:
        return None, "interface counters reset"
    delta = cur["c"] - prev["c"]
    if delta < 0:
        if bits == 64:
            return None, "counter reset"
        delta += WRAP32
    bps = delta * 8.0 / dt
    if cap and bps > cap * SPIKE:
        return None, "faster than the port"
    return bps, ""


def capacity(pon_type, speed_bps):
    """(down, up) bit/s used for utilization."""
    if pon_type in CAPACITY:
        return CAPACITY[pon_type]
    return (speed_bps or 0, speed_bps or 0)


def read_olt(device, cfg, ports):
    """Read the counters of these PON ports (rows with if_index) from one OLT. Returns
    {"ok", "error", "t", "up", "bits", "ports": {pon id: {"in", "out", "oper", "disc", "speed"}}}."""
    res = {"ok": False, "error": "", "t": None, "up": None, "bits": 64, "ports": {}}
    cfg = dict(cfg, timeout=min(int(cfg.get("timeout") or 3), 3), retries=0)   # a slow OLT must not stall the round
    try:
        c = oltsync.client(device, cfg)
    except snmplib.SnmpError as exc:
        res["error"] = str(exc)
        return res
    try:
        bits = 32 if cfg.get("version") == "v1" else 64

        def ask(bits):
            cin, cout = (HC_IN, HC_OUT) if bits == 64 else (IN32, OUT32)
            oids = [UPTIME]
            for p in ports:
                i = p["if_index"]
                oids += ["%s.%d" % (cin, i), "%s.%d" % (cout, i), "%s.%d" % (OPER, i), "%s.%d" % (DISC, i),
                         "%s.%d" % (HIGH_SPEED, i), "%s.%d" % (SPEED, i)]
            got = {}
            for k in range(0, len(oids), CHUNK):
                got.update(c.get_many(oids[k:k + CHUNK]))
            return got, cin, cout
        got, cin, cout = ask(bits)
        if bits == 64 and ports and all(got.get("%s.%d" % (cin, p["if_index"])) is None for p in ports):
            bits = 32                              # no ifXTable: 32-bit counters
            got, cin, cout = ask(bits)
        res["t"] = time.time()
        up = got.get(UPTIME)
        res.update(ok=True, bits=bits, up=up if isinstance(up, int) else None)
        for p in ports:
            i = p["if_index"]
            v = lambda base: got.get("%s.%d" % (base, i))
            vin, vout, hs, sp = v(cin), v(cout), v(HIGH_SPEED), v(SPEED)
            speed = hs * 1000000 if isinstance(hs, int) and hs > 0 else (sp if isinstance(sp, int) and sp > 0 else 0)
            res["ports"][p["id"]] = {"in": vin if isinstance(vin, int) else None,
                                     "out": vout if isinstance(vout, int) else None,
                                     "oper": {1: "up", 2: "down"}.get(v(OPER), "unknown"),
                                     "disc": v(DISC) if isinstance(v(DISC), int) else None, "speed": speed}
    except snmplib.SnmpError as exc:
        res["ok"], res["error"] = False, str(exc)
    finally:
        c.close()
    return res


def _pct(bps, cap):
    return round(min(bps * 100.0 / cap, 999.9), 1) if bps is not None and cap else None


def record(cur, olt, ports, res, threshold=80):
    """Turn one read into rates, store them, keep the counter state, and track busy ports.
    Returns a list of alert texts (busy for BUSY_FOR seconds / back to normal)."""
    if not res["ok"]:
        return []
    now = datetime.fromtimestamp(res["t"]).replace(microsecond=0)
    alerts, samples = [], []
    for p in ports:
        r = res["ports"].get(p["id"])
        if not r:
            continue
        prev = {"bits": p["c_bits"], "t": p["c_ts"], "up": p["c_up"], "disc": p["c_disc"]}
        curr = {"bits": res["bits"], "t": res["t"], "up": res["up"], "disc": r["disc"]}
        down_cap, up_cap = capacity(olt.get("pon_type"), r["speed"])
        out_bps, why_out = rate(dict(prev, c=int(p["c_out"]) if p["c_out"] is not None else None),
                                dict(curr, c=r["out"]), res["bits"], down_cap)
        in_bps, why_in = rate(dict(prev, c=int(p["c_in"]) if p["c_in"] is not None else None),
                              dict(curr, c=r["in"]), res["bits"], up_cap)
        ok = out_bps is not None and in_bps is not None
        u_out, u_in = _pct(out_bps, down_cap), _pct(in_bps, up_cap)
        cur.execute("UPDATE olt_pon_ports SET c_in = %s, c_out = %s, c_ts = %s, c_up = %s, c_disc = %s, c_bits = %s, "
                    "speed_bps = %s, cap_down = %s, cap_up = %s, status = IF(%s = 'unknown', status, %s), "
                    "in_bps = IF(%s, %s, in_bps), out_bps = IF(%s, %s, out_bps), util_in = IF(%s, %s, util_in), "
                    "util_out = IF(%s, %s, util_out), traffic_at = IF(%s, %s, traffic_at), traffic_msg = %s "
                    "WHERE id = %s",
                    (r["in"], r["out"], res["t"], res["up"], r["disc"], res["bits"], r["speed"] or None, down_cap or None,
                     up_cap or None, r["oper"], r["oper"], ok, int(in_bps or 0), ok, int(out_bps or 0), ok, u_in, ok,
                     u_out, ok, now, "" if ok else (why_out or why_in)[:64], p["id"]))
        if not ok:
            continue
        samples.append((p["id"], now, int(in_bps), int(out_bps)))
        busy = max(u_out or 0, u_in or 0)
        if threshold and busy >= threshold:
            since = p["busy_since"] or now
            if not p["busy_since"]:
                cur.execute("UPDATE olt_pon_ports SET busy_since = %s WHERE id = %s", (now, p["id"]))
            if not p["busy_alerted"] and (now - since).total_seconds() >= BUSY_FOR:
                cur.execute("UPDATE olt_pon_ports SET busy_alerted = 1 WHERE id = %s", (p["id"],))
                way = "download" if (u_out or 0) >= (u_in or 0) else "upload"
                bps, cap = (out_bps, down_cap) if way == "download" else (in_bps, up_cap)
                msg = "%s %s %s%% (%s of %s) for %d+ minutes" % (p["name"], way, "%g" % busy, fmt_bps(bps),
                                                                fmt_bps(cap), BUSY_FOR // 60)
                cur.execute("INSERT INTO olt_events (olt_id, ts, kind, msg) VALUES (%s, %s, 'busy', %s)",
                            (olt["id"], now, msg[:255]))
                alerts.append("🟠 PON port busy: %s (%s): %s." % (olt["name"], olt["ip"], msg))
        elif p["busy_since"] and (not threshold or busy < threshold - CLEAR_BELOW):
            cur.execute("UPDATE olt_pon_ports SET busy_since = NULL, busy_alerted = 0 WHERE id = %s", (p["id"],))
            if p["busy_alerted"]:
                cur.execute("INSERT INTO olt_events (olt_id, ts, kind, msg) VALUES (%s, %s, 'normal', %s)",
                            (olt["id"], now, "%s back under %d%%" % (p["name"], threshold)))
                alerts.append("✅ PON port back to normal: %s (%s): %s at %g%%." % (olt["name"], olt["ip"], p["name"], busy))
    if samples:
        cur.executemany("INSERT INTO pon_traffic (pon_id, ts, in_bps, out_bps) VALUES (%s, %s, %s, %s) "
                        "ON DUPLICATE KEY UPDATE in_bps = VALUES(in_bps), out_bps = VALUES(out_bps)", samples)
    return alerts


def fmt_bps(v):
    v, units = float(v or 0), ["bps", "Kbps", "Mbps", "Gbps", "Tbps"]
    i = 0
    while v >= 1000 and i < len(units) - 1:
        v /= 1000
        i += 1
    return ("%.0f" if i == 0 or v >= 100 else "%.1f" if v >= 10 else "%.2f") % v + " " + units[i]


def targets(cur):
    """OLTs read automatically that are not down, with their PON ports that have an ifIndex."""
    cur.execute("SELECT d.*, s.* FROM net_devices d JOIN olt_snmp s ON s.device_id = d.id "
                "WHERE d.kind = 'olt' AND s.auto_poll = 1 AND s.down_since IS NULL LIMIT 40")
    olts = cur.fetchall()
    if not olts:
        return []
    cur.execute("SELECT * FROM olt_pon_ports WHERE if_index IS NOT NULL AND olt_id IN (%s)"
                % ",".join(["%s"] * len(olts)), [o["id"] for o in olts])
    by = {}
    for p in cur.fetchall():
        by.setdefault(p["olt_id"], []).append(p)
    return [(o, by[o["id"]]) for o in olts if by.get(o["id"])]


def run_round(conn, cur, s):
    """One sampling round over every OLT (in parallel, at most 8 at a time). Returns how many ports got a rate.
    Busy ports are tracked (busy_since, the OLT history); the alarm engine turns them into alarms."""
    work = targets(cur)
    if not work:
        return 0
    try:
        threshold = max(min(int(s.get("pon_util_pct") or 80), 100), 0)
    except ValueError:
        threshold = 80
    with ThreadPoolExecutor(max_workers=min(len(work), 8)) as pool:
        reads = list(pool.map(lambda w: read_olt({"id": w[0]["id"], "ip": w[0]["ip"]}, oltsync.cfg_of(w[0]), w[1]), work))
    alerts, n = [], 0
    for (olt, ports), res in zip(work, reads):
        alerts += record(cur, olt, ports, res, threshold)
        n += sum(1 for p in ports if res["ok"] and p["id"] in res["ports"])
        conn.commit()
    return n                       # notifications: the "High PON traffic" alarm (oltalarms) sends them


def rollup(cur):
    """Average / peak per 5 minutes and per hour, so long ranges stay fast and raw samples can be dropped early."""
    cur.execute("INSERT INTO pon_traffic_5m (pon_id, ts, in_avg, out_avg, in_max, out_max) "
                "SELECT pon_id, FROM_UNIXTIME(FLOOR(UNIX_TIMESTAMP(ts) / 300) * 300) AS b, AVG(in_bps), AVG(out_bps), "
                "MAX(in_bps), MAX(out_bps) FROM pon_traffic WHERE ts >= NOW() - INTERVAL 20 MINUTE GROUP BY pon_id, b "
                "ON DUPLICATE KEY UPDATE in_avg = VALUES(in_avg), out_avg = VALUES(out_avg), in_max = VALUES(in_max), "
                "out_max = VALUES(out_max)")
    cur.execute("INSERT INTO pon_traffic_1h (pon_id, ts, in_avg, out_avg, in_max, out_max) "
                "SELECT pon_id, FROM_UNIXTIME(FLOOR(UNIX_TIMESTAMP(ts) / 3600) * 3600) AS b, AVG(in_avg), AVG(out_avg), "
                "MAX(in_max), MAX(out_max) FROM pon_traffic_5m WHERE ts >= NOW() - INTERVAL 2 HOUR GROUP BY pon_id, b "
                "ON DUPLICATE KEY UPDATE in_avg = VALUES(in_avg), out_avg = VALUES(out_avg), in_max = VALUES(in_max), "
                "out_max = VALUES(out_max)")


def cleanup(cur):
    cur.execute("DELETE FROM pon_traffic WHERE ts < NOW() - INTERVAL 3 DAY")
    cur.execute("DELETE FROM pon_traffic_5m WHERE ts < NOW() - INTERVAL 35 DAY")
    cur.execute("DELETE FROM pon_traffic_1h WHERE ts < NOW() - INTERVAL 400 DAY")


# graph ranges: (seconds back, table, label format)
RANGES = {"10m": (600, "raw", "%H:%M:%S"), "1h": (3600, "raw", "%H:%M"), "6h": (21600, "5m", "%H:%M"),
          "24h": (86400, "5m", "%H:%M"), "7d": (604800, "1h", "%d %b %H:%M"), "30d": (2592000, "1h", "%d %b")}


def series(cur, pon_id, span, cap_down=None, cap_up=None):
    """Chart data for one PON port: download / upload bit/s and utilization %, oldest first."""
    back, table, fmt = RANGES.get(span, RANGES["1h"])
    since = datetime.now() - timedelta(seconds=back)
    if table == "raw":
        cur.execute("SELECT ts, in_bps AS i, out_bps AS o FROM pon_traffic WHERE pon_id = %s AND ts >= %s ORDER BY ts",
                    (pon_id, since))
    else:
        cur.execute("SELECT ts, in_avg AS i, out_avg AS o FROM pon_traffic_%s WHERE pon_id = %s AND ts >= %s ORDER BY ts"
                    % (table, "%s", "%s"), (pon_id, since))
    rows = cur.fetchall()
    down = [float(r["o"] or 0) for r in rows]
    up = [float(r["i"] or 0) for r in rows]
    return {"labels": [r["ts"].strftime(fmt) for r in rows], "stamps": [r["ts"].strftime("%d %b %Y %H:%M:%S") for r in rows],
            "down": down, "up": up,
            "util_down": [_pct(v, cap_down) or 0 for v in down] if cap_down else [],
            "util_up": [_pct(v, cap_up) or 0 for v in up] if cap_up else []}
