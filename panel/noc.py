"""NOC service: router health every 30 seconds, Telegram alerts, and RADIUS disconnects.

Runs as the isp-panel-noc systemd service (one instance only), next to FreeRADIUS and the web panel but
independent of both: restarting the panel or this service never touches FreeRADIUS or a customer's session.

Every 30 seconds:
  * probes all routers at once (ThreadPoolExecutor), each with a 2-second limit for ping and for SNMP, so an
    offline router only costs those 2 seconds and never stops the round;
  * reads CPU %, RAM %, uptime and model over SNMP v2c (HOST-RESOURCES-MIB, which RouterOS supports) when a
    community is set, and counts live PPPoE sessions per router from radacct;
  * sends a Telegram message when a router stops answering for 3 rounds (90 s) or its CPU stays over the limit
    for 2 rounds, and again when it recovers;
  * sends RADIUS Disconnect-Requests (radclient) for sessions the panel queued (coa_queue, e.g. after renewing an
    expired customer) and for customers whose package ran out while they were online.

Each step catches its own errors: a dead router, a slow SNMP agent or a database restart skips that step for one
round, and the loop carries on.
"""
import re
import signal
import subprocess
import sys
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime

import alertlib
import core
import db
import radius
import snmplib

INTERVAL = 30          # seconds between rounds
PROBE_TIMEOUT = 2      # seconds per router, for ping and for each SNMP request
MAX_WORKERS = 32
DOWN_ROUNDS = 3        # rounds without an answer before "router down" is sent (90 s)
HOT_ROUNDS = 2         # rounds over the CPU limit before "high CPU" is sent
KICK_BATCH = 50        # disconnects per round at most, so a mass expiry cannot flood the routers
KICK_BACKOFF = 1800    # seconds before a disconnect that failed is tried again for the same session
RUNNING = True

OID_DESCR = "1.3.6.1.2.1.1.1.0"
OID_UPTIME = "1.3.6.1.2.1.1.3.0"              # hundredths of a second
OID_CPU = "1.3.6.1.2.1.25.3.3.1.2"            # hrProcessorLoad, one row per core
OID_ST_TYPE = "1.3.6.1.2.1.25.2.3.1.2"        # hrStorageType
OID_ST_SIZE = "1.3.6.1.2.1.25.2.3.1.5"
OID_ST_USED = "1.3.6.1.2.1.25.2.3.1.6"
HR_RAM = "1.3.6.1.2.1.25.2.1.2"
RTT_RE = re.compile(r"time[=<]([\d.]+)\s*ms")

_failed_kicks = {}     # radacctid -> time of the last failed disconnect


def stop(*_):
    global RUNNING
    RUNNING = False


def log(msg):
    print("%s %s" % (datetime.now().strftime("%H:%M:%S"), msg), flush=True)


# ===================================================================== probing
def ping(ip):
    """(answered, rtt_ms). answered is None when the ping command is missing."""
    try:
        r = subprocess.run(["ping", "-c", "1", "-W", str(PROBE_TIMEOUT), "-n", "--", ip],
                           capture_output=True, text=True, timeout=PROBE_TIMEOUT + 1)
    except FileNotFoundError:
        return None, None
    except subprocess.TimeoutExpired:
        return False, None
    m = RTT_RE.search(r.stdout or "")
    return r.returncode == 0, (float(m.group(1)) if m else None)


def snmp_read(ip, community, port):
    """CPU, RAM, uptime and model of a router. Raises snmplib.SnmpError when it does not answer."""
    c = snmplib.Snmp(ip, community, "v2c", port, PROBE_TIMEOUT, 0)
    try:
        ticks = c.get(OID_UPTIME)
        out = {"uptime_s": int(ticks) // 100 if isinstance(ticks, int) else None,
               "board": snmplib.text(c.get(OID_DESCR))[:160]}
        loads = [v for _, v in c.walk(OID_CPU, max_rows=256) if isinstance(v, int)]
        out["cpu_pct"] = round(sum(loads) / float(len(loads)), 1) if loads else None
        out["ram_pct"] = None
        for oid, kind in c.walk(OID_ST_TYPE, max_rows=64):
            if kind == HR_RAM:
                idx = oid[-1]
                size, used = c.get("%s.%d" % (OID_ST_SIZE, idx)), c.get("%s.%d" % (OID_ST_USED, idx))
                if isinstance(size, int) and isinstance(used, int) and size > 0:
                    out["ram_pct"] = round(100.0 * used / size, 1)
                break
        return out
    finally:
        c.close()


