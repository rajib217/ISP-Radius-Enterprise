"""Runs every 5 minutes from a systemd timer.

  * records the number of online users (feeds the dashboard curve)
  * records total download / upload throughput and each session's rate (dashboard bandwidth chart)
  * sends Telegram alerts (router down, customers dropping, server load, FreeRADIUS, daily summary)
  * records CPU, RAM, disk and database size (Reports > Server; kept 180 days)
  * closes sessions that stopped sending updates (power cut, cable pulled)
  * once a day: trims login logs, archives old accounting rows, trims history
"""
import tracelog
import json
import os
import shutil
import sys
import time
from datetime import date, datetime, timedelta

import db
import msglib
import alertlib
import ticketlib
import oltcollect
import oltsync
import radius

BATCH = 20000
MAX_BATCHES = 100
TRAFFIC_KEEP_DAYS = 35


def session_rate(cur_row, prev):
    """(down_bps, up_bps) of one open session.

    Routers only send new counters at each interim update (Acct-Interim-Interval, 10 minutes by default), so the
    rate is the byte difference between the last two updates divided by the time between them. Between updates the
    previous rate is kept. A session seen for the first time gets its average since it started."""
    i, o, upd = int(cur_row["i"] or 0), int(cur_row["o"] or 0), cur_row["upd"]
    if prev is None:
        start = cur_row.get("start")
        secs = (upd - start).total_seconds() if upd and start else 0
        return (int(o * 8 / secs), int(i * 8 / secs)) if secs >= 60 else (0, 0)
    if upd and prev["upd"] and upd > prev["upd"]:
        secs = (upd - prev["upd"]).total_seconds()
        # a counter that went down means the router reset it: use the new value as the bytes for this interval
        d_out = o - prev["out_oct"] if o >= prev["out_oct"] else o
        d_in = i - prev["in_oct"] if i >= prev["in_oct"] else i
        return int(d_out * 8 / secs), int(d_in * 8 / secs)
    return int(prev["down_bps"]), int(prev["up_bps"])


def record_traffic(conn, cur):
    """Save every open session's current rate in traffic_last and the total in traffic_snapshots.
    Download = what the customer receives (Acct-Output-Octets); upload = Acct-Input-Octets."""
    cur.execute("SELECT radacctid, username, acctinputoctets AS i, acctoutputoctets AS o, acctstarttime AS start, "
                "COALESCE(acctupdatetime, acctstarttime) AS upd FROM radacct WHERE acctstoptime IS NULL")
    rows = cur.fetchall()
    cur.execute("SELECT radacctid, in_oct, out_oct, upd, down_bps, up_bps FROM traffic_last")
    prev = {r["radacctid"]: r for r in cur.fetchall()}
    out, down_total, up_total = [], 0, 0
    for r in rows:
        down, up = session_rate(r, prev.get(r["radacctid"]))
        down_total += down
        up_total += up
        out.append((r["radacctid"], (r["username"] or "")[:64], int(r["i"] or 0), int(r["o"] or 0), r["upd"], down, up))
    cur.execute("DELETE FROM traffic_last")
    for k in range(0, len(out), 2000):
        cur.executemany("INSERT INTO traffic_last (radacctid, username, in_oct, out_oct, upd, down_bps, up_bps) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s)", out[k:k + 2000])
    cur.execute("INSERT INTO traffic_snapshots (ts, down_bps, up_bps, sessions) VALUES (NOW(), %s, %s, %s) "
                "ON DUPLICATE KEY UPDATE down_bps = VALUES(down_bps), up_bps = VALUES(up_bps), sessions = VALUES(sessions)",
                (down_total, up_total, len(out)))
    cur.execute("DELETE FROM traffic_snapshots WHERE ts < NOW() - INTERVAL %s DAY", (TRAFFIC_KEEP_DAYS,))
    conn.commit()
    return down_total, up_total


def record_server_stats(cur):
    """One CPU / RAM / disk / database-size sample of this server (read from /proc, so no extra software is needed)."""
    def cpu_times():
        with open("/proc/stat") as fh:
            v = [int(x) for x in fh.readline().split()[1:9]]
        return sum(v), v[3] + v[4]               # total time, idle + iowait
    t1, i1 = cpu_times()
    time.sleep(1)
    t2, i2 = cpu_times()
    cpu = max(0.0, min(100.0, 100.0 * (1 - (i2 - i1) / (t2 - t1)))) if t2 > t1 else 0.0
    mem = {}
    with open("/proc/meminfo") as fh:
        for line in fh:
            k, _, v = line.partition(":")
            mem[k] = int(v.split()[0])
    total = mem["MemTotal"] // 1024
    used = (mem["MemTotal"] - mem.get("MemAvailable", mem.get("MemFree", 0))) // 1024
    disk = shutil.disk_usage("/")
    cur.execute("SELECT COALESCE(SUM(data_length + index_length), 0) AS b FROM information_schema.tables "
                "WHERE table_schema = DATABASE()")
    db_mb = int(cur.fetchone()["b"]) // 1048576
    cur.execute("INSERT INTO server_stats (ts, cpu_pct, load1, mem_used_mb, mem_total_mb, disk_used_gb, disk_total_gb, db_mb) "
                "VALUES (NOW(), %s, %s, %s, %s, %s, %s, %s) ON DUPLICATE KEY UPDATE cpu_pct = VALUES(cpu_pct), "
                "load1 = VALUES(load1), mem_used_mb = VALUES(mem_used_mb), mem_total_mb = VALUES(mem_total_mb), "
                "disk_used_gb = VALUES(disk_used_gb), disk_total_gb = VALUES(disk_total_gb), db_mb = VALUES(db_mb)",
                (round(cpu, 2), round(os.getloadavg()[0], 2), used, total,
                 round(disk.used / 2 ** 30, 2), round(disk.total / 2 ** 30, 2), db_mb))