def probe(router, default_community):
    """Everything we can learn about one router within the time limit. Never raises."""
    res = {"reachable": False, "rtt_ms": None, "snmp_ok": False, "cpu_pct": None, "ram_pct": None,
           "uptime_s": None, "board": "", "error": ""}
    try:
        ok, rtt = ping(router["nasname"])
        res["rtt_ms"] = rtt
        community = (router.get("snmp_community") or default_community or "").strip()
        if community and ok is not False:
            try:
                res.update(snmp_read(router["nasname"], community, int(router.get("snmp_port") or 161)))
                res["snmp_ok"] = True
            except snmplib.SnmpError as exc:
                res["error"] = str(exc)[:255]
        elif community and ok is False:
            res["error"] = "No ping reply"
        res["reachable"] = bool(ok) or res["snmp_ok"]
        if ok is None and not community:
            res["error"] = "ping is not installed and no SNMP community is set"
    except Exception as exc:          # one odd router must never stop the others
        res["error"] = ("probe failed: %s" % exc)[:255]
    return res


def probe_all(routers, default_community):
    if not routers:
        return {}
    pool = ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(routers)))
    try:
        futures = {pool.submit(probe, r, default_community): r["id"] for r in routers}
        # 2 s ping + up to a few 2 s SNMP requests; anything slower than this counts as no answer this round
        done, _ = wait(futures, timeout=PROBE_TIMEOUT * 6)
        out = {}
        for f, rid in futures.items():
            out[rid] = f.result() if f in done else {"reachable": False, "error": "no answer within the time limit"}
        return out
    finally:
        pool.shutdown(wait=False)


# ===================================================================== health round
def interim_wait(s):
    """Seconds after a restart before its silent sessions are judged dead: one interim interval (Settings) + 2 minutes."""
    try:
        interim = int(s.get("interim_interval") or 600)
    except (TypeError, ValueError):
        interim = 600
    return max(interim, 60) + 120


def close_reboot_sessions(cur, nasip, uptime, wait):
    """Accounting rows this router left open from before its last start (now - SNMP uptime) that have sent nothing since
    that start for longer than `wait` seconds: the sessions died with the restart, so close them (as at their last
    update) and their customers can log in again. Only for a start within the last day.
    SNMP uptime (sysUpTime) also goes back to 0 when only the router's SNMP service restarts: live sessions keep sending
    interim updates then, so their last update is after that start and they are never closed. Returns rows closed."""
    if uptime is None or uptime >= 86400 or uptime < wait:
        return 0
    # found with a plain read (no locks on live rows), then closed by primary key only when there are any
    cur.execute("SELECT radacctid FROM radacct WHERE nasipaddress = %s AND acctstoptime IS NULL "
                "AND acctstarttime < NOW() - INTERVAL %s SECOND "
                "AND COALESCE(acctupdatetime, acctstarttime) < NOW() - INTERVAL %s SECOND LIMIT 5000", (nasip, uptime, uptime))
    ids = [r["radacctid"] for r in cur.fetchall()]
    if not ids:
        return 0
    cur.execute("UPDATE radacct SET acctstoptime = COALESCE(acctupdatetime, acctstarttime), acctterminatecause = 'NAS-Reboot' "
                "WHERE radacctid IN (" + ",".join(["%s"] * len(ids)) + ") AND acctstoptime IS NULL "
                "AND COALESCE(acctupdatetime, acctstarttime) < NOW() - INTERVAL %s SECOND", ids + [uptime])
    return cur.rowcount


def health_round(conn, cur, s):
    cur.execute("SELECT id, shortname, nasname, snmp_community, snmp_port FROM nas ORDER BY id LIMIT 500")
    routers = cur.fetchall()
    cur.execute("SELECT nasipaddress AS ip, COUNT(DISTINCT username) AS c FROM radacct WHERE acctstoptime IS NULL GROUP BY nasipaddress")
    ppp = {r["ip"]: int(r["c"]) for r in cur.fetchall()}
    cur.execute("SELECT * FROM nas_health")
    prev = {r["nas_id"]: r for r in cur.fetchall()}
    conn.commit()        # end the read snapshot before the slow part

    results = probe_all(routers, s.get("noc_snmp_community", ""))
    wait = interim_wait(s)
    try:
        limit = float(s.get("noc_cpu_alert") or 85)
    except ValueError:
        limit = 85.0
    alerts = []
    for r in routers:
        res, p = results.get(r["id"], {}), prev.get(r["id"]) or {}
        label = "%s (%s)" % (r["shortname"] or r["nasname"], r["nasname"])
        up = bool(res.get("reachable"))
        fails = 0 if up else int(p.get("fails") or 0) + 1
        cpu = res.get("cpu_pct")
        hot = int(p.get("hot") or 0) + 1 if (cpu is not None and cpu > limit) else 0
        down_alerted, cpu_alerted = int(p.get("down_alerted") or 0), int(p.get("cpu_alerted") or 0)
        if fails >= DOWN_ROUNDS and not down_alerted:
            down_alerted = 1
            alerts.append("🔴 Router OFFLINE: %s. No answer for %d seconds (%s)." % (label, fails * INTERVAL, res.get("error") or "no reply"))
        elif up and down_alerted:
            down_alerted = 0
            alerts.append("✅ Router back online: %s." % label)
        if hot >= HOT_ROUNDS and not cpu_alerted:
            cpu_alerted = 1
            alerts.append("🔥 High CPU on %s: %.0f%% (limit %.0f%%). %d PPPoE sessions." % (label, cpu, limit, ppp.get(r["nasname"], 0)))
        elif cpu_alerted and cpu is not None and cpu < limit - 10:
            cpu_alerted = 0
            alerts.append("✅ CPU back to normal on %s: %.0f%%." % (label, cpu))
        uptime = res.get("uptime_s")
        reboot_closed = close_reboot_sessions(cur, r["nasname"], uptime, wait) or None
        if reboot_closed:
            log("%s restarted: closed %d dead session(s) it had before" % (label, reboot_closed))
            alerts.append("🔁 Router restarted: %s. %d dead session(s) closed, so its customers can log in again at once."
                          % (label, reboot_closed))
        cur.execute(
            "INSERT INTO nas_health (nas_id, checked_at, reachable, rtt_ms, snmp_ok, cpu_pct, ram_pct, uptime_s, board, pppoe, "
            "error, fails, hot, down_alerted, cpu_alerted, boot_at) VALUES (%s, NOW(), %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, "
            "%s, %s, %s, IF(%s IS NULL, NULL, NOW() - INTERVAL %s SECOND)) "
            "ON DUPLICATE KEY UPDATE checked_at = NOW(), reachable = VALUES(reachable), rtt_ms = VALUES(rtt_ms), "
            "boot_at = COALESCE(VALUES(boot_at), boot_at), "
            "reboot_closed = IF(%s IS NULL, reboot_closed, %s), rebooted_at = IF(%s IS NULL, rebooted_at, NOW()), "
            "snmp_ok = VALUES(snmp_ok), cpu_pct = VALUES(cpu_pct), ram_pct = VALUES(ram_pct), uptime_s = VALUES(uptime_s), "
            "board = IF(VALUES(board) = '', board, VALUES(board)), pppoe = VALUES(pppoe), error = VALUES(error), "
            "fails = VALUES(fails), hot = VALUES(hot), down_alerted = VALUES(down_alerted), cpu_alerted = VALUES(cpu_alerted)",
            (r["id"], 1 if up else 0, res.get("rtt_ms"), 1 if res.get("snmp_ok") else 0, cpu, res.get("ram_pct"),
             res.get("uptime_s"), res.get("board") or "", ppp.get(r["nasname"], 0), (res.get("error") or "")[:255],
             fails, hot, down_alerted, cpu_alerted, uptime, uptime or 0,
             reboot_closed, reboot_closed or 0, reboot_closed))
        # the Routers page shows the same state; "down" only after the same 3 rounds, so one lost reply does not flap it
        if up or fails >= DOWN_ROUNDS:
            cur.execute("UPDATE nas SET last_status = %s, last_checked = NOW() WHERE id = %s", ("up" if up else "down", r["id"]))
    if routers:
        cur.execute("DELETE FROM nas_health WHERE nas_id NOT IN (%s)" % ",".join(["%s"] * len(routers)), [r["id"] for r in routers])
    else:
        cur.execute("DELETE FROM nas_health")
    cur.execute("INSERT INTO settings (skey, svalue) VALUES ('noc_heartbeat', %s) "
                "ON DUPLICATE KEY UPDATE svalue = VALUES(svalue)", (datetime.now().strftime("%Y-%m-%d %H:%M:%S"),))
    conn.commit()
    down = {r["nasname"] for r in routers if not results.get(r["id"], {}).get("reachable")}
    if alerts and s.get("al_noc", "1") == "1" and s.get("tg_on") == "1":
        ok, err = alertlib.send(s, "📡 %s\n%s" % (s.get("isp_name") or "RADIUS panel", "\n".join(alerts)))
        log("telegram: %d alert(s) %s" % (len(alerts), "sent" if ok else "NOT sent: " + err))
    return down