def delete_in_batches(conn, cur, sql, args):
    total = 0
    for _ in range(MAX_BATCHES):
        cur.execute(sql + " LIMIT %d" % BATCH, args)
        n = cur.rowcount
        conn.commit()
        total += n
        if n < BATCH:
            break
    return total


def archive_accounting(conn, cur, months):
    moved = 0
    for _ in range(MAX_BATCHES):
        cur.execute(
            "SELECT radacctid FROM radacct "
            "WHERE acctstoptime IS NOT NULL AND acctstoptime < NOW() - INTERVAL %s MONTH "
            "ORDER BY radacctid LIMIT 5000",
            (months,),
        )
        ids = [r["radacctid"] for r in cur.fetchall()]
        if not ids:
            break
        # move these rows by primary key only: a range (radacctid <= top) would also lock the open sessions with a
        # lower id that FreeRADIUS is updating, and hold up their interim updates
        marks = ", ".join(["%s"] * len(ids))
        cur.execute(
            "INSERT IGNORE INTO radacct_archive SELECT * FROM radacct "
            "WHERE radacctid IN (" + marks + ") AND acctstoptime IS NOT NULL "
            "AND acctstoptime < NOW() - INTERVAL %s MONTH",
            ids + [months],
        )
        cur.execute(
            "DELETE FROM radacct WHERE radacctid IN (" + marks + ") AND acctstoptime IS NOT NULL "
            "AND acctstoptime < NOW() - INTERVAL %s MONTH",
            ids + [months],
        )
        moved += cur.rowcount
        conn.commit()
        if len(ids) < 5000:
            break
    return moved


def close_stale(conn, cur, minutes):
    """Close open sessions silent for longer than `minutes`. The candidates are found with a plain read (no locks), then
    closed by primary key, so the live sessions FreeRADIUS is updating are never locked."""
    closed = 0
    for _ in range(MAX_BATCHES):
        cur.execute(
            "SELECT radacctid FROM radacct WHERE acctstoptime IS NULL "
            "AND COALESCE(acctupdatetime, acctstarttime) < NOW() - INTERVAL %s MINUTE LIMIT 5000",
            (minutes,),
        )
        ids = [r["radacctid"] for r in cur.fetchall()]
        if not ids:
            break
        # checked again: an interim update that arrived meanwhile keeps the session open
        cur.execute(
            "UPDATE radacct SET acctstoptime = COALESCE(acctupdatetime, acctstarttime), "
            "acctterminatecause = 'Stale-Session' "
            "WHERE radacctid IN (" + ", ".join(["%s"] * len(ids)) + ") AND acctstoptime IS NULL "
            "AND COALESCE(acctupdatetime, acctstarttime) < NOW() - INTERVAL %s MINUTE",
            ids + [minutes],
        )
        closed += cur.rowcount
        conn.commit()
        if len(ids) < 5000:
            break
    return closed


def send_reminders(conn, cur, s):
    """Queue expiry reminders (SMS / email) for customers whose package ends in N days. Safe to run twice."""
    queued = 0
    for channel in ("sms", "email"):
        days = msglib.parse_days(s["auto_%s_expiry_days" % channel])
        if not days:
            continue
        cur.execute("SELECT subject, body FROM message_templates WHERE kind = %s AND name = 'expiry'", (channel,))
        tpl = cur.fetchone() or msglib.DEFAULT_TEMPLATES[(channel, "expiry")]
        for d in days:
            cur.execute("SELECT s.id, s.username, s.full_name, s.phone, s.email, s.expiry_date, "
                        "p.label AS plan_label, p.price FROM subscribers s LEFT JOIN plans p ON p.id = s.plan_id "
                        "WHERE s.status = 'active' AND s.%s_on = 1 AND s.expiry_date = CURDATE() + INTERVAL %%s DAY" % channel, (d,))
            for sub in cur.fetchall():
                if channel == "sms":
                    addr = msglib.normalize_phone(sub["phone"], s["sms_country_code"], s["sms_number_format"])
                else:
                    addr = (sub["email"] or "").strip()
                    addr = addr if "@" in addr else None
                if not addr:
                    continue
                ctx = msglib.sub_context(sub, s["isp_name"])
                queued += msglib.enqueue(cur, channel, addr, msglib.render(tpl["body"], ctx),
                                         msglib.render(tpl["subject"], ctx), sub["id"],
                                         dedupe="expiry:%s:%s:%s:%s" % (sub["id"], sub["expiry_date"], d, channel))
            conn.commit()
    return queued



def subscriber_automation(conn, cur):
    """Per-customer switches: Auto MAC lock (bind the first device seen) and Auto renew (pay from the balance)."""
    import re
    from datetime import date, timedelta
    import mod_subs
    cfgs = db.load_settings(cur)
    cur.execute("SELECT * FROM plans")
    plans = {p["id"]: p for p in cur.fetchall()}
    done = 0
    mode = cfgs.get("mac_lock_mode", "off")
    if mode == "remove":                      # clear every MAC binding, a batch per run, then switch itself off
        cur.execute("SELECT * FROM subscribers WHERE mac_bind <> '' LIMIT 500")
        rows = cur.fetchall()
        for s in rows:
            cur.execute("UPDATE subscribers SET mac_bind = '' WHERE id = %s", (s["id"],))
            radius.sync_subscriber(cur, s["username"], plans.get(s["plan_id"]), s["status"], s["expiry_date"], s["static_ip"])
            done += 1
        if not rows:
            db.save_setting(cur, "mac_lock_mode", "off")
        conn.commit()
    # NAS: learn the router each customer connects to; follow it when NAS Auto Update is on
    cur.execute("UPDATE subscribers s JOIN (SELECT username, MIN(nasipaddress) AS nas FROM radacct "
                "WHERE acctstoptime IS NULL GROUP BY username) a ON a.username = s.username "
                "SET s.nas_ip = a.nas WHERE s.nas_ip = ''" + (" OR s.nas_ip <> a.nas" if cfgs.get("nas_auto_update") == "1" else ""))
    conn.commit()
    cur.execute("SELECT s.id, MIN(a.callingstationid) AS mac FROM subscribers s JOIN radacct a ON a.username = s.username "
                "AND a.acctstoptime IS NULL WHERE (s.auto_mac = 1 OR %s) AND s.mac_bind = '' AND a.callingstationid <> '' "
                "GROUP BY s.id LIMIT 500", (1 if mode == "lock" else 0,))
    for row in cur.fetchall():
        h = re.sub(r"[^0-9A-Fa-f]", "", row["mac"]).upper()
        if len(h) != 12:
            continue
        cur.execute("UPDATE subscribers SET mac_bind = %s WHERE id = %s AND mac_bind = ''", (":".join(h[i:i + 2] for i in range(0, 12, 2)), row["id"]))
        cur.execute("SELECT * FROM subscribers WHERE id = %s", (row["id"],))
        s = cur.fetchone()
        radius.sync_subscriber(cur, s["username"], plans.get(s["plan_id"]), s["status"], s["expiry_date"], s["static_ip"])
        done += 1
    conn.commit()
    # on when the customer's own switch or their package's Auto Renew switch is on; customers whose balance covers the
    # price come first, so ones who cannot pay never crowd them out of the batch
    cur.execute("SELECT s.* FROM subscribers s JOIN plans p ON p.id = s.plan_id WHERE (s.auto_renew = 1 OR p.auto_renew = 1) "
                "AND s.status = 'active' AND s.expiry_date IS NOT NULL AND s.expiry_date <= CURDATE() AND s.net_disabled = 0 "
                "ORDER BY (COALESCE(s.balance, 0) + 0.001 >= " + db.CUSTOMER_PRICE + ") DESC, s.expiry_date DESC LIMIT 500")
    renew_rows = cur.fetchall()
    cur.execute("SELECT id, username, role, parent_id FROM panel_admins")
    blocked = db.blocked_usernames(cur.fetchall(), cfgs)
    for s in renew_rows:
        # each renewal is its own transaction, on the customer's row as it is NOW (locked until the commit): a payment,
        # an activation by hand or a bKash renewal made after the batch was read is never overwritten or renewed twice
        conn.commit()
        cur.execute("SELECT * FROM subscribers WHERE id = %s FOR UPDATE", (s["id"],))
        s = cur.fetchone()
        if not s or s["status"] != "active" or s["net_disabled"] or not s["expiry_date"] or s["expiry_date"] > date.today():
            continue                  # renewed, suspended or deleted meanwhile
        if s.get("created_by") in blocked:
            continue
        plan = plans.get(s["plan_id"])
        if not plan or not plan.get("validity_days") or not (s.get("auto_renew") or plan.get("auto_renew")):
            continue
        # what the customer pays, as when they are activated by hand (mod_subs.customer_price): their reseller's price
        # (with the subscriber profit) for a reseller's customer, else the package price; plus the package's taxes / fees
        cur.execute("SELECT " + db.CUSTOMER_PRICE + " AS price FROM subscribers s WHERE s.id = %s", (s["id"],))
        amount = round(float((cur.fetchone() or {}).get("price") or 0), 2)
        have = float(s["balance"] or 0)
        if have + 0.001 < amount:
            if cfgs.get("renew_fail_log") == "1":
                cur.execute("SELECT 1 AS x FROM audit_log WHERE action = 'auto_renew_failed' AND target = %s "
                            "AND created_at >= CURDATE() LIMIT 1", (s["username"],))
                if not cur.fetchone():
                    cur.execute("INSERT INTO audit_log (admin, action, target, detail) VALUES ('auto', 'auto_renew_failed', %s, %s)",
                                (s["username"], "Balance %.2f is below the %.2f needed" % (have, amount)))
            continue
        base = max(s["expiry_date"], date.today())
        # a reseller's customer: the reseller pays their package price from their own balance first
        cur.execute("SELECT id, username, role FROM panel_admins WHERE username = %s", (s.get("created_by"),))
        seller = cur.fetchone()
        monthly = bool(seller) and mod_subs.role_monthly(cur, seller["role"])
        new_expiry = mod_subs.plan_expiry(plan, base, int(plan["validity_days"]), monthly=monthly)
        if plan.get("fixed_expire_day"):
            new_expiry = mod_subs.fixed_expiry(new_expiry, base, plan["fixed_expire_day"])
        paid_by = cost = None
        credits = []
        if seller and seller["role"] in mod_subs.core.SELLER_ROLES:
            # only the customer's own balance pays an auto renew: the reseller is not charged their package price (the
            # money in the customer's balance usually came from them already). The reseller gets their profit instead
            # (what the customer paid minus their own price), and the sellers above them their margin (credit_upline)
            cost = mod_subs.seller_cost(cur, seller["id"], plan["id"]) or 0
            paid_by = seller["id"] if cost else None
            gain = round(amount - cost, 2)
            if gain < 0:
                # a discount below the reseller's own price: the reseller covers that gap, as with a renewal by hand
                cur.execute("UPDATE panel_admins SET balance = balance + %s WHERE id = %s AND balance + %s >= 0",
                            (gain, seller["id"], gain))
                if cur.rowcount != 1:
                    cur.execute("SELECT 1 AS x FROM audit_log WHERE action = 'auto_renew_failed' AND target = %s "
                                "AND created_at >= CURDATE() LIMIT 1", (s["username"],))
                    if not cur.fetchone():
                        cur.execute("INSERT INTO audit_log (admin, action, target, detail) VALUES ('auto', 'auto_renew_failed', %s, %s)",
                                    (s["username"], "Reseller %s: their balance does not cover the %.2f the customer's discount "
                                                    "leaves below their package price" % (seller["username"], -gain)))
                    continue
            elif gain > 0:
                cur.execute("UPDATE panel_admins SET balance = balance + %s WHERE id = %s", (gain, seller["id"]))
            if gain:
                cur.execute("SELECT balance FROM panel_admins WHERE id = %s", (seller["id"],))
                cur.execute("INSERT INTO user_ledger (user_id, amount, balance_after, method, note, created_by) "
                            "VALUES (%s, %s, %s, 'profit', %s, 'auto')",
                            (seller["id"], gain, float(cur.fetchone()["balance"]),
                             ("Auto renew %s: %s" % (s["username"], "profit" if gain > 0 else "discount below your price"))[:255]))
                credits.append((seller["id"], gain))
            if cost:
                credits.extend(mod_subs.credit_upline(cur, seller["id"], plan["id"], cost, "Auto renew %s" % s["username"], "auto"))
        left = round(have - amount, 2)
        # with a package Fixed Expire Time the renewal ends at that time (as an activation by hand), not the old own time
        new_time = None if plan.get("fixed_expire_time") else s.get("expiry_time")
        # relative to the balance in the database (the row is locked, so this equals `left`)
        cur.execute("UPDATE subscribers SET balance = balance - %s, expiry_date = %s, expiry_time = %s WHERE id = %s",
                    (amount, new_expiry, new_time, s["id"]))
        # prev_* and from_balance: what this renewal changed, so Revert Last Invoice can undo it (as for one made by hand)
        # cost_paid = 0: the reseller's package price was not taken from them (Revert does not refund it)
        cur.execute("INSERT INTO payments (subscriber_id, username, amount, days_added, method, note, period_to, received_by, "
                    "payer_id, cost, prev_expiry, prev_expiry_time, prev_status, from_balance, prev_plan_id, cost_paid) "
                    "VALUES (%s, %s, %s, %s, 'balance', 'Auto renew', %s, 'auto', %s, %s, %s, %s, %s, %s, %s, 0)",
                    (s["id"], s["username"], amount, (new_expiry - base).days, new_expiry, paid_by, cost if paid_by else None,
                     s["expiry_date"], s.get("expiry_time"), s["status"], amount, s["plan_id"]))
        if credits:
            mod_subs.save_credits(cur, cur.lastrowid, credits)
        cur.execute("INSERT INTO sub_ledger (subscriber_id, amount, balance_after, note, created_by) VALUES (%s, %s, %s, %s, 'auto')",
                    (s["id"], -amount, left, "Auto renew +%d days" % (new_expiry - base).days))
        import appnotify
        appnotify.payment(cur, s["id"], amount, new_expiry, cfgs.get("currency"), "auto:%s:%s" % (s["id"], new_expiry), "auto")
        radius.sync_subscriber(cur, s["username"], plan, "active", new_expiry, s["static_ip"])
        done += 1
    conn.commit()
    return done