# ===================================================================== disconnects
def _disconnect(row, secret, port):
    try:
        return radius.disconnect_session(row["nasipaddress"], secret, port, row["username"], row["acctsessionid"], row["framedipaddress"])
    except Exception as exc:
        return False, "radclient failed: %s" % exc


# When an account ends, exactly as FreeRADIUS's Expiration sees it (radius.sync_subscriber): the subscriber's own time,
# else the package's fixed time, else the END of the day (23:59:59). A grace period runs to the end of its day.
END_MOMENT = radius.END_MOMENT        # one definition, shared with maintenance.py

_failed_loaded = False


def _load_failed(cur):
    """N-15: the back-off of failed kicks is kept in the table coa_failed as well, so a restart of this service does not forget it.
    Read once per start (the in-memory dict is the working copy). A database without the table yet is tried again next round."""
    global _failed_loaded
    if _failed_loaded:
        return
    try:
        cur.execute("SELECT radacctid, UNIX_TIMESTAMP(failed_at) AS t FROM coa_failed WHERE failed_at > NOW() - INTERVAL %s SECOND", (KICK_BACKOFF,))
        for r in cur.fetchall():
            _failed_kicks.setdefault(int(r["radacctid"]), float(r["t"]))
        _failed_loaded = True
    except Exception as exc:                                  # noqa: BLE001 - the table may not exist yet
        log("coa: back-off table not readable (%s); the back-off is kept in memory only" % str(exc)[:80])


def _save_failed(cur, failed_ids, ok_ids):
    try:
        for rid in failed_ids:
            cur.execute("REPLACE INTO coa_failed (radacctid, failed_at) VALUES (%s, NOW())", (rid,))
        if ok_ids:
            cur.execute("DELETE FROM coa_failed WHERE radacctid IN (%s)" % ", ".join(["%s"] * len(ok_ids)), list(ok_ids))
        cur.execute("DELETE FROM coa_failed WHERE failed_at < NOW() - INTERVAL %s SECOND", (KICK_BACKOFF * 2,))
    except Exception as exc:                                  # noqa: BLE001
        log("coa: back-off not saved (%s)" % str(exc)[:80])