QUOTA_KINDS = ("total", "daily", "weekly")
USAGE_KEEP_DAYS = 400                 # per-day usage kept for the customer's daily and 12-month charts


def _insert_many(cur, sql, rows, chunk=1000):
    for k in range(0, len(rows), chunk):
        cur.executemany(sql, rows[k:k + chunk])


# radacct is only ever READ here with a plain SELECT (a consistent read, no locks). An INSERT ... SELECT FROM radacct
# would put shared locks on the radacct rows it reads until the commit, and FreeRADIUS could not write a session start
# or an interim update meanwhile (tested: "Lock wait timeout"). So the rows are read first, then written from Python.
def _usage_day(cur, day):
    """Rewrite one day of usage_daily from radacct: per session, its counter at the day's end (the next day's mark while
    it was still open then, else its last counter) minus its counter at the day's start (that day's mark, or 0 for a
    session that began that day). A session from before the day with no mark for it adds nothing (never guessed)."""
    nxt = day + timedelta(days=1)
    cur.execute(
        "SELECT a.username, "
        "SUM(GREATEST(CAST(COALESCE(e.in_oct, a.acctinputoctets) AS SIGNED) - COALESCE(m.in_oct, 0), 0)) AS i, "
        "SUM(GREATEST(CAST(COALESCE(e.out_oct, a.acctoutputoctets) AS SIGNED) - COALESCE(m.out_oct, 0), 0)) AS o "
        "FROM radacct a "
        "LEFT JOIN quota_marks m ON m.radacctid = a.radacctid AND m.mark_date = %s "
        "LEFT JOIN quota_marks e ON e.radacctid = a.radacctid AND e.mark_date = %s "
        "WHERE a.acctstarttime < %s AND (a.acctstoptime IS NULL OR a.acctstoptime >= %s) AND a.username <> '' "
        "AND (a.acctstarttime >= %s OR m.in_oct IS NOT NULL) GROUP BY a.username",
        (day, nxt, nxt, day, day))
    rows = [(r["username"], day, int(r["i"] or 0), int(r["o"] or 0)) for r in cur.fetchall()]
    cur.execute("DELETE FROM usage_daily WHERE day = %s", (day,))
    _insert_many(cur, "INSERT INTO usage_daily (username, day, in_oct, out_oct) VALUES (%s, %s, %s, %s)", rows)


def record_usage(conn, cur, plans, today=None):
    """Per-day download / upload of every customer (usage_daily), exact across long PPPoE sessions:
    1. today's mark of each session open since before today (first run of the day wins; quotas use it too)
    2. yesterday (finished now) and today so far, rewritten from the marks
    3. once, the days before this existed, filled from radacct by each session's start day (an estimate)"""
    today = today or date.today()
    cur.execute("SELECT radacctid, acctinputoctets AS i, acctoutputoctets AS o FROM radacct "
                "WHERE acctstoptime IS NULL AND acctstarttime < %s", (today,))
    marks = [(r["radacctid"], today, int(r["i"] or 0) + int(r["o"] or 0), int(r["i"] or 0), int(r["o"] or 0))
             for r in cur.fetchall()]
    _insert_many(cur, "INSERT IGNORE INTO quota_marks (radacctid, mark_date, octets, in_oct, out_oct) "
                      "VALUES (%s, %s, %s, %s, %s)", marks)
    keep = max([8] + [int(p["validity_days"] or 0) + 1 for p in plans.values()
                      if p.get("quota_total_gb") and float(p["quota_total_gb"]) > 0])
    cur.execute("DELETE FROM quota_marks WHERE mark_date < %s", (today - timedelta(days=keep),))
    conn.commit()
    for day in (today - timedelta(days=1), today):
        _usage_day(cur, day)
        conn.commit()
    cur.execute("SELECT svalue FROM settings WHERE skey = 'usage_backfilled'")
    if not cur.fetchone():
        # one month at a time, so a big radacct never fills the memory
        end, first = today - timedelta(days=1), today - timedelta(days=USAGE_KEEP_DAYS)
        while end > first:
            start = max(first, end - timedelta(days=31))
            cur.execute("SELECT username, DATE(acctstarttime) AS d, SUM(acctinputoctets) AS i, SUM(acctoutputoctets) AS o "
                        "FROM radacct WHERE acctstarttime >= %s AND acctstarttime < %s AND username <> '' "
                        "GROUP BY username, DATE(acctstarttime)", (start, end))
            rows = [(r["username"], r["d"], int(r["i"] or 0), int(r["o"] or 0)) for r in cur.fetchall()]
            _insert_many(cur, "INSERT IGNORE INTO usage_daily (username, day, in_oct, out_oct) VALUES (%s, %s, %s, %s)", rows)
            conn.commit()
            end = start
        db.save_setting(cur, "usage_backfilled", today.isoformat())
    cur.execute("DELETE FROM usage_daily WHERE day < %s", (today - timedelta(days=USAGE_KEEP_DAYS),))
    conn.commit()


def _resync(cur, sub, plan):
    # A locking read returns the row as it is NOW, not as it was when this long transaction began: a customer who paid
    # while the batch was running is written with his new expiry, never put back into the expired group (audit E11).
    cur.execute("SELECT * FROM subscribers WHERE id = %s FOR UPDATE", (sub["id"],))
    row = cur.fetchone()
    if not row:
        return
    cur.execute("SELECT * FROM plans WHERE id = %s", (row["plan_id"],)) if row.get("plan_id") else None
    fresh = cur.fetchone() if row.get("plan_id") else plan
    radius.sync_subscriber(cur, row["username"], fresh or plan, row["status"], row["expiry_date"], row["static_ip"])