def coa_round(conn, cur, s, down_routers):
    """Send queued disconnects and drop sessions of customers whose package ran out. Returns (sent, failed)."""
    _load_failed(cur)
    port = int(s.get("coa_port") or 3799)
    cur.execute("SELECT nasname, secret FROM nas WHERE coa_enabled = 1")
    secrets = {r["nasname"]: r["secret"] for r in cur.fetchall()}
    todo = []

    # 1) asked for by the panel (renewal of an expired customer, ...)
    # newest first: a row that is waiting for a router to come back must never hold up a fresh one (a payment's
    # reconnect); the waiting ones are picked up whenever a round has room
    cur.execute("SELECT id, username, reason FROM coa_queue ORDER BY id DESC LIMIT %s", (KICK_BATCH,))
    queued = cur.fetchall()
    qmap = {}        # queue id -> the live sessions it asked to kick (empty when the customer is already offline)
    for qrow in queued:
        cur.execute("SELECT radacctid, username, nasipaddress, acctsessionid, framedipaddress FROM radacct "
                    "WHERE username = %s AND acctstoptime IS NULL", (qrow["username"],))
        rows = cur.fetchall()
        qmap[qrow["id"]] = [r["radacctid"] for r in rows]
        todo += [dict(r, why=qrow["reason"] or "queued", qid=qrow["id"]) for r in rows]
    # N-15: a disconnect that waited too long (Settings > Software, default 24 hours) is dropped (the customer has long reconnected or been seen
    # to), but not silently: each one is written to the CoA log with the reason
    try:
        hours = max(1, min(720, int(s.get("coa_queue_max_hours") or 24)))
    except (TypeError, ValueError):
        hours = 24
    cur.execute("SELECT id, username, reason FROM coa_queue WHERE created_at < NOW() - INTERVAL %s HOUR ORDER BY id LIMIT 500", (hours,))
    stale = cur.fetchall()
    if stale:
        for st in stale:
            radius.log_coa(cur, st["username"], "", False, "dropped: waited over %d hour(s) and was never sent (%s)" % (hours, st["reason"] or "queued"), "noc", s.get("coa_log", "1"))
        cur.execute("DELETE FROM coa_queue WHERE id IN (%s)" % ", ".join(["%s"] * len(stale)), [st["id"] for st in stale])
        log("coa: %d queued disconnect(s) dropped after %d hour(s)" % (len(stale), hours))

    # 2) package ran out while online: the session started before the Expiration moment, so FreeRADIUS never saw it end.
    #    A customer moved into an "expired" policy reconnects into that policy; others are refused at the next login.
    if s.get("auto_kick_expired", "1") == "1" and len(todo) < KICK_BATCH:
        cur.execute(
            "SELECT ra.radacctid, ra.username, ra.nasipaddress, ra.acctsessionid, ra.framedipaddress FROM radacct ra "
            "JOIN subscribers s ON s.username = ra.username LEFT JOIN plans p ON p.id = s.plan_id "
            "WHERE ra.acctstoptime IS NULL AND s.status = 'active' AND s.expiry_date IS NOT NULL "
            "AND " + END_MOMENT + " <= NOW() AND ra.acctstarttime < " + END_MOMENT + " "
            "ORDER BY ra.radacctid LIMIT %s", (KICK_BATCH * 2,))
        todo += [dict(r, why="expired") for r in cur.fetchall()]
        # rewrite their RADIUS rows first: the reconnect then lands in the expired policy / notice page at once,
        # instead of being refused until the next maintenance run
        for uname in sorted({r["username"] for r in todo if r["why"] == "expired"}):
            radius.resync_username(cur, uname)
    conn.commit()

    now, seen, jobs = time.time(), set(), []
    for r in todo:
        if r["radacctid"] in seen or len(jobs) >= KICK_BATCH:
            continue
        seen.add(r["radacctid"])
        if now - _failed_kicks.get(r["radacctid"], 0) < KICK_BACKOFF:
            continue                      # tried recently and the router refused: do not hammer it
        if r["nasipaddress"] in down_routers or not secrets.get(r["nasipaddress"]):
            continue                      # router offline, or CoA switched off for it
        jobs.append(r)
    # Queue rows for customers who are already offline have nothing to kick: clear them now, so they do not sit
    # in the queue (KICK_BATCH rows a round) and take the room of rows that still have a session to kick.
    _empty = [qid for qid, aids in qmap.items() if not aids]
    if _empty:
        cur.execute("DELETE FROM coa_queue WHERE id IN (%s)" % ", ".join(["%s"] * len(_empty)), _empty)
        conn.commit()
    if not jobs:
        return 0, 0
    with ThreadPoolExecutor(max_workers=min(16, len(jobs))) as pool:
        results = list(pool.map(lambda r: _disconnect(r, secrets[r["nasipaddress"]], port), jobs))
    sent = failed = 0
    _bad_ids, _good_ids = [], []
    for r, (ok, msg) in zip(jobs, results):
        radius.log_coa(cur, r["username"], r["nasipaddress"], ok, "%s: %s" % (r["why"], msg), "noc", s.get("coa_log", "1"))
        if ok:
            sent += 1
            _failed_kicks.pop(r["radacctid"], None)
            _good_ids.append(r["radacctid"])
        else:
            failed += 1
            _failed_kicks[r["radacctid"]] = now
            _bad_ids.append(r["radacctid"])
    _save_failed(cur, _bad_ids, _good_ids)
    # A queue row is cleared only once the kick it asked for was actually sent (or there was no live session left
    # to kick). A router that was down or did not answer, or a session skipped this round, keeps its row
    # and is tried again next round, so a disconnect is never silently lost. Rows older than a day were cleared above.
    # A Disconnect-NAK means the router has no such session (an accounting row left open): nothing is left to kick,
    # so it counts as done too; retrying it all day would only fill the queue
    sent_ids = {r["radacctid"] for r, (ok, msg) in zip(jobs, results) if ok or "session already gone" in (msg or "")}
    done = [qid for qid, aids in qmap.items() if not aids or all(a in sent_ids for a in aids)]
    if done:
        cur.execute("DELETE FROM coa_queue WHERE id IN (%s)" % ", ".join(["%s"] * len(done)), done)
    for k in [k for k, t in _failed_kicks.items() if now - t > KICK_BACKOFF * 2]:
        del _failed_kicks[k]
    conn.commit()
    return sent, failed