def apply_plan_states(conn, cur, s):
    """Things that change with time and need RADIUS rewritten: expired customers moving into the
    plan's 'next expired action' policy, and customers who passed (or got back under) a data quota."""
    cur.execute("SELECT * FROM plans")
    plans = {p["id"]: p for p in cur.fetchall()}
    changed = 0

    # 1. expired customers whose plan keeps them online in a restricted policy, or (Settings > Expired notice)
    #    in the notice group that shows them the unpaid-bill page; counted from the package's end moment
    notice = radius.EXPIRED_GROUP if s.get("expired_notice_on") == "1" else ""
    if notice:
        radius.ensure_expired_group(cur, s.get("expired_notice_rate", ""))
    hours = radius.notice_hours(cur) if notice else 0
    for p in plans.values():
        group = p["expired_policy"] or notice
        if not group:
            continue
        window = ""
        if hours and not p["expired_policy"]:     # only for the notice: its time to pay may already be over
            window = " AND " + radius.END_MOMENT + " + INTERVAL %d HOUR > NOW()" % hours
        cur.execute(
            "SELECT s.id FROM subscribers s JOIN plans p ON p.id = s.plan_id LEFT JOIN radusergroup g "
            "ON g.username = s.username AND g.groupname = %s WHERE s.plan_id = %s AND s.status = 'active' "
            "AND s.expiry_date IS NOT NULL AND " + radius.END_MOMENT + " <= NOW() AND g.username IS NULL" + window + " LIMIT 2000",
            (group, p["id"]))
        for sub in cur.fetchall():
            _resync(cur, sub, p)
            changed += 1
    if hours:                      # the time to pay from the notice page is over: refused, and the slow session is dropped
        cur.execute("SELECT DISTINCT s.id, s.username, s.plan_id FROM radusergroup g JOIN subscribers s ON s.username = g.username "
                    "LEFT JOIN plans p ON p.id = s.plan_id WHERE g.groupname = %s AND s.expiry_date IS NOT NULL AND "
                    + radius.END_MOMENT + " + INTERVAL %s HOUR <= NOW() LIMIT 2000", (radius.EXPIRED_GROUP, hours))
        for sub in cur.fetchall():
            _resync(cur, sub, plans.get(sub["plan_id"]))
            cur.execute("INSERT INTO coa_queue (username, reason, created_by) VALUES (%s, 'notice time over', 'system')",
                        (sub["username"],))
            changed += 1
    if not notice:                 # switched off: customers still in the notice group go back to being refused
        cur.execute("SELECT DISTINCT s.id, s.plan_id FROM radusergroup g JOIN subscribers s ON s.username = g.username "
                    "WHERE g.groupname = %s LIMIT 2000", (radius.EXPIRED_GROUP,))
        for sub in cur.fetchall():
            _resync(cur, sub, plans.get(sub["plan_id"]))
            changed += 1
    conn.commit()

    # 2. data quotas, counted from radacct
    today = date.today()
    try:
        record_usage(conn, cur, plans, today)       # today's marks (the quotas below need them) and the per-day usage
    except Exception as exc:                        # a missing table (update.sh not run yet): quotas still run
        conn.rollback()
        step_failed("Daily usage", exc)
    weekly_start = {}
    hits = {}
    for p in plans.values():
        for kind in QUOTA_KINDS:
            gb = p["quota_%s_gb" % kind]
            if not gb or float(gb) <= 0:
                continue
            limit = int(float(gb) * 1024 ** 3)
            if kind == "total":
                start_sql, start_args = "(s.expiry_date - INTERVAL %s DAY)", [int(p["validity_days"])]
            else:
                if kind == "daily":
                    start = today
                else:
                    back = (today.weekday() + 1 - int(p["quota_weekly_reset"])) % 7   # 0 = Sunday
                    start = today - timedelta(days=back)
                start_sql, start_args = "%s", [start]
            # used in the period = sessions started in it, plus what longer sessions (a PPPoE session stays up for
            # days) used since it began: their counter minus the mark taken on the period's first day. A session with
            # no mark (e.g. open since before this was installed) adds nothing, so nobody is cut by mistake
            cur.execute(
                "SELECT s.id, s.username FROM subscribers s WHERE s.plan_id = %s AND s.status = 'active' AND "
                "COALESCE((SELECT SUM(a.acctinputoctets + a.acctoutputoctets) FROM radacct a "
                "WHERE a.username = s.username AND a.acctstarttime >= " + start_sql + "), 0) + "
                "COALESCE((SELECT SUM(GREATEST(CAST(a.acctinputoctets + a.acctoutputoctets AS SIGNED) - m.octets, 0)) FROM radacct a "
                "JOIN quota_marks m ON m.radacctid = a.radacctid AND m.mark_date = (SELECT MIN(m2.mark_date) "
                "FROM quota_marks m2 WHERE m2.radacctid = a.radacctid AND m2.mark_date >= " + start_sql + ") "
                "WHERE a.username = s.username AND a.acctstarttime < " + start_sql + " "
                "AND (a.acctstoptime IS NULL OR a.acctstoptime >= " + start_sql + ")), 0) >= %s",
                [p["id"]] + start_args * 4 + [limit])
            for r in cur.fetchall():
                hits.setdefault(r["id"], kind)
    cur.execute("SELECT id, quota_hit, plan_id, username FROM subscribers WHERE quota_hit <> ''")
    flagged = {r["id"]: r for r in cur.fetchall()}
    port = int(s.get("coa_port") or 3799)
    for sid, kind in hits.items():
        if flagged.get(sid, {}).get("quota_hit") == kind:
            continue
        cur.execute("SELECT id, username, plan_id FROM subscribers WHERE id = %s", (sid,))
        sub = cur.fetchone()
        cur.execute("UPDATE subscribers SET quota_hit = %s WHERE id = %s", (kind, sid))
        _resync(cur, sub, plans.get(sub["plan_id"]))
        conn.commit()
        radius.kick_all(cur, sub["username"], port)      # reconnect lands in the restricted group or is refused
        changed += 1
    for sid, sub in flagged.items():
        if sid not in hits:
            cur.execute("UPDATE subscribers SET quota_hit = '' WHERE id = %s", (sid,))
            _resync(cur, sub, plans.get(sub["plan_id"]))
            conn.commit()
            changed += 1
    return changed


def poll_olts(conn, cur, s=None):
    """Every OLT with automatic polling on: system info, health and PON ports (oltcollect), then its ONU list.
    An OLT that does not answer is not asked for its ONUs (that would only wait for more timeouts); after two
    failed rounds it is marked down and, with Telegram alerts on, announced (and again when it is back)."""
    cur.execute("SELECT d.*, s.* FROM net_devices d JOIN olt_snmp s ON s.device_id = d.id "
                "WHERE d.kind = 'olt' AND s.auto_poll = 1 LIMIT 40")
    done = 0
    for d in cur.fetchall():
        cfg = oltsync.cfg_of(d)       # every saved OID and divisor, the same settings Sync ONUs uses
        dev = {"id": d["id"], "ip": d["ip"]}
        res = oltcollect.collect(dev, cfg)
        oltcollect.save(cur, d["id"], res)       # down / up: the "OLT unreachable" alarm notifies
        if not res["ok"]:
            cur.execute("UPDATE olt_snmp SET last_poll = %s, last_ok = 0, last_msg = %s WHERE device_id = %s",
                        (res["at"], res["error"][:255], d["id"]))
            conn.commit()
            continue
        conn.commit()
        ok, msg = oltsync.poll(cur, dev, cfg)
        conn.commit()
        done += ok
    # PON traffic: the NOC service samples every 30 s; without it, sample here so the graphs still fill (5 minutes)
    import pontraffic
    try:
        if not alertlib.noc_alive(cur):
            pontraffic.run_round(conn, cur, s or {})
        pontraffic.rollup(cur)
        conn.commit()
    except Exception as exc:                     # traffic graphs must never stop the ONU polling job
        conn.rollback()
        print("PON traffic failed: %s" % exc, file=sys.stderr)
    # OLT alarms: the NOC service evaluates every 30 s; without it, here after the ONU poll (every 5 minutes)
    import oltalarms
    try:
        if not alertlib.noc_alive(cur):
            oltalarms.run(conn, cur, s or {})
    except Exception as exc:                     # alarms must never stop the ONU polling job
        conn.rollback()
        print("OLT alarms failed: %s" % exc, file=sys.stderr)
    return done


def bkash_sweep():
    """Confirm bKash payments whose callback never arrived (browser closed, timeout). The renewal code needs the
    Flask app, so this runs inside a request context of the panel itself."""
    from app import app
    import bkash
    with app.test_request_context("/maintenance/bkash"):
        return bkash.sweep()


RUN = {"id": None, "failed": []}       # this run's maintenance_runs row and the steps that failed in it


def step_failed(step, exc):
    """A step raised: note it for the admin dashboard card (maintenance_runs) and the system log, then go on."""
    RUN["failed"].append({"step": step, "error": str(exc)[:300]})
    print("%s failed: %s" % (step, exc), file=sys.stderr)


def run_start(conn, cur):
    try:
        cur.execute("INSERT INTO maintenance_runs (started_at) VALUES (NOW())")
        rid = cur.lastrowid
        cur.execute("DELETE FROM maintenance_runs WHERE started_at < NOW() - INTERVAL 14 DAY")
        conn.commit()
        return rid
    except Exception as _exc:          # the table appears after update.sh has applied the schema
        tracelog.swallowed("maintenance.run_start", _exc)
        conn.rollback()
        return None


def run_end(rid, fatal=""):
    """Close this run's row (on a fresh connection: the job's own may be broken). fatal: why the whole run stopped."""
    if not rid:
        return
    try:
        c = db.connect()
        try:
            with c.cursor() as k:
                k.execute("UPDATE maintenance_runs SET finished_at = NOW(), failed = %s, fatal = %s WHERE id = %s",
                          (json.dumps(RUN["failed"]) if RUN["failed"] else None, (fatal or "")[:500], rid))
            c.commit()
        finally:
            c.close()
    except Exception as exc:
        import core as _core
        _core.swallowed("maintenance run finish", exc)


AUDIT_DAYS = 1825               # 5 years (policy D23, decision D-S7-3); it was 365


def purge_audit(cur):
    """The nightly purge of audit_log: rows older than AUDIT_DAYS. Returns how many were removed."""
    cur.execute("DELETE FROM audit_log WHERE created_at < NOW() - INTERVAL %d DAY" % AUDIT_DAYS)
    return cur.rowcount


def release_stuck_sms(cur, minutes=10):
    """U-03: an SMS payment row that stayed 'working' because the service that was booking it stopped is put under 'Needs a match'
    (visible, bookable by hand), instead of staying hidden and making the same SMS look like a duplicate for ever. Returns how many."""
    cur.execute("UPDATE sms_payments SET status = 'unmatched', message = 'The booking was interrupted (the service stopped): book it by hand.' "
                "WHERE status = 'working' AND created_at < NOW() - INTERVAL %d MINUTE" % int(minutes))
    return cur.rowcount