# ===================================================================== loop
def one_round():
    conn = db.connect()
    try:
        cur = conn.cursor()
        s = db.load_settings(cur)
        core.apply_timezone(s.get("timezone"))     # log lines and the heartbeat use the panel's Local Timezone too
        conn.commit()
        down = set()
        try:
            down = health_round(conn, cur, s)
        except Exception:
            conn.rollback()
            log("health round failed:\n" + traceback.format_exc(limit=3))
        try:
            sent, failed = coa_round(conn, cur, s, down)
            if sent or failed:
                log("disconnects: %d sent, %d failed" % (sent, failed))
        except Exception:
            conn.rollback()
            log("disconnect round failed:\n" + traceback.format_exc(limit=3))
    finally:
        try:
            conn.close()
        except Exception:
            pass


def traffic_loop():
    """PON port traffic and the OLT alarm rules every INTERVAL seconds on their own thread and database connection,
    so slow OLTs never delay the router checks above (and a router problem never stops traffic graphs or alarms)."""
    import oltalarms
    import pontraffic
    while RUNNING:
        started = time.monotonic()
        conn = None
        try:
            conn = db.connect()
            cur = conn.cursor()
            s = db.load_settings(cur)
            try:
                pontraffic.run_round(conn, cur, s)
                conn.commit()
            except Exception:
                conn.rollback()
                log("PON traffic round failed:\n" + traceback.format_exc(limit=3))
            opened, closed = oltalarms.run(conn, cur, s)
            if opened or closed:
                log("OLT alarms: %d opened, %d recovered" % (opened, closed))
        except Exception:
            log("OLT alarm round failed:\n" + traceback.format_exc(limit=3))
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
        while RUNNING and time.monotonic() - started < INTERVAL:
            time.sleep(0.5)


def main():
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    log("NOC service started (every %d s, %d s per router)" % (INTERVAL, PROBE_TIMEOUT))
    import threading
    threading.Thread(target=traffic_loop, name="pon-traffic", daemon=True).start()
    while RUNNING:
        started = time.monotonic()
        try:
            one_round()
        except Exception:          # the database is down or restarting: wait for the next round
            log("round skipped:\n" + traceback.format_exc(limit=2))
        while RUNNING and time.monotonic() - started < INTERVAL:
            time.sleep(0.5)
    log("NOC service stopped")


if __name__ == "__main__":
    sys.exit(main())