def main():
    conn = db.connect()
    cur = conn.cursor()
    s = db.load_settings(cur)
    import core
    core.apply_timezone(s.get("timezone"))
    import backuplib
    if backuplib.restore_hold():          # the database is being replaced: no renewals, no bKash check, nothing (audit E19)
        print("maintenance skipped: a restore is running")
        conn.close()
        return
    RUN["id"] = run_start(conn, cur)

    cur.execute("SELECT COUNT(DISTINCT username) AS c FROM radacct WHERE acctstoptime IS NULL")
    online = cur.fetchone()["c"]
    cur.execute("INSERT INTO stats_snapshots (ts, online) VALUES (NOW(), %s) "
                "ON DUPLICATE KEY UPDATE online = VALUES(online)", (online,))
    conn.commit()

    try:                       # request keys: a form is valid 12 hours, so rows older than 30 days can never be replayed
        cur.execute("DELETE FROM op_requests WHERE created_at < NOW() - INTERVAL 30 DAY LIMIT 5000")
        conn.commit()
    except Exception as _exc:          # the table does not exist until update.sh has applied the schema
        tracelog.swallowed("maintenance.main", _exc)
        conn.rollback()

    try:                       # U-03: an SMS left 'working' by a stopped service becomes visible
        n_sms = release_stuck_sms(cur)
        conn.commit()
        if n_sms:
            print("released %d SMS payment(s) left working" % n_sms)
    except Exception as exc:   # the table may not exist yet
        conn.rollback()
        step_failed("Stuck SMS payments", exc)

    try:                       # S7: the daily reconciliation (reports only; it never changes a balance)
        import reconcile
        res = reconcile.run_if_due(conn, cur)
        if res:
            print("reconciliation: %d mismatch(es), %d open item(s)" % (res["errors"], res["notes"]))
    except Exception as exc:   # a missing table (update.sh not run yet) must not stop the rest of the job
        conn.rollback()
        step_failed("Reconciliation", exc)

    try:
        record_traffic(conn, cur)
    except Exception as exc:   # a missing table (install.sh not re-run yet) must not stop the rest of the job
        conn.rollback()
        step_failed("Traffic sample", exc)

    try:
        record_server_stats(cur)
        conn.commit()
    except Exception as exc:   # a failed sample must not stop the rest of the job
        conn.rollback()
        step_failed("Server sample", exc)

    try:
        sent = alertlib.run(conn, cur, s)
        if sent:
            print("sent %d Telegram alert(s)" % sent)
    except Exception as exc:   # alerts are a bonus: never let them stop the rest of the job
        conn.rollback()
        step_failed("Telegram alerts", exc)

    try:
        n_tk = ticketlib.sla_run(conn, cur, s)
        if n_tk:
            print("tickets: Telegram alert for %d ticket(s) nobody took or past the time limit" % n_tk)
    except Exception as exc:   # a ticket alert must not stop the rest of the job
        conn.rollback()
        step_failed("Ticket alerts", exc)

    try:
        n_gone = ticketlib.purge_closed(conn, cur, s, core.DATA_DIR)
        if n_gone:
            print("tickets: removed %d ticket(s) closed before this month (their numbers are kept per month)" % n_gone)
    except Exception as exc:   # the monthly clean-up must not stop the rest of the job
        conn.rollback()
        step_failed("Ticket clean-up", exc)

    try:
        fixed = bkash_sweep()
        if fixed:
            print("bKash: settled or closed %d stuck payment(s)" % fixed)
    except Exception as exc:   # bKash being down must not stop the rest of the job
        step_failed("bKash check", exc)

    try:
        n_auto = subscriber_automation(conn, cur)
        if n_auto:
            print("auto MAC lock / auto renew: %d customers" % n_auto)
    except Exception as exc:   # one broken step must not stop the rest of the job
        conn.rollback()
        step_failed("Auto MAC lock / auto renew", exc)

    try:
        done = apply_plan_states(conn, cur, s)
        if done:
            print("updated %d customers for expiry / quota changes" % done)
    except Exception as exc:   # must not stop the stale-session close and the reminders below
        conn.rollback()
        step_failed("Expiry / quota states", exc)

    try:
        polled = poll_olts(conn, cur, s)
        if polled:
            print("read ONUs from %d OLT(s)" % polled)
    except Exception as exc:   # a broken OLT must not stop the rest of the job
        step_failed("OLT polling", exc)

    stale = int(s["stale_minutes"])
    if stale > 0:
        # a live session is silent for up to one interim interval (Settings > interim interval); closing it earlier
        # makes a connected customer look offline. So wait at least two missed updates plus 5 minutes
        try:
            interim = int(s.get("interim_interval") or 600)
        except ValueError:
            interim = 600
        stale = max(stale, -(-interim * 2 // 60) + 5)
        try:
            closed = close_stale(conn, cur, stale)
            if closed:
                print("closed %d stale sessions" % closed)
        except Exception as exc:   # must not stop the clean-up and the reminders below
            conn.rollback()
            step_failed("Stale-session close", exc)

    # passwords of refused unknown usernames (Network > CoA Request Log > New PPPoE requests) are kept for 3 days only
    try:
        cur.execute("UPDATE radpostauth SET pass = '' WHERE pass <> '' AND authdate < NOW() - INTERVAL 3 DAY")
        conn.commit()
    except Exception as _exc:
        tracelog.swallowed("maintenance.main", _exc)
        conn.rollback()

    cur.execute("SELECT svalue FROM settings WHERE skey = 'last_daily'")
    row = cur.fetchone()
    today = date.today().isoformat()
    if datetime.now().hour >= 3 and (not row or row["svalue"] != today):
        try:
            n = delete_in_batches(conn, cur,
                                  "DELETE FROM radpostauth WHERE authdate < NOW() - INTERVAL %d DAY"
                                  % max(int(s["authlog_days"]), 1), ())
            print("deleted %d old login attempts" % n)
            cur.execute("DELETE FROM coa_log WHERE created_at < NOW() - INTERVAL 60 DAY")
            cur.execute("DELETE FROM onu_metrics WHERE ts < NOW() - INTERVAL 8 DAY")
            cur.execute("DELETE FROM olt_events WHERE ts < NOW() - INTERVAL 365 DAY")
            cur.execute("DELETE FROM onu_events WHERE ts < NOW() - INTERVAL 180 DAY")
            import pontraffic
            pontraffic.cleanup(cur)
            import oltalarms
            oltalarms.cleanup(cur)
            cur.execute("DELETE FROM stats_snapshots WHERE ts < NOW() - INTERVAL 14 DAY")
            try:
                keep = max(int(s.get("server_stats_days") or 180), 7)
            except ValueError:
                keep = 180
            cur.execute("DELETE FROM server_stats WHERE ts < NOW() - INTERVAL %d DAY" % keep)
            purge_audit(cur)
            cur.execute("DELETE FROM outbox WHERE status = 'sent' AND created_at < NOW() - INTERVAL 90 DAY")
            conn.commit()
            months = int(s["archive_months"])
            if months > 0:
                print("archived %d accounting rows" % archive_accounting(conn, cur, months))
            db.save_setting(cur, "last_daily", today)
            conn.commit()
            # encrypt any secret settings still stored as plaintext (pre-encryption installs)
            n_enc = db.encrypt_existing_secrets(cur) + oltsync.encrypt_saved_secrets(cur)
            if n_enc:
                conn.commit()
                print("encrypted %d secret settings" % n_enc)
        except Exception as exc:   # tried again on the next run (last_daily is saved only once it is done)
            conn.rollback()
            step_failed("Daily clean-up", exc)
    # in-app notifications for the customer portal / app: "expires in 3 / 1 / 0 days" and "expired"
    if s.get("portal_on") == "1":
        import appnotify
        try:
            made = appnotify.run_expiry(conn, cur)
            if made:
                print("app notifications: %d" % made)
        except Exception as exc:          # the table appears after update.sh has applied the schema
            conn.rollback()
            step_failed("App notifications", exc)
    # expiry reminders once a day at the configured hour (the unique key stops duplicates if it runs again)
    cur.execute("SELECT svalue FROM settings WHERE skey = 'last_reminder'")
    rem = cur.fetchone()
    if datetime.now().hour >= int(s["reminder_hour"]) and (not rem or rem["svalue"] != today):
        try:
            print("queued %d reminders" % send_reminders(conn, cur, s))
            db.save_setting(cur, "last_reminder", today)
            conn.commit()
        except Exception as exc:
            conn.rollback()
            step_failed("Expiry reminders", exc)
    run_end(RUN["id"])
    conn.close()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # let systemd record the failure
        print("maintenance failed: %s" % exc, file=sys.stderr)
        run_end(RUN["id"], str(exc))
        sys.exit(1)
