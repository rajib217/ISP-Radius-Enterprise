"""Open every page of the panel against a real MariaDB with sample data, as each kind of user.

Used by GitHub Actions (.github/workflows/deploy.yml, job "pages") before any deploy, and runnable by hand:

    DB_HOST=127.0.0.1 DB_PORT=3306 DB_USER=radius_panel DB_PASS=... DB_NAME=radius python3 tests/test_pages.py

The database must already have the FreeRADIUS schema and sql/panel_schema.sql loaded (the workflow does that).
It is filled with sample data here, so never point this at a production database: the script refuses to run when
the database already has customers.

A page fails when it answers 500 or raises. 403 (no permission) and 404 (no such row) are fine. Nothing leaves the
machine: subprocess calls (ping, radclient, sudo) and outgoing HTTP are blocked for the run.
Exit code 0 = all pages fine, 1 = at least one page failed (each is printed, and annotated on GitHub).
"""
import contextlib
import json
import os
import re
import subprocess
import sys
import time
import traceback
import types
import urllib.request
from datetime import date, datetime, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PANEL = os.path.join(ROOT, "panel")
sys.path.insert(0, PANEL)
os.chdir(PANEL)
os.environ.setdefault("PANEL_SECRET_KEY", "ci-pages")
os.environ.setdefault("PANEL_DATA_DIR", os.path.join(os.environ.get("RUNNER_TEMP", "/tmp"), "panel-ci-data"))
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
sys.dont_write_bytecode = True
if os.name == "nt":                      # only for running it on a Windows workstation
    if not hasattr(os, "getloadavg"):
        os.getloadavg = lambda: (0.5, 0.4, 0.3)
    for _m in ("fcntl", "pwd", "grp", "resource"):
        sys.modules.setdefault(_m, types.ModuleType(_m))
    _f = sys.modules["fcntl"]                       # backup locks: no other worker runs here
    _f.LOCK_EX, _f.LOCK_NB, _f.LOCK_UN = 2, 4, 8
    _f.flock = getattr(_f, "flock", lambda fd, op: None)

import db          # noqa: E402
import radius      # noqa: E402
from werkzeug.security import generate_password_hash  # noqa: E402

TODAY = date.today()
NOW = datetime.now().replace(microsecond=0)
GH = os.environ.get("GITHUB_ACTIONS") == "true"


# ===================================================================== sample data
def align_collations(conn, cur):
    """Same step as install.sh / update.sh: panel tables must use radcheck's collation, or joins on username fail."""
    cur.execute("SELECT DATABASE() AS d"); dbname = cur.fetchone()["d"]
    cur.execute("SELECT table_collation AS c FROM information_schema.tables WHERE table_schema = %s AND table_name = 'radcheck'", (dbname,))
    want = cur.fetchone()["c"]
    # exactly the tables install.sh converts, so a table missing from its list shows up here as a failing page
    src = open(os.path.join(ROOT, "install.sh"), encoding="utf-8").read()
    tables = re.search(r"if \[\[ \"\$RC_COLL\" =~ .*?\n\s*for t in ([^;]+); do", src, re.S).group(1).split()
    for t in tables:
        cur.execute("SELECT table_collation AS c FROM information_schema.tables WHERE table_schema = %s AND table_name = %s", (dbname, t))
        r = cur.fetchone()
        if r and r["c"] != want:
            cur.execute("ALTER TABLE `%s` CONVERT TO CHARACTER SET utf8mb4 COLLATE %s" % (t, want))
    conn.commit()


def seed(conn):
    cur = conn.cursor()
    align_collations(conn, cur)
    cur.execute("SELECT COUNT(*) AS c FROM subscribers")
    if cur.fetchone()["c"]:
        sys.exit("The database already has customers: this test only runs on an empty test database.")

    def ins(sql, args=()):
        cur.execute(sql, args)
        return cur.lastrowid

    for k, v in {"isp_name": "Dhaka Fiber Net", "currency": "BDT", "portal_on": "1", "sub_self_activation": "1",
                 "support_phone": "01712345678", "company_address": "House 5, Uttara"}.items():
        db.save_setting(cur, k, v)

    pw = generate_password_hash("Ci-Pages-123")
    admin = ins("INSERT INTO panel_admins (username, full_name, password_hash, role, phone, email, inv_name) "
                "VALUES ('admin', 'Rafiqul Islam', %s, 'admin', '01700000001', 'admin@example.com', 'Dhaka Fiber Net')", (pw,))
    reseller = ins("INSERT INTO panel_admins (username, full_name, password_hash, role, phone, balance, parent_id, created_by) "
                   "VALUES ('karim', 'Karim Telecom', %s, 'reseller', '01700000002', 5000, %s, 'admin')", (pw, admin))
    subres = ins("INSERT INTO panel_admins (username, full_name, password_hash, role, balance, parent_id, created_by) "
                 "VALUES ('karim_sub', 'Karim Sub', %s, 'subreseller', 800, %s, 'karim')", (pw, reseller))
    staff = ins("INSERT INTO panel_admins (username, full_name, password_hash, role) VALUES ('nadia', 'Nadia Staff', %s, 'support')", (pw,))

    plans = []
    for name, label, mbps, price in (("home10", "10 Mbps Home", 10, 500), ("home20", "20 Mbps Home", 20, 800),
                                     ("pro50", "50 Mbps Pro", 50, 1500)):
        pid = ins("INSERT INTO plans (name, label, download_mbps, upload_mbps, price, validity_days, pool_name) "
                  "VALUES (%s, %s, %s, %s, %s, 30, 'pppoe-pool')", (name, label, mbps, mbps, price))
        cur.execute("SELECT * FROM plans WHERE id = %s", (pid,))
        plan = cur.fetchone()
        radius.sync_plan(cur, plan, "300")
        plans.append(plan)
        if len(plans) <= 2:          # the reseller is allocated 10 and 20 Mbps only; the sub-reseller nothing
            cur.execute("INSERT INTO user_plans (user_id, plan_id, price) VALUES (%s, %s, %s)", (reseller, pid, price - 100))

    group = ins("INSERT INTO nas_groups (name, note) VALUES ('Dhaka North', 'Mirpur and Uttara')")
    for ip, short in (("10.10.0.1", "MT-Mirpur"), ("10.20.0.1", "MT-Uttara")):
        ins("INSERT INTO nas (nasname, shortname, type, secret, description, group_id, coa_enabled) "
            "VALUES (%s, %s, 'mikrotik', 'ci-secret-1', 'CI router', %s, 1)", (ip, short, group))

    people = [  # username, name, area, plan index, state, created_by
        ("mirpur.rahim", "Rahim Uddin", "Mirpur-10", 0, "active", "admin"),
        ("uttara.salma", "Salma Akter", "Uttara-7", 1, "active", "admin"),
        ("gulshan.office", "Gulshan Trading Ltd", "Gulshan-1", 2, "expiring", "admin"),
        ("dhanmondi.tanvir", "Tanvir Hasan", "Dhanmondi-27", 0, "expired", "admin"),
        ("mirpur.nusrat", "Nusrat Jahan", "Mirpur-2", 1, "suspended", "admin"),
        ("banani.cafe", "Banani Cafe", "Banani-11", 2, "active", "karim"),
        ("badda.jewel", "Jewel Rana", "Badda", 0, "expired", "karim_sub"),
        ("uttara.shop", "Sector 14 Shop", "Uttara-14", 1, "active", "karim"),
    ]
    subs = []
    for k, (user, name, area, pi, state, by) in enumerate(people):
        exp = {"active": TODAY + timedelta(days=20), "expiring": TODAY + timedelta(days=2),
               "expired": TODAY - timedelta(days=4), "suspended": TODAY + timedelta(days=15)}[state]
        status = "suspended" if state == "suspended" else "active"
        sid = ins("INSERT INTO subscribers (username, full_name, phone, address, area, plan_id, status, expiry_date, created_by, "
                  "nas_ip, mac_bind) VALUES (%s, %s, %s, 'Road 7, House 12', %s, %s, %s, %s, %s, %s, %s)",
                  (user, name, "0171%07d" % (k + 1), area, plans[pi]["id"], status, exp, by, "10.10.0.1" if k % 2 == 0 else "10.20.0.1",
                   "A4:5E:60:1B:22:9C" if k == 2 else ""))
        radius.sync_subscriber(cur, user, plans[pi], status, exp, None, password="pw-%s" % user)
        subs.append((sid, user, plans[pi], exp))
        ins("INSERT INTO payments (subscriber_id, username, amount, days_added, method, note, period_to, received_by) "
            "VALUES (%s, %s, %s, 30, 'cash', 'CI payment', %s, %s)", (sid, user, plans[pi]["price"], exp, by))

    for k, (sid, user, plan, exp) in enumerate(subs):
        nas = "10.10.0.1" if k % 2 == 0 else "10.20.0.1"
        start = NOW - timedelta(hours=k + 1)
        cur.execute("INSERT INTO radacct (acctsessionid, acctuniqueid, username, nasipaddress, nasportid, acctstarttime, acctupdatetime, "
                    "acctstoptime, acctsessiontime, acctinputoctets, acctoutputoctets, callingstationid, framedipaddress, "
                    "acctterminatecause, servicetype, framedprotocol) VALUES (%s, %s, %s, %s, 'ether1', %s, %s, %s, %s, %s, %s, %s, %s, %s, "
                    "'Framed-User', 'PPP')",
                    ("S%05d" % k, "U%05d" % k, user, nas, start, NOW, None if k < 5 else NOW - timedelta(minutes=5),
                     3600 * (k + 1), 2 ** 28 * (k + 1), 2 ** 30 * (k + 1), "A4:5E:60:00:00:%02X" % k, "100.64.0.%d" % (k + 2),
                     "" if k < 5 else "User-Request"))
        cur.execute("INSERT INTO radpostauth (username, pass, reply, authdate) VALUES (%s, '', %s, %s)",
                    (user, "Access-Accept" if k % 3 else "Access-Reject", NOW - timedelta(minutes=k)))
    try:
        cur.execute("UPDATE radpostauth SET reason = 'rlm_pap: Cleartext password does not match', nas_ip = '10.10.0.1', "
                    "mac = 'A4:5E:60:00:00:01' WHERE reply = 'Access-Reject'")
    except Exception:
        pass

    for i in range(48):
        ts = NOW - timedelta(minutes=5 * i)
        cur.execute("INSERT IGNORE INTO stats_snapshots (ts, online) VALUES (%s, %s)", (ts, 5 + i % 3))
        cur.execute("INSERT IGNORE INTO traffic_snapshots (ts, down_bps, up_bps, sessions) VALUES (%s, %s, %s, 5)",
                    (ts, 80000000 + i * 100000, 15000000))
    cur.execute("INSERT INTO nas_health (nas_id, checked_at, reachable, rtt_ms, snmp_ok, cpu_pct, ram_pct, uptime_s, board, pppoe) "
                "VALUES (1, NOW(), 1, 1.4, 1, 23, 41, 3456000, 'RouterOS CCR1036', 3), (2, NOW(), 0, NULL, 0, NULL, NULL, NULL, '', 0)")
    db.save_setting(cur, "noc_heartbeat", NOW.strftime("%Y-%m-%d %H:%M:%S"))
    ins("INSERT INTO portal_payments (subscriber_id, amount, fee, days, token, payment_id, trx_id, status) "
        "VALUES (1, 500, 7.5, 30, %s, 'TR0011CI', 'BKCI1', 'completed')", ("k" * 32,))
    ins("INSERT INTO topups (user_id, amount, fee, token, payment_id, status) VALUES (%s, 1000, 15, %s, 'TR0011CJ', 'pending')",
        (reseller, "t" * 32))
    ins("INSERT INTO gateway_logs (flow, ref_id, payment_id, step, http_status, ms, ok, request, response) "
        "VALUES ('portal', 1, 'TR0011CI', 'execute', 200, 640, 1, '{}', '{\"transactionStatus\": \"Completed\"}')")
    ins("INSERT INTO audit_log (admin, action, target, detail, ip) VALUES ('admin', 'renewed', 'mirpur.rahim', '+30 days', '127.0.0.1')")
    try:
        fee = ins("INSERT INTO fees (name, mode, value, active) VALUES ('VAT', 'percent', 5, 1)")
        ins("INSERT INTO plan_fees (plan_id, fee_id) VALUES (%s, %s)", (plans[1]["id"], fee))
    except Exception as exc:
        print("  (fees not seeded: %s)" % exc)
    conn.commit()
    autofill(conn, cur)
    conn.commit()
    return {"admin": admin, "reseller": reseller, "subreseller": subres, "staff": staff, "portal_sub": subs[0][0]}


def autofill(conn, cur):
    """Give every still-empty panel table two plain rows, so detail pages (/x/1) have something to show."""
    cur.execute("SELECT DATABASE() AS d")
    dbname = cur.fetchone()["d"]
    cur.execute("SELECT table_name AS t FROM information_schema.tables WHERE table_schema = %s AND table_type = 'BASE TABLE'", (dbname,))
    for t in [r["t"] for r in cur.fetchall()]:
        cur.execute("SELECT COUNT(*) AS c FROM `%s`" % t)
        if cur.fetchone()["c"] or t.startswith("rad") or t in ("settings", "nas", "nasreload"):
            continue
        cur.execute("SELECT column_name AS c, data_type AS dt, column_type AS ct, is_nullable AS n, column_default AS d, extra AS x "
                    "FROM information_schema.columns WHERE table_schema = %s AND table_name = %s ORDER BY ordinal_position", (dbname, t))
        cols = cur.fetchall()
        for row in (1, 2):
            names, vals = [], []
            for c in cols:
                if "auto_increment" in (c["x"] or ""):
                    continue
                name, dt = c["c"], c["dt"]
                if dt == "enum":
                    v = re.findall(r"'([^']*)'", c["ct"])[0]
                elif dt in ("int", "bigint", "smallint", "tinyint", "mediumint"):
                    v = 1 if dt == "tinyint" else row
                elif dt in ("decimal", "float", "double"):
                    v = 100 * row
                elif dt in ("date",):
                    v = TODAY
                elif dt in ("datetime", "timestamp"):
                    v = NOW - timedelta(hours=row)
                elif dt in ("text", "mediumtext", "longtext"):
                    v = "CI sample %d" % row
                else:  # varchar / char
                    size = int(re.search(r"\((\d+)\)", c["ct"]).group(1)) if "(" in c["ct"] else 16
                    v = ("%d-ci-%s" % (row, name))[:size]       # row number first: unique even when cut short
                names.append("`%s`" % name)
                vals.append(v)
            try:
                cur.execute("INSERT INTO `%s` (%s) VALUES (%s)" % (t, ", ".join(names), ", ".join(["%s"] * len(vals))), vals)
            except Exception as exc:
                print("  (autofill skipped %s: %s)" % (t, str(exc)[:80]))
                conn.rollback()
                break


# ===================================================================== business rules
def one(sql, args=()):
    conn = db.connect()        # a fresh connection sees what the app committed
    try:
        with conn.cursor() as cur:
            cur.execute(sql, args)
            return cur.fetchone()
    finally:
        conn.close()


def run_q(sql, args=()):
    conn = db.connect()
    try:
        with conn.cursor() as cur:
            cur.execute(sql, args)
            return cur.fetchall()
    finally:
        conn.close()


def run(sql, args=()):
    conn = db.connect()
    try:
        with conn.cursor() as cur:
            cur.execute(sql, args)
        conn.commit()
    finally:
        conn.close()


_REAL_PAYMENT_GATE = []          # the production rule, remembered the first time it is lifted


@contextlib.contextmanager
def payment_gate_lifted():
    """Lift the Administrator-only payment-entry rule for a block of legacy ACCOUNTING checks that were written when other roles could
    enter payments. The real rule is put back when the block ends, also when a check raises, and main() puts it back once more."""
    import core
    if not _REAL_PAYMENT_GATE:
        _REAL_PAYMENT_GATE.append(core.require_admin_payment_entry)
    core.require_admin_payment_entry = lambda: None
    try:
        yield
    finally:
        core.require_admin_payment_entry = _REAL_PAYMENT_GATE[0]


def restore_payment_gate():
    if _REAL_PAYMENT_GATE:
        import core
        core.require_admin_payment_entry = _REAL_PAYMENT_GATE[0]


def check_rules(flask_app, ids):
    """Package limits for sellers and the money rules of Activation. Returns a list of failure sentences."""
    bad = []

    def check(ok, what):
        print("  %s %s" % ("ok  " if ok else "FAIL", what))
        if not ok:
            bad.append(what)

    def client(uid):
        c = flask_app.test_client()
        with c.session_transaction() as s:
            s["csrf"] = "ci"; s["uid"] = uid
        return c

    # Payment entry is Administrator-only (core.require_admin_payment_entry). Most of the rules below were written when resellers and
    # collectors could also record payments; what they check is the ACCOUNTING (reseller cost, margins, revert, receipts, limits),
    # not who may enter the payment. So the entry gate is lifted for this long block only and put back before the S0 and
    # payment-entry checks at the end; the gate itself is tested there and in tests/test_money_integrity.py (PAY.*).
    _gate_stack = contextlib.ExitStack()
    _gate_stack.enter_context(payment_gate_lifted())

    names = {r: one("SELECT label FROM plans WHERE id = %s", (r,))["label"] for r in (1, 2, 3)}
    adm_pkgs = client(ids["admin"]).get("/my-packages").get_data(as_text=True)
    adm_home = client(ids["admin"]).get("/").get_data(as_text=True)
    # ---- sellers: only allocated packages, no package pages
    res, sub = client(ids["reseller"]), client(ids["subreseller"])
    for url in ("/plans", "/plans/new", "/plans/1/edit", "/policy", "/allocation", "/fees", "/reports/plans"):
        check(res.get(url).status_code == 403, "reseller is refused %s" % url)
    check(res.post("/plans/save", data={"_csrf": "ci", "name": "x"}).status_code == 403, "reseller cannot save a package")
    page = res.get("/my-packages").get_data(as_text=True)
    check(names[1] in page and names[2] in page and names[3] not in page, "reseller's My Packages shows only the 2 allocated")
    cost1 = float(one("SELECT price FROM user_plans WHERE user_id = %s AND plan_id = 1", (ids["reseller"],))["price"])
    shown = ("BDT %s" % "{:,.0f}".format(cost1)) in page or ("%.2f" % cost1) in page   # money shows 400 or 400.00
    check("Added by me" not in page and "Purchase Price" in page and shown and "Sub-reseller pays" in page and "pkg_del" not in page
          and "/plans/1/delete" not in page,
          "reseller's My Packages shows their own cost (%.2f), their own customers only, and no Delete" % cost1)
    _tot_subs = one("SELECT COUNT(*) AS n FROM subscribers")["n"]
    check("Added by me" in adm_pkgs and "Average margin" in adm_pkgs and "/plans/1/delete" in adm_pkgs
          and ">{:,}</b>".format(_tot_subs) in adm_pkgs,
          "admin's My Packages: summary cards count every customer (%d); each package has a Delete" % _tot_subs)
    act = res.get("/subscribers/activation").get_data(as_text=True)
    check(names[1] in act and names[3] not in act, "reseller's Activation lists only allocated packages")
    check('href="/plans"' not in res.get("/").get_data(as_text=True), "reseller's menu has no Package group")
    page = sub.get("/my-packages").get_data(as_text=True)
    check(all(names[k] not in page for k in names) and "Reseller pays" not in page,
          "sub-reseller with nothing allocated sees no package (and no Reseller pays column)")
    # Delete from My Packages: refused while customers use the package, done when none; comes back to My Packages
    _used = one("SELECT plan_id FROM subscribers WHERE plan_id IS NOT NULL LIMIT 1")["plan_id"]
    _d1 = client(ids["admin"]).post("/plans/%d/delete" % _used, data={"_csrf": "ci", "next": "/my-packages"})
    run("INSERT INTO plans (name, label, price, validity_days) VALUES ('ci-mp-del', 'CI MP Del', 10, 30)")
    _dp = one("SELECT id FROM plans WHERE name = 'ci-mp-del'")["id"]
    _d2 = client(ids["admin"]).post("/plans/%d/delete" % _dp, data={"_csrf": "ci", "next": "/my-packages"})
    _d3 = res.post("/plans/%d/delete" % _used, data={"_csrf": "ci", "next": "/my-packages"})
    check(_d1.headers.get("Location", "").endswith("/my-packages") and one("SELECT 1 AS x FROM plans WHERE id = %s", (_used,))
          and _d2.headers.get("Location", "").endswith("/my-packages") and not one("SELECT 1 AS x FROM plans WHERE id = %s", (_dp,))
          and _d3.status_code == 403,
          "My Packages Delete: a package in use is kept, an unused one is deleted, a reseller is refused")
    info = res.get("/subscribers/charge-info?u=banani.cafe&plan=3").get_json()
    check(info.get("price") is None, "reseller gets no price for an unallocated package")

    # ---- sellers' dashboard: their own customers expiring within 7 days
    run("UPDATE subscribers SET expiry_date = CURDATE() + INTERVAL 3 DAY, status = 'active' WHERE username = 'uttara.shop'")
    run("UPDATE subscribers SET expiry_date = CURDATE() + INTERVAL 1 DAY, status = 'active' WHERE username = 'badda.jewel'")
    _ex_old = one("SELECT expiry_time FROM subscribers WHERE username = 'uttara.shop'")["expiry_time"]
    run("UPDATE subscribers SET expiry_time = '15:30' WHERE username = 'uttara.shop'")
    home = res.get("/").get_data(as_text=True)
    run("UPDATE subscribers SET expiry_time = %s WHERE username = 'uttara.shop'", (_ex_old,))
    check('class="exp-at">' + one("SELECT expiry_date FROM subscribers WHERE username = 'uttara.shop'")["expiry_date"].strftime("%d %b %Y")
          + "<small>03:30 PM</small>" in home and ">Tomorrow</span>" in home,
          "reseller dashboard: Expiring soon shows the date and time beside Today / Tomorrow")
    check("Expiring soon subscribers" in home and "uttara.shop" in home and "badda.jewel" in home and "by karim_sub" in home,
          "reseller dashboard lists their own and their sub-reseller's expiring customers")
    check("gulshan.office" not in home, "reseller dashboard does not show the admin's expiring customer")
    home = sub.get("/").get_data(as_text=True)
    check("badda.jewel" in home and "uttara.shop" not in home, "sub-reseller dashboard lists only their own expiring customers")
    check("Expiring soon subscribers" not in adm_home and "gulshan.office" in adm_home, "admin dashboard keeps its own Expiring soon list")
    home = res.get("/").get_data(as_text=True)
    check(home.find("Reports &amp; Statistics") < home.find("Expiring soon subscribers"),
          "the seller list comes after Reports & Statistics")
    conn = db.connect()
    with conn.cursor() as cur:
        for k in range(23):                    # 23 more of the reseller's customers expiring this week: 25 in all
            cur.execute("INSERT INTO subscribers (username, full_name, status, expiry_date, created_by, plan_id) "
                        "VALUES (%s, 'Paging test', 'active', CURDATE() + INTERVAL %s DAY, 'karim', 1)", ("pg.user%02d" % k, k % 7))
    conn.commit(); conn.close()
    def rows(html):
        part = html[html.find('id="my-expiring"'):]
        part = part[:part.find("</section>")]
        return part.count("<li>")
    p1, p2 = res.get("/").get_data(as_text=True), res.get("/?page=2").get_data(as_text=True)
    check(rows(p1) == 20 and rows(p2) == 5 and "21–25 of 25" in p2,
          "20 expiring customers a page (page 1: %d, page 2: %d)" % (rows(p1), rows(p2)))

    # ---- activation money rules
    adm = client(ids["admin"])

    def activate(c, user, plan_id, **form):
        data = {"_csrf": "ci", "username": user, "plan_id": str(plan_id)}
        data.update(form)
        return c.post("/subscribers/activate", data=data)

    def state(user):
        r = one("SELECT id, balance, expiry_date FROM subscribers WHERE username = %s", (user,))
        p = one("SELECT amount, method, note FROM payments WHERE subscriber_id = %s ORDER BY id DESC LIMIT 1", (r["id"],))
        n = one("SELECT COUNT(*) AS c FROM payments WHERE subscriber_id = %s", (r["id"],))["c"]
        return float(r["balance"]), r["expiry_date"], p, n

    u = "uttara.salma"                                   # admin's customer, package 2 (800 + its taxes / fees)
    price = float(adm.get("/subscribers/charge-info?u=%s&plan=2" % u).get_json()["price"])
    plain = float(one("SELECT price FROM plans WHERE id = 2")["price"])
    check(price >= plain, "customer price %.2f includes the package price %.2f and its fees" % (price, plain))
    run("UPDATE subscribers SET balance = 1000 WHERE username = %s", (u,))
    b0, e0, _, n0 = state(u)
    activate(adm, u, 2)                                   # Payment switch off
    b1, e1, p1, n1 = state(u)
    check(abs(b1 - (1000 - price)) < 0.01 and e1 > e0 and n1 == n0 + 1 and p1["method"] == "balance" and abs(float(p1["amount"]) - price) < 0.01,
          "Payment off: package price taken from the subscriber balance (1000 -> %.2f)" % b1)
    activate(adm, u, 2, payment="on", method="cash", amount=str(price + 200))
    b2, e2, p2, _ = state(u)
    check(abs(b2 - (b1 + 200)) < 0.01 and e2 > e1 and p2["method"] == "cash" and abs(float(p2["amount"]) - price) < 0.01,
          "cash above the price: the extra 200 goes to the balance (%.2f -> %.2f)" % (b1, b2))
    activate(adm, u, 2, payment="on", method="cash", amount=str(price - 100))
    b3, e3, p3, _ = state(u)
    check(abs(b3 - (b2 - 100)) < 0.01 and e3 > e2 and p3["method"] == "cash+balance",
          "cash below the price: the missing 100 comes from the balance (%.2f -> %.2f)" % (b2, b3))
    run("UPDATE subscribers SET balance = 50 WHERE username = %s", (u,))
    b4, e4, _, n4 = state(u)
    activate(adm, u, 2, payment="on", method="balance")
    b5, e5, _, n5 = state(u)
    check(b5 == b4 and e5 == e4 and n5 == n4, "balance too low: refused, nothing changed")
    activate(adm, u, 2, payment="on", method="cash", amount="100")
    b6, e6, _, n6 = state(u)
    check(b6 == b4 and e6 == e4 and n6 == n4, "cash plus balance still short: refused, nothing changed")

    # ---- secrets are never written into settings pages
    run("INSERT INTO settings (skey, svalue) VALUES ('nat_token', 'tok-SECRET-123') ON DUPLICATE KEY UPDATE svalue = VALUES(svalue)")
    page = adm.get("/settings/log-engine").get_data(as_text=True)
    check("tok-SECRET-123" not in page and "Saved: leave empty" in page, "Log Engine API token is not written into the page")
    adm.post("/settings/log-engine", data={"_csrf": "ci", "nat_url": "http://127.0.0.1:8080", "nat_token": "", "nat_export_days": "7",
                                     "nat_export_rows": "100000", "authlog_days": "30", "archive_months": "12"})
    check(one("SELECT svalue FROM settings WHERE skey = 'nat_token'")["svalue"] == "tok-SECRET-123", "saving with an empty token box keeps the token")
    adm.post("/settings/log-engine", data={"_csrf": "ci", "nat_url": "http://127.0.0.1:8080", "nat_token": "", "clear_token": "1",
                                     "nat_export_days": "7", "nat_export_rows": "100000", "authlog_days": "30", "archive_months": "12"})
    check((one("SELECT svalue FROM settings WHERE skey = 'nat_token'") or {}).get("svalue", "") == "", "the tick box removes the saved token")
    run("INSERT INTO settings (skey, svalue) VALUES ('bkash_secret', 'bk-SECRET-9'), ('bkash_pass', 'bk-PASS-9') "
        "ON DUPLICATE KEY UPDATE svalue = VALUES(svalue)")
    page = adm.get("/settings/gateway/bkash").get_data(as_text=True)
    check("bk-SECRET-9" not in page and "bk-PASS-9" not in page, "bKash secret and password are not written into the page")

    # ---- expiry time
    import noc
    def exp_row(user):
        r = one("SELECT expiry_date, expiry_time FROM subscribers WHERE username = %s", (user,))
        e = one("SELECT value FROM radcheck WHERE username = %s AND attribute = 'Expiration'", (user,))
        return r["expiry_date"], r["expiry_time"], (e or {}).get("value", "")
    t = "dhanmondi.tanvir"                               # expired admin customer, package 1
    price1 = adm.get("/subscribers/charge-info?u=%s&plan=1" % t).get_json()["price"]
    before = datetime.now()
    activate(adm, t, 1, payment="on", method="cash", amount=str(price1))
    d, tm, exp = exp_row(t)
    now_ok = tm is not None and abs((datetime.combine(TODAY, datetime.strptime(tm, "%H:%M").time()) - before.replace(second=0, microsecond=0)).total_seconds()) <= 120
    check(now_ok and exp.endswith(tm + ":00"), "activation ends at the time of activation (%s, RADIUS: %s)" % (tm, exp))
    activate(adm, t, 1, payment="on", method="cash", amount=str(price1))
    d2, tm2, _ = exp_row(t)
    check(d2 > d and tm2 == tm, "renewing a running account keeps its time (%s -> %s, %s)" % (d, d2, tm2))
    target = (TODAY + timedelta(days=90)).isoformat()
    activate(adm, t, 1, payment="on", method="cash", amount="9999", custom="on", expiry=target, expiry_time="15:45")
    d3, tm3, exp3 = exp_row(t)
    check(d3.isoformat() == target and tm3 == "15:45" and exp3.endswith("15:45:00"),
          "custom expiry keeps the typed date and time (%s %s, RADIUS: %s)" % (d3, tm3, exp3))
    activate(adm, t, 1, payment="on", method="cash", amount="9999", custom="on", expiry=target, expiry_time="25:99")
    check(exp_row(t)[1] == "15:45", "an invalid time is refused")
    run("UPDATE subscribers SET expiry_date = CURDATE(), expiry_time = NULL, grace_until = NULL WHERE username = 'mirpur.rahim'")
    due = one("SELECT COUNT(*) AS c FROM subscribers s LEFT JOIN plans p ON p.id = s.plan_id WHERE s.username = 'mirpur.rahim' "
              "AND " + noc.END_MOMENT + " <= NOW()")["c"]
    check(due == 0 or datetime.now().strftime("%H:%M") >= "23:59", "auto-disconnect waits until the end of the last day (not midnight)")
    past = (datetime.now() - timedelta(minutes=5)).strftime("%H:%M")
    run("UPDATE subscribers SET expiry_time = %s WHERE username = 'mirpur.rahim'", (past,))
    due = one("SELECT COUNT(*) AS c FROM subscribers s LEFT JOIN plans p ON p.id = s.plan_id WHERE s.username = 'mirpur.rahim' "
              "AND " + noc.END_MOMENT + " <= NOW()")["c"]
    check(due == 1 or past > datetime.now().strftime("%H:%M"), "auto-disconnect starts at the subscriber's own expiry time")

    r = "banani.cafe"                                    # the reseller's customer
    run("UPDATE subscribers SET plan_id = 1, balance = 0 WHERE username = %s", (r,))
    cost = float(one("SELECT price FROM user_plans WHERE user_id = %s AND plan_id = 1", (ids["reseller"],))["price"])
    rb0 = float(one("SELECT balance FROM panel_admins WHERE id = %s", (ids["reseller"],))["balance"])
    info = res.get("/subscribers/charge-info?u=%s&plan=1" % r).get_json()
    activate(res, r, 1, payment="on", method="cash", amount=str(info["price"] + 50))
    sb, _, sp, _ = state(r)
    rb1 = float(one("SELECT balance FROM panel_admins WHERE id = %s", (ids["reseller"],))["balance"])
    check(abs(rb1 - (rb0 - cost - 50)) < 0.01 and abs(sb - 50) < 0.01,      # owner's rule, 2026-12-25: the extra is paid in
          "reseller activation: reseller pays %.2f and the customer's extra 50, which goes to the customer's balance" % cost)
    activate(res, r, 3, payment="on", method="cash", amount="9999")
    check(abs(float(one("SELECT balance FROM panel_admins WHERE id = %s", (ids["reseller"],))["balance"]) - rb1) < 0.01,
          "reseller cannot activate an unallocated package")

    # ---- Ledger Reports
    led = adm.get("/ledger").get_data(as_text=True)
    check(all(t in led for t in ("led-type t-invoice", "led-type t-profit", "led-type t-package-cost", "led-type t-topup", "banani.cafe", "karim")),
          "admin ledger shows invoices, profit, package cost and balance top-ups")
    check(res.get("/ledger").status_code == 403 and 'href="/ledger"' not in res.get("/").get_data(as_text=True),
          "reseller without the Ledger permission is refused and has no menu link")
    run("INSERT INTO role_funcs (role, fkey, allowed) VALUES ('reseller', 'led.module', 1) ON DUPLICATE KEY UPDATE allowed = 1")
    res2 = client(ids["reseller"])
    r = res2.get("/ledger")
    page = r.get_data(as_text=True)
    check(r.status_code == 200 and 'href="/ledger"' in res2.get("/").get_data(as_text=True), "with the permission the reseller opens the ledger")
    def side_menu(html):
        return html.split('<nav class="nav"', 1)[-1].split("</nav>", 1)[0]
    for who, cl in (("admin", adm), ("reseller", res2)):
        m = side_menu(cl.get("/").get_data(as_text=True))
        acct = m.split('data-key="acct"', 1)[-1].split("</details>", 1)[0] if 'data-key="acct"' in m else ""
        check(m.count('href="/ledger"') == 1 and 'href="/ledger"' in acct,
              "%s menu shows Ledger Reports once, under Accounting" % who)
    check("banani.cafe" in page and "led-type t-package-cost" in page and "uttara.salma" not in page,
          "reseller sees their own and their customers' entries, not the admin's customers")
    check(sub.get("/ledger").status_code == 403, "the sub-reseller role still needs its own permission")
    check(res2.get("/payments").status_code == 403 and res2.get("/dues").status_code == 403,
          "the Ledger tick does not open the rest of Accounting (Payments, Dues)")
    check(res2.get("/ledger.csv").status_code == 403, "export needs the Export tick")
    run("INSERT INTO role_funcs (role, fkey, allowed) VALUES ('reseller', 'led.export', 1) ON DUPLICATE KEY UPDATE allowed = 1")
    res2 = client(ids["reseller"])
    prof = adm.get("/ledger?type=profit").get_data(as_text=True)
    check("led-type t-profit" in prof and "led-type t-package-cost" not in prof and "led-type t-invoice" not in prof,
          "type filter shows only that type")
    c = res2.get("/ledger.csv")
    x = res2.get("/ledger.xlsx")
    import zipfile as _zf, io as _io
    try:
        sheet = _zf.ZipFile(_io.BytesIO(x.data)).read("xl/worksheets/sheet1.xml").decode()
    except Exception:
        sheet = ""
    check(c.status_code == 200 and "banani.cafe" in c.get_data(as_text=True) and x.status_code == 200 and "banani.cafe" in sheet,
          "CSV and Excel exports work and hold the reseller's entries")
    cost_row = one("SELECT balance_after FROM user_ledger WHERE user_id = %s AND method = 'activation' ORDER BY id DESC LIMIT 1", (ids["reseller"],))
    check(cost_row is not None and ("{:,.2f}".format(float(cost_row["balance_after"]))) in page,
          "package cost row shows the reseller's balance after the charge")

    # ---- bKash Payments (seed: one completed portal renewal TR0011CI, one pending reseller top-up TR0011CJ)
    bk = adm.get("/bkash-payments").get_data(as_text=True)
    check("TR0011CI" in bk and "TR0011CJ" in bk and "BKCI1" in bk and "Completed" in bk and "Pending" in bk,
          "admin sees portal renewals and reseller top-ups with Trx ID and status")
    bk = adm.get("/bkash-payments?status=completed").get_data(as_text=True)
    check("TR0011CI" in bk and "TR0011CJ" not in bk, "status filter shows only completed payments")
    run("DELETE FROM role_funcs WHERE role = 'reseller' AND fkey LIKE 'bkp.%%'")
    res3 = client(ids["reseller"])
    check(res3.get("/bkash-payments").status_code == 403 and 'href="/bkash-payments"' not in res3.get("/").get_data(as_text=True),
          "reseller without the bKash Payments permission is refused and has no menu link")
    run("INSERT INTO role_funcs (role, fkey, allowed) VALUES ('reseller', 'bkp.module', 1) ON DUPLICATE KEY UPDATE allowed = 1")
    res3 = client(ids["reseller"])
    bk = res3.get("/bkash-payments").get_data(as_text=True)
    check("TR0011CJ" in bk and "TR0011CI" not in bk, "with the permission the reseller sees their own top-ups, not the admin's customers")
    for who, cl in (("admin", adm), ("reseller", res3)):
        m = side_menu(cl.get("/").get_data(as_text=True))
        acct = m.split('data-key="acct"', 1)[-1].split("</details>", 1)[0] if 'data-key="acct"' in m else ""
        check(m.count('href="/bkash-payments"') == 1 and 'href="/bkash-payments"' in acct,
              "%s menu shows bKash Payments once, under Accounting" % who)
    check(res3.get("/payments").status_code == 403 and res3.get("/bkash-payments.csv").status_code == 403,
          "the bKash tick does not open Payments, and export needs its own tick")
    c, x = adm.get("/bkash-payments.csv"), adm.get("/bkash-payments.xlsx")
    check(c.status_code == 200 and "TR0011CI" in c.get_data(as_text=True) and x.status_code == 200 and x.data[:2] == b"PK",
          "admin CSV and Excel exports work")

    # ---- bKash amount check fails closed (no DB rows touched: mark/audit/commit are recorded, not run)
    import bkash as _bk
    _marks, _audits = [], []
    _orig = (_bk.mark, _bk.core.audit, _bk.core.commit, _bk.call, _bk.token)
    _bk.mark = lambda flow, rid, status, msg: _marks.append((flow, rid, status, msg))
    _bk.core.audit = lambda *a, **k: _audits.append(a)
    _bk.core.commit = lambda: None
    try:
        _row = {"id": 999001, "amount": 500, "fee": 7.5, "payment_id": "PAYX"}
        check(_bk._amount_ok("portal", _row, {"amount": "507.50", "trxID": "T1"}) and not _marks,
              "exact bKash amount (500 + 7.5 fee) is accepted")
        check(not _bk._amount_ok("portal", _row, {"trxID": "T2"}) and _marks[-1][2] == "failed"
              and "WITHOUT AN AMOUNT" in _marks[-1][3], "bKash answer without an amount is refused, not credited")
        check(not _bk._amount_ok("topup", _row, {"amount": 0, "trxID": "T3"}), "zero bKash amount is refused")
        check(not _bk._amount_ok("topup", _row, {"amount": "abc", "trxID": "T4"}), "unreadable bKash amount is refused")
        check(not _bk._amount_ok("portal", _row, {"amount": 100, "trxID": "T5"})
              and "BUT 507.50 WAS EXPECTED" in _marks[-1][3], "wrong bKash amount is refused")
        _bk.token = lambda: "t"
        _bk.call = lambda step, body, **k: ({"statusCode": "0000", "transactionStatus": "Completed", "trxID": "T6"}
                                            if step == "execute" else
                                            {"statusCode": "0000", "transactionStatus": "Completed",
                                             "trxID": "T6", "amount": "507.50"})
        _state, _data = _bk.confirm("PAYX", "portal", 999001)
        check(_state == "completed" and _bk._paid(_data) == 507.5,
              "execute without an amount falls back to the status answer, which carries it")
    finally:
        _bk.mark, _bk.core.audit, _bk.core.commit, _bk.call, _bk.token = _orig

    # ---- TOTP two-factor (RFC 6238 test vector) and settings encryption
    import totp as _totp
    check(_totp._hotp("GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ", 1) == "287082",
          "TOTP matches the RFC 6238 test vector (t=59)")
    _sec = _totp.new_secret()
    check(_totp.verify(_sec, _totp._hotp(_sec, int(time.time()) // 30))
          and not _totp.verify(_sec, "000000" if _totp._hotp(_sec, int(time.time()) // 30) != "000000" else "111111"),
          "a fresh TOTP secret verifies its own code and refuses a wrong one")
    _codes = _totp.new_backup_codes()
    check(len(_codes) == 8 and _totp.hash_backup_code(_codes[0]) != _codes[0]
          and _totp.hash_backup_code(_codes[0].replace("-", "")) == _totp.hash_backup_code(_codes[0]),
          "backup codes are generated and hashed (dashes ignored)")
    try:
        from cryptography.fernet import Fernet as _Fernet
        os.environ["PANEL_SETTINGS_KEY"] = _Fernet.generate_key().decode()
    except Exception:
        os.environ["PANEL_SETTINGS_KEY"] = "not-a-real-key"
    db._fernet, db._fernet_tried = None, False
    if db._get_fernet() is not None:
        _enc = db.encrypt_value("s3cret")
        check(_enc.startswith("enc:v1:") and db.decrypt_value(_enc) == "s3cret"
              and db.decrypt_value("plain") == "plain",
              "secret settings encrypt/decrypt round-trip; plaintext passes through")
    else:
        check(db.encrypt_value("s3cret") == "s3cret",
              "without cryptography the settings encryption falls back to plaintext")
    os.environ.pop("PANEL_SETTINGS_KEY", None)
    db._fernet, db._fernet_tried = None, False
    check(adm.get("/login/2fa").status_code == 302,
          "/login/2fa without a pending sign-in redirects to /login")
    check("Two-factor authentication" in adm.get("/profile").get_data(as_text=True),
          "profile page offers two-factor setup")
    check(db.decrypt_value("enc:v1:gAAAAnot-readable") == "",
          "an encrypted setting that cannot be read comes back empty, never as the ciphertext")
    check(db.unreadable_secrets([("smtp_pass", "enc:v1:xyz"), ("isp_name", "Dhaka")]) == ["smtp_pass"],
          "unreadable encrypted settings are listed for the dashboard")

    # full sign-in with two-factor on: password -> code page -> dashboard; the same code cannot be used twice
    _s2 = _totp.new_secret()
    run("UPDATE panel_admins SET totp_secret = %s, totp_enabled = 1, totp_last_step = 0, totp_backup_codes = %s WHERE id = %s",
        (_s2, json.dumps([_totp.hash_backup_code("1111-2222")]), ids["staff"]))
    _uname = one("SELECT username FROM panel_admins WHERE id = %s", (ids["staff"],))["username"]

    def _tf_login():
        lc = flask_app.test_client()
        with lc.session_transaction() as s:
            s["csrf"] = "ci"
        r1 = lc.post("/login", data={"_csrf": "ci", "username": _uname, "password": "Ci-Pages-123"})
        with lc.session_transaction() as s:
            tok = s.get("csrf", "ci")
        return lc, r1, tok
    lc, r1, tok = _tf_login()
    page2 = lc.get("/login/2fa")
    check(r1.headers.get("Location", "").endswith("/login/2fa") and page2.status_code == 200
          and "Two-factor code" in page2.get_data(as_text=True),
          "with two-factor on, the password leads to the code page (reachable before sign-in)")
    wrong = lc.post("/login/2fa", data={"_csrf": tok, "code": "12345"})
    check(wrong.status_code == 200 and "Wrong code" in wrong.get_data(as_text=True), "a wrong code is refused")
    _code = _totp._hotp(_s2, int(time.time()) // 30)
    good = lc.post("/login/2fa", data={"_csrf": tok, "code": _code})
    check(good.status_code == 302 and "/login" not in good.headers.get("Location", "")
          and lc.get("/profile").status_code == 200, "the right code signs in")
    lc2, _, tok2 = _tf_login()
    again = lc2.post("/login/2fa", data={"_csrf": tok2, "code": _code})
    check(again.status_code == 200 and "Wrong code" in again.get_data(as_text=True), "the same code cannot be used twice")
    lc3, _, tok3 = _tf_login()
    bk1 = lc3.post("/login/2fa", data={"_csrf": tok3, "code": "1111-2222"})
    lc4, _, tok4 = _tf_login()
    bk2 = lc4.post("/login/2fa", data={"_csrf": tok4, "code": "1111-2222"})
    check(bk1.status_code == 302 and bk2.status_code == 200, "a backup code works once")
    st = client(ids["staff"])
    off = st.post("/profile", data={"_csrf": "ci", "section": "2fa_disable", "current": "Ci-Pages-123", "code": "000000"})
    check(one("SELECT totp_enabled FROM panel_admins WHERE id = %s", (ids["staff"],))["totp_enabled"] == 1,
          "switching two-factor off needs a valid code, not only the password")
    run("UPDATE panel_admins SET totp_secret = '', totp_enabled = 0, totp_backup_codes = NULL, totp_last_step = 0 WHERE id = %s",
        (ids["staff"],))
    run("DELETE FROM audit_log WHERE action = '2fa_failed'")

    # ---- customer portal pages (signed in as a customer) and the portal bottom nav
    pc = flask_app.test_client()
    with pc.session_transaction() as s:
        s["csrf"] = "ci"; s["cid"] = one("SELECT id FROM subscribers WHERE username = 'uttara.shop'")["id"]
    p_home, p_pay = pc.get("/portal"), pc.get("/portal/pay")
    p_html = p_home.get_data(as_text=True)
    check(p_home.status_code == 200 and p_pay.status_code in (200, 302) and 'class="pt-bottom-nav"' in p_html
          and 'href="/portal#invoices"' in p_html and 'id="invoices"' in p_html and 'id="usage"' in p_html,
          "customer portal and pay page open, with the bottom nav and its #usage / #invoices targets")
    _psid = one("SELECT id FROM subscribers WHERE username = 'uttara.shop'")["id"]
    run("INSERT INTO sub_charges (subscriber_id, name, amount, created_by) VALUES (%s, 'CI portal router fee', 250, 'admin')", (_psid,))
    pc.post("/portal/photo/save", data={"_csrf": "ci", "remove": "1"})      # no photo left from an earlier run
    _ph = pc.get("/portal").get_data(as_text=True)
    _photo_anon = flask_app.test_client().get("/portal/photo")
    check(all('id="%s"' % k in _ph for k in ("overview", "invoices", "ledger", "payments", "account"))
          and 'class="pp-logo"' in _ph and 'class="ph-stats"' in _ph and "CI portal router fee" in _ph
          and "Unpaid" in _ph and 'data-l="Debit"' in _ph and 'data-cards="off"' in _ph and 'href="/portal#ledger"' in _ph
          and pc.get("/portal/photo").status_code == 404 and _photo_anon.status_code in (302, 404)
          and 'class="pp-logo"' in flask_app.test_client().get("/portal/login").get_data(as_text=True),
          "portal redesign: logo, profile tiles, Overview / Invoices / Ledger / Payments / My details tabs, extra charges show as unpaid")
    run("DELETE FROM sub_charges WHERE name = 'CI portal router fee'")
    # ---- portal sign-in stays until Sign out (customers only); staff keep the 12-hour limit
    _ss = flask_app.session_interface.get_signing_serializer(flask_app)
    _cookie_name = flask_app.config.get("SESSION_COOKIE_NAME", "session")

    def _old_cookie(data, hours):
        _real, _then = time.time, time.time() - hours * 3600
        time.time = lambda: _then
        try:
            return _ss.dumps(dict(data, _permanent=True))
        finally:
            time.time = _real

    def _client_with(val):
        c = flask_app.test_client()
        c.set_cookie(_cookie_name, val)
        return c

    _upw = one("SELECT value FROM radcheck WHERE username = 'uttara.shop' AND attribute = 'Cleartext-Password'")["value"]

    def _portal_login(c):
        with c.session_transaction() as _s:
            _s["csrf"] = "ci"
        return c.post("/portal/login", data={"_csrf": "ci", "username": "uttara.shop", "password": _upw})

    _lc = flask_app.test_client()
    _lr = _portal_login(_lc)
    _sc = _lr.headers.get("Set-Cookie", "")
    _exp = re.search(r"Expires=([^;]+)", _sc)
    _exp_days = int(((datetime.strptime(_exp.group(1).strip(), "%a, %d %b %Y %H:%M:%S GMT") - datetime(1970, 1, 1)).total_seconds()
                     - time.time()) // 86400) if _exp else 0
    _adm_id = one("SELECT id FROM panel_admins WHERE username = 'admin'")["id"]
    _cust_old = _client_with(_old_cookie({"cid": _psid, "csrf": "ci"}, 24 * 30)).get("/portal")
    _staff_old = _client_with(_old_cookie({"uid": _adm_id, "csrf": "ci"}, 13)).get("/")
    _staff_new = _client_with(_old_cookie({"uid": _adm_id, "csrf": "ci"}, 1)).get("/")
    _both = _client_with(_old_cookie({"uid": _adm_id, "cid": _psid, "csrf": "ci"}, 13))
    _both_portal, _both_staff = _both.get("/portal"), _both.get("/")
    check(_lr.status_code == 302 and _exp_days >= 390 and _cust_old.status_code == 200
          and _staff_old.status_code == 302 and "/login" in _staff_old.headers.get("Location", "")
          and _staff_new.status_code == 200 and _both_portal.status_code == 200
          and _both_staff.status_code == 302 and "/login" in _both_staff.headers.get("Location", ""),
          "a customer stays signed in (400-day cookie, still in after 30 days away); staff are still signed out after 12 hours")
    _lc.get("/portal")
    run("UPDATE radcheck SET value = 'ci-new-pass' WHERE username = 'uttara.shop' AND attribute = 'Cleartext-Password'")
    _after_pw = _lc.get("/portal")
    run("UPDATE radcheck SET value = %s WHERE username = 'uttara.shop' AND attribute = 'Cleartext-Password'", (_upw,))
    _lc2 = flask_app.test_client()
    _portal_login(_lc2)
    with _lc2.session_transaction() as _s2:
        _csrf2 = _s2.get("csrf", "")
    _in = _lc2.get("/portal").status_code
    _lc2.post("/portal/logout", data={"_csrf": _csrf2})
    _out = _lc2.get("/portal")
    check(_after_pw.status_code == 302 and _in == 200 and _out.status_code == 302,
          "a portal sign-in ends when the password is changed, and when the customer presses Sign out")
    run("DELETE FROM audit_log WHERE action IN ('portal_login', 'portal_login_failed')")
    # ---- portal: live speed JSON, own photo upload / remove
    _rate = pc.get("/portal/rate")
    _png = b"\x89PNG\r\n\x1a\n" + b"\0" * 64
    import io as _io
    _up = pc.post("/portal/photo/save", data={"_csrf": "ci", "file": (_io.BytesIO(_png), "me.png")},
                  content_type="multipart/form-data", headers={"X-Requested-With": "fetch"})
    _got = pc.get("/portal/photo")
    _got_ok = _got.status_code == 200 and _got.data[1:4] == b"PNG"
    _got.close()
    _bad = pc.post("/portal/photo/save", data={"_csrf": "ci", "file": (_io.BytesIO(b"GIF89a....."), "x.gif")},
                   content_type="multipart/form-data", headers={"X-Requested-With": "fetch"})
    _home_ph = pc.get("/portal").get_data(as_text=True)
    _rm = pc.post("/portal/photo/save", data={"_csrf": "ci", "remove": "1"})
    check(_rate.status_code == 200 and set(_rate.get_json()) >= {"online", "known", "down", "up"}
          and flask_app.test_client().get("/portal/rate").status_code in (302, 404)
          and _up.get_json() == {"ok": True, "error": None} and _got.status_code == 200 and _got.data.startswith(b"\x89PNG")
          and _bad.status_code == 400 and 'data-rate-src="/portal/rate"' in _home_ph and 'src="/portal/photo?v=' in _home_ph and _rm.status_code == 302 and pc.get("/portal/photo").status_code == 404,
          "portal: live speed chart data, and the customer can upload (PNG/JPG only) and remove their own photo")

    # ---- a reseller's customer pays in the portal with bKash: renewed, the reseller gets only the profit (owner's rule, 2026-12-25)
    import bkash as _bk
    _sh = one("SELECT * FROM subscribers WHERE username = 'uttara.shop'")
    _res_before = float(one("SELECT balance FROM panel_admins WHERE id = %s", (ids["reseller"],))["balance"])
    _cost = float(one("SELECT price FROM user_plans WHERE user_id = %s AND plan_id = %s", (ids["reseller"], _sh["plan_id"]))["price"])
    run("REPLACE INTO settings (skey, svalue) VALUES ('bkash_on', '1'), ('bkash_key', 'k'), ('bkash_secret', 's'), "
        "('bkash_user', 'u'), ('bkash_pass', 'p'), ('sub_self_activation', '1')")
    _terms_html = pc.get("/portal").get_data(as_text=True)
    with flask_app.test_request_context("/portal"):
        import mod_portal as _mp
        _t = _mp.pay_terms(dict(_sh, plan_price=one("SELECT price FROM plans WHERE id = %s", (_sh["plan_id"],))["price"],
                                validity_days=30))
    run("INSERT INTO portal_payments (subscriber_id, amount, fee, days, token, payment_id) VALUES (%s, %s, 0, 30, 'citok', 'CIPAY1')",
        (_sh["id"], _t["amount"]))
    _row = one("SELECT * FROM portal_payments WHERE token = 'citok'")
    _led0 = one("SELECT COALESCE(MAX(id), 0) AS m FROM user_ledger")["m"]
    with flask_app.test_request_context("/portal"):
        _done = _bk.settle_portal(_row, {"trxID": "CITRX1", "amount": "%.2f" % _t["amount"]})
        _again = _bk.settle_portal(_row, {"trxID": "CITRX1", "amount": "%.2f" % _t["amount"]})
    _res_after = float(one("SELECT balance FROM panel_admins WHERE id = %s", (ids["reseller"],))["balance"])
    _sh2 = one("SELECT expiry_date, status FROM subscribers WHERE id = %s", (_sh["id"],))
    _led = run_q("SELECT amount, method FROM user_ledger WHERE user_id = %s AND id > %s ORDER BY id", (ids["reseller"], _led0))
    check(_t["ok"] and _t["seller"] and "btn-bkash" in _terms_html and _done and not _again
          and abs(_res_after - (_res_before + _t["amount"] - _cost)) < 0.01
          and [(float(r["amount"]), r["method"]) for r in _led] == [(round(_t["amount"] - _cost, 2), "profit")]
          and _sh2["status"] == "active" and _sh2["expiry_date"] > (_sh["expiry_date"] or date.today()),
          "a reseller's customer pays by bKash in the portal: %.2f paid, the reseller gets what is left of it after their %.2f (cost), customer renewed, paid only once" % (_t["amount"], _cost))
    run("DELETE FROM settings WHERE skey IN ('bkash_on', 'bkash_key', 'bkash_secret', 'bkash_user', 'bkash_pass')")
    _slash = flask_app.test_client().get("/portal/")
    _junk = flask_app.test_client().get("/portal/nothing-here")
    check(_slash.status_code == 302 and _slash.headers.get("Location", "").endswith("/portal")
          and "/login" not in _junk.headers.get("Location", ""),
          "/portal/ (with the slash) goes to the portal, and unknown portal addresses never land on the staff sign-in")
    run("REPLACE INTO settings (skey, svalue) VALUES ('portal_on', '0')")
    _off_anon = flask_app.test_client().get("/portal")
    _off_staff = adm.get("/portal")
    run("REPLACE INTO settings (skey, svalue) VALUES ('portal_on', '1')")
    check(_off_anon.status_code == 404 and "গ্রাহক পোর্টাল এখন বন্ধ" in _off_anon.get_data(as_text=True)
          and "Customer portal is switched off" in _off_staff.get_data(as_text=True)
          and "/settings/subscriber" in _off_staff.get_data(as_text=True),
          "a switched-off portal explains itself (customers: not available; staff: where to turn it on)")
    # the Customer Portal switch saves even when another field on the form is bad (old serial prefix with letters)
    run("REPLACE INTO settings (skey, svalue) VALUES ('portal_on', '0'), ('serial_prefix', 'RN-01')")
    _sv = adm.post("/settings/subscriber", data={"_csrf": "ci", "portal_on": "on", "grace_days": "500", "serial_prefix": "RN-01"})
    _sv_page = adm.get("/settings/subscriber").get_data(as_text=True)
    check(_sv.status_code == 302 and one("SELECT svalue FROM settings WHERE skey = 'portal_on'")["svalue"] == "1"
          and one("SELECT svalue FROM settings WHERE skey = 'serial_prefix'")["svalue"] == "RN-01"
          and "Serial Number Start" in _sv_page and "novalidate" in _sv_page
          and flask_app.test_client().get("/portal").status_code == 302,
          "Settings > Subscriber: Customer Portal turns on even with a bad serial number / grace days (those keep their old value and are named)")
    run("REPLACE INTO settings (skey, svalue) VALUES ('serial_prefix', '')")
    # the switch alone saves on flip (fetch), only for admins
    _st = flask_app.test_client()
    with _st.session_transaction() as _s:
        _s["csrf"] = "ci"; _s["uid"] = ids["staff"]
    _f_off = adm.post("/settings/subscriber/portal", data={"_csrf": "ci", "on": "0"}, headers={"X-Requested-With": "fetch"})
    _off_db = one("SELECT svalue FROM settings WHERE skey = 'portal_on'")["svalue"]
    _f_staff = _st.post("/settings/subscriber/portal", data={"_csrf": "ci", "on": "1"}, headers={"X-Requested-With": "fetch"})
    _f_on = adm.post("/settings/subscriber/portal", data={"_csrf": "ci", "on": "1"}, headers={"X-Requested-With": "fetch"})
    check(_f_off.get_json() == {"ok": True, "on": False} and _off_db == "0" and _f_staff.status_code == 403
          and _f_on.get_json() == {"ok": True, "on": True}
          and one("SELECT svalue FROM settings WHERE skey = 'portal_on'")["svalue"] == "1"
          and 'data-save="/settings/subscriber/portal"' in adm.get("/settings/subscriber").get_data(as_text=True),
          "Settings > Subscriber: the Customer Portal switch saves the moment it is flipped (admins only)")
    _css = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "panel", "static", "css", "app.css"), encoding="utf-8").read()
    _sw = re.search(r'\.switch input\[type="checkbox"\] \{([^}]*)\}', _css)
    check(bool(_sw) and "width: 100%" in _sw.group(1) and "height: 100%" in _sw.group(1)
          and _css.rindex('.switch input[type="checkbox"] {') > _css.index('input[type="checkbox"], input[type="radio"] {'),
          "every on/off switch answers a click anywhere on it (the 16px checkbox default does not shrink it)")
    _js = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "panel", "static", "js", "app.js"), encoding="utf-8").read()
    _base = adm.get("/subscribers").get_data(as_text=True)
    check("var MENU_WAIT = 5000;" in _js and '"mouseenter"' in _js and "navIdle" in _js and "hover-menu" in _base
          and 'id="i-users3"' in _base and re.search(r'data-key="subs"[^>]*>\s*<summary[^>]*><svg class="i"[^>]*><use href="#i-users3"', _base),
          "menu: submenus open on hover and close 5 s later (desktop), the phone menu hides 5 s after the last touch; Subscribers has the three-person icon")
    # ---- Settings > General: Logo & Favicon card (upload shows "Custom", remove goes back to built-in)
    import io as _bio
    _set0 = adm.get("/settings").get_data(as_text=True)
    _png1 = bytes([0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A]) + bytes(64)
    _upl = adm.post("/settings/brand/favicon", data={"_csrf": "ci", "file": (_bio.BytesIO(_png1), "f.png")},
                    content_type="multipart/form-data")
    _set1 = adm.get("/settings").get_data(as_text=True)
    _rmv = adm.post("/settings/brand/favicon", data={"_csrf": "ci", "remove": "1"})
    _set2 = adm.get("/settings").get_data(as_text=True)
    check('id="branding"' in _set0 and _set0.count('enctype="multipart/form-data"') >= 2 and "brand-dlg" not in _set0
          and _upl.status_code == 302 and 'src="/branding/favicon?v=' in _set1 and _rmv.status_code == 302
          and 'src="/branding/favicon?v=' not in _set2,
          "Settings > General has a Logo & Favicon card: upload shows the new icon, Remove goes back to the built-in one")

    # ---- the dashboard has no Offline ONUs list any more (the owner's choice); Network > ONUs still matches customers
    run("INSERT INTO net_devices (name, kind, ip, created_by) VALUES ('CI-OLT-Admin', 'olt', '10.9.0.1', 'admin')")
    _olt_a = one("SELECT id FROM net_devices WHERE name = 'CI-OLT-Admin'")["id"]
    run("INSERT INTO onus (olt_id, name, serial, username, pon_port, rx_dbm, status, last_seen) VALUES "
        "(%s, 'ONU-CI-LOS', 'ZTEG0001', '', '0/1', NULL, 'los', NOW() - INTERVAL 5 MINUTE), "
        "(%s, 'ONU-CI-OFF', 'ZTEG0002', '', '0/2', -27.10, 'offline', NOW() - INTERVAL 1 HOUR)", (_olt_a, _olt_a))
    _adm_home = adm.get("/").get_data(as_text=True)
    _adm_page2 = adm.get("/?onu_page=2&onu_st=los")
    run("REPLACE INTO role_perms (role, module, level) VALUES ('reseller', 'network', 'view')")
    run("INSERT INTO role_funcs (role, fkey, allowed) VALUES ('reseller', 'onu.view', 1) ON DUPLICATE KEY UPDATE allowed = 1")
    _res_home = client(ids["reseller"]).get("/").get_data(as_text=True)
    run("DELETE FROM role_perms WHERE role = 'reseller' AND module = 'network'")
    run("DELETE FROM role_funcs WHERE role = 'reseller' AND fkey = 'onu.view'")
    check(all('id="offline-onus"' not in h and "Offline ONUs" not in h and "ONU-CI-LOS" not in h and "onu-off" not in h
              for h in (_adm_home, _res_home)) and _adm_page2.status_code == 200,
          "the dashboard shows no Offline ONUs list, for the admin or a reseller with ONU access (old ?onu_page links still open)")
    # which customer uses an unlinked ONU: ONU name = PPPoE username, or ONU MAC = the customer's bound MAC
    _a_sub = one("SELECT id, username FROM subscribers WHERE created_by NOT IN ('karim', 'karim_sub') ORDER BY id LIMIT 1")
    _b_sub = one("SELECT id, username FROM subscribers WHERE created_by NOT IN ('karim', 'karim_sub') ORDER BY id DESC LIMIT 1")
    run("UPDATE subscribers SET mac_bind = 'AA:BB:CC:00:11:22' WHERE id = %s", (_b_sub["id"],))
    run("INSERT INTO onus (olt_id, name, serial, mac, status, last_seen) VALUES "
        "(%s, %s, 'ZTEGNAME01', '', 'los', NOW()), (%s, 'ONU-CI-BYMAC', 'ZTEGMAC01', 'aa-bb-cc-00-11-22', 'offline', NOW())",
        (_olt_a, _a_sub["username"].upper(), _olt_a))
    _onu_page = adm.get("/onus?olt=%d&per=100" % _olt_a).get_data(as_text=True)
    _row_name = _onu_page.split("ZTEGNAME01", 1)[-1].split("</tr>", 1)[0]
    _row_mac = _onu_page.split("ZTEGMAC01", 1)[-1].split("</tr>", 1)[0]
    check('value="%s"' % _a_sub["username"] in _row_name and "auto by ONU name" in _row_name
          and 'value="%s"' % _b_sub["username"] in _row_mac and "auto by MAC" in _row_mac,
          "Network > ONUs shows the customer of unlinked ONUs found by ONU name or MAC, with a Link button")
    _oid = one("SELECT id FROM onus WHERE name = 'ONU-CI-BYMAC'")["id"]
    _lk = adm.post("/onus/%d/map" % _oid, data={"_csrf": "ci", "username": _b_sub["username"], "next": "/onus?olt=%d" % _olt_a})
    check(one("SELECT username FROM onus WHERE id = %s", (_oid,))["username"] == _b_sub["username"]
          and _lk.headers.get("Location", "").endswith("/onus?olt=%d" % _olt_a), "Link saves the match and comes back to the list")
    run("UPDATE subscribers SET mac_bind = '' WHERE id = %s", (_b_sub["id"],))
    # online ONUs too, by the MAC of the customer's live PPPoE session
    _live = one("SELECT r.username, s.id FROM radacct r JOIN subscribers s ON s.username = r.username "
                "WHERE r.acctstoptime IS NULL AND s.created_by NOT IN ('karim', 'karim_sub') LIMIT 1")
    if _live:
        run("UPDATE radacct SET callingstationid = 'DE:AD:BE:EF:00:42' WHERE username = %s AND acctstoptime IS NULL",
            (_live["username"],))
        run("INSERT INTO onus (olt_id, name, serial, mac, status, last_seen) VALUES (%s, 'ONU-CI-LIVE', 'ZTEGLIVE01', "
            "'de:ad:be:ef:00:42', 'online', NOW())", (_olt_a,))
        _onu_page = adm.get("/onus?olt=%d&per=100" % _olt_a).get_data(as_text=True)
        _row = _onu_page.split("de:ad:be:ef:00:42", 1)[-1].split("</tr>", 1)[0]
        check('value="%s"' % _live["username"] in _row and "auto by live session" in _row,
              "Network > ONUs matches online ONUs by the live session MAC")
        run("DELETE FROM onus WHERE name = 'ONU-CI-LIVE'")
    run("DELETE FROM onus WHERE olt_id = %s", (_olt_a,))
    run("DELETE FROM net_devices WHERE name LIKE 'CI-OLT-%%'")

    # ---- ONUs are linked to their customer after a sync, a person's choice stays (onulink.py)
    import onulink
    import oltsync as _ols
    for _nm, _by in (("CI-OLT-L1", "admin"), ("CI-OLT-L2", "karim")):
        run("INSERT INTO net_devices (name, kind, ip, created_by) VALUES (%s, 'olt', '10.9.0.9', %s)", (_nm, _by))
        run("INSERT INTO olt_snmp (device_id) SELECT id FROM net_devices WHERE name = %s", (_nm,))
    _l1, _l2 = (one("SELECT id FROM net_devices WHERE name = %s", (n,))["id"] for n in ("CI-OLT-L1", "CI-OLT-L2"))
    for _i in range(1, 9):
        run("INSERT INTO subscribers (username, full_name, plan_id, status, expiry_date, created_by) SELECT %s, %s, "
            "MIN(id), 'active', CURDATE() + INTERVAL 9 DAY, %s FROM plans", ("cilink%d" % _i, "Link %d" % _i, "karim" if _i == 8 else "admin"))
    run("UPDATE subscribers SET mac_bind = '02:00:00:00:00:02' WHERE username = 'cilink2'")

    def _sess(user, mac):
        run("INSERT INTO radacct (acctsessionid, acctuniqueid, username, nasipaddress, acctstarttime, callingstationid) "
            "VALUES (%s, %s, %s, '10.0.0.1', NOW(), %s)", ("cil" + user, "cil" + user, user, mac))
    for _i in (3, 4, 5, 6):
        _sess("cilink%d" % _i, "02-00-00-00-00-0%d" % _i)

    def _lo(key, name="", mac="", status="online"):
        return {"key": key, "name": name, "serial": "CIL" + key, "mac": mac, "pon": "EPON0/1", "rx": None, "tx": None, "temp": None,
                "volt": None, "curr": None, "dist": None, "status": status}
    _rows = [_lo("1", "CILINK1"), _lo("2", mac="02:00:00:00:00:02"), _lo("3", mac="02:00:00:00:00:03"), _lo("4"), _lo("5"),
             _lo("6", "cilink7"), _lo("7", "cilink7"), _lo("8", "cilink3", mac="02:00:00:00:00:02")]
    _behind = {"4": {"02:00:00:00:00:04", "0A:0A:0A:0A:0A:0A"}, "5": {"02:00:00:00:00:05", "02:00:00:00:00:06"}}
    _rr0, _mb0 = _ols.read_onus, _ols._macs_behind
    _ols.read_onus = lambda device, cfg: [dict(o) for o in _rows]
    _mb_calls = []
    _ols._macs_behind = lambda d, cfg, found: (_mb_calls.append(1), _behind)[1]

    def _lsync(olt=None, macs=True):
        with db.connect() as _c7:
            with _c7.cursor() as _cur:
                _ok = _ols.poll(_cur, {"id": olt or _l1, "ip": "10.9.0.9"}, _ols.cfg_of({"vendor": "bdcom", "pon_type": "EPON"}), macs=macs)
            _c7.commit()
        return _ok

    def _links(olt=None):
        return {r["onu_key"]: (r["username"], r["link_src"], r["link_how"]) for r in
                run_q("SELECT onu_key, username, link_src, link_how FROM onus WHERE olt_id = %s AND (username <> '' OR link_src <> '')", (olt or _l1,))}
    try:
        _m1 = _lsync()[1]
        _want = {"1": ("cilink1", "auto", "ONU name"), "2": ("cilink2", "auto", "MAC"), "3": ("cilink3", "auto", "live session"),
                 "4": ("cilink4", "auto", "MAC behind ONU")}
        check(_links() == _want and "4 linked to their customer" in _m1,
              "a sync links ONUs by name, bound MAC, live session and a MAC behind the ONU; two customers on one ONU, one customer on "
              "two ONUs and clues that disagree are left alone %r" % (_links(),))
        _lsync()
        check(_links() == _want and len(_mb_calls) == 1, "the next sync changes nothing and does not read the MAC table again within 30 minutes")
        _ids = {r["onu_key"]: r["id"] for r in run_q("SELECT id, onu_key FROM onus WHERE olt_id = %s", (_l1,))}
        adm.post("/onus/%d/map" % _ids["1"], data={"_csrf": "ci", "username": "cilink5"})
        adm.post("/onus/%d/map" % _ids["2"], data={"_csrf": "ci", "username": ""})
        _lsync()
        check(_links()["1"][:2] == ("cilink5", "manual") and _links()["2"][:2] == ("", "manual"),
              "a customer chosen by hand, and an ONU unlinked by hand, stay as they are after a sync %r" % (_links(),))
        _lp = adm.get("/onus?olt=%d&mapping=auto&per=100" % _l1).get_data(as_text=True)
        check("auto link: live session" in _lp and "CIL3" in _lp and "CIL1<" not in _lp and 'name="find"' in _lp,
              "Network > ONUs: automatic links are marked and can be listed; the window offers Find automatically")
        adm.post("/onus/%d/map" % _ids["1"], data={"_csrf": "ci", "find": "1"})
        check(_links()["1"] == ("cilink1", "auto", "ONU name"), "Find automatically gives the ONU back to the panel")
        # the customer gets a new ONU: the link moves when the old one is off; while it is on, both stay as they are
        _rows[7] = _lo("8", mac="02:00:00:00:00:03")
        _rows[2] = _lo("3")
        _lsync()
        _a = (_links().get("3", ("",))[0], _links().get("8", ("",))[0])
        _rows[2] = _lo("3", status="offline")
        _rows[2]["mac"] = "02:00:00:00:00:99"
        _lsync()
        _b = (_links().get("3", ("",))[0], _links().get("8", ("",))[0])
        check(_a == ("cilink3", "") and _b == ("", "cilink3"), "a replaced ONU: the link follows the customer once the old ONU is off %r" % ((_a, _b),))
        # another customer on an ONU linked before: only after the first was offline for 3 days
        _rows[3] = _lo("4", "cilink7")
        _rows[5], _rows[6] = _lo("6"), _lo("7")
        _behind.clear()
        _lsync()
        _a = _links()["4"][0]
        run("UPDATE radacct SET acctstoptime = NOW() - INTERVAL 4 DAY WHERE username = 'cilink4'")
        _lsync()
        check((_a, _links()["4"][0]) == ("cilink4", "cilink7"), "an ONU given to another customer: relinked only when the first is gone %r" % (_a,))
        # a reseller's own OLT: only their customers
        _rows[:] = [_lo("1", "cilink6"), _lo("2", "cilink8")]
        _lsync(_l2)
        check(_links(_l2) == {"2": ("cilink8", "auto", "ONU name")}, "on a reseller's OLT only their own customers are linked %r" % (_links(_l2),))
    finally:
        _ols.read_onus, _ols._macs_behind = _rr0, _mb0

    class _Walk:
        def __init__(self, tables):
            self.t = tables

        def walk(self, oid, **k):
            return [(tuple(int(p) for p in (oid + "." + s).split(".")), v) for s, v in self.t.get(oid, [])]
    _fo = [{"key": "31", "pon_no": "1", "onu_no": 3}, {"key": "32", "pon_no": "1", "onu_no": 4}]
    _std = _Walk({onulink._BASE_IF: [("7", 31), ("8", 32), ("9", 5)],
                  onulink._Q_FDB: [("100.2.0.0.0.0.10", 7), ("100.2.0.0.0.0.11", 9), ("100.2.0.0.0.0.12", 8)]})
    _vs = _Walk({onulink._VSOL_ONU_MACS: [("1.3.1", b"\x02\x00\x00\x00\x00\x0a"), ("1.9.1", b"\x02\x00\x00\x00\x00\x0b")]})
    check(onulink.learned_macs(_std, {"vendor": "bdcom"}, _fo) == {"31": {"02:00:00:00:00:0A"}, "32": {"02:00:00:00:00:0C"}}
          and onulink.learned_macs(_vs, {"vendor": "vsol"}, _fo) == {"31": {"02:00:00:00:00:0A"}}
          and onulink.learned_macs(_std, {"vendor": "bdcom"}, _fo, seconds=-1) == {}
          and onulink.learned_macs(_Walk({onulink._BDCOM_PORT_MACS + ".31": [("100.2.0.0.0.0.13", b"\x02\x00\x00\x00\x00\x0d")]}),
                                   {"vendor": "bdcom"}, _fo) == {"31": {"02:00:00:00:00:0D"}},
          "MACs behind an ONU come from the bridge table or VSOL's own; the uplink is left out and a slow OLT gives nothing")
    # a table the device does not sort (BDCOM): read to the end with any_order; a device that goes in circles is an error
    import snmplib as _sl
    _tb = _sl.parse_oid("1.3.6.1.2.1.17")

    def _unsorted(order, circle=False, **how):
        cl = _sl.Snmp.__new__(_sl.Snmp)
        cl.version, seq = "v2c", [_tb + (i,) for i in order]

        def ask(pdu, a, bulk, oids):
            at = seq.index(oids[0]) + 1 if oids[0] in seq else 0
            got = [seq[(at + i) % len(seq)] if circle else (seq + [(1, 3, 9)] * 99)[at + i] for i in range(2)]
            return 0, [(o, 2, o[-1]) for o in got]
        cl._ask = ask
        try:
            return [v for _, v in cl.walk("1.3.6.1.2.1.17", **how)]
        except _sl.SnmpError:
            return "error"
    check(_unsorted([5, 3, 9, 1, 7], any_order=True) == [5, 3, 9, 1, 7] and _unsorted([5, 3, 9]) == [5]
          and _unsorted([5, 3, 9], circle=True, any_order=True) == "error" and _unsorted([1, 2, 3]) == [1, 2, 3],
          "SNMP: an unsorted MAC table is read whole, a device that repeats itself is stopped")
    run("DELETE FROM onus WHERE olt_id IN (%s, %s)", (_l1, _l2))
    run("DELETE FROM olt_snmp WHERE device_id IN (%s, %s)", (_l1, _l2))
    run("DELETE FROM net_devices WHERE name LIKE 'CI-OLT-L%%'")
    run("DELETE FROM radacct WHERE username LIKE 'cilink%%'")
    run("DELETE FROM subscribers WHERE username LIKE 'cilink%%'")

    # ---- deleting an OLT deletes every ONU under it (synced and hand-added) and their history
    for _dn, _how in (("CI-OLT-DEL1", "olts"), ("CI-OLT-DEL2", "devices")):
        run("INSERT INTO net_devices (name, kind, ip, created_by) VALUES (%s, 'olt', '10.9.0.9', 'admin')", (_dn,))
        _did = one("SELECT id FROM net_devices WHERE name = %s", (_dn,))["id"]
        run("INSERT INTO olt_snmp (device_id) VALUES (%s)", (_did,))
        run("INSERT INTO onus (olt_id, name, source) VALUES (%s, 'ONU-CI-D1', 'snmp'), (%s, 'ONU-CI-D2', 'manual')", (_did, _did))
        run("INSERT INTO onus (olt_id, name, source) VALUES (NULL, 'ONU-CI-KEEP', 'manual')")
        run("INSERT INTO onu_metrics (onu_id, ts, rx_dbm) SELECT id, NOW(), -20 FROM onus WHERE olt_id = %s", (_did,))
        _ids = [r["id"] for r in run_q("SELECT id FROM onus WHERE olt_id = %s", (_did,))]
        _r = adm.post("/%s/%d/delete" % (_how, _did), data={"_csrf": "ci"})
        check(_r.status_code == 302
              and one("SELECT COUNT(*) AS n FROM onus WHERE olt_id = %s OR name IN ('ONU-CI-D1','ONU-CI-D2')", (_did,))["n"] == 0
              and one("SELECT COUNT(*) AS n FROM onu_metrics WHERE onu_id IN (%s, %s)", tuple(_ids))["n"] == 0
              and not one("SELECT 1 AS x FROM olt_snmp WHERE device_id = %s", (_did,))
              and not one("SELECT 1 AS x FROM net_devices WHERE id = %s", (_did,))
              and one("SELECT COUNT(*) AS n FROM onus WHERE name = 'ONU-CI-KEEP'")["n"] == 1,
              "Deleting an OLT (%s page) deletes all its ONUs and their history, nothing else" % _how)
        run("DELETE FROM onus WHERE name LIKE 'ONU-CI-%%'")

    # ---- ONUs are never added by hand (only SNMP sync adds them); edit changes the note only
    _n0 = one("SELECT COUNT(*) AS n FROM onus")["n"]
    _r = adm.post("/onus/save", data={"_csrf": "ci", "name": "ONU-CI-HAND", "serial": "HAND0001"})
    _n1 = one("SELECT COUNT(*) AS n FROM onus")["n"]
    _pg = adm.get("/onus").get_data(as_text=True)
    run("INSERT INTO onus (olt_id, name, serial, status, source) VALUES (NULL, 'ONU-CI-SYNCED', 'SNMP0001', 'online', 'snmp')")
    _so = one("SELECT id FROM onus WHERE name = 'ONU-CI-SYNCED'")["id"]
    _e = adm.post("/onus/save", data={"_csrf": "ci", "id": str(_so), "note": "pole 12", "name": "X", "serial": "Y", "status": "offline"})
    _row = one("SELECT name, serial, status, note FROM onus WHERE id = %s", (_so,))
    check(_r.status_code == 302 and _n1 == _n0 and "Add ONU" not in _pg
          and _e.status_code == 302 and _row == {"name": "ONU-CI-SYNCED", "serial": "SNMP0001", "status": "online", "note": "pole 12"},
          "ONUs can't be added by hand (no button, the form is refused); Edit changes only the note")
    run("DELETE FROM onus WHERE name LIKE 'ONU-CI-%%'")

    # ---- FreeRADIUS restart: its own settings check runs first; when that fails the running server is left alone.
    #      radclient gets the router secret from a private file (-S), never on the command line
    import radius as _frr

    class _Done:
        def __init__(self, code, out=""):
            self.returncode, self.stdout, self.stderr = code, out, ""

    _calls, _seen = [], []
    _check = {"res": (0, "")}

    def _fake_run(cmd, **kw):
        cmd = list(cmd)
        _calls.append(cmd)
        if "-Cx" in cmd:
            return _Done(*_check["res"])
        if cmd and cmd[0] == "radclient":
            _f = cmd[cmd.index("-S") + 1]
            _seen.append((cmd, open(_f).read(), _f))
            return _Done(0, "Received Disconnect-ACK" if "disconnect" in cmd else "Received Access-Accept")
        return _Done(0)

    _orig_run, _orig_which = subprocess.run, _frr.shutil.which
    subprocess.run, _frr.shutil.which = _fake_run, (lambda *a, **k: "/usr/sbin/freeradius")
    try:
        _check["res"] = (1, "Loading sql\nrlm_sql_mysql: Couldn't connect to MySQL server: Access denied for user "
                            "'radius'@'127.0.0.1'\nInstantiation failed for module \"sql\"")
        del _calls[:]
        _bad = _frr.restart_freeradius()
        _bad_restarted = any("restart" in c for c in _calls)
        _tr = adm.post("/tools/reload", data={"_csrf": "ci"})
        _ns = adm.post("/nas/save", data={"_csrf": "ci", "nasname": "10.9.9.250", "shortname": "ci-frcheck",
                                          "type": "mikrotik", "secret": "ci-secret-1"})
        _tr_restarted = any("restart" in c for c in _calls)
        _check["res"] = (0, "")
        del _calls[:]
        _good = _frr.restart_freeradius()
        _good_cmds = [c[:5] for c in _calls]
        _check["res"] = (1, "sudo: a password is required")
        del _calls[:]
        _nosudo = _frr.restart_freeradius()
        _nosudo_restarted = any("restart" in c for c in _calls)
        _d = _frr.disconnect_session("10.9.9.9", "s3cr3t-ci", 3799, "user1", "81a00001")
        _l = _frr.test_login("user1", "pw", "loc4l-ci")
    finally:
        subprocess.run, _frr.shutil.which = _orig_run, _orig_which
    _tools = adm.get("/tools").get_data(as_text=True)
    run("DELETE FROM nas WHERE nasname = '10.9.9.250'")
    check(_bad[0] == "check" and "Access denied" in _bad[1] and not _bad_restarted and not _tr_restarted
          and _tr.status_code == 302 and _ns.status_code == 302
          and "Nothing was stopped" in _tools and "was left alone" in _tools
          and _good[0] == "ok" and _good_cmds == [["sudo", "-n", "-u", "freerad", "/usr/sbin/freeradius"],
                                                  ["sudo", "-n", "/usr/bin/systemctl", "restart", "freeradius"]]
          and _nosudo[0] == "ok" and _nosudo_restarted,
          "FreeRADIUS restart: a failing settings check stops it (Server tools and router save say so); a passing "
          "check restarts; no sudo rule yet restarts as before " + repr((_bad, _good, _nosudo, _good_cmds)))
    check(_d[0] is True and _l[0] is True and len(_seen) == 2
          and all("s3cr3t-ci" not in " ".join(c) and "loc4l-ci" not in " ".join(c) for c, _x, _y in _seen)
          and [x for _c, x, _y in _seen] == ["s3cr3t-ci\n", "loc4l-ci\n"]
          and not any(os.path.exists(f) for _c, _x, f in _seen)
          and _seen[0][0][-1] == "disconnect" and _seen[1][0][-1] == "auth",
          "radclient reads the router secret from a private temp file (-S) that is removed afterwards; it is never "
          "on the command line " + repr([c for c, _x, _y in _seen]))

    # ---- online count: one customer with two open sessions (a leftover row after a router reboot) is one online;
    #      a session closed as stale comes back with its next interim update; a real Stop / an admin reset stays closed
    _ou = one("SELECT username FROM subscribers ORDER BY id LIMIT 1")["username"]
    _on0 = adm.get("/api/live").get_json()["online"]
    _had = one("SELECT COUNT(*) AS c FROM radacct WHERE username = %s AND acctstoptime IS NULL", (_ou,))["c"]
    run("INSERT INTO radacct (acctsessionid, acctuniqueid, username, nasipaddress, acctstarttime, acctupdatetime) VALUES "
        "('ci-dup1', 'ci-dup1-u', %s, '10.9.9.8', NOW() - INTERVAL 3 HOUR, NOW() - INTERVAL 2 HOUR), "
        "('ci-dup2', 'ci-dup2-u', %s, '10.9.9.8', NOW() - INTERVAL 1 HOUR, NOW())", (_ou, _ou))
    _on1 = adm.get("/api/live").get_json()["online"]
    run("UPDATE radacct SET acctstoptime = COALESCE(acctupdatetime, acctstarttime), acctterminatecause = 'Stale-Session' "
        "WHERE acctuniqueid IN ('ci-dup1-u', 'ci-dup2-u')")
    run("UPDATE radacct SET acctstoptime = NOW(), acctterminatecause = 'Admin-Reset' WHERE acctuniqueid = 'ci-dup2-u'")
    _closed = one("SELECT acctstoptime IS NULL AS open FROM radacct WHERE acctuniqueid = 'ci-dup1-u'")["open"]
    # an interim update (what FreeRADIUS's interim-update query does: newer acctupdatetime, counters; no stop time)
    run("UPDATE radacct SET acctupdatetime = NOW(), acctsessiontime = 3600, acctinputoctets = 5 "
        "WHERE acctuniqueid IN ('ci-dup1-u', 'ci-dup2-u')")
    _back = one("SELECT acctstoptime IS NULL AS open, acctterminatecause AS why FROM radacct WHERE acctuniqueid = 'ci-dup1-u'")
    _reset = one("SELECT acctstoptime IS NULL AS open FROM radacct WHERE acctuniqueid = 'ci-dup2-u'")["open"]
    # a Stop for the reopened session closes it for good
    run("UPDATE radacct SET acctstoptime = NOW(), acctterminatecause = 'User-Request', acctupdatetime = NOW() + INTERVAL 1 SECOND "
        "WHERE acctuniqueid = 'ci-dup1-u'")
    _stop = one("SELECT acctstoptime IS NULL AS open, acctterminatecause AS why FROM radacct WHERE acctuniqueid = 'ci-dup1-u'")
    run("DELETE FROM radacct WHERE acctuniqueid IN ('ci-dup1-u', 'ci-dup2-u')")
    check(_on1 == _on0 + (0 if _had else 1) and not _closed and _back == {"open": 1, "why": ""} and not _reset
          and _stop == {"open": 0, "why": "User-Request"},
          "online count: two open sessions of one customer count once; a stale-closed session reopens on its next "
          "interim update; an admin reset and a real Stop stay closed " + repr((_on0, _on1, _had, _back, _reset, _stop)))

    # ---- Receive payment is gone (not wanted): no page, no menu item, no links; Home's Activation opens Activation;
    #      a phone card keeps the blue button colour (white text no longer on white)
    _rv_code = adm.get("/accounting/receive").status_code
    _rv_home = adm.get("/").get_data(as_text=True)
    _rv_pays = adm.get("/payments").get_data(as_text=True)
    _rv_subs = adm.get("/subscribers").get_data(as_text=True)
    _css_now = open(os.path.join(ROOT, "panel", "static", "css", "app.css"), encoding="utf-8").read()
    check(_rv_code == 404 and "/accounting/receive" not in _rv_home + _rv_pays + _rv_subs and "Receive payment" not in _rv_home + _rv_pays
          and 'href="/subscribers/activation"' in _rv_home
          and 'td[data-card="actions"] .btn.primary,' in _css_now and "color: var(--on-accent); }" in _css_now,
          "Receive payment is removed (page 404, no menu item or links); Home's Activation button opens the Activation page")

    # ---- dropdown menus (Actions on the reseller list) open toward the side with room: near the left edge of a phone
    #      they hang from the left, instead of running off the screen
    _ajs_dd = open(os.path.join(ROOT, "panel", "static", "js", "app.js"), encoding="utf-8").read()
    _css_dd = open(os.path.join(ROOT, "panel", "static", "css", "app.css"), encoding="utf-8").read()
    _adm_pg = adm.get("/admins").get_data(as_text=True)
    check('d.matches("details.dd")' in _ajs_dd and 'm.classList.add("dd-left")' in _ajs_dd
          and "details.dd .dd-menu.dd-left { left: 0; right: auto; }" in _css_dd
          and ".dd-menu { max-width: calc(100vw - 16px); }" in _css_dd and 'class="dd-menu"' in _adm_pg,
          "dropdown menus near the left edge (phone cards) open to the right and never get wider than the screen")

    # ---- Users > Roles > Permissions: ticks a reseller can never use, and ticks for features not built yet, show greyed
    #      with the reason; staff roles keep Cashflow; a Cashflow tick saved for a reseller no longer opens its menu
    import permcatalog as _pc3
    _rp = adm.get("/roles/reseller/permissions").get_data(as_text=True)
    _sp = adm.get("/roles/support/permissions").get_data(as_text=True)

    def _box(html, key):
        m = re.search(r'<input type="checkbox" name="%s" value="1"[^>]*>' % re.escape(key), html)
        return m.group(0) if m else ""
    _grey_ok = all("disabled" in _box(_rp, k) for k in ("cf.module", "cfc.add", "col.module", "rep.btrc", "sub.username",
                                                       "usr.api", "log.nat", "doc.edit"))
    _staff_ok = "disabled" not in _box(_sp, "cf.module") and "disabled" in _box(_sp, "log.nat")
    run("INSERT INTO role_funcs (role, fkey, allowed) VALUES ('reseller', 'cf.module', 1) ON DUPLICATE KEY UPDATE allowed = 1")
    _menu_rs = client(ids["reseller"]).get("/").get_data(as_text=True)
    run("DELETE FROM role_funcs WHERE role = 'reseller' AND fkey = 'cf.module'")
    check(_grey_ok and _staff_ok and "Not available yet" in _rp and "Not for resellers, sub-resellers or retailers" in _rp
          and "Not for resellers" not in _sp and 'href="/cashflow"' not in _menu_rs
          and _pc3.module_levels({"sub.module", "sub.attr_add"}).get("subscribers") == "view"
          and "payments_add" not in _pc3.ENDPOINT_FN,
          "Permissions page: seller-blocked ticks (Cashflow, Bill Collection, BTRC) and not-built ticks show greyed "
          "with the reason; staff keep Cashflow; a saved Cashflow tick no longer gives a reseller the menu; "
          "Add Attributes no longer raises the Subscriber level")
    # sellers: the User ticks of the office's Users / Roles pages and the office package ticks are greyed; what My Users
    # reads stays open; the retailer limit needs a tier below (reseller only), and a retailer adds nobody
    _srp = adm.get("/roles/subreseller/permissions").get_data(as_text=True)
    _rtp = adm.get("/roles/retailer/permissions").get_data(as_text=True)
    _office_users = ("usr.role_module", "usr.view", "usr.export", "usr.switch", "usr.sublimit", "usr.pkg_delete", "pkg.assign")
    _my_users = ("usr.module", "usr.add", "usr.edit", "usr.delete", "usr.password", "usr.balance", "usr.tech",
                 "usr.collector", "usr.pkg_assign", "usr.transfer", "pkg.profit", "pkg.module")
    check(all("disabled" in _box(_srp, k) and "disabled" in _box(_rp, k) for k in _office_users)
          and all("disabled" not in _box(_srp, k) for k in _my_users)
          and "disabled" in _box(_srp, "usr.retlimit") and "disabled" not in _box(_rp, "usr.retlimit")
          and "no tier below them" in _srp and "disabled" in _box(_rtp, "usr.add") and "disabled" not in _box(_srp, "usr.add")
          and "disabled" not in _box(_sp, "usr.view"),
          "Sub-reseller / reseller / retailer permissions: office-only User and package ticks are greyed, My Users ticks "
          "stay; the retailer limit is the reseller's only, and a retailer cannot add users")
    _avt = open(os.path.join(ROOT, "panel", "templates", "admin_view.html"), encoding="utf-8").read()
    check("{% set iv_edit = can_fn('usr.inv_settings') %}" in _avt and "{{ '' if iv_edit else 'disabled' }}" in _avt
          and "{% if iv_edit %}<button class=\"btn primary\" type=\"submit\">Save</button>{% endif %}" in _avt,
          "Invoice Settings: the Template tick alone shows the settings read-only; Save needs the Invoice Settings tick")

    # ---- Discount: lowers what the customer pays (fixed or percent, never below 0) the same in Python (renewal,
    #      portal, collector) and SQL (dues, auto renew); Mass Settings changes it only with the Discount tick
    _dsub = one("SELECT s.id, s.username, s.plan_id, s.discount, s.disc_type FROM subscribers s JOIN plans p ON p.id = s.plan_id "
                "WHERE p.price > 100 AND NOT EXISTS (SELECT 1 FROM plan_fees pf WHERE pf.plan_id = s.plan_id) "
                "AND s.created_by IN (SELECT username FROM panel_admins WHERE role = 'admin') ORDER BY s.id LIMIT 1")
    _dprices = []
    for _dv, _dt in ((0, ""), (50, "fixed"), (10, "percent"), (100, "percent"), (99999, "fixed")):
        run("UPDATE subscribers SET discount = %s, disc_type = %s WHERE id = %s", (_dv, _dt, _dsub["id"]))
        _py = adm.get("/subscribers/charge-info?u=%s&plan=%s" % (_dsub["username"], _dsub["plan_id"])).get_json()["price"]
        _sq = float(one("SELECT " + db.CUSTOMER_PRICE + " AS p FROM subscribers s WHERE s.id = %s", (_dsub["id"],))["p"])
        _dprices.append((_py, _sq))
    _b = _dprices[0][0]
    # Mass Settings as a reseller with Mass Settings but without the Discount tick: the discount stays as it was
    _rs_name = one("SELECT username FROM panel_admins WHERE id = %s", (ids["reseller"],))["username"]
    _rsub = one("SELECT id, discount FROM subscribers WHERE created_by = %s ORDER BY id LIMIT 1", (_rs_name,))
    _rsf = run_q("SELECT fkey, allowed FROM role_funcs WHERE role = 'reseller' AND fkey IN ('sub.mass_settings', 'sub.discount')")
    run("DELETE FROM role_funcs WHERE role = 'reseller' AND fkey IN ('sub.mass_settings', 'sub.discount')")
    run("INSERT INTO role_funcs (role, fkey, allowed) VALUES ('reseller', 'sub.mass_settings', 1), ('reseller', 'sub.discount', 0)")
    _rsc = client(ids["reseller"])
    _rsc.post("/subscribers/bulk", data={"_csrf": "ci", "action": "settings", "ids": str(_rsub["id"]), "disc_type": "fixed",
                                         "discount": "77"})
    _d_after = float(one("SELECT discount FROM subscribers WHERE id = %s", (_rsub["id"],))["discount"])
    _bulk_pg = _rsc.get("/subscribers").get_data(as_text=True)
    run("DELETE FROM role_funcs WHERE role = 'reseller' AND fkey IN ('sub.mass_settings', 'sub.discount')")
    for _r in _rsf:
        run("INSERT INTO role_funcs (role, fkey, allowed) VALUES ('reseller', %s, %s)", (_r["fkey"], _r["allowed"]))
    run("UPDATE subscribers SET discount = %s, disc_type = %s WHERE id = %s", (_dsub["discount"], _dsub["disc_type"], _dsub["id"]))
    run("UPDATE subscribers SET discount = %s WHERE id = %s", (_rsub["discount"], _rsub["id"]))
    check(all(abs(a - b) < 0.01 for a, b in _dprices) and abs(_dprices[1][0] - (_b - 50)) < 0.01
          and abs(_dprices[2][0] - round(_b * 0.9, 2)) < 0.01 and _dprices[3][0] == 0 and _dprices[4][0] == 0
          and abs(_d_after - float(_rsub["discount"] or 0)) < 0.01 and 'name="discount"' not in _bulk_pg,
          "Discount lowers the customer's price (50 off, 10% off, 100% = free, never below 0) the same in Python and "
          "SQL; without the Discount tick Mass Settings neither shows nor changes it " + repr((_dprices, _d_after)))

    # ---- office staff permissions: Bill Collection is the collector's (greyed for other roles, with the reason); the
    #      PGW Transactions and CoA Requests ticks open their logs by themselves (an Accountant has no Logs / Network)
    _sup_pg = adm.get("/roles/support/permissions").get_data(as_text=True)
    _col_pg = adm.get("/roles/collector/permissions").get_data(as_text=True)
    _sid2 = ids["staff"]
    _r0 = one("SELECT role FROM panel_admins WHERE id = %s", (_sid2,))["role"]
    _af = run_q("SELECT fkey, allowed FROM role_funcs WHERE role = 'accountant' AND fkey IN ('log.pgw', 'log.coa')")
    run("UPDATE panel_admins SET role = 'accountant' WHERE id = %s", (_sid2,))
    run("DELETE FROM role_funcs WHERE role = 'accountant' AND fkey IN ('log.pgw', 'log.coa')")
    run("INSERT INTO role_funcs (role, fkey, allowed) VALUES ('accountant', 'log.pgw', 0), ('accountant', 'log.coa', 0)")
    _acc = client(_sid2)
    _acc_off = [_acc.get(u).status_code for u in ("/logs/payments", "/network/coa")]
    run("UPDATE role_funcs SET allowed = 1 WHERE role = 'accountant' AND fkey IN ('log.pgw', 'log.coa')")
    _acc_on = [_acc.get(u).status_code for u in ("/logs/payments", "/network/coa")]
    run("DELETE FROM role_funcs WHERE role = 'accountant' AND fkey IN ('log.pgw', 'log.coa')")
    for _r in _af:
        run("INSERT INTO role_funcs (role, fkey, allowed) VALUES ('accountant', %s, %s)", (_r["fkey"], _r["allowed"]))
    run("UPDATE panel_admins SET role = %s WHERE id = %s", (_r0, _sid2))
    _rs_coa = client(ids["reseller"]).get("/logs/payments").status_code
    check("disabled" in _box(_sup_pg, "col.module") and "Bill Collector role only" in _sup_pg
          and "disabled" not in _box(_col_pg, "col.collect_cash") and "Bill Collector role only" not in _col_pg
          and _acc_off == [403, 403] and _acc_on == [200, 200] and _rs_coa == 403,
          "Staff permissions: Bill Collection ticks are the collector's only (greyed for staff, with the reason); "
          "PGW Transactions and CoA Requests open with their own tick, for an Accountant too; sellers never see PGW "
          + repr((_acc_off, _acc_on, _rs_coa)))

    # ---- retailer permissions: nobody below but their own technicians / bill collectors, so the "people below" ticks are
    #      greyed and the staff ticks stay; a seller can never move customers to their own technician / bill collector
    _rtp2 = adm.get("/roles/retailer/permissions").get_data(as_text=True)
    _srp2 = adm.get("/roles/subreseller/permissions").get_data(as_text=True)
    _ret_off = ("usr.add", "usr.balance", "usr.pkg_assign", "pkg.profit", "usr.password", "usr.edit", "usr.transfer", "usr.retlimit")
    _ret_on = ("usr.module", "usr.delete", "usr.tech", "usr.collector", "pkg.module", "sub.module", "sub.add")
    _rs_id, _rs_nm = ids["reseller"], one("SELECT username FROM panel_admins WHERE id = %s", (ids["reseller"],))["username"]
    run("INSERT INTO panel_admins (username, full_name, password_hash, role, parent_id, created_by) "
        "VALUES ('ci_tech_rs', 'CI Tech', 'x', 'technician', %s, %s)", (_rs_id, _rs_nm))
    _tf0 = run_q("SELECT fkey, allowed FROM role_funcs WHERE role = 'reseller' AND fkey = 'usr.transfer'")
    run("INSERT INTO role_funcs (role, fkey, allowed) VALUES ('reseller', 'usr.transfer', 1) ON DUPLICATE KEY UPDATE allowed = 1")
    _rsc2 = client(_rs_id)
    _subs_pg = _rsc2.get("/subscribers").get_data(as_text=True)
    _subs_pg = _subs_pg.split('name="to_user"', 1)[-1].split("</select>", 1)[0] if 'name="to_user"' in _subs_pg else ""
    _mv = one("SELECT id FROM subscribers WHERE created_by = %s ORDER BY id LIMIT 1", (_rs_nm,))
    _rsc2.post("/subscribers/bulk", data={"_csrf": "ci", "action": "transfer", "ids": str(_mv["id"]), "to_user": "ci_tech_rs"})
    _owner = one("SELECT created_by FROM subscribers WHERE id = %s", (_mv["id"],))["created_by"]
    run("UPDATE subscribers SET created_by = %s WHERE id = %s", (_rs_nm, _mv["id"]))
    run("DELETE FROM role_funcs WHERE role = 'reseller' AND fkey = 'usr.transfer'")
    for _r in _tf0:
        run("INSERT INTO role_funcs (role, fkey, allowed) VALUES ('reseller', %s, %s)", (_r["fkey"], _r["allowed"]))
    run("DELETE FROM panel_admins WHERE username = 'ci_tech_rs'")
    check(all("disabled" in _box(_rtp2, k) for k in _ret_off) and all("disabled" not in _box(_rtp2, k) for k in _ret_on)
          and all("disabled" not in _box(_srp2, k) for k in ("usr.balance", "usr.pkg_assign", "pkg.profit", "usr.edit", "usr.transfer"))
          and 'value="ci_tech_rs"' not in _subs_pg and 'value="karim_sub"' in _subs_pg and _owner == _rs_nm,
          "Retailer permissions: the people-below ticks are greyed (staff ticks stay; a sub-reseller keeps them); a seller's "
          "transfer list offers only sellers, never their own technician, and a transfer to one is refused " + repr(_owner))

    # ---- package prices down the chain: a sub-reseller's price is fixed (reseller price + Sub-reseller profit); when the
    #      sub-reseller pays for a package the reseller gets their margin, Revert takes it back; a reseller renewing a
    #      sub-reseller's customer charges the sub-reseller; a package customers below still use cannot be taken away
    _rid, _sid3 = ids["reseller"], ids["subreseller"]
    _up0 = run_q("SELECT * FROM user_plans WHERE user_id IN (%s, %s)", (_rid, _sid3))
    _bal0 = {r["id"]: r["balance"] for r in run_q("SELECT id, balance FROM panel_admins WHERE id IN (%s, %s)", (_rid, _sid3))}
    _jw = one("SELECT * FROM subscribers WHERE username = 'badda.jewel'")
    _pl = one("SELECT up.plan_id, up.price, p.validity_days FROM user_plans up JOIN plans p ON p.id = up.plan_id "
              "WHERE up.user_id = %s AND up.price IS NOT NULL AND p.validity_days > 0 ORDER BY up.plan_id LIMIT 1", (_rid,))
    _P, _rprice, _vd = _pl["plan_id"], float(_pl["price"]), int(_pl["validity_days"])
    run("DELETE FROM user_plans WHERE user_id = %s", (_sid3,))
    run("INSERT INTO user_plans (user_id, plan_id, price) VALUES (%s, %s, %s)", (_sid3, _P, _rprice + 20))  # an old hand-set price
    # the office sets the reseller's Sub-reseller profit to 50: the sub-reseller's price follows (reseller price + 50)
    _form = {"_csrf": "ci"}
    for _r in run_q("SELECT * FROM user_plans WHERE user_id = %s", (_rid,)):
        _form.update({"price_%d" % _r["plan_id"]: "%.2f" % float(_r["price"] or 0), "sp_%d" % _r["plan_id"]: "%g" % float(_r["sub_profit"] or 0),
                      "rp_%d" % _r["plan_id"]: "50" if _r["plan_id"] == _P else "0"})
    _apg = adm.get("/admins/%d/packages" % _rid).get_data(as_text=True)
    adm.post("/admins/%d/packages" % _rid, data=_form)
    _p1 = float(one("SELECT price FROM user_plans WHERE user_id = %s AND plan_id = %s", (_sid3, _P))["price"])
    # the reseller cannot change it: a typed price is ignored, the tick and their own profits are kept
    _rc3 = client(_rid)
    _pf0 = run_q("SELECT fkey, allowed FROM role_funcs WHERE role = 'reseller' AND fkey IN ('pkg.profit', 'usr.pkg_assign')")
    run("INSERT INTO role_funcs (role, fkey, allowed) VALUES ('reseller', 'pkg.profit', 1), ('reseller', 'usr.pkg_assign', 1) "
        "ON DUPLICATE KEY UPDATE allowed = 1")
    _spg = _rc3.get("/my-users/%d/packages" % _sid3).get_data(as_text=True)
    _rc3.post("/my-users/%d/packages" % _sid3, data={"_csrf": "ci", "on_%d" % _P: "1", "price_%d" % _P: "1", "sp_%d" % _P: "30"})
    _p2 = one("SELECT price, sub_profit FROM user_plans WHERE user_id = %s AND plan_id = %s", (_sid3, _P))
    run("DELETE FROM role_funcs WHERE role = 'reseller' AND fkey IN ('pkg.profit', 'usr.pkg_assign')")
    for _r in _pf0:
        run("INSERT INTO role_funcs (role, fkey, allowed) VALUES ('reseller', %s, %s)", (_r["fkey"], _r["allowed"]))
    # the sub-reseller renews their own customer: charged 450-ish, the reseller gets the 50
    run("UPDATE panel_admins SET balance = 1000 WHERE id IN (%s, %s)", (_rid, _sid3))
    run("UPDATE subscribers SET plan_id = %s WHERE id = %s", (_P, _jw["id"]))
    client(_sid3).post("/subscribers/%d/renew" % _jw["id"], data={"_csrf": "ci", "days": str(_vd), "amount": "0"})
    _b1 = {r["id"]: float(r["balance"]) for r in run_q("SELECT id, balance FROM panel_admins WHERE id IN (%s, %s)", (_rid, _sid3))}
    _pay1 = one("SELECT id, payer_id, cost FROM payments WHERE subscriber_id = %s ORDER BY id DESC LIMIT 1", (_jw["id"],))
    _cr1 = run_q("SELECT user_id, amount FROM payment_credits WHERE payment_id = %s", (_pay1["id"],))
    _prof = adm.get("/reports?tab=profit").get_data(as_text=True)
    adm.post("/subscribers/%d/revert" % _jw["id"], data={"_csrf": "ci", "payment_id": str(_pay1["id"])})
    _b2 = {r["id"]: float(r["balance"]) for r in run_q("SELECT id, balance FROM panel_admins WHERE id IN (%s, %s)", (_rid, _sid3))}
    _cr2 = one("SELECT COUNT(*) AS n FROM payment_credits WHERE voided_at IS NULL AND payment_id = %s", (_pay1["id"],))["n"]
    # the reseller renews the sub-reseller's customer: the sub-reseller (the owner) pays, the reseller gets the margin
    _rc3.post("/subscribers/%d/renew" % _jw["id"], data={"_csrf": "ci", "days": str(_vd), "amount": "0"})
    _b3 = {r["id"]: float(r["balance"]) for r in run_q("SELECT id, balance FROM panel_admins WHERE id IN (%s, %s)", (_rid, _sid3))}
    _pay3 = one("SELECT id, payer_id FROM payments WHERE subscriber_id = %s ORDER BY id DESC LIMIT 1", (_jw["id"],))
    _mp = _rc3.get("/my-packages").get_data(as_text=True)
    # taking the package from the reseller while the sub-reseller's customer uses it is refused (Submit and Remove)
    _form2 = {k: v for k, v in _form.items() if not k.endswith("_%d" % _P)}
    adm.post("/admins/%d/packages" % _rid, data=_form2)
    adm.post("/admins/%d/packages/%d/remove" % (_rid, _P), data={"_csrf": "ci"})
    _still = one("SELECT COUNT(*) AS n FROM user_plans WHERE user_id = %s AND plan_id = %s", (_rid, _P))["n"]
    # with no customer on it below, taking it from the reseller takes it from the sub-reseller too
    run("UPDATE subscribers SET plan_id = %s WHERE id = %s", (_jw["plan_id"], _jw["id"]))
    _Q = one("SELECT id FROM plans WHERE id NOT IN (SELECT plan_id FROM subscribers WHERE plan_id IS NOT NULL AND created_by IN "
             "('karim', 'karim_sub')) ORDER BY id LIMIT 1")["id"]
    run("DELETE FROM user_plans WHERE user_id IN (%s, %s) AND plan_id = %s", (_rid, _sid3, _Q))
    run("INSERT INTO user_plans (user_id, plan_id, price) VALUES (%s, %s, 100), (%s, %s, 100)", (_rid, _Q, _sid3, _Q))
    adm.post("/admins/%d/packages/%d/remove" % (_rid, _Q), data={"_csrf": "ci"})
    _gone = one("SELECT COUNT(*) AS n FROM user_plans WHERE user_id IN (%s, %s) AND plan_id = %s", (_rid, _sid3, _Q))["n"]
    # the deploy backfill: a 0 Sub-reseller profit takes the one price everyone below already pays, so nothing changes
    run("DELETE FROM user_plans WHERE user_id IN (%s, %s)", (_rid, _sid3))
    run("INSERT INTO user_plans (user_id, plan_id, price, subreseller_profit) VALUES (%s, %s, 400, 0), (%s, %s, 470, 0)",
        (_rid, _P, _sid3, _P))
    _sql = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "sql", "panel_schema.sql"), encoding="utf-8").read()
    _bf = _sql[_sql.index("UPDATE user_plans up JOIN panel_admins pa"):]
    run(_bf[:_bf.index(";")])
    _rp_bf = float(one("SELECT subreseller_profit FROM user_plans WHERE user_id = %s AND plan_id = %s", (_rid, _P))["subreseller_profit"])
    # put everything back
    run("DELETE FROM user_plans WHERE user_id IN (%s, %s)", (_rid, _sid3))
    for _r in _up0:
        run("INSERT INTO user_plans (user_id, plan_id, price, sub_profit, subreseller_profit) VALUES (%s, %s, %s, %s, %s)",
            (_r["user_id"], _r["plan_id"], _r["price"], _r["sub_profit"], _r["subreseller_profit"]))
    for _k, _v in _bal0.items():
        run("UPDATE panel_admins SET balance = %s WHERE id = %s", (_v, _k))
    run("UPDATE subscribers SET plan_id = %s, expiry_date = %s, status = %s WHERE id = %s",
        (_jw["plan_id"], _jw["expiry_date"], _jw["status"], _jw["id"]))
    _fx = round(_rprice + 50, 2)
    check(_p1 == _fx and float(_p2["price"]) == _fx and float(_p2["sub_profit"]) == 30
          and "Sub-reseller profit" in _apg and ("fixed" in _spg and 'name="on_%d"' % _P in _spg and "Retailer profit" in _spg),
          "Assign Packages: a sub-reseller's price is fixed at the reseller's price + Sub-reseller profit (%.2f); the "
          "reseller only ticks it and sets their profits %r" % (_fx, (_p1, _p2)))
    check(_b1 == {_rid: 1050.0, _sid3: round(1000 - _fx, 2)} and _pay1["payer_id"] == _sid3
          and [(c["user_id"], float(c["amount"])) for c in _cr1] == [(_rid, 50.0)] and "From users below" in _prof
          and _b2 == {_rid: 1000.0, _sid3: 1000.0} and _cr2 == 0,
          "Sub-reseller sale: the sub-reseller pays %.2f, the reseller gets the 50 margin (profit report shows it); Revert "
          "takes both back %r" % (_fx, (_b1, _cr1, _b2)))
    check(_b3 == {_rid: 1050.0, _sid3: round(1000 - _fx, 2)} and _pay3["payer_id"] == _sid3 and "Sub-reseller pays" in _mp,
          "A reseller renewing a sub-reseller's customer: the sub-reseller (owner) pays, the reseller gets the margin %r" % (_b3,))
    check(_still == 1 and _gone == 0 and _rp_bf == 70.0,
          "A package customers below still use cannot be taken from the reseller; without them the users below lose it "
          "too; the deploy backfill keeps existing sub-reseller prices %r" % ((_still, _gone, _rp_bf),))

    # ---- All Subscribers > Payment: a pop-up on the list (any amount) that adds straight to the customer's balance and
    #      comes back to the list; the method goes into the ledger note; a top-up stays reversible (kind = topup)
    _pl_pg = adm.get("/subscribers").get_data(as_text=True)
    _ps = one("SELECT id, username, balance FROM subscribers ORDER BY id LIMIT 1")
    _pr = adm.post("/subscribers/%d/balance" % _ps["id"], data={"_csrf": "ci", "amount": "123.45", "method": "bkash",
                                                                 "trx_id": "PGTRX00123",     # S5b: bKash money needs its TrxID
                                                                 "note": "r1", "next": "/subscribers?page=2"})
    _ps2 = one("SELECT balance FROM subscribers WHERE id = %s", (_ps["id"],))
    _pl = one("SELECT amount, note, kind FROM sub_ledger WHERE subscriber_id = %s ORDER BY id DESC LIMIT 1", (_ps["id"],))
    _pv = adm.post("/subscribers/%d/balance" % _ps["id"], data={"_csrf": "ci", "amount": "5"})   # the customer's page: as before
    run("UPDATE subscribers SET balance = %s WHERE id = %s", (_ps["balance"], _ps["id"]))
    check('id="pay-dlg"' in _pl_pg and 'data-open="pay-dlg"' in _pl_pg and 'name="amount"' in _pl_pg
          and _pr.status_code == 302 and _pr.headers["Location"].endswith("/subscribers?page=2")
          and round(float(_ps2["balance"]) - float(_ps["balance"]), 2) == 123.45
          and float(_pl["amount"]) == 123.45 and _pl["note"] == "Payment (bKash) · TrxID PGTRX00123 · r1" and _pl["kind"] == "topup"
          and _pv.headers["Location"].endswith("/subscribers/%d#ledgers" % _ps["id"]),
          "All Subscribers > Payment: a pop-up adds any amount straight to the balance, returns to the list and keeps the "
          "method in the ledger " + repr((_pr.status_code, _pr.headers.get("Location"), _pl)))

    # ---- All Subscribers > Renew opens the Subscriber Activation page with that customer chosen (no pop-up); the
    #      price there is what the customer really pays (a reseller's customer: their price + subscriber profit), and
    #      Activation never fills in the package's list price; the Payment pop-up no longer needs the Activation tick
    _bc = one("SELECT s.id, s.username, s.plan_id, p.price AS list_price, " + db.CUSTOMER_PRICE + " AS real_price FROM subscribers s "
              "JOIN plans p ON p.id = s.plan_id WHERE s.username = 'banani.cafe'")
    _bc_pg = adm.get("/subscribers?q=banani.cafe").get_data(as_text=True)
    _bc_act = adm.get("/subscribers/activation?username=banani.cafe&next=/subscribers").get_data(as_text=True)
    _bc_q = adm.get("/subscribers/charge-info?u=banani.cafe&plan=%d" % _bc["plan_id"])
    _bc_price = (_bc_q.get_json(silent=True) or {}).get("price")
    _act_js = open(os.path.join(ROOT, "panel", "static", "js", "activation.js"), encoding="utf-8").read()
    _sp0 = run_q("SELECT fkey, allowed FROM role_funcs WHERE role = 'support' AND fkey IN ('sub.activation', 'sub.balance')")
    run("INSERT INTO role_funcs (role, fkey, allowed) VALUES ('support', 'sub.activation', 0), ('support', 'sub.balance', 1) "
        "ON DUPLICATE KEY UPDATE allowed = VALUES(allowed)")
    _sup_subs = client(ids["staff"]).get("/subscribers").get_data(as_text=True)
    run("DELETE FROM role_funcs WHERE role = 'support' AND fkey IN ('sub.activation', 'sub.balance')")
    for _r in _sp0:
        run("INSERT INTO role_funcs (role, fkey, allowed) VALUES ('support', %s, %s)", (_r["fkey"], _r["allowed"]))
    check('href="/subscribers/activation?username=banani.cafe&amp;next=' in _bc_pg and 'id="renew-drawer"' not in _bc_pg
          and '"banani.cafe"' in _bc_act and 'name="next" value="/subscribers"' in _bc_act
          and _bc_price is not None and float(_bc_price) == float(_bc["real_price"]) != float(_bc["list_price"])
          and "o.dataset.price" not in _act_js
          and ('data-open="pay-dlg"' not in _sup_subs or 'id="pay-dlg"' in _sup_subs),
          "Renew on All Subscribers opens Activation with the customer chosen; there banani.cafe costs what they pay (%s, not "
          "the list price %.2f); Payment's pop-up shows without the Activation tick" % (_bc_price, float(_bc["list_price"])))

    # ---- All Subscribers > Activation opens the Subscriber Activation page (no pop-up), which brings you back after
    _sa_pg = adm.get("/subscribers").get_data(as_text=True)
    _sa_act = adm.get("/subscribers/activation?next=/subscribers").get_data(as_text=True)
    check('href="/subscribers/activation?next=' in _sa_pg and 'id="activate-dlg"' not in _sa_pg and 'id="act-form"' not in _sa_pg
          and 'id="act-form"' in _sa_act and 'name="next" value="/subscribers"' in _sa_act,
          "All Subscribers > Activation goes to the Subscriber Activation page instead of a pop-up, and back to the list after")

    # ---- Settings > Software Modules: a switched-off module leaves the menu (its extra links too), its pages close for
    #      everyone, and Tickets off also closes the customers' portal Support, the technician map and the ticket alerts
    import ticketlib as _tkl
    _mo0 = one("SELECT svalue FROM settings WHERE skey = 'modules_off'")
    _tp0 = one("SELECT svalue FROM settings WHERE skey = 'ticket_portal_on'")
    _mod_pages = {"inventory": "/inventory", "tickets": "/tickets", "notices": "/notices", "zones": "/org",
                  "alerts": "/me/alerts", "email": "/email/compose", "appnotify": "/notifications/send",
                  "collect": "/collections"}
    _mod_ok = []
    for _m, _u in _mod_pages.items():
        adm.post("/settings/modules", data={"_csrf": "ci", "on": [k for k in _mod_pages if k != _m]})
        _saved_off = one("SELECT svalue FROM settings WHERE skey = 'modules_off'")["svalue"].split(",")
        _home = adm.get("/").get_data(as_text=True)
        _mod_ok.append((_m, _saved_off == [_m], adm.get(_u).status_code in (403, 404), 'href="%s"' % _u not in _home))
    run("REPLACE INTO settings (skey, svalue) VALUES ('modules_off', 'tickets')")
    run("REPLACE INTO settings (skey, svalue) VALUES ('ticket_portal_on', '1')")
    _tk_n0 = one("SELECT COUNT(*) n FROM tickets")["n"]
    _sup_get = pc.get("/portal/support").status_code
    _sup_post = pc.post("/portal/support", data={"_csrf": "ci", "category": "connection", "subject": "CI off probe",
                                                 "body": "no internet since morning"}).status_code
    _tk_n1 = one("SELECT COUNT(*) n FROM tickets")["n"]
    _p_home = pc.get("/portal").get_data(as_text=True)
    _a_home = adm.get("/").get_data(as_text=True)
    _tmap = adm.get("/map/technicians").status_code
    _alerts = _tkl.sla_run(None, None, {"tg_on": "1", "tg_token": "x", "tg_chat": "1", "modules_off": "tickets"})
    run("REPLACE INTO settings (skey, svalue) VALUES ('modules_off', '')")
    _sup_on = pc.get("/portal/support").status_code
    _tmap_on = adm.get("/map/technicians").status_code
    run("DELETE FROM tickets WHERE subject = 'CI off probe'")
    run("REPLACE INTO settings (skey, svalue) VALUES ('modules_off', %s)", (_mo0["svalue"] if _mo0 else "",))
    run("REPLACE INTO settings (skey, svalue) VALUES ('ticket_portal_on', %s)", (_tp0["svalue"] if _tp0 else "1",))
    check(all(all(r[1:]) for r in _mod_ok) and _sup_get == 404 and _sup_post == 404 and _tk_n1 == _tk_n0
          and 'href="/portal/support"' not in _p_home and 'href="/tickets/settings"' not in _a_home
          and 'href="/map/technicians"' not in _a_home and _tmap == 403 and _alerts == 0
          and _sup_on == 200 and _tmap_on == 200,
          "Software Modules: each switch saves, closes its page and leaves the menu; Tickets off closes the portal "
          "Support (no ticket made), the technician map, the menu's extra ticket links and the ticket alerts "
          + repr((_mod_ok, _sup_get, _sup_post, _tk_n0, _tk_n1, _tmap, _alerts, _sup_on, _tmap_on)))

    # ---- Software Modules: Job alerts / App Notification / Email off also stop the work behind them (nothing queued
    #      or made), the portal bell, the "Send Notification" button and the staff alerts script go; on again, they work
    import appnotify as _apn, staffpush as _spu, msglib as _mgl
    _mo1 = one("SELECT svalue FROM settings WHERE skey = 'modules_off'")
    _pc_sid = one("SELECT id FROM subscribers WHERE username = 'uttara.shop'")["id"]
    run("REPLACE INTO settings (skey, svalue) VALUES ('modules_off', 'alerts,appnotify,email')")
    _cn = db.connect()
    _cu = _cn.cursor()
    _off_made = (_apn.add(_cu, _pc_sid, "custom", "CI off note", "x"), _spu.queue(_cu, ids["staff"], "CI off job"),
                 _mgl.enqueue(_cu, "email", "ci-off@example.com", "x", "CI off mail"),
                 _mgl.enqueue_many(_cu, [("email", "ci-off2@example.com", "CI off mail", "x", None, None, None, "ci")]))
    _cn.commit()
    _sv_off = adm.get("/subscribers/%d" % _pc_sid).get_data(as_text=True)
    _home_off = adm.get("/").get_data(as_text=True)
    _pp_off = pc.get("/portal").get_data(as_text=True)
    _pages_off = (adm.get("/me/alerts").status_code, adm.get("/me/push/key").status_code,
                  adm.post("/subscribers/%d/notify" % _pc_sid, data={"_csrf": "ci", "title": "CI off", "body": "x"}).status_code,
                  pc.get("/portal/notifications").status_code, adm.get("/email/compose").status_code)
    run("REPLACE INTO settings (skey, svalue) VALUES ('modules_off', '')")
    _on_made = (_apn.add(_cu, _pc_sid, "custom", "CI on note", "x"), _mgl.enqueue(_cu, "email", "ci-on@example.com", "x", "CI on mail"))
    _cn.commit()
    _pp_on = pc.get("/portal").get_data(as_text=True)
    _home_on = adm.get("/").get_data(as_text=True)
    _cn.close()
    run("DELETE FROM sub_notifications WHERE title IN ('CI off note', 'CI on note', 'CI off')")
    run("DELETE FROM staff_notifications WHERE title = 'CI off job'")
    run("DELETE FROM outbox WHERE subject IN ('CI off mail', 'CI on mail')")
    run("REPLACE INTO settings (skey, svalue) VALUES ('modules_off', %s)", (_mo1["svalue"] if _mo1 else "",))
    check(_off_made == (0, 0, 0, 0) and _on_made == (1, 1) and _pages_off == (404, 404, 404, 404, 403)
          and 'data-open="notify-dlg"' not in _sv_off and "staff-push.js" not in _home_off
          and 'href="/portal/notifications"' not in _pp_off and "portal-notify.js" not in _pp_off
          and 'href="/portal/notifications"' in _pp_on and "staff-push.js" in _home_on,
          "Software Modules: Job alerts / App Notification / Email off make and queue nothing, close their pages and "
          "hide the portal bell, Send Notification and the job alerts script; on again they work "
          + repr((_off_made, _on_made, _pages_off)))

    # ---- Software Modules: Bill Collectors off closes every collection page; a bill collector still signs in and gets
    #      a home page instead of being sent to the closed due list
    _mo2 = one("SELECT svalue FROM settings WHERE skey = 'modules_off'")
    run("INSERT INTO panel_admins (username, full_name, password_hash, role) VALUES ('ci_col_sw', 'CI Col', 'x', 'collector')")
    _colc = client(one("SELECT id FROM panel_admins WHERE username = 'ci_col_sw'")["id"])
    run("REPLACE INTO settings (skey, svalue) VALUES ('modules_off', 'collect')")
    _col_off = (_colc.get("/").status_code, _colc.get("/collect").status_code, _colc.get("/collect/map").status_code,
                _colc.get("/collect/report").status_code, adm.get("/collections").status_code)
    run("REPLACE INTO settings (skey, svalue) VALUES ('modules_off', '')")
    _col_on = (_colc.get("/").status_code, _colc.get("/collect").status_code)
    run("DELETE FROM panel_admins WHERE username = 'ci_col_sw'")
    run("REPLACE INTO settings (skey, svalue) VALUES ('modules_off', %s)", (_mo2["svalue"] if _mo2 else "",))
    check(_col_off == (200, 404, 404, 404, 404) and _col_on == (302, 200),
          "Software Modules: Bill Collectors off closes the collection pages (a collector still gets a home page); "
          "on again the collector starts at the due list " + repr((_col_off, _col_on)))

    # ---- side menu: Reports opens a list of its pages (each tab, Server for administrators, BTRC Report for the office)
    _rp_home = adm.get("/reports?tab=collection").get_data(as_text=True)
    _rp_links = ["/reports?tab=traffic", "/reports?tab=collection", "/reports?tab=customers", "/reports?tab=profit",
                 "/reports?tab=server", "/reports/btrc"]
    _rs_home = client(ids["reseller"]).get("/").get_data(as_text=True)
    _bt_pg = adm.get("/reports/btrc").get_data(as_text=True)
    check(all('href="%s"' % u in _rp_home for u in _rp_links) and 'href="/reports/btrc"' not in _rs_home
          and 'href="/reports?tab=server"' not in _rs_home and 'class="tabs"' not in _rp_home
          and 'class="tabs"' not in _bt_pg and "<h1>Collection report</h1>" in _rp_home,
          "Side menu: Reports is a drop-down (Traffic, Collection, Customers, Seller profit, Server, BTRC Report), so the "
          "pages carry no tab bar and are named by their report; sellers never get Server or BTRC")

    # ---- OLT SNMPv3: the form saves user + keys (keys never sent back to the page, empty keeps them), bad v3 settings
    # are refused, and the background poll reads the same settings as Sync ONUs (every OID, not just the first few)
    import oltsync
    _v3form = {"_csrf": "ci", "name": "CI-OLT-V3", "ip": "10.9.3.1", "vendor": "huawei", "pon_type": "GPON",
               "version": "v3", "community": "", "port": "161", "timeout": "2", "retries": "0",
               "v3_user": "ci-noc", "v3_level": "authPriv", "v3_auth": "SHA256", "v3_auth_key": "Ci-Auth-Key-1",
               "v3_priv": "AES", "v3_priv_key": "Ci-Priv-Key-1", "oid_tx": "1.3.6.1.4.1.9.9.1", "oid_dist": "1.3.6.1.4.1.9.9.2"}
    adm.post("/olts/save", data=_v3form)
    _v3 = one("SELECT d.*, s.* FROM net_devices d JOIN olt_snmp s ON s.device_id = d.id WHERE d.name = 'CI-OLT-V3'")
    _v3c = oltsync.cfg_of(_v3) if _v3 else {}
    check(_v3 and _v3c["version"] == "v3" and _v3c["v3_user"] == "ci-noc" and _v3c["v3_auth"] == "SHA256"
          and _v3c["v3_auth_key"] == "Ci-Auth-Key-1" and _v3c["v3_priv_key"] == "Ci-Priv-Key-1",
          "OLT form saves the SNMPv3 user, protocols and keys")
    check(_v3 and (not os.environ.get("PANEL_SETTINGS_KEY") or _v3["v3_auth_key"].startswith("enc:v1:")),
          "SNMPv3 keys are stored encrypted when the panel has a settings key")
    if _v3:
        _ed = adm.get("/olts/%d/edit" % _v3["id"]).get_data(as_text=True)
        check("Ci-Auth-Key-1" not in _ed and "Ci-Priv-Key-1" not in _ed and "Saved: leave empty to keep it" in _ed
              and 'value="v3" selected' in _ed, "OLT edit page never shows the saved SNMPv3 keys")
        adm.post("/olts/save", data=dict(_v3form, id=str(_v3["id"]), v3_auth_key="", v3_priv_key="", v3_user="ci-noc2"))
        _k = oltsync.cfg_of(one("SELECT * FROM olt_snmp WHERE device_id = %s", (_v3["id"],)))
        check(_k["v3_user"] == "ci-noc2" and _k["v3_auth_key"] == "Ci-Auth-Key-1" and _k["v3_priv_key"] == "Ci-Priv-Key-1",
              "saving with the key fields empty keeps the saved SNMPv3 keys")
        adm.post("/olts/save", data=dict(_v3form, id=str(_v3["id"]), v3_auth_key="short", v3_user="ci-bad"))
        check(one("SELECT v3_user FROM olt_snmp WHERE device_id = %s", (_v3["id"],))["v3_user"] == "ci-noc2",
              "an SNMPv3 key under 8 characters is refused")
        adm.post("/olts/save", data=dict(_v3form, id=str(_v3["id"]), version="v2c", community="", v3_user="ci-bad"))
        check(one("SELECT version FROM olt_snmp WHERE device_id = %s", (_v3["id"],))["version"] == "v3",
              "v1 / v2c still need a community")
        check(_k["oid_tx"] == "1.3.6.1.4.1.9.9.1" and _k["oid_dist"] == "1.3.6.1.4.1.9.9.2",
              "the background OLT poll reads the TX and distance OIDs saved on the OLT")
        _cl = oltsync.client({"ip": "127.0.0.1"}, _k)
        check(_cl.version == "v3" and _cl.auth == "SHA256" and _cl.priv == "AES", "OLT client is built for SNMPv3")
        _cl.close()
        run("DELETE FROM olt_snmp WHERE device_id = %s", (_v3["id"],))
        run("DELETE FROM net_devices WHERE id = %s", (_v3["id"],))

    # ---- OLT collector: the community is a saved secret like the v3 keys; loopback is refused; two failed checks mark
    # the OLT down (one event), a good read brings it back (one event) and stores system info, health and PON ports;
    # the OLT page shows them; Read now on an OLT that does not answer counts one failure
    import oltcollect
    from datetime import datetime as _dt, timedelta as _td
    _cf = {"_csrf": "ci", "name": "CI-OLT-COL", "ip": "10.9.4.1", "vendor": "bdcom", "pon_type": "EPON", "version": "v2c",
           "community": "ci-secret-comm", "port": "161", "timeout": "1", "retries": "0", "oid_mem": "1.3.6.1.4.1.9.9.3"}
    adm.post("/olts/save", data=dict(_cf, name="CI-OLT-LOOP", ip="127.0.0.1"))
    check(not one("SELECT id FROM net_devices WHERE name = 'CI-OLT-LOOP'"), "an OLT on a loopback address is refused")
    adm.post("/olts/save", data=_cf)
    _co = one("SELECT d.*, s.* FROM net_devices d JOIN olt_snmp s ON s.device_id = d.id WHERE d.name = 'CI-OLT-COL'")
    check(_co and oltsync.cfg_of(_co)["community"] == "ci-secret-comm" and _co["oid_mem"] == "1.3.6.1.4.1.9.9.3"
          and (not os.environ.get("PANEL_SETTINGS_KEY") or _co["community"].startswith("enc:v1:")),
          "OLT community and health OIDs are saved (community encrypted with a settings key)")
    if _co:
        _cid = _co["id"]
        check("ci-secret-comm" not in adm.get("/olts/%d/edit" % _cid).get_data(as_text=True),
              "OLT edit page never shows the saved community")
        adm.post("/olts/save", data=dict(_cf, id=str(_cid), community="", name="CI-OLT-COL"))
        check(oltsync.cfg_of(one("SELECT * FROM olt_snmp WHERE device_id = %s", (_cid,)))["community"] == "ci-secret-comm",
              "saving with the community empty keeps it")
        _t0 = _dt(2026, 12, 1, 10, 0, 0)
        _bad = {"ok": False, "error": "No answer from 10.9.4.1:161.", "system": {}, "health": {}, "pons": None,
                "warnings": [], "at": _t0}
        with db.connect() as _c2:
            with _c2.cursor() as _cur:
                _ch1 = oltcollect.save(_cur, _cid, _bad)
                _ch2 = oltcollect.save(_cur, _cid, dict(_bad, at=_t0 + _td(minutes=5)))
                _ch3 = oltcollect.save(_cur, _cid, dict(_bad, at=_t0 + _td(minutes=10)))
                _good = {"ok": True, "error": "", "warnings": [], "at": _t0 + _td(minutes=40),
                         "system": {"name": "bd-olt", "descr": "BDCOM(tm) P3310D", "object_id": "1.3.6.1.4.1.3320.1.111",
                                    "location": "POP-1", "uptime_s": 7200},
                         "health": {"cpu": 17, "mem": 63, "temp": 52},
                         "pons": [{"key": "11", "if_index": 11, "name": "EPON0/1", "status": "up", "onu_total": 34,
                                   "onu_online": 30, "tx": 3.18, "temp": 40},
                                  {"key": "12", "if_index": 12, "name": "EPON0/2", "status": "down", "onu_total": None,
                                   "onu_online": None, "tx": None, "temp": None}]}
                _ch4 = oltcollect.save(_cur, _cid, _good)
                _ch5 = oltcollect.save(_cur, _cid, dict(_good, at=_t0 + _td(minutes=45), pons=_good["pons"][:1]))
            _c2.commit()
        _ev = run_q("SELECT kind, ts FROM olt_events WHERE olt_id = %s ORDER BY id", (_cid,))
        _st = one("SELECT * FROM olt_snmp WHERE device_id = %s", (_cid,))
        check(_ch1 == (None, None) and _ch2 == ("down", _t0) and _ch3 == (None, None) and _ch4 == ("up", _t0)
              and _ch5 == (None, None) and [e["kind"] for e in _ev] == ["down", "up"] and _ev[0]["ts"] == _t0,
              "OLT down after 2 failed checks (dated from the first), one event each way %r" % ((_ch1, _ch2, _ch3, _ch4, _ch5, _ev),))
        check(_st["down_since"] is None and _st["fail_count"] == 0 and _st["sys_name"] == "bd-olt" and _st["uptime_s"] == 7200
              and float(_st["cpu_pct"]) == 17 and float(_st["olt_temp_c"]) == 52,
              "a good read stores system info and health and clears the down state")
        _pp = run_q("SELECT name, onu_online, onu_total, tx_dbm FROM olt_pon_ports WHERE olt_id = %s", (_cid,))
        check(len(_pp) == 1 and _pp[0]["name"] == "EPON0/1" and _pp[0]["onu_total"] == 34 and float(_pp[0]["tx_dbm"]) == 3.18,
              "PON ports are kept in step with the OLT (a port that disappeared is removed) %r" % (_pp,))
        _vw = adm.get("/olts/%d" % _cid)
        _vt = _vw.get_data(as_text=True)
        check(_vw.status_code == 200 and "EPON0/1" in _vt and "BDCOM(tm) P3310D" in _vt and "30 / 34" in _vt
              and "Went down" in _vt and "Back up" in _vt and "Not supported" not in _vt.split("Memory")[0],
              "OLT page shows system info, health, PON ports and the connection history")
        check('href="/olts/%d"' % _cid in adm.get("/olts").get_data(as_text=True), "OLT list links to the OLT page")
        run("UPDATE net_devices SET ip = '127.0.0.1' WHERE id = %s", (_cid,))
        run("UPDATE olt_snmp SET port = 9, timeout = 1, retries = 0 WHERE device_id = %s", (_cid,))
        adm.post("/olts/%d/collect" % _cid, data={"_csrf": "ci"})
        _st = one("SELECT fail_count, down_since FROM olt_snmp WHERE device_id = %s", (_cid,))
        check(_st["fail_count"] == 1 and _st["down_since"] is None, "Read now on a silent OLT counts one failed check %r" % (_st,))
        adm.post("/olts/%d/delete" % _cid, data={"_csrf": "ci"})
        check(not run_q("SELECT 1 FROM olt_pon_ports WHERE olt_id = %s UNION ALL SELECT 1 FROM olt_events WHERE olt_id = %s",
                        (_cid, _cid)), "deleting an OLT removes its PON ports and events")

    # ---- ONU monitoring: each poll records online / offline changes with the reason (LOS, Dying Gasp) and times; the
    # list counts total / online / offline / alarms, searches serial, MAC (any notation) and customer name, filters by
    # OLT, PON and alarm; the details page and the JSON endpoints show the history; sellers only reach their own ONUs
    run("INSERT INTO net_devices (name, kind, ip, created_by) VALUES ('CI-OLT-MON', 'olt', '10.9.5.1', 'admin')")
    _mo = one("SELECT id FROM net_devices WHERE name = 'CI-OLT-MON'")["id"]
    _msub = one("SELECT username, full_name FROM subscribers WHERE full_name <> '' AND created_by = 'admin' LIMIT 1")
    _feed = {}

    def _fake_read(device, cfg):
        return [dict(o) for o in _feed["rows"]]
    _real_read = oltsync.read_onus
    oltsync.read_onus = _fake_read

    def _onu(key, serial, status, cause="", pon="0/3/1", ont=1, up=None, down=None, mac=""):
        return {"key": key, "name": "", "serial": serial, "mac": mac, "pon": "%s:%d" % (pon, ont), "rx": -19.5,
                "tx": 2.1, "temp": None, "volt": None, "curr": None, "dist": None, "status": status, "cause": cause,
                "up_at": up, "down_at": down, "slot": "0/3", "pon_no": pon.split("/")[-1], "onu_no": ont}
    try:
        with db.connect() as _c3:
            with _c3.cursor() as _cur:
                _feed["rows"] = [_onu("9.1", "CIMON001", "online", mac="AA:BB:CC:00:11:22"),
                                 _onu("9.2", "CIMON002", "online", ont=2), _onu("9.3", "CIMON003", "online", ont=3, pon="0/3/2")]
                oltsync.poll(_cur, {"id": _mo, "ip": "10.9.5.1"}, oltsync.cfg_of({"vendor": "huawei", "pon_type": "GPON"}))
                _feed["rows"] = [_onu("9.1", "CIMON001", "online", mac="AA:BB:CC:00:11:22"),
                                 _onu("9.2", "CIMON002", "offline", "dying_gasp", ont=2,
                                      down=_dt(2026, 12, 1, 9, 15, 0)),
                                 _onu("9.3", "CIMON003", "los", "los", ont=3, pon="0/3/2")]
                oltsync.poll(_cur, {"id": _mo, "ip": "10.9.5.1"}, oltsync.cfg_of({"vendor": "huawei", "pon_type": "GPON"}))
                oltsync.poll(_cur, {"id": _mo, "ip": "10.9.5.1"}, oltsync.cfg_of({"vendor": "huawei", "pon_type": "GPON"}))      # no change: no new events
            _c3.commit()
    finally:
        oltsync.read_onus = _real_read
    _m = {r["serial"]: r for r in run_q("SELECT * FROM onus WHERE olt_id = %s", (_mo,))}
    _mev = run_q("SELECT e.kind, e.cause, e.ts, o.serial FROM onu_events e JOIN onus o ON o.id = e.onu_id "
                 "WHERE e.olt_id = %s ORDER BY e.id", (_mo,))
    check(len(_m) == 3 and _m["CIMON001"]["last_up_at"] is not None and _m["CIMON001"]["onu_no"] == 1
          and _m["CIMON001"]["slot_no"] == "0/3" and _m["CIMON001"]["pon_no"] == "1",
          "a new ONU gets its slot, PON, ONU id and the time it was first seen online")
    check([(e["serial"], e["kind"], e["cause"]) for e in _mev] == [("CIMON002", "down", "dying_gasp"), ("CIMON003", "down", "los")]
          and _mev[0]["ts"] == _dt(2026, 12, 1, 9, 15, 0) and _m["CIMON002"]["down_cause"] == "dying_gasp"
          and _m["CIMON002"]["last_down_at"] == _dt(2026, 12, 1, 9, 15, 0) and _m["CIMON003"]["status"] == "los",
          "going offline is recorded once, with the reason and the OLT's own down time %r" % (_mev,))
    run("UPDATE onus SET username = %s WHERE id = %s", (_msub["username"], _m["CIMON001"]["id"]))
    _pg = adm.get("/onus?olt=%d" % _mo).get_data(as_text=True)
    _kp = re.findall(r'<span class="k">([^<]+)</span><span class="v"[^>]*>([\d,]+)<', _pg)
    check(dict(_kp).get("Total ONUs") == "3" and dict(_kp).get("Online") == "1" and dict(_kp).get("Offline") == "2"
          and dict(_kp).get("LOS alarm") == "1" and dict(_kp).get("Dying Gasp alarm") == "1",
          "ONU list counts total / online / offline / LOS / Dying Gasp for the filters %r" % (_kp,))
    check("Dying Gasp</span>" in _pg and "PON 1 : ONU 1" in _pg and _msub["full_name"] in _pg and "up " in _pg,
          "ONU list shows the alarm, PON : ONU id, customer name and uptime")
    _ser = lambda url: set(re.findall(r"CIMON00\d", adm.get(url).get_data(as_text=True)))
    check(_ser("/onus?olt=%d&q=CIMON002" % _mo) == {"CIMON002"}, "search by ONU serial")
    check(_ser("/onus?olt=%d&q=aa-bb-cc-00-11" % _mo) == {"CIMON001"} and _ser("/onus?olt=%d&q=aabb.cc00" % _mo) == {"CIMON001"},
          "search by MAC in any notation")
    check(_ser("/onus?olt=%d&q=%s" % (_mo, urllib.parse.quote(_msub["full_name"]))) == {"CIMON001"}, "search by customer name")
    check(_ser("/onus?olt=%d&pon=0/3/2:3" % _mo) == {"CIMON003"} and _ser("/onus?olt=%d&alarm=dying_gasp" % _mo) == {"CIMON002"}
          and _ser("/onus?olt=%d&alarm=los" % _mo) == {"CIMON003"}, "filter by PON port and by alarm")
    _dv = adm.get("/onus/%d" % _m["CIMON002"]["id"]).get_data(as_text=True)
    check("Dying Gasp: the ONU lost power" in _dv and "Went offline" in _dv and "2026-12-01 09:15:00" in _dv and "ONU ID" in _dv,
          "ONU details show the alarm, last offline time and the offline history")
    _js = adm.get("/api/onus?olt=%d&alarm=los" % _mo).get_json()
    _j1 = adm.get("/api/onus/%d?hours=2" % _m["CIMON002"]["id"]).get_json()
    check(_js["counts"]["total"] == 3 and [o["serial"] for o in _js["onus"]] == ["CIMON003"] and _js["onus"][0]["alarm"] == "los"
          and _j1["onu"]["down_cause"] == "dying_gasp" and _j1["events"][0]["kind"] == "down" and "history" in _j1,
          "JSON endpoints: ONU list with counts and filters, one ONU with events and history")
    _rs = client(ids["reseller"])
    _r1, _r2 = _rs.get("/api/onus/%d" % _m["CIMON001"]["id"]), _rs.get("/api/onus?q=CIMON")
    check(_r1.status_code in (403, 404) and "CIMON" not in _r2.get_data(as_text=True),
          "a seller cannot read ONUs of an OLT that is not theirs through the JSON endpoints %r" % ((_r1.status_code, _r2.status_code),))
    adm.post("/olts/%d/delete" % _mo, data={"_csrf": "ci"})
    check(not run_q("SELECT 1 FROM onu_events WHERE olt_id = %s", (_mo,)), "deleting the OLT removes its ONU events")

    # ---- PON traffic: counter readings become rates (an OLT restart gives none), samples are stored, the 5-minute
    # rollup and graph series work, a port busy for 5 minutes alerts once and clears once; the pages and JSON show it
    import pontraffic
    run("INSERT INTO net_devices (name, kind, ip, created_by) VALUES ('CI-OLT-PT', 'olt', '10.9.6.1', 'admin')")
    _pto = one("SELECT id FROM net_devices WHERE name = 'CI-OLT-PT'")["id"]
    run("INSERT INTO olt_snmp (device_id, vendor, pon_type) VALUES (%s, 'huawei', 'GPON')", (_pto,))
    run("INSERT INTO olt_pon_ports (olt_id, pon_key, if_index, name, status) VALUES (%s, '1', 4194312192, 'GPON 0/1/0', 'up')",
        (_pto,))
    _ptp = one("SELECT id FROM olt_pon_ports WHERE olt_id = %s", (_pto,))["id"]
    _olt = {"id": _pto, "name": "CI-OLT-PT", "ip": "10.9.6.1", "pon_type": "GPON"}
    _t0 = time.time() - 900
    _gb = 2488320000 // 8                     # bytes per second at the GPON downstream line rate

    def _round(k, out_bytes, in_bytes, up=500000):
        with db.connect() as _c4:
            with _c4.cursor() as _cur:
                _cur.execute("SELECT * FROM olt_pon_ports WHERE id = %s", (_ptp,))
                _ports = _cur.fetchall()
                _res = {"ok": True, "error": "", "t": _t0 + 30 * k, "up": up + 3000 * k, "bits": 64,
                        "ports": {_ptp: {"in": in_bytes, "out": out_bytes, "oper": "up", "disc": 0, "speed": 0}}}
                _al = pontraffic.record(_cur, _olt, _ports, _res, 80)
            _c4.commit()
        return _al
    _a = [_round(0, 10 ** 12, 10 ** 11)]
    _a.append(_round(1, 10 ** 12 + 30 * _gb // 2, 10 ** 11 + 30 * 1000000))            # 50% down, 8 Mbit/s up
    _st = one("SELECT * FROM olt_pon_ports WHERE id = %s", (_ptp,))
    check(_st["out_bps"] == 2488320000 // 2 and float(_st["util_out"]) == 50.0 and _st["in_bps"] == 8000000
          and _st["c_bits"] == 64 and one("SELECT COUNT(*) AS n FROM pon_traffic WHERE pon_id = %s", (_ptp,))["n"] == 1,
          "the second reading gives download / upload and utilization, stored as one sample")
    _a.append(_round(2, 10 ** 12 + 31 * _gb // 2, 10 ** 11 + 31 * 1000000, up=10))     # the OLT restarted
    check(one("SELECT COUNT(*) AS n FROM pon_traffic WHERE pon_id = %s", (_ptp,))["n"] == 1
          and one("SELECT traffic_msg FROM olt_pon_ports WHERE id = %s", (_ptp,))["traffic_msg"] == "OLT restarted",
          "no rate across an OLT restart (the reading becomes the new start)")
    _c = 10 ** 12 + 31 * _gb // 2
    for _k in range(3, 15):                     # 90% download for 6 minutes
        _c += int(30 * _gb * 0.9)
        _a.append(_round(_k, _c, 10 ** 11 + 31 * 1000000, up=10))
    _busy = [m for x in _a for m in x if "busy" in m]
    for _k in range(15, 17):
        _c += int(30 * _gb * 0.2)
        _a.append(_round(_k, _c, 10 ** 11 + 31 * 1000000, up=10))
    _norm = [m for x in _a for m in x if "back to normal" in m]
    check(len(_busy) == 1 and "GPON 0/1/0 download 90%" in _busy[0] and len(_norm) == 1,
          "a PON port busy for 5 minutes alerts once, and once more when it is back to normal %r" % ([_busy, _norm],))
    check([e["kind"] for e in run_q("SELECT kind FROM olt_events WHERE olt_id = %s ORDER BY id", (_pto,))] == ["busy", "normal"],
          "busy / normal are kept in the OLT's history")
    with db.connect() as _c5:
        with _c5.cursor() as _cur:
            pontraffic.rollup(_cur)
            _c5.commit()
            _s10 = pontraffic.series(_cur, _ptp, "10m", 2488320000, 1244160000)
            _s6 = pontraffic.series(_cur, _ptp, "6h", 2488320000, 1244160000)
    check(len(_s10["down"]) >= 5 and max(_s10["util_down"]) == 90.0 and _s6["down"] and _s6["labels"],
          "10-minute graph from the samples, 6-hour graph from the 5-minute rollup")
    _pg = adm.get("/pon-traffic?olt=%d" % _pto)
    _pv = adm.get("/pon-traffic/%d?range=10m" % _ptp)
    _js = adm.get("/api/pon-traffic?olt=%d" % _pto).get_json()
    _jp = adm.get("/api/pon-traffic/%d?range=1h" % _ptp).get_json()
    check(_pg.status_code == 200 and "GPON 0/1/0" in _pg.get_data(as_text=True) and _pv.status_code == 200
          and 'data-kind="area"' in _pv.get_data(as_text=True) and _js["ports"][0]["id"] == _ptp
          and _js["summary"]["ports"] == 1 and _jp["traffic"]["unit"] == "bps" and _jp["util"]["unit"] == "percent",
          "PON Traffic pages and JSON")
    check('href="/pon-traffic"' in adm.get("/olts").get_data(as_text=True), "PON Traffic is in the Network menu")
    check(client(ids["reseller"]).get("/api/pon-traffic/%d" % _ptp).status_code in (403, 404),
          "a seller cannot read another OLT's PON traffic")
    adm.post("/olts/%d/delete" % _pto, data={"_csrf": "ci"})
    check(not run_q("SELECT 1 FROM pon_traffic WHERE pon_id = %s UNION ALL SELECT 1 FROM pon_traffic_5m WHERE pon_id = %s",
                    (_ptp, _ptp)), "deleting the OLT removes its PON traffic history")

    # ---- OLT alarms: every rule opens its alarm once, root causes hide the ONU alarms under them, recovery closes
    # alarms (with hysteresis), notifications go once (grouped Telegram, capped SMS, cool-down), ack and pages work
    import oltalarms
    import alertlib

    def db_settings():
        with db.connect() as _cs:
            with _cs.cursor() as _cur:
                return db.load_settings(_cur)
    run("INSERT INTO net_devices (name, kind, ip, created_by) VALUES ('CI-AL-A', 'olt', '10.9.7.1', 'admin'), "
        "('CI-AL-B', 'olt', '10.9.7.2', 'admin')")
    _aa = one("SELECT id FROM net_devices WHERE name = 'CI-AL-A'")["id"]
    _ab = one("SELECT id FROM net_devices WHERE name = 'CI-AL-B'")["id"]
    run("INSERT INTO olt_snmp (device_id, vendor, pon_type, cpu_pct, olt_temp_c) VALUES (%s, 'huawei', 'GPON', 91, 70)", (_aa,))
    run("INSERT INTO olt_snmp (device_id, vendor, pon_type, down_since) VALUES (%s, 'bdcom', 'EPON', NOW() - INTERVAL 20 MINUTE)", (_ab,))
    run("INSERT INTO olt_pon_ports (olt_id, pon_key, if_index, name, status, onu_total, busy_since, util_out) VALUES "
        "(%s, 'a', 1, 'GPON 0/1/3', 'down', 5, NULL, NULL), (%s, 'b', 2, 'GPON 0/1/4', 'up', 9, NOW() - INTERVAL 10 MINUTE, 92), "
        "(%s, 'c', 3, 'GPON 0/1/5', 'down', 0, NULL, NULL)", (_aa, _aa, _aa))
    _onu_rows = [("0/1/1:%d" % n, "los" if n <= 4 else "online", "los" if n <= 4 else "", -20) for n in range(1, 6)]
    _onu_rows += [("0/1/2:1", "los", "los", None), ("0/1/2:2", "offline", "dying_gasp", None), ("0/1/2:3", "online", "", -29.5),
                  ("0/1/2:4", "online", "", -20), ("0/1/2:5", "online", "", -20), ("0/1/2:6", "online", "", -20),
                  ("0/1/2:7", "online", "", -20)]
    for _pp, _stt, _cs, _rx in _onu_rows:
        run("INSERT INTO onus (olt_id, onu_key, name, serial, pon_port, status, down_cause, rx_dbm, source) "
            "VALUES (%s, %s, '', %s, %s, %s, %s, %s, 'snmp')", (_aa, _pp, "CIAL-" + _pp, _pp, _stt, _cs, _rx))
    run("INSERT INTO onus (olt_id, onu_key, name, serial, pon_port, status, down_cause, source) "
        "VALUES (%s, '9', '', 'CIAL-B1', '0/1:1', 'los', 'los', 'snmp')", (_ab,))
    _sent = []
    _real_send = alertlib.send
    alertlib.send = lambda s, text: (_sent.append(text), (True, ""))[1]
    _s = {"tg_on": "1", "tg_token": "x", "tg_chat": "1", "alarm_sms_to": "01711000001, 01711000002", "alarm_sms_hour": "3",
          "alarm_cooldown_min": "30", "sms_url": "http://sms.invalid/"}

    def _eval(now=None):
        with db.connect() as _c6:
            with _c6.cursor() as _cur:
                _o, _cl = oltalarms.evaluate(_cur, _s, now)
                _c6.commit()
                oltalarms.notify(_cur, _s, _o, _cl, now)
                _c6.commit()
        return _o, _cl
    try:
        _o1, _ = _eval()
        _open = {(a["rule"], a.get("pon", "")) for a in _o1 if a["olt_id"] in (_aa, _ab)}
        _rules = sorted(a["rule"] for a in _o1 if a["olt_id"] in (_aa, _ab))
        check(_rules == sorted(["olt_down", "olt_cpu", "olt_temp", "pon_down", "pon_util", "pon_mass", "los", "dying_gasp", "onu_rx"]),
              "each rule opens its alarm: OLT down / CPU / temperature, PON down / busy / many offline, LOS, Dying Gasp, low RX %r" % (_rules,))
        check(("pon_mass", "0/1/1") in _open and not any(a["rule"] == "los" and a["pon"] == "0/1/1" for a in _o1)
              and not any(a["olt_id"] == _ab and a["rule"] != "olt_down" for a in _o1)
              and not any(a["rule"] == "pon_down" and a["pon"] == "GPON 0/1/5" for a in _o1),
              "root cause: no ONU alarms under a many-offline PON or a down OLT, no alarm for an empty PON port")
        _o2, _c2 = _eval()
        check(not [a for a in _o2 if a["olt_id"] in (_aa, _ab)] and not _c2
              and one("SELECT COUNT(*) AS n FROM olt_alarms WHERE olt_id = %s AND open_key IS NOT NULL", (_aa,))["n"] == 8,
              "the next round opens nothing twice")
        check(len(_sent) == 1 and "OLT unreachable" in _sent[0] and "OLT high CPU" in _sent[0] and "ONU LOS" not in _sent[0],
              "one grouped Telegram message for the alarms that notify (LOS not ticked by default)")
        check(one("SELECT COUNT(*) AS n FROM outbox WHERE dedupe LIKE %s", ("oltalarm:%",))["n"] == 3,
              "SMS to the alarm numbers, capped per hour")
        run("UPDATE olt_snmp SET cpu_pct = 80 WHERE device_id = %s", (_aa,))
        _o3, _c3 = _eval()
        check(not any(a["rule"] == "olt_cpu" for a in _c3), "CPU 80% keeps the 85% alarm open (clears 10 points lower)")
        run("UPDATE olt_snmp SET cpu_pct = 50, down_since = NULL WHERE device_id IN (%s, %s)", (_aa, _ab))
        run("UPDATE onus SET status = 'online', down_cause = '' WHERE olt_id = %s AND pon_port LIKE '0/1/1:%%'", (_aa,))
        _sent.clear()
        _o4, _c4 = _eval()
        _cl4 = sorted(a["rule"] for a in _c4 if a["olt_id"] in (_aa, _ab))
        check("olt_cpu" in _cl4 and "olt_down" in _cl4 and "pon_mass" in _cl4
              and one("SELECT cleared_at FROM olt_alarms WHERE akey = %s", ("olt_cpu:%d" % _aa,))["cleared_at"] is not None,
              "recovery closes the alarms automatically %r" % (_cl4,))
        check(any("Recovered: OLT high CPU" in m for m in _sent) and any(a["rule"] == "los" and a["olt_id"] == _ab for a in _o4),
              "a recovery message for alarms that were sent; the OLT back up shows its own ONU alarms again")
        run("UPDATE olt_snmp SET cpu_pct = 95 WHERE device_id = %s", (_aa,))
        _sent.clear()
        _o5, _ = _eval()
        check(any(a["rule"] == "olt_cpu" for a in _o5) and not _sent,
              "the same alarm back within the cool-down is shown again but not sent again")
    finally:
        alertlib.send = _real_send
    _ap = adm.get("/alarms").get_data(as_text=True)
    _aj = adm.get("/api/alarms?olt=%d" % _aa).get_json()
    check("OLT high CPU" in _ap and _aj["counts"]["critical"] >= 1 and any(a["rule"] == "olt_cpu" for a in _aj["alarms"])
          and _aj["alarms"][0]["severity"] == "critical", "alarm dashboard and JSON (critical first)")
    _cpu_id = one("SELECT id FROM olt_alarms WHERE akey = %s AND open_key IS NOT NULL", ("olt_cpu:%d" % _aa,))["id"]
    adm.post("/alarms/ack", data={"_csrf": "ci", "id": [str(_cpu_id)], "note": "on it"})
    _ak = one("SELECT ack_by, ack_note, open_key FROM olt_alarms WHERE id = %s", (_cpu_id,))
    check(_ak["ack_by"] == "admin" and _ak["ack_note"] == "on it" and _ak["open_key"], "acknowledging keeps the alarm open, with who and a note")
    check("OLT unreachable" in adm.get("/alarms?view=history&olt=%d" % _ab).get_data(as_text=True), "alarm history lists cleared alarms")
    _rs = client(ids["reseller"])
    _rj = _rs.get("/api/alarms")
    check(_rj.status_code == 403 or not [a for a in _rj.get_json()["alarms"] if a["olt_id"] in (_aa, _ab)],
          "a seller does not see alarms of OLTs that are not theirs")
    _form = {"_csrf": "ci", "alarm_sms_to": "01711000009", "alarm_sms_hour": "5", "alarm_cooldown_min": "10", "alarm_tg": "1"}
    for _k in oltalarms.ORDER:
        _form[_k + "_on"] = "1"
        _form[_k + "_sev"] = oltalarms.RULES[_k][1]
    _form.update({"olt_cpu_pct": "70", "onu_rx_dbm": "-25", "pon_util_pct": "60", "los_tg": "1"})
    adm.post("/alarms/settings", data=_form)
    _rr = oltalarms.rules(db_settings())
    check(_rr["olt_cpu"]["params"]["pct"] == 70 and _rr["onu_rx"]["params"]["dbm"] == -25 and _rr["los"]["telegram"]
          and not _rr["olt_down"]["telegram"] and db_settings().get("pon_util_pct") == "60",
          "alarm settings save thresholds and notification ticks (PON busy mark follows)")
    adm.post("/alarms/settings", data=dict(_form, alarm_sms_to="call me"))
    check(db_settings().get("alarm_sms_to") == "01711000009", "bad SMS numbers are refused")
    # Settings > Alerts (Telegram): the same switch turns the OLT messages off and on; a page opened before it was there keeps it
    _al = {"_csrf": "ci", "al_nas": "1", "al_drop_pct": "25", "al_cpu": "90", "al_ram": "90", "al_disk": "85", "al_daily_hour": "8"}
    _tick = lambda: re.search(r'<input[^>]*name="alarm_tg"[^>]*>', adm.get("/settings/alerts").get_data(as_text=True)).group(0)
    _states, _sends = [], []
    _keep = {k: db_settings().get(k) for k in ("alarm_rules", "pon_util_pct")}
    alertlib.send = lambda s, text: (_sends.append(text), (True, ""))[1]
    try:
        for _post in ({"alarm_tg_shown": "1"}, {}, {"alarm_tg_shown": "1", "alarm_tg": "1"}, {}):
            adm.post("/settings/alerts", data=dict(_al, **_post))
            _states.append((db_settings().get("alarm_tg"), "checked" in _tick()))
            _ns = dict(_s, alarm_tg=db_settings().get("alarm_tg"), alarm_sms_to="", alarm_cooldown_min="0")
            with db.connect() as _c6:
                with _c6.cursor() as _cur:
                    oltalarms.notify(_cur, _ns, [{"id": 0, "akey": "x", "rule": "olt_down", "severity": "critical", "msg": "OLT-X"}], [])
                _c6.rollback()
            _states[-1] += (len(_sends),)
    finally:
        alertlib.send = _real_send
    check(_states == [("0", False, 0), ("0", False, 0), ("1", True, 1), ("1", True, 2)] and {k: db_settings().get(k) for k in _keep} == _keep,
          "Settings > Alerts: OLT messages to Telegram off and on, the alarm rules stay as they were %r" % (_states,))
    for _d in (_aa, _ab):
        adm.post("/olts/%d/delete" % _d, data={"_csrf": "ci"})
    check(not run_q("SELECT 1 FROM olt_alarms WHERE olt_id IN (%s, %s)", (_aa, _ab)), "deleting an OLT removes its alarms")

    # ---- Hierarchy: Admin > Reseller > Sub-reseller > Retailer only; the admin form refuses anything else, and
    # Users > Fix hierarchy lists the ones in the wrong place with the nearest right parent and moves them
    import mod_people

    def _misplaced():
        with flask_app.test_request_context("/"):
            return mod_people.misplaced()

    def _hu(name, role, parent=None):
        run("INSERT INTO panel_admins (username, full_name, password_hash, role, parent_id) VALUES (%s, %s, 'x', %s, %s)",
            (name, name, role, parent))
        return one("SELECT id FROM panel_admins WHERE username = %s", (name,))["id"]
    _hr1 = _hu("ci_h_r1", "reseller")
    _hr2 = _hu("ci_h_r2", "reseller", _hr1)               # wrong: a reseller under a reseller
    _hs1 = _hu("ci_h_s1", "subreseller", _hr1)
    _hs2 = _hu("ci_h_s2", "subreseller")                  # wrong: a sub-reseller with nobody above
    _ht1 = _hu("ci_h_t1", "retailer", _hr1)               # wrong: a retailer under a reseller, no sub-reseller above
    _ht3 = _hu("ci_h_t3", "retailer", _hs1)
    _ht2 = _hu("ci_h_t2", "retailer", _ht3)               # wrong: a retailer under a retailer, sub-reseller s1 above
    _mp = {r["username"]: r for r in _misplaced() if r["username"].startswith("ci_h_")}
    check(sorted(_mp) == ["ci_h_r2", "ci_h_s2", "ci_h_t1", "ci_h_t2"] and _mp["ci_h_r2"]["suggest"] == 0
          and _mp["ci_h_t2"]["suggest"] == _hs1 and _mp["ci_h_t1"]["suggest"] is None and _mp["ci_h_s2"]["suggest"] is None,
          "the wrong places are found, each with the nearest right parent above %r" % ({k: v["suggest"] for k, v in _mp.items()},))
    _hp = adm.get("/admins/hierarchy").get_data(as_text=True)
    _ul = adm.get("/admins").get_data(as_text=True)
    check("ci_h_t2" in _hp and "(suggested)" in _hp
          and "in the wrong place: fix" in _ul, "the fix page lists them and the Users page points to it")
    _hn = {"_csrf": "ci", "full_name": "CI Chain", "email": "ci-chain@example.com", "identity": "445566",
           "password": "secret1234", "is_active": "1"}
    adm.post("/admins/save", data=dict(_hn, username="ci_h_bad1", role="retailer", parent_id=str(_hr1), phone="01711000301"))
    adm.post("/admins/save", data=dict(_hn, username="ci_h_bad2", role="subreseller", parent_id=str(_hs1), phone="01711000302"))
    adm.post("/admins/save", data=dict(_hn, username="ci_h_bad3", role="retailer", phone="01711000303"))
    adm.post("/admins/save", data=dict(_hn, username="ci_h_ok1", role="retailer", parent_id=str(_hs1), phone="01711000304"))
    adm.post("/admins/save", data=dict(_hn, username="ci_h_ok2", role="reseller", parent_id=str(_hs1), phone="01711000305"))
    _made = {r["username"]: r["parent_id"] for r in run_q("SELECT username, parent_id FROM panel_admins WHERE username LIKE 'ci_h_%%'")}
    check("ci_h_bad1" not in _made and "ci_h_bad2" not in _made and "ci_h_bad3" not in _made
          and _made.get("ci_h_ok1") == _hs1 and "ci_h_ok2" in _made and _made["ci_h_ok2"] is None,
          "the admin form: retailer only under a sub-reseller, sub-reseller only under a reseller, reseller always top %r" % (_made,))
    adm.post("/admins/save", data=dict(_hn, id=str(_ht3), username="ci_h_t3", role="retailer", parent_id=str(_ht3),
                                       phone="01711000306"))
    adm.post("/admins/role", data={"_csrf": "ci", "user_id": str(_hs1), "role": "retailer"})
    adm.post("/admins/%d/delete" % _hs1, data={"_csrf": "ci"})
    check(one("SELECT parent_id FROM panel_admins WHERE id = %s", (_ht3,))["parent_id"] == _hs1
          and one("SELECT role FROM panel_admins WHERE id = %s", (_hs1,))["role"] == "subreseller",
          "no own-parent, no role change that strands the users below, no delete that leaves them without a parent")
    run("INSERT INTO user_plans (user_id, plan_id, price, subreseller_profit) VALUES (%s, 1, 500, 0)", (_hs2,))
    adm.post("/admins/hierarchy", data={"_csrf": "ci", "uid": [str(_hr2), str(_ht2), str(_ht1), str(_hs2)],
                                        "parent_%d" % _hr2: "0", "parent_%d" % _ht2: str(_hs1), "parent_%d" % _ht1: "",
                                        "parent_%d" % _hs2: str(_hr1)})
    _par = {r["username"]: r["parent_id"] for r in run_q("SELECT username, parent_id FROM panel_admins WHERE username LIKE 'ci_h_%%'")}
    check(_par["ci_h_r2"] is None and _par["ci_h_t2"] == _hs1 and _par["ci_h_t1"] == _hr1 and _par["ci_h_s2"] is None,
          "fixing moves the chosen ones; a move that would lose a package the new parent lacks is refused %r" % (_par,))
    run("INSERT INTO user_plans (user_id, plan_id, price, subreseller_profit) VALUES (%s, 1, 300, 40)", (_hr1,))
    adm.post("/admins/hierarchy", data={"_csrf": "ci", "uid": [str(_hs2)], "parent_%d" % _hs2: str(_hr1)})
    _sp = one("SELECT price FROM user_plans WHERE user_id = %s AND plan_id = 1", (_hs2,))
    check(one("SELECT parent_id FROM panel_admins WHERE id = %s", (_hs2,))["parent_id"] == _hr1 and _sp
          and float(_sp["price"]) == 340.0, "after the move the package price follows the new parent")
    check([r["username"] for r in _misplaced() if r["username"].startswith("ci_h_")] == ["ci_h_t1"],
          "only the one without a right parent above is left to fix by hand")
    _hids = [r["id"] for r in run_q("SELECT id FROM panel_admins WHERE username LIKE 'ci_h_%%'")]
    run("DELETE FROM user_plans WHERE user_id IN (%s)" % ",".join(str(i) for i in _hids))
    run("DELETE FROM panel_admins WHERE id IN (%s)" % ",".join(str(i) for i in _hids))

    # ---- Edit form: a change the live session cannot pick up by itself (package, status, IP, an expiry that ends the
    # account now) disconnects it, so the router reconnects with the new RADIUS rows; other edits leave it online
    import radius as _rad_e
    _es = one("SELECT * FROM subscribers WHERE username = 'mirpur.rahim'")
    run("INSERT INTO radacct (acctsessionid, acctuniqueid, username, nasipaddress, framedipaddress, acctstarttime, acctupdatetime) "
        "VALUES ('ci-edit1', 'ci-edit1-u', %s, '10.10.0.1', '100.64.0.9', NOW() - INTERVAL 1 HOUR, NOW())", (_es["username"],))
    _calls = []
    _real_dc = _rad_e.disconnect_session
    _rad_e.disconnect_session = lambda *a, **k: (_calls.append(a[3]), (True, "Disconnected"))[1]

    def _edit(**over):
        f = {"_csrf": "ci", "full_name": _es["full_name"], "phone": _es["phone"] or "", "email": _es["email"] or "",
             "address": _es["address"] or "", "area": _es["area"] or "", "plan_id": str(_es["plan_id"]),
             "status": _es["status"], "expiry_date": _es["expiry_date"].isoformat() if _es["expiry_date"] else "",
             "static_ip": _es["static_ip"] or "", "notes": "ci edit", "identity": _es["identity"] or "8877001122"}
        f.update(over)
        return adm.post("/subscribers/%d/edit" % _es["id"], data=f)
    try:
        _edit(notes="only a note")
        _n_note = len(_calls)
        _r_sus = _edit(status="suspended")
        _n_sus = len(_calls)
        _edit(status="active")
        _n_back = len(_calls)
        _edit(expiry_date=(date.today() + timedelta(days=20)).isoformat())
        _n_ext = len(_calls)
        _edit(expiry_date=(date.today() - timedelta(days=2)).isoformat())
        _n_exp = len(_calls)
        _edit(expiry_date=(date.today() - timedelta(days=3)).isoformat())
        _n_exp2 = len(_calls)
    finally:
        _rad_e.disconnect_session = _real_dc
    _st = one("SELECT status, expiry_date FROM subscribers WHERE id = %s", (_es["id"],))
    _elive = one("SELECT COUNT(*) AS c FROM radacct WHERE username = %s AND acctstoptime IS NULL", (_es["username"],))["c"]
    check(_elive >= 1 and [_n_note, _n_sus, _n_back, _n_ext, _n_exp, _n_exp2] == [0, _elive, 2 * _elive, 2 * _elive, 3 * _elive, 3 * _elive]
          and _st["status"] == "active" and _r_sus.status_code == 302,
          "edit: a note keeps the session; suspend, re-activate and an expiry that ends the account now disconnect it; "
          "extending or moving an already-passed date does not %r" % ([_elive, _n_note, _n_sus, _n_back, _n_ext, _n_exp, _n_exp2],))
    run("UPDATE subscribers SET expiry_date = %s, notes = %s, identity = %s WHERE id = %s", (_es["expiry_date"], _es["notes"], _es["identity"], _es["id"]))
    run("DELETE FROM radacct WHERE acctsessionid = 'ci-edit1'")
    with db.connect() as _ce:
        with _ce.cursor() as _cur_e:
            _rad_e.resync_username(_cur_e, _es["username"])
        _ce.commit()

    # ---- Export: admins only, from the dialog's filters; every row's password is that same username's RADIUS password,
    # one row per customer, and the Excel file keeps passwords / phones exactly as stored
    import io as _xio, zipfile as _xzip, csv as _xcsv
    from xml.etree import ElementTree as _xet

    def _xrows(body):
        _ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
        _sh = _xet.fromstring(_xzip.ZipFile(_xio.BytesIO(body)).read("xl/worksheets/sheet1.xml"))
        out = []
        for _row in _sh.findall(".//m:row", _ns):
            vals = []
            for _c in _row.findall("m:c", _ns):
                _t = _c.find(".//m:t", _ns)
                _v = _c.find("m:v", _ns)
                vals.append(_t.text or "" if _t is not None else (_v.text if _v is not None else ""))
            out.append(vals)
        return out
    _xs = one("SELECT * FROM subscribers WHERE username = 'mirpur.rahim'")
    _xpw = one("SELECT value FROM radcheck WHERE username = %s AND attribute = 'Cleartext-Password'", (_xs["username"],))
    run("UPDATE radcheck SET value = '-0012=ab' WHERE username = %s AND attribute = 'Cleartext-Password'", (_xs["username"],))
    _xphone = _xs["phone"]
    run("UPDATE subscribers SET phone = '01700000099' WHERE id = %s", (_xs["id"],))
    _xr = adm.post("/subscribers/export.csv", data={"_csrf": "ci", "type": "xlsx"})
    _all = _xrows(_xr.get_data())
    _head, _body = _all[0], _all[1:]
    _iu, _ip, _iph = _head.index("username"), _head.index("password"), _head.index("phone")
    _truth = {r["username"]: r["value"] for r in run_q("SELECT username, value FROM radcheck WHERE attribute = 'Cleartext-Password'")}
    _nsubs = one("SELECT COUNT(*) AS c FROM subscribers")["c"]
    _names = [r[_iu] for r in _body]
    _mine = next((r for r in _body if r[_iu] == _xs["username"]), None)
    check(_xr.status_code == 200 and "spreadsheetml" in _xr.headers.get("Content-Type", "") and len(_body) == _nsubs
          and len(set(_names)) == len(_names) and all(r[_ip] == _truth.get(r[_iu], "") for r in _body)
          and _mine and _mine[_ip] == "-0012=ab" and _mine[_iph] == "01700000099",
          "export: one row per customer, each with its own password, kept exactly (%d rows of %d)" % (len(_body), _nsubs))
    # filters: package + status + salesperson, many packages at once, and a CSV of the same
    _xplan = _xs["plan_id"]
    run("UPDATE subscribers SET status = 'suspended' WHERE id = %s", (_xs["id"],))
    _want = {r["username"] for r in run_q("SELECT username FROM subscribers WHERE plan_id = %s AND status = 'suspended'", (_xplan,))}
    _xf = _xrows(adm.post("/subscribers/export.csv", data={"_csrf": "ci", "type": "xlsx", "plan": [str(_xplan)],
                                                            "status": "suspended"}).get_data())
    _xsus = {r["username"] for r in run_q("SELECT username FROM subscribers WHERE status = 'suspended'")}
    _xold = one("SELECT id, expiry_date, expiry_time, grace_until FROM subscribers WHERE status = 'active' AND id <> %s ORDER BY id LIMIT 1",
                (_xs["id"],))
    run("UPDATE subscribers SET expiry_date = CURDATE() - INTERVAL 5 DAY, expiry_time = NULL, grace_until = NULL WHERE id = %s",
        (_xold["id"],))
    _xe1 = {r[_iu] for r in _xrows(adm.post("/subscribers/export.csv", data={"_csrf": "ci", "type": "xlsx",
                                                                            "status": "expired"}).get_data())[1:]}
    _xe2 = {r[_iu] for r in _xrows(adm.post("/subscribers/export.csv", data={"_csrf": "ci", "type": "xlsx",
                                                                            "status": ["suspended", "expired"]}).get_data())[1:]}
    check(_xs["username"] in _xe2 and _xe2 == (_xsus | _xe1) and len(_xe1) > 0,
          "export: several Profile Statuses ticked export a customer matching any of them %r" % ([len(_xsus), len(_xe1), len(_xe2)],))
    run("UPDATE subscribers SET expiry_date = %s, expiry_time = %s, grace_until = %s WHERE id = %s",
        (_xold["expiry_date"], _xold["expiry_time"], _xold["grace_until"], _xold["id"]))
    run("UPDATE subscribers SET status = %s WHERE id = %s", (_xs["status"], _xs["id"]))
    _want2 = {r["username"] for r in run_q("SELECT username FROM subscribers WHERE created_by = %s", (_xs["created_by"],))}
    _xg = _xrows(adm.post("/subscribers/export.csv", data={"_csrf": "ci", "type": "xlsx", "seller": [_xs["created_by"]]}).get_data())
    _plans2 = [r["id"] for r in run_q("SELECT id FROM plans ORDER BY id LIMIT 2")]
    _want3 = {r["username"] for r in run_q("SELECT username FROM subscribers WHERE plan_id IN (%s)" % ",".join(str(i) for i in _plans2))}
    _xh = _xrows(adm.post("/subscribers/export.csv", data={"_csrf": "ci", "type": "xlsx",
                                                            "plan": [str(i) for i in _plans2]}).get_data())
    _csv = adm.post("/subscribers/export.csv", data={"_csrf": "ci", "type": "csv", "seller": [_xs["created_by"]]})
    _csv_rows = list(_xcsv.reader(_xio.StringIO(_csv.get_data(as_text=True).lstrip("﻿"))))
    check(_xs["username"] in _want and {r[_iu] for r in _xf[1:]} == _want and {r[_iu] for r in _xg[1:]} == _want2 and {r[_iu] for r in _xh[1:]} == _want3
          and len(_want3) > 0 and _csv.headers.get("Content-Type", "").startswith("text/csv") and len(_csv_rows) - 1 == len(_want2),
          "export filters: package and status, salesperson, several packages; CSV has the same rows %r"
          % ([len(_xf) - 1, len(_want), len(_xg) - 1, len(_want2), len(_xh) - 1, len(_want3)],))
    # only the administrator: a reseller and a sub-reseller get 403 and no button / dialog
    _xres = client(ids["reseller"])
    _deny = [_xres.post("/subscribers/export.csv", data={"_csrf": "ci", "type": "xlsx"}).status_code,
             _xres.get("/subscribers/export.csv").status_code,
             client(ids["subreseller"]).get("/subscribers/export.csv").status_code]
    _dash_res = _xres.get("/").get_data(as_text=True)
    _dash_adm = adm.get("/").get_data(as_text=True)
    _subs_adm = adm.get("/subscribers").get_data(as_text=True)
    check(_deny == [403, 403, 403] and "export-dlg" not in _dash_res and 'id="export-dlg"' in _dash_adm
          and 'id="export-dlg"' in _subs_adm and "Export Type" in _dash_adm and "Grace Period Status" in _dash_adm
          and all('name="%s" multiple data-msel=' % k in _dash_adm for k in ("status", "seller", "plan", "nas", "zone", "area")),
          "export: only the administrator sees the dialog and can download %r" % (_deny,))
    run("UPDATE radcheck SET value = %s WHERE username = %s AND attribute = 'Cleartext-Password'", (_xpw["value"], _xs["username"]))
    run("UPDATE subscribers SET phone = %s WHERE id = %s", (_xphone, _xs["id"]))

    # ---- Network > Graph was removed: no page, no menu item, no button on the NAS page
    _nas_pg = adm.get("/nas").get_data(as_text=True)
    check(adm.get("/network/graph").status_code == 404 and ">Graph<" not in _nas_pg and "/network/graph" not in _nas_pg,
          "Network > Graph is gone (page, menu and NAS page button)")

    # ---- Activation: the administrator's Custom Expiry with Payment off only moves the date (customer not charged, even
    # with a zero balance); with Payment on and too little received it is still refused
    _fa = one("SELECT * FROM subscribers WHERE created_by NOT IN (SELECT username FROM panel_admins WHERE role IN "
              "('reseller', 'subreseller', 'retailer')) AND plan_id IS NOT NULL ORDER BY id LIMIT 1")
    run("UPDATE subscribers SET balance = 0 WHERE id = %s", (_fa["id"],))
    _fbase = max(_fa["expiry_date"] or date.today(), date.today())
    _fdate = _fbase + timedelta(days=10)
    _fn0 = one("SELECT COUNT(*) AS c FROM payments WHERE subscriber_id = %s", (_fa["id"],))["c"]
    adm.post("/subscribers/activate", data={"_csrf": "ci", "username": _fa["username"], "plan_id": str(_fa["plan_id"]),
                                            "custom": "on", "expiry": (_fbase + timedelta(days=5)).isoformat(),
                                            "expiry_time": "10:00", "payment": "on", "method": "cash", "amount": "0"})
    _fmid = one("SELECT expiry_date, balance FROM subscribers WHERE id = %s", (_fa["id"],))
    adm.post("/subscribers/activate", data={"_csrf": "ci", "username": _fa["username"], "plan_id": str(_fa["plan_id"]),
                                            "custom": "on", "expiry": _fdate.isoformat(), "expiry_time": "10:00"})
    _faft = one("SELECT expiry_date, expiry_time, balance FROM subscribers WHERE id = %s", (_fa["id"],))
    _fpay = one("SELECT amount, method FROM payments WHERE subscriber_id = %s ORDER BY id DESC LIMIT 1", (_fa["id"],))
    _fn1 = one("SELECT COUNT(*) AS c FROM payments WHERE subscriber_id = %s", (_fa["id"],))["c"]
    _fact = adm.get("/subscribers/activation").get_data(as_text=True)
    check(_fmid["expiry_date"] == _fa["expiry_date"] and float(_fmid["balance"]) == 0
          and _faft["expiry_date"] == _fdate and _faft["expiry_time"] == "10:00" and float(_faft["balance"]) == 0
          and _fpay and float(_fpay["amount"]) == 0 and _fpay["method"] == "free" and _fn1 == _fn0 + 1
          and 'data-admin-free="1"' in _fact,
          "activation: admin custom expiry with Payment off sets the date free; too little cash is still refused %r"
          % ([_fmid["expiry_date"], _faft["expiry_date"], _fdate, _faft["balance"], _fpay],))
    run("UPDATE subscribers SET expiry_date = %s, expiry_time = %s, balance = %s, status = %s WHERE id = %s",
        (_fa["expiry_date"], _fa["expiry_time"], _fa["balance"], _fa["status"], _fa["id"]))
    with db.connect() as _cf:
        with _cf.cursor() as _cur_f:
            radius.resync_username(_cur_f, _fa["username"])
        _cf.commit()

    # ---- Custom Expiry starts on the current expiry date: keeping that date and changing only the time is free;
    #      a later date is a renewal charged pro rata (the owner's rule, Dec 2026)
    _to = _fa
    _to_day = date.today() + timedelta(days=5)
    run("UPDATE subscribers SET expiry_date = %s, expiry_time = '10:00', balance = 0, status = 'active' WHERE id = %s", (_to_day, _to["id"]))
    _to_n0 = one("SELECT COUNT(*) AS c FROM payments WHERE subscriber_id = %s", (_to["id"],))["c"]
    _to_other = one("SELECT id FROM plans WHERE id <> %s ORDER BY id LIMIT 1", (_to["plan_id"],))["id"]
    _to_look = [i for i in adm.get("/subscribers/lookup?q=%s" % _to["username"]).get_json()["items"] if i["username"] == _to["username"]][0]
    _to_ci = adm.get("/subscribers/charge-info?u=%s&plan=%s&exp=%s&t=15:30" % (_to["username"], _to["plan_id"], _to_day.isoformat())).get_json()
    _to_ci2 = adm.get("/subscribers/charge-info?u=%s&plan=%s&exp=%s&t=15:30" % (_to["username"], _to_other, _to_day.isoformat())).get_json()
    _to_ci3 = adm.get("/subscribers/charge-info?u=%s&plan=%s&exp=%s" % (_to["username"], _to["plan_id"], (_to_day + timedelta(days=3)).isoformat())).get_json()
    activate(adm, _to["username"], _to["plan_id"], custom="on", expiry=_to_day.isoformat(), expiry_time="15:30",
             payment="on", method="cash", amount="275")                                # only the time: free, the cash is ignored
    _to_a = one("SELECT expiry_date, expiry_time, balance FROM subscribers WHERE id = %s", (_to["id"],))
    _to_n1 = one("SELECT COUNT(*) AS c FROM payments WHERE subscriber_id = %s", (_to["id"],))["c"]
    _to_aud = one("SELECT detail FROM audit_log WHERE action = 'expiry_time_changed' AND target = %s ORDER BY id DESC LIMIT 1", (_to["username"],))
    _to_same = activate(adm, _to["username"], _to["plan_id"], custom="on", expiry=_to_day.isoformat(), expiry_time="15:30")
    _to_same_msg = adm.get("/subscribers/activation").get_data(as_text=True)
    _to_pkg = activate(adm, _to["username"], _to_other, custom="on", expiry=_to_day.isoformat(), expiry_time="18:00")
    _to_pkg_msg = adm.get("/subscribers/activation").get_data(as_text=True)
    _to_b = one("SELECT expiry_date, expiry_time, plan_id FROM subscribers WHERE id = %s", (_to["id"],))
    _to_n2 = one("SELECT COUNT(*) AS c FROM payments WHERE subscriber_id = %s", (_to["id"],))["c"]
    _to_price = float(_to_ci3["price"] or 0)
    activate(adm, _to["username"], _to["plan_id"], custom="on", expiry=(_to_day + timedelta(days=3)).isoformat(), expiry_time="15:30",
             payment="on", method="cash", amount="%.2f" % _to_price)                # a later date: a renewal, charged
    _to_c = one("SELECT expiry_date FROM subscribers WHERE id = %s", (_to["id"],))
    _to_cp = one("SELECT amount, days_added FROM payments WHERE subscriber_id = %s ORDER BY id DESC LIMIT 1", (_to["id"],))
    # an expired customer: their old date is not "the current expiry" any more, so no free time change
    run("UPDATE subscribers SET expiry_date = %s, expiry_time = '10:00' WHERE id = %s", (date.today() - timedelta(days=2), _to["id"]))
    _to_n3 = one("SELECT COUNT(*) AS c FROM payments WHERE subscriber_id = %s", (_to["id"],))["c"]
    activate(adm, _to["username"], _to["plan_id"], custom="on", expiry=(date.today() - timedelta(days=2)).isoformat(), expiry_time="20:00")
    _to_d = one("SELECT expiry_date, expiry_time FROM subscribers WHERE id = %s", (_to["id"],))
    _to_n4 = one("SELECT COUNT(*) AS c FROM payments WHERE subscriber_id = %s", (_to["id"],))["c"]
    _act_js = open(os.path.join(ROOT, "panel", "static", "js", "activation.js"), encoding="utf-8").read()
    check(_to_look.get("expiry_iso") == _to_day.isoformat() and _to_look.get("expiry_time") == "10:00" and _to_look.get("time_only_ok") is True
          and _to_ci.get("time_only") is True and _to_ci.get("price") == 0 and _to_ci.get("days") == 0 and "3:30 PM" in (_to_ci.get("ends") or "")
          and "only the time can change" in (_to_ci2.get("error") or "") and not _to_ci3.get("time_only") and _to_price > 0
          and _to_a["expiry_date"] == _to_day and _to_a["expiry_time"] == "15:30" and float(_to_a["balance"]) == 0 and _to_n1 == _to_n0
          and _to_aud and "10:00 -> 15:30" in _to_aud["detail"] and "nothing charged" in _to_aud["detail"]
          and _to_same.status_code == 302 and "Nothing changed" in _to_same_msg
          and "only the time can change" in _to_pkg_msg and _to_b["plan_id"] == _to["plan_id"] and _to_b["expiry_time"] == "15:30"
          and _to_n2 == _to_n1
          and _to_c["expiry_date"] == _to_day + timedelta(days=3) and _to_cp and _to_cp["days_added"] == 3 and abs(float(_to_cp["amount"]) - _to_price) < 0.01
          and _to_d["expiry_time"] == "10:00" and _to_n4 == _to_n3
          and "setDefaultExpiry" in _act_js and "chosen.expiry_iso; expAuto = true" in _act_js and "Nothing is charged" in _act_js,
          "Custom Expiry: starts on the current expiry date and time; the same date with a new time changes only the time and "
          "charges nothing (cash typed is ignored, no payment row), refuses a package change or an unchanged time; a later "
          "date is charged for the days it adds; an expired customer's old date gets no free change "
          + repr((_to_look, _to_ci, _to_ci2, _to_a, _to_b, _to_cp, _to_d)))
    run("UPDATE subscribers SET expiry_date = %s, expiry_time = %s, balance = %s, status = %s, plan_id = %s WHERE id = %s",
        (_fa["expiry_date"], _fa["expiry_time"], _fa["balance"], _fa["status"], _fa["plan_id"], _fa["id"]))
    with db.connect() as _cf:
        with _cf.cursor() as _cur_f:
            radius.resync_username(_cur_f, _fa["username"])
        _cf.commit()

    # ---- Edit subscriber: the administrator sets the expiry date and time; RADIUS Expiration follows; a seller gets no
    # time box and cannot change the time; a bad time is refused
    _tt = one("SELECT * FROM subscribers WHERE username = 'mirpur.rahim'")
    _tdate = (date.today() + timedelta(days=20)).isoformat()

    def _tedit(c, **over):
        f = {"_csrf": "ci", "full_name": _tt["full_name"], "phone": _tt["phone"] or "", "email": _tt["email"] or "",
             "address": _tt["address"] or "", "area": _tt["area"] or "", "plan_id": str(_tt["plan_id"]),
             "status": _tt["status"], "expiry_date": _tdate, "static_ip": _tt["static_ip"] or "", "notes": _tt["notes"] or "",
             "identity": _tt["identity"] or "8877001122"}
        f.update(over)
        return c.post("/subscribers/%d/edit" % _tt["id"], data=f)
    _tpage = adm.get("/subscribers/%d/edit" % _tt["id"]).get_data(as_text=True)
    _tedit(adm, expiry_time="14:30")
    _t1 = one("SELECT expiry_date, expiry_time FROM subscribers WHERE id = %s", (_tt["id"],))
    _texp = one("SELECT value FROM radcheck WHERE username = %s AND attribute = 'Expiration'", (_tt["username"],))
    _tbad = _tedit(adm, expiry_time="25:99").get_data(as_text=True)
    _t2 = one("SELECT expiry_time FROM subscribers WHERE id = %s", (_tt["id"],))
    _tedit(adm, expiry_time="")
    _t3 = one("SELECT expiry_time FROM subscribers WHERE id = %s", (_tt["id"],))
    run("UPDATE subscribers SET expiry_time = '09:15' WHERE id = %s", (_tt["id"],))
    _tsel = client(ids["reseller"])
    _tsp = _tsel.get("/subscribers/%d/edit" % _tt["id"])
    _tedit(_tsel, expiry_time="18:00")
    _t4 = one("SELECT expiry_time FROM subscribers WHERE id = %s", (_tt["id"],))
    check('name="expiry_time"' in _tpage and _t1["expiry_date"].isoformat() == _tdate and _t1["expiry_time"] == "14:30"
          and _texp and "14:30" in _texp["value"] and "Use a time like 14:30." in _tbad and _t2["expiry_time"] == "14:30"
          and _t3["expiry_time"] is None and 'name="expiry_time"' not in _tsp.get_data(as_text=True) and _t4["expiry_time"] == "09:15",
          "edit: only the administrator sets the expiry time (RADIUS follows, empty = package time, bad time refused) %r"
          % ([_t1, _texp, _t2, _t3, _t4],))
    run("UPDATE subscribers SET expiry_date = %s, expiry_time = %s, notes = %s, identity = %s WHERE id = %s",
        (_tt["expiry_date"], _tt["expiry_time"], _tt["notes"], _tt["identity"], _tt["id"]))
    with db.connect() as _ct:
        with _ct.cursor() as _cur_t:
            radius.resync_username(_cur_t, _tt["username"])
        _ct.commit()

    # ---- CSV import: an Export file imports back (expiry_date), usernames match without case, a taken static IP is
    # refused with nothing left behind, and an update without a package keeps the customer's package
    import io as _iio
    def _imp_post(cl, text, mode="skip"):
        return cl.post("/import", data={"_csrf": "ci", "mode": mode, "file": (_iio.BytesIO(text.encode()), "x.csv")},
                       content_type="multipart/form-data")
    _ip_sub = one("SELECT id, username, static_ip FROM subscribers ORDER BY id LIMIT 1")
    run("UPDATE subscribers SET static_ip = '10.99.77.7' WHERE id = %s", (_ip_sub["id"],))
    _iplan = one("SELECT name FROM plans ORDER BY id LIMIT 1")["name"]
    _icsv = ("username,password,plan,expiry_date,static_ip\n"
             "ci_imp_new,Pass1234,%s,2027-03-01,\n"
             "%s,Pass1234,,,\n"
             "ci_imp_ipdup,Pass1234,,,10.99.77.7\n") % (_iplan, _ip_sub["username"].upper())
    _ir = _imp_post(adm, _icsv)
    _inew = one("SELECT expiry_date, plan_id FROM subscribers WHERE username = 'ci_imp_new'")
    _idup = [one("SELECT COUNT(*) AS c FROM subscribers WHERE username = 'ci_imp_ipdup'")["c"],
             one("SELECT COUNT(*) AS c FROM radcheck WHERE username = 'ci_imp_ipdup'")["c"]]
    _ipage = _ir.get_data(as_text=True)
    check(_ir.status_code == 200 and _inew and str(_inew["expiry_date"]) == "2027-03-01" and _inew["plan_id"]
          and "1 created, 0 updated, 1 skipped, 1 failed" in _ipage and "already assigned to" in _ipage and _idup == [0, 0],
          "import: Export's expiry_date column, username without case = existing (skipped), taken static IP refused %r" % (_idup,))
    run("UPDATE subscribers SET static_ip = %s WHERE id = %s", (_ip_sub["static_ip"], _ip_sub["id"]))
    run("DELETE FROM radcheck WHERE username = 'ci_imp_new'")
    run("DELETE FROM radreply WHERE username = 'ci_imp_new'")
    run("DELETE FROM radusergroup WHERE username = 'ci_imp_new'")
    run("DELETE FROM subscribers WHERE username = 'ci_imp_new'")
    # a reseller updates the name of their own customer whose package is not allocated to them: the package stays
    _irname = one("SELECT username FROM panel_admins WHERE id = %s", (ids["reseller"],))["username"]
    _iown = one("SELECT id, username, full_name, plan_id FROM subscribers WHERE created_by = %s ORDER BY id LIMIT 1", (_irname,))
    _ioff = one("SELECT id FROM plans WHERE id NOT IN (SELECT plan_id FROM user_plans WHERE user_id = %s) ORDER BY id LIMIT 1",
                (ids["reseller"],))
    if _iown and _ioff:
        run("UPDATE subscribers SET plan_id = %s WHERE id = %s", (_ioff["id"], _iown["id"]))
        _ir2 = _imp_post(client(ids["reseller"]), "username,full_name\n%s,CI import rename\n" % _iown["username"], mode="update")
        _iafter = one("SELECT full_name, plan_id FROM subscribers WHERE id = %s", (_iown["id"],))
        check(_ir2.status_code == 200 and _iafter["full_name"] == "CI import rename" and _iafter["plan_id"] == _ioff["id"],
              "import update: a customer's package stays when the file has none (even one not allocated to the reseller) %r"
              % (_iafter,))
        run("UPDATE subscribers SET full_name = %s, plan_id = %s WHERE id = %s", (_iown["full_name"], _iown["plan_id"], _iown["id"]))
        with flask_app.test_request_context():
            _ic = db.connect()
            with _ic.cursor() as _icur:
                _irow = one("SELECT * FROM subscribers WHERE id = %s", (_iown["id"],))
                _iplanrow = one("SELECT * FROM plans WHERE id = %s", (_irow["plan_id"],)) if _irow["plan_id"] else None
                __import__("radius").sync_subscriber(_icur, _irow["username"], _iplanrow, _irow["status"],
                                                     _irow["expiry_date"], _irow["static_ip"])
            _ic.commit()
            _ic.close()
    else:
        check(False, "import update test: no reseller customer or unallocated package in the fixture %r" % ([_iown, _ioff],))

    # ---- Import sample: the downloaded sample imports as it is (real package names, future dates)
    _smp = adm.get("/import/sample.csv")
    _smp_rows = list(__import__("csv").DictReader(__import__("io").StringIO(_smp.get_data(as_text=True))))
    _smp_plans = {r["name"] for r in run_q("SELECT name FROM plans")}
    _smp_ok = all(r["plan"] in _smp_plans and r["expiry"] > str(__import__("datetime").date.today()) for r in _smp_rows)
    _smp_ip = one("SELECT username FROM subscribers WHERE static_ip = '10.20.0.15'")
    _smp_r = adm.post("/import", data={"_csrf": "ci", "mode": "skip", "file": (__import__("io").BytesIO(_smp.get_data()), "s.csv")},
                      content_type="multipart/form-data").get_data(as_text=True)
    _smp_made = [r["username"] for r in run_q("SELECT username FROM subscribers WHERE username IN ('rahim01', 'karim02')")]
    for _u in ("rahim01", "karim02"):
        for _t in ("radcheck", "radreply", "radusergroup", "subscribers"):
            run("DELETE FROM %s WHERE username = %%s" % _t, (_u,))
    check(_smp.status_code == 200 and len(_smp_rows) == 2 and _smp_ok and "email" in _smp_rows[0]
          and (_smp_ip is not None or ("2 created" in _smp_r and sorted(_smp_made) == ["karim02", "rahim01"])),
          "import sample: real package names, future expiry, and it imports as it is %r" % (_smp_made,))

    # ---- Admin gives balance to a sub-reseller "from the reseller": the reseller pays it (not company income), too little is
    # refused, a minus gives it back to the reseller; unticked it is company money (Cashflow User Payment) as before
    _bp = one("SELECT a.id, a.username, a.balance, a.parent_id, p.username AS pname, p.balance AS pbal FROM panel_admins a "
              "JOIN panel_admins p ON p.id = a.parent_id WHERE a.id = %s", (ids["subreseller"],))
    _bp_last = one("SELECT COALESCE(MAX(id), 0) AS m FROM user_ledger")["m"]
    run("UPDATE panel_admins SET balance = 1000 WHERE id = %s", (_bp["parent_id"],))
    run("UPDATE panel_admins SET balance = 0 WHERE id = %s", (_bp["id"],))
    def _bp_give(amount, from_parent=True):
        d = {"_csrf": "ci", "user_id": str(_bp["id"]), "method": "cash", "amount": str(amount), "note": "ci"}
        if from_parent:
            d["from_parent"] = "1"
        adm.post("/admins/balance", data=d)
        return [float(one("SELECT balance FROM panel_admins WHERE id = %s", (i,))["balance"]) for i in (_bp["parent_id"], _bp["id"])]
    def _bp_income():
        return one("SELECT COUNT(*) AS c " + __import__("db").TOPUP_FROM + " AND ul.id > %s AND ul.user_id IN (%s, %s)",
                   (_bp_last, _bp["id"], _bp["parent_id"]))["c"]
    _bp1 = _bp_give(300)
    _bp_inc1 = _bp_income()
    _bp2 = _bp_give(5000)
    _bp3 = _bp_give(-100)
    _bp_inc3 = _bp_income()
    _bp4 = _bp_give(50, from_parent=False)
    _bp_inc4 = _bp_income()
    _bp_lines = [(r["user_id"] == _bp["parent_id"], float(r["amount"]), r["method"])
                 for r in run_q("SELECT user_id, amount, method FROM user_ledger WHERE id > %s ORDER BY id", (_bp_last,))]
    _bp_page = adm.get("/admins").get_data(as_text=True)
    check(_bp1 == [700.0, 300.0] and _bp2 == [700.0, 300.0] and _bp3 == [800.0, 200.0] and _bp4 == [800.0, 250.0]
          and _bp_inc1 == 0 and _bp_inc3 == 0 and _bp_inc4 == 1
          and _bp_lines[:2] == [(True, -300.0, "transfer"), (False, 300.0, "transfer")]
          and "data-bal-parent" in _bp_page and '"parent_name": "%s"' % _bp["pname"] in _bp_page,
          "admin balance from the reseller: reseller pays (700/300), too little refused, minus goes back (800/200), "
          "unticked = company income %r" % ([_bp1, _bp2, _bp3, _bp4, _bp_inc1, _bp_inc3, _bp_inc4],))
    run("DELETE FROM user_ledger WHERE id > %s AND user_id IN (%s, %s)", (_bp_last, _bp["id"], _bp["parent_id"]))
    run("UPDATE panel_admins SET balance = %s WHERE id = %s", (_bp["pbal"], _bp["parent_id"]))
    run("UPDATE panel_admins SET balance = %s WHERE id = %s", (_bp["balance"], _bp["id"]))

    # ---- Activation window: "New expiry" is the server's own answer (calendar month, the running account's time kept),
    #      not "30 Days 720 Hours"; the state uses the end time; a second click cannot post twice
    import calendar as _cal
    _xs = one("SELECT id, username, plan_id, expiry_date, expiry_time, status FROM subscribers "
              "WHERE created_by NOT IN ('karim', 'karim_sub') AND plan_id IS NOT NULL ORDER BY id LIMIT 1")
    _xp = one("SELECT id, duration, duration_type, validity_days, fixed_expire_day, fixed_expire_time FROM plans WHERE id = %s",
              (_xs["plan_id"],))
    run("UPDATE plans SET duration = 1, duration_type = 'month', validity_days = 30, fixed_expire_day = NULL, "
        "fixed_expire_time = NULL WHERE id = %s", (_xp["id"],))
    _xb = date.today() + timedelta(days=10)
    run("UPDATE subscribers SET expiry_date = %s, expiry_time = '10:30', status = 'active' WHERE id = %s", (_xb, _xs["id"]))
    _xi = adm.get("/subscribers/charge-info?u=%s&plan=%d" % (_xs["username"], _xp["id"])).get_json()
    _ym = _xb.year * 12 + _xb.month
    _xn = date(_ym // 12, _ym % 12 + 1, min(_xb.day, _cal.monthrange(_ym // 12, _ym % 12 + 1)[1]))
    _xc = adm.get("/subscribers/charge-info?u=%s&plan=%d&exp=%s&t=08:15" % (_xs["username"], _xp["id"],
                                                                         (_xb + timedelta(days=5)).isoformat())).get_json()
    _xc_bad = adm.get("/subscribers/charge-info?u=%s&plan=%d&exp=%s" % (_xs["username"], _xp["id"], (_xb - timedelta(days=1)).isoformat())).get_json()
    _xc_same = adm.get("/subscribers/charge-info?u=%s&plan=%d&exp=%s" % (_xs["username"], _xp["id"], _xb.isoformat())).get_json()   # time only
    run("UPDATE subscribers SET expiry_date = %s, expiry_time = '00:00' WHERE id = %s", (date.today(), _xs["id"]))
    _xl = adm.get("/subscribers/lookup?q=%s" % _xs["username"]).get_json()["items"]
    _xl = [i for i in _xl if i["username"] == _xs["username"]][0]
    run("UPDATE subscribers SET expiry_date = %s, expiry_time = %s, status = %s WHERE id = %s",
        (_xs["expiry_date"], _xs["expiry_time"], _xs["status"], _xs["id"]))
    run("UPDATE plans SET duration = %s, duration_type = %s, validity_days = %s, fixed_expire_day = %s, fixed_expire_time = %s "
        "WHERE id = %s", (_xp["duration"], _xp["duration_type"], _xp["validity_days"], _xp["fixed_expire_day"],
                          _xp["fixed_expire_time"], _xp["id"]))
    check(_xi["ends"] == _xn.strftime("%d %b %Y") + " 10:30 AM" and _xi["days"] == (_xn - _xb).days,
          "activation shows the new expiry: one calendar month after the running expiry, at the customer's own time %r" % _xi)
    check(_xc["ends"] == (_xb + timedelta(days=5)).strftime("%d %b %Y") + " 8:15 AM" and _xc["days"] == 5
          and _xc_bad["ends"] is None and (_xc_same.get("time_only") is True if _xb >= date.today() else _xc_same.get("ends") is None),
          "with Custom Expiry the new expiry is the typed date and time (none for a date before the current expiry; the current "
          "expiry date itself is a time-only change)")
    check(_xl["state"] == "expired" and _xl.get("code"),
          "the Activation search shows Expired once the end time has passed today, and the subscriber code")
    _xf = adm.get("/subscribers/activation").get_data(as_text=True)
    _xjs = open(os.path.join(ROOT, "panel", "static", "js", "activation.js"), encoding="utf-8").read()
    check("New expiry" in _xf and "Package Time" not in _xf and "days * 24" not in _xjs and ".toISOString()" not in _xjs
          and "e.preventDefault();\n    if (submitting) return;" in _xjs,
          "the Activation window: New expiry (no hours count), local dates for the minimum, and no double post on a second click")

    # ---- Users menu: Roles' Add / Rename popups sit in the page (they were inside <title>), the users list search reads
    #      only the facts (not the Actions menu), a reseller with no package allocated shows 0, balance errors go back
    _rl_html = adm.get("/roles").get_data(as_text=True)
    _rl_head = _rl_html.split("</title>", 1)[0]
    check("<dialog" not in _rl_head and 'id="role-dlg"' in _rl_html.split("</title>", 1)[1]
          and 'id="rename-dlg"' in _rl_html and "<title>Roles · " in _rl_html,
          "Roles: the Add Role and Rename popups are in the page body, not inside the browser title")
    _ul_html = adm.get("/admins?group=reseller").get_data(as_text=True)
    check('id="uq"' in _ul_html and 'data-filter="#uTbl"' not in _ul_html and 'td:not(.act)' in _ul_html
          and 'class="panel xpanel lt-panel"' in _ul_html,
          "Users: one search (the list's own, with paging), reading the cells but not the Actions menu")
    _rs_id = ids["reseller"]
    _rs_plans = run_q("SELECT * FROM user_plans WHERE user_id = %s", (_rs_id,))     # whole rows (price too)
    run("DELETE FROM user_plans WHERE user_id = %s", (_rs_id,))
    _ul0 = adm.get("/admins?group=reseller").get_data(as_text=True)
    _av0 = adm.get("/admins/%d" % _rs_id).get_data(as_text=True)
    for _row in _rs_plans:
        run("INSERT INTO user_plans (%s) VALUES (%s)" % (", ".join(_row), ", ".join(["%s"] * len(_row))), list(_row.values()))
    _tp = one("SELECT COUNT(*) AS c FROM plans")["c"]
    check('title="Nothing allocated: this account cannot sell any package">0<' in _ul0
          and ("0 of %d packages" % _tp) in _av0,
          "a reseller with no package allocated shows 0 (it can sell none), not every package")
    _bb = adm.post("/admins/balance", data={"_csrf": "ci", "user_id": _rs_id, "method": "", "amount": "10",
                                            "next": "/admins?group=reseller"})
    check(_bb.status_code == 302 and _bb.headers.get("Location", "").endswith("/admins?group=reseller"),
          "Add balance refused (no method) goes back to the list it was opened from")
    _rp_html = adm.get("/roles/support/permissions").get_data(as_text=True)
    check('href="/roles"' in _rp_html and 'class="permform lt-perm"' in _rp_html and 'class="perm-role"' in _rp_html,
          "Permissions page: the role in the title and a way back to Roles")

    # ---- UI / UX audit: phones keep 16px text boxes (no iOS zoom) and 44px buttons in the light restyles; no table or
    #      page-head group is left without styles
    _css = open(os.path.join(ROOT, "panel", "static", "css", "app.css"), encoding="utf-8").read()
    _audit = _css.split("UI / UX audit (all pages)", 1)[-1]
    _tpl = lambda n: open(os.path.join(ROOT, "panel", "templates", n), encoding="utf-8").read()
    check("textarea { font-size: 16px; }" in _audit and ".subs-tools .btn, .lt-tools .btn, .sv-actions.sub-sv .btn" in _audit
          and ".grid2 { grid-template-columns: minmax(0, 1fr); }" in _audit and "img, video, iframe { max-width: 100%; }" in _audit
          and ".page-head .page-actions, .page-head .head-actions" in _audit,
          "phones: 16px textareas, 44px buttons kept in the light restyles, one-column pairs, pictures fit, page-head groups laid out")
    _nt = adm.get("/notices").get_data(as_text=True)
    check('class="table-wrap"' not in _tpl("notices.html") and '<table class="tbl">' in _tpl("notices.html") and _nt.count("<html") == 1
          and 'style="grid-template-columns' not in _tpl("import.html") and 'class="stat3 four"' in _tpl("import.html"),
          "Notices uses the panel table (phone cards), the Import result is a 2 x 2 grid on phones")

    # ---- RADIUS audit: auto renew never overwrites a payment / renewal made while its batch runs
    import maintenance as _mtr
    _rp = one("SELECT id FROM plans WHERE validity_days > 0 ORDER BY id LIMIT 1")["id"]
    for _u in ("ci.race.a", "ci.race.b"):
        run("INSERT INTO subscribers (username, full_name, status, expiry_date, created_by, plan_id, balance, auto_renew, net_disabled) "
            "VALUES (%s, 'Race test', 'active', CURDATE() - INTERVAL 1 DAY, 'admin', %s, 5000, 1, 0)", (_u, _rp))
    _ra = one("SELECT id FROM subscribers WHERE username = 'ci.race.a'")["id"]
    _rb = one("SELECT id FROM subscribers WHERE username = 'ci.race.b'")["id"]
    _rprice = round(float(one("SELECT " + db.CUSTOMER_PRICE + " AS p FROM subscribers s WHERE s.id = %s", (_rb,))["p"] or 0), 2)
    _keep_bl = _mtr.db.blocked_usernames

    def _meanwhile(*a, **k):       # runs after the batch was read, before it is worked through: another payment lands
        run("UPDATE subscribers SET expiry_date = CURDATE() + INTERVAL 20 DAY, balance = balance + 100 WHERE id = %s", (_ra,))
        run("UPDATE subscribers SET balance = balance + 700 WHERE id = %s", (_rb,))
        return _keep_bl(*a, **k)
    _mtr.db.blocked_usernames = _meanwhile
    _cr = db.connect()
    try:
        with _cr.cursor() as _cur:
            _mtr.subscriber_automation(_cr, _cur)
    finally:
        _mtr.db.blocked_usernames = _keep_bl
        _cr.close()
    _rra = one("SELECT balance, expiry_date FROM subscribers WHERE id = %s", (_ra,))
    _rrb = one("SELECT balance, expiry_date FROM subscribers WHERE id = %s", (_rb,))
    _rpa = one("SELECT COUNT(*) AS c FROM payments WHERE subscriber_id = %s", (_ra,))["c"]
    _rpb = one("SELECT COUNT(*) AS c FROM payments WHERE subscriber_id = %s", (_rb,))["c"]
    import inspect as _insp
    _msrc = _insp.getsource(_mtr.main)
    check(float(_rra["balance"]) == 5100 and _rra["expiry_date"] == date.today() + timedelta(days=20) and _rpa == 0
          and abs(float(_rrb["balance"]) - (5700 - _rprice)) < 0.01 and _rrb["expiry_date"] > date.today() and _rpb == 1
          and "try:\n        done = apply_plan_states(conn, cur, s)" in _msrc,
          "auto renew works on each customer's row as it is now: a renewal made meanwhile is not renewed again, a payment "
          "made meanwhile is kept; a failing expiry / quota step no longer stops the stale-session close")
    for _sid in (_ra, _rb):
        for _tb in ("payments", "sub_ledger"):
            run("DELETE FROM " + _tb + " WHERE subscriber_id = %s", (_sid,))
    # ---- bulk delete disconnects the deleted customers (a router that cannot be reached: queued for the NOC service)
    run("INSERT INTO subscribers (username, full_name, status, expiry_date, created_by, plan_id) "
        "VALUES ('ci.bulk.del', 'Bulk del', 'active', CURDATE() + INTERVAL 5 DAY, 'admin', %s)", (_rp,))
    _bd = one("SELECT id FROM subscribers WHERE username = 'ci.bulk.del'")["id"]
    run("INSERT INTO radacct (acctsessionid, acctuniqueid, username, nasipaddress, framedipaddress, acctstarttime, acctupdatetime) "
        "VALUES ('ci-bd', 'ci-bd-u', 'ci.bulk.del', '10.9.88.1', '10.0.88.2', NOW() - INTERVAL 1 HOUR, NOW())")
    adm.post("/subscribers/bulk", data={"_csrf": "ci", "action": "delete", "ids": str(_bd)})
    _bdq = one("SELECT COUNT(*) AS c FROM coa_queue WHERE username = 'ci.bulk.del' AND reason = 'bulk delete'")["c"]
    _bdg = one("SELECT COUNT(*) AS c FROM subscribers WHERE id = %s", (_bd,))["c"]
    check(_bdg == 0 and _bdq == 1, "bulk delete disconnects the deleted customers' live sessions (or queues them to retry)")
    run("DELETE FROM coa_queue WHERE username = 'ci.bulk.del'")
    run("DELETE FROM radacct WHERE acctuniqueid = 'ci-bd-u'")

    # ---- Subscribers list: the ticked customers are kept across search / pages / filters (this tab's sessionStorage);
    #      the bulk bar lists them with a remove button each and Clear all; bulk Apply and the Mass windows act on all of
    #      them (customers not on this page go as hidden ids); a sent action clears them; a search with no match still
    #      has the bar and the Mass buttons
    _ks = [one("SELECT id, username, grace_until FROM subscribers ORDER BY id LIMIT 1"),
                  one("SELECT id, username, grace_until FROM subscribers ORDER BY id DESC LIMIT 1")]
    _ks_p1 = adm.get("/subscribers?q=%s" % _ks[0]["username"]).get_data(as_text=True)
    _ks_p0 = adm.get("/subscribers?q=zz-no-such-customer-zz").get_data(as_text=True)
    adm.post("/subscribers/bulk", data={"_csrf": "ci", "action": "grace", "days": "3", "ids": [str(_ks[0]["id"]), str(_ks[1]["id"])]})
    _ks_g = [one("SELECT grace_until FROM subscribers WHERE id = %s", (k["id"],))["grace_until"] for k in _ks]
    for k in _ks:
        run("UPDATE subscribers SET grace_until = %s WHERE id = %s", (k["grace_until"], k["id"]))
    _ks_js = open(os.path.join(ROOT, "panel", "static", "js", "app.js"), encoding="utf-8").read()
    _ks_css = open(os.path.join(ROOT, "panel", "static", "css", "app.css"), encoding="utf-8").read()
    check(_ks[0]["id"] != _ks[1]["id"] and all(gu == date.today() + timedelta(days=3) for gu in _ks_g)
          and "data-sel-chips" in _ks_p1 and "data-sel-clear" in _ks_p1 and "data-sel-extra" in _ks_p1
          and 'id="bulkForm"' in _ks_p0 and "data-sel-chips" in _ks_p0 and 'data-mass-open="mass-act-dlg"' in _ks_p0
          and 'var KEY = "subs.sel"' in _ks_js and "sessionStorage" in _ks_js
          and "if (here[k]) return;" in _ks_js and "if (e.defaultPrevented) return;" in _ks_js
          and 'f === form || f.id === "massForm"' in _ks_js and "e.persisted" in _ks_js
          and ".row-check\", tbl).filter" not in _ks_js and ".sel-chip {" in _ks_css,
          "Subscribers: ticked customers are kept across search and pages, listed in the bulk bar with remove / Clear all, "
          "sent with bulk Apply and the Mass windows (off-page ones as hidden ids), cleared once sent; a bulk action on "
          "customers from two searches changes both %r" % (_ks_g,))
    # ---- daily quota counts what a long PPPoE session used today (its counter minus today's first mark)
    _src_plan = one("SELECT * FROM plans WHERE id = %s", (_rp,))
    _cols = [c for c in _src_plan if c != "id"]
    _vals = dict(_src_plan, name="ci-quota-long", quota_daily_gb=1, quota_weekly_gb=None, quota_total_gb=None,
                 expired_policy="", policy_group="")
    if "label" in _vals:
        _vals["label"] = "CI quota long"
    run("INSERT INTO plans (" + ", ".join(_cols) + ") VALUES (" + ", ".join(["%s"] * len(_cols)) + ")", [_vals[c] for c in _cols])
    _qp = one("SELECT id FROM plans WHERE name = 'ci-quota-long'")["id"]
    run("INSERT INTO subscribers (username, full_name, status, expiry_date, created_by, plan_id) "
        "VALUES ('ci.quota.long', 'Quota', 'active', CURDATE() + INTERVAL 5 DAY, 'admin', %s)", (_qp,))
    _qs = one("SELECT id FROM subscribers WHERE username = 'ci.quota.long'")["id"]
    _GB = 1024 ** 3
    run("INSERT INTO radacct (acctsessionid, acctuniqueid, username, nasipaddress, framedipaddress, acctstarttime, acctupdatetime, "
        "acctinputoctets, acctoutputoctets) VALUES ('ci-ql', 'ci-ql-u', 'ci.quota.long', '10.9.88.1', '10.0.88.3', "
        "NOW() - INTERVAL 3 DAY, NOW(), %s, %s)", (_GB // 2, 4 * _GB))
    _qacct = one("SELECT radacctid FROM radacct WHERE acctuniqueid = 'ci-ql-u'")["radacctid"]
    run("INSERT INTO quota_marks (radacctid, mark_date, octets) VALUES (%s, %s, %s)", (_qacct, date.today(), 4 * _GB))

    def _states():
        _cq = db.connect()
        try:
            with _cq.cursor() as _cur:
                _cur.execute("SELECT skey, svalue FROM settings")
                _mtr.apply_plan_states(_cq, _cur, {r["skey"]: r["svalue"] for r in _cur.fetchall()})
        finally:
            _cq.close()
        return one("SELECT quota_hit FROM subscribers WHERE id = %s", (_qs,))["quota_hit"]
    _q_under = _states()                                   # 0.5 GB used today: under the 1 GB
    run("UPDATE radacct SET acctoutputoctets = acctoutputoctets + %s WHERE radacctid = %s", (_GB, _qacct))
    _q_over = _states()                                    # 1.5 GB today: over
    run("DELETE FROM quota_marks WHERE radacctid = %s", (_qacct,))
    run("UPDATE radacct SET acctstarttime = NOW() - INTERVAL 3 DAY WHERE radacctid = %s", (_qacct,))
    _q_nomark = _states()                                  # no mark: counts nothing, nobody cut by mistake
    _q_marked = one("SELECT COUNT(*) AS c FROM quota_marks WHERE radacctid = %s AND mark_date = %s", (_qacct, date.today()))["c"]
    check(_q_under == "" and _q_over == "daily" and _q_nomark == "" and _q_marked == 1,
          "daily quota: a PPPoE session up for days counts what it used today (counter minus today's mark); without a "
          "mark it adds nothing; every open older session gets today's mark")
    run("DELETE FROM quota_marks WHERE radacctid = %s", (_qacct,))
    run("DELETE FROM radacct WHERE radacctid = %s", (_qacct,))
    run("DELETE FROM coa_queue WHERE username = 'ci.quota.long'")
    with flask_app.app_context():
        _rcur = db.connect()
        try:
            with _rcur.cursor() as _c:
                radius.remove_subscriber(_c, "ci.quota.long")
            _rcur.commit()
        finally:
            _rcur.close()
    run("DELETE FROM subscribers WHERE id = %s", (_qs,))
    run("DELETE FROM plans WHERE id = %s", (_qp,))
    # ---- a router that restarted (SNMP uptime went back): only sessions silent since that start are closed
    import noc as _nocr
    run("INSERT INTO radacct (acctsessionid, acctuniqueid, username, nasipaddress, framedipaddress, acctstarttime, acctupdatetime) "
        "VALUES ('ci-rb1', 'ci-rb1-u', 'ci.rb.old', '10.9.77.1', '10.0.77.2', NOW() - INTERVAL 2 HOUR, NOW() - INTERVAL 10 MINUTE), "
        "('ci-rb2', 'ci-rb2-u', 'ci.rb.new', '10.9.77.1', '10.0.77.3', NOW() - INTERVAL 1 MINUTE, NOW()), "
        "('ci-rb3', 'ci-rb3-u', 'ci.rb.live', '10.9.77.1', '10.0.77.4', NOW() - INTERVAL 2 HOUR, NOW() - INTERVAL 1 MINUTE)")
    _cn = db.connect()
    try:
        with _cn.cursor() as _cur:
            _rb_early = _nocr.close_reboot_sessions(_cur, "10.9.77.1", 100, 180)      # too soon after the start: wait
            _rb_old = _nocr.close_reboot_sessions(_cur, "10.9.77.1", 2 * 86400, 180)  # started days ago: nothing new
            _rb_yes = _nocr.close_reboot_sessions(_cur, "10.9.77.1", 300, 180)
        _cn.commit()
    finally:
        _cn.close()
    _rbo = one("SELECT acctstoptime, acctterminatecause FROM radacct WHERE acctuniqueid = 'ci-rb1-u'")
    _rbn = one("SELECT acctstoptime FROM radacct WHERE acctuniqueid = 'ci-rb2-u'")
    _rbl = one("SELECT acctstoptime FROM radacct WHERE acctuniqueid = 'ci-rb3-u'")
    check(_rb_early == 0 and _rb_old == 0 and _rb_yes == 1 and _rbo["acctstoptime"] is not None
          and _rbo["acctterminatecause"] == "NAS-Reboot" and _rbn["acctstoptime"] is None and _rbl["acctstoptime"] is None
          and _nocr.interim_wait({"interim_interval": "300"}) == 420,
          "router restart: only sessions silent since the start (for an interim interval + 2 min) are closed; newer ones "
          "and live ones still sending updates (an SNMP-only restart) are kept")
    run("DELETE FROM radacct WHERE acctuniqueid IN ('ci-rb1-u', 'ci-rb2-u', 'ci-rb3-u')")
    # ---- a static IP inside a dynamic IP pool is warned about (not refused)
    run("INSERT INTO ip_pools (name, ranges) VALUES ('ci-pool-warn', '10.77.0.2-10.77.0.254')")
    with flask_app.test_request_context():
        import app as _appm
        _w_in = _appm.static_ip_pool_warning("10.77.0.9")
        _w_out = _appm.static_ip_pool_warning("10.78.0.9")
    run("DELETE FROM ip_pools WHERE name = 'ci-pool-warn'")
    _asrc = open(os.path.join(ROOT, "panel", "app.py"), encoding="utf-8").read()
    check("ci-pool-warn" in _w_in and _w_out == "" and _asrc.count('flash(form["ip_warn"], "warn")') == 2,
          "a static IP inside an IP pool shows a conflict warning when the customer is saved (new or edit)")
    for _sid in (_ra, _rb):
        with flask_app.app_context():
            _u = one("SELECT username FROM subscribers WHERE id = %s", (_sid,))["username"]
            _rc = db.connect()
            try:
                with _rc.cursor() as _c:
                    radius.remove_subscriber(_c, _u)
                    _c.execute("DELETE FROM coa_queue WHERE username = %s", (_u,))
                _rc.commit()
            finally:
                _rc.close()
        run("DELETE FROM subscribers WHERE id = %s", (_sid,))

    # ---- per-day usage (usage_daily): exact across a long session, from the day marks; the portal's 30-day / 12-month data
    _GB2 = 1024 ** 3
    _td, _yd = date.today(), date.today() - timedelta(days=1)
    run("INSERT INTO radacct (acctsessionid, acctuniqueid, username, nasipaddress, framedipaddress, acctstarttime, acctupdatetime, "
        "acctinputoctets, acctoutputoctets) VALUES ('ci-us1', 'ci-us1-u', 'ci.usage', '10.9.66.1', '10.0.66.2', "
        "NOW() - INTERVAL 3 DAY, NOW(), %s, %s)", (3 * _GB2, 6 * _GB2))
    run("INSERT INTO radacct (acctsessionid, acctuniqueid, username, nasipaddress, framedipaddress, acctstarttime, acctstoptime, "
        "acctinputoctets, acctoutputoctets) VALUES ('ci-us2', 'ci-us2-u', 'ci.usage', '10.9.66.1', '10.0.66.2', "
        "%s, %s, %s, %s)", (datetime.combine(_td, datetime.min.time()), datetime.combine(_td, datetime.min.time()),
                            _GB2 // 2, _GB2 // 2))
    _us1 = one("SELECT radacctid FROM radacct WHERE acctuniqueid = 'ci-us1-u'")["radacctid"]
    run("INSERT INTO quota_marks (radacctid, mark_date, octets, in_oct, out_oct) VALUES (%s, %s, %s, %s, %s), (%s, %s, %s, %s, %s)",
        (_us1, _yd, 3 * _GB2, _GB2, 2 * _GB2, _us1, _td, 6 * _GB2, 2 * _GB2, 4 * _GB2))
    _cu = db.connect()
    try:
        with _cu.cursor() as _cur:
            _cur.execute("SELECT * FROM plans")
            _mtr.record_usage(_cu, _cur, {p["id"]: p for p in _cur.fetchall()})
    finally:
        _cu.close()
    _uy = one("SELECT in_oct, out_oct FROM usage_daily WHERE username = 'ci.usage' AND day = %s", (_yd,))
    _ut = one("SELECT in_oct, out_oct FROM usage_daily WHERE username = 'ci.usage' AND day = %s", (_td,))
    with flask_app.test_request_context():
        import mod_portal as _mp
        _uc = _mp.usage_charts("ci.usage", _td)
    _ptpl = open(os.path.join(ROOT, "panel", "templates", "portal.html"), encoding="utf-8").read()
    check(_uy and int(_uy["in_oct"]) == _GB2 and int(_uy["out_oct"]) == 2 * _GB2
          and _ut and int(_ut["in_oct"]) == _GB2 + _GB2 // 2 and int(_ut["out_oct"]) == 2 * _GB2 + _GB2 // 2
          and len(_uc["bars"]) == 30 and len(_uc["mbars"]) == 12 and _uc["bars"][-1]["down"] == 2 * _GB2 + _GB2 // 2
          and _uc["bars"][-2]["up"] == _GB2 and "Monthly usage" in _ptpl and "last 30 days" in _ptpl,
          "per-day usage: a session up for days is split exactly by the day marks (yesterday 1+2 GB, today 1.5+2.5 GB); "
          "the portal shows the last 30 days and 12 months from it")
    run("DELETE FROM quota_marks WHERE radacctid = %s", (_us1,))
    run("DELETE FROM radacct WHERE acctuniqueid IN ('ci-us1-u', 'ci-us2-u')")
    run("DELETE FROM usage_daily WHERE username = 'ci.usage'")
    # ---- NOC: a router restart is recorded (time, sessions closed), alerted and shown on Logs & System Health
    run("INSERT INTO nas (nasname, shortname, type, secret, description, group_id, coa_enabled) "
        "VALUES ('10.9.55.1', 'ci-reboot', 'other', 'x', '', 0, 1)")
    _rnid = one("SELECT id FROM nas WHERE nasname = '10.9.55.1'")["id"]
    run("INSERT INTO nas_health (nas_id, checked_at, reachable, uptime_s, boot_at) VALUES (%s, NOW(), 1, 259200, NOW() - INTERVAL 3 DAY)",
        (_rnid,))
    run("INSERT INTO radacct (acctsessionid, acctuniqueid, username, nasipaddress, framedipaddress, acctstarttime, acctupdatetime) "
        "VALUES ('ci-rr', 'ci-rr-u', 'ci.rr', '10.9.55.1', '10.0.55.2', NOW() - INTERVAL 1 HOUR, NOW() - INTERVAL 9 MINUTE)")
    _keep_pa = _nocr.probe_all
    _nocr.probe_all = lambda routers, comm: {r["id"]: ({"reachable": True, "snmp_ok": True, "uptime_s": 300} if r["id"] == _rnid
                                                      else {"reachable": True}) for r in routers}
    _ch = db.connect()
    try:
        with _ch.cursor() as _cur:
            _nocr.health_round(_ch, _cur, {"tg_on": "0", "interim_interval": "60"})
    finally:
        _nocr.probe_all = _keep_pa
        _ch.close()
    _rh = one("SELECT reboot_closed, rebooted_at FROM nas_health WHERE nas_id = %s", (_rnid,))
    _rr = one("SELECT acctterminatecause FROM radacct WHERE acctuniqueid = 'ci-rr-u'")
    with flask_app.test_request_context():
        import mod_noc as _mn
        _hl = [h for h in _mn._health() if h["id"] == _rnid]
    _njs = open(os.path.join(ROOT, "panel", "static", "js", "noc.js"), encoding="utf-8").read()
    check(_rh["reboot_closed"] == 1 and _rh["rebooted_at"] is not None and _rr["acctterminatecause"] == "NAS-Reboot"
          and _hl and _hl[0]["reboot"] and _hl[0]["reboot_closed"] == 1 and "old session(s) closed" in _njs
          and "Router restarted" in _insp.getsource(_nocr.health_round),
          "NOC: a router restart closes its old sessions, is saved (when, how many), alerted and shown on the router card")
    run("DELETE FROM radacct WHERE acctuniqueid = 'ci-rr-u'")
    run("DELETE FROM nas_health WHERE nas_id = %s", (_rnid,))
    run("DELETE FROM nas WHERE id = %s", (_rnid,))
    # ---- Logs > RADIUS logins: its own page with filters; every reason the filter (SQL) finds is the reason shown (Python)
    import re as _re2, mod_radlog as _rl
    _rl_cases = [("password", {}, "rlm_pap: Cleartext password does not match \"known good\" password"),
                 ("expired", {"expiry_date": date.today() - timedelta(days=3)}, "Account expired at 'x'"),
                 ("expired", {"expiry_date": date.today() - timedelta(days=3)}, ""),
                 ("mac", {"mac_bind": "AA:BB:CC:00:00:01"}, ""), ("online", {}, "Multiple logins (max 1)"),
                 ("off", {"status": "suspended"}, "rlm_pap: x"), ("format", {}, "Rejected: Multiple @ in User-Name"),
                 ("nopass", {}, "No \"known good\" password found"), ("other", {}, "something 100% odd"),
                 ("unknown", None, "Rejected: Multiple @ in User-Name")]
    run("INSERT INTO nas (nasname, shortname, type, secret) VALUES ('10.9.77.1', 'ci-rl-nas', 'other', 'ci-secret')")
    for _n, (_k, _cols, _why) in enumerate(_rl_cases):
        if _cols is not None:
            _c = dict({"status": "active", "expiry_date": date.today() + timedelta(days=9), "mac_bind": ""}, **_cols)
            run("INSERT INTO subscribers (username, full_name, status, expiry_date, mac_bind, created_by, plan_id) VALUES "
                "(%s, 'CI', %s, %s, %s, 'admin', %s)", ("cirl%d@a@b" % _n, _c["status"], _c["expiry_date"], _c["mac_bind"], _rp))
        for _t in range(2 if _n == 0 else 1):
            run("INSERT INTO radpostauth (username, pass, reply, authdate, reason, nas_ip, mac) VALUES "
                "(%s, '', 'Access-Reject', NOW(), %s, '10.9.77.1', 'AA:BB:CC:00:00:99')", ("cirl%d@a@b" % _n, _why))
    run("INSERT INTO radpostauth (username, pass, reply, authdate, nas_ip, mac) VALUES ('cirl0@a@b', '', 'Access-Accept', NOW(), '10.9.77.1', 'AA:BB:CC:00:00:77')")
    run("INSERT INTO radpostauth (username, pass, reply, authdate, nas_ip) VALUES ('cirl.old', '', 'Access-Accept', NOW() - INTERVAL 2 DAY, '10.9.77.1')")
    _rlu = "/logs/radius-logins?q=cirl"
    _rlp = lambda extra="": adm.get(_rlu + extra).get_data(as_text=True)
    _rl_bad = []
    for _k, _lbl in _rl.KINDS:
        _pg1 = _rlp("&reason=" + _k)
        _want = {"cirl%d@a@b" % _n for _n, c in enumerate(_rl_cases) if c[0] == _k}
        _got = set(_re2.findall(r">(cirl[^<]*)<", _pg1))
        if not _want or _got != _want:
            _rl_bad.append((_k, _want, _got))
        with flask_app.test_request_context(_rlu + "&reason=" + _k):
            _, _w, _a = _rl.filters()
            _kinds = {r["kind"] for r in _rl._finish(_rl.q(_rl.SELECT + _rl.FROM + _w, _a))}
        if _kinds != {_k}:
            _rl_bad.append((_k, _kinds))
    check(not _rl_bad, "RADIUS logins: each refused reason finds exactly the logins shown with that reason %r" % _rl_bad)
    _rl_all, _rl_ok, _rl_cust = _rlp(), _rlp("&result=accept"), _rlp("&view=customer")
    _rl_mac = adm.get("/logs/radius-logins?q=aabb.cc00.0077").get_data(as_text=True)
    _rl_old = _rlp("&from=%s" % (date.today() - timedelta(days=3)).isoformat())
    _rl_nas = adm.get("/logs/radius-logins?nas=10.9.77.1").get_data(as_text=True)
    _rl_nas2 = adm.get("/logs/radius-logins?q=cirl&nas=10.10.0.1").get_data(as_text=True)
    _cnt = lambda h: len(_re2.findall(r">cirl[^<]*<", h))
    check(_cnt(_rl_all) == 12 and _cnt(_rl_ok) == 1 and _cnt(_rl_mac) == 1 and _cnt(_rl_nas) == 12 and _cnt(_rl_nas2) == 0
          and "cirl.old" not in _rl_all and "cirl.old" in _rl_old and _cnt(_rl_cust) == 10 and 'data-label="Tries">3<' in _rl_cust
          and "ci-rl-nas" in _rl_all and "Why?" in _rl_all and "data-live-url" in _rl_all and "data-live-url" not in _rl_cust,
          "RADIUS logins filters: today by default, username or MAC in any style, result, router, dates, one line per customer %r"
          % ([_cnt(h) for h in (_rl_all, _rl_ok, _rl_mac, _rl_nas, _rl_nas2, _rl_cust)],))
    _rl_last = _re2.search(r'data-last="(\d+)"', _rl_all).group(1)
    _rl_none = adm.get(_rlu + "&after=" + _rl_last)
    run("INSERT INTO radpostauth (username, pass, reply, authdate, nas_ip) VALUES ('cirl.live', '', 'Access-Accept', NOW(), '10.9.77.1')")
    _rl_new = adm.get(_rlu + "&after=" + _rl_last)
    _rl_csv = adm.get("/logs/export.csv?q=cirl&reason=mac").get_data(as_text=True)
    check(_rl_none.get_data(as_text=True).strip() == "" and _rl_none.headers["X-Last-Id"] == _rl_last
          and _cnt(_rl_new.get_data(as_text=True)) == 1 and "<html" not in _rl_new.get_data(as_text=True)
          and int(_rl_new.headers["X-Last-Id"]) > int(_rl_last)
          and _rl_csv.count("cirl") == 1 and "MAC mismatch" in _rl_csv and "ci-rl-nas" in _rl_csv,
          "RADIUS logins: live updates bring only the new matching logins; the CSV follows the filters")
    _rl_redir = adm.get("/logs?result=reject&q=x")
    _rl_noc, _rl_api = adm.get("/noc").get_data(as_text=True), adm.get("/api/noc").get_json()
    check(_rl_redir.status_code == 302 and "/logs/radius-logins?" in _rl_redir.headers["Location"] and "result=reject" in _rl_redir.headers["Location"]
          and _re2.search(r'href="/logs/radius-logins"[^>]*>[^<]*RADIUS logins', _rl_all) and "Login attempts" not in _rl_all
          and "noc-auth" not in _rl_noc and "noc-audit" in _rl_noc and "auth" not in _rl_api and "audit" in _rl_api
          and "addAuth" not in _njs and client(ids["reseller"]).get("/logs/radius-logins").status_code == 403,
          "RADIUS logins is its own entry under Logs (not on Logs & System Health); old login log links lead there; not for resellers")
    run("DELETE FROM radpostauth WHERE username LIKE 'cirl%%'")
    run("DELETE FROM subscribers WHERE username LIKE 'cirl%%'")
    run("DELETE FROM nas WHERE nasname = '10.9.77.1'")
    # ---- IP pool 90 % full: flagged on the pool page and in the dashboard's Needs attention
    run("INSERT INTO ip_pools (name, ranges) VALUES ('ci-pool-full', '10.66.1.1-10.66.1.10')")
    for _k in range(1, 10):
        run("INSERT INTO radacct (acctsessionid, acctuniqueid, username, nasipaddress, framedipaddress, acctstarttime, acctupdatetime) "
            "VALUES (%s, %s, %s, '10.9.66.9', %s, NOW(), NOW())", ("ci-pf%d" % _k, "ci-pf%d-u" % _k, "ci.pf%d" % _k, "10.66.1.%d" % _k))
    _pp = adm.get("/ip-pools").get_data(as_text=True)
    _pd = adm.get("/").get_data(as_text=True)
    check("Nearly full" in _pp and "ci-pool-full" in _pp and "90% full or more" in _pp,
          "an IP pool 90% full or more is flagged on IP Pools")
    check('class="dash-v"' in _pd and "Needs attention" not in _pd and "Bandwidth usage" not in _pd and "Revenue &amp; collection" not in _pd
          and 'data-kind="donut"' not in _pd and "Customers by plan" in _pd and "Reports &amp; Statistics" in _pd,
          "dashboard: the violet layout, with no Needs attention, bandwidth, revenue or ring charts")
    # Settings > Theme Settings (owner's request, 2026-12-24) in place of the colour buttons at the bottom of the dashboard
    import themelib as _th
    _tsave = lambda **k: adm.post("/settings/theme", data=dict(_th.DEFAULTS, _csrf="ci", **k))
    _anon = flask_app.test_client()
    _tpage = adm.get("/settings/theme").get_data(as_text=True)
    _tlogin0 = _anon.get("/login").get_data(as_text=True)
    check('data-color="violet"' in _pd and "data-color-set" not in _pd and 'href="/settings/theme"' in _tpage and 'type="color"' in _tpage
          and 'name="theme_accent" value="#6D28D9"' in _tpage and 'data-color="violet"' in _tlogin0
          and st.get("/settings/theme").status_code in (302, 403) and st.get("/settings/theme/preview").status_code in (302, 403)
          and st.post("/settings/theme", data={"_csrf": "ci", "theme_accent": "#000000"}).status_code in (302, 403),
          "Theme Settings: a page of Settings for the administrator only; violet is the default; no colour buttons on the dashboard")
    _tprev = adm.get("/settings/theme/preview?theme_accent=%2300AEEF").get_json()
    _tsave(theme_accent="00aeef", theme_side="custom", theme_side_hex="#123", theme_back="plain", theme_font="inter", theme_corners="round", theme_mode="dark",
           theme_font_size="large", theme_density="compact", theme_sidebar="collapsed")
    _tset = {k: one("SELECT svalue FROM settings WHERE skey = %s", (k,))["svalue"] for k in _th.DEFAULTS}
    _tpages = [adm.get("/").get_data(as_text=True), _anon.get("/login").get_data(as_text=True), adm.get("/settings/theme").get_data(as_text=True)]
    _tsave(theme_accent="red;}</style>")
    _tsave(theme_font="Comic Sans")
    _tsave(theme_font_size="huge", theme_density="tight", theme_sidebar="gone")
    _tkept = (one("SELECT svalue FROM settings WHERE skey = 'theme_accent'")["svalue"], one("SELECT svalue FROM settings WHERE skey = 'theme_font'")["svalue"],
              one("SELECT svalue FROM settings WHERE skey = 'theme_font_size'")["svalue"], one("SELECT svalue FROM settings WHERE skey = 'theme_density'")["svalue"],
              one("SELECT svalue FROM settings WHERE skey = 'theme_sidebar'")["svalue"])
    run("UPDATE settings SET svalue = 'x</style>' WHERE skey IN ('theme_accent', 'theme_font', 'theme_mode')")
    _tbad = _anon.get("/login").get_data(as_text=True)
    adm.post("/settings/theme", data={"_csrf": "ci", "reset": "1"})
    _treset = adm.get("/").get_data(as_text=True)
    check(_tprev["name"] == "custom" and "background: #00AEEF" in _tprev["css"]
          and _tset == {"theme_accent": "#00AEEF", "theme_side": "custom", "theme_side_hex": "#112233", "theme_back": "plain", "theme_font": "inter",
                        "theme_corners": "round", "theme_mode": "dark", "theme_font_size": "large",
                        "theme_density": "compact", "theme_sidebar": "collapsed"}
          and all('data-color="custom"' in p and "background: #00AEEF" in p and "--side-bg: #112233" in p and '--font-name: "Inter"' in p
                  and 'm="dark"' in p for p in _tpages)
          and "--text-base: 15px" in _tpages[0] and "--fs-d: 1px" in _tpages[0]
          and ".tbl.subs:not(.compact) td, .avp-pk .tbl td, .usr-tbl .tbl td { padding-top: 6px" in _tpages[0]
          and '"collapsed"==="collapsed"' in _tpages[0] and '"expanded"==="collapsed"' in _treset and 'name="theme_font_size" value="large" checked' in _tpages[2]
          and 'name="theme_density" value="compact" checked' in _tpages[2]
          and _tkept == ("#00AEEF", "inter", "large", "compact", "collapsed") and "x</style>" not in _tbad and 'data-color="violet"' in _tbad and 'data-color="violet"' in _treset
          and "--fs-d" not in _treset and "--text-base: 15px" not in _treset and "padding-top: 6px" not in _treset,
          "Theme Settings: a hex colour, side menu, background, font, corners, mode, font size, table density and sidebar reach the panel and the sign-in page; a wrong value is "
          "not saved and never printed; Back to default " + repr((_tset, _tkept)))
    _tcolours = ["#%02X%02X%02X" % (r, g_, b) for r in (0, 90, 180, 255) for g_ in (0, 90, 180, 255) for b in (0, 90, 180, 255)]
    _tlow = [h for h in _tcolours for _l, _d in [_th._colour(h)] if min(_th.contrast(_l["accent"], "#FFFFFF"), _th.contrast(_l["text"], _l["bg"]),
             _th.contrast(_d["accent"], _d["surface"]), _th.contrast(_d["on-accent"], _d["accent"]), _th.contrast(_th.ink_on(h), h)) < 4.5]
    check(not _tlow, "Theme Settings: text, links and buttons stay readable (4.5:1) with any colour, light and dark " + repr(_tlow))
    run("DELETE FROM radacct WHERE acctuniqueid LIKE 'ci-pf%%-u'")
    run("DELETE FROM ip_pools WHERE name = 'ci-pool-full'")
    # ---- Bulk jobs: a bulk action is logged with what worked and the sessions it could not disconnect (queue again)
    run("INSERT INTO subscribers (username, full_name, status, expiry_date, created_by, plan_id) "
        "VALUES ('ci.bulk.job', 'Bulk job', 'active', CURDATE() + INTERVAL 5 DAY, 'admin', %s)", (_rp,))
    _bj = one("SELECT id FROM subscribers WHERE username = 'ci.bulk.job'")["id"]
    run("INSERT INTO radacct (acctsessionid, acctuniqueid, username, nasipaddress, framedipaddress, acctstarttime, acctupdatetime) "
        "VALUES ('ci-bj', 'ci-bj-u', 'ci.bulk.job', '10.9.88.7', '10.0.88.9', NOW() - INTERVAL 1 HOUR, NOW())")
    adm.post("/subscribers/bulk", data={"_csrf": "ci", "action": "suspend", "kick": "1", "ids": str(_bj)})
    _job = one("SELECT * FROM bulk_jobs ORDER BY id DESC LIMIT 1")
    _jp = adm.get("/bulk-jobs").get_data(as_text=True)
    run("DELETE FROM coa_queue WHERE username = 'ci.bulk.job'")
    adm.post("/bulk-jobs/%d/retry" % _job["id"], data={"_csrf": "ci"})
    _jq = one("SELECT COUNT(*) AS c FROM coa_queue WHERE username = 'ci.bulk.job' AND reason = 'retry bulk job'")["c"]
    _nav = adm.get("/").get_data(as_text=True)
    check(_job["action"] == "suspend" and _job["total"] == 1 and _job["ok"] == 1 and "ci.bulk.job" in (_job["kick_failed"] or "")
          and "Bulk jobs" in _jp and "ci.bulk.job" in _jp and "Queue again" in _jp and _jq == 1 and 'href="/bulk-jobs"' in _nav,
          "Bulk jobs: each bulk action is logged (who, how many, done, sessions not disconnected) and those can be queued again")
    run("DELETE FROM coa_queue WHERE username = 'ci.bulk.job'")
    run("DELETE FROM radacct WHERE acctuniqueid = 'ci-bj-u'")
    with flask_app.app_context():
        _rc2 = db.connect()
        try:
            with _rc2.cursor() as _c:
                radius.remove_subscriber(_c, "ci.bulk.job")
            _rc2.commit()
        finally:
            _rc2.close()
    run("DELETE FROM subscribers WHERE id = %s", (_bj,))
    # ---- Maintenance job card (administrators' dashboard): last run and the steps that failed in it
    _mtr.RUN["failed"] = []
    _cm = db.connect()
    try:
        with _cm.cursor() as _cur:
            _mtr.RUN["id"] = _mtr.run_start(_cm, _cur)
    finally:
        _cm.close()
    _mtr.step_failed("OLT polling", Exception("ci broken olt"))
    _mtr.run_end(_mtr.RUN["id"])
    _mrow = one("SELECT * FROM maintenance_runs WHERE id = %s", (_mtr.RUN["id"],))
    _md = adm.get("/").get_data(as_text=True)
    _msrc2 = _insp.getsource(_mtr.main)
    _asrc2 = open(os.path.join(ROOT, "panel", "app.py"), encoding="utf-8").read()
    check(_mrow["finished_at"] is not None and "ci broken olt" in (_mrow["failed"] or "") and "Maintenance job" in _md
          and "Some steps failed" in _md and "ci broken olt" in _md and 'step_failed("Stale-session close", exc)' in _msrc2
          and 'maint=maint_health() if g.me["role"] == "admin" else None' in _asrc2,
          "Maintenance job card (admins only): when the job last ran, and the steps that failed with their errors")
    run("DELETE FROM maintenance_runs WHERE id = %s", (_mtr.RUN["id"],))
    _mtr.RUN.update(id=None, failed=[])

    # ---- deep-search fixes: maintenance never locks radacct while it records usage (FreeRADIUS keeps writing)
    run("INSERT INTO radacct (acctsessionid, acctuniqueid, username, nasipaddress, framedipaddress, acctstarttime, acctupdatetime) "
        "VALUES ('ci-lk', 'ci-lk-u', 'ci.lock', '10.9.44.1', '10.0.44.2', NOW() - INTERVAL 2 DAY, NOW())")
    _keep_im = _mtr._insert_many
    _probe = {}

    def _im(cur, sql, rows, chunk=1000):        # while maintenance is mid-transaction: can FreeRADIUS still write?
        if "ok" not in _probe:
            _pc = db.connect()
            try:
                with _pc.cursor() as _c:
                    _c.execute("SET SESSION innodb_lock_wait_timeout = 2")
                    try:
                        _c.execute("UPDATE radacct SET acctupdatetime = NOW() WHERE acctuniqueid = 'ci-lk-u'")
                        _c.execute("INSERT INTO radacct (acctsessionid, acctuniqueid, username, nasipaddress, acctstarttime) "
                                   "VALUES ('ci-lk2', 'ci-lk2-u', 'ci.lock2', '10.9.44.1', NOW())")
                        _probe["ok"] = True
                    except Exception as _e:
                        _probe["ok"] = str(_e)
                _pc.commit()
            finally:
                _pc.close()
        return _keep_im(cur, sql, rows, chunk)
    _mtr._insert_many = _im
    _cl = db.connect()
    try:
        with _cl.cursor() as _cur:
            _cur.execute("SELECT * FROM plans")
            _mtr.record_usage(_cl, _cur, {p["id"]: p for p in _cur.fetchall()})
    finally:
        _mtr._insert_many = _keep_im
        _cl.close()
    _usrc = _insp.getsource(_mtr.record_usage) + _insp.getsource(_mtr._usage_day)
    check(_probe.get("ok") is True and "INSERT IGNORE INTO quota_marks (radacctid, mark_date, octets, in_oct, out_oct) SELECT" not in _usrc
          and "INSERT INTO usage_daily (username, day, in_oct, out_oct) SELECT" not in _usrc,
          "recording usage reads radacct without locks: FreeRADIUS interim updates and new sessions are never held up")
    _lkid = one("SELECT radacctid FROM radacct WHERE acctuniqueid = 'ci-lk-u'")["radacctid"]
    run("DELETE FROM quota_marks WHERE radacctid = %s", (_lkid,))
    run("DELETE FROM radacct WHERE acctuniqueid IN ('ci-lk-u', 'ci-lk2-u')")
    run("DELETE FROM usage_daily WHERE username IN ('ci.lock', 'ci.lock2')")
    # ---- Revert Last Invoice twice (another tab / a replayed request): the second refunds nothing
    run("INSERT INTO subscribers (username, full_name, status, expiry_date, created_by, plan_id, balance) "
        "VALUES ('ci.revert2', 'Revert twice', 'active', CURDATE() + INTERVAL 2 DAY, 'admin', %s, 300)", (_rp,))
    _rv = one("SELECT * FROM subscribers WHERE username = 'ci.revert2'")
    with flask_app.test_request_context():
        import flask as _fl
        import mod_subs as _ms3
        import mod_extras as _mx
        _fl.g.me = {"id": 0, "username": "admin", "role": "admin"}
        _ms3.do_renew(_rv, 30, 500.0, "cash", "CI revert twice", notify=False)
        core_commit = __import__("core").commit
        core_commit()
        import voidlib as _vl
        _p_stale = _mx.revertable(_rv["id"])
        _vl.void_payment(_p_stale["id"], "CI revert twice")
        core_commit()
        try:
            _vl.void_payment(_p_stale["id"], "CI revert twice again")     # the same stale page again
            _second = "ran"
        except _vl.VoidRefused as _e:
            _second = str(_e)
            __import__("core").get_db().rollback()
    _rv_after = one("SELECT expiry_date, balance FROM subscribers WHERE id = %s", (_rv["id"],))
    check(_p_stale and not _p_stale["why"] and "already void" in _second and float(_rv_after["balance"]) == 300
          and _rv_after["expiry_date"] == _rv["expiry_date"],
          "Revert Last Invoice: a second revert of the same renewal is refused (nothing refunded or changed twice; the payment is marked void, not deleted)")
    run("DELETE FROM payments WHERE subscriber_id = %s", (_rv["id"],))
    with flask_app.app_context():
        _rc3 = db.connect()
        try:
            with _rc3.cursor() as _c:
                radius.remove_subscriber(_c, "ci.revert2")
                _c.execute("DELETE FROM coa_queue WHERE username = 'ci.revert2'")
            _rc3.commit()
        finally:
            _rc3.close()
    # ---- a fee marked paid twice from a stale page records one payment; a collection voided twice is undone once
    run("INSERT INTO sub_charges (subscriber_id, name, amount, paid) VALUES (%s, 'CI fee twice', 50, 0)", (_rv["id"],))
    _fee = one("SELECT * FROM sub_charges WHERE name = 'CI fee twice'")
    import mod_subs as _ms4
    _keep_ch = _ms4._charge
    _ms4._charge = lambda cid: dict(_keep_ch(cid), paid=0)      # both requests read the fee while it was unpaid
    try:
        adm.post("/subscribers/charges/%d/paid" % _fee["id"], data={"_csrf": "ci"})
        adm.post("/subscribers/charges/%d/paid" % _fee["id"], data={"_csrf": "ci"})
    finally:
        _ms4._charge = _keep_ch
    _fee_pays = one("SELECT COUNT(*) AS c FROM payments WHERE subscriber_id = %s AND note = 'Extra fee: CI fee twice'", (_rv["id"],))["c"]
    _adm_id = one("SELECT id FROM panel_admins WHERE username = 'admin'")["id"]
    run("INSERT INTO collections (receipt_no, subscriber_id, username, collector_id, amount) VALUES ('CI-VOID-2', %s, 'ci.revert2', %s, 10)",
        (_rv["id"], _adm_id))
    _col = one("SELECT * FROM collections WHERE receipt_no = 'CI-VOID-2'")
    for _k in range(2):         # the same void sent twice (another tab, a replayed request): done once, recorded once
        adm.post("/collections/%d/void" % _col["id"], data={"_csrf": "ci", "reason": "CI double void"})
    _col_after = one("SELECT status FROM collections WHERE id = %s", (_col["id"],))
    _col_voids = one("SELECT COUNT(*) AS c FROM payment_voids WHERE source_table = 'collections' AND source_id = %s", (_col["id"],))["c"]
    check(_fee_pays == 1 and _col_voids == 1 and _col_after["status"] == "void",
          "a fee marked paid twice records one payment; a collection voided twice is undone and recorded only once")
    run("DELETE FROM collections WHERE id = %s", (_col["id"],))
    run("DELETE FROM payments WHERE subscriber_id = %s", (_rv["id"],))
    run("DELETE FROM sub_charges WHERE subscriber_id = %s", (_rv["id"],))
    run("DELETE FROM sub_ledger WHERE subscriber_id = %s", (_rv["id"],))
    run("DELETE FROM subscribers WHERE id = %s", (_rv["id"],))

    # ---- archiving old accounting and closing stale sessions never lock the live sessions FreeRADIUS is updating
    class _ProbeCur:
        """Wraps the maintenance cursor: right after `after` runs (its transaction still open) another connection tries
        an interim update on the live session, as FreeRADIUS would."""
        def __init__(self, cur, after, uid):
            self._c, self._after, self._uid, self.probe = cur, after, uid, None

        def __getattr__(self, name):
            return getattr(self._c, name)

        def execute(self, sql, args=None):
            r = self._c.execute(sql, args)
            if self.probe is None and sql.startswith(self._after):
                _pc = db.connect()
                try:
                    with _pc.cursor() as _c:
                        _c.execute("SET SESSION innodb_lock_wait_timeout = 2")
                        try:
                            _c.execute("UPDATE radacct SET acctupdatetime = NOW() WHERE acctuniqueid = %s", (self._uid,))
                            self.probe = True
                        except Exception as _e:
                            self.probe = str(_e)
                    _pc.commit()
                finally:
                    _pc.close()
            return r

    # a live session with a LOWER id than the old closed row that gets archived
    run("INSERT INTO radacct (acctsessionid, acctuniqueid, username, nasipaddress, acctstarttime, acctupdatetime) "
        "VALUES ('ci-arl', 'ci-arl-u', 'ci.arlive', '10.9.45.1', NOW() - INTERVAL 2 DAY, NOW())")
    run("INSERT INTO radacct (acctsessionid, acctuniqueid, username, nasipaddress, acctstarttime, acctupdatetime, acctstoptime) "
        "VALUES ('ci-aro', 'ci-aro-u', 'ci.arold', '10.9.45.1', NOW() - INTERVAL 15 MONTH, NOW() - INTERVAL 14 MONTH, "
        "NOW() - INTERVAL 14 MONTH)")
    _ac = db.connect()
    try:
        with _ac.cursor() as _cur:
            _apc = _ProbeCur(_cur, "DELETE FROM radacct", "ci-arl-u")
            _amoved = _mtr.archive_accounting(_ac, _apc, 12)
    finally:
        _ac.close()
    _a_left = one("SELECT COUNT(*) AS c FROM radacct WHERE acctuniqueid = 'ci-aro-u'")["c"]
    _a_arch = one("SELECT COUNT(*) AS c FROM radacct_archive WHERE acctuniqueid = 'ci-aro-u'")["c"]
    _a_live = one("SELECT acctstoptime IS NULL AS open FROM radacct WHERE acctuniqueid = 'ci-arl-u'")
    check(_apc.probe is True and _amoved >= 1 and _a_left == 0 and _a_arch == 1 and _a_live == {"open": 1}
          and "radacctid <= %s" not in _insp.getsource(_mtr.archive_accounting),
          "archiving old accounting moves the old rows by id only: a live session with a lower id keeps getting "
          "interim updates while a batch runs " + repr((_apc.probe, _amoved, _a_left, _a_arch, _a_live)))
    run("DELETE FROM radacct_archive WHERE acctuniqueid = 'ci-aro-u'")
    run("DELETE FROM radacct WHERE acctuniqueid IN ('ci-arl-u', 'ci-aro-u')")

    # a stale session (silent 3 hours) and a live one (updated now): only the stale one closes, the live one is not locked
    run("INSERT INTO radacct (acctsessionid, acctuniqueid, username, nasipaddress, acctstarttime, acctupdatetime) VALUES "
        "('ci-stl', 'ci-stl-u', 'ci.stlive', '10.9.46.1', NOW() - INTERVAL 5 HOUR, NOW()), "
        "('ci-sto', 'ci-sto-u', 'ci.stold', '10.9.46.1', NOW() - INTERVAL 5 HOUR, NOW() - INTERVAL 3 HOUR)")
    _sc = db.connect()
    try:
        with _sc.cursor() as _cur:
            _spc = _ProbeCur(_cur, "UPDATE radacct SET acctstoptime", "ci-stl-u")
            _sclosed = _mtr.close_stale(_sc, _spc, 60)
    finally:
        _sc.close()
    _s_old = one("SELECT acctstoptime IS NULL AS open, acctterminatecause AS why FROM radacct WHERE acctuniqueid = 'ci-sto-u'")
    _s_live = one("SELECT acctstoptime IS NULL AS open FROM radacct WHERE acctuniqueid = 'ci-stl-u'")
    _msrc3 = open(os.path.join(ROOT, "panel", "maintenance.py"), encoding="utf-8").read()
    check(_spc.probe is True and _sclosed >= 1 and _s_old == {"open": 0, "why": "Stale-Session"} and _s_live == {"open": 1}
          and "closed = close_stale(conn, cur, stale)" in _msrc3,
          "closing stale sessions finds them with a plain read and closes them by id: the live sessions are never "
          "locked, and a live session stays open " + repr((_spc.probe, _sclosed, _s_old, _s_live)))
    run("DELETE FROM radacct WHERE acctuniqueid IN ('ci-stl-u', 'ci-sto-u')")

    # ---- Users > profile > Packages: the user's own price and how many customers are on each package (own, and with
    #      the sub-resellers below them); customers on a package no longer assigned are listed once so totals add up
    _pkp = run_q("SELECT id, label FROM plans ORDER BY id LIMIT 3")
    _pkh = run_q("SELECT password_hash FROM panel_admins WHERE id = %s", (ids["reseller"],))[0]["password_hash"]
    run("INSERT INTO panel_admins (username, full_name, password_hash, role, balance, parent_id, created_by) "
        "VALUES ('ci.pkr', 'Pk Reseller', %s, 'reseller', 0, %s, 'admin')", (_pkh, ids["admin"]))
    _pkr = one("SELECT id FROM panel_admins WHERE username = 'ci.pkr'")["id"]
    run("INSERT INTO panel_admins (username, full_name, password_hash, role, balance, parent_id, created_by) "
        "VALUES ('ci.pks', 'Pk Sub', %s, 'subreseller', 0, %s, 'ci.pkr')", (_pkh, _pkr))
    run("INSERT INTO user_plans (user_id, plan_id, price) VALUES (%s, %s, 199), (%s, %s, NULL)",
        (_pkr, _pkp[0]["id"], _pkr, _pkp[1]["id"]))
    run("INSERT INTO subscribers (username, full_name, status, expiry_date, created_by, plan_id) VALUES "
        "('ci.pk1', 'Pk One', 'active', CURDATE() + INTERVAL 5 DAY, 'ci.pkr', %s), "
        "('ci.pk2', 'Pk Two', 'active', CURDATE() + INTERVAL 5 DAY, 'ci.pks', %s), "
        "('ci.pk3', 'Pk Three', 'active', CURDATE() + INTERVAL 5 DAY, 'ci.pks', %s)",
        (_pkp[0]["id"], _pkp[0]["id"], _pkp[2]["id"]))
    _pkhtml = adm.get("/admins/%d" % _pkr).get_data(as_text=True)
    _pkpane = _pkhtml.split('id="tab-packages"', 1)[1].split('id="tab-ledgers"', 1)[0]
    _pkrow = [r for r in _pkpane.split("<tr") if ">%s<" % _pkp[0]["label"] in r]
    check(len(_pkrow) == 1 and "199.00" in _pkrow[0] and ("plan=%d" % _pkp[0]["id"]) in _pkrow[0] and "seller=ci.pkr" in _pkrow[0]
          and '>1</a>' in _pkrow[0] and '"pk-count">2<' in _pkrow[0]
          and "Their price" in _pkpane and "With users below" in _pkpane and "Other packages" in _pkpane
          and '<th class="num">1</th><th class="num">3</th>' in _pkpane and 'class="avp-sum"' in _pkpane
          and 'class="panel sv-head sub-sv usr-sv"' in _pkhtml and _pkhtml.count('class="sv-pane sub-sv usr-sv"') == 5
          and 'class="usr-meta"' in _pkhtml and "@ci.pkr" in _pkhtml and 'style="color:var(--fiber)"' not in _pkhtml,
          "Users > profile > Packages: the reseller's own price, own customers per package (a link to them) and with the "
          "users below them; customers on other packages counted so the totals add up; the whole profile page wears the "
          "modern profile look (header, actions, tabs, every pane)")
    run("DELETE FROM subscribers WHERE username IN ('ci.pk1', 'ci.pk2', 'ci.pk3')")
    run("DELETE FROM user_plans WHERE user_id = %s", (_pkr,))
    run("DELETE FROM panel_admins WHERE username IN ('ci.pks', 'ci.pkr')")

    # ---- Users > Roles: every role but Administrator has one Actions menu (Edit, Copy, Delete); a built-in role cannot be
    #      deleted (greyed), a reseller tier cannot be copied, a custom role can be renamed and deleted; Copy fills Add Role
    adm.post("/roles/add", data={"_csrf": "ci", "name": "CI Menu Role", "start": "support"})
    _crk = one("SELECT role_key FROM custom_roles WHERE name = 'CI Menu Role'")["role_key"]
    _rlh = adm.get("/roles").get_data(as_text=True)
    _rrows = {}
    for _tr in _rlh.split("<tbody>", 1)[1].split("</tbody>", 1)[0].split("<tr>")[1:]:
        _rrows[_tr.split("<strong>", 1)[1].split("</strong>", 1)[0]] = _tr
    _sup, _resl, _cus, _adm_r = _rrows.get("Support", ""), _rrows.get("Reseller", ""), _rrows.get("CI Menu Role", ""), _rrows.get("Administrator", "")
    check('class="dd role-dd"' in _sup and 'disabled title="A built-in role cannot be deleted"' in _sup
          and '&#34;start&#34;: &#34;support&#34;' in _sup.replace('"start": "support"', '&#34;start&#34;: &#34;support&#34;')
          and 'disabled title="Reseller tiers cannot be copied' in _resl
          and 'data-open="rename-dlg"' in _cus and ("/roles/%s/delete" % _crk) in _cus and "disabled" not in _cus
          and "role-dd" not in _adm_r and "Built in</span>" not in _rlh.split("<tbody>", 1)[1],
          "Roles: one Actions menu per role (Edit, Copy, Delete); built-in roles cannot be deleted, reseller tiers cannot "
          "be copied, a custom role is renamed and deleted from the menu")
    adm.post("/roles/%s/delete" % _crk, data={"_csrf": "ci"})
    check(not one("SELECT 1 AS x FROM custom_roles WHERE role_key = %s", (_crk,)), "Roles: Delete in the menu removes a custom role")

    # ---- Settings > Software: usage update is 0 (the router's own) or 60+ seconds; a save writes what changed to the
    #      audit log (a secret only as "changed"); the help texts say what the code does
    _sw0 = {r["skey"]: r["svalue"] for r in run_q("SELECT skey, svalue FROM settings WHERE skey IN ('interim_interval', "
                                                    "'gmap_key', 'stale_minutes', 'coa_port')")}
    _swc = adm.get("/settings/software").get_data(as_text=True)

    def _swform(**kw):
        import re as _re
        f = {"_csrf": "ci"}
        for _n, _v in _re.findall(r'<input id="[^"]*" name="([a-z_]+)"[^>]*value="([^"]*)"', _swc):
            f[_n] = _v
        for _n in _re.findall(r'<input type="checkbox" name="([a-z_]+)" checked', _swc):
            f[_n] = "1"
        _sel = _re.search(r'name="online_refresh">.*?<option value="(\d+)" selected', _swc)
        f["online_refresh"] = _sel.group(1) if _sel else "30"
        _mac = _re.search(r'name="mac_lock_mode" value="([a-z]+)" checked', _swc)
        f["mac_lock_mode"] = _mac.group(1) if _mac else "off"
        f.update(kw)
        return f
    _old_int = _swform()["interim_interval"]
    _r30 = adm.post("/settings/software", data=_swform(interim_interval="30"), follow_redirects=True).get_data(as_text=True)
    _after30 = one("SELECT svalue FROM settings WHERE skey = 'interim_interval'")
    _new_int = "660" if _old_int != "660" else "720"
    adm.post("/settings/software", data=_swform(interim_interval=_new_int, gmap_key="CiMapKey123"))
    _swa = one("SELECT detail FROM audit_log WHERE action = 'settings_saved' AND target = 'software' ORDER BY id DESC LIMIT 1")
    adm.post("/settings/software", data=_swform(interim_interval="0"))
    _zero = one("SELECT svalue FROM settings WHERE skey = 'interim_interval'")["svalue"]
    adm.post("/settings/software", data=_swform(interim_interval=_old_int))
    for _k, _v in _sw0.items():
        run("UPDATE settings SET svalue = %s WHERE skey = %s", (_v, _k))
    _swt = open(os.path.join(ROOT, "panel", "templates", "settings_software.html"), encoding="utf-8").read()
    check("60 seconds or more. Nothing was saved." in _r30 and (_after30 or {}).get("svalue", _old_int) == _old_int
          and ("interim_interval %s -> %s" % (_old_int, _new_int)) in (_swa or {}).get("detail", "")
          and "gmap_key changed" in _swa["detail"] and "CiMapKey123" not in _swa["detail"] and _zero == "0"
          and "I will build" not in _swt and "3× the update interval" not in _swt and "or 0 to keep each router's own" in _swt,
          "Settings > Software: usage update below 60 seconds is refused (0 = the router's own is kept); a save logs what "
          "changed, a secret only as changed; help texts match the code " + repr((_after30, _swa, _zero)))

    # ---- Subscribers page exports: the Packages heading hides with its column, Excel keeps text (leading zeros) and
    #      never runs a formula, no sort arrow in the headings, Copy says when it failed, Actions are not printed
    _sp = adm.get("/subscribers?per=25").get_data(as_text=True)
    _js = open(os.path.join(ROOT, "panel", "static", "js", "app.js"), encoding="utf-8").read()
    _home = adm.get("/").get_data(as_text=True)
    check("data-global-search" not in _home and "topbar-search" not in _home and "Search username, phone, IP" not in _home
          and "data-global-search" not in _js and 'id="subq"' in _sp,
          "the top-bar search box is gone (the owner's call, Dec 2026); the subscriber list keeps its own search")
    # ---- Home > This server: live tiles + 5-minute chart for administrators; /api/server reads /proc, never the database
    _sv = adm.get("/api/server")
    _svj = _sv.get_json() or {}
    _sv_staff = client(ids["staff"]).get("/api/server").status_code
    _sv_res = client(ids["reseller"]).get("/api/server").status_code
    _home_staff = client(ids["staff"]).get("/").get_data(as_text=True)
    # the /proc reading itself, with sample files (CI may run where /proc does not exist)
    import io as _io_sv, builtins as _bi_sv
    _app_mod = sys.modules[flask_app.import_name]
    _fake_proc = {"/proc/stat": "cpu  100 0 50 800 50 0 0 0 0 0\ncpu0 1 2 3\n",
                  "/proc/meminfo": "MemTotal:        4000000 kB\nMemFree:          200000 kB\nMemAvailable:     500000 kB\n",
                  "/proc/uptime": "3600.5 100.0\n"}
    _app_mod.open = lambda p, *a, **k: _io_sv.StringIO(_fake_proc[p]) if p in _fake_proc else _bi_sv.open(p, *a, **k)
    try:
        _svf = adm.get("/api/server").get_json() or {}
    finally:
        del _app_mod.open
    check(_svf.get("cpu_total") == 1000 and _svf.get("cpu_idle") == 850 and _svf.get("mem_total") == 4000000 * 1024
          and _svf.get("mem_used") == 3500000 * 1024 and _svf.get("uptime") == 3600,
          "/api/server reads /proc/stat (total, idle + iowait), /proc/meminfo (used = total - available) and uptime " + repr(_svf))

    def _readable(path):                  # some CI sandboxes hide /proc/stat and /proc/meminfo: then the keys are left out
        try:
            with open(path) as _fh:
                return bool(_fh.readline())
        except OSError:
            return False
    check(_sv.status_code == 200
          and (isinstance(_svj.get("cpu_total"), int) and isinstance(_svj.get("cpu_idle"), int) if _readable("/proc/stat") else "cpu_total" not in _svj)
          and (_svj.get("mem_total", 0) > 0 if _readable("/proc/meminfo") else "mem_total" not in _svj)
          and len(_svj.get("load") or []) == 3 and _svj.get("disk_total", 0) > 0
          and _sv_staff == 403 and _sv_res == 403
          and 'data-srv-live="/api/server"' in _home and 'data-srv="cpu"' in _home and 'data-srv="disk"' in _home
          and 'data-srv="load"' in _home and "every 5 seconds · last 5 minutes" in _home
          and "data-srv-live" not in _home_staff
          and "p.t - last.t > GAP" in _js and "answers === 1 ? 1000 : EVERY" in _js and 'box.classList.contains("collapsed")' in _js
          and "document.hidden" in _js,
          "Home > This server: live CPU / memory / disk / load tiles and a 5-minute chart for administrators only, paused "
          "when hidden or collapsed, a gap (not a made-up line) for missed samples " + repr((_sv.status_code, _sv_staff, _sv_res, sorted(_svj), [k for k in ('data-srv-live="/api/server"', 'data-srv="cpu"',
            'data-srv="disk"', 'data-srv="load"', "every 5 seconds · last 5 minutes") if k not in _home],
            "data-srv-live" in _home_staff, [k for k in ("p.t - last.t > GAP", "answers === 1 ? 1000 : EVERY") if k not in _js])))
    _css = open(os.path.join(ROOT, "panel", "static", "css", "app.css"), encoding="utf-8").read()
    check(re.search(r'<th class=""? data-c="plan"><a[^>]*>Packages', _sp) is not None and '<th class="act-h">Actions</th>' in _sp
          and 'title="Opens Print: choose Save as PDF there"' in _sp
          and _js.count("tableExport(b, b.dataset.") == 2 and "mso-number-format" in _js and "function xSafe" in _js
          and "esc(xSafe(v))" in _js and "xSafe(v).replace" in _js and "Not copied" in _js and "\\u2191\\u2193" in _js
          and ".tbl.subs th.act-h" in _css and '|| h.dataset.c === "phone"' in _js and '<th data-c="phone">Phone</th>' in _sp
          and '<td class="sub-id nowrap"' in _sp and '<td class="muted mono" data-card="hide">' not in _sp
          and re.search(r"\.tbl\.subs td\.sub-id \{ font-family: var\(--font-ui\)", _css) is not None
          and _css.rfind(".sid { font-family: var(--font-ui)") > _css.rfind(".mono, code, kbd")
          and all(re.search(r'class="[^"]*\bmono\b(?![^"]*\bsid\b)[^"]*"[^>]*>\{\{ [^}]*\|subid', open(os.path.join(ROOT, "panel", "templates", _f), encoding="utf-8").read()) is None
                  for _f in os.listdir(os.path.join(ROOT, "panel", "templates")) if _f.endswith(".html"))
          and ".mono.sid { font-family: inherit" in open(os.path.join(ROOT, "panel", "templates", "expired_notice.html"), encoding="utf-8").read(),
          "Subscribers page exports: Packages heading hides with its column, Excel keeps leading zeros and defuses "
          "formulas, no sort arrows, Copy reports failure, Actions not printed")

    # ---- Pick on map: the customer form and profile carry the free OpenStreetMap picker (the saved pin shown), and the
    #      "lat, lng" it writes is what the location box saves
    _lm_sid = one("SELECT id FROM subscribers WHERE username = 'uttara.shop'")["id"]
    _lm_old = one("SELECT lat, lng FROM subscribers WHERE id = %s", (_lm_sid,))
    adm.post("/subscribers/%d/location" % _lm_sid, data={"_csrf": "ci", "where": "23.780573, 90.279239"})
    _lm_row = one("SELECT lat, lng FROM subscribers WHERE id = %s", (_lm_sid,))
    _lm_view = adm.get("/subscribers/%d" % _lm_sid).get_data(as_text=True)
    _lm_new = adm.get("/subscribers/new").get_data(as_text=True)
    _lm_edit = adm.get("/subscribers/%d/edit" % _lm_sid).get_data(as_text=True)
    _lm_js = flask_app.test_client().get("/static/js/loc-picker.js")
    run("UPDATE subscribers SET lat = %s, lng = %s WHERE id = %s", (_lm_old["lat"], _lm_old["lng"], _lm_sid))
    check(all("data-loc-picker" in h and "data-loc-map" in h and "js/loc-picker.js" in h and "openstreetmap.org/copyright" in h
              for h in (_lm_view, _lm_new, _lm_edit))
          and 'data-pin="[23.780573, 90.279239]"' in _lm_view and "23.780573, 90.279239" in _lm_edit
          and abs(float(_lm_row["lat"]) - 23.780573) < 1e-6 and abs(float(_lm_row["lng"]) - 90.279239) < 1e-6
          and _lm_js.status_code == 200 and b"tile.openstreetmap.org" in _lm_js.data,
          "Pick on map: the customer form and profile carry the free OpenStreetMap picker with the saved pin, and the "
          "position it writes is saved " + repr((_lm_row, _lm_js.status_code)))
    _lm_js.close()

    # ---- Settings tidy: General saves with only the fields something uses (slogan / address / zip may stay empty, the
    #      unused meta fields are gone); Log Engine and the bKash webhook fields say they are not built
    _gs0 = run_q("SELECT skey, svalue FROM settings WHERE skey IN ('isp_name', 'support_phone', 'support_email', 'timezone', "
                 "'currency', 'company_slogan', 'address', 'city', 'country', 'zip_code', 'copyright_text', 'show_credit', "
                 "'meta_description')")
    run("REPLACE INTO settings (skey, svalue) VALUES ('meta_description', 'KEEP-ME')")
    _gr = adm.post("/settings", data={"_csrf": "ci", "isp_name": "CI Tidy Net", "support_phone": "01711000000",
                                      "support_email": "help@example.com", "timezone": "Asia/Dhaka", "currency": "BDT",
                                      "copyright_text": "CI copyright"})
    _gname = one("SELECT svalue FROM settings WHERE skey = 'isp_name'")["svalue"]
    _gmeta = one("SELECT svalue FROM settings WHERE skey = 'meta_description'")["svalue"]
    _gmiss = adm.post("/settings", data={"_csrf": "ci", "isp_name": "", "support_phone": "1", "support_email": "a@b.co",
                                         "timezone": "Asia/Dhaka", "currency": "BDT"})
    _gname2 = one("SELECT svalue FROM settings WHERE skey = 'isp_name'")["svalue"]
    _gpg = adm.get("/settings").get_data(as_text=True)
    _lpg = adm.get("/settings/log-engine").get_data(as_text=True)
    _bpg = adm.get("/settings/gateway/bkash").get_data(as_text=True)
    run("DELETE FROM settings WHERE skey IN ('isp_name', 'support_phone', 'support_email', 'timezone', 'currency', "
        "'company_slogan', 'address', 'city', 'country', 'zip_code', 'copyright_text', 'show_credit', 'meta_description')")
    for _r in _gs0:
        run("INSERT INTO settings (skey, svalue) VALUES (%s, %s)", (_r["skey"], _r["svalue"]))
    check(_gr.status_code == 302 and _gname == "CI Tidy Net" and _gmeta == "KEEP-ME" and _gname2 == "CI Tidy Net"
          and 'name="meta_description"' not in _gpg and 'id="g-zip" name="zip_code" value="" maxlength="16">' in _gpg
          and "not built yet" in _lpg and 'name="nat_on"' in _lpg
          and _bpg.count("(not used yet)") == 3 and "Webhook payments are matched" not in _bpg,
          "Settings tidy: General saves without the record-only fields (a blank company name is still refused), the "
          "meta fields are gone, and Log Engine / bKash webhook fields say they are not built "
          + repr((_gr.status_code, _gname, _gmeta, _gname2, _bpg.count("(not used yet)"))))

    # ---- dashboard: Expired online / Disabled online open their lists, and each card's number is that list's count
    _eo = one("SELECT id, username, expiry_date, status, grace_until FROM subscribers WHERE status = 'active' ORDER BY id LIMIT 1")
    run("UPDATE subscribers SET expiry_date = CURDATE() - INTERVAL 2 DAY, grace_until = NULL WHERE id = %s", (_eo["id"],))
    run("INSERT INTO radacct (acctsessionid, acctuniqueid, username, nasipaddress, framedipaddress, acctstarttime, acctupdatetime) "
        "VALUES ('ci-eo', 'ci-eo-u', %s, '10.9.9.7', '10.0.0.77', NOW() - INTERVAL 1 HOUR, NOW())", (_eo["username"],))
    import dash as _dash
    _dash._cache.clear()
    _home = adm.get("/?tab=subscriber").get_data(as_text=True)
    _res = {}
    for _st in ("expired_online", "profile_disabled_online"):
        _list = adm.get("/subscribers?status=%s&per=100" % _st).get_data(as_text=True)
        _lnk = 'class="stat amber" href="/subscribers?status=%s"' % _st
        _card = _home.split(_lnk, 1)[1].split("</a>", 1)[0] if _lnk in _home else ""
        _num = re.search(r'class="st-v">([\d,]+)<', _card)
        _cnt = re.search(r"of ([\d,]+) records", _list)
        _res[_st] = (_num.group(1) if _num else None, _cnt.group(1) if _cnt else "0")
    run("DELETE FROM radacct WHERE acctsessionid = 'ci-eo'")
    run("UPDATE subscribers SET expiry_date = %s, grace_until = %s WHERE id = %s", (_eo["expiry_date"], _eo["grace_until"], _eo["id"]))
    _dash._cache.clear()
    check(all(v[0] is not None and v[0] == v[1] for v in _res.values()) and _res["expired_online"][0] != "0",
          "Dashboard: Expired online and Disabled online are clickable and show their list's count " + repr(_res))

    # ---- MAC Vendor Database: IEEE MA-L / MA-M / MA-S, maclookup.app and plain lines; paged + searched on the server;
    #      the customer's page shows the maker of the connected MAC (longest block wins)
    run("DELETE FROM mac_vendors")
    _imp = ("Registry,Assignment,Organization Name,Organization Address\n"
            "MA-L,50C7BF,\"TP-LINK TECHNOLOGIES CO.,LTD.\",Shenzhen\n"
            "MA-M,50C7BF1,CI Small Maker,Dhaka\n"
            "MA-S,50C7BF123,CI Tiny Maker,Dhaka\n"
            "MA-L,AABBCC,Private,\n"
            "Mac Prefix,Vendor Name,Private,Block Type,Last Update\n"
            "C8:3A:35,Tenda Technology Co.,false,MA-L,2016/04/11\n"
            "00:00:0C,Cisco Systems, Inc\n")
    _r = adm.post("/mac-vendors/import", data={"_csrf": "ci", "text": _imp})
    _mv = {r["prefix"]: r for r in run_q("SELECT prefix, vendor, block_type, private, updated FROM mac_vendors")}
    check(_r.status_code == 302 and len(_mv) == 6 and _mv["50C7BF"]["vendor"] == "TP-LINK TECHNOLOGIES CO.,LTD."
          and _mv["50C7BF1"]["block_type"] == "MA-M" and _mv["50C7BF123"]["block_type"] == "MA-S"
          and _mv["AABBCC"]["private"] == 1 and str(_mv["C83A35"]["updated"]) == "2016-04-11"
          and _mv["00000C"]["vendor"] == "Cisco Systems, Inc" and _mv["00000C"]["updated"] is not None,
          "MAC Vendor import reads the IEEE files (MA-L/MA-M/MA-S, Private), the maclookup.app CSV and plain lines")
    _pg = adm.get("/mac-vendors").get_data(as_text=True)
    _p2 = adm.get("/mac-vendors?per=10&q=tenda").get_data(as_text=True)
    _p3 = adm.get("/mac-vendors?q=50:C7:BF:12:34:56").get_data(as_text=True)
    _p4 = adm.get("/mac-vendors?per=10&page=1").get_data(as_text=True)
    _csv = adm.get("/mac-vendors/export.csv?q=tp-link").get_data(as_text=True)
    check("MAC Vendor Database" in _pg and "Showing 1 to 6 of 6 records" in _pg and "50:C7:BF" in _pg and "MA-S" in _pg
          and "Private" in _pg and "Public" in _pg
          and "Tenda Technology" in _p2 and "TP-LINK" not in _p2 and "Showing 1 to 1 of 1 records" in _p2
          and "CI Tiny Maker" in _p3 and "Tenda" not in _p3
          and "TP-LINK" in _csv and "Tenda" not in _csv and "Last Update" in _csv,
          "MAC Vendor page: table with prefix / vendor / privacy / block / date, server search by name or MAC, CSV of all")
    _vs = one("SELECT id, username FROM subscribers ORDER BY id LIMIT 1")
    run("INSERT INTO radacct (acctsessionid, acctuniqueid, username, nasipaddress, framedipaddress, callingstationid, "
        "acctstarttime, acctupdatetime) VALUES ('ci-mv', 'ci-mv-u', %s, '10.9.9.6', '10.0.0.66', '50:C7:BF:12:34:56', "
        "NOW() - INTERVAL 1 HOUR, NOW())", (_vs["username"],))
    _sv1 = adm.get("/subscribers/%d" % _vs["id"]).get_data(as_text=True)
    run("UPDATE radacct SET callingstationid = '50:C7:BF:99:00:11' WHERE acctsessionid = 'ci-mv'")
    _sv2 = adm.get("/subscribers/%d" % _vs["id"]).get_data(as_text=True)
    run("UPDATE radacct SET callingstationid = 'C8-3A-35-01-02-03' WHERE acctsessionid = 'ci-mv'")
    _sv3 = adm.get("/subscribers/%d" % _vs["id"]).get_data(as_text=True)
    _byv = adm.get("/mac-vendors").get_data(as_text=True).split("Online devices by vendor", 1)[-1]
    check("CI Tiny Maker" in _sv1 and "TP-LINK TECHNOLOGIES" in _sv2 and "CI Tiny Maker" not in _sv2
          and "Tenda Technology" in _sv3 and "Tenda Technology" in _byv,
          "Customer page > Connection Status shows the maker of the connected MAC (MA-S before MA-M before MA-L)")
    run("DELETE FROM radacct WHERE acctsessionid = 'ci-mv'")
    import urllib.request as _ur
    _real = _ur.urlopen
    def _no_net(*a, **k):
        raise OSError("no network in CI")
    _ur.urlopen = _no_net
    try:
        _up = adm.post("/mac-vendors/update", data={"_csrf": "ci"}, follow_redirects=True).get_data(as_text=True)
    finally:
        _ur.urlopen = _real
    check("Could not download the IEEE list" in _up and one("SELECT COUNT(*) AS n FROM mac_vendors")["n"] == 6
          and client(ids["reseller"]).post("/mac-vendors/update", data={"_csrf": "ci"}).status_code == 403,
          "Update from IEEE: without internet it says so and keeps the list")
    run("DELETE FROM mac_vendors")

    # ---- in-app notifications for customers: payment, balance, expiring, custom; unread mark, list, live check
    import appnotify as _an
    _nsid = one("SELECT id FROM subscribers WHERE username = 'uttara.shop'")["id"]
    check(one("SELECT COUNT(*) AS c FROM sub_notifications WHERE kind = 'payment'")["c"] > 0,
          "every activation / renewal creates a payment notification in the customer's app")
    run("DELETE FROM sub_notifications WHERE subscriber_id = %s", (_nsid,))
    adm.post("/subscribers/%d/balance" % _nsid, data={"_csrf": "ci", "amount": "150", "note": "ci"})
    adm.post("/subscribers/%d/notify" % _nsid, data={"_csrf": "ci", "title": "CI লাইনের কাজ", "body": "আজ রাতে লাইনের কাজ চলবে।"})
    run("UPDATE subscribers SET expiry_date = CURDATE() + INTERVAL 3 DAY, status = 'active', grace_until = NULL WHERE id = %s", (_nsid,))
    _c2 = db.connect()
    try:
        with _c2.cursor() as cur:
            _made1 = _an.run_expiry(_c2, cur)
            _made2 = _an.run_expiry(_c2, cur)
    finally:
        _c2.close()
    _kinds = sorted(r["kind"] for r in run_q("SELECT kind FROM sub_notifications WHERE subscriber_id = %s", (_nsid,)))
    check(_kinds == ["balance", "custom", "expiring"] and _made1 >= 1 and _made2 == 0,
          "balance top-up, the admin's custom message and 'expires in 3 days' arrive once each (no duplicates)")
    _home_p = pc.get("/portal").get_data(as_text=True)
    _chk = pc.get("/portal/notifications/check").get_json() or {}
    check('class="notif-dot" data-notif-count>3<' in _home_p and _chk.get("unread") == 3 and _chk.get("latest", {}).get("title")
          and "portal-notify.js" in _home_p, "the portal shows the red unread number (3) and the app can check for new ones")
    _list = pc.get("/portal/notifications").get_data(as_text=True)
    _after = pc.get("/portal/notifications/check").get_json() or {}
    check("CI লাইনের কাজ" in _list and "মেয়াদ শেষ হতে চলেছে" in _list and "ব্যালেন্সে টাকা যোগ হয়েছে" in _list
          and _list.count('class="notif-new"') == 3 and _after.get("unread") == 0,
          "opening the list shows the new ones marked and then clears the unread number")
    _sv = adm.get("/subscribers/%d" % _nsid).get_data(as_text=True)
    check('id="tab-notifications"' in _sv and "CI লাইনের কাজ" in _sv and ">Read<" in _sv and 'data-open="notify-dlg"' in _sv,
          "the customer page lists sent app notifications with read / unread status and a Send button")
    check(pc.get("/portal/notifications/check").status_code == 200
          and (flask_app.test_client().get("/portal/notifications/check").get_json() or {}).get("unread") == 0,
          "the live check gives nothing to someone who is not signed in")

    # ---- Web Push: opt-in, subscription storage (only real push services), the sender, the service worker
    import webpush as _wp
    import sender as _snd
    _key = (pc.get("/portal/push/key").get_json() or {}).get("key")
    check((len(_key or "") > 80) if _wp.available() else _key is None,
          "the push key is made once and given to the signed-in customer's app (none without python3-cryptography)")
    _hdr = {"X-CSRF-Token": "ci"}
    _good = {"endpoint": "https://fcm.googleapis.com/fcm/send/ci-test-endpoint-123",
             "keys": {"p256dh": "B" + "A" * 86, "auth": "AAAAAAAAAAAAAAAAAAAAAA"}}
    _evil = dict(_good, endpoint="https://10.0.0.5/admin/reboot")
    _r_evil = pc.post("/portal/push/subscribe", json=_evil, headers=_hdr)
    _r_good = pc.post("/portal/push/subscribe", json=_good, headers=_hdr)
    _r_again = pc.post("/portal/push/subscribe", json=_good, headers=_hdr)
    check(_r_evil.status_code == 400 and _r_good.status_code == 200 and _r_again.status_code == 200
          and one("SELECT COUNT(*) AS c FROM push_subscriptions WHERE subscriber_id = %s", (_nsid,))["c"] == 1,
          "a browser's push subscription is stored once; an address that is not a real push service is refused")
    _calls = []
    _keep_av, _keep_keys = _wp.available, _wp.keys
    try:
        _wp.available = lambda: True
        _wp.keys = lambda cur: ("priv", "pub")
        _c3 = db.connect()
        with _c3.cursor() as cur:
            cur.execute("UPDATE sub_notifications SET pushed_at = NOW() WHERE pushed_at IS NULL")
            _an.add(cur, _nsid, "custom", "CI push", "push body")
            _c3.commit()
            _sent = _snd.push_round(_c3, cur, {"portal_on": "1", "support_email": "noc@example.net"},
                                    send=lambda sub, data, priv, pub, subj: (_calls.append((sub["endpoint"], data, subj)) or (201, "")))
            _again = _snd.push_round(_c3, cur, {"portal_on": "1"}, send=lambda *a: (_calls.append("dup") or (201, "")))
            # safety patch: a push the service refuses is not marked pushed — it is tried again next round
            _an.add(cur, _nsid, "custom", "CI push retry", "try again")
            _c3.commit()
            _refused = _snd.push_round(_c3, cur, {"portal_on": "1"}, send=lambda *a: (500, "down"))
            _still = one("SELECT COUNT(*) AS c FROM sub_notifications WHERE title = 'CI push retry' AND pushed_at IS NULL")["c"]
            _delivered = _snd.push_round(_c3, cur, {"portal_on": "1"}, send=lambda *a: (201, ""))
            _done = one("SELECT COUNT(*) AS c FROM sub_notifications WHERE title = 'CI push retry' AND pushed_at IS NULL")["c"]
            _an.add(cur, _nsid, "custom", "CI push 2", "gone")
            _c3.commit()
            _snd.push_round(_c3, cur, {"portal_on": "1"}, send=lambda *a: (410, "gone"))
        _c3.close()
    finally:
        _wp.available, _wp.keys = _keep_av, _keep_keys
    check(_sent == 1 and _again == 0 and len(_calls) == 1 and _calls[0][1]["title"] == "CI push"
          and _calls[0][1]["url"] == "/portal/notifications" and _calls[0][2] == "mailto:noc@example.net"
          and _refused == 0 and _still == 1 and _delivered == 1 and _done == 0
          and one("SELECT COUNT(*) AS c FROM push_subscriptions WHERE subscriber_id = %s", (_nsid,))["c"] == 0,
          "the sender pushes each new notification once to the customer's phones and drops a subscription the service reports gone; "
          "a push the service refuses is tried again instead of being lost")
    _sw2 = flask_app.test_client().get("/sw.js").get_data(as_text=True)
    _ph = pc.get("/portal/notifications").get_data(as_text=True)
    check('addEventListener("push"' in _sw2 and "showNotification" in _sw2 and "notificationclick" in _sw2 and "silent: false" in _sw2
          and 'data-push-card="list"' in _ph and "data-push-sub=" in _ph and "push_vapid_private" in db.SECRET_KEYS,
          "the service worker shows pushes with sound and opens the app on tap; the portal offers the opt-in")
    _r_un = pc.post("/portal/push/unsubscribe", json={"endpoint": _good["endpoint"]}, headers=_hdr)
    check(_r_un.status_code == 200, "a customer can switch push off again")
    # ---- bulk app notification: a group of customers at once, with history and take-back
    _all_n = one("SELECT COUNT(*) AS c FROM subscribers")["c"]
    _np = adm.get("/notifications/send")
    _cnt = adm.get("/notifications/recipients").get_json()["count"]
    _rb = adm.post("/notifications/send", data={"_csrf": "ci", "audience": "filter", "title": "CI bulk {name}",
                                                "body": "Hello {username}"})
    _bulk = run_q("SELECT n.title, n.body, s.full_name, s.username, n.batch FROM sub_notifications n "
              "JOIN subscribers s ON s.id = n.subscriber_id WHERE n.title LIKE 'CI bulk%%'")
    _batch = _bulk[0]["batch"] if _bulk else ""
    _hist = adm.get("/notifications/send").get_data(as_text=True)
    _resc = client(ids["reseller"])
    _rcnt = _resc.get("/notifications/recipients").get_json()["count"]
    _resc.post("/notifications/send", data={"_csrf": "ci", "audience": "filter", "title": "CI seller", "body": "x"})
    _rs_rows = one("SELECT COUNT(*) AS c FROM sub_notifications WHERE title = 'CI seller'")["c"]
    _rs_take = _resc.post("/notifications/batch/%s/delete" % _batch, data={"_csrf": "ci"}).status_code
    _empty = adm.post("/notifications/send", data={"_csrf": "ci", "audience": "filter", "title": "", "body": "x"})
    _del = adm.post("/notifications/batch/%s/delete" % _batch, data={"_csrf": "ci"})
    check(_np.status_code == 200 and "notify-form" in _np.get_data(as_text=True) and _cnt == _all_n
          and _rb.status_code == 302 and len(_bulk) == _all_n and len({r["batch"] for r in _bulk}) == 1
          and all(r["title"] == "CI bulk " + (r["full_name"] or r["username"]) and r["body"] == "Hello " + r["username"] for r in _bulk)
          and "CI bulk" in _hist and "Take back" in _hist
          and 0 < _rcnt < _all_n and _rs_rows == _rcnt and _rs_take == 404
          and one("SELECT COUNT(*) AS c FROM sub_notifications WHERE title LIKE 'CI bulk%%'")["c"] == 0 and _del.status_code == 302
          and one("SELECT COUNT(*) AS c FROM sub_notifications WHERE title = ''")["c"] == 0 and _empty.status_code == 200
          and 'href="/notifications/send"' in adm.get("/").get_data(as_text=True),
          "App Notification sends to a whole group with each customer's own details, sellers reach only their customers, "
          "and a send can be taken back")
    # ---- Network > CoA Request Log: disconnect log, and new PPPoE requests that open a filled-in New subscriber form
    _known = one("SELECT username FROM subscribers ORDER BY id LIMIT 1")["username"]
    run("INSERT INTO radpostauth (username, pass, reply, authdate, nas_ip, mac) VALUES "
        "('new.pppoe', 'S3cret!x', 'Access-Reject', NOW(), '10.9.9.1', 'AA:BB:CC:00:11:22'), "
        "('new.pppoe', '', 'Access-Reject', NOW() - INTERVAL 1 HOUR, '10.9.9.1', ''), "
        "('chap.only', '', 'Access-Reject', NOW(), '10.9.9.2', ''), "
        "(%s, 'typo-of-real-pw', 'Access-Reject', NOW(), '10.9.9.1', ''), "
        "(%s, 'real-pw', 'Access-Accept', NOW(), '10.9.9.1', '')", (_known, _known))
    run("INSERT INTO coa_log (username, nas_ip, ok, message, created_by) VALUES (%s, '10.9.9.1', 1, 'CI disconnect', 'admin')", (_known,))
    _kept = one("SELECT COUNT(*) AS c FROM radpostauth WHERE username = %s AND pass <> ''", (_known,))["c"]
    _pw = one("SELECT pass FROM radpostauth WHERE username = 'new.pppoe' AND pass <> ''")
    _coa = adm.get("/network/coa").get_data(as_text=True)
    _newp = adm.get("/network/coa?tab=new").get_data(as_text=True)
    _rid = one("SELECT id FROM radpostauth WHERE username = 'new.pppoe' AND pass <> ''")["id"]
    _form = adm.get("/subscribers/new?req=%d" % _rid).get_data(as_text=True)
    _rid_known = one("SELECT MAX(id) AS id FROM radpostauth WHERE username = %s", (_known,))["id"]
    _form_known = adm.get("/subscribers/new?req=%d" % _rid_known).get_data(as_text=True)
    _sel = client(ids["reseller"])
    _sel_new = _sel.get("/network/coa?tab=new")
    _sel_form = _sel.get("/subscribers/new?req=%d" % _rid).get_data(as_text=True)
    check(_kept == 0 and _pw and _pw["pass"] == "S3cret!x"
          and "CI disconnect" in _coa and "New PPPoE requests" in _coa
          and "new.pppoe" in _newp and "chap.only" in _newp and _known not in _newp and "Received" in _newp and "Not sent" in _newp
          and ('href="/subscribers/new?req=%d"' % _rid) in _newp and "S3cret" not in _newp
          and 'value="new.pppoe"' in _form and 'value="S3cret!x"' in _form and "10.9.9.1" in _form and "AA:BB:CC:00:11:22" in _form
          and "typo-of-real-pw" not in _form_known and "real-pw" not in _form_known
          and "S3cret" not in _sel_form and (_sel_new.status_code == 403 or "new.pppoe" not in _sel_new.get_data(as_text=True))
          and 'href="/network/coa"' in adm.get("/").get_data(as_text=True),
          "CoA Request Log sits under Network; a refused unknown PPPoE username opens New subscriber with its username and "
          "password filled in, existing customers' passwords are never kept, and sellers do not see others' requests")
    # ---- safety patch: a queued disconnect is cleared only once it was actually sent
    import noc as _noc
    _keep_disc = _noc._disconnect
    run("INSERT INTO nas (nasname, shortname, type, secret, description, group_id, coa_enabled) "
        "VALUES ('10.9.9.5', 'ci-nas', 'other', 'ci-secret', '', 0, 1)")
    run("INSERT INTO radacct (acctsessionid, acctuniqueid, username, nasipaddress, framedipaddress, acctstarttime, acctupdatetime) "
        "VALUES ('ci-sess-down', 'ci-sess-down-u', 'ci-coa-down', '10.9.9.5', '10.0.0.51', NOW() - INTERVAL 1 HOUR, NOW()), "
        "('ci-sess-ok', 'ci-sess-ok-u', 'ci-coa-ok', '10.9.9.5', '10.0.0.52', NOW() - INTERVAL 1 HOUR, NOW())")
    run("INSERT INTO coa_queue (username, reason) VALUES ('ci-coa-down', 'CI down'), ('ci-coa-ok', 'CI ok')")
    _c6 = db.connect()
    try:
        with _c6.cursor() as _cur6:
            _s_down = _noc.coa_round(_c6, _cur6, {"coa_port": "3799", "auto_kick_expired": "0", "coa_log": "0"}, {"10.9.9.5"})
            _q_down = one("SELECT COUNT(*) AS c FROM coa_queue WHERE username = 'ci-coa-down'")["c"]
            _noc._disconnect = lambda row, secret, port: (True, "ok") if row["username"] == "ci-coa-ok" else (False, "not this one")
            _s_ok = _noc.coa_round(_c6, _cur6, {"coa_port": "3799", "auto_kick_expired": "0", "coa_log": "0"}, set())
            _q_ok = one("SELECT COUNT(*) AS c FROM coa_queue WHERE username = 'ci-coa-ok'")["c"]
            _q_down2 = one("SELECT COUNT(*) AS c FROM coa_queue WHERE username = 'ci-coa-down'")["c"]
    finally:
        _noc._disconnect = _keep_disc
        _c6.close()
    run("INSERT INTO radacct (acctsessionid, acctuniqueid, username, nasipaddress, framedipaddress, acctstarttime, acctupdatetime) "
        "VALUES ('ci-sess-fail', 'ci-sess-fail-u', 'ci-coa-fail', '10.9.9.5', '10.0.0.53', NOW() - INTERVAL 1 HOUR, NOW())")
    run("INSERT INTO coa_queue (username, reason) VALUES ('ci-coa-fail', 'CI fail')")
    _c7 = db.connect()
    try:
        with _c7.cursor() as _cur7:
            _noc._disconnect = lambda row, secret, port: (False, "router refused")
            _s_fail = _noc.coa_round(_c7, _cur7, {"coa_port": "3799", "auto_kick_expired": "0", "coa_log": "0"}, set())
            _q_fail = one("SELECT COUNT(*) AS c FROM coa_queue WHERE username = 'ci-coa-fail'")["c"]
    finally:
        _noc._disconnect = _keep_disc
        _c7.close()
    check(_s_down == (0, 0) and _q_down == 1 and _s_ok == (1, 1) and _q_ok == 0 and _q_down2 == 1
          and _s_fail == (0, 1) and _q_fail == 1,
          "a queued disconnect is cleared only once it was actually sent: a router that is down or a kick that fails "
          "keeps its queue row and is tried again next round")
    # ...but a router that says it has no such session (Disconnect-NAK) clears the row, and rows waiting for a router
    # that is down never hold up a fresh one (newest first)
    run("INSERT INTO radacct (acctsessionid, acctuniqueid, username, nasipaddress, framedipaddress, acctstarttime, acctupdatetime) "
        "VALUES ('ci-sess-nak', 'ci-sess-nak-u', 'ci-coa-nak', '10.9.9.5', '10.0.0.54', NOW() - INTERVAL 1 HOUR, NOW()), "
        "('ci-sess-new', 'ci-sess-new-u', 'ci-coa-new', '10.9.9.6', '10.0.0.55', NOW() - INTERVAL 1 HOUR, NOW())")
    run("INSERT INTO nas (nasname, shortname, type, secret, description, group_id, coa_enabled) "
        "VALUES ('10.9.9.6', 'ci-nas6', 'other', 'ci-secret', '', 0, 1)")
    run("INSERT INTO coa_queue (username, reason) VALUES ('ci-coa-nak', 'CI nak')")
    for _i in range(_noc.KICK_BATCH):
        run("INSERT INTO coa_queue (username, reason) VALUES ('ci-coa-down', 'CI waiting')")
    run("INSERT INTO coa_queue (username, reason) VALUES ('ci-coa-new', 'CI new')")
    _c8 = db.connect()
    try:
        with _c8.cursor() as _cur8:
            _noc._disconnect = lambda row, secret, port: (True, "ok") if row["username"] == "ci-coa-new" else (False, "Router refused (session already gone?)")
            _s_new = _noc.coa_round(_c8, _cur8, {"coa_port": "3799", "auto_kick_expired": "0", "coa_log": "0"}, {"10.9.9.5"})
            _q_new = one("SELECT COUNT(*) AS c FROM coa_queue WHERE username = 'ci-coa-new'")["c"]
            _noc._failed_kicks.clear()
            run("DELETE FROM coa_queue WHERE username = 'ci-coa-down'")
            _s_nak = _noc.coa_round(_c8, _cur8, {"coa_port": "3799", "auto_kick_expired": "0", "coa_log": "0"}, set())
            _q_nak = one("SELECT COUNT(*) AS c FROM coa_queue WHERE username = 'ci-coa-nak'")["c"]
    finally:
        _noc._disconnect = _keep_disc
        _c8.close()
    run("DELETE FROM coa_queue WHERE username LIKE 'ci-coa-%%'")
    run("DELETE FROM radacct WHERE acctsessionid IN ('ci-sess-nak', 'ci-sess-new')")
    run("DELETE FROM nas WHERE nasname = '10.9.9.6'")
    check(_s_new == (1, 0) and _q_new == 0 and _q_nak == 0 and _s_nak[1] >= 1,
          "a router that has no such session (Disconnect-NAK) clears the queued row; a fresh queued disconnect is sent "
          "even while older rows wait for a router that is down " + repr((_s_new, _q_new, _s_nak, _q_nak)))
    check(adm.get("/").headers.get("X-Frame-Options") == "SAMEORIGIN"
          and adm.get("/").headers.get("X-Content-Type-Options") == "nosniff",
          "the panel tells browsers it is never framed by another site and never to sniff a response's type")
    # ---- resellers see the New PPPoE requests of the routers assigned to them (NAS > Reseller) and add those customers
    _res_name = one("SELECT username FROM panel_admins WHERE id = %s", (ids["reseller"],))["username"]
    run("DELETE FROM nas WHERE nasname IN ('10.9.9.1', '10.9.9.2')")
    run("INSERT INTO nas (nasname, shortname, type, secret, description) VALUES ('10.9.9.2', 'ci-other', 'other', 'ci-secret-2', '')")
    _ns = adm.post("/nas/save", data={"_csrf": "ci", "nasname": "10.9.9.1", "shortname": "ci-res", "type": "mikrotik",
                                      "secret": "ci-secret-1", "seller": _res_name})
    _nas_seller = one("SELECT seller FROM nas WHERE nasname = '10.9.9.1'")
    _nas_html = adm.get("/nas").get_data(as_text=True)
    _rc = client(ids["reseller"])
    _rc_menu = _rc.get("/").get_data(as_text=True)
    _rc_new = _rc.get("/network/coa?tab=new")
    _rc_new_html = _rc_new.get_data(as_text=True)
    _rc_form = _rc.get("/subscribers/new?req=%d" % _rid).get_data(as_text=True)
    _chap_rid = one("SELECT MAX(id) AS id FROM radpostauth WHERE username = 'chap.only'")["id"]
    _rc_chap = _rc.get("/subscribers/new?req=%d" % _chap_rid).get_data(as_text=True)
    _sub_new = client(ids["subreseller"]).get("/network/coa?tab=new").get_data(as_text=True)
    _nid = one("SELECT id FROM nas WHERE nasname = '10.9.9.1'")["id"]
    run("REPLACE INTO role_perms (role, module, level) VALUES ('reseller', 'network', 'edit')")
    _rc.post("/nas/save", data={"_csrf": "ci", "id": str(_nid), "nasname": "10.9.9.1", "shortname": "ci-res", "type": "mikrotik",
                                "secret": "ci-secret-1", "seller": ""})
    _kept_seller = one("SELECT seller FROM nas WHERE nasname = '10.9.9.1'")["seller"]
    run("REPLACE INTO role_perms (role, module, level) VALUES ('reseller', 'network', 'view')")
    check(_ns.status_code == 302 and _nas_seller and _nas_seller["seller"] == _res_name and 'name="seller"' in _nas_html
          and 'href="/network/coa"' in _rc_menu
          and _rc_new.status_code == 200 and "new.pppoe" in _rc_new_html and "chap.only" not in _rc_new_html
          and "Add New Subscriber" in _rc_new_html and 'value="new.pppoe"' in _rc_form and 'value="S3cret!x"' in _rc_form
          and 'value="chap.only"' not in _rc_chap and "new.pppoe" not in _sub_new and _kept_seller == _res_name,
          "a reseller sees and adds the New PPPoE requests of routers assigned to them, not other routers'; only the office assigns routers")

    # ---- installable app (PWA): manifests, icons, service worker, offline page, tags on every layout
    import struct as _st
    import mod_pwa as _pwa
    _anon2 = flask_app.test_client()

    def _png_size(data):
        return _st.unpack(">II", data[16:24]) if data[:8] == b"\x89PNG\r\n\x1a\n" else None
    _mf = _anon2.get("/manifest.webmanifest")
    _mfj = json.loads(_mf.get_data(as_text=True))
    _pmf = json.loads(_anon2.get("/portal/manifest.webmanifest").get_data(as_text=True))
    check(_mf.status_code == 200 and "manifest+json" in _mf.headers.get("Content-Type", "") and _mfj["display"] == "standalone"
          and _mfj["start_url"] == "/?source=pwa" and _mfj["name"].endswith("Panel")
          and sorted(i["purpose"] for i in _mfj["icons"]) == ["any", "any", "maskable"]
          and _pmf["start_url"] == "/portal?source=pwa" and _pmf["scope"] == "/portal",
          "panel and customer-portal app manifests open without sign-in, standalone, with any + maskable icons")
    _i512 = _anon2.get("/pwa/icon-512.png")
    _i180 = _anon2.get("/pwa/icon-180.png")
    _im = _anon2.get("/pwa/icon-512-maskable.png")
    check(_i512.mimetype == "image/png" and _png_size(_i512.data) == (512, 512) and _png_size(_i180.data) == (180, 180)
          and _png_size(_im.data) == (512, 512) and _anon2.get("/pwa/icon-999.png").status_code == 404,
          "app icons are real PNGs of the declared sizes (180, 512, maskable 512)")
    check(_png_size(_pwa._ring_icon(48, False)) == (48, 48) and _png_size(_pwa._ring_icon(48, True)) == (48, 48),
          "without a logo or Pillow the panel's mark is drawn as the icon")
    # a logo uploaded in Settings becomes the app icon at once: new icon URLs in the manifests, Apple icon and service worker
    try:
        from PIL import Image as _Img
        import io as _pio

        def _logo_png(rgb):
            _b = _pio.BytesIO()
            _Img.new("RGB", (64, 64), rgb).save(_b, "PNG")
            return _b.getvalue()

        def _app_state():
            _m = json.loads(_anon2.get("/manifest.webmanifest").get_data(as_text=True))
            _pm = json.loads(_anon2.get("/portal/manifest.webmanifest").get_data(as_text=True))
            _src = _m["icons"][0]["src"]
            _ic = _anon2.get(_src)
            _px = _Img.open(_pio.BytesIO(_ic.data)).convert("RGB").getpixel((96, 96))
            _ic.close()
            return (_src.split("v=")[1], _pm["icons"][0]["src"].split("v=")[1], _px,
                    _anon2.get("/sw.js").get_data(as_text=True), adm.get("/").get_data(as_text=True))
        _k0 = _app_state()
        adm.post("/settings/brand/logo", data={"_csrf": "ci", "file": (_pio.BytesIO(_logo_png((220, 20, 20))), "l.png")},
                 content_type="multipart/form-data")
        _k1 = _app_state()
        adm.post("/settings/brand/logo", data={"_csrf": "ci", "file": (_pio.BytesIO(_logo_png((20, 20, 220))), "l.png")},
                 content_type="multipart/form-data")
        _k2 = _app_state()
        adm.post("/settings/brand/logo", data={"_csrf": "ci", "remove": "1"})
        _k3 = _app_state()
        check(_k0[0] == "mark" and _k1[0].startswith("logo-") and _k1[0] == _k1[1] and _k1[2][0] > 180 and _k1[2][2] < 60
              and _k2[0] not in (_k1[0], "mark") and _k2[2][2] > 180 and _k3[0] == "mark"
              and ("v=" + _k1[0]) in _k1[3] and ("icon-180.png?v=" + _k1[0]) in _k1[4] and ("v=" + _k2[0]) in _k2[3],
              "app icon follows the logo: upload / replace / remove changes the icon URL in both manifests, the Apple icon "
              "and the service worker, and the icon shows the new logo")
    except ImportError:
        print("  skip  app icon from the logo (Pillow is not installed here)")
    _sw = _anon2.get("/sw.js")
    _sw_js = _sw.get_data(as_text=True)
    check(_sw.status_code == 200 and "javascript" in _sw.mimetype and _sw.headers.get("Service-Worker-Allowed") == "/"
          and '"/offline"' in _sw_js and "app.css" in _sw_js and 'req.mode === "navigate"' in _sw_js,
          "the service worker is served at /sw.js and only precaches static files and the offline page")
    check("ইন্টারনেট সংযোগ নেই" in _anon2.get("/offline").get_data(as_text=True), "the offline page opens without sign-in")
    _home = adm.get("/").get_data(as_text=True)
    _login = _anon2.get("/login").get_data(as_text=True)
    _portal_html = pc.get("/portal").get_data(as_text=True)
    check('rel="manifest" href="/manifest.webmanifest"' in _home and "apple-touch-icon" in _home and "pwa.js" in _home
          and "data-pwa-install" in _home and "pwa-launch" in _home
          and 'rel="manifest" href="/manifest.webmanifest"' in _login and "pwa.js" in _login
          and 'rel="manifest" href="/portal/manifest.webmanifest"' in _portal_html and "pwa.js" in _portal_html,
          "every layout (panel, login, customer portal) links its app manifest, splash and loading script")
    _pjs = open(os.path.join(ROOT, "panel", "static", "js", "pwa.js"), encoding="utf-8").read()
    check("beforeinstallprompt" in _pjs and "Add to Home Screen" in _pjs and "pwa-install-later" in _pjs
          and ".pwa-sheet-card" in open(os.path.join(ROOT, "panel", "static", "css", "app.css"), encoding="utf-8").read(),
          "phones get an install sheet (Android one-tap install, iPhone steps) that 'Later' hides for a week")
    check(_pmf["id"] != _mfj["id"] and _pmf["scope"] == "/portal" and _pmf["name"] != _mfj["name"]
          and '"pwa-install-later-" + KIND' in _pjs
          and '<meta name="pwa-kind" content="panel">' in _home and '<meta name="pwa-kind" content="panel">' in _login
          and '<meta name="pwa-kind" content="portal">' in _portal_html
          and 'apple-mobile-web-app-title" content="%s"' % _pmf["name"] in _portal_html
          and 'apple-mobile-web-app-title" content="%s"' % _mfj["name"] in _home
          and "list.filter(isPortal)" in _sw_js and "(staff ? !isPortal(c) : isPortal(c))" in _sw_js,
          "panel and customer apps install separately: own id, name and 'Later' memory; a notification never takes over a panel window")

    # ---- expired notice: expired customers stay online in the notice group and see the unpaid-bill page
    import radius as _rad
    _ex = one("SELECT s.id, s.username FROM subscribers s JOIN radacct r ON r.username = s.username AND r.acctstoptime IS NULL "
              "WHERE s.plan_id IS NOT NULL AND s.status = 'active' AND s.created_by NOT IN ('karim', 'karim_sub') LIMIT 1")
    run("UPDATE subscribers SET expiry_date = CURDATE() - INTERVAL 1 DAY, expiry_time = '10:00', grace_until = NULL, "
        "net_disabled = 0, quota_hit = '' WHERE id = %s", (_ex["id"],))
    _set = client(ids["admin"])
    _set.post("/settings/expired-notice", data={"_csrf": "ci", "expired_notice_on": "1", "expired_notice_bkash": "1",
                                                "expired_notice_phone": "01700000999", "expired_notice_rate": "256k/256k",
                                                "expired_notice_msg": "", "expired_notice_server": "10.20.30.40"})

    def _rad_rows(u):
        _c = db.connect()
        try:
            with _c.cursor() as cur:
                _rad.resync_username(cur, u)
                _c.commit()
                cur.execute("SELECT groupname FROM radusergroup WHERE username = %s", (u,))
                groups = [r["groupname"] for r in cur.fetchall()]
                cur.execute("SELECT attribute, value FROM radcheck WHERE username = %s", (u,))
                checks = {r["attribute"]: r["value"] for r in cur.fetchall()}
            return groups, checks
        finally:
            _c.close()
    _g_on, _c_on = _rad_rows(_ex["username"])
    _reply = {r["attribute"]: r["value"] for r in run_q("SELECT attribute, value FROM radgroupreply WHERE groupname = 'expired-notice'")}
    check(_g_on == ["expired-notice"] and "Expiration" not in _c_on and "Auth-Type" not in _c_on
          and _reply.get("Mikrotik-Address-List") == "expired" and _reply.get("Mikrotik-Rate-Limit") == "256k/256k",
          "expired notice on: an expired customer is kept online in the notice group (address list 'expired', low speed)")
    _ip = one("SELECT framedipaddress FROM radacct WHERE username = %s AND acctstoptime IS NULL LIMIT 1", (_ex["username"],))["framedipaddress"]
    _anon = flask_app.test_client()
    _pg = _anon.get("/expired-notice", environ_base={"REMOTE_ADDR": _ip})
    _pg_html = _pg.get_data(as_text=True)
    _gen = _anon.get("/expired-notice", environ_base={"REMOTE_ADDR": "192.0.2.77"}).get_data(as_text=True)
    check(_pg.status_code == 200 and "বিল অপরিশোধিত" in _pg_html and _ex["username"] in _pg_html and "01700000999" in _pg_html
          and "পরিশোধ করতে হবে" in _pg_html and "no-store" in _pg.headers.get("Cache-Control", ""),
          "the unpaid-bill page opens without sign-in and shows the customer found by their session IP, with the phone")
    check('class="hero"' in _pg_html and 'class="due"' in _pg_html and "সাবস্ক্রাইবার আইডি" in _pg_html
          and str(_ex["id"]) in _pg_html and "location.reload()" in _pg_html and "<script src" not in _pg_html,
          "notice redesign: hero, amount due, subscriber ID, try-again button, nothing loaded from outside")
    check("বিল অপরিশোধিত" in _gen and _ex["username"] not in _gen and "ইউজার আইডি" not in _gen,
          "an unknown address gets the general message only (no customer details)")
    _sp = _set.get("/settings/expired-notice").get_data(as_text=True)
    check("to-addresses=10.20.30.40 to-ports=8099" in _sp and "src-address-list=expired" in _sp and "pay.bka.sh" in _sp,
          "Settings > Expired notice shows the MikroTik commands for this server")
    # ---- notice page bKash button: checkout opens straight away for the customer on this IP (no portal sign-in)
    import bkash as _bk2
    run("REPLACE INTO settings (skey, svalue) VALUES ('bkash_on', '1'), ('bkash_key', 'k'), ('bkash_secret', 's'), "
        "('bkash_user', 'u'), ('bkash_pass', 'p'), ('sub_self_activation', '1'), ('portal_on', '1'), "
        "('bkash_callback_base', 'https://panel.ci.test')")
    _made = []
    _real_create = _bk2.create

    def _fake_create(flow, ref, amount, payer, callback, invoice):
        _made.append({"payer": payer, "callback": callback, "amount": amount})
        return {"paymentID": "CINOTICE%d" % ref, "bkashURL": "https://sandbox.payment.bkash.com/redirect/ci"}
    _bk2.create = _fake_create
    try:
        _np = _anon.get("/expired-notice", environ_base={"REMOTE_ADDR": _ip}).get_data(as_text=True)
        _go = _anon.get("/expired-notice?pay=1", environ_base={"REMOTE_ADDR": _ip})
        _stranger = _anon.get("/expired-notice?pay=1", environ_base={"REMOTE_ADDR": "192.0.2.77"})
        _made_by_ip = len(_made)
        _far = {"REMOTE_ADDR": "198.51.100.9"}           # the router masquerades: the page cannot tell who this is
        _gen_btn = _anon.get("/expired-notice", environ_base=_far).get_data(as_text=True)
        _ask = _anon.get("/expired-notice?pay=1", environ_base=_far).get_data(as_text=True)
        _who = _anon.get("/expired-notice?pay=1&sid=%d" % _ex["id"], environ_base=_far).get_data(as_text=True)
        _byname = _anon.get("/expired-notice?pay=1&sid=%s" % _ex["username"], environ_base=_far).get_data(as_text=True)
        _nobody = _anon.get("/expired-notice?pay=1&sid=999999999", environ_base=_far).get_data(as_text=True)
        _go2 = _anon.get("/expired-notice?pay=1&sid=%d&go=1" % _ex["id"], environ_base=_far)
    finally:
        _bk2.create = _real_create
    _exname = one("SELECT full_name FROM subscribers WHERE id = %s", (_ex["id"],))["full_name"] or _ex["username"]
    check('href="?pay=1"' in _gen_btn and "/portal/login" not in _gen_btn.split('class="btn pay"')[1][:80]
          and 'name="sid"' in _ask and "go=1" in _who and "পরিশোধ করুন" in _who and _ex["username"] not in _who
          and _exname not in _who and _exname[:2] + "***" in _who and "go=1" in _byname
          and "কোনো গ্রাহক পাওয়া যায়নি" in _nobody and _go2.status_code == 302 and len(_made) == _made_by_ip + 1
          and str(_made[-1]["payer"]) == "RN%02d" % _ex["id"],
          "customer not found by IP: the bKash button asks for the subscriber ID, shows a masked name and the amount, then opens bKash")
    run("DELETE FROM audit_log WHERE action = 'notice_lookup'")
    _prow = one("SELECT * FROM portal_payments WHERE subscriber_id = %s AND payment_id LIKE 'CINOTICE%%' ORDER BY id LIMIT 1", (_ex["id"],))
    check('href="?pay=1"' in _np and _go.status_code == 302
          and _go.headers.get("Location") == "https://sandbox.payment.bkash.com/redirect/ci"
          and _made_by_ip == 1 and str(_made[0]["payer"]) == "RN%02d" % _ex["id"]
          and _made[0]["callback"].startswith("https://panel.ci.test/portal/bkash/")
          and _prow and _prow["payment_id"] == "CINOTICE%d" % _prow["id"] and _prow["status"] == "pending"
          and _stranger.status_code == 200,
          "notice page bKash button: checkout starts for the customer found by IP, subscriber ID as the reference; unknown IP starts nothing")
    with flask_app.test_request_context("/portal"):
        _paid = _bk2.settle_portal(_prow, {"trxID": "CINTRX1", "amount": "%.2f" % (float(_prow["amount"]) + float(_prow["fee"]))})
    _after = one("SELECT expiry_date, status FROM subscribers WHERE id = %s", (_ex["id"],))
    _queued = one("SELECT COUNT(*) AS c FROM coa_queue WHERE username = %s AND reason = 'back to the package'", (_ex["username"],))["c"]
    check(_paid and _after["expiry_date"] > date.today() and _after["status"] == "active" and _queued >= 1,
          "a bKash payment from the notice page renews the package at once and reconnects the customer")
    run("DELETE FROM settings WHERE skey IN ('bkash_on', 'bkash_key', 'bkash_secret', 'bkash_user', 'bkash_pass', 'bkash_callback_base')")
    run("DELETE FROM coa_queue WHERE username = %s", (_ex["username"],))

    # ---- how long the expired speed lasts: after it the customer is refused and their slow session dropped
    run("UPDATE subscribers SET expiry_date = CURDATE() - INTERVAL 3 DAY, expiry_time = '10:00' WHERE id = %s", (_ex["id"],))
    _hours_form = {"_csrf": "ci", "expired_notice_on": "1", "expired_notice_bkash": "1", "expired_notice_phone": "01700000999",
                   "expired_notice_rate": "256k/256k", "expired_notice_msg": "", "expired_notice_server": "10.20.30.40"}
    _set.post("/settings/expired-notice", data=dict(_hours_form, expired_notice_hours="900"))
    _bad_hours = one("SELECT svalue FROM settings WHERE skey = 'expired_notice_hours'")
    _set.post("/settings/expired-notice", data=dict(_hours_form, expired_notice_hours="168"))
    _g_in, _c_in = _rad_rows(_ex["username"])
    _np2 = _anon.get("/expired-notice", environ_base={"REMOTE_ADDR": _ip}).get_data(as_text=True)
    _sp2 = _set.get("/settings/expired-notice").get_data(as_text=True)
    _set.post("/settings/expired-notice", data=dict(_hours_form, expired_notice_hours="24"))
    import maintenance as _mt
    _mc = db.connect()
    try:
        with _mc.cursor() as _cur:
            _cur.execute("SELECT skey, svalue FROM settings")
            _sett = {r["skey"]: r["svalue"] for r in _cur.fetchall()}
            _mt.apply_plan_states(_mc, _cur, _sett)
    finally:
        _mc.close()
    _g_out = [r["groupname"] for r in run_q("SELECT groupname FROM radusergroup WHERE username = %s", (_ex["username"],))]
    _c_out = {r["attribute"]: r["value"] for r in run_q("SELECT attribute, value FROM radcheck WHERE username = %s", (_ex["username"],))}
    _kick = one("SELECT COUNT(*) AS c FROM coa_queue WHERE username = %s AND reason = 'notice time over'", (_ex["username"],))["c"]
    check((_bad_hours or {}).get("svalue", "0") in ("0", None) and _g_in == ["expired-notice"] and "Expiration" not in _c_in
          and "পর্যন্ত এই কম স্পীডে" in _np2 and 'name="expired_notice_hours"' in _sp2 and 'value="168"' in _sp2
          and "expired-notice" not in _g_out and "Expiration" in _c_out and _kick == 1,
          "expired speed time limit: inside it the customer sees the page and its deadline; after it they are refused and dropped")
    run("DELETE FROM coa_queue WHERE username = %s", (_ex["username"],))
    run("UPDATE subscribers SET expiry_date = CURDATE() - INTERVAL 1 DAY, expiry_time = '10:00' WHERE id = %s", (_ex["id"],))
    _set.post("/settings/expired-notice", data=dict(_hours_form, expired_notice_hours="0"))
    _rad_rows(_ex["username"])
    # the exact moment: an account ending later today keeps its Expiration; one that ended a minute ago is expired
    run("UPDATE subscribers SET expiry_date = CURDATE(), expiry_time = %s WHERE id = %s",
        ((datetime.now() + timedelta(hours=2)).strftime("%H:%M") if datetime.now().hour < 21 else "23:59", _ex["id"]))
    _g_later, _c_later = _rad_rows(_ex["username"])
    check("expired-notice" not in _g_later and "Expiration" in _c_later, "before the end moment the account is normal")
    _set.post("/settings/expired-notice", data={"_csrf": "ci", "expired_notice_server": "", "expired_notice_rate": "256k/256k"})
    run("UPDATE subscribers SET expiry_date = CURDATE() - INTERVAL 1 DAY WHERE id = %s", (_ex["id"],))
    _g_off, _c_off = _rad_rows(_ex["username"])
    check("expired-notice" not in _g_off and "Expiration" in _c_off,
          "expired notice off: expired customers are refused again (Expiration back, no notice group)")
    run("UPDATE subscribers SET expiry_date = CURDATE() + INTERVAL 20 DAY, expiry_time = NULL WHERE id = %s", (_ex["id"],))
    _rad_rows(_ex["username"])

    # ---- timezone: Settings warns when the server clock is on another zone; noc.py follows the panel setting
    import tempfile as _tf2
    _core = sys.modules["core"]
    check(_core.same_timezone("Asia/Dhaka", "Asia/Dhaka") and _core.same_timezone("Asia/Dhaka", "Asia/Dacca")
          and not _core.same_timezone("Asia/Dhaka", "UTC") and _core.same_timezone("Asia/Dhaka", ""),
          "timezone comparison: same clock is a match (aliases too), a different offset is not, unknown never alarms")
    _tzf = os.path.join(_tf2.mkdtemp(), "timezone")
    _keep_tz, _keep_lt = _core.TIMEZONE_FILE, _core.LOCALTIME
    try:
        _zi = os.path.join(_tf2.mkdtemp(), "zoneinfo")
        for _z in ("UTC", os.path.join("Asia", "Dhaka")):
            os.makedirs(os.path.dirname(os.path.join(_zi, _z)), exist_ok=True)
            open(os.path.join(_zi, _z), "w").close()
        _core.TIMEZONE_FILE = _tzf
        run("REPLACE INTO settings (skey, svalue) VALUES ('timezone', 'Asia/Dhaka')")
        # /etc/localtime decides; a stale /etc/timezone (timedatectl does not update it) must not raise a false alarm
        with open(_tzf, "w") as fh:
            fh.write("Etc/UTC\n")
        _core.LOCALTIME = os.path.join(_zi, "Asia", "Dhaka")
        stale_page = adm.get("/settings").get_data(as_text=True)
        _core.LOCALTIME = os.path.join(_zi, "UTC")
        warn_page = adm.get("/settings").get_data(as_text=True)
        _core.LOCALTIME = os.path.join(_zi, "missing")       # no /etc/localtime: fall back to /etc/timezone
        with open(_tzf, "w") as fh:
            fh.write("Asia/Dhaka\n")
        ok_page = adm.get("/settings").get_data(as_text=True)
        check("The server clock is on" not in stale_page and "The server clock is on UTC" in warn_page
              and "sudo timedatectl set-timezone Asia/Dhaka" in warn_page and "freeradius" in warn_page
              and _core.server_timezone() == "Asia/Dhaka" and "The server clock is on" not in ok_page,
              "Settings warns (with the fix command) only when the server clock (/etc/localtime) differs from Local "
              "Timezone; a stale /etc/timezone is ignored")
    finally:
        _core.TIMEZONE_FILE, _core.LOCALTIME = _keep_tz, _keep_lt
    _noc_src = open(os.path.join(ROOT, "panel", "noc.py"), encoding="utf-8").read()
    check('core.apply_timezone(s.get("timezone"))' in _noc_src, "noc.py follows the panel's Local Timezone like the other services")

    # ---- documents uploaded on a customer's page show there and in the main Documents menu; sellers see only their own
    import io as _io3
    run("REPLACE INTO settings (skey, svalue) VALUES ('doc_upload', '1')")
    _own = one("SELECT id, username FROM subscribers WHERE created_by = 'karim' LIMIT 1")
    _theirs = one("SELECT id, username FROM subscribers WHERE created_by NOT IN ('karim', 'karim_sub') LIMIT 1")
    up = adm.post("/documents/upload", data={"_csrf": "ci", "username": _theirs["username"], "title": "CI NID copy",
                                             "category": "NID / ID copy", "next": "/subscribers/%d#documents" % _theirs["id"],
                                             "file": (_io3.BytesIO(b"%PDF-1.4 ci test"), "nid.pdf")},
                  content_type="multipart/form-data")
    sv_page = adm.get("/subscribers/%d" % _theirs["id"]).get_data(as_text=True)
    menu_page = adm.get("/documents").get_data(as_text=True)
    only_page = adm.get("/documents?sub=%d" % _theirs["id"]).get_data(as_text=True)
    check(up.status_code == 302 and up.headers.get("Location", "").endswith("/subscribers/%d#documents" % _theirs["id"])
          and "CI NID copy" in sv_page and 'class="sv-doc-up"' in sv_page and "CI NID copy" in menu_page
          and "CI NID copy" in only_page and "Showing documents of" in only_page,
          "a document uploaded on the customer's page shows there, in Documents, and in the customer filter")
    _doc_id = one("SELECT id FROM documents WHERE title = 'CI NID copy'")["id"]
    res_c = client(ids["reseller"])
    bad_up = res_c.post("/documents/upload", data={"_csrf": "ci", "username": _theirs["username"], "next": "/documents",
                                                   "file": (_io3.BytesIO(b"%PDF-1.4 x"), "x.pdf")}, content_type="multipart/form-data")
    rlist = res_c.get("/documents")
    check(one("SELECT COUNT(*) AS c FROM documents WHERE filename = 'x.pdf'")["c"] == 0
          and res_c.get("/documents/%d/download" % _doc_id).status_code == 403
          and (rlist.status_code != 200 or "CI NID copy" not in rlist.get_data(as_text=True)),
          "a reseller cannot upload to, list or open another seller's customer's documents")

    # ---- subscriber Ledger (debit / credit / running balance) and Invoices (every activation + extra charges)
    import mod_subview as _sv
    from datetime import datetime as _dtm, timedelta as _td
    _t0 = _dtm(2026, 11, 1, 10, 0)
    _pays = [  # newest first, as the page loads them
        {"id": 3, "paid_at": _t0 + _td(days=2), "amount": 250, "days_added": 30, "method": "cash", "period_to": None,
         "note": "Received 300.00, 50.00 added to the balance", "received_by": "admin"},
        {"id": 2, "paid_at": _t0 + _td(days=1), "amount": 250, "days_added": 30, "method": "balance", "period_to": None,
         "note": "Paid from the customer's balance", "received_by": "admin"}]
    _bal = [
        {"id": 3, "amount": 50, "balance_after": 100, "note": "Extra from activation payment (received 300.00, package 250.00)",
         "created_by": "admin", "created_at": _t0 + _td(days=2)},
        {"id": 2, "amount": -250, "balance_after": 50, "note": "Activation +30 days (Home 20)", "created_by": "admin",
         "created_at": _t0 + _td(days=1)},
        {"id": 1, "amount": 300, "balance_after": 300, "note": "", "created_by": "admin", "created_at": _t0}]
    _chg = [{"id": 9, "created_at": _t0 + _td(days=3), "amount": 40, "paid": 0, "name": "Installation", "note": "",
             "created_by": "admin"}]
    _led = _sv.ledger({"balance": 100}, _pays, _chg, _bal)
    check([r["balance"] for r in _led] == [60.0, 100.0, -200.0, 50.0, 300.0]
          and [(r["debit"], r["credit"]) for r in _led] == [(40.0, 0.0), (0.0, 300.0), (250.0, 0.0), (250.0, 0.0), (0.0, 300.0)],
          "ledger: invoices are debits, money received is credit, package halves of balance lines are not repeated, "
          "and the running balance ends at balance minus dues")
    _inv = _sv.invoices(_pays, _chg)
    check([v["no"] for v in _inv] == ["CHG-9", "INV-3", "INV-2"] and _inv[1]["receipt"] == 3 and not _inv[0]["paid"]
          and _inv[2]["via"] == "customer balance", "invoices list every activation (with a receipt) and every extra charge")
    _sid = one("SELECT subscriber_id FROM payments WHERE subscriber_id IS NOT NULL AND days_added > 0 ORDER BY id DESC LIMIT 1")
    if _sid:
        _page = adm.get("/subscribers/%d" % _sid["subscriber_id"]).get_data(as_text=True)
        check('class="tbl sv-ledger"' in _page and ">INV-" in _page and "/receipt" in _page,
              "the customer's page shows the debit/credit ledger and printable invoices")

    # ---- Server tools: the web server is Caddy (install.sh), and logins are listed even when radius.log is empty
    import tempfile as _tf
    panel_app = sys.modules["app"]
    tools_html = adm.get("/tools").get_data(as_text=True)
    check(">caddy<" in tools_html and ">nginx<" not in tools_html, "Server tools checks Caddy, the web server install.sh sets up")
    check("Recent login attempts" in tools_html and "Cleartext password does not match" in tools_html,
          "Server tools lists recent RADIUS login attempts with the refusal reason")
    _d = _tf.mkdtemp()
    _empty, _old = os.path.join(_d, "radius.log"), os.path.join(_d, "radius.log.1")
    open(_empty, "w").close()
    with open(_old, "w") as fh:
        fh.write("Info: Ready to process requests\n")
    _keep = panel_app.RADIUS_LOGS
    try:
        panel_app.RADIUS_LOGS = (_empty, _old)
        text, used = panel_app.radius_log()
        check("Ready to process requests" in text and used == _old, "an empty radius.log falls back to the rotated file")
        panel_app.RADIUS_LOGS = (_empty,)
        text, _ = panel_app.radius_log()
        check(text == "", "no log text at all shows the empty-log message instead of a blank box")
    finally:
        panel_app.RADIUS_LOGS = _keep

    # ---- Mass Activation / Mass Payment / Mass Delete open as popups and work
    lst = adm.get("/subscribers").get_data(as_text=True)
    check(all(t in lst for t in ('id="mass-act-dlg"', 'id="mass-pay-dlg"', 'id="mass-del-dlg"', 'data-mass-open="mass-act-dlg"',
                                 'data-mass-open="mass-pay-dlg"', 'data-mass-open="mass-del-dlg"', 'data-u="'))
          and 'value="extend">Mass Activation' not in lst,
          "admin's subscriber list has the three mass popups (and the old bar options are gone)")
    pair = [r["id"] for r in run_q("SELECT id FROM subscribers WHERE plan_id IS NOT NULL AND status = 'active' "
                                   "AND (created_by = 'admin' OR created_by IS NULL OR created_by = '') ORDER BY id LIMIT 2")]
    if len(pair) == 2:
        run("UPDATE subscribers SET balance = 0 WHERE id IN (%s, %s)", tuple(pair))
        before = {r["id"]: r["expiry_date"] for r in run_q("SELECT id, expiry_date FROM subscribers WHERE id IN (%s, %s)", tuple(pair))}
        pays0 = one("SELECT COUNT(*) AS c FROM payments WHERE subscriber_id IN (%s, %s)", tuple(pair))["c"]
        r = adm.post("/subscribers/mass-activate", data={"_csrf": "ci", "ids": [str(i) for i in pair], "plan_id": "current",
                                                          "method": "balance", "next": "/subscribers"})
        same = {r2["id"]: r2["expiry_date"] for r2 in run_q("SELECT id, expiry_date FROM subscribers WHERE id IN (%s, %s)", tuple(pair))}
        check(r.status_code == 302 and same == before, "Subscriber Balance method skips customers whose balance is too low")
        r = adm.post("/subscribers/mass-activate", data={"_csrf": "ci", "ids": [str(i) for i in pair], "plan_id": "current",
                                                          "method": "cash", "next": "/subscribers"})
        after = {r2["id"]: r2["expiry_date"] for r2 in run_q("SELECT id, expiry_date FROM subscribers WHERE id IN (%s, %s)", tuple(pair))}
        pays1 = one("SELECT COUNT(*) AS c FROM payments WHERE subscriber_id IN (%s, %s)", tuple(pair))["c"]
        check(all(after[i] and (before[i] is None or after[i] > before[i]) for i in pair) and pays1 == pays0 + 2,
              "Cash method activates every ticked customer and records a payment for each")
        r = adm.post("/subscribers/mass-payment", data={"_csrf": "ci", "ids": [str(i) for i in pair], "method": "Nagad",    # S5b: bKash is no longer offered here
                                                         "amount": "250", "next": "/subscribers"})
        bals = [float(r2["balance"]) for r2 in run_q("SELECT balance FROM subscribers WHERE id IN (%s, %s)", tuple(pair))]
        led = one("SELECT COUNT(*) AS c FROM sub_ledger WHERE subscriber_id IN (%s, %s) AND note = 'Mass payment (Nagad)'", tuple(pair))["c"]
        check(bals == [250.0, 250.0] and led == 2, "Mass Payment adds the amount to each balance and writes the ledger")
        exp2 = {r2["id"]: r2["expiry_date"] for r2 in run_q("SELECT id, expiry_date FROM subscribers WHERE id IN (%s, %s)", tuple(pair))}
        r = adm.post("/subscribers/mass-activate", data={"_csrf": "ci", "ids": [str(i) for i in pair], "plan_id": "current",
                                                          "method": "smart", "next": "/subscribers"})
        exp3 = {r2["id"]: r2["expiry_date"] for r2 in run_q("SELECT id, expiry_date FROM subscribers WHERE id IN (%s, %s)", tuple(pair))}
        check(all(exp3[i] > exp2[i] for i in pair), "Smart Payment activates (from balance when it covers the price, else cash)")
    res_list = client(ids["reseller"]).get("/subscribers").get_data(as_text=True)
    check('id="mass-del-dlg"' not in res_list, "only the admin gets Mass Delete")

    # ---- RX / TX: not in the subscriber list any more; a live chart on each customer's page, for every panel
    other = one("SELECT id FROM subscribers WHERE created_by NOT IN ('karim', 'karim_sub') OR created_by IS NULL LIMIT 1")
    shop = one("SELECT s.id, s.username, r.radacctid FROM subscribers s JOIN radacct r ON r.username = s.username "
               "AND r.acctstoptime IS NULL WHERE s.created_by = 'karim' LIMIT 1")
    if not shop:        # give one of karim's customers an open session
        u = one("SELECT id, username FROM subscribers WHERE created_by = 'karim' LIMIT 1")
        run("INSERT INTO radacct (acctsessionid, acctuniqueid, username, nasipaddress, acctstarttime, acctupdatetime) "
            "VALUES ('ci-rate', 'ci-rate-u', %s, '10.0.0.1', NOW() - INTERVAL 1 HOUR, NOW())", (u["username"],))
        shop = one("SELECT s.id, s.username, r.radacctid FROM subscribers s JOIN radacct r ON r.username = s.username "
                   "AND r.acctstoptime IS NULL WHERE s.id = %s LIMIT 1", (u["id"],))
    shop_id = shop["id"]
    run("REPLACE INTO traffic_last (radacctid, username, down_bps, up_bps, upd) VALUES (%s, %s, 4640000, 186000, NOW())",
        (shop["radacctid"], shop["username"]))
    lst = adm.get("/subscribers").get_data(as_text=True)
    check("Rx / Tx" not in lst and 'data-c="rate"' not in lst, "the subscriber list has no Rx / Tx column")
    for who, cl in (("admin", adm), ("reseller", client(ids["reseller"]))):
        page = cl.get("/subscribers/%d" % shop_id).get_data(as_text=True)
        rj = cl.get("/subscribers/%d/rate" % shop_id)
        d = rj.get_json(silent=True) or {}
        check('data-rate-src="/subscribers/%d/rate"' % shop_id in page and "live-rate.js" in page
              and rj.status_code == 200 and d.get("online") is True and d.get("down") == 4640000 and d.get("up") == 186000,
              "%s sees the live RX / TX chart and its speed on the customer's page" % who)
    # ---- the subscriber page layout (hero with the days-left ring, grouped actions, summary numbers, tabs); every action still there
    _svp = adm.get("/subscribers/%d" % shop_id).get_data(as_text=True)
    check('class="ph-hero sv2-hero' in _svp and 'class="ph-ring' in _svp and ("days left" in _svp or "day left" in _svp or "Expired" in _svp or "Suspended" in _svp)
          and ("Valid until" in _svp or "Expired on" in _svp or "No expiry date" in _svp or "Profile is disabled" in _svp),
          "subscriber page: the hero shows the days-left ring and the expiry line")
    check(all(('<h3>%s</h3>' % g) in _svp for g in ("Billing", "Account", "Network", "More"))
          and all(w in _svp for w in ("Activation", "Add Balance", "Edit Profile", "Service Settings", "Why Refused?", "Sync", "Usage Graph", "Send Notification")),
          "subscriber page: the actions are in four groups (Billing, Account, Network, More) and none is missing")
    check('class="ph-stats sv2-stats' in _svp and all(w in _svp for w in ("<small>Balance</small>", "<small>Due</small>", "<small>Package price</small>", "<small>Used this month</small>", "<small>Online for</small>", "<small>Open tickets</small>"))
          and _svp.count('data-tab="') >= 8 and 'class="sv-tabs"' in _svp,
          "subscriber page: the six summary numbers and the section tabs are there")
    _svr = client(ids["reseller"]).get("/subscribers/%d" % shop_id).get_data(as_text=True)
    check('class="ph-hero sv2-hero' in _svr and "<small>Balance</small>" in _svr, "subscriber page: a reseller sees the same layout on their own customer")
    if other:
        check(client(ids["reseller"]).get("/subscribers/%d/rate" % other["id"]).status_code in (302, 403, 404),
              "a reseller cannot read the speed of a customer who is not theirs")

    # ---- phone menu: the empty toast box once covered the whole phone screen (top AND bottom set, z-index 100)
    # and swallowed every tap on the menu and the page
    _css = open(os.path.join(ROOT, "panel", "static", "css", "app.css"), encoding="utf-8").read()
    check(".toasts { pointer-events: none; }" in _css and ".toast { pointer-events: auto; }" in _css
          and ".toasts { top: auto; bottom:" in _css,
          "toast box never catches taps, and on phones it sits only at the bottom")
    check("body.nav-open::after" in _css and "100dvh" in _css,
          "phone menu has a real tap-catching backdrop and fits the visible screen")

    # ---- Phase 2 shell: the topbar "online" pill is ISP-wide, so never for sellers
    import re as _re3
    a_html = adm.get("/subscribers").get_data(as_text=True)
    r_cl = client(ids["reseller"])
    r_html = r_cl.get("/subscribers").get_data(as_text=True)
    check(_re3.search(r'class="live-pill".*?data-live="online">[\d,]+<', a_html, _re3.S) is not None,
          "admin topbar shows the online count straight away")
    check("live-pill" not in r_html and r_cl.get("/api/live").status_code == 403,
          "resellers get no ISP-wide online pill and /api/live refuses them")
    check("bottom-nav" in r_html and 'href="/subscribers"' in r_html, "reseller gets the phone bottom navigation")

    # ---- BTRC Report (admin only)
    import zipfile as _z2, io as _io2, re as _re2
    adm.post("/reports/btrc/settings", data={"_csrf": "ci", "btrc_division": "Chattogram", "btrc_district": "Brahmanbaria",
                                             "btrc_thana": "Nabinagar", "btrc_client_type": "", "btrc_connection_type": "",
                                             "btrc_distribution_point": "", "btrc_connectivity_type": ""})
    page = adm.get("/reports/btrc")
    check(page.status_code == 200 and "BTRC Report" in page.get_data(as_text=True), "admin opens the BTRC Report tab")
    check(res.get("/reports/btrc").status_code == 403 and res.get("/reports/btrc.xlsx").status_code == 403
          and client(ids["staff"]).get("/reports/btrc").status_code == 403, "resellers and staff cannot open or download it")
    x = adm.get("/reports/btrc.xlsx")
    sheet = _z2.ZipFile(_io2.BytesIO(x.data)).read("xl/worksheets/sheet1.xml").decode()
    def cells(row_xml):
        out = []
        for attrs, inner in _re2.findall(r"<c ([^>]*?)>(.*?)</c>", row_xml, _re2.S):
            ref = _re2.search(r'r="([A-Z]+)', attrs).group(1)
            t = _re2.findall(r"<t[^>]*>(.*?)</t>", inner) or _re2.findall(r"<v>(.*?)</v>", inner)
            out.append((ref, t[0] if t else "", 's="1"' in attrs))
        return out
    rows_x = _re2.findall(r"<row[^>]*>(.*?)</row>", sheet, _re2.S)
    head = [c[1] for c in cells(rows_x[0])]
    check(head == ["client_type", "connection_type", "client_username", "bandwidth_distribution_point", "connectivity_type",
                   "activation_date", "bandwidth_allocation", "allocated_ip", "division", "district", "thana", "address",
                   "client_mobile", "client_email", "selling_price_bdt_excluding_vat"], "Excel header matches the BTRC sample")
    by_user = {}
    for rx in rows_x[1:]:
        c = {ref: (v, date_style) for ref, v, date_style in cells(rx)}
        by_user[c["C"][0]] = c
    shop = by_user.get("uttara.shop", {})
    shop_price = float(one("SELECT price FROM user_plans WHERE user_id = %s AND plan_id = 2", (ids["reseller"],))["price"])
    check(shop and shop["A"][0] == "Home" and shop["B"][0] == "Wired" and shop["D"][0] == "NOC" and shop["E"][0] == "Shared"
          and shop["I"][0] == "Chattogram" and shop["K"][0] == "Nabinagar" and shop["G"][0] == "20"
          and abs(float(shop["O"][0]) - shop_price) < 0.01, "row values: defaults, location, Mbps and the reseller's customer price")
    shop_g = _re2.search(r'<c r="G\d+"[^>]*>.*?</c>', next((rx for rx in rows_x if ">uttara.shop<" in rx), ""), _re2.S)
    check(shop_g and "inlineStr" not in shop_g.group(0), "bandwidth_allocation is a number cell, not text")
    import mod_btrc as _mb
    check([_mb.package_mbps(r) for r in ({"plan_name": "15mb", "download_mbps": 1}, {"plan_name": "Home 10 MB"},
                                          {"plan_name": "gold", "plan_label": "512 Kbps"}, {"bandwidth_value": 1, "bandwidth_type": "Gbps"},
                                          {"plan_name": "gold", "download_mbps": 8})] == [15, 10, 0.512, 1000, 8],
          "bandwidth_allocation is the plain package speed (15mb -> 15)")
    check(shop and shop["F"][1] and 40000 < int(shop["F"][0]) < 60000, "activation_date is a real Excel date")
    check(shop and shop["H"][0].startswith("100.64."), "allocated_ip comes from the customer's latest session")
    check(len(by_user) >= 8, "everyone activated or renewed this month is in the sheet (%d)" % len(by_user))
    old = adm.get("/reports/btrc.xlsx?month=2001-01")
    old_rows = _re2.findall(r"<row ", _z2.ZipFile(_io2.BytesIO(old.data)).read("xl/worksheets/sheet1.xml").decode())
    check(len(old_rows) == 1, "a month with no activations gives only the header row")
    # ---- bKash SMS auto-renew: a forwarded "You have received" SMS renews the customer once, from a phone with a token
    import mod_bksms as _bks
    _p = _bks.parse("You have received payment Tk 500.00 from 0171XXXX583. Ref Jony Tnt. Fee Tk 0.00. Balance Tk 51,370.00. "
                   "TrxID DKM2S0CT80 at 22/11/2026 11:07")
    _p2 = _bks.parse("You have received Tk 1,250.50 from 01712345678. Fee Tk 0.00. Balance Tk 1,500.00. TrxID ABC12XYZ9 at 01/12/2026 09:05")
    check(_p and _p["amount"] == 500.0 and _p["payer"] == "0171XXXX583" and _p["ref"] == "Jony Tnt" and _p["trx"] == "DKM2S0CT80"
          and _p["paid_at"].strftime("%Y-%m-%d %H:%M") == "2026-11-22 11:07"
          and _p2 and _p2["amount"] == 1250.5 and _p2["ref"] == "" and _p2["payer"] == "01712345678"
          and _bks.parse("Your OTP is 1234") is None and _bks.parse("Cash Out Tk 500.00 to 0171. TrxID AB12CD34EF") is None,
          "bKash SMS parser reads amount, payer, reference, TrxID and time")
    run("INSERT INTO settings (skey, svalue) VALUES ('bksms_max_age_hours','0') ON DUPLICATE KEY UPDATE svalue='0'")   # old fixed-date SMS (N-03 age check off here)
    _bs = adm.post("/settings/bkash-sms", data={"_csrf": "ci", "bksms_on": "1", "bksms_senders": "bKash",
                                                "bksms_max_each": "0", "bksms_max_day": "0", "bksms_max_age_hours": "0"})
    _bs_html = adm.get("/settings/bkash-sms").get_data(as_text=True)
    _tok = _re2.search(r"/sms-in/([A-Za-z0-9_-]{20,})", _bs_html)
    _tok = _tok.group(1) if _tok else "missing"
    _anon = flask_app.test_client()
    _adm_name = one("SELECT username FROM panel_admins WHERE id = %s", (ids["admin"],))["username"]
    _a = one("SELECT * FROM subscribers WHERE created_by = %s AND status = 'active' AND plan_id IS NOT NULL ORDER BY id LIMIT 1",
             (_adm_name,))
    run("UPDATE subscribers SET balance = 0 WHERE id = %s", (_a["id"],))

    def _sms(text, sender="bKash", token=None, form=False):
        url = "/sms-in/" + (_tok if token is None else token)
        body = {"from": sender, "text": text}
        return _anon.post(url, data=body) if form else _anon.post(url, json=body)

    _t1 = "You have received payment Tk 5,000.00 from 01999000111. Ref %s. Fee Tk 0.00. Balance Tk 9,000.00. TrxID CIBK000001 at 22/11/2026 11:07"
    _r1 = _sms(_t1 % ("RN%02d" % _a["id"]))           # Reference = the subscriber ID with the prefix
    _a2 = one("SELECT * FROM subscribers WHERE id = %s", (_a["id"],))
    _pay = one("SELECT * FROM payments WHERE subscriber_id = %s ORDER BY id DESC LIMIT 1", (_a["id"],))
    _r1b = _sms(_t1 % ("rn %02d" % _a["id"]))
    _pays = one("SELECT COUNT(*) AS c FROM payments WHERE note LIKE '%%CIBK000001%%'")["c"]
    _bad = [_sms(_t1 % _a["username"], token="wrong-token").status_code, _anon.post("/sms-in", json={"text": "x"}).status_code]
    _other = _sms(_t1.replace("CIBK000001", "CIBK000002") % _a["username"], sender="Grameenphone").get_json()
    # too little to renew (sent as a form, "Rn 05" written): it goes to the balance
    _b = one("SELECT * FROM subscribers WHERE created_by = %s AND status = 'active' AND plan_id IS NOT NULL AND id <> %s "
             "ORDER BY id LIMIT 1", (_adm_name, _a["id"]))
    run("UPDATE subscribers SET balance = 0 WHERE id = %s", (_b["id"],))
    _r3 = _sms("You have received Tk 10.00 from %s. Ref Rn %02d. Fee Tk 0.00. Balance Tk 10.00. TrxID CIBK000003 at 22/11/2026 12:00"
               % (_b["phone"], _b["id"]), form=True).get_json()
    # anything but an RN-style ID in the Reference is ignored and kept nowhere: only digits, a username, the payer's own
    # registered mobile with no Reference, a masked number with other words
    _ign = [_sms(("You have received payment Tk 30.00 from %s. Ref %s. Fee Tk 0.00. Balance Tk 1.00. TrxID CIIGN0000%d at "
                  "22/11/2026 12:01") % (_b["phone"], ref, n)).get_json().get("status")
            for n, ref in enumerate((str(_b["id"]), _b["username"], "Someone Else", "arabi %d" % _b["id"]))]
    _ign.append(_sms("You have received Tk 30.00 from %s. Fee Tk 0.00. Balance Tk 1.00. TrxID CIIGN00009 at 22/11/2026 12:02"
                     % _b["phone"]).get_json().get("status"))
    _ign_kept = one("SELECT COUNT(*) AS c FROM sms_payments WHERE trx_id LIKE 'CIIGN%%'")["c"]
    _b2 = one("SELECT balance, expiry_date FROM subscribers WHERE id = %s", (_b["id"],))
    # an RN-style ID nobody has (a typing mistake) waits under Needs a match; the admin books it with one click
    _masked = _b["phone"][:4] + "XXXX" + _b["phone"][-3:]
    _r4 = _sms("You have received payment Tk 20.00 from %s. Ref RN999999. Fee Tk 0.00. Balance Tk 1.00. TrxID CIBK000004 "
               "at 22/11/2026 12:05" % _masked).get_json()
    _row4 = one("SELECT * FROM sms_payments WHERE trx_id = 'CIBK000004'")
    _old_link = adm.get("/settings/bkash-sms?show=unmatched")
    _un_html = adm.get("/bkash-sms-payments?status=unmatched&from=2026-01-01&to=2027-12-31").get_data(as_text=True)    # the list shows 30 days by default: a fixed 2026 SMS date fell out of it on 23 Dec 2026
    _ap = adm.post("/settings/bkash-sms/%d/apply" % _row4["id"], data={"_csrf": "ci", "username": _b["username"]})
    _ap2 = adm.post("/settings/bkash-sms/%d/apply" % _row4["id"], data={"_csrf": "ci", "username": _b["username"]})
    _b3 = one("SELECT balance FROM subscribers WHERE id = %s", (_b["id"],))
    # a bKash Merchant / Payment account SMS ("received payment of Tk", no payer number) is read the same way, from the Reference
    _pm = _bks.parse("You have received payment of Tk 10.00. Ref RN4014. Fee Tk 0.00. Balance Tk 35,095.00. TrxID DLB1OUGKFV "
                     "at 11/12/2026 18:08")
    _rm = _sms("You have received payment of Tk 10.00. Ref RN%02d. Fee Tk 0.00. Balance Tk 35,095.00. TrxID CIBKM00001 at "
               "11/12/2026 18:08" % _b["id"]).get_json()
    _bm = one("SELECT balance FROM subscribers WHERE id = %s", (_b["id"],))
    _rowm = one("SELECT payer, status FROM sms_payments WHERE trx_id = 'CIBKM00001'")
    _rm_noref = _sms("You have received payment of Tk 10.00. Fee Tk 0.00. Balance Tk 1.00. TrxID CIBKM00002 at 11/12/2026 18:09").get_json()
    check(_pm and _pm["amount"] == 10.0 and _pm["payer"] == "" and _pm["ref"] == "RN4014" and _pm["trx"] == "DLB1OUGKFV"
          and _pm["paid_at"].strftime("%Y-%m-%d %H:%M") == "2026-12-11 18:08"
          and _rm.get("status") == "balance" and abs(float(_bm["balance"]) - float(_b3["balance"]) - 10) < 0.01
          and _rowm and _rowm["payer"] == "" and _rowm["status"] == "balance"
          and _rm_noref.get("status") == "ignored" and not one("SELECT id FROM sms_payments WHERE trx_id = 'CIBKM00002'"),
          "bKash Merchant / Payment SMS (received payment of Tk 10.00, no payer number) is booked from the Reference "
          + repr((_pm, _rm, _rowm, _rm_noref)))
    # the prefix mistyped (RM2757 for RN2757): waits under Needs a match with that customer filled in; one click books it
    _near_cases = {r: [n for _w, n in _bks.near_codes(r, "RN")] for r in
                   ("RM2757", "rm 2757", "NR2757", "RN-2757", "RN.2757", "EN2757", "RN2757", "rn 2757", "Rs 500", "Tk 500",
                    "arabi 4354", "Ayat", "2757", "RNN2757", "M2757", "XY2757")}
    _bal_t0 = float(one("SELECT balance FROM subscribers WHERE id = %s", (_b["id"],))["balance"])
    _rt = _sms("You have received payment of Tk 15.00. Ref RM%02d. Fee Tk 0.00. Balance Tk 1.00. TrxID CIBKT00001 at 11/12/2026 19:24"
               % _b["id"]).get_json()
    _rowt = one("SELECT * FROM sms_payments WHERE trx_id = 'CIBKT00001'")
    _bal_t1 = float(one("SELECT balance FROM subscribers WHERE id = %s", (_b["id"],))["balance"])
    _ut_html = adm.get("/bkash-sms-payments?status=unmatched&q=CIBKT00001&from=2026-01-01&to=2027-12-31").get_data(as_text=True)
    _rt_none = _sms("You have received payment of Tk 15.00. Ref RM999998. Fee Tk 0.00. Balance Tk 1.00. TrxID CIBKT00002 at "
                    "11/12/2026 19:25").get_json()
    _rowt2 = one("SELECT * FROM sms_payments WHERE trx_id = 'CIBKT00002'")
    _apt = adm.post("/settings/bkash-sms/%d/apply" % (_rowt or {}).get("id", 0), data={"_csrf": "ci", "username": _b["username"]})
    _bal_t2 = float(one("SELECT balance FROM subscribers WHERE id = %s", (_b["id"],))["balance"])
    check(_near_cases["RM2757"] == [2757] and _near_cases["rm 2757"] == [2757] and _near_cases["NR2757"] == [2757]
          and _near_cases["RN-2757"] == [2757] and _near_cases["RN.2757"] == [2757] and _near_cases["EN2757"] == [2757]
          and all(_near_cases[k] == [] for k in ("RN2757", "rn 2757", "Rs 500", "Tk 500", "arabi 4354", "Ayat", "2757", "RNN2757",
                                                 "M2757", "XY2757"))
          and _rt.get("status") == "unmatched" and _rowt and _rowt["subscriber_id"] == _b["id"]
          and ("looks like RN%02d" % _b["id"]) in (_rowt["message"] or "") and abs(_bal_t1 - _bal_t0) < 0.01
          and ('value="%s"' % _b["username"]) in _ut_html and "Book for this customer" in _ut_html
          and _rt_none.get("status") == "unmatched" and _rowt2 and _rowt2["subscriber_id"] is None and "no customer has that ID" in _rowt2["message"]
          and _apt.status_code == 302 and abs(_bal_t2 - _bal_t0 - 15) < 0.01
          and one("SELECT status FROM sms_payments WHERE trx_id = 'CIBKT00001'")["status"] == "balance",
          "bKash SMS: a mistyped ID (RM / NR / EN / RN- for RN) waits under Needs a match with the customer filled in, is never "
          "booked by itself, and one click books it; Rs / Tk amounts and plain words are not taken for IDs "
          + repr((_near_cases, _rt, (_rowt or {}).get("message"), _rt_none)))
    # a reseller's customer (owner's rule, 2026-12-25): the money goes into the customer's account only; the reseller gets
    # what is left of the price after their package cost, as profit
    _rsub = one("SELECT s.* FROM subscribers s JOIN user_plans up ON up.plan_id = s.plan_id AND up.user_id = %s "
                "WHERE s.created_by = %s AND s.status = 'active' ORDER BY s.id LIMIT 1", (ids["reseller"], _res_name))
    _rbal0 = float(one("SELECT balance FROM panel_admins WHERE id = %s", (ids["reseller"],))["balance"])
    _cost = float(one("SELECT price FROM user_plans WHERE user_id = %s AND plan_id = %s", (ids["reseller"], _rsub["plan_id"]))["price"])
    _rs_price = float(one("SELECT " + __import__("db").CUSTOMER_PRICE + " AS p FROM subscribers s WHERE s.id = %s", (_rsub["id"],))["p"])
    _r5 = _sms(_t1.replace("CIBK000001", "CIBK000005") % ("Rn%02d bill" % _rsub["id"])).get_json()   # words around it are fine
    _rbal1 = float(one("SELECT balance FROM panel_admins WHERE id = %s", (ids["reseller"],))["balance"])
    _res_page = client(ids["reseller"]).get("/settings/bkash-sms").status_code
    _pc = flask_app.test_client()
    with _pc.session_transaction() as _ps:
        _ps["cid"] = ids["portal_sub"]
    _portal_html = _pc.get("/portal").get_data(as_text=True)
    check(_bs.status_code == 302 and _tok != "missing" and _r1.get_json().get("status") == "renewed"
          and _a2["expiry_date"] > (_a["expiry_date"] or date.today()) and _pay and _pay["method"] == "bKash"
          and abs(float(_a2["balance"]) - (5000 - float(_pay["amount"]))) < 0.01
          and _r1b.get_json().get("status") == "duplicate" and _pays == 1 and _bad == [403, 403]
          and _other.get("status") == "ignored" and not one("SELECT id FROM sms_payments WHERE trx_id = 'CIBK000002'")
          and _r3.get("status") == "balance" and abs(float(_b2["balance"]) - 10) < 0.01 and _b2["expiry_date"] == _b["expiry_date"]
          and _ign == ["ignored"] * 5 and _ign_kept == 0
          and _r4.get("status") == "unmatched" and _row4["subscriber_id"] is None and "Book for this customer" in _un_html
          and "RN999999" in _row4["message"]
          and _ap.status_code == 302 and abs(float(_b3["balance"]) - 30) < 0.01
          and one("SELECT status FROM sms_payments WHERE id = %s", (_row4["id"],))["status"] == "balance"
          and _r5.get("status") == "renewed" and abs((_rbal1 - _rbal0) - (_rs_price - _cost)) < 0.01
          and _res_page == 403 and 'href="/settings/bkash-sms"' in _bs_html
          and one("SELECT username FROM sms_payments WHERE trx_id = 'CIBK000001'")["username"] == _a["username"]
          and ('Subscriber ID</dt><dd class="mono sid">RN%02d<' % ids["portal_sub"]) in _portal_html
          and all(k in _portal_html for k in ('class="ph-hero', 'class="ph-ring', 'data-copy-text="RN%02d"' % ids["portal_sub"],
                                               ">Connection<", ">My package<", ">Billing<", ">My account<", "Next bill",
                                               "Customer since", 'data-tab="account"', "data-lr-down", "data-pp-photo")),
          "bKash SMS auto-renew: renews only from an RN01-style ID in the reference (any case, one space), each TrxID once, "
          "only with the token and from bKash; small payments go to the balance; a wrong RN ID waits for one click; "
          "anything else is ignored and not kept; a reseller's customer credits the reseller "
          "(%s %s %s %s %s %s)" % (_r1.get_json(), _r3, _ign, _r4, _r5, (_rbal1 - _rbal0, 5000 - _cost)))
    # ---- Accounting > bKash SMS Payments: the list moved out of Settings; resellers see only their own customers' payments
    _sp_adm = adm.get("/bkash-sms-payments?from=2026-01-01&to=2027-12-31").get_data(as_text=True)
    _sp_set = adm.get("/settings/bkash-sms").get_data(as_text=True)
    _rc2 = client(ids["reseller"])
    _sp_res = _rc2.get("/bkash-sms-payments?from=2026-01-01&to=2027-12-31")
    _sp_res_html = _sp_res.get_data(as_text=True)
    _sp_menu = side_menu(_rc2.get("/").get_data(as_text=True))
    _sp_adm_menu = side_menu(adm.get("/").get_data(as_text=True))
    _sp_csv = adm.get("/bkash-sms-payments.csv?from=2026-01-01&to=2027-12-31").get_data(as_text=True)
    _sp_res_csv = _rc2.get("/bkash-sms-payments.csv?from=2026-01-01&to=2027-12-31").status_code
    _rs_book = _rc2.post("/settings/bkash-sms/%d/ignore" % _row4["id"], data={"_csrf": "ci"}).status_code
    run("INSERT INTO role_funcs (role, fkey, allowed) VALUES ('reseller', 'bks.module', 0) ON DUPLICATE KEY UPDATE allowed = 0")
    _sp_off = client(ids["reseller"]).get("/bkash-sms-payments").status_code
    run("DELETE FROM role_funcs WHERE role = 'reseller' AND fkey = 'bks.module'")
    _acct = _sp_adm_menu.split('data-key="acct"', 1)[-1].split("</details>", 1)[0]
    check(_old_link.status_code == 302 and "/bkash-sms-payments?status=unmatched" in _old_link.headers.get("Location", "")
          and "CIBK000001" in _sp_adm and "CIBK000005" in _sp_adm and "Received payments</h2>" not in _sp_set
          and 'href="/bkash-sms-payments"' in _sp_set and "CIBK000001" in _sp_csv
          and _acct.find('href="/bkash-payments"') < _acct.find('href="/bkash-sms-payments"') and _acct.find('href="/bkash-payments"') >= 0
          and _sp_res.status_code == 200 and "CIBK000005" in _sp_res_html and "CIBK000001" not in _sp_res_html
          and "CIBK000004" not in _sp_res_html and "CIBK000003" not in _sp_res_html and "Book for this customer" not in _sp_res_html
          and 'href="/bkash-sms-payments"' in _sp_menu and _sp_res_csv == 403 and _rs_book == 403 and _sp_off == 403,
          "bKash SMS Payments under Accounting (after bKash Payments): staff see all and book the unmatched; a reseller sees "
          "only their own customers' payments, cannot book or export without the ticks, and loses it when unticked")
    # ---- USB GSM modem (SIM800C): PDU decoding, long SMS in parts, the service books bKash SMS, the page shows its state
    import gsmlib as _G
    import gsmd as _gd

    def _pack7(septs, fill=0):
        bits = 0
        for k, sv in enumerate(septs):
            bits |= sv << (fill + 7 * k)
        return bits.to_bytes((fill + 7 * len(septs) + 7) // 8, "little")

    def _pdu(text, sender="bKash", udh=b"", ucs2=False):
        sa = _pack7([_G.GSM7.index(ch) for ch in sender])
        head = "00" + "%02X" % (0x04 | (0x40 if udh else 0)) + "%02X" % ((len(sender) * 7 + 3) // 4) + "D0" + sa.hex()
        head += "00" + ("08" if ucs2 else "00") + "62112211700000"
        if ucs2:
            ud = udh + text.encode("utf-16-be")
            return (head + "%02X" % len(ud) + ud.hex()).upper()
        fill = (7 - (len(udh) * 8) % 7) % 7 if udh else 0
        body = _pack7([_G.GSM7.index(ch) for ch in text], len(udh) * 8 + fill)
        ud = bytes(a | b for a, b in zip(udh + bytes(len(body) - len(udh)), body))
        return (head + "%02X" % ((len(udh) * 8 + fill) // 7 + len(text)) + ud.hex()).upper()

    _classic = _G.decode_pdu("07911326040000F0040B911346610089F60000208062917314080CC8F71D14969741F977FD07")
    _gb = one("SELECT * FROM subscribers WHERE created_by = %s AND status = 'active' AND plan_id IS NOT NULL ORDER BY id DESC LIMIT 1",
              (_adm_name,))
    run("UPDATE subscribers SET balance = 0 WHERE id = %s", (_gb["id"],))
    _long = ("You have received payment Tk 5,000.00 from 01999000222. Ref RN%02d. Fee Tk 0.00. Balance Tk 9,000.00. "
             "TrxID CIGSM00001 at 22/11/2026 11:07" % _gb["id"])
    _half = len(_long) // 2
    _pa = _pdu(_long[:_half], udh=bytes([5, 0, 3, 77, 2, 1]))
    _pb = _pdu(_long[_half:], udh=bytes([5, 0, 3, 77, 2, 2]))
    _bn = _pdu("আপনার বিকাশ কোড 123456", ucs2=True)
    _lone = _pdu("part one of three that never completes", udh=bytes([5, 0, 3, 9, 3, 1]))
    _dp = [_G.decode_pdu(x) for x in (_pa, _pb, _bn)]
    _cm = _G.parse_cmgl(["+CMGL: 3,0,,40", _pa, "+CMGL: 4,0,,41", _pb, "", "OK"])

    class _FakeModem:
        def __init__(self, port, baud):
            self.port, self.deleted, self.closed = port, [], False
            self.box = {3: _pa, 4: _pb, 5: _bn, 6: _lone, 7: "0001000B911346610089F60000"}   # 7 = a sent copy
        def setup(self): pass
        def close(self): self.closed = True
        def status(self):
            return {"model": "SIM800C", "sim": "READY", "operator": "CI Mobile", "signal": 20, "registered": "home"}
        def messages(self): return sorted(self.box.items())
        def delete(self, idx):
            self.deleted.append(idx); self.box.pop(idx, None); return True
        def refuse_calls(self): return True
        def hang_up(self): raise AssertionError("not needed: the modem refuses calls itself")

    # incoming calls are off: SIM800 refuses them itself; on another modem a ringing call is hung up, a call we made is not
    def _calls(answers):
        m, sent = _G.Modem.__new__(_G.Modem), []
        m.cmd = lambda line, timeout=5: (sent.append(line), answers.get(line, (False, ["ERROR"])))[1]
        return m.refuse_calls(), m.hang_up(), sent
    _ring = {"AT+CLCC": (True, ['+CLCC: 1,1,4,0,0,"01711000000",129'])}
    check(_calls({"AT+GSMBUSY=1": (True, [])})[0] is True
          and _calls(dict(_ring, **{"AT+CHUP": (True, [])})) == (False, True, ["AT+GSMBUSY=1", "AT+CLCC", "AT+CHUP"])
          and _calls(dict(_ring, ATH=(True, [])))[1:] == (True, ["AT+GSMBUSY=1", "AT+CLCC", "AT+CHUP", "ATH"])
          and _calls({"AT+CLCC": (True, [])})[1] is False and _calls({"AT+CLCC": (True, ["+CLCC: 1,0,3,0,0"])})[1] is False,
          "GSM modem: incoming calls are refused by the modem, or hung up when it cannot")

    class _RingModem(_FakeModem):
        def __init__(self, port, baud):
            _FakeModem.__init__(self, port, baud)
            self.box = {}
        def refuse_calls(self): return False
        def hang_up(self): return True
    run("INSERT INTO settings (skey, svalue) VALUES ('gsm_on', '1') ON DUPLICATE KEY UPDATE svalue = '1'")
    _rsv = _gd.Service(flask_app, opener=_RingModem, finder=lambda b: "/dev/ci-modem")
    _rsv.tick()
    _G.write_state(dict(_rsv.state))
    check(_rsv.state["connected"] and _rsv.state["calls_ended"] == 1
          and "Incoming calls</dt><dd>Off · 1 ended" in adm.get("/settings/bkash-sms").get_data(as_text=True),
          "GSM modem service: ends calls on a modem that cannot refuse them, and the page shows Incoming calls: Off")

    _made = []
    _gs = adm.post("/settings/bkash-sms", data={"_csrf": "ci", "part": "gsm", "gsm_on": "1", "gsm_port": "auto", "gsm_baud": "115200"})
    _gbad = adm.post("/settings/bkash-sms", data={"_csrf": "ci", "part": "gsm", "gsm_on": "1", "gsm_port": "/dev/../etc/passwd"})
    _port_kept = one("SELECT svalue FROM settings WHERE skey = 'gsm_port'")["svalue"]
    _svc = _gd.Service(flask_app, opener=lambda p, b: _made.append(_FakeModem(p, b)) or _made[-1], finder=lambda b: "/dev/ci-modem")
    _wait = _svc.tick()
    _fm = _made[0] if _made else None
    _gpay = one("SELECT * FROM sms_payments WHERE trx_id = 'CIGSM00001'")
    _gb2 = one("SELECT expiry_date FROM subscribers WHERE id = %s", (_gb["id"],))
    _inbox = run_q("SELECT sender, text, result FROM gsm_inbox WHERE text NOT LIKE 'CI sample%%' ORDER BY id")
    _st1 = dict(_svc.state)
    _G.write_state(_st1)
    _gpage = adm.get("/settings/bkash-sms").get_data(as_text=True)
    _glog = adm.get("/logs/modem-sms").get_data(as_text=True)          # the SMS themselves are under Logs now
    _rc_file = adm.post("/settings/bkash-sms/modem/reconnect", data={"_csrf": "ci"})
    _reconn = os.path.exists(_G.RECONNECT_FILE)
    _svc.tick()
    _reopened = len(_made) == 2 and _made[0].closed and not os.path.exists(_G.RECONNECT_FILE)
    _rs_rc = client(ids["reseller"]).post("/settings/bkash-sms/modem/reconnect", data={"_csrf": "ci"}).status_code
    run("UPDATE settings SET svalue = '0' WHERE skey = 'gsm_on'")
    _off_wait = _svc.tick()
    check(len(_G.GSM7) == 128 and _classic and _classic["sender"] == "+31641600986" and _classic["text"] == "How are you?"
          and _dp[0]["sender"] == "bKash" and _dp[0]["part"] == (77, 2, 1) and _dp[0]["text"] + _dp[1]["text"] == _long
          and _dp[2]["text"] == "আপনার বিকাশ কোড 123456" and _dp[0]["time"].strftime("%Y-%m-%d %H:%M") == "2026-11-22 11:07"
          and _cm == [(3, _pa), (4, _pb)],
          "GSM modem: SMS PDUs decode (GSM alphabet, Bangla, long SMS parts, alphanumeric sender)")
    check(_gs.status_code == 302 and _gbad.status_code == 302 and _port_kept == "auto" and _wait == _gd.POLL and _fm
          and _fm.port == "/dev/ci-modem" and sorted(_fm.deleted) == [3, 4, 5, 7] and 6 in _fm.box
          and _gpay and _gpay["source"] == "modem" and _gpay["status"] == "renewed" and _gpay["username"] == _gb["username"]
          and _gb2["expiry_date"] > (_gb["expiry_date"] or date.today())
          and len(_inbox) == 2 and {r["text"]: r["result"] for r in _inbox}.get(_long) == "renewed"
          and {r["text"]: r["result"] for r in _inbox}.get("আপনার বিকাশ কোড 123456", "").startswith("ignored")
          and _st1["connected"] and _st1["sms_read"] == 2 and _st1["operator"] == "CI Mobile"
          and "Connected" in _gpage and "CI Mobile" in _gpage and "SIM800C" in _gpage and "SMS on the modem" not in _gpage
          and "আপনার বিকাশ কোড" not in _gpage and "আপনার বিকাশ কোড" in _glog and "Logs &gt; Modem SMS log" in _gpage
          and _rc_file.status_code == 302 and _reconn and _reopened and _rs_rc == 403
          and _off_wait == _gd.IDLE and not _svc.state["connected"],
          "GSM modem service: books a bKash SMS that came in two parts, keeps every SMS for the admin, deletes them from the "
          "SIM, waits for missing parts, reconnects on request, and the page shows Connected, network and signal (%s %s)"
          % (_fm.deleted if _fm else None, _svc.state.get("error")))
    # ---- Modem SMS log: kept 180 days, its own page with date, Trx ID / text and result filters; office admins only
    run("INSERT INTO gsm_inbox (sender, text, result, received_at) VALUES "
        "('bKash', 'CI log new. TrxID CILOG0001 at today', 'renewed', NOW()), "
        "('bKash', 'CI log old. TrxID CILOG0002 at 100 days', 'ignored: not a bKash received-payment SMS', NOW() - INTERVAL 100 DAY)")
    _lg_all = adm.get("/logs/modem-sms").get_data(as_text=True)
    _lg_trx = adm.get("/logs/modem-sms?q=cilog0001").get_data(as_text=True)
    _lg_old = adm.get("/logs/modem-sms?from=%s&q=CI+log" % (date.today() - timedelta(days=120)).isoformat()).get_data(as_text=True)
    _lg_ign = adm.get("/logs/modem-sms?from=%s&result=ignored&q=CI+log" % (date.today() - timedelta(days=120)).isoformat()).get_data(as_text=True)
    _lg_res = client(ids["reseller"]).get("/logs/modem-sms").status_code
    _lg_redir = adm.get("/settings/bkash-sms/modem-log?q=CILOG0001")          # the first address still works
    _lg_menu_adm = _re2.search(r'href="/logs/modem-sms"[^>]*>[^<]*Modem SMS log', _lg_all) is not None
    _lg_menu_stf = "/logs/modem-sms" in client(ids["staff"]).get("/").get_data(as_text=True)
    _lg_staff = client(ids["staff"]).get("/logs/modem-sms").status_code
    _pa = _bks.parse("You have received payment Tk 1,500.00 . Ref Ayat. Fee Tk 0.00. Balance Tk 30,485.00. TrxID DLB0OSUBRK at 11/12/2026 17:45")
    _lg_set = adm.get("/settings/bkash-sms").get_data(as_text=True)
    run("DELETE FROM gsm_inbox WHERE text LIKE 'CI log %%'")
    _gsrc = open(os.path.join(ROOT, "panel", "gsmd.py"), encoding="utf-8").read()
    import gsmlib as _gl
    check(_gl.KEEP_DAYS == 180 and "INTERVAL %s DAY\", (gsmlib.KEEP_DAYS,)" in _gsrc and "INTERVAL 7 DAY" not in _gsrc
          and "CILOG0001" in _lg_all and "CILOG0002" not in _lg_all
          and "CILOG0001" in _lg_trx and "CILOG0002" not in _lg_trx
          and "CILOG0001" in _lg_old and "CILOG0002" in _lg_old
          and "CILOG0002" in _lg_ign and "CILOG0001" not in _lg_ign
          and _lg_res == 403 and "kept 180 days" in _lg_set and "SMS on the modem" not in _lg_set and "CILOG0001" not in _lg_set
          and _lg_redir.status_code == 302 and "/logs/modem-sms?q=CILOG0001" in _lg_redir.headers.get("Location", "")
          and _lg_menu_adm and not _lg_menu_stf and _lg_staff in (302, 403)
          and _pa and _pa["amount"] == 1500.0 and _pa["ref"] == "Ayat" and _pa["trx"] == "DLB0OSUBRK" and _pa["payer"] == "",
          "Modem SMS log: under Logs in the sidebar (administrators only), kept 180 days; filters by date (last 30 days by "
          "default), Trx ID / text and result; the old Settings address redirects; 'Tk 1,500.00 . Ref' (space before the "
          "full stop) is read " + repr((_lg_res, _lg_staff, _lg_menu_adm, _lg_menu_stf, _pa)))
    # ---- the USB GSM modem as the SMS gateway: encoding, the service sends the outbox, the HTTP sender leaves it alone
    def _as_deliver(pdu):
        b = bytes.fromhex(pdu)
        tp = b[1:]
        n = (tp[2] + 1) // 2
        rest = tp[4 + n:]
        return (bytes([0, 0x04 | (tp[0] & 0x40)]) + tp[2:4 + n] + rest[:2] + bytes.fromhex("62112211700000") + rest[2:]).hex()

    _known = _G.encode_sms("+46708251358", "hellohello")
    _lt = "Dear customer, " * 25 + "{ok}"
    _lp = [_G.decode_pdu(_as_deliver(x)) for x, _ in _G.encode_sms("8801711000000", _lt, 5)]
    _bt = "প্রিয় গ্রাহক, আপনার বিল ৫০০ টাকা। " * 6
    _bp = [_G.decode_pdu(_as_deliver(x)) for x, _ in _G.encode_sms("01711000000", _bt, 6)]
    check(_known == [("0001000B916407281553F800000AE8329BFD4697D9EC37", 22)]
          and "".join(p["text"] for p in _lp) == _lt and all(p["part"][1] == len(_lp) > 1 for p in _lp)
          and "".join(p["text"] for p in _bp) == _bt and len(_bp) > 1 and _bp[0]["sender"] == "01711000000"
          and _lp[0]["sender"] == "+8801711000000",
          "GSM modem: outgoing SMS encode (GSM alphabet, Bangla, long SMS in joined parts, local and international numbers)")

    class _SendModem(_FakeModem):
        def __init__(self, port, baud):
            _FakeModem.__init__(self, port, baud)
            self.box, self.sent = {}, []
        def send_sms(self, to, text, cc="880"):
            if to.endswith("000000000"):
                raise _G.ModemError("the network refused the SMS: 500")
            self.sent.append((to, text, cc))

    run("UPDATE settings SET svalue = '1' WHERE skey = 'gsm_on'")
    _sv = adm.post("/settings/sms", data={"_csrf": "ci", "sms_via": "modem", "sms_url": "", "sms_method": "GET",
                                          "sms_number_format": "intl", "sms_country_code": "880", "sms_rate": "60"})
    run("UPDATE outbox SET status = 'sent' WHERE channel = 'sms' AND status = 'pending'")
    for _to in ("8801711000001", "8801000000000", "8801711000003"):
        run("INSERT INTO outbox (channel, to_addr, body, created_by) VALUES ('sms', %s, %s, 'ci')", (_to, "CI modem " + _to))
    import sender as _sender
    _sc = db.connect()
    with _sc.cursor() as _cur:
        _http_sent = _sender.work(_sc, _cur, db.load_settings(_cur))
    _sc.close()
    _made2 = []
    _svc2 = _gd.Service(flask_app, opener=lambda p, b: _made2.append(_SendModem(p, b)) or _made2[-1], finder=lambda b: "/dev/ci-modem")
    _svc2.tick()
    _ob = {r["to_addr"]: r for r in run_q("SELECT to_addr, status, tries, error FROM outbox WHERE body LIKE 'CI modem%%'")}
    _svc2.tick()
    _ob2 = {r["to_addr"]: r for r in run_q("SELECT to_addr, status, tries FROM outbox WHERE body LIKE 'CI modem%%'")}
    _G.write_state(dict(_svc2.state))
    _sms_page = adm.get("/settings/sms").get_data(as_text=True)
    _tq = adm.post("/settings/sms/test", data={"_csrf": "ci", "to": "01711000009"})
    _queued = one("SELECT COUNT(*) AS c FROM outbox WHERE channel = 'sms' AND status = 'pending' AND body = 'Test message from your ISP panel.'")["c"]
    _compose = adm.get("/messages/sms").get_data(as_text=True) if any(r.rule == "/messages/sms" for r in flask_app.url_map.iter_rules()) else ""
    run("UPDATE settings SET svalue = 'http' WHERE skey = 'sms_via'")
    run("UPDATE settings SET svalue = '0' WHERE skey = 'gsm_on'")
    _sm = _made2[0] if _made2 else None
    check(_sv.status_code == 302 and _http_sent == 0 and _sm and len(_sm.sent) == 2
          and _ob["8801711000001"]["status"] == "sent" and _ob["8801000000000"]["status"] == "pending"
          and _ob["8801000000000"]["tries"] == 1 and _ob["8801000000000"]["error"].startswith("Modem:")
          and _ob["8801711000003"]["status"] == "pending" and _ob2["8801711000003"]["status"] == "sent"
          and _ob2["8801000000000"]["tries"] == 2
          and _svc2.state.get("sms_sent") == 2
          and "Send SMS through" in _sms_page and "Modem connected" in _sms_page and _tq.status_code == 302 and _queued == 1,
          "USB GSM modem as the SMS gateway: the service sends the waiting customer SMS (2 a round), retries a refused one, "
          "the HTTP sender leaves them alone, and Settings > SMS shows the modem (%s %s)"
          % (_sm.sent if _sm else None, {k: (v["status"], v["tries"]) for k, v in _ob.items()}))

    # ---- Payments > Filter: whose customers paid (Own / a type / one person of that type)
    _adm = client(ids["admin"])
    _rs_name = one("SELECT username FROM panel_admins WHERE id = %s", (ids["reseller"],))["username"]
    _rs_cust = one("SELECT id, username FROM subscribers WHERE created_by = %s ORDER BY id LIMIT 1", (_rs_name,))
    _own_cust = one("SELECT id, username FROM subscribers WHERE created_by NOT IN (SELECT username FROM panel_admins "
                    "WHERE role IN ('reseller', 'subreseller', 'retailer')) ORDER BY id LIMIT 1")
    for _c in (_rs_cust, _own_cust):
        run("INSERT INTO payments (subscriber_id, username, amount, days_added, method, note, received_by) "
            "VALUES (%s, %s, 11, 0, 'cash', 'ci-pf', 'admin')", (_c["id"], _c["username"]))
    _pf_res = _adm.get("/payments?q=ci-pf&ptype=reseller&owner=%s" % _rs_name).get_data(as_text=True)
    _pf_type = _adm.get("/payments?q=ci-pf&ptype=reseller").get_data(as_text=True)
    _pf_own = _adm.get("/payments?q=ci-pf&ptype=own").get_data(as_text=True)
    _pf_wrong = _adm.get("/payments?q=ci-pf&ptype=retailer&owner=%s" % _rs_name).get_data(as_text=True)
    _pf_all = _adm.get("/payments").get_data(as_text=True)
    _ub = lambda u: '<b class="mono">%s</b>' % u
    check(_ub(_rs_cust["username"]) in _pf_res and _ub(_own_cust["username"]) not in _pf_res
          and _ub(_rs_cust["username"]) in _pf_type and _ub(_own_cust["username"]) not in _pf_type
          and _ub(_own_cust["username"]) in _pf_own and _ub(_rs_cust["username"]) not in _pf_own
          and "No payments found" in _pf_wrong
          and 'id="payf-dlg"' in _pf_all and 'data-follows="ptype"' in _pf_all and 'data-tier="reseller"' in _pf_all
          and "data-copy-url" in _pf_all and 'class="f-count"' in _pf_res,
          "Payments filter: Profile Type (own / reseller / one reseller) shows only those customers' payments")
    run("DELETE FROM payments WHERE note = 'ci-pf'")

    # ---- Accounting > Cashflow: income and expenses in one book, reseller balance topups as User Payment
    _menu = side_menu(_adm.get("/").get_data(as_text=True))
    _r1 = _adm.post("/cashflow/save", data={"_csrf": "ci", "kind": "income", "spent_on": date.today().isoformat(),
                                            "category": "Installation fee", "amount": "1234.50", "profile": _rs_name,
                                            "method": "cash", "note": "ci-cf income"})
    _adm.post("/cashflow/save", data={"_csrf": "ci", "kind": "expense", "spent_on": date.today().isoformat(),
                                      "category": "CI Generator fuel", "amount": "300", "method": "cash", "note": "ci-cf expense"})
    _bad = _adm.post("/cashflow/save", data={"_csrf": "ci", "kind": "income", "category": "X", "amount": "5", "profile": "nobody-here"})
    _inc = one("SELECT * FROM expenses WHERE note = 'ci-cf income'")
    _exp = one("SELECT * FROM expenses WHERE note = 'ci-cf expense'")
    _newcat = one("SELECT id FROM cashflow_categories WHERE kind = 'expense' AND name = 'CI Generator fuel'")
    run("INSERT INTO user_ledger (user_id, amount, balance_after, method, note, created_by) VALUES (%s, 777, 777, 'cash', 'ci-cf top', 'admin')",
        (ids["reseller"],))
    _top = one("SELECT id FROM user_ledger WHERE note = 'ci-cf top'")["id"]
    run("INSERT INTO user_ledger (user_id, amount, balance_after, method, note, created_by) VALUES (%s, 55, 55, 'transfer', 'ci-cf move', %s)",
        (ids["subreseller"], _rs_name))
    _move = one("SELECT id FROM user_ledger WHERE note = 'ci-cf move'")["id"]
    _cf = _adm.get("/cashflow").get_data(as_text=True)
    _cf_exp = _adm.get("/cashflow?type=expense").get_data(as_text=True)
    _cf_cat = _adm.get("/cashflow?type=income&category=User+Payment").get_data(as_text=True)
    _csv = _adm.get("/cashflow.csv").get_data(as_text=True)
    _xl = _adm.get("/cashflow.xlsx")
    _old = _adm.get("/expenses")
    _cats = _adm.get("/cashflow/categories").get_data(as_text=True)
    _del_used = _adm.post("/cashflow/categories/%d/delete" % _newcat["id"], data={"_csrf": "ci"}) if _newcat else None
    _still = one("SELECT id FROM cashflow_categories WHERE id = %s", (_newcat["id"],)) if _newcat else None
    _adm.post("/cashflow/categories/save", data={"_csrf": "ci", "id": str(_newcat["id"]) if _newcat else "", "kind": "expense",
                                                 "name": "CI Diesel"})
    _renamed = one("SELECT category FROM expenses WHERE id = %s", (_exp["id"],))["category"] if _exp else ""
    _sum = _adm.get("/accounting/summary")
    _up = one("SELECT id FROM cashflow_categories WHERE kind = 'income' AND name = 'User Payment'")
    _up_ren = _adm.post("/cashflow/categories/save", data={"_csrf": "ci", "id": str(_up["id"]), "kind": "income", "name": "CI Topups"}) if _up else None
    _up_del = _adm.post("/cashflow/categories/%d/delete" % _up["id"], data={"_csrf": "ci"}) if _up else None
    _up_kept = one("SELECT name FROM cashflow_categories WHERE id = %s", (_up["id"],)) if _up else None
    check(_r1.status_code == 302 and _inc and _inc["kind"] == "income" and _inc["profile"] == _rs_name
          and _exp and _exp["kind"] == "expense" and _newcat and not one("SELECT id FROM expenses WHERE category = 'X'")
          and _bad.status_code == 302
          and 'href="/cashflow"' in _menu and 'href="/expenses"' not in _menu
          and "CF%d" % _inc["id"] in _cf and "CF%d" % _exp["id"] in _cf and "TOP%d" % _top in _cf and "TOP%d" % _move not in _cf
          and "User Balance Topup" in _cf and 'id="cff-dlg"' in _cf and 'id="cf-dlg"' in _cf and "data-compact-for" in _cf
          and "CF%d" % _exp["id"] in _cf_exp and "CF%d" % _inc["id"] not in _cf_exp and "TOP%d" % _top not in _cf_exp
          and "TOP%d" % _top in _cf_cat and "CF%d" % _inc["id"] not in _cf_cat
          and "ci-cf income" in _csv and "User Balance Topup" in _csv and _xl.status_code == 200 and _xl.data[:2] == b"PK"
          and _old.status_code == 302 and "/cashflow?type=expense" in _old.headers.get("Location", "")
          and "CI Generator fuel" in _cats and _still and _renamed == "CI Diesel" and _sum.status_code == 200
          and _up_ren.status_code == 302 and _up_del.status_code == 302 and _up_kept and _up_kept["name"] == "User Payment",
          "Cashflow: income and expense entries, reseller balance topups as User Payment (not seller-to-seller moves), "
          "filters, export, categories (in use cannot be deleted; a rename follows on the entries)")
    _rc = client(ids["reseller"])
    check(_rc.get("/cashflow").status_code == 403 and _rc.post("/cashflow/save", data={"_csrf": "ci", "kind": "income",
          "category": "X", "amount": "5"}).status_code == 403, "resellers never open the company's Cashflow")
    # ---- Cashflow > Profile filter (who was recharged how much, balance now), name -> their ledger, fixing a wrong recharge
    _bal0 = one("SELECT balance FROM panel_admins WHERE id = %s", (ids["reseller"],))["balance"]
    run("UPDATE panel_admins SET balance = 100 WHERE id = %s", (ids["reseller"],))
    _pp = _adm.get("/cashflow?ptype=reseller&owner=%s" % _rs_name).get_data(as_text=True)
    _pp_type = _adm.get("/cashflow?ptype=reseller").get_data(as_text=True)
    _pp_wrong = _adm.get("/cashflow?ptype=retailer&owner=%s" % _rs_name).get_data(as_text=True)
    _fix_url = "/cashflow/topup/%d/correct" % _top
    _no_reason = _adm.post(_fix_url, data={"_csrf": "ci", "amount": "700", "reason": ""})
    _n_after_bad = one("SELECT COUNT(*) AS c FROM user_ledger WHERE ref_id = %s", (_top,))["c"]
    _adm.post(_fix_url, data={"_csrf": "ci", "amount": "700", "reason": "typed 777 instead of 700"})
    _adm.post(_fix_url, data={"_csrf": "ci", "amount": "700", "reason": "typed 777 instead of 700"})     # pressed twice
    _n_dup = one("SELECT COUNT(*) AS c FROM user_ledger WHERE ref_id = %s", (_top,))["c"]
    _c1 = one("SELECT amount, balance_after, method FROM user_ledger WHERE ref_id = %s ORDER BY id DESC LIMIT 1", (_top,))
    _bal1 = float(one("SELECT balance FROM panel_admins WHERE id = %s", (ids["reseller"],))["balance"])
    _too_far = _adm.post(_fix_url, data={"_csrf": "ci", "amount": "0", "reason": "given by mistake"})
    _n_far = one("SELECT COUNT(*) AS c FROM user_ledger WHERE ref_id = %s", (_top,))["c"]
    _cf_fixed = _adm.get("/cashflow?ptype=reseller&owner=%s" % _rs_name).get_data(as_text=True)
    _adm.post(_fix_url, data={"_csrf": "ci", "amount": "0", "reason": "given by mistake", "allow_negative": "1"})
    _bal2 = float(one("SELECT balance FROM panel_admins WHERE id = %s", (ids["reseller"],))["balance"])
    _move_fix = _adm.post("/cashflow/topup/%d/correct" % _move, data={"_csrf": "ci", "amount": "1", "reason": "not a company recharge"})
    _rc_fix = client(ids["reseller"]).post(_fix_url, data={"_csrf": "ci", "amount": "1", "reason": "reseller tries"})
    _led = _adm.get("/ledger?acct=%s&from=2000-01-01" % _rs_name).get_data(as_text=True)
    _led_corr = _adm.get("/ledger?acct=%s&from=2000-01-01&type=correct" % _rs_name).get_data(as_text=True)
    check("TOP%d" % _top in _pp and "TOP%d" % _move not in _pp and "CF%d" % _inc["id"] in _pp and "CF%d" % _exp["id"] not in _pp
          and "Recharged to %s" % _rs_name in _pp and "777.00" in _pp and ("acct=%s" % _rs_name) in _pp
          and 'data-follows="ptype"' in _cf and "TOP%d" % _top in _pp_type and "TOP%d" % _top not in _pp_wrong,
          "Cashflow profile filter: one reseller's recharges, the total and balance table, and links to their ledger")
    check(_no_reason.status_code == 302 and _n_after_bad == 0 and _n_dup == 1
          and _c1 and _c1["method"] == "correction" and float(_c1["amount"]) == -77 and abs(_bal1 - 23) < 0.001
          and _n_far == 1 and abs(_bal2 - (-677)) < 0.001
          and "700.00" in _cf_fixed and "cf-was" in _cf_fixed and "777.00" in _cf_fixed
          and _move_fix.status_code == 404 and _rc_fix.status_code == 403,
          "a wrong recharge is fixed with a linked Correction (balance moves by the difference; a reason is needed; it will not "
          "go below zero unless allowed; seller-to-seller moves and resellers cannot use it)")
    check("Ledger of" in _led and "acct-kpis" in _led and "led-type t-correction" in _led and "led-type t-correction" in _led_corr
          and "ci-cf top" in _led and "ci-cf move" not in _led_corr,
          "a reseller's name opens their whole ledger: balance, what was recharged, every recharge and correction")
    run("DELETE FROM user_ledger WHERE ref_id = %s", (_top,))
    run("UPDATE panel_admins SET balance = %s WHERE id = %s", (_bal0, ids["reseller"]))
    run("DELETE FROM expenses WHERE note IN ('ci-cf income', 'ci-cf expense')")
    run("DELETE FROM cashflow_categories WHERE name IN ('CI Generator fuel', 'CI Diesel')")
    run("DELETE FROM user_ledger WHERE note IN ('ci-cf top', 'ci-cf move')")

    # ---- Users > Roles ticks really open what they say (office staff, one tick at a time)
    import permcatalog as _pc
    _snap_f = run_q("SELECT role, fkey, allowed FROM role_funcs WHERE role IN ('support', 'technician')")
    _snap_p = run_q("SELECT role, module, level FROM role_perms WHERE role IN ('support', 'technician')")

    def ticks(role, keys):
        data = {"_csrf": "ci"}
        data.update({k: "1" for k in keys})
        return adm.post("/roles/%s/permissions" % role, data=data).status_code

    _gate = {}
    for _mod, _grp, _it in _pc.ALL_ITEMS:
        _g = [x["key"] for c in _grp["cols"] for x in c if "g" in x["flags"]]
        _gate[_it["key"]] = _g[0] if _g else None
    _deps = {"net.live": ["sub.module"], "cfc.module": ["cf.module"], "cfc.add": ["cf.module"], "cfc.edit": ["cf.module"], "cfc.delete": ["cf.module"]}
    _seller_only = {"my_users", "my_user_packages", "add_balance",
                    "collect", "collect_one", "collect_report", "collect_suggest", "collect_map", "collect_map_data",
                    "collect_near"}      # sellers only / a Bill Collector only
    st = client(ids["staff"])
    _get_rules = {r.endpoint: r for r in flask_app.url_map.iter_rules() if "GET" in r.methods}
    _closed, _shut = [], []
    for _ep, _keys in sorted(_pc.ENDPOINT_FN.items()):
        if _ep not in _get_rules or _ep in _seller_only or SKIP.search(_ep):
            continue
        _k = (_keys,) if isinstance(_keys, str) else _keys
        _k = _k[0]
        _want = {_k} | ({_gate[_k]} if _gate.get(_k) else set()) | set(_deps.get(_k, []))
        _url = re.sub(r"<(?:[a-z]+:)?\w+>", "1", _get_rules[_ep].rule)
        ticks("support", _want)
        if st.get(_url).status_code == 403:
            _closed.append("%s (%s)" % (_ep, _k))
        ticks("support", _want - {_k})
        if st.get(_url).status_code != 403:
            _shut.append("%s (%s)" % (_ep, _k))
    check(not _closed, "every page wired to a tick opens for staff when that tick is given%s" % (": " + ", ".join(_closed) if _closed else ""))
    check(not _shut, "and stays shut without it%s" % (": " + ", ".join(_shut) if _shut else ""))

    # ---- Users / Roles for office staff: by tick, never an administrator, never more than they have
    _base = ["sub.module", "sub.view"]
    _adm_name = one("SELECT username FROM panel_admins WHERE id = %s", (ids["admin"],))["username"]
    ticks("support", _base)
    _u0 = st.get("/admins").status_code
    _r0 = st.get("/roles").status_code
    _menu0 = st.get("/").get_data(as_text=True)
    ticks("support", _base + ["usr.module"])
    _list = st.get("/admins").get_data(as_text=True)
    _menu1 = st.get("/").get_data(as_text=True)
    _v0 = st.get("/admins/%d" % ids["reseller"]).status_code
    _pw0 = st.post("/admins/%d/password" % ids["reseller"], data={"_csrf": "ci", "password": "x"}).status_code
    check(_u0 == 403 and _r0 == 403 and 'href="/admins"' not in _menu0 and 'href="/admins"' in _menu1 and 'href="/roles"' not in _menu1
          and ('href="/admins/%d"' % ids["admin"]) not in _list and ('href="/admins/%d"' % ids["reseller"]) not in _list and _v0 == 403 and _pw0 == 403,
          "staff: User Profile > Module opens Users (menu and list, no administrators in it), nothing more")
    ticks("support", _base + ["usr.module", "usr.view", "usr.password", "usr.balance", "usr.edit", "usr.role", "usr.add", "usr.delete"])
    _vr = st.get("/admins/%d" % ids["reseller"])
    _va = st.get("/admins/%d" % ids["admin"]).status_code
    _pw1 = st.post("/admins/%d/password" % ids["reseller"], data={"_csrf": "ci", "password": "x"}).status_code
    _pwa = st.post("/admins/%d/password" % ids["admin"], data={"_csrf": "ci", "password": "longenough1"}).status_code
    _pws = st.post("/admins/%d/password" % ids["staff"], data={"_csrf": "ci", "password": "longenough1"}).status_code
    _b0 = float(one("SELECT balance FROM panel_admins WHERE id = %s", (ids["reseller"],))["balance"])
    st.post("/admins/balance", data={"_csrf": "ci", "user_id": str(ids["reseller"]), "method": "cash", "amount": "5", "note": "ci staff"})
    _b1 = float(one("SELECT balance FROM panel_admins WHERE id = %s", (ids["reseller"],))["balance"])
    st.post("/admins/role", data={"_csrf": "ci", "user_id": str(ids["reseller"]), "role": "admin"})
    _still = one("SELECT role FROM panel_admins WHERE id = %s", (ids["reseller"],))["role"]
    _new = {"_csrf": "ci", "full_name": "CI Staff Made", "phone": "01711000111", "email": "ci-made@example.com",
            "identity": "998877", "password": "secret1234", "is_active": "1"}
    st.post("/admins/save", data=dict(_new, username="ci_made_admin", role="admin"))
    st.post("/admins/save", data=dict(_new, username="ci_made_mgr", role="manager", phone="01711000112"))
    st.post("/admins/save", data=dict(_new, username="ci_made_res", role="reseller", phone="01711000113"))
    _made = {r["username"]: r for r in run_q("SELECT id, username, role, created_by FROM panel_admins WHERE username LIKE 'ci_made_%%'")}
    run("INSERT INTO panel_admins (username, full_name, password_hash, role) VALUES ('ci_big_mgr', 'CI Manager', 'x', 'manager')")
    _mgr = one("SELECT id FROM panel_admins WHERE username = 'ci_big_mgr'")["id"]
    _tm = st.post("/admins/%d/toggle" % _mgr, data={"_csrf": "ci"}).status_code
    _mk = st.post("/admins/role", data={"_csrf": "ci", "user_id": str(_made["ci_made_res"]["id"]) if "ci_made_res" in _made else "0", "role": "manager"})
    _mk_role = one("SELECT role FROM panel_admins WHERE username = 'ci_made_res'")
    _del = st.post("/admins/%d/delete" % _made["ci_made_res"]["id"], data={"_csrf": "ci"}).status_code if "ci_made_res" in _made else 0
    check(_vr.status_code == 200 and "Delete Profile" in _vr.get_data(as_text=True) and _va == 403 and _pw1 == 302
          and _pwa == 403 and _pws == 403 and abs(_b1 - _b0 - 5) < 0.001 and _still == "reseller",
          "staff with the User ticks: view, password, balance on a reseller; never on an administrator or themselves; "
          "never make someone an administrator")
    check("ci_made_admin" not in _made and "ci_made_mgr" not in _made and "ci_made_res" in _made
          and _made["ci_made_res"]["created_by"] == one("SELECT username FROM panel_admins WHERE id = %s", (ids["staff"],))["username"]
          and _tm == 403 and _mk_role and _mk_role["role"] == "reseller" and _del == 302
          and not one("SELECT id FROM panel_admins WHERE username = 'ci_made_res'"),
          "staff add / delete users, but never with (or on someone with) a role that can do more than their own")
    run("UPDATE panel_admins SET balance = %s WHERE id = %s", (_b0, ids["reseller"]))
    run("DELETE FROM user_ledger WHERE note = 'ci staff'")
    run("DELETE FROM panel_admins WHERE username IN ('ci_big_mgr', 'ci_made_res')")
    # roles
    ticks("support", _base + ["usr.role_module"])
    _rl = st.get("/roles")
    _rp = st.get("/roles/technician/permissions").get_data(as_text=True)
    _rp_post = st.post("/roles/technician/permissions", data={"_csrf": "ci", "sub.module": "1"}).status_code
    ticks("support", _base + ["usr.role_module", "usr.role_edit"])
    _menu2 = st.get("/").get_data(as_text=True)
    _own = st.post("/roles/support/permissions", data={"_csrf": "ci", "nas.module": "1"}).status_code
    _tech_nas0 = one("SELECT allowed FROM role_funcs WHERE role = 'technician' AND fkey = 'nas.module'")
    _ed = st.post("/roles/technician/permissions", data={"_csrf": "ci", "sub.module": "1", "usr.role_module": "1"}).status_code
    _tech = {r["fkey"]: r["allowed"] for r in run_q("SELECT fkey, allowed FROM role_funcs WHERE role = 'technician'")}
    check(_rl.status_code == 200 and "Set Permission" not in _rl.get_data(as_text=True) and "disabled" in _rp and _rp_post == 403
          and 'href="/roles"' in _menu2 and _own == 403 and _ed == 302 and _tech.get("usr.role_module") == 1
          and _tech.get("nas.module") == (_tech_nas0["allowed"] if _tech_nas0 else 0),   # technicians never have Network
          "staff: User Role > Module shows roles read-only; Edit changes another role, never their own, and only the "
          "ticks they have themselves")
    _rc = client(ids["reseller"])
    check(_rc.get("/admins").status_code == 403 and _rc.get("/roles").status_code == 403,
          "resellers never open Users or Roles (they have My Users)")
    # BTRC: off until ticked, then staff (never resellers) open it
    _bt0 = st.get("/reports/btrc").status_code
    ticks("support", _base + ["rep.module", "rep.btrc", "rep.sales"])
    _bt1 = st.get("/reports/btrc").status_code
    _rep = st.get("/reports").get_data(as_text=True)
    check(_bt0 == 403 and _bt1 == 200 and "tab=traffic" not in _rep and "tab=profit" in _rep,
          "Reports: BTRC opens for staff only with its tick; each report tab follows its own tick")
    # receipts open with Subscribers or Accounting (Activate & Print by a reseller), payment Reverse follows its tick
    _rs_user = one("SELECT username FROM panel_admins WHERE id = %s", (ids["reseller"],))["username"]
    run("INSERT INTO payments (subscriber_id, username, amount, method, days_added, received_by, note) "
        "SELECT id, username, 1, 'cash', 0, %s, 'ci receipt' FROM subscribers WHERE created_by = %s LIMIT 1", (_rs_user, _rs_user))
    _pay = one("SELECT id FROM payments WHERE note = 'ci receipt'")
    _rcpt = _rc.get("/payments/%d/receipt" % _pay["id"]).status_code if _pay else 0
    ticks("support", ["pay.module", "inv.module"])
    _rev0 = st.post("/payments/%d/delete" % _pay["id"], data={"_csrf": "ci"}).status_code if _pay else 0
    ticks("support", ["pay.module", "inv.module", "inv.reverse"])
    _pays = st.get("/payments").get_data(as_text=True)
    _rev1 = st.post("/payments/%d/delete" % _pay["id"], data={"_csrf": "ci", "reason": "ci void"}).status_code if _pay else 0
    check(_pay and _rcpt == 200 and _rev0 == 403 and _rev1 == 302 and not one("SELECT id FROM payments WHERE note = 'ci receipt' AND voided_at IS NULL") and one("SELECT id FROM payments WHERE note = 'ci receipt'")
          and "/delete" in _pays, "a reseller opens the receipt of their own payment; staff reverse a payment only with Reverse")
    run("DELETE FROM payments WHERE note = 'ci receipt'")
    # ---- subscriber ID shown as RN01 (Settings > Subscriber > Subscriber ID Prefix), typed any way
    import core as _core, mod_bksms as _bks
    _s = one("SELECT id, username FROM subscribers ORDER BY id LIMIT 1")
    with flask_app.test_request_context("/"):
        _codes = [_core.parse_sub_code(v) for v in ("RN05", "rn5", "RN-05", "rn 5", "#5", "ID: 5", "5", "05")]
        _bad = [_core.parse_sub_code(v) for v in ("RX05", "RN", "5a", "", "0")]
        _shown = (_core.sub_code(5), _core.sub_code(125))
        _match = _bks.find({"ref": "RN%02d" % _s["id"], "payer": ""})
    _list = adm.get("/subscribers").get_data(as_text=True)
    _search = adm.get("/subscribers?q=RN%02d" % _s["id"]).get_data(as_text=True)
    _view = adm.get("/subscribers/%d" % _s["id"]).get_data(as_text=True)
    check(_codes == [5] * 8 and _bad == [None] * 5 and _shown == ("RN05", "RN125") and _match[0] and _match[0]["id"] == _s["id"]
          and _match[2] and ">RN%02d<" % _s["id"] in _search and _s["username"] in _search and "ID RN%02d" % _s["id"] in _view,
          "subscriber IDs show as RN01; RN05 / rn5 / #5 / 5 all mean subscriber 5 (list, search, profile, bKash reference)")
    adm.post("/settings/subscriber", data={"_csrf": "ci", "sub_id_prefix": ""})
    _plain = adm.get("/subscribers").get_data(as_text=True)
    adm.post("/settings/subscriber", data={"_csrf": "ci", "sub_id_prefix": "rn"})
    _back = one("SELECT svalue FROM settings WHERE skey = 'sub_id_prefix'")
    check(">%d<" % _s["id"] in _plain and _back and _back["svalue"] == "RN",
          "an empty prefix shows the plain number; the prefix is saved in capitals")
    # Subscribers menu pages fill the width with the sidebar open; other pages keep their limit
    _full = [adm.get(u).get_data(as_text=True) for u in ("/subscribers", "/subscribers?status=expired", "/subscribers/charges",
                                                        "/online", "/import", "/subscribers/%d" % _s["id"])]
    _norm = [adm.get(u).get_data(as_text=True) for u in ("/", "/payments")]
    check(all('class="content full"' in h for h in _full) and all('class="content"' in h for h in _norm),
          "every Subscribers menu page uses the full width; other pages do not")
    # Documents ?sub=<id>: a reseller never sees the username of a customer who is not theirs
    _foreign = one("SELECT id, username FROM subscribers WHERE created_by = %s ORDER BY id LIMIT 1", (_adm_name,))
    _rdoc = client(ids["reseller"]).get("/documents?sub=%d" % _foreign["id"])
    _adoc = adm.get("/documents?sub=%d" % _foreign["id"]).get_data(as_text=True)
    check(_rdoc.status_code in (200, 403) and _foreign["username"] not in _rdoc.get_data(as_text=True)
          and _foreign["username"] in _adoc, "Documents: ?sub=<id> does not tell a reseller someone else's customer's username")
    # subscriber list: up to 2000 a page; name above, username under it
    _p2k = adm.get("/subscribers?per=2000").get_data(as_text=True)
    _p5k = adm.get("/subscribers?per=5000").get_data(as_text=True)
    _pay2k = adm.get("/payments?per=2000").get_data(as_text=True)
    _named = one("SELECT id, username, full_name FROM subscribers WHERE full_name <> '' ORDER BY id DESC LIMIT 1")
    _one = adm.get("/subscribers?q=%s" % _named["username"]).get_data(as_text=True)
    check(all(('<option value="%d"' % n) in _p2k for n in (500, 1000, 1500, 2000)) and '<option value="2000" selected' in _p2k
          and '<option value="50" selected' in _p5k and '<option value="2000"' not in _pay2k
          and ('<b>%s</b></a><br><a class="uname"' % _named["full_name"]) in _one,
          "subscriber list: 500 / 1000 / 1500 / 2000 a page (only there); the name with the username under it")
    # user profile > Ledgers: a date range narrows both tables
    _rname = one("SELECT username FROM panel_admins WHERE id = %s", (ids["reseller"],))["username"]
    run("INSERT INTO user_ledger (user_id, amount, balance_after, method, note, created_by, created_at) VALUES "
        "(%s, 7, 7, 'cash', 'ci-ldg-old', 'admin', '2020-01-05 10:00:00')", (ids["reseller"],))
    run("INSERT INTO payments (username, amount, method, note, received_by, paid_at) VALUES "
        "('ci-x', 9, 'cash', 'ci-pay-old', %s, '2020-01-05 10:00:00'), ('ci-x', 9, 'cash', 'ci-pay-new', %s, NOW())", (_rname, _rname))
    _l_all = adm.get("/admins/%d" % ids["reseller"]).get_data(as_text=True)
    _l_old = adm.get("/admins/%d?from=2020-01-01&to=2020-01-31" % ids["reseller"]).get_data(as_text=True)
    _l_bad = adm.get("/admins/%d?from=junk" % ids["reseller"]).status_code
    check("ci-pay-new" in _l_all and 'name="from"' in _l_all
          and "ci-ldg-old" in _l_old and "ci-pay-old" in _l_old and "ci-pay-new" not in _l_old
          and "1 payment received" in _l_old and _l_bad == 200,
          "user profile Ledgers: From / To dates narrow the balance ledger and payments received, with totals")
    # every user (sellers too) sets their own profile picture on My Profile; it shows in the sidebar / top bar
    import io as _io
    _png = b"\x89PNG\r\n\x1a\n" + b"\0" * 64
    _rc = client(ids["reseller"])
    _rp0 = _rc.get("/profile").get_data(as_text=True)
    _rs = _rc.post("/profile/photo/save", data={"_csrf": "ci", "file": (_io.BytesIO(_png), "me.png")},
                   content_type="multipart/form-data").status_code
    _rrow = one("SELECT photo FROM panel_admins WHERE id = %s", (ids["reseller"],))["photo"]
    _rhome = _rc.get("/").get_data(as_text=True)
    _rimg = _rc.get("/profile/photo")
    _rimg_ok, _rimg_data = _rimg.status_code, _rimg.data
    _rimg.close()                      # send_file keeps the file open until closed (Windows will not delete it)
    _rbad = _rc.post("/profile/photo/save", data={"_csrf": "ci", "file": (_io.BytesIO(b"GIF89a" + b"\0" * 20), "x.gif")},
                     content_type="multipart/form-data")
    _rkeep = one("SELECT photo FROM panel_admins WHERE id = %s", (ids["reseller"],))["photo"]
    _rrm = _rc.post("/profile/photo/save", data={"_csrf": "ci", "remove": "1"}).status_code
    _rgone = one("SELECT photo FROM panel_admins WHERE id = %s", (ids["reseller"],))["photo"]
    _rno = _rc.get("/profile/photo").status_code
    check("Profile picture" in _rp0 and _rs == 302 and _rrow == "png" and "/profile/photo?v=png" in _rhome
          and _rimg_ok == 200 and _rimg_data == _png and _rkeep == "png" and _rrm == 302 and _rgone == "" and _rno == 404,
          "My Profile: a reseller saves, sees and removes their own picture (PNG/JPG only)")
    # sellers see their balance in its own box on the right of the top bar; office users do not
    _bal = float(one("SELECT balance FROM panel_admins WHERE id = %s", (ids["reseller"],))["balance"])
    _rtop = client(ids["reseller"]).get("/subscribers").get_data(as_text=True)
    _atop = adm.get("/subscribers").get_data(as_text=True)
    check('class="bal-box' in _rtop and ("{:,.2f}".format(_bal)) in _rtop and 'class="bal-box' not in _atop,
          "top bar: a reseller's balance in its own box on every page; not for office users")
    # ---- field work and owner tools (mod_field.py, mod_ops.py, dailyreport.py)
    import datetime as _dt
    import io as _fio
    _rc2 = client(ids["reseller"])
    _rsub = one("SELECT id, username FROM subscribers WHERE created_by = %s ORDER BY id LIMIT 1", (_rname,))
    _asub = one("SELECT id, username FROM subscribers WHERE created_by = %s ORDER BY id LIMIT 1", (_adm_name,))
    _today = _dt.date.today()
    # call log + follow-ups
    _c1 = _rc2.post("/subscribers/%d/calls" % _rsub["id"], data={"_csrf": "ci", "outcome": "promised", "note": "ci-will-pay-10th",
                                                                 "follow_up": _today.isoformat()}).status_code
    _cpast = _rc2.post("/subscribers/%d/calls" % _rsub["id"], data={"_csrf": "ci", "outcome": "called", "note": "x",
                                                                    "follow_up": (_today - _dt.timedelta(days=2)).isoformat()})
    _cn = one("SELECT COUNT(*) AS c FROM sub_calls WHERE subscriber_id = %s", (_rsub["id"],))["c"]
    _cforeign = _rc2.post("/subscribers/%d/calls" % _asub["id"], data={"_csrf": "ci", "outcome": "called", "note": "ci-foreign"}).status_code
    adm.post("/subscribers/%d/calls" % _asub["id"], data={"_csrf": "ci", "outcome": "no_answer", "note": "ci-admin-call",
                                                          "follow_up": _today.isoformat()})
    _fu_r = _rc2.get("/follow-ups").get_data(as_text=True)
    _fu_a = adm.get("/follow-ups").get_data(as_text=True)
    _sv = adm.get("/subscribers/%d" % _rsub["id"]).get_data(as_text=True)
    _cid = one("SELECT id FROM sub_calls WHERE subscriber_id = %s AND done = 0", (_rsub["id"],))["id"]
    _cid_a = one("SELECT id FROM sub_calls WHERE subscriber_id = %s AND done = 0", (_asub["id"],))["id"]
    _cdone_foreign = _rc2.post("/calls/%d/done" % _cid_a, data={"_csrf": "ci"}).status_code
    _rc2.post("/calls/%d/done" % _cid, data={"_csrf": "ci"})
    _cdone = one("SELECT done FROM sub_calls WHERE id = %s", (_cid,))["done"]
    check(_c1 == 302 and _cn == 1 and _cforeign == 403 and "ci-will-pay-10th" in _fu_r and "ci-admin-call" not in _fu_r
          and "ci-will-pay-10th" in _fu_a and "ci-admin-call" in _fu_a and 'id="tab-calls"' in _sv and "ci-will-pay-10th" in _sv
          and _cdone_foreign == 403 and _cdone == 1,
          "call log: notes with a call-again date show under Follow-ups (sellers: their own customers only), past dates refused, Done clears it")
    # location + customer map
    _l1 = adm.post("/subscribers/%d/location" % _rsub["id"], data={"_csrf": "ci", "where": "https://www.google.com/maps/@23.810331,90.412521,17z"}).status_code
    _lrow = one("SELECT lat, lng FROM subscribers WHERE id = %s", (_rsub["id"],))
    adm.post("/subscribers/%d/location" % _asub["id"], data={"_csrf": "ci", "where": "23.7, 90.35"})
    _lbad = adm.post("/subscribers/%d/location" % _asub["id"], data={"_csrf": "ci", "where": "near the mosque"})
    _arow = one("SELECT lat FROM subscribers WHERE id = %s", (_asub["id"],))
    _md_a = json.loads(adm.get("/map/data").get_data(as_text=True))
    _md_r = json.loads(_rc2.get("/map/data").get_data(as_text=True))
    _mp = adm.get("/map").get_data(as_text=True)
    adm.post("/subscribers/%d/location" % _asub["id"], data={"_csrf": "ci", "remove": "1"})
    _gone = one("SELECT lat FROM subscribers WHERE id = %s", (_asub["id"],))["lat"]
    check(_l1 == 302 and abs(float(_lrow["lat"]) - 23.810331) < 1e-6 and abs(float(_lrow["lng"]) - 90.412521) < 1e-6
          and abs(float(_arow["lat"]) - 23.7) < 1e-6 and {p["id"] for p in _md_a} >= {_rsub["id"], _asub["id"]}
          and _asub["id"] not in {p["id"] for p in _md_r} and _rsub["id"] in {p["id"] for p in _md_r}
          and all(p["s"] in ("online", "offline", "expired", "suspended") for p in _md_a)
          and 'id="cmap"' in _mp and "js/map.js" in _mp and _gone is None,
          "customer location: a Google Maps link or 'lat, lng' sets it, other text is refused; the map shows only the seller's own customers")
    # daily report (page + the Telegram text use the same numbers)
    run("INSERT INTO payments (username, amount, method, note, received_by, paid_at, days_added) VALUES ('ci-x', 321, 'bkash', 'ci-daily', %s, NOW(), 30)", (_adm_name,))
    _dr = adm.get("/reports/daily").get_data(as_text=True)
    _dr_y = adm.get("/reports/daily?day=%s" % (_today - _dt.timedelta(days=1)).isoformat()).status_code
    _dr_r = _rc2.get("/reports/daily").status_code
    import dailyreport as _drm
    _conn = db.connect()
    with _conn.cursor() as _cur:
        _d = _drm.build(_cur, _today)
        _txt = _drm.text(_d, "CI ISP", "BDT")
    _conn.close()
    check("Daily report" in _dr and "Bkash" in _dr and _dr_y == 200 and _dr_r == 403 and _d["pay"]["total"] >= 321
          and _d["pay"]["renewals"] >= 1 and "CI ISP daily report" in _txt and "Collected" in _txt,
          "daily report: today's money by method and person, dues, tickets and follow-ups; office only; the Telegram text matches")
    # monthly statement of sellers
    _st = adm.get("/statements").get_data(as_text=True)
    _st_csv = adm.get("/statements?csv=1")
    _st_r = _rc2.get("/statements").get_data(as_text=True)
    _st_old = adm.get("/statements?month=2020-01").status_code
    check(_rname in _st and "Monthly statement" in _st and _st_csv.status_code == 200 and _st_csv.mimetype == "text/csv"
          and _rname in _st_csv.get_data(as_text=True) and _rname in _st_r and _st_old == 200,
          "monthly statement: each reseller's balance added / used / closing, renewals and customers; CSV; sellers see their own")
    # technician jobs

    run("INSERT INTO tickets (subscriber_id, username, subject, category, priority, status, assigned_to, created_by) "
        "VALUES (%s, %s, 'ci-job-fiber', 'connection', 'urgent', 'open', %s, 'admin')", (_rsub["id"], _rsub["username"], ids["admin"]))
    _tid = one("SELECT id FROM tickets WHERE subject = 'ci-job-fiber'")["id"]
    _jb = adm.get("/jobs").get_data(as_text=True)
    _js = adm.post("/jobs/%d/start" % _tid, data={"_csrf": "ci"}).status_code
    _jst = one("SELECT status FROM tickets WHERE id = %s", (_tid,))["status"]
    _jr = _rc2.post("/jobs/%d/done" % _tid, data={"_csrf": "ci", "note": "not mine"}).status_code
    _jshort = adm.post("/jobs/%d/done" % _tid, data={"_csrf": "ci", "note": ""})
    _png = b"\x89PNG\r\n\x1a\n" + b"\0" * 64
    _jd = adm.post("/jobs/%d/done" % _tid, data={"_csrf": "ci", "note": "Fiber re-spliced, online",
                                                 "photo": (_fio.BytesIO(_png), "w.png")}, content_type="multipart/form-data").status_code
    _jrow = one("SELECT status, closed_at FROM tickets WHERE id = %s", (_tid,))
    _jph = one("SELECT photo FROM ticket_replies WHERE ticket_id = %s AND photo <> ''", (_tid,))
    _jimg = adm.get("/tickets/photo/%s" % _jph["photo"]) if _jph else None
    _jimg_ok = bool(_jimg) and _jimg.status_code == 200 and _jimg.data == _png
    if _jimg:
        _jimg.close()
    _tv = adm.get("/tickets/%d" % _tid).get_data(as_text=True)
    check("ci-job-fiber" in _jb and "tel:" in _jb and "Directions" in _jb and _js == 302 and _jst == "pending" and _jr == 403
          and _jrow["status"] == "resolved" and _jrow["closed_at"] and _jimg_ok and "/tickets/photo/" in _tv
          and adm.get("/tickets/photo/../../etc").status_code == 404,
          "technician jobs: my tickets with call / directions; Start, then Done with a note and a photo (shown on the ticket); not someone else's")
    # dues: reminder SMS to the ticked customers, once a day each
    run("UPDATE subscribers SET expiry_date = CURDATE() - INTERVAL 5 DAY, status = 'active', phone = '01711999888', sms_on = 1 WHERE id = %s", (_rsub["id"],))
    _du = adm.get("/dues?over=4-7").get_data(as_text=True)
    _o0 = one("SELECT COUNT(*) AS c FROM outbox WHERE subscriber_id = %s", (_rsub["id"],))["c"]
    _dr1 = adm.post("/dues/remind", data={"_csrf": "ci", "ids": [str(_rsub["id"])]}).status_code
    _o1 = one("SELECT COUNT(*) AS c FROM outbox WHERE subscriber_id = %s", (_rsub["id"],))["c"]
    adm.post("/dues/remind", data={"_csrf": "ci", "ids": [str(_rsub["id"])]})
    _o2 = one("SELECT COUNT(*) AS c FROM outbox WHERE subscriber_id = %s", (_rsub["id"],))["c"]
    _ob = one("SELECT body FROM outbox WHERE subscriber_id = %s ORDER BY id DESC LIMIT 1", (_rsub["id"],))["body"]
    _dr_res = _rc2.post("/dues/remind", data={"_csrf": "ci", "ids": [str(_rsub["id"])]}).status_code
    check("data-dues-id" in _du and ('value="%d"' % _rsub["id"]) in _du and "Last call" in _du and _dr1 == 302
          and _o1 == _o0 + 1 and _o2 == _o1 and ("%02d)" % _rsub["id"]) in _ob and "  " not in _ob and _dr_res == 403,
          "dues: tick customers (or everyone shown) and send the due reminder SMS with their ID; at most one a day each")
    run("DELETE FROM role_funcs WHERE role IN ('support', 'technician')")
    run("DELETE FROM role_perms WHERE role IN ('support', 'technician')")
    for r in _snap_f:
        run("INSERT INTO role_funcs (role, fkey, allowed) VALUES (%s, %s, %s)", (r["role"], r["fkey"], r["allowed"]))
    for r in _snap_p:
        run("INSERT INTO role_perms (role, module, level) VALUES (%s, %s, %s)", (r["role"], r["module"], r["level"]))
    # technician (built-in defaults): fix customers in the field, no money / expiry / delete
    import mod_field as _mf
    if not run_q("SELECT id FROM panel_admins WHERE username = 'ci_tech'"):
        run("INSERT INTO panel_admins (username, full_name, password_hash, role) VALUES ('ci_tech', 'CI Tech', 'x', 'technician')")
    _tc = client(one("SELECT id FROM panel_admins WHERE username = 'ci_tech'")["id"])
    _tv = _tc.get("/subscribers/%d" % _rsub["id"]).status_code
    _te = _tc.get("/subscribers/%d/edit" % _rsub["id"]).get_data(as_text=True)
    _tl = _tc.post("/subscribers/%d/location" % _rsub["id"], data={"_csrf": "ci", "where": "23.811111, 90.422222"}).status_code
    _tdeny = [_tc.get(u).status_code for u in ("/reports/daily", "/dues", "/payments")] + [
        _tc.post("/subscribers/%d/delete" % _rsub["id"], data={"_csrf": "ci"}).status_code,
        _tc.post("/subscribers/%d/balance" % _rsub["id"], data={"_csrf": "ci", "amount": "100"}).status_code,
        _tc.post("/subscribers/%d/renew" % _rsub["id"], data={"_csrf": "ci"}).status_code]
    _tok = [_tc.get(u).status_code for u in ("/online", "/map", "/jobs", "/subscribers/new")]
    _tn = _tc.post("/subscribers/new", data={"_csrf": "ci", "username": "ci.tech.new", "password": "pass1234", "full_name": "Tech New",
                                             "phone": "01711000777", "identity": "19901234567", "plan_id": "1", "status": "active",
                                             "expiry_date": "2099-01-01", "where": "https://www.google.com/maps/place/Home/@23.7,90.3,17z/data=!3d23.712345!4d90.398765"})
    _tnr = one("SELECT expiry_date, lat, lng FROM subscribers WHERE username = 'ci.tech.new'")
    _pp = _tc.get("/").headers.get("Permissions-Policy", "")
    _parsed = [_mf.parse_location(t) for t in ("23.810331,+90.412521", "https://www.google.com/maps/search/23.810331,+90.412521?entry=tts",
                                               "https://maps.google.com/?q=23.810331%2C90.412521", "23.810331 90.412521")]
    check(_tv == 200 and 'name="where"' in _te and "data-loc-here" in _te and _tl == 302 and all(c == 403 for c in _tdeny)
          and all(c == 200 for c in _tok) and _tn.status_code == 302 and _tnr and _tnr["expiry_date"] < _dt.date.today()
          and abs(float(_tnr["lat"]) - 23.712345) < 1e-6 and abs(float(_tnr["lng"]) - 90.398765) < 1e-6
          and "geolocation=(self)" in _pp and all(p == (23.810331, 90.412521) for p in _parsed),
          "technician: sees and fixes customers (address, map location, MAC), adds new ones that start expired; "
          "no money, dues, reports or delete; the panel lets its pages ask for the phone's location")
    # technician: locked areas stay shut even when ticked on Users > Roles; no password change; own home page
    run("INSERT INTO role_perms (role, module, level) VALUES ('technician', 'network', 'edit'), ('technician', 'plans', 'edit') "
        "ON DUPLICATE KEY UPDATE level = 'edit'")
    run("INSERT INTO role_funcs (role, fkey, allowed) VALUES ('technician', 'sub.password', 1) ON DUPLICATE KEY UPDATE allowed = 1")
    _tlock = [_tc.get(u).status_code for u in ("/nas", "/plans", "/my-packages", "/inventory", "/org", "/payments", "/reports/btrc")]
    _tpw = _tc.post("/subscribers/%d/password" % _rsub["id"], data={"_csrf": "ci", "password": "newpass99"}).status_code
    _te2 = _tc.get("/subscribers/%d/edit" % _rsub["id"]).get_data(as_text=True)
    _pw_off = re.search(r'<input id="password"[^>]*disabled', _te2) is not None
    _tsv = _tc.get("/subscribers/%d" % _rsub["id"]).get_data(as_text=True)
    run("DELETE FROM role_perms WHERE role = 'technician'")
    run("DELETE FROM role_funcs WHERE role = 'technician' AND fkey = 'sub.password'")
    _tech_uid = one("SELECT id FROM panel_admins WHERE username = 'ci_tech'")["id"]
    run("INSERT INTO tickets (subscriber_id, username, subject, category, priority, status, assigned_to, created_by) "
        "VALUES (%s, %s, 'ci-tech-onu', 'connection', 'high', 'open', %s, 'admin')", (_rsub["id"], _rsub["username"], _tech_uid))
    _ttid = one("SELECT id FROM tickets WHERE subject = 'ci-tech-onu'")["id"]
    _home = _tc.get("/").get_data(as_text=True)
    _ts = _tc.post("/jobs/%d/start" % _ttid, data={"_csrf": "ci", "next": "/"})
    _tu = _tc.post("/jobs/%d/update" % _ttid, data={"_csrf": "ci", "next": "/", "state": "parts", "note": "Need a new ONU"})
    _tu_row = one("SELECT body FROM ticket_replies WHERE ticket_id = %s ORDER BY id DESC LIMIT 1", (_ttid,))["body"]
    _td = _tc.post("/jobs/%d/done" % _ttid, data={"_csrf": "ci", "next": "/", "note": "ONU replaced, online"})
    _td_st = one("SELECT status FROM tickets WHERE id = %s", (_ttid,))["status"]
    _home2 = _tc.get("/").get_data(as_text=True)
    _menu = _home
    check(all(c == 403 for c in _tlock) and _tpw == 403 and _pw_off and 'id="tab-ledgers"' not in _tsv and 'data-tab="payments"' not in _tsv
          and "Next up" in _home and "ci-tech-onu" in _home and 'data-kind=' not in _home
          and 'href="/nas"' not in _menu and 'href="/plans"' not in _menu and 'href="/my-packages"' not in _menu
          and 'href="/inventory"' not in _menu and 'href="/payments"' not in _menu
          and _ts.status_code == 302 and _ts.headers["Location"].endswith("/") and _tu.status_code == 302
          and _tu_row == "Waiting for parts: Need a new ONU" and _td.status_code == 302 and _td_st == "resolved"
          and "ci-tech-onu" in _home2 and "Done today" in _home2,
          "technician: never Network, Accounting, Packages, My Packages, Inventory, Zones or reports (even if ticked); no password "
          "change; home shows their jobs (no graphs or ISP numbers) with Start, Update and Done")

    # ================= tickets v2
    def setv(k, v):
        run("INSERT INTO settings (skey, svalue) VALUES (%s, %s) ON DUPLICATE KEY UPDATE svalue = VALUES(svalue)", (k, v))
    import ticketlib as _tl
    run("INSERT IGNORE INTO areas (name) VALUES ('CI-Area')")
    run("UPDATE subscribers SET area = 'CI-Area', phone = '01711555444', sms_on = 1, status = 'active' WHERE id = %s", (_asub["id"],))
    run("UPDATE subscribers SET phone = '01711555333', sms_on = 1 WHERE id = %s", (_rsub["id"],))
    for k, v in (("sla_on", "1"), ("sla_urgent", "2"), ("ticket_auto_assign", "1"), ("ticket_sms_on", "1"), ("ticket_app_on", "1"),
                 ("ticket_otp_on", "0"), ("portal_on", "1"), ("ticket_portal_on", "1")):
        setv(k, v)
    # settings: area technician, ready reply
    _tset = adm.post("/tickets/settings", data={"_csrf": "ci", "act": "techs", "area__CI-Area": str(_tech_uid)}).status_code
    adm.post("/tickets/settings", data={"_csrf": "ci", "act": "canned_add", "title": "CI restart", "body": "Please restart the router (ci)."})
    _tset_tech = _tc.get("/tickets/settings").status_code
    # new ticket: found by phone, urgent = 2 hours, given to the area technician, customer told
    _lk = json.loads(adm.get("/tickets/lookup?q=01711555444").get_data(as_text=True))
    _lk_res = json.loads(_rc2.get("/tickets/lookup?q=%s" % _asub["username"]).get_data(as_text=True))
    _ob0 = one("SELECT COUNT(*) AS c FROM outbox WHERE subscriber_id = %s", (_asub["id"],))["c"]
    adm.post("/tickets/new", data={"_csrf": "ci", "customer": "01711555444", "subject": "ci-v2-urgent", "category": "connection",
                                   "priority": "urgent", "body": "red light"})
    _t1 = one("SELECT * FROM tickets WHERE subject = 'ci-v2-urgent'")
    _ob1 = run_q("SELECT body FROM outbox WHERE subscriber_id = %s ORDER BY id", (_asub["id"],))[_ob0:]
    _due_h = (_t1["due_at"] - _t1["created_at"]).total_seconds() / 3600 if _t1["due_at"] else 0
    _app = one("SELECT COUNT(*) AS c FROM sub_notifications WHERE subscriber_id = %s AND kind = 'ticket'", (_asub["id"],))["c"]
    adm.post("/tickets/new", data={"_csrf": "ci", "customer": _asub["username"], "subject": "ci-v2-phone", "category": "slow",
                                   "priority": "normal", "solved": "1"})
    _t2 = one("SELECT status, closed_at FROM tickets WHERE subject = 'ci-v2-phone'")
    _tv1 = adm.get("/tickets/%d" % _t1["id"]).get_data(as_text=True)
    _tl1 = adm.get("/tickets?view=free").status_code
    check(_tset == 302 and _tset_tech == 403 and any(r["id"] == _asub["id"] and "online" in r for r in _lk)
          and not any(r["id"] == _asub["id"] for r in _lk_res) and 1.9 < _due_h < 2.1 and _t1["assigned_to"] == _tech_uid
          and _t1["to_office"] == 1 and any("#%d" % _t1["id"] in _b["body"] for _b in _ob1) and len(_ob1) >= 2 and _app >= 2
          and _t2["status"] == "resolved" and _t2["closed_at"] and "CI restart" in _tv1 and "left" in _tv1 and _tl1 == 200,
          "tickets: find the customer by phone; urgent = 2 h limit; the area technician gets it; customer SMS + app notice; "
          "solved on the phone; ready replies; settings for administrators / managers only")
    # alert: nobody took it / past the time limit -> Telegram once
    _sent = []
    import alertlib as _al
    _orig_send = _al.send
    _al.send = lambda s, text: (_sent.append(text) or (True, ""))
    setv("tg_on", "1"); setv("tg_token", "x"); setv("tg_chat", "1"); setv("sla_unassigned_min", "60")
    adm.post("/tickets/new", data={"_csrf": "ci", "subject": "ci-v2-nobody", "category": "other", "priority": "normal"})
    run("UPDATE tickets SET created_at = NOW() - INTERVAL 3 HOUR WHERE subject = 'ci-v2-nobody'")
    run("UPDATE tickets SET due_at = NOW() - INTERVAL 5 MINUTE WHERE id = %s", (_t1["id"],))
    _conn = db.connect()
    with _conn.cursor() as _cur:
        _s = db.load_settings(_cur)
        _n1 = _tl.sla_run(_conn, _cur, _s)
        _n2 = _tl.sla_run(_conn, _cur, _s)
    _conn.close()
    _al.send = _orig_send
    setv("tg_on", "0")
    _late_list = adm.get("/tickets?view=late").get_data(as_text=True)
    check(_n1 >= 2 and _n2 == 0 and _sent and "ci-v2-nobody" in _sent[0] and "ci-v2-urgent" in _sent[0] and "ci-v2-urgent" in _late_list
          and "sla-late" in _late_list,
          "tickets: Telegram alert once for a ticket nobody took and one past its time limit; the list shows it late")
    # resellers: only their own, never internal notes, fix it themselves or send it to the office
    _r_list = _rc2.get("/tickets").get_data(as_text=True)
    _r_foreign = _rc2.get("/tickets/%d" % _t1["id"]).status_code
    _rc2.post("/tickets/new", data={"_csrf": "ci", "kind": "customer", "customer": _rsub["username"], "subject": "ci-v2-res-own",
                                    "category": "slow", "priority": "normal", "handler": "me"})
    _rt = one("SELECT * FROM tickets WHERE subject = 'ci-v2-res-own'")
    adm.post("/tickets/%d/reply" % _rt["id"], data={"_csrf": "ci", "body": "ci-secret-office-note", "internal": "1"})
    _r_view = _rc2.get("/tickets/%d" % _rt["id"]).get_data(as_text=True)
    _a_view = adm.get("/tickets/%d" % _rt["id"]).get_data(as_text=True)
    _r_upd = _rc2.post("/tickets/%d/update" % _rt["id"], data={"_csrf": "ci", "assigned_to": str(ids["admin"])}).status_code
    _r_fw = _rc2.post("/tickets/%d/to-office" % _rt["id"], data={"_csrf": "ci", "note": "tried restart"}).status_code
    _rt2 = one("SELECT to_office, due_at FROM tickets WHERE id = %s", (_rt["id"],))
    _rc2.post("/tickets/new", data={"_csrf": "ci", "kind": "seller", "subject": "ci-v2-res-balance", "category": "balance", "priority": "normal"})
    _rb = one("SELECT to_office, kind, seller, subscriber_id FROM tickets WHERE subject = 'ci-v2-res-balance'")
    _r_bulk = _rc2.post("/tickets/bulk", data={"_csrf": "ci", "ids": [str(_t1["id"])], "action": "resolved"}).status_code
    _r_board = _rc2.get("/tickets/board").status_code
    _r_rep = _rc2.get("/tickets/report").status_code
    check("ci-v2-urgent" not in _r_list and _r_foreign == 403 and _rt["to_office"] == 0 and _rt["seller"] == _rname and _rt["due_at"] is None
          and "ci-secret-office-note" not in _r_view and "ci-secret-office-note" in _a_view and "Send to office" in _r_view
          and _r_upd == 403 and _r_fw == 302 and _rt2["to_office"] == 1 and _rt2["due_at"] is not None
          and _rb["to_office"] == 1 and _rb["kind"] == "seller" and _rb["seller"] == _rname and _rb["subscriber_id"] is None
          and _r_bulk == 403 and _r_board == 302 and _r_rep == 403,
          "tickets: a reseller sees only their downline's tickets (no internal notes), fixes one or sends it to the office, "
          "asks the office for their own needs; no assigning, bulk, board or report")
    # bulk, board, report
    _bk = adm.post("/tickets/bulk", data={"_csrf": "ci", "ids": [str(_rt["id"])], "action": "assign", "assign_to": str(_tech_uid)}).status_code
    _bd = adm.get("/tickets/board").get_data(as_text=True)
    _mv = adm.post("/tickets/%d/move" % _rt["id"], data={"_csrf": "ci", "col": "working"}).status_code
    _mv_st = one("SELECT status FROM tickets WHERE id = %s", (_rt["id"],))["status"]
    _rp = adm.get("/tickets/report?days=30").get_data(as_text=True)
    check(_bk == 302 and one("SELECT assigned_to FROM tickets WHERE id = %s", (_rt["id"],))["assigned_to"] == _tech_uid
          and 'data-col="new"' in _bd and "ci-v2-urgent" in _bd and _mv == 302 and _mv_st == "pending"
          and "Per person" in _rp and "Areas with the most tickets" in _rp,
          "tickets: tick several and assign; board columns with drag / buttons; report per person, area and repeat customers")
    # outages + customer portal: open, follow, reopen, rate
    _og = adm.post("/outages", data={"_csrf": "ci", "area": "CI-Area", "message": "ci fiber cut near the bridge"}).status_code
    _pc = flask_app.test_client()
    with _pc.session_transaction() as _ps:
        _ps["csrf"] = "ci"; _ps["cid"] = _asub["id"]
    _ph = _pc.get("/portal").get_data(as_text=True)
    _psup = _pc.get("/portal/support").get_data(as_text=True)
    _pnew = _pc.post("/portal/support", data={"_csrf": "ci", "category": "connection", "body": "ci portal no internet"}).status_code
    _pt = one("SELECT * FROM tickets WHERE subscriber_id = %s AND source = 'portal' ORDER BY id DESC LIMIT 1", (_asub["id"],))
    _pv = _pc.get("/portal/support/%d" % _pt["id"]).get_data(as_text=True)
    _pforeign = _pc.get("/portal/support/%d" % _rt["id"]).status_code
    adm.post("/tickets/%d/reply" % _pt["id"], data={"_csrf": "ci", "body": "ci office answer", "status": "resolved"})
    _pv2 = _pc.get("/portal/support/%d" % _pt["id"]).get_data(as_text=True)
    _prate = _pc.post("/portal/support/%d/rate" % _pt["id"], data={"_csrf": "ci", "stars": "4", "note": "quick"}).status_code
    _prate2 = _pc.post("/portal/support/%d/rate" % _pt["id"], data={"_csrf": "ci", "stars": "1"}).status_code
    _pr = one("SELECT rating, rating_note FROM tickets WHERE id = %s", (_pt["id"],))
    _pc.post("/portal/support/%d/reply" % _pt["id"], data={"_csrf": "ci", "body": "still down", "reopen": "1"})
    _preopen = one("SELECT status FROM tickets WHERE id = %s", (_pt["id"],))["status"]
    _oid = one("SELECT id FROM outages WHERE message = 'ci fiber cut near the bridge'")["id"]
    adm.post("/outages", data={"_csrf": "ci", "act": "close", "id": str(_oid)})
    _ph2 = _pc.get("/portal").get_data(as_text=True)
    _rated_list = adm.get("/tickets?view=portal").get_data(as_text=True)
    check(_og == 302 and "ci fiber cut near the bridge" in _ph and "ci fiber cut near the bridge" in _psup and _pnew == 302
          and _pt["to_office"] == 1 and _pt["priority"] == "high" and "ci portal no internet" in _pv and _pforeign == 404
          and "ci office answer" in _pv2 and "ps-stars" in _pv2 and _prate == 302 and _pr["rating"] == 4 and _pr["rating_note"] == "quick"
          and _preopen == "open" and "ci fiber cut near the bridge" not in _ph2 and "portal" in _rated_list,
          "tickets: an area outage shows on the portal until fixed; customers open a complaint, follow it, rate it once and reopen it")
    # technician visit: I'm here (GPS), materials out of stock, the customer's code
    run("UPDATE subscribers SET lat = 23.8, lng = 90.4 WHERE id = %s", (_asub["id"],))
    run("INSERT INTO inventory_items (name, unit, qty) VALUES ('CI ONU', 'pcs', 5)")
    _item = one("SELECT id FROM inventory_items WHERE name = 'CI ONU'")["id"]
    _vt = _t1["id"]
    _arr = _tc.post("/jobs/%d/arrived" % _vt, data={"_csrf": "ci", "next": "/", "lat": "23.8005", "lng": "90.4"}).status_code
    _va = one("SELECT arrived_at, arrived_lat, status FROM tickets WHERE id = %s", (_vt,))
    _vnote = one("SELECT body FROM ticket_replies WHERE ticket_id = %s ORDER BY id DESC LIMIT 1", (_vt,))["body"]
    setv("ticket_otp_on", "1")
    _jb = _tc.get("/jobs").get_data(as_text=True)
    _d0 = _tc.post("/jobs/%d/done" % _vt, data={"_csrf": "ci", "next": "/jobs", "note": "replaced ONU", "item": str(_item), "qty": "2"})
    _st0 = one("SELECT status FROM tickets WHERE id = %s", (_vt,))["status"]
    _otp = _tc.post("/jobs/%d/otp" % _vt, data={"_csrf": "ci", "next": "/jobs"})
    _sms = one("SELECT body FROM outbox WHERE subscriber_id = %s AND body LIKE %s ORDER BY id DESC LIMIT 1", (_asub["id"], "%code for complaint%"))
    _code = re.search(r"is (\d{6})", _sms["body"]).group(1) if _sms else ""
    _bad = "000000" if _code != "000000" else "111111"
    _tc.post("/jobs/%d/done" % _vt, data={"_csrf": "ci", "next": "/jobs", "note": "replaced ONU", "otp": _bad})
    _tries = one("SELECT status, otp_tries FROM tickets WHERE id = %s", (_vt,))
    _too_much = _tc.post("/jobs/%d/done" % _vt, data={"_csrf": "ci", "next": "/jobs", "note": "replaced ONU", "otp": _code,
                                                     "item": str(_item), "qty": "99"})
    _st_mid = one("SELECT status FROM tickets WHERE id = %s", (_vt,))["status"]
    _dn = _tc.post("/jobs/%d/done" % _vt, data={"_csrf": "ci", "next": "/jobs", "note": "replaced ONU", "otp": _code,
                                               "item": str(_item), "qty": "2"})
    _vend = one("SELECT status, otp_ok FROM tickets WHERE id = %s", (_vt,))
    _stock = one("SELECT qty FROM inventory_items WHERE id = %s", (_item,))["qty"]
    _mat = one("SELECT qty FROM ticket_materials WHERE ticket_id = %s", (_vt,))
    _move = one("SELECT COUNT(*) AS c FROM inventory_moves WHERE item_id = %s AND kind = 'out'", (_item,))["c"]
    _done_sms = one("SELECT COUNT(*) AS c FROM outbox WHERE subscriber_id = %s AND body LIKE %s", (_asub["id"], "%#" + str(_vt) + " is solved%"))["c"]
    _tview = adm.get("/tickets/%d" % _vt).get_data(as_text=True)
    setv("ticket_otp_on", "0")
    check(_arr == 302 and _va["arrived_at"] and abs(float(_va["arrived_lat"]) - 23.8005) < 1e-6 and _va["status"] == "pending"
          and "m from the saved location" in _vnote and "arrived " in _jb
          and "Customer's code" in _jb and _d0.headers["Location"].endswith("#done-%d" % _vt) and _st0 == "pending"
          and _otp.status_code == 302 and _code and _tries["status"] == "pending" and _tries["otp_tries"] == 1
          and _st_mid == "pending" and _dn.status_code == 302 and _vend["status"] == "resolved" and _vend["otp_ok"] == 1
          and _stock == 3 and _mat and _mat["qty"] == 2 and _move >= 1 and _done_sms >= 1 and "Materials used" in _tview
          and "Arrived" in _tview,
          "technician visit: I'm here with GPS (distance to the saved location), materials taken out of stock, Done needs the "
          "customer's SMS code (wrong code counted), the customer gets the solved SMS with the rating link")
    # staff app: a technician's phone gets a notification when a job is given to them
    import sender as _snd2
    import webpush as _wp2
    _pk = json.loads(_tc.get("/me/push/key").get_data(as_text=True))
    _pk_ok = (len(_pk.get("key") or "") > 80) if _wp2.available() else _pk.get("key") is None
    _keep_av2, _keep_keys2 = _wp2.available, _wp2.keys
    _wp2.available = lambda: True
    _wp2.keys = lambda cur: ("priv", "pub")
    _fake = {"endpoint": "https://fcm.googleapis.com/fcm/send/ci-tech-phone", "keys": {"p256dh": "B" * 87, "auth": "A" * 22}, "first": True}
    _psub = _tc.post("/me/push/subscribe", json=_fake, headers={"X-CSRF-Token": "ci"}).status_code
    _pbad = _tc.post("/me/push/subscribe", json=dict(_fake, endpoint="https://10.0.0.5/x"), headers={"X-CSRF-Token": "ci"}).status_code
    run("UPDATE staff_notifications SET pushed_at = NOW() WHERE pushed_at IS NULL")
    adm.post("/tickets/new", data={"_csrf": "ci", "customer": _asub["username"], "subject": "ci-push-job", "category": "connection",
                                   "priority": "urgent", "assigned_to": str(_tech_uid)})
    _pj = one("SELECT id FROM tickets WHERE subject = 'ci-push-job'")["id"]
    _sn = one("SELECT * FROM staff_notifications WHERE admin_id = %s AND title LIKE %s", (_tech_uid, "%%#%d%%" % _pj))
    adm.post("/tickets/new", data={"_csrf": "ci", "subject": "ci-push-self", "category": "other", "priority": "normal",
                                   "assigned_to": str(ids["admin"])})
    _self = one("SELECT COUNT(*) AS c FROM staff_notifications WHERE title LIKE %s", ("%ci-push-self%",))["c"]
    adm.post("/tickets/new", data={"_csrf": "ci", "subject": "ci-push-bulk", "category": "other", "priority": "normal"})
    _pb = one("SELECT id FROM tickets WHERE subject = 'ci-push-bulk'")["id"]
    adm.post("/tickets/bulk", data={"_csrf": "ci", "ids": [str(_pb)], "action": "assign", "assign_to": str(_tech_uid)})
    _bulk_n = one("SELECT COUNT(*) AS c FROM staff_notifications WHERE admin_id = %s AND title LIKE %s", (_tech_uid, "%ci-push-bulk%"))["c"]
    _ptest = json.loads(_tc.post("/me/push/test", headers={"X-CSRF-Token": "ci"}).get_data(as_text=True))
    _pushed = []
    _c4 = db.connect()
    with _c4.cursor() as _cur:
        _np = _snd2.staff_push_round(_c4, _cur, {"support_email": "noc@example.net"},
                                     send=lambda sub, data, *a, **k: (_pushed.append(data) or (201, "")))
        _cur.execute("SELECT COUNT(*) AS c FROM staff_notifications WHERE pushed_at IS NULL")
        _left = _cur.fetchone()["c"]
        _snd2.staff_push_round(_c4, _cur, {}, send=lambda *a, **k: (201, ""))
        _c4.commit()
    _c4.close()
    run("INSERT INTO staff_notifications (admin_id, title) VALUES (%s, 'ci gone')", (_tech_uid,))
    _c5 = db.connect()
    with _c5.cursor() as _cur:
        _snd2.staff_push_round(_c5, _cur, {}, send=lambda *a, **k: (410, "gone"))
    _c5.close()
    _wp2.available, _wp2.keys = _keep_av2, _keep_keys2
    _gone = one("SELECT COUNT(*) AS c FROM staff_push_subs WHERE admin_id = %s", (_tech_uid,))["c"]
    _th = _tc.get("/").get_data(as_text=True)
    _rhome = _rc2.get("/").get_data(as_text=True)
    _sw = _tc.get("/sw.js").get_data(as_text=True)
    _job_push = next((d for d in _pushed if "ci-push-job" in d["title"]), None)
    check(_pk_ok and _psub == 200 and _pbad == 400 and _sn and _sn["urgent"] == 1 and _sn["link"] == "/jobs"
          and "URGENT" in _sn["title"] and _self == 0 and _bulk_n == 1 and _ptest.get("ok") and _np >= 3 and _left == 0
          and _job_push and _job_push["staff"] == 1 and _job_push["url"] == "/jobs" and _job_push["urgent"] == 1 and _gone == 0
          and "data-staff-push" in _tc.get("/me/alerts").get_data(as_text=True) and "js/staff-push.js" in _th and "js/staff-push.js" in _rhome
          and "staff-push" in _sw and "requireInteraction" in _sw,
          "staff app: a technician turns on job alerts; every job given to them (new, bulk, board...) rings their phone "
          "(urgent stays on screen), not when they take it themselves; a gone phone is forgotten")
    # monthly clean-up: on the 1st, tickets closed before that month go (numbers kept per month); open ones stay
    _old = "TIMESTAMP(DATE_FORMAT(CURDATE() - INTERVAL 2 MONTH, '%%Y-%%m-10 10:00:00'))"
    run("INSERT INTO tickets (subscriber_id, username, subject, category, priority, status, assigned_to, created_by, created_at, "
        "closed_at, due_at, rating, source) VALUES (%s, %s, 'ci-purge-old', 'connection', 'normal', 'resolved', %s, 'admin', "
        + _old + " - INTERVAL 3 HOUR, " + _old + ", " + _old + " + INTERVAL 1 HOUR, 5, 'portal')", (_asub["id"], _asub["username"], _tech_uid))
    run("INSERT INTO tickets (subscriber_id, username, subject, category, priority, status, created_by, created_at, closed_at) "
        "VALUES (%s, %s, 'ci-purge-old-open', 'slow', 'normal', 'open', 'admin', " + _old + ", NULL)", (_asub["id"], _asub["username"]))
    run("INSERT INTO tickets (subscriber_id, username, subject, category, priority, status, created_by, created_at, closed_at) "
        "VALUES (%s, %s, 'ci-purge-now', 'slow', 'normal', 'closed', 'admin', NOW(), NOW())", (_asub["id"], _asub["username"]))
    _po = one("SELECT id FROM tickets WHERE subject = 'ci-purge-old'")["id"]
    run("INSERT INTO ticket_replies (ticket_id, author, body, internal, photo) VALUES (%s, 'tech', 'Done', 0, %s)", (_po, "t%d-00000000000000aa.png" % _po))
    _pdir = os.path.join(os.environ["PANEL_DATA_DIR"], "ticket_photos")
    os.makedirs(_pdir, exist_ok=True)
    _ppath = os.path.join(_pdir, "t%d-00000000000000aa.png" % _po)
    open(_ppath, "wb").write(b"x")
    _month_key = _dt.date.today().strftime("%Y-%m")
    _old_month = (_dt.date.today().replace(day=1) - _dt.timedelta(days=40)).strftime("%Y-%m")
    setv("ticket_purge_on", "1"); setv("ticket_purge_month", "")
    _c6 = db.connect()
    with _c6.cursor() as _cur:
        _n_old = _cur.execute("SELECT 1 FROM tickets WHERE status IN ('resolved', 'closed') AND COALESCE(closed_at, updated_at) < %s",
                              (_dt.date.today().replace(day=1),))
        _gone1 = _tl.purge_closed(_c6, _cur, db.load_settings(_cur), os.environ["PANEL_DATA_DIR"])
        _gone2 = _tl.purge_closed(_c6, _cur, db.load_settings(_cur), os.environ["PANEL_DATA_DIR"])
    _c6.close()
    _left_t = {r["subject"] for r in run_q("SELECT subject FROM tickets WHERE subject LIKE %s", ("ci-purge-%",))}
    _st_all = one("SELECT * FROM ticket_month_stats WHERE month = %s AND kind = 'all'", (_old_month,))
    _st_tech = one("SELECT * FROM ticket_month_stats WHERE month = %s AND kind = 'tech' AND ref = %s", (_old_month, str(_tech_uid)))
    _rp2 = adm.get("/tickets/report").get_data(as_text=True)
    check(_gone1 == _n_old and _gone1 >= 1 and _gone2 == 0 and _left_t == {"ci-purge-old-open", "ci-purge-now"}
          and not run_q("SELECT id FROM ticket_replies WHERE ticket_id = %s", (_po,)) and not os.path.exists(_ppath)
          and one("SELECT svalue FROM settings WHERE skey = 'ticket_purge_month'")["svalue"] == _month_key
          and _st_all and _st_all["n"] >= 1 and _st_all["rating_n"] >= 1 and _st_all["portal"] >= 1 and _st_all["met"] >= 1
          and _st_tech and _st_tech["n"] >= 1 and _st_tech["fix_sum"] >= 180 and "Past months" in _rp2 and _old_month in _rp2,
          "tickets: on the 1st, tickets closed before that month are removed with their messages and photos (open ones stay); "
          "each month's numbers stay on Report > Past months; once a month only")
    # subscriber list: the expiry shows the date and the time the package ends
    run("UPDATE subscribers SET expiry_date = CURDATE() + INTERVAL 400 DAY, expiry_time = '14:30' WHERE id = %s", (_asub["id"],))
    run("UPDATE subscribers SET expiry_date = CURDATE() + INTERVAL 399 DAY, expiry_time = NULL WHERE id = %s", (_rsub["id"],))
    run("UPDATE plans SET fixed_expire_time = NULL WHERE id = (SELECT plan_id FROM subscribers WHERE id = %s)", (_rsub["id"],))
    _sl = adm.get("/subscribers?sort=expiry&dir=desc&per=500").get_data(as_text=True)
    _i_a, _i_r = _sl.find("/subscribers/%d\"" % _asub["id"]), _sl.find("/subscribers/%d\"" % _rsub["id"])
    _cell_a = _sl[_i_a:_i_a + 6000]
    _cell_r = _sl[_i_r:_i_r + 6000]
    check(_i_a != -1 and _i_r != -1 and "02:30 PM" in _cell_a and "11:59 PM" in _cell_r and _i_a < _i_r,
          "subscriber list: Expiration shows the date and the end time (the customer's own, else the package's, else 11:59 PM)")
    # packages: a package given on the Allocation page is never free; a renewal costs the days it adds
    run("INSERT INTO plans (name, label, description, price, validity_days, duration, duration_type, policy_group, download_mbps, upload_mbps) "
        "VALUES ('ciprobe', 'CI probe 20M', 'probe', 800, 30, 30, 'day', '', 20, 20)")
    _ppid = one("SELECT id FROM plans WHERE name = 'ciprobe'")["id"]
    _have = [str(r["plan_id"]) for r in run_q("SELECT plan_id FROM user_plans WHERE user_id = %s", (ids["reseller"],))]
    adm.post("/allocation/save", data={"_csrf": "ci", "user_id": str(ids["reseller"]), "plans": _have + [str(_ppid)]})
    _alloc_price = one("SELECT price FROM user_plans WHERE user_id = %s AND plan_id = %s", (ids["reseller"], _ppid))["price"]
    run("UPDATE panel_admins SET balance = 1000 WHERE id = %s", (ids["reseller"],))
    _old_plan = one("SELECT plan_id FROM subscribers WHERE id = %s", (_rsub["id"],))["plan_id"]
    run("UPDATE subscribers SET plan_id = %s WHERE id = %s", (_ppid, _rsub["id"]))
    _rc2.post("/subscribers/%d/renew" % _rsub["id"], data={"_csrf": "ci", "days": "30", "amount": "0"})
    _b1 = float(one("SELECT balance FROM panel_admins WHERE id = %s", (ids["reseller"],))["balance"])
    run("UPDATE user_plans SET price = NULL WHERE user_id = %s AND plan_id = %s", (ids["reseller"], _ppid))
    run("UPDATE panel_admins SET balance = 1000 WHERE id = %s", (ids["reseller"],))
    _rc2.post("/subscribers/%d/renew" % _rsub["id"], data={"_csrf": "ci", "days": "30", "amount": "0"})
    _b2 = float(one("SELECT balance FROM panel_admins WHERE id = %s", (ids["reseller"],))["balance"])
    run("UPDATE user_plans SET price = 400 WHERE user_id = %s AND plan_id = %s", (ids["reseller"], _ppid))
    run("UPDATE panel_admins SET balance = 1000 WHERE id = %s", (ids["reseller"],))
    _rc2.post("/subscribers/%d/renew" % _rsub["id"], data={"_csrf": "ci", "days": "60", "amount": "0"})
    _b3 = float(one("SELECT balance FROM panel_admins WHERE id = %s", (ids["reseller"],))["balance"])
    _e0 = one("SELECT expiry_date FROM subscribers WHERE id = %s", (_rsub["id"],))["expiry_date"]
    _rc2.post("/subscribers/%d/renew" % _rsub["id"], data={"_csrf": "ci", "days": "3650", "amount": "0"})
    _b4 = float(one("SELECT balance FROM panel_admins WHERE id = %s", (ids["reseller"],))["balance"])
    _e1 = one("SELECT expiry_date FROM subscribers WHERE id = %s", (_rsub["id"],))["expiry_date"]
    run("UPDATE subscribers SET plan_id = %s WHERE id = %s", (_old_plan, _rsub["id"]))
    _mp = _rc2.get("/my-packages").get_data(as_text=True)
    _none = adm.post("/allocation/save", data={"_csrf": "ci", "user_id": str(ids["subreseller"])}, follow_redirects=True).get_data(as_text=True)
    _blank = adm.post("/plans/save", data={"_csrf": "ci", "id": str(_ppid), "description": "probe", "duration": "30",
                                           "duration_type": "day", "price": "", "pool_name": ""}, follow_redirects=True).get_data(as_text=True)
    _pr_after = float(one("SELECT price FROM plans WHERE id = %s", (_ppid,))["price"])
    check(float(_alloc_price) == 800 and _b1 == 200 and _b2 == 200 and _b3 == 200 and _b4 == 200 and _e1 == _e0
          and "CI probe 20M" in _mp and "no package" in _none and "Enter the price" in _blank and _pr_after == 800,
          "packages: Allocation gives a package at its own price; no price set = the package price, never free; 60 days of a "
          "30-day package cost twice; 10 years at once is refused when the balance cannot pay it; a blank price is refused")
    # monthly renew (Users > Roles > Reseller > Subscriber > Monthly Renew): a 30-day package renews to the same date
    # next month for one month's price
    _rid = ids["reseller"]
    _rperm = adm.get("/roles/reseller/permissions").get_data(as_text=True)
    _ticked0 = 'name="sub.monthly_renew"' in _rperm and 'name="sub.monthly_renew" value="1" checked' not in _rperm
    run("INSERT INTO role_funcs (role, fkey, allowed) VALUES ('reseller', 'sub.monthly_renew', 1) ON DUPLICATE KEY UPDATE allowed = 1")
    _rperm2 = adm.get("/roles/reseller/permissions").get_data(as_text=True)
    run("UPDATE subscribers SET plan_id = %s WHERE id = %s", (_ppid, _rsub["id"]))
    run("UPDATE user_plans SET price = 400 WHERE user_id = %s AND plan_id = %s", (_rid, _ppid))

    def _renew_from(day):
        run("UPDATE subscribers SET expiry_date = %s WHERE id = %s", (day, _rsub["id"]))
        run("UPDATE panel_admins SET balance = 1000 WHERE id = %s", (_rid,))
        _rc2.post("/subscribers/%d/renew" % _rsub["id"], data={"_csrf": "ci", "days": "30", "amount": "0"})
        return (one("SELECT expiry_date FROM subscribers WHERE id = %s", (_rsub["id"],))["expiry_date"],
                1000 - float(one("SELECT balance FROM panel_admins WHERE id = %s", (_rid,))["balance"]))
    _y = _dt.date.today().year + 1
    _m1 = _renew_from(_dt.date(_y, 1, 5))
    _m2 = _renew_from(_dt.date(_y, 1, 31))
    _m3 = _renew_from(_dt.date(_y, 2, 5))
    run("UPDATE role_funcs SET allowed = 0 WHERE role = 'reseller' AND fkey = 'sub.monthly_renew'")
    _d1 = _renew_from(_dt.date(_y, 1, 5))
    run("DELETE FROM role_funcs WHERE role = 'reseller' AND fkey = 'sub.monthly_renew'")
    run("UPDATE subscribers SET plan_id = %s WHERE id = %s", (_old_plan, _rsub["id"]))
    _feb_end = _dt.date(_y, 3, 1) - _dt.timedelta(days=1)
    check(_ticked0 and "Monthly Renew" in _rperm2
          and _m1 == (_dt.date(_y, 2, 5), 400.0) and _m2 == (_feb_end, 400.0) and _m3 == (_dt.date(_y, 3, 5), 400.0)
          and _d1 == (_dt.date(_y, 2, 4), 400.0),
          "monthly renew: ticked on the Reseller role (Subscriber tab), a 30-day package renews 5 Jan -> 5 Feb "
          "(31 Jan -> end of Feb, 5 Feb -> 5 Mar) for one month's price; off = 30 days")
    _menus = [client(ids[k]).get("/").get_data(as_text=True) for k in ("reseller", "subreseller")]
    _gone = [_rc2.get(u).status_code for u in ("/my-profit", "/my-profit.csv")]
    check(all('href="/my-profit"' not in m and "My Profit" not in m for m in _menus) and _gone == [404, 404]
          and "rep.myprofit" not in adm.get("/roles/reseller/permissions").get_data(as_text=True),
          "My Profit is gone: no menu item, no page, no CSV and no permission tick")
    # activation page: the customer's expiry shows the date and the time it ends
    run("UPDATE subscribers SET expiry_date = '2027-01-17', expiry_time = NULL WHERE id = %s", (_asub["id"],))
    run("UPDATE plans SET fixed_expire_time = NULL WHERE id = (SELECT plan_id FROM subscribers WHERE id = %s)", (_asub["id"],))
    _lk1 = json.loads(adm.get("/subscribers/lookup?q=%s" % _asub["username"]).get_data(as_text=True))["items"]
    run("UPDATE subscribers SET expiry_time = '14:30' WHERE id = %s", (_asub["id"],))
    _lk2 = json.loads(adm.get("/subscribers/lookup?q=%s" % _asub["username"]).get_data(as_text=True))["items"]
    _e1 = next(i["expiry"] for i in _lk1 if i["id"] == _asub["id"])
    _e2 = next(i["expiry"] for i in _lk2 if i["id"] == _asub["id"])
    check(_e1 == "17 Jan 2027 11:59 PM" and _e2 == "17 Jan 2027 2:30 PM",
          "activation page: Expires shows the date and time (the customer's own, else the package's, else 11:59 PM)")
    # Add Package: a mistake keeps what was typed and marks the box; a deleted policy is named; fees are checkboxes
    _fee_id = one("SELECT id FROM fees ORDER BY id LIMIT 1")
    _np = adm.post("/plans/save", data={"_csrf": "ci", "name": "cinewpkg", "description": "CI New Pkg", "price": "750", "duration": "1",
                                        "duration_type": "month", "pool_name": "", "quota_daily_gb": "12",
                                        "fees": [str(_fee_id["id"])] if _fee_id else []})
    _npt = _np.get_data(as_text=True)
    _np2 = adm.post("/plans/save", data={"_csrf": "ci", "name": "cinewpkg", "description": "CI New Pkg", "price": "abc", "duration": "30",
                                         "duration_type": "day", "pool_name": "", "policy_group": ""}).get_data(as_text=True)
    run("UPDATE plans SET policy_group = 'ci-gone-policy' WHERE id = %s", (_ppid,))
    _ed = adm.get("/plans/%d/edit" % _ppid).get_data(as_text=True)
    check(_np.status_code == 200 and 'value="cinewpkg"' in _npt and 'value="CI New Pkg"' in _npt and 'value="750"' in _npt
          and 'value="12"' in _npt and 'option value="month" selected' in _npt and 'field bad' in _npt and "Choose a Policy" in _npt
          and (not _fee_id or ('name="fees" value="%d" checked' % _fee_id["id"]) in _npt)
          and not one("SELECT id FROM plans WHERE name = 'cinewpkg'")
          and "field bad" in _np2 and ("Check the price" in _np2 or "must be a number" in _np2)
          and "ci-gone-policy" in _ed and "was deleted" in _ed and 'type="checkbox" name="fees"' in _ed
          and "Display name (Description)" in _ed and "Saved for later" in _ed and "Not printed yet" in _ed,
          "Add Package: a mistake keeps everything typed and marks the box red; a deleted policy is named; fees are checkboxes; "
          "settings nothing uses yet are labelled so")
    # subscriber page: Why Refused only for one's own customers; balance never below zero; Due counts an expired
    # package; Enable / Disable Net each need their own tick
    _dg_other = _rc2.get("/diagnose?user=%s" % _asub["username"]).get_data(as_text=True)
    _dg_own = _rc2.get("/diagnose?user=%s" % _rsub["username"]).get_data(as_text=True)
    run("UPDATE subscribers SET balance = 50, status = 'active', net_disabled = 0, expiry_date = CURDATE() - INTERVAL 3 DAY "
        "WHERE id = %s", (_asub["id"],))
    adm.post("/subscribers/%d/balance" % _asub["id"], data={"_csrf": "ci", "amount": "-500"})
    _bal_after = float(one("SELECT balance FROM subscribers WHERE id = %s", (_asub["id"],))["balance"])
    _pp = float(one("SELECT p.price FROM subscribers s JOIN plans p ON p.id = s.plan_id WHERE s.id = %s", (_asub["id"],))["price"] or 0)
    _sv = adm.get("/subscribers/%d" % _asub["id"]).get_data(as_text=True)
    _due_txt = "%.2f" % max(_pp - 50, 0)
    run("INSERT INTO role_funcs (role, fkey, allowed) VALUES ('support', 'sub.net_on', 1), ('support', 'sub.net_off', 0) "
        "ON DUPLICATE KEY UPDATE allowed = VALUES(allowed)")
    _net_off = st.post("/subscribers/%d/net" % _asub["id"], data={"_csrf": "ci"}).status_code
    _still_on = one("SELECT net_disabled FROM subscribers WHERE id = %s", (_asub["id"],))["net_disabled"]
    run("DELETE FROM role_funcs WHERE role = 'support' AND fkey IN ('sub.net_on', 'sub.net_off')")
    check("No customer of yours" in _dg_other and "Open subscriber" not in _dg_other and "Open subscriber" in _dg_own
          and _bal_after == 50 and ("package expired" in _sv if _pp > 50 else True) and _due_txt in _sv
          and _net_off == 403 and _still_on == 0,
          "subscriber page: Why Refused shows a reseller only their own customers; a balance never goes below zero; "
          "Due includes an expired package; turning the internet off needs Disable Net")
    # side menu: Monthly statement sits under Accounting (after Dues), no longer under Users
    _hm = adm.get("/").get_data(as_text=True)
    _i_dues, _i_st, _i_users = _hm.find('href="/dues"'), _hm.find('href="/statements"'), _hm.find('href="/admins"')
    _acct_end = _hm.find('href="/inventory"')
    _st_support = st.get("/statements").status_code
    check(_i_dues != -1 and _i_dues < _i_st and (_acct_end == -1 or _i_st < _acct_end) and _hm.count('href="/statements"') == 1
          and _st_support == 200,
          "side menu: Monthly statement is under Accounting (once), and Accounting users can open it")

    # ================= permission ticks that used to do nothing
    def rf(role, **keys):
        for k, v in keys.items():
            run("INSERT INTO role_funcs (role, fkey, allowed) VALUES (%s, %s, %s) ON DUPLICATE KEY UPDATE allowed = VALUES(allowed)",
                (role, k.replace("__", "."), 1 if v else 0))
    _snap_rf = run_q("SELECT role, fkey, allowed FROM role_funcs WHERE role IN ('support', 'reseller')")
    # a group's Module switch off turns the whole group off (Manage Invoices > View alone opens nothing)
    rf("support", inv__module=0, pay__module=0, inv__view=1)
    _pay_gate = st.get("/payments").status_code
    rf("support", pay__module=1)
    _pay_ok = st.get("/payments").status_code
    # logs: each log page its own tick
    rf("support", log__login=1, log__act=0, log__sess=0)
    _lg = [st.get(u).status_code for u in ("/logs/radius-logins", "/logs?tab=activity", "/logs/sessions")]
    # My Profile > Change Photo
    rf("reseller", prof__photo=0)
    _ph_off = _rc2.post("/profile/photo/save", data={"_csrf": "ci", "remove": "1"}).status_code
    rf("reseller", prof__photo=1)
    _ph_on = _rc2.post("/profile/photo/save", data={"_csrf": "ci", "remove": "1"}).status_code
    # Custom Expiry - Disable Time hides the time box (never for the administrator)
    rf("reseller", sub__custom_expiry_nt=1)
    _act_r = _rc2.get("/subscribers/activation").get_data(as_text=True)
    _act_a = adm.get("/subscribers/activation").get_data(as_text=True)
    # Mid-Period Package Change
    _other = one("SELECT up.plan_id FROM user_plans up WHERE up.user_id = %s AND up.plan_id <> (SELECT plan_id FROM subscribers "
                 "WHERE id = %s) LIMIT 1", (ids["reseller"], _rsub["id"]))
    run("UPDATE subscribers SET expiry_date = CURDATE() + INTERVAL 10 DAY, status = 'active' WHERE id = %s", (_rsub["id"],))
    import mod_subs as _ms
    _mid = None
    if _other:
        with flask_app.test_request_context("/"):
            from flask import g as _fg
            import core as _core
            _fg.me = one("SELECT id, username, full_name, role, is_active, balance, photo FROM panel_admins WHERE id = %s", (ids["reseller"],))
            _fg.perms = _core.load_perms("reseller")
            _fg.funcs = _core.load_funcs("reseller", _fg.perms)
            _sr = one("SELECT * FROM subscribers WHERE id = %s", (_rsub["id"],))
            _mid = _ms.activate_one(_sr, one("SELECT * FROM plans WHERE id = %s", (_other["plan_id"],)), 30, False, "cash", 0)
            _core.get_db().rollback()
    # Manage Profit: off = the profits stay as they were
    _sub_user = one("SELECT id, username FROM panel_admins WHERE id = %s", (ids["subreseller"],))
    _rp_plan = one("SELECT up.plan_id, up.price FROM user_plans up WHERE up.user_id = %s AND up.price IS NOT NULL LIMIT 1", (ids["reseller"],))
    _prof_off = _prof_on = None
    if _rp_plan:
        rf("reseller", pkg__profit=0)
        _rc2.post("/my-users/%d/packages" % _sub_user["id"], data={"_csrf": "ci", "price_%d" % _rp_plan["plan_id"]: str(_rp_plan["price"]),
                                                                    "sp_%d" % _rp_plan["plan_id"]: "99"})
        _prof_off = one("SELECT sub_profit FROM user_plans WHERE user_id = %s AND plan_id = %s", (_sub_user["id"], _rp_plan["plan_id"]))
        rf("reseller", pkg__profit=1)
        _rc2.post("/my-users/%d/packages" % _sub_user["id"], data={"_csrf": "ci", "price_%d" % _rp_plan["plan_id"]: str(_rp_plan["price"]),
                                                                    "sp_%d" % _rp_plan["plan_id"]: "99"})
        _prof_on = one("SELECT sub_profit FROM user_plans WHERE user_id = %s AND plan_id = %s", (_sub_user["id"], _rp_plan["plan_id"]))
    run("DELETE FROM role_funcs WHERE role IN ('support', 'reseller')")
    for r in _snap_rf:
        run("INSERT INTO role_funcs (role, fkey, allowed) VALUES (%s, %s, %s)", (r["role"], r["fkey"], r["allowed"]))
    check(_pay_gate == 403 and _pay_ok == 200 and _lg == [200, 403, 403] and _ph_off == 403 and _ph_on == 302
          and '<div class="field" hidden><label class="lbl" for="act-exp-time">' in _act_r
          and '<div class="field" ><label class="lbl" for="act-exp-time">' in _act_a
          and (_mid is None or (not _mid["ok"] and "Mid-Period Package Change" in _mid["error"]))
          and (_prof_off is None or float(_prof_off["sub_profit"] or 0) != 99) and (_prof_on is None or float(_prof_on["sub_profit"]) == 99),
          "permission ticks now work: a group's Module off closes the group; each log page has its own tick; Change Photo; "
          "Disable Time hides the time box; Mid-Period Package Change; Manage Profit")

    # ================= new features behind ticks
    # Transfer Subscribers + Subscriber Limitation
    run("INSERT INTO tickets (subscriber_id, username, subject, status, created_by, seller) VALUES (%s, %s, 'ci-transfer-ticket', 'open', 'admin', '')",
        (_asub["id"], _asub["username"]))
    _old_owner = one("SELECT created_by FROM subscribers WHERE id = %s", (_asub["id"],))["created_by"]
    _tr = adm.post("/subscribers/bulk", data={"_csrf": "ci", "action": "transfer", "to_user": _rname, "ids": [str(_asub["id"])]})
    _tr_owner = one("SELECT created_by FROM subscribers WHERE id = %s", (_asub["id"],))["created_by"]
    _tr_tk = one("SELECT seller FROM tickets WHERE subject = 'ci-transfer-ticket'")["seller"]
    _cnt = one("SELECT COUNT(*) AS c FROM subscribers WHERE created_by = %s", (_rname,))["c"]
    run("UPDATE panel_admins SET max_subs = %s WHERE id = %s", (_cnt, ids["reseller"]))
    _spare = one("SELECT id FROM subscribers WHERE created_by = %s AND id <> %s LIMIT 1", (_old_owner, _asub["id"]))
    _tr2 = adm.post("/subscribers/bulk", data={"_csrf": "ci", "action": "transfer", "to_user": _rname, "ids": [str(_spare["id"])]},
                    follow_redirects=True).get_data(as_text=True) if _spare else ""
    _spare_owner = one("SELECT created_by FROM subscribers WHERE id = %s", (_spare["id"],))["created_by"] if _spare else None
    _new_full = _rc2.post("/subscribers/new", data={"_csrf": "ci", "username": "ci.over.limit", "password": "pass1234", "phone": "",
                                                    "status": "active"}).get_data(as_text=True)
    run("UPDATE panel_admins SET max_subs = NULL WHERE id = %s", (ids["reseller"],))
    _tr_res = _rc2.post("/subscribers/bulk", data={"_csrf": "ci", "action": "transfer", "to_user": _sub_user["username"],
                                                   "ids": [str(_asub["id"])]}).status_code
    adm.post("/subscribers/bulk", data={"_csrf": "ci", "action": "transfer", "to_user": _old_owner, "ids": [str(_asub["id"])]})
    check(_tr.status_code == 302 and _tr_owner == _rname and _tr_tk == _rname and (not _spare or (_spare_owner == _old_owner and "at most" in _tr2))
          and "No room for a new customer" in _new_full and _tr_res == 403
          and one("SELECT created_by FROM subscribers WHERE id = %s", (_asub["id"],))["created_by"] == _old_owner,
          "Transfer Subscribers: moves customers (and their open tickets) to another reseller; off for resellers unless ticked; "
          "Subscriber Limitation stops transfers and new customers past the limit")
    # Login Link
    _ll = adm.post("/subscribers/%d/login-link" % _asub["id"], data={"_csrf": "ci"}).get_data(as_text=True)
    _tok = re.search(r"/portal/link/([A-Za-z0-9_\-]+)", _ll)
    _pc2 = flask_app.test_client()
    _l1 = _pc2.get("/portal/link/%s" % _tok.group(1)) if _tok else None
    with _pc2.session_transaction() as _s2:
        _cid = _s2.get("cid")
    _pc3 = flask_app.test_client()
    _l2 = _pc3.get("/portal/link/%s" % _tok.group(1)) if _tok else None
    check(bool(_tok) and _l1.status_code == 302 and _l1.headers["Location"].endswith("/portal") and _cid == _asub["id"]
          and _l2.status_code == 302 and "/portal/login" in _l2.headers["Location"]
          and one("SELECT COUNT(*) AS c FROM portal_login_links WHERE subscriber_id = %s AND used_at IS NOT NULL", (_asub["id"],))["c"] >= 1,
          "Login Link: a one-time link signs the customer in to the portal once; a second use goes to the login page")
    # Revert Last Invoice (office renewal, then a reseller's renewal with its cost refunded)
    run("UPDATE subscribers SET expiry_date = CURDATE() + INTERVAL 5 DAY, status = 'active', balance = 0 WHERE id = %s", (_asub["id"],))
    _e_before = one("SELECT expiry_date FROM subscribers WHERE id = %s", (_asub["id"],))["expiry_date"]
    adm.post("/subscribers/%d/renew" % _asub["id"], data={"_csrf": "ci", "days": "30", "amount": "100"})
    _pay = one("SELECT * FROM payments WHERE subscriber_id = %s ORDER BY id DESC LIMIT 1", (_asub["id"],))
    _svr = adm.get("/subscribers/%d" % _asub["id"]).get_data(as_text=True)
    _rv = adm.post("/subscribers/%d/revert" % _asub["id"], data={"_csrf": "ci", "payment_id": str(_pay["id"])})
    _e_after = one("SELECT expiry_date FROM subscribers WHERE id = %s", (_asub["id"],))["expiry_date"]
    _gone = bool(one("SELECT id FROM payments WHERE id = %s AND voided_at IS NOT NULL", (_pay["id"],)))      # marked void, not deleted
    run("UPDATE panel_admins SET balance = 1000 WHERE id = %s", (ids["reseller"],))
    run("UPDATE subscribers SET expiry_date = CURDATE() + INTERVAL 5 DAY, status = 'active' WHERE id = %s", (_rsub["id"],))
    _rc2.post("/subscribers/%d/renew" % _rsub["id"], data={"_csrf": "ci", "days": "30", "amount": "0"})
    _b_mid = float(one("SELECT balance FROM panel_admins WHERE id = %s", (ids["reseller"],))["balance"])
    _rpay = one("SELECT id FROM payments WHERE subscriber_id = %s ORDER BY id DESC LIMIT 1", (_rsub["id"],))
    _rv_res = _rc2.post("/subscribers/%d/revert" % _rsub["id"], data={"_csrf": "ci", "payment_id": str(_rpay["id"])}).status_code
    adm.post("/subscribers/%d/revert" % _rsub["id"], data={"_csrf": "ci", "payment_id": str(_rpay["id"])})
    _b_back = float(one("SELECT balance FROM panel_admins WHERE id = %s", (ids["reseller"],))["balance"])
    check(_pay["prev_expiry"] == _e_before and "Revert Last Invoice" in _svr and _rv.status_code == 302 and _e_after == _e_before and _gone
          and _b_mid < 1000 and _rv_res == 403 and _b_back == 1000,
          "Revert Last Invoice: the last renewal is undone (expiry back, payment removed, the reseller's cost refunded); off for "
          "resellers unless ticked")
    # exports and the payment gateway log
    _ex = [adm.get(u) for u in ("/logs/export.csv?tab=activity", "/logs/export.csv", "/logs/sessions.csv", "/documents/export.csv",
                                "/inventory/export.csv", "/cashflow/categories.csv", "/logs/payments?csv=1")]
    _pg = adm.get("/logs/payments").get_data(as_text=True)
    _ex_res = _rc2.get("/logs/payments").status_code
    check(all(r.status_code == 200 and r.mimetype == "text/csv" for r in _ex) and "Payment gateway" in _pg and _ex_res == 403,
          "exports: logs, sessions, documents, inventory and cashflow categories as CSV; payment gateway log for the office")
    # invoice (extra charge) mass actions
    run("INSERT INTO sub_charges (subscriber_id, name, amount, created_by) VALUES (%s, 'ci-mass-fee', 77, 'admin')", (_asub["id"],))
    _chid = one("SELECT id FROM sub_charges WHERE name = 'ci-mass-fee'")["id"]
    adm.post("/subscribers/charges/bulk", data={"_csrf": "ci", "action": "paid", "ids": [str(_chid)]})
    _c1 = one("SELECT paid FROM sub_charges WHERE id = %s", (_chid,))["paid"]
    _p1 = one("SELECT COUNT(*) AS c FROM payments WHERE subscriber_id = %s AND note = 'Extra fee: ci-mass-fee'", (_asub["id"],))["c"]
    adm.post("/subscribers/charges/bulk", data={"_csrf": "ci", "action": "unpaid", "ids": [str(_chid)]})
    _c2 = one("SELECT paid FROM sub_charges WHERE id = %s", (_chid,))["paid"]
    _p2 = one("SELECT COUNT(*) AS c FROM payments_live WHERE subscriber_id = %s AND note = 'Extra fee: ci-mass-fee'", (_asub["id"],))["c"]
    adm.post("/subscribers/charges/bulk", data={"_csrf": "ci", "action": "delete", "ids": [str(_chid)]})
    _chp = adm.get("/subscribers/charges").get_data(as_text=True)
    check(_c1 == 1 and _p1 == 1 and _c2 == 0 and _p2 == 0 and not one("SELECT id FROM sub_charges WHERE id = %s", (_chid,))
          and "data-ch-all" in _chp,
          "invoice mass actions: tick charges, mark paid (payment recorded), mark unpaid (payment removed) or delete")
    # User Packages > Delete
    _rm_used = adm.post("/admins/%d/packages/%d/remove" % (ids["reseller"], one("SELECT plan_id FROM subscribers WHERE id = %s", (_rsub["id"],))["plan_id"]),
                        data={"_csrf": "ci"}, follow_redirects=True).get_data(as_text=True)
    adm.post("/admins/%d/packages/%d/remove" % (ids["reseller"], _ppid), data={"_csrf": "ci"})
    _rm_gone = not one("SELECT plan_id FROM user_plans WHERE user_id = %s AND plan_id = %s", (ids["reseller"], _ppid))
    check("Not removed" in _rm_used and _rm_gone,
          "User Packages > Delete: removes a package from a user, not while their customers use it")
    # admin dashboard: no Live throughput card and no Subscriber status chart
    _dash = adm.get("/").get_data(as_text=True)
    check("Live throughput" not in _dash and "Subscriber status" not in _dash and "status-mix" not in _dash
          and "Active subscribers" in _dash,
          "admin dashboard: the Live throughput card and the Subscriber status chart are gone, the other cards stay")
    # Edit Package: a new Policy reaches every customer of the package (and, if asked, online ones reconnect now)
    run("INSERT INTO radgroupreply (groupname, attribute, op, value) VALUES ('ci-pol-a', 'Mikrotik-Rate-Limit', ':=', '10M/10M'), "
        "('ci-pol-b', 'Mikrotik-Rate-Limit', ':=', '20M/20M')")
    _pl = one("SELECT * FROM plans WHERE id = (SELECT plan_id FROM subscribers WHERE id = %s)", (_asub["id"],))
    _form = {"_csrf": "ci", "id": str(_pl["id"]), "description": _pl["description"] or _pl["label"], "price": str(_pl["price"] or 0),
             "duration": str(_pl["duration"] or 30), "duration_type": _pl["duration_type"] or "day", "pool_name": _pl["pool_name"] or "",
             "policy_group": "ci-pol-a"}
    adm.post("/plans/save", data=_form)
    _ga = [r["groupname"] for r in run_q("SELECT groupname FROM radusergroup WHERE username = %s", (_asub["username"],))]
    run("UPDATE subscribers SET status = 'active', expiry_date = CURDATE() + INTERVAL 20 DAY, quota_hit = '', net_disabled = 0 WHERE id = %s",
        (_asub["id"],))
    run("INSERT INTO radacct (acctsessionid, acctuniqueid, username, nasipaddress, acctstarttime, acctupdatetime) "
        "VALUES ('ci-kick-s', 'ci-kick-u', %s, '10.10.0.1', NOW(), NOW())", (_asub["username"],))
    run("DELETE FROM coa_queue WHERE username = %s", (_asub["username"],))
    _sv_b = adm.post("/plans/save", data=dict(_form, policy_group="ci-pol-b", kick_online="1"), follow_redirects=True).get_data(as_text=True)
    _gb = [r["groupname"] for r in run_q("SELECT groupname FROM radusergroup WHERE username = %s", (_asub["username"],))]
    _kq = one("SELECT COUNT(*) AS c FROM coa_queue WHERE username = %s AND reason = 'package changed'", (_asub["username"],))["c"]
    _sv_same = adm.post("/plans/save", data=dict(_form, policy_group="ci-pol-b"), follow_redirects=True).get_data(as_text=True)
    _ed_pg = adm.get("/plans/%d/edit" % _pl["id"]).get_data(as_text=True)
    run("DELETE FROM radacct WHERE acctuniqueid = 'ci-kick-u'")
    check("ci-pol-a" in _ga and "ci-pol-b" in _gb and "ci-pol-a" not in _gb and _kq == 1 and "moved to the new settings" in _sv_b
          and "reconnect" in _sv_b and "moved to the new settings" not in _sv_same and "Reconnect this package" in _ed_pg,
          "Edit Package: a new Policy reaches every customer of the package at once; online ones can be reconnected now; "
          "saving without a policy change touches nobody")
    # subscriber page: no Live sessions box at the bottom (the Session Log tab has the sessions)
    run("INSERT INTO radacct (acctsessionid, acctuniqueid, username, nasipaddress, acctstarttime, acctupdatetime) "
        "VALUES ('ci-live-s', 'ci-live-u', %s, '10.10.0.1', NOW(), NOW())", (_asub["username"],))
    _svl = adm.get("/subscribers/%d" % _asub["id"]).get_data(as_text=True)
    run("DELETE FROM radacct WHERE acctuniqueid = 'ci-live-u'")
    check("Live sessions" not in _svl and 'data-tab="sessions"' in _svl,
          "subscriber page: the Live sessions box is gone; sessions are under the Session Log tab")
    # CoA log: a disconnect that cannot be sent is recorded with the reason; resellers see router names, not IPs
    run("UPDATE radacct SET acctstoptime = NOW() WHERE username = %s AND acctstoptime IS NULL", (_asub["username"],))
    run("INSERT INTO radacct (acctsessionid, acctuniqueid, username, nasipaddress, acctstarttime, acctupdatetime) "
        "VALUES ('ci-coa-s', 'ci-coa-u', %s, '10.99.99.99', NOW(), NOW())", (_asub["username"],))
    _kk = adm.post("/subscribers/%d/kick" % _asub["id"], data={"_csrf": "ci"}, follow_redirects=True).get_data(as_text=True)
    _ns = one("SELECT message, ok FROM coa_log WHERE username = %s ORDER BY id DESC LIMIT 1", (_asub["username"],))
    _cv = adm.get("/subscribers/%d" % _asub["id"]).get_data(as_text=True)
    _cv_tab = _cv[_cv.find('id="tab-coa"'):_cv.find('id="tab-coa"') + 3000]
    run("DELETE FROM radacct WHERE acctuniqueid = 'ci-coa-u'")
    _nas = one("SELECT nasname, shortname FROM nas WHERE shortname <> '' LIMIT 1")
    run("INSERT INTO coa_log (username, nas_ip, ok, message, created_by) VALUES (%s, %s, 1, %s, 'admin')",
        (_rsub["username"], _nas["nasname"], "Disconnect-ACK from %s" % _nas["nasname"]))
    _rv_page = _rc2.get("/subscribers/%d" % _rsub["id"]).get_data(as_text=True)
    _rv_tab = _rv_page[_rv_page.find('id="tab-coa"'):_rv_page.find('id="tab-coa"') + 3000]
    setv("coa_log", "0")
    _off = adm.get("/subscribers/%d" % _asub["id"]).get_data(as_text=True)
    setv("coa_log", "1")
    check(_ns and not _ns["ok"] and _ns["message"].startswith("Not sent") and "not in the NAS list" in _kk
          and "Not sent" in _cv_tab and _nas["nasname"] not in _rv_tab and _nas["shortname"] in _rv_tab
          and "CoA logging is off" in _off,
          "CoA log: a disconnect that could not be sent is logged with the real reason; resellers see the router's name, not "
          "its IP; the tab says when CoA logging is off")
    # customer page tabs: codes and login links hidden; real bKash payments; the customer's own price; why a login was refused
    run("INSERT INTO outbox (channel, to_addr, subject, body, subscriber_id) VALUES ('sms', '8801711555444', '', "
        "'Your code for complaint #99 is 482913. Give it to the technician only when the work is done.', %s), "
        "('sms', '8801711555444', '', 'ISP: open your account: https://panel.example/portal/link/SeCrEtToKeN123 thanks', %s)",
        (_asub["id"], _asub["id"]))
    run("INSERT INTO portal_payments (subscriber_id, amount, fee, days, token, payment_id, trx_id, status) "
        "VALUES (%s, 555, 8, 30, %s, 'TRCITAB', 'BKCITAB1', 'completed')", (_asub["id"], "q" * 32))
    run("INSERT INTO radpostauth (username, pass, reply, authdate, reason, nas_ip, mac) VALUES (%s, '', 'Access-Reject', NOW(), "
        "'ci-reason: password does not match', '10.10.0.1', 'AA:BB:CC:00:11:22')", (_asub["username"],))
    _tp = _tc.get("/subscribers/%d" % _asub["id"]).get_data(as_text=True)
    _ap = adm.get("/subscribers/%d" % _asub["id"]).get_data(as_text=True)
    _msgs = adm.get("/messages").get_data(as_text=True)
    _onl = _ap[_ap.find('id="tab-online"'):_ap.find('id="tab-online"') + 3000]
    check("482913" not in _tp and "482913" not in _ap and "SeCrEtToKeN123" not in _ap and "[login link]" in _ap
          and "482913" not in _msgs and "SeCrEtToKeN123" not in _msgs
          and "BKCITAB1" in _onl and "ci-reason: password does not match" in _ap and "AA:BB:CC:00:11:22" in _ap
          and "Package Tax/Fee</a>" in _ap,
          "customer page tabs: Done codes and login links are hidden in SMS lists; Online Payments lists bKash payments; "
          "Login Log says why a login was refused; Package Tax/Fee tab")
    # technician: add customers (no activation), see who is online, fix address / location / MAC, disconnect, map;
    # the Subscribers menu shows only what they may use; impossible ticks greyed out on their role page
    _tmenu = _tc.get("/").get_data(as_text=True)
    _trole = adm.get("/roles/technician/permissions").get_data(as_text=True)
    _act_box = re.search(r'name="sub\.activation" value="1"[^>]*>', _trole)
    _tacts = [_tc.get(u).status_code for u in ("/subscribers/activation", "/follow-ups", "/subscribers?status=online",
                                                "/subscribers?status=offline", "/map")]
    check('href="/subscribers?status=online"' in _tmenu and 'href="/subscribers?status=offline"' in _tmenu
          and 'href="/subscribers?status=exp1"' not in _tmenu and 'href="/follow-ups"' not in _tmenu
          and 'href="/import"' not in _tmenu and "Import / Export" not in _tmenu and 'href="/me/alerts"' in _tmenu
          and _act_box and "disabled" in _act_box.group(0) and _tacts == [403, 403, 200, 200, 200],
          "technician: adds customers but cannot activate; sees online / offline, map; the Subscribers menu hides what they "
          "may not use; ticks a technician can never have are greyed out; Job alerts is in the menu")
    # technician live location -> the administrator's technician map
    _lp = _tc.post("/me/location", json={"lat": 23.7801, "lng": 90.4002, "acc": 12}, headers={"X-CSRF-Token": "ci"}).status_code
    _lbad = _tc.post("/me/location", json={"lat": "x"}, headers={"X-CSRF-Token": "ci"}).status_code
    _lres = _rc2.post("/me/location", json={"lat": 23.7, "lng": 90.4}, headers={"X-CSRF-Token": "ci"}).status_code
    _tmd = json.loads(adm.get("/map/technicians/data").get_data(as_text=True))
    _tmp = adm.get("/map/technicians").get_data(as_text=True)
    _tm_no = [st.get("/map/technicians/data").status_code, _rc2.get("/map/technicians").status_code]
    _hom_t = _tc.get("/").get_data(as_text=True)
    check(_lp == 200 and _lbad == 400 and _lres == 403 and any(p["u"] == "ci_tech" and p["s"] == "online" and abs(p["lat"] - 23.7801) < 1e-6 for p in _tmd)
          and 'data-refresh="60"' in _tmp and _tm_no == [403, 403] and "js/staff-location.js" in _hom_t,
          "technician location: their phone sends its position while the app is open; administrators and managers see it "
          "live on the technician map; nobody else")
    # New ticket > Find Technicians: technicians within 500 m of the customer's location
    run("UPDATE subscribers SET lat = 23.800000, lng = 90.400000 WHERE id = %s", (_asub["id"],))
    _tech_row = one("SELECT id FROM panel_admins WHERE username = 'ci_tech'")
    run("INSERT INTO staff_locations (admin_id, lat, lng, accuracy, updated_at) VALUES (%s, 23.802000, 90.400000, 10, NOW()) "
        "ON DUPLICATE KEY UPDATE lat = 23.802000, lng = 90.400000, updated_at = NOW()", (_tech_row["id"],))
    _near = json.loads(adm.get("/tickets/nearby-techs?customer=%s" % _asub["username"]).get_data(as_text=True))
    run("UPDATE staff_locations SET lat = 23.812000 WHERE admin_id = %s", (_tech_row["id"],))
    _far = json.loads(adm.get("/tickets/nearby-techs?customer=%s" % _asub["username"]).get_data(as_text=True))
    run("UPDATE subscribers SET lat = NULL, lng = NULL, address = 'House 5, Road 2', notes = '' WHERE id = %s", (_asub["id"],))
    _noloc = json.loads(adm.get("/tickets/nearby-techs?customer=%s" % _asub["username"]).get_data(as_text=True))
    # coordinates written in the address (a Google Maps link) are used when the Location box is empty, and kept
    run("UPDATE staff_locations SET lat = 23.802000 WHERE admin_id = %s", (_tech_row["id"],))
    run("UPDATE subscribers SET address = 'House 5 https://www.google.com/maps/@23.800000,90.400000,17z' WHERE id = %s", (_asub["id"],))
    _from_addr = json.loads(adm.get("/tickets/nearby-techs?customer=%s" % _asub["username"]).get_data(as_text=True))
    _kept = one("SELECT lat, lng FROM subscribers WHERE id = %s", (_asub["id"],))
    _near_res = json.loads(_rc2.get("/tickets/nearby-techs?customer=%s" % _rsub["username"]).get_data(as_text=True))
    _tn_page = adm.get("/tickets/new").get_data(as_text=True)
    check(_near["ok"] and [x["id"] for x in _near["techs"]] == [_tech_row["id"]] and 200 <= _near["techs"][0]["m"] <= 245
          and _far["ok"] and _far["techs"] == [] and not _noloc["ok"] and "no saved map location" in _noloc["why"]
          and _from_addr["ok"] and [x["id"] for x in _from_addr["techs"]] == [_tech_row["id"]] and _kept["lat"] is not None
          and _tech_row["id"] not in [x["id"] for x in _near_res.get("techs", [])] and "Find Technicians" in _tn_page,
          "New ticket > Find Technicians: lists technicians seen within 500 m of the customer (none farther away); without a "
          "customer location it says so and the list is used by hand")
    # customer portal: "Contact Support" opens the support page, which has "new complaint" and "Call support"
    setv("support_phone", "01700-111222"); setv("portal_on", "1"); setv("ticket_portal_on", "1")
    _pc4 = flask_app.test_client()
    with _pc4.session_transaction() as _s4:
        _s4["csrf"] = "ci"; _s4["cid"] = _asub["id"]
    _ph4 = _pc4.get("/portal").get_data(as_text=True)
    _ps4 = _pc4.get("/portal/support").get_data(as_text=True)
    check("Contact Support" in _ph4 and "Call support" not in _ph4 and 'href="/portal/support"' in _ph4
          and "নতুন অভিযোগ তৈরি করুন" in _ps4
          and "Call support" in _ps4 and 'href="tel:01700-111222"' in _ps4,
          "customer portal: Contact Support opens the support page; it has a new-complaint button and Call support")
    # Packages list: toolbar, the reference columns, Actions (Assign / Edit / Copy / Delete)
    _pk = adm.get("/plans").get_data(as_text=True)
    _pk_plan = one("SELECT * FROM plans WHERE id = %s", (_ppid,))
    _cp = adm.get("/plans/new?copy=%d" % _ppid).get_data(as_text=True)
    _as = adm.get("/plans/%d/assign" % _ppid).get_data(as_text=True)
    _sub_id = ids["subreseller"]
    run("DELETE FROM user_plans WHERE plan_id = %s", (_ppid,))
    adm.post("/plans/%d/assign" % _ppid, data={"_csrf": "ci", "users": [str(ids["reseller"]), str(_sub_id)]})
    _given = {r["user_id"]: r["price"] for r in run_q("SELECT user_id, price FROM user_plans WHERE plan_id = %s", (_ppid,))}
    run("UPDATE subscribers SET plan_id = %s WHERE id = %s", (_ppid, _rsub["id"]))
    adm.post("/plans/%d/assign" % _ppid, data={"_csrf": "ci", "users": []})
    _left = {r["user_id"] for r in run_q("SELECT user_id FROM user_plans WHERE plan_id = %s", (_ppid,))}
    run("UPDATE subscribers SET plan_id = %s WHERE id = %s", (_old_plan, _rsub["id"]))
    _as_res = _rc2.get("/plans/%d/assign" % _ppid).status_code
    check('data-tt="packages"' in _pk and 'data-tt-do="excel"' in _pk and 'data-tt-view' in _pk and "Billing Type" in _pk
          and "Allocation" in _pk and "Extra Fee" in _pk and ('/plans/%d/assign' % _ppid) in _pk and ('/plans/new?copy=%d' % _ppid) in _pk
          and "js/table-tools.js" in _pk and 'value="Copy of ' in _cp and 'id="pk-name" name="name" value=""' in _cp
          and "Assign package" in _as and set(_given) == {ids["reseller"], _sub_id}
          and all(float(v) == float(_pk_plan["price"]) for v in _given.values())
          and _left == {ids["reseller"]} and _as_res == 403,
          "Packages list: toolbar (rows, search, print / copy / PDF / Excel / CSV / view), the new columns and an Actions menu; "
          "Copy starts a new package from one; Assign gives one package to many users (kept where their customers use it)")
    # a reseller adds their own technician from My Users; that technician sees only the reseller's customers
    rf("reseller", usr__tech=1)
    run("DELETE FROM panel_admins WHERE username = 'ci_rtech'")
    _my = _rc2.get("/my-users").get_data(as_text=True)
    _rt_save = _rc2.post("/my-users/save", data={"_csrf": "ci", "kind": "technician", "full_name": "Res Tech", "username": "ci_rtech",
                                                 "password": "Secret123!", "phone": "01711000222"}).status_code
    _rt = one("SELECT id, role, parent_id FROM panel_admins WHERE username = 'ci_rtech'")
    _rtc = client(_rt["id"])
    _rt_own = _rtc.get("/subscribers/%d" % _rsub["id"]).status_code
    _rt_other = _rtc.get("/subscribers/%d" % _asub["id"]).status_code
    _office_new = adm.get("/tickets/new").get_data(as_text=True)
    check("Add technician" in _my and _rt_save == 302 and _rt["role"] == "technician" and _rt["parent_id"] == ids["reseller"]
          and _rt_own == 200 and _rt_other in (403, 404) and "Res Tech" not in _office_new,
          "My Users > Add technician: a reseller adds their own technician, who sees only that reseller's customers; the office "
          "does not get that technician in its lists")
    # "I will fix it": the reseller gives the ticket to their own technician; "Send to the office" works as before
    _tn_res = _rc2.get("/tickets/new").get_data(as_text=True)
    _r_ok = _rc2.post("/tickets/new", data={"_csrf": "ci", "kind": "customer", "customer": _rsub["username"], "subject": "CI own tech job",
                                            "category": "connection", "priority": "normal", "handler": "me",
                                            "assigned_to": str(_rt["id"])})
    _own_t = one("SELECT id, to_office, assigned_to FROM tickets WHERE subject = 'CI own tech job' ORDER BY id DESC LIMIT 1")
    _alert = one("SELECT COUNT(*) AS c FROM staff_notifications WHERE admin_id = %s AND dedupe = %s",
                 (_rt["id"], "job:%d:%d" % (_own_t["id"], _rt["id"])))["c"]
    _rc2.post("/tickets/new", data={"_csrf": "ci", "kind": "customer", "customer": _rsub["username"], "subject": "CI stranger tech",
                                    "category": "connection", "priority": "normal", "handler": "me", "assigned_to": str(_tech_row["id"])})
    _bad_t = one("SELECT assigned_to FROM tickets WHERE subject = 'CI stranger tech' ORDER BY id DESC LIMIT 1")
    _rc2.post("/tickets/new", data={"_csrf": "ci", "kind": "customer", "customer": _rsub["username"], "subject": "CI office job",
                                    "category": "connection", "priority": "normal", "handler": "office", "assigned_to": str(_rt["id"])})
    _off_t = one("SELECT to_office, assigned_to FROM tickets WHERE subject = 'CI office job' ORDER BY id DESC LIMIT 1")
    _rjobs = _rtc.get("/jobs").get_data(as_text=True)
    _tjobs_free = _tc.get("/jobs?show=free").get_data(as_text=True)
    # change the technician from the ticket page, then send it to the office: the reseller's technician lets go
    _view = _rc2.get("/tickets/%d" % _own_t["id"]).get_data(as_text=True)
    _un = _rc2.post("/tickets/%d/assign-own" % _own_t["id"], data={"_csrf": "ci", "assigned_to": ""}).status_code
    _un_row = one("SELECT assigned_to FROM tickets WHERE id = %s", (_own_t["id"],))
    _bad_as = _rc2.post("/tickets/%d/assign-own" % _own_t["id"], data={"_csrf": "ci", "assigned_to": str(_tech_row["id"])}).status_code
    _rc2.post("/tickets/%d/assign-own" % _own_t["id"], data={"_csrf": "ci", "assigned_to": str(_rt["id"])})
    _rc2.post("/tickets/%d/to-office" % _own_t["id"], data={"_csrf": "ci"})
    _sent = one("SELECT to_office, assigned_to FROM tickets WHERE id = %s", (_own_t["id"],))
    _adm_as = adm.post("/tickets/%d/assign-own" % _own_t["id"], data={"_csrf": "ci", "assigned_to": ""}).status_code
    _rt_after = _rtc.post("/jobs/%d/start" % _own_t["id"], data={"_csrf": "ci"}).status_code
    # Find Technicians for a reseller: only their own technicians
    run("UPDATE subscribers SET lat = 23.800000, lng = 90.400000 WHERE id = %s", (_rsub["id"],))
    for _who in (_rt["id"], _tech_row["id"]):
        run("INSERT INTO staff_locations (admin_id, lat, lng, accuracy, updated_at) VALUES (%s, 23.801000, 90.400000, 10, NOW()) "
            "ON DUPLICATE KEY UPDATE lat = 23.801000, lng = 90.400000, updated_at = NOW()", (_who,))
    _rnear = json.loads(_rc2.get("/tickets/nearby-techs?customer=%s" % _rsub["username"]).get_data(as_text=True))
    _anear = json.loads(adm.get("/tickets/nearby-techs?customer=%s" % _rsub["username"]).get_data(as_text=True))
    check("Assign to my technician" in _tn_res and "Res Tech" in _tn_res and "Find Technicians" in _tn_res
          and _r_ok.status_code == 302 and _own_t["to_office"] == 0 and _own_t["assigned_to"] == _rt["id"] and _alert == 1
          and _bad_t["assigned_to"] is None and _off_t["to_office"] == 1 and _off_t["assigned_to"] != _rt["id"]
          and "CI own tech job" in _rjobs and "CI own tech job" not in _tjobs_free
          and "Change technician" in _view and _un == 302 and _un_row["assigned_to"] is None and _bad_as == 403
          and _sent["to_office"] == 1 and _sent["assigned_to"] != _rt["id"] and _adm_as == 403 and _rt_after == 403
          and _rnear["ok"] and [x["id"] for x in _rnear["techs"]] == [_rt["id"]]
          and _anear["ok"] and _rt["id"] not in [x["id"] for x in _anear["techs"]],
          "I will fix it: the reseller picks their own technician (or Find Technicians, their own only), who gets the job alert "
          "and sees it in My jobs; office technicians do not; Send to the office goes to the office ticket list as before")
    run("DELETE FROM staff_locations WHERE admin_id = %s", (_rt["id"],))
    # Subscribers page: a technician gets Add Subscriber only (no Activation, no Mass Settings)
    _tsubs = _tc.get("/subscribers").get_data(as_text=True)
    _tmass = _tc.post("/subscribers/bulk", data={"_csrf": "ci", "ids": [str(_rsub["id"])], "action": "settings"}).status_code
    _asubs = adm.get("/subscribers").get_data(as_text=True)
    check("Add Subscriber</button>" in _tsubs and "Activation</button>" not in _tsubs and "Mass Settings" not in _tsubs
          and 'id="activate-dlg"' not in _tsubs and _tmass == 403
          and "Activation</button>" in _asubs and "Mass Settings" in _asubs,
          "Subscribers page: a technician sees Add Subscriber only; Activation and Mass Settings are gone (and refused)")
    # Work & ratings: a deleted ticket's work and rating stay; each technician sees their own, a reseller their technicians
    run("INSERT INTO tickets (subscriber_id, username, subject, category, priority, status, assigned_to, created_by, seller, to_office, "
        "closed_at, rating, rating_note) VALUES (%s, %s, 'CI rated job', 'connection', 'normal', 'resolved', %s, 'ci', %s, 0, NOW(), 5, "
        "'Very quick')", (_rsub["id"], _rsub["username"], _rt["id"], one("SELECT username FROM panel_admins WHERE id = %s", (ids["reseller"],))["username"]))
    _wid = one("SELECT id FROM tickets WHERE subject = 'CI rated job' ORDER BY id DESC LIMIT 1")["id"]
    _del = adm.post("/tickets/%d/delete" % _wid, data={"_csrf": "ci"}).status_code
    _gone = one("SELECT COUNT(*) AS c FROM tickets WHERE id = %s", (_wid,))["c"]
    _w_own = _rtc.get("/tech-work").get_data(as_text=True)
    _w_other = _tc.get("/tech-work").get_data(as_text=True)
    _w_peek = _tc.get("/tech-work?tech=%d&all=1" % _rt["id"]).get_data(as_text=True)   # their own page, never another's
    _w_res = _rc2.get("/tech-work").get_data(as_text=True)
    _w_res_peek = _rc2.get("/tech-work?tech=%d" % _tech_row["id"]).status_code
    _w_res_one = _rc2.get("/tech-work?tech=%d&all=1" % _rt["id"]).get_data(as_text=True)
    _w_adm = adm.get("/tech-work").get_data(as_text=True)
    _w_sup = st.get("/tech-work").status_code
    check(_del == 302 and _gone == 0 and "CI rated job" in _w_own and "deleted" in _w_own and "Very quick" in _w_own
          and "My work &amp; ratings" in _w_own and "CI rated job" not in _w_other and "CI rated job" not in _w_peek
          and "Res Tech" in _w_res and "CI Tech" not in _w_res and _w_res_peek == 403 and "CI rated job" in _w_res_one
          and "Res Tech" in _w_adm and "CI Tech" in _w_adm and _w_sup == 403 and 'href="/tech-work"' in _rtc.get("/").get_data(as_text=True),
          "Work & ratings: a technician's jobs and ratings stay after the ticket is deleted; each technician sees only their own, "
          "a reseller sees the technicians they added, the administrator sees all")
    # Ticket report: a removed ticket still counts; From / To dates on the report and on Work & ratings
    run("INSERT INTO tickets (subscriber_id, username, subject, category, priority, status, assigned_to, created_by, to_office, "
        "created_at, closed_at, first_reply_at, due_at, rating, source) VALUES (%s, %s, 'CI report kept', 'slow', 'normal', 'resolved', %s, "
        "'ci', 1, '2021-05-10 10:00:00', '2021-05-10 12:00:00', '2021-05-10 10:30:00', '2021-05-10 14:00:00', 4, 'portal')",
        (_asub["id"], _asub["username"], _tech_row["id"]))
    _kid = one("SELECT id FROM tickets WHERE subject = 'CI report kept'")["id"]

    def _opened(html):
        m = re.search(r'<span class="th-v">(\d+)</span><span class="th-k">Opened', html)
        return int(m.group(1)) if m else -1
    _may = "/tickets/report?from=2021-05-01&to=2021-05-31"
    _rb = adm.get(_may).get_data(as_text=True)
    adm.post("/tickets/%d/delete" % _kid, data={"_csrf": "ci"})
    _ra = adm.get(_may).get_data(as_text=True)
    _rjune = adm.get("/tickets/report?from=2021-06-01&to=2021-06-30").get_data(as_text=True)
    _w_may = adm.get("/tech-work?tech=%d&from=2021-05-01&to=2021-05-31" % _tech_row["id"]).get_data(as_text=True)
    _w_jan = adm.get("/tech-work?tech=%d&from=2021-01-01&to=2021-01-31" % _tech_row["id"]).get_data(as_text=True)
    _w_all = _rtc.get("/tech-work?all=1").get_data(as_text=True)
    check(_opened(_rb) == 1 and _opened(_ra) == 1 and "4.0" in _ra and "CI Tech" in _ra and "100%" in _ra
          and _opened(_rjune) == 0 and 'name="from" value="2021-05-01"' in _ra and "rep-filter" in _ra
          and "CI report kept" in _w_may and "deleted" in _w_may and "CI report kept" not in _w_jan
          and 'name="to" value="2021-01-31"' in _w_jan and "CI rated job" in _w_all,
          "Ticket report: a deleted ticket still counts (opened, rating, in time, per person); From / To dates on the report "
          "and on Work & ratings")
    # ticket news on the phone: a customer's complaint and the technician's progress go to the administrators and the
    # customer's reseller chain (not to the person who did it); an office customer's ticket does not go to a reseller
    setv("portal_on", "1"); setv("ticket_portal_on", "1"); setv("ticket_portal_route", "seller")
    _pc5 = flask_app.test_client()
    with _pc5.session_transaction() as _s5:
        _s5["csrf"] = "ci"; _s5["cid"] = _rsub["id"]
    run("UPDATE tickets SET status = 'closed', created_at = created_at - INTERVAL 2 DAY WHERE subscriber_id = %s", (_rsub["id"],))
    _pc5.post("/portal/support", data={"_csrf": "ci", "category": "slow", "subject": "CI watch new", "body": "ci slow since noon"})
    _wn = one("SELECT id FROM tickets WHERE subject = 'CI watch new' ORDER BY id DESC LIMIT 1")

    def _keys(tid, ev):
        return {r["admin_id"] for r in run_q("SELECT admin_id FROM staff_notifications WHERE dedupe LIKE %s", ("tk:%d:%s:%%" % (tid, ev),))}
    _k_new = _keys(_wn["id"], "new") if _wn else set()
    run("UPDATE tickets SET assigned_to = %s, to_office = 0 WHERE id = %s", (_rt["id"], _wn["id"]))
    _rtc.post("/jobs/%d/start" % _wn["id"], data={"_csrf": "ci"})
    _rtc.post("/jobs/%d/arrived" % _wn["id"], data={"_csrf": "ci"})
    _rtc.post("/jobs/%d/update" % _wn["id"], data={"_csrf": "ci", "state": "parts", "note": "ci need a new adapter"})
    _rtc.post("/jobs/%d/done" % _wn["id"], data={"_csrf": "ci", "note": "ci adapter changed", "skip_otp": ""})
    _k_st, _k_ar, _k_dn = _keys(_wn["id"], "started"), _keys(_wn["id"], "arrived"), _keys(_wn["id"], "done")
    _k_up = {r["admin_id"] for r in run_q("SELECT admin_id FROM staff_notifications WHERE dedupe LIKE %s", ("tk:%d:update%%" % _wn["id"],))}
    _upd_row = one("SELECT body FROM staff_notifications WHERE dedupe LIKE %s AND admin_id = %s",
                   ("tk:%d:update%%" % _wn["id"], ids["admin"]))
    # an office customer's ticket: the administrators only
    run("INSERT INTO tickets (subscriber_id, username, subject, category, priority, status, assigned_to, created_by, seller, to_office) "
        "VALUES (%s, %s, 'CI watch office', 'slow', 'normal', 'open', %s, 'ci', '', 1)", (_asub["id"], _asub["username"], _tech_row["id"]))
    _wo = one("SELECT id FROM tickets WHERE subject = 'CI watch office' ORDER BY id DESC LIMIT 1")["id"]
    _tc.post("/jobs/%d/start" % _wo, data={"_csrf": "ci"})
    _k_off = _keys(_wo, "started")
    _ral = _rc2.get("/me/alerts")
    setv("ticket_portal_route", "office")
    check(_wn and {ids["admin"], ids["reseller"]} <= _k_new and _rt["id"] not in _k_new
          and {ids["admin"], ids["reseller"]} <= _k_st and _rt["id"] not in _k_st
          and {ids["admin"], ids["reseller"]} <= _k_ar and {ids["admin"], ids["reseller"]} <= _k_up and _upd_row
          and "adapter" in _upd_row["body"] and "Res Tech" in _upd_row["body"]
          and ids["admin"] in _k_off and ids["reseller"] not in _k_off and _tech_row["id"] not in _k_off
          and _ral.status_code == 200 and "your customers only" in _ral.get_data(as_text=True)
          and 'href="/me/alerts"' in _rc2.get("/").get_data(as_text=True),
          "ticket news: a customer's complaint and the technician's start / arrival / progress / done ring the administrators and "
          "the customer's reseller (resellers can now turn on alerts); an office customer's ticket goes to the administrators only")
    # ===== Bill Collector: added by a reseller, sees only that reseller's customers, takes payments, deposits cash
    rf("reseller", usr__collector=1)
    run("DELETE FROM panel_admins WHERE username IN ('ci_col', 'ci_col2')")
    _cs = _rc2.post("/my-users/save", data={"_csrf": "ci", "kind": "collector", "full_name": "CI Collector", "username": "ci_col",
                                            "password": "Secret123!", "phone": "01711000333"}).status_code
    _col = one("SELECT id, role, parent_id FROM panel_admins WHERE username = 'ci_col'")
    run("INSERT INTO panel_admins (username, full_name, password_hash, role) VALUES ('ci_col2', 'Office Collector', 'x', 'collector')")
    _col2 = one("SELECT id FROM panel_admins WHERE username = 'ci_col2'")["id"]
    _cc, _cc2 = client(_col["id"]), client(_col2)
    run("UPDATE panel_admins SET balance = 100000 WHERE id = %s", (ids["reseller"],))
    run("DELETE FROM sub_charges WHERE subscriber_id = %s", (_rsub["id"],))
    run("UPDATE subscribers SET status = 'active', balance = 0, expiry_date = CURDATE() - INTERVAL 3 DAY WHERE id = %s", (_rsub["id"],))
    _home_c = _cc.get("/")
    _list = _cc.get("/collect").get_data(as_text=True)
    _other = _cc.get("/collect/%d" % _asub["id"]).status_code
    _form = _cc.get("/collect/%d" % _rsub["id"]).get_data(as_text=True)

    def _tok(html):
        m = re.search(r'name="form_token" value="([^"]+)"', html)
        return m.group(1) if m else ""

    def _due(html):
        m = re.search(r'name="amount" type="number" inputmode="decimal" step="0.01" min="0.01" max="([0-9.]+)"', html)
        return float(m.group(1)) if m else 0.0
    _d = _due(_form)
    _n0 = one("SELECT COUNT(*) AS c FROM collections")["c"]
    _cc.post("/collect/%d" % _rsub["id"], data={"_csrf": "ci", "form_token": _tok(_form), "method": "cash", "amount": str(_d + 50)})
    _n_over = one("SELECT COUNT(*) AS c FROM collections")["c"]
    _tk = _tok(_form)
    _ok = _cc.post("/collect/%d" % _rsub["id"], data={"_csrf": "ci", "form_token": _tk, "method": "cash", "amount": "%.2f" % _d})
    _c1 = one("SELECT * FROM collections WHERE form_token = %s", (_tk,))
    _renewed = one("SELECT expiry_date >= CURDATE() AS ok FROM subscribers WHERE id = %s", (_rsub["id"],))["ok"]
    _again = _cc.post("/collect/%d" % _rsub["id"], data={"_csrf": "ci", "form_token": _tk, "method": "cash", "amount": "%.2f" % _d})
    _n_again = one("SELECT COUNT(*) AS c FROM collections")["c"]
    try:
        run("INSERT INTO collections (receipt_no, subscriber_id, collector_id, amount) VALUES (%s, %s, %s, 1)",
            (_c1["receipt_no"] if _c1 else "x", _rsub["id"], _col["id"]))
        _dup_receipt_blocked = False
    except Exception:
        _dup_receipt_blocked = True
    _rcpt = _cc.get("/collect/receipt/%d" % _c1["id"]).get_data(as_text=True) if _c1 else ""
    _rcpt_other = _cc2.get("/collect/receipt/%d" % _c1["id"]).status_code if _c1 else 0
    # bKash: a TrxID is used once; POS: never a card number; the same amount twice within 10 minutes asks first
    run("INSERT INTO sub_charges (subscriber_id, name, amount) VALUES (%s, 'CI cable', 300)", (_rsub["id"],))
    _f2 = _cc.get("/collect/%d" % _rsub["id"]).get_data(as_text=True)
    _cc.post("/collect/%d" % _rsub["id"], data={"_csrf": "ci", "form_token": _tok(_f2), "method": "bkash", "amount": "100", "trx_id": "CI8TRX01"})
    _f3 = _cc.get("/collect/%d" % _rsub["id"]).get_data(as_text=True)
    _cc.post("/collect/%d" % _rsub["id"], data={"_csrf": "ci", "form_token": _tok(_f3), "method": "bkash", "amount": "50", "trx_id": "CI8TRX01"})
    _trx_n = one("SELECT COUNT(*) AS c FROM collections WHERE trx_id = 'CI8TRX01'")["c"]
    _cc.post("/collect/%d" % _rsub["id"], data={"_csrf": "ci", "form_token": _tok(_f3), "method": "pos", "amount": "50",
                                               "approval": "4111111111111111", "last4": "1111"})
    _card = one("SELECT COUNT(*) AS c FROM collections WHERE pos_ref LIKE %s", ("%4111111111%",))["c"] + \
        one("SELECT COUNT(*) AS c FROM collections WHERE form_token = %s", (_tok(_f3),))["c"]
    _f4 = _cc.get("/collect/%d" % _rsub["id"]).get_data(as_text=True)
    _rep1 = _cc.post("/collect/%d" % _rsub["id"], data={"_csrf": "ci", "form_token": _tok(_f4), "method": "cash", "amount": "100"}).get_data(as_text=True)
    _rep_n = one("SELECT COUNT(*) AS c FROM collections WHERE subscriber_id = %s AND amount = 100", (_rsub["id"],))["c"]
    _cc.post("/collect/%d" % _rsub["id"], data={"_csrf": "ci", "form_token": _tok(_f4), "method": "cash", "amount": "100", "repeat_ok": "1"})
    _rep_n2 = one("SELECT COUNT(*) AS c FROM collections WHERE subscriber_id = %s AND amount = 100", (_rsub["id"],))["c"]
    # 200 of the 300 charge is paid (it waits in the balance): 100 is still due; paying it settles the charge
    _due_left = _due(_cc.get("/collect/%d" % _rsub["id"]).get_data(as_text=True))
    _f6 = _cc.get("/collect/%d" % _rsub["id"]).get_data(as_text=True)
    _cc.post("/collect/%d" % _rsub["id"], data={"_csrf": "ci", "form_token": _tok(_f6), "method": "bkash", "amount": "100", "trx_id": "CI8TRX02",
                                               "repeat_ok": "1"})
    _paid_fee = one("SELECT paid FROM sub_charges WHERE subscriber_id = %s AND name = 'CI cable'", (_rsub["id"],))["paid"]
    _bal_left = float(one("SELECT balance FROM subscribers WHERE id = %s", (_rsub["id"],))["balance"])
    # limits: one collection above the per-collection cap is refused
    setv("col_max_txn", "1")
    run("INSERT INTO sub_charges (subscriber_id, name, amount) VALUES (%s, 'CI cap', 40)", (_rsub["id"],))
    _f5 = _cc.get("/collect/%d" % _rsub["id"]).get_data(as_text=True)
    _cc.post("/collect/%d" % _rsub["id"], data={"_csrf": "ci", "form_token": _tok(_f5), "method": "cash", "amount": "40"})
    _cap_n = one("SELECT COUNT(*) AS c FROM collections WHERE form_token = %s", (_tok(_f5),))["c"]
    setv("col_max_txn", "10000")
    # pages a collector never opens
    _no = {u: _cc.get(u).status_code for u in ("/settings", "/admins", "/roles", "/payments", "/cashflow", "/reports", "/logs",
                                               "/plans", "/my-users", "/subscribers/export.csv", "/collections", "/tech-work")}
    _void_c = _cc.post("/collections/%d/void" % _c1["id"], data={"_csrf": "ci", "reason": "ci test"}).status_code
    _bal_c = _cc.post("/subscribers/%d/balance" % _rsub["id"], data={"_csrf": "ci", "amount": "10"}).status_code
    # deposit + confirm: cash in hand back to zero
    _hand = float(one("SELECT COALESCE(SUM(amount), 0) AS t FROM collections WHERE collector_id = %s AND method = 'cash' AND status = 'posted'",
                      (_col["id"],))["t"])
    _cc.post("/collect/deposit", data={"_csrf": "ci", "amount": "%.2f" % _hand})
    _dep = one("SELECT * FROM collection_deposits WHERE collector_id = %s ORDER BY id DESC LIMIT 1", (_col["id"],))
    _too_much = _cc.post("/collect/deposit", data={"_csrf": "ci", "amount": "5"}) and \
        one("SELECT COUNT(*) AS c FROM collection_deposits WHERE collector_id = %s", (_col["id"],))["c"]
    _wrong_boss = client(ids["subreseller"]).post("/collect/deposit/confirm", data={"_csrf": "ci", "deposit_id": str(_dep["id"])}).status_code
    _rc2.post("/collect/deposit/confirm", data={"_csrf": "ci", "deposit_id": str(_dep["id"]), "act": "confirm"})
    _rep_page = _cc.get("/collect/report").get_data(as_text=True)
    _res_page = _rc2.get("/collections").get_data(as_text=True)
    _after = one("SELECT status FROM collection_deposits WHERE id = %s", (_dep["id"],))["status"]
    import mod_collect as _mc
    with flask_app.test_request_context():
        _left_hand = _mc.cash_in_hand(_col["id"])
    # an administrator voids (with a reason); the collector's report still lists it as void
    _void_a = adm.post("/collections/%d/void" % _c1["id"], data={"_csrf": "ci", "reason": "ci wrong customer"}).status_code
    _void_row = one("SELECT status, void_by FROM collections WHERE id = %s", (_c1["id"],))
    _menu_c = _cc.get("/collect").get_data(as_text=True)
    check(_cs == 302 and _col["role"] == "collector" and _col["parent_id"] == ids["reseller"]
          and _home_c.status_code == 302 and "/collect" in _home_c.headers.get("Location", "")
          and _rsub["username"] in _list and _other == 403 and _d > 0
          and _n_over == _n0 and _ok.status_code == 302 and _c1 and _c1["status"] == "posted" and _c1["receipt_no"].startswith("CR-")
          and _renewed == 1 and _n_again == _n0 + 1 and _dup_receipt_blocked and _c1["receipt_no"] in _rcpt and _rcpt_other == 403
          and _trx_n == 1 and _card == 0 and _rep_n == 1 and "second payment" in _rep1 and _rep_n2 == 2 and _due_left == 100 and _paid_fee == 1 and _bal_left == 0 and _cap_n == 0
          and all(v in (403, 404) for v in _no.values()) and _void_c == 403 and _bal_c == 403
          and _dep["status"] == "pending" and float(_dep["amount"]) == round(_hand, 2) and _hand > 0 and _too_much == 1
          and _wrong_boss == 403 and _after == "confirmed" and _left_hand["hand"] == 0 and _left_hand["pending"] == 0
          and "CI Collector" in _res_page and "Got it" not in _res_page and "Deposit cash" not in _rep_page
          and _void_a == 302 and _void_row["status"] == "posted"          # later payments: its renewal can no longer be undone
          and 'href="/collect/report"' in _menu_c and 'href="/my-users"' not in _menu_c,
          "Bill Collector: a reseller adds one; they see only that reseller's customers who owe, take cash / bKash / POS "
          "(never above the due or the cap, never a card number, a TrxID or a form only once, a quick repeat asks first), an "
          "expired package renews, a receipt prints; settings, users, accounting, reports, logs and exports stay closed; "
          "deposit + the reseller's confirmation bring cash in hand to zero; only an administrator voids " + repr(_no))
    # the collector's pages (phone-first design): cards with filters, method tiles with a live preview, cash-in-hand
    run("UPDATE subscribers SET status = 'active', balance = 0, expiry_date = CURDATE() - INTERVAL 5 DAY WHERE id = %s", (_rsub["id"],))
    _dl = _cc.get("/collect").get_data(as_text=True)
    _dl_exp = _cc.get("/collect?show=expired").get_data(as_text=True)
    _dl_fee = _cc.get("/collect?show=charges").get_data(as_text=True)
    _pf = _cc.get("/collect/%d" % _rsub["id"]).get_data(as_text=True)
    _rp_c = _cc.get("/collect/report?from=2020-01-01&to=2020-01-02").get_data(as_text=True)
    _cl_r = _rc2.get("/collections?collector=%d" % _col["id"]).get_data(as_text=True)
    _cl_bad = _rc2.get("/collections?collector=%d" % _col2).status_code
    _bn = _cc.get("/collect").get_data(as_text=True)
    check('class="cl-card done"' in _dl and "Paid today" in _dl and "5 days overdue" in _dl and 'href="tel:' in _dl and "cl-chip on" in _dl
          and _rsub["username"] in _dl_exp and _rsub["username"] not in _dl_fee
          and "data-cl-pay" in _pf and 'class="cl-method' in _pf and "data-cl-effect" in _pf and "Full due" in _pf
          and 'data-cf-for="pos"' in _pf and 'data-cf-for="bkash"' in _pf and "Receive" in _pf
          and "cl-cash" in _rp_c and "No collections in this period" in _rp_c and "cl-mix" in _rp_c
          and 'class="cx-sel"' in _cl_r and "Daily collections" in _cl_r and "Payment methods" in _cl_r
          and "ব" not in _cl_r and _cl_bad == 403 and 'href="/collect/report"' in _bn,
          "Bill Collector pages: due cards (expired / charges filters, call, directions), the payment form with method tiles, "
          "quick amounts and a live preview, cash in hand with deposit; the hirer filters by collector (only their own)")
    # ===== P1 fix: a package that ended earlier today is collectable (due_of uses the end time, not just the date)
    run("UPDATE subscribers SET status = 'active', balance = 0, expiry_date = CURDATE(), expiry_time = '00:01' "
        "WHERE id = %s", (_rsub["id"],))
    _td_list = _cc.get("/collect").get_data(as_text=True)
    _td_form = _cc.get("/collect/%d" % _rsub["id"]).get_data(as_text=True)
    _td_due = _due(_td_form)
    _td_pay = _cc.post("/collect/%d" % _rsub["id"], data={"_csrf": "ci", "form_token": _tok(_td_form), "method": "cash",
                                                          "amount": "%.2f" % _td_due, "repeat_ok": "1"})
    _td_row = one("SELECT * FROM collections WHERE subscriber_id = %s ORDER BY id DESC LIMIT 1", (_rsub["id"],))
    check(_rsub["username"] in _td_list and _td_due > 0 and _td_pay.status_code == 302 and _td_row
          and _td_row["status"] == "posted" and float(_td_row["amount"]) == round(_td_due, 2),
          "P1 fix: a package that ended earlier today shows as due and can be collected (due_of uses the end time)")
    # ===== Backup & Restore: one .tar holds the database and the photos / documents / ticket photos / logo
    import backuplib as _bl
    # Google Drive connect: Google's "not approved yet" (HTTP 428, authorization_pending / Precondition Required) means
    # keep waiting, not an error; a decline is still reported
    import urllib.request as _ur
    import urllib.error as _ue
    _keep_open = _ur.urlopen

    def _g_reply(code, body):
        def _f(req, timeout=None):
            raise _ue.HTTPError(req.full_url, code, "x", {}, _io_mod.BytesIO(body))
        return _f
    import io as _io_mod
    _poll = []
    try:
        for _code, _body in ((428, b'{"error": "authorization_pending", "error_description": "Precondition Required"}'),
                             (428, b'{}'), (403, b'{"error": "access_denied", "error_description": "Forbidden"}')):
            _ur.urlopen = _g_reply(_code, _body)
            try:
                _poll.append(_bl.drive_poll("cid", "sec", "dev"))
            except _bl.BackupError as _e:
                _poll.append(str(_e))
    finally:
        _ur.urlopen = _keep_open
    check(_poll[:2] == [None, None] and "declined" in str(_poll[2]),
          "Google Drive connect: HTTP 428 (approval not given yet) keeps waiting instead of failing; a decline is reported "
          + repr(_poll))
    import gzip as _gz
    import tarfile as _tf
    import io as _io
    _data = os.environ["PANEL_DATA_DIR"]
    for _fd in _bl.FILE_DIRS:
        os.makedirs(os.path.join(_data, _fd), exist_ok=True)
    open(os.path.join(_data, "photos", "ci-face.jpg"), "wb").write(b"jpeg-bytes")
    os.makedirs(os.path.join(_data, "documents", "7"), exist_ok=True)
    open(os.path.join(_data, "documents", "7", "nid.pdf"), "wb").write(b"pdf-bytes")
    _keep_dump = _bl.make_dump

    def _fake_dump(label=""):                       # mariadb-dump is not on this machine: a small complete dump
        _bl.ensure_dir()
        nm = "%s-radius-%s.sql.gz" % (label or "manual", _dt.datetime.now().strftime("%Y%m%d-%H%M%S%f"))
        with _gz.open(os.path.join(_bl.DIR, nm), "wb") as _o:
            _o.write(b"-- MariaDB dump 10.19\nCREATE TABLE x (a int);\n-- Dump completed on 2026-11-25\n")
        return nm
    _bl.make_dump = _fake_dump
    try:
        _full = _bl.make_backup("")
    finally:
        _bl.make_dump = _keep_dump
    _fp = os.path.join(_bl.DIR, _full)
    with _tf.open(_fp, "r:") as _t:
        _names = set(_t.getnames())
    _man = _bl.backup_contents(_fp)
    _bl.check_backup(_fp, deep=True)
    # the files come back after they are lost
    import shutil as _sh
    _sh.rmtree(os.path.join(_data, "photos"))
    open(os.path.join(_data, "documents", "7", "nid.pdf"), "wb").write(b"changed")
    _back_files = _bl.restore_files(_fp)
    _photo_back = open(os.path.join(_data, "photos", "ci-face.jpg"), "rb").read() == b"jpeg-bytes"
    _doc_back = open(os.path.join(_data, "documents", "7", "nid.pdf"), "rb").read() == b"pdf-bytes"

    def _evil(member):
        p = os.path.join(_bl.DIR, "uploaded-ci-evil.tar")
        with _tf.open(p, "w") as _t:
            ti = _tf.TarInfo(member); ti.size = 3; _t.addfile(ti, _io.BytesIO(b"bad"))
            with open(_fp, "rb"):
                pass
        try:
            _bl.check_backup(p)
            return False
        except _bl.BackupError:
            return True
        finally:
            os.remove(p)
    _refused = [_evil(m) for m in ("../../etc/passwd", "files/other/x", "/abs/path", "database.sql.gz")]
    # uploading the .tar and the page around it
    _up = adm.post("/settings/backup/upload", data={"_csrf": "ci", "file": (open(_fp, "rb"), "my-backup.tar")},
                   content_type="multipart/form-data")
    _bk_page = adm.get("/settings/backup").get_data(as_text=True)
    _bad_up = adm.post("/settings/backup/upload", data={"_csrf": "ci", "file": (_io.BytesIO(b"not a backup"), "x.tar")},
                       content_type="multipart/form-data")
    _bad_left = [n for n in os.listdir(_bl.DIR) if n.startswith("uploaded-") and n.endswith("x.tar")]
    _run_wait = adm.get("/settings/backup?wait=1").get_data(as_text=True)
    # old uploaded copies go after 30 days (the newest 3 always stay)
    _olds = []
    for k in range(5):
        nm = "uploaded-20200101-00000%d-old.tar" % k
        _sh.copy(_fp, os.path.join(_bl.DIR, nm))
        os.utime(os.path.join(_bl.DIR, nm), (time.time() - 86400 * (40 + k), time.time() - 86400 * (40 + k)))
        _olds.append(nm)
    _bl.prune_local(7)
    _left_old = [n for n in _olds if os.path.exists(os.path.join(_bl.DIR, n))]
    _left_up = [n for n in os.listdir(_bl.DIR) if n.startswith("uploaded-")]     # the newest 3 uploads stay
    # a failed daily backup is tried again (3 times, 30 minutes apart); a good one closes the day
    _keep_job, _keep_busy = _bl.job_backup, _bl.busy
    _calls = []
    _bl.busy = lambda: False
    setv("backup_on", "1"); setv("backup_hour", "0"); setv("backup_last_day", ""); setv("backup_tries", ""); setv("backup_try_at", "")
    try:
        _bl.job_backup = lambda label="": (_calls.append(label), setv("backup_last_ok", "0"))
        _bl.job_scheduled()
        _bl.job_scheduled()                         # too soon for a retry
        setv("backup_try_at", "0")
        _bl.job_scheduled()
        _after_fail = one("SELECT svalue FROM settings WHERE skey = 'backup_last_day'")
        _bl.job_backup = lambda label="": (_calls.append(label), setv("backup_last_ok", "1"))
        setv("backup_try_at", "0")
        _bl.job_scheduled()
        _closed = one("SELECT svalue FROM settings WHERE skey = 'backup_last_day'")["svalue"] == _dt.date.today().strftime("%Y-%m-%d")
    finally:
        _bl.job_backup, _bl.busy = _keep_job, _keep_busy
        setv("backup_on", "0")
    # a dump names root as the creator of the trigger; the panel's database user may not, so that part is dropped
    _def = _bl.DEFINER_RE.sub(b"", b"/*!50017 DEFINER=`root`@`localhost`*/ /*!50003 TRIGGER radpostauth_pass BEFORE")
    # after a restore everyone signs in again
    _sc = client(ids["admin"])
    _before_ep = _sc.get("/settings/backup").status_code
    setv("session_epoch", "123")
    _after_ep = _sc.get("/settings/backup")
    setv("session_epoch", "")
    check({"database.sql.gz", "manifest.json", "files/photos", "files/photos/ci-face.jpg", "files/documents/7/nid.pdf",
           "files/ticket_photos", "files/branding"} <= _names and _man.get("files", {}).get("photos") == 1
          and _back_files.get("photos") == 1 and _photo_back and _doc_back and all(_refused)
          and _up.status_code == 302 and "my-backup.tar" in _bk_page and "Database + files" in _bk_page
          and "What a backup holds" in _bk_page and "panel.env" in _bk_page and _bad_left == []
          and "seen = false" in _run_wait and len(_left_up) == 3 and _left_old == _olds[:2] and _bl._sql_dir() is not None
          and _calls == ["auto", "auto", "auto"] and (_after_fail is None or _after_fail["svalue"] == "") and _closed
          and b"DEFINER" not in _def and b"TRIGGER radpostauth_pass" in _def
          and _before_ep == 200 and _after_ep.status_code == 302 and "/login" in _after_ep.headers.get("Location", ""),
          "Backup: one file holds the database and the photos, documents, ticket photos and logo; restore puts the files "
          "back; a tampered archive is refused; .tar uploads work; old uploads are cleaned up; a failed daily backup is "
          "retried; after a restore everyone signs in again " + repr((_refused, _calls, _left_old)))
    # ===== Subscribers menu: Online sessions only shows (and disconnects) a reseller's own customers
    _rown = one("SELECT username FROM panel_admins WHERE id = %s", (ids["reseller"],))["username"]
    _mine_u = one("SELECT username FROM subscribers WHERE created_by = %s ORDER BY id LIMIT 1", (_rown,))["username"]
    _office_u = one("SELECT username FROM subscribers WHERE created_by NOT IN (SELECT username FROM panel_admins WHERE role IN "
                    "('reseller', 'subreseller', 'retailer')) ORDER BY id LIMIT 1")["username"]
    for _u in (_mine_u, _office_u):
        run("UPDATE radacct SET acctstoptime = NOW() WHERE username = %s AND acctstoptime IS NULL", (_u,))
        run("INSERT INTO radacct (acctsessionid, acctuniqueid, username, nasipaddress, acctstarttime, acctupdatetime) "
            "VALUES (%s, %s, %s, '10.250.0.1', NOW(), NOW())", ("ci-" + _u, "ci-u-" + _u, _u))
    _on_r = _rc2.get("/online").get_data(as_text=True)
    _on_a = adm.get("/online").get_data(as_text=True)
    _rt_on = one("SELECT a.id FROM panel_admins a WHERE a.username = 'ci_rtech'")
    _rtc_on = client(_rt_on["id"]).get("/online").get_data(as_text=True) if _rt_on else ""
    _off_sess = one("SELECT radacctid FROM radacct WHERE acctuniqueid = %s", ("ci-u-" + _office_u,))["radacctid"]
    _dis = client(_rt_on["id"]).post("/online/disconnect", data={"_csrf": "ci", "id": str(_off_sess)}, follow_redirects=True) if _rt_on else None
    _still = one("SELECT acctstoptime FROM radacct WHERE radacctid = %s", (_off_sess,))["acctstoptime"] is None
    _live_rt = client(_rt_on["id"]).get("/api/live").status_code if _rt_on else 0
    _pill_rt = "live-pill" in client(_rt_on["id"]).get("/").get_data(as_text=True) if _rt_on else True
    # the lists count from the real end time; grace and auto renew as their names say
    _ex = "/subscribers?status=%s&q=%s"
    _lsub = one("SELECT id, username FROM subscribers WHERE created_by = %s ORDER BY id LIMIT 1", (_rown,))
    def _in(status, u):                            # does this customer appear in that list?
        return ("/subscribers/%d\"" % _lsub["id"]) in adm.get(_ex % (status, u)).get_data(as_text=True)
    _t_past = (_dt.datetime.now() - _dt.timedelta(hours=1)).strftime("%H:%M")
    _t_soon = (_dt.datetime.now() + _dt.timedelta(hours=2)).strftime("%H:%M")
    if _dt.datetime.now().hour >= 1:
        run("UPDATE subscribers SET status = 'active', net_disabled = 0, grace_until = NULL, expiry_date = CURDATE(), expiry_time = %s "
            "WHERE id = %s", (_t_past, _lsub["id"]))
        _ended_today = [_in("expired", _lsub["username"]), _in("exp1", _lsub["username"]), _in("internet_disabled", _lsub["username"])]
    else:
        _ended_today = [True, False, True]          # just after midnight there is no "earlier today"
    if _dt.datetime.now().hour <= 21:
        run("UPDATE subscribers SET expiry_date = CURDATE(), expiry_time = %s WHERE id = %s", (_t_soon, _lsub["id"]))
        # still running and connected now: Expiring, not Expired, not Offline
        _soon = [_in("expired", _lsub["username"]), _in("exp1", _lsub["username"]), _in("offline", _lsub["username"])]
    else:
        _soon = [False, True, False]
    # in a grace period and online: not "Expired Online", but in Grace Period On; not "Offline" while online
    run("UPDATE subscribers SET expiry_date = CURDATE() - INTERVAL 2 DAY, expiry_time = NULL, grace_until = CURDATE() + INTERVAL 2 DAY "
        "WHERE id = %s", (_lsub["id"],))
    _grace = [_in("expired_online", _lsub["username"]), _in("grace", _lsub["username"]), _in("internet_disabled", _lsub["username"])]
    run("UPDATE subscribers SET grace_until = NULL WHERE id = %s", (_lsub["id"],))
    _no_grace_on = _in("expired_online", _lsub["username"])
    # Recent Auto Renew: only renewals the system made from the balance
    run("DELETE FROM payments WHERE subscriber_id = %s AND paid_at >= NOW() - INTERVAL 7 DAY", (_lsub["id"],))
    run("INSERT INTO payments (subscriber_id, username, amount, days_added, method, note, received_by) "
        "VALUES (%s, %s, 500, 30, 'cash', 'by hand', 'admin')", (_lsub["id"], _lsub["username"]))
    _manual_auto = _in("renewed", _lsub["username"])
    run("INSERT INTO payments (subscriber_id, username, amount, days_added, method, note, received_by) "
        "VALUES (%s, %s, 500, 30, 'balance', 'Auto renew', 'auto')", (_lsub["id"], _lsub["username"]))
    _real_auto = _in("renewed", _lsub["username"])
    _legend = adm.get("/subscribers").get_data(as_text=True)
    run("UPDATE radacct SET acctstoptime = NOW() WHERE acctuniqueid LIKE 'ci-u-%%'")
    check(_mine_u in _on_r and _office_u not in _on_r and _office_u in _on_a and _mine_u in _on_a
          and "10.250.0.1" in _on_a and (not _rt_on or (_office_u not in _rtc_on and _still and _dis.status_code == 200
                                                        and "already ended" in _dis.get_data(as_text=True)))
          and _live_rt == 403 and not _pill_rt
          and _ended_today == [True, False, True] and _soon == [False, True, False]
          and _grace == [False, True, False] and _no_grace_on and not _manual_auto and _real_auto
          and "Renewed automatically" in _legend and "next 24 hours" in _legend,
          "Subscribers menu: Online sessions shows and disconnects only a reseller's own customers (their technician too, "
          "no ISP-wide counter); Expired / Expiring count from the real end time; grace customers are not Expired Online; "
          "Recent Auto Renew is only automatic renewals " + repr((_ended_today, _soon, _grace, _no_grace_on, _manual_auto, _real_auto)))
    # ===== Accounting: company income, real dues, statements, a void that undoes everything
    _rname2 = one("SELECT username FROM panel_admins WHERE id = %s", (ids["reseller"],))["username"]
    _sp = adm.get("/accounting/summary").get_data(as_text=True)
    _dr = adm.get("/reports/daily").get_data(as_text=True)
    _today_own = float(one("SELECT COALESCE(SUM(p.amount), 0) AS t FROM payments_live p WHERE p.paid_at >= CURDATE() AND (p.subscriber_id IS NULL OR "
                           "p.subscriber_id NOT IN (SELECT id FROM subscribers WHERE created_by IN (SELECT username FROM panel_admins "
                           "WHERE role IN ('reseller', 'subreseller', 'retailer'))))")["t"])
    import dailyreport as _drep
    with flask_app.app_context():
        import core as _core
        with _core.get_db().cursor() as _c:
            _d = _drep.build(_c, _dt.date.today())
    _all_today = float(one("SELECT COALESCE(SUM(amount), 0) AS t FROM payments_live WHERE paid_at >= CURDATE()")["t"])      # voided payments are not income
    # Dues: the real due (a reseller's price, less the balance, plus charges) and the real end time
    _dsub = one("SELECT id, username FROM subscribers WHERE created_by = %s ORDER BY id DESC LIMIT 1", (_rname2,))
    run("DELETE FROM sub_charges WHERE subscriber_id = %s", (_dsub["id"],))
    run("UPDATE subscribers SET status = 'active', balance = 100, grace_until = NULL, expiry_date = CURDATE() - INTERVAL 3 DAY, "
        "expiry_time = NULL WHERE id = %s", (_dsub["id"],))
    run("INSERT INTO sub_charges (subscriber_id, name, amount) VALUES (%s, 'CI dues fee', 50)", (_dsub["id"],))
    import mod_collect as _mcol, mod_subs as _msubs
    with flask_app.test_request_context():
        from flask import g as _g
        _g.me = {"id": ids["admin"], "username": "admin", "role": "admin", "parent_id": None}
        _srow = one("SELECT s.*, p.price FROM subscribers s LEFT JOIN plans p ON p.id = s.plan_id WHERE s.id = %s", (_dsub["id"],))
        _want = _mcol.due_of(_srow)["total"]
    _du = adm.get("/dues?q=%s" % _dsub["username"]).get_data(as_text=True)
    _du_amt = re.search(r"/subscribers/%d.*?<td class=\"num\"><b>([0-9,.]+)</b>" % _dsub["id"], _du, re.S)
    # Monthly statement: only the reseller tiers; their collectors' takings count as theirs
    _st_page = _rc2.get("/statements").get_data(as_text=True)
    # a fresh collection, then void: the renewal, the fee and the balance are undone and the payment leaves Payments
    run("UPDATE panel_admins SET balance = 100000 WHERE id = %s", (ids["reseller"],))
    _before = one("SELECT expiry_date, balance FROM subscribers WHERE id = %s", (_dsub["id"],))
    _rbal0 = float(one("SELECT balance FROM panel_admins WHERE id = %s", (ids["reseller"],))["balance"])
    _fv = _cc.get("/collect/%d" % _dsub["id"]).get_data(as_text=True)
    _cc.post("/collect/%d" % _dsub["id"], data={"_csrf": "ci", "form_token": _tok(_fv), "method": "cash", "amount": "%.2f" % _due(_fv),
                                               "repeat_ok": "1"})
    _vc = one("SELECT * FROM collections WHERE subscriber_id = %s ORDER BY id DESC LIMIT 1", (_dsub["id"],))
    _mid = one("SELECT expiry_date >= CURDATE() AS renewed FROM subscribers WHERE id = %s", (_dsub["id"],))["renewed"]
    _pays_mid = one("SELECT COUNT(*) AS c FROM payments WHERE note LIKE %s", ("%" + _vc["receipt_no"] + "%",))["c"]
    _rv = adm.post("/collections/%d/void" % _vc["id"], data={"_csrf": "ci", "reason": "ci wrong door"}, follow_redirects=True)
    _after = one("SELECT expiry_date, balance FROM subscribers WHERE id = %s", (_dsub["id"],))
    _pays_after = one("SELECT COUNT(*) AS c FROM payments_live WHERE note LIKE %s", ("%" + _vc["receipt_no"] + "%",))["c"]
    _fee_back = one("SELECT paid FROM sub_charges WHERE subscriber_id = %s AND name = 'CI dues fee'", (_dsub["id"],))["paid"]
    _rbal1 = float(one("SELECT balance FROM panel_admins WHERE id = %s", (ids["reseller"],))["balance"])
    _vstat = one("SELECT status FROM collections WHERE id = %s", (_vc["id"],))["status"]
    check("own customers" in _sp and "reseller balance" in _sp and "Company income" in _dr
          and abs(_d["income"]["own"] - _today_own) < 0.01 and _d["pay"]["total"] == _all_today
          and _du_amt and abs(float(_du_amt.group(1).replace(",", "")) - _want) < 0.01 and _want > 0
          and "Bill Collector" not in _st_page and "Technician" not in _st_page
          and _mid == 1 and _pays_mid >= 1 and _vstat == "void" and "undone" in _rv.get_data(as_text=True)
          and _after["expiry_date"] == _before["expiry_date"] and float(_after["balance"]) == float(_before["balance"])
          and _pays_after == 0 and _fee_back == 0 and abs(_rbal1 - _rbal0) < 0.01,
          "Accounting: company income counts the office's own customers and the balance resellers buy (Daily report the "
          "same); Dues shows the real amount owed; the statement lists only reseller tiers; voiding a collection undoes its "
          "renewal, fee and balance, refunds the reseller and takes the payment out of the reports "
          + repr((_d["income"], _today_own, _du_amt.group(1) if _du_amt else None, _want, _before, _after, _pays_after, _fee_back, _rbal0, _rbal1)))
    # ===== bKash Payments: bKash money a reseller sent, added by hand with Trx ID and note; filters by tier and account
    _rn3 = one("SELECT username, balance FROM panel_admins WHERE id = %s", (ids["reseller"],))
    run("DELETE FROM topups WHERE trx_id IN ('CIBK0001', 'CIBK0002')")
    _bp_page = adm.get("/bkash-payments").get_data(as_text=True)
    _add1 = adm.post("/bkash-payments/add", data={"_csrf": "ci", "user_id": str(ids["reseller"]), "amount": "1500",
                                                  "trx_id": "cibk0001", "note": "November balance from 01711"})
    _bal_after = float(one("SELECT balance FROM panel_admins WHERE id = %s", (ids["reseller"],))["balance"])
    _led = one("SELECT amount, method, note FROM user_ledger WHERE user_id = %s ORDER BY id DESC LIMIT 1", (ids["reseller"],))
    _dup = adm.post("/bkash-payments/add", data={"_csrf": "ci", "user_id": str(ids["subreseller"]), "amount": "10",
                                                 "trx_id": "CIBK0001"}, follow_redirects=True).get_data(as_text=True)
    _dup_n = one("SELECT COUNT(*) AS c FROM topups WHERE trx_id = 'CIBK0001'")["c"]
    _res_add = _rc2.post("/bkash-payments/add", data={"_csrf": "ci", "user_id": str(ids["reseller"]), "amount": "99999",
                                                      "trx_id": "CIBK0002"}).status_code
    _by_trx = adm.get("/bkash-payments?q=CIBK0001").get_data(as_text=True)
    _by_note = adm.get("/bkash-payments?q=November+balance").get_data(as_text=True)
    _by_tier = adm.get("/bkash-payments?ptype=reseller&kind=manual").get_data(as_text=True)
    _other_tier = adm.get("/bkash-payments?ptype=retailer&kind=manual").get_data(as_text=True)
    _by_owner = adm.get("/bkash-payments?owner=%s" % _rn3["username"]).get_data(as_text=True)
    _res_sees = _rc2.get("/bkash-payments?q=CIBK0001").get_data(as_text=True)
    check('data-open="bkadd-dlg"' in _bp_page and 'name="ptype"' in _bp_page and 'name="owner"' in _bp_page
          and _add1.status_code == 302 and abs(_bal_after - float(_rn3["balance"]) - 1500) < 0.01
          and _led["method"] == "bkash" and float(_led["amount"]) == 1500 and "CIBK0001" in _led["note"]
          and "already booked" in _dup and _dup_n == 1 and _res_add == 403
          and "CIBK0001" in _by_trx and "November balance" in _by_trx and "CIBK0001" in _by_note
          and "CIBK0001" in _by_tier and "CIBK0001" not in _other_tier and "CIBK0001" in _by_owner
          and "CIBK0001" in _res_sees and "bkadd-dlg" not in _res_sees,
          "bKash Payments: the office adds bKash money a reseller sent (Trx ID, note): their balance and ledger go up, it is "
          "listed and found by Trx ID or note; a Trx ID is used once; resellers cannot add; filters by tier and account")
    # ---- safety patch: the database itself refuses a TrxID booked twice (the UNIQUE KEY), not just the form check
    import pymysql as _pm
    _c9 = db.connect()
    _dup_top = _dup_portal = False
    try:
        with _c9.cursor() as _cur9:
            try:
                _cur9.execute("INSERT INTO topups (user_id, amount, fee, method, note, token, payment_id, trx_id, status, message) "
                              "VALUES (%s, 1, 0, 'bkash', 'CI dup', 'ci-dup-token', 'MANUAL', 'CIBK0001', 'completed', '')",
                              (ids["reseller"],))
                _c9.commit()
            except _pm.err.IntegrityError:
                _dup_top = True
                _c9.rollback()
            _cur9.execute("INSERT INTO portal_payments (subscriber_id, amount, fee, days, token, payment_id, trx_id, status, message) "
                          "VALUES (%s, 1, 0, 30, 'ci-dup-token2', '', 'CIPORTAL9', 'completed', '')", (_nsid,))
            _c9.commit()
            try:
                _cur9.execute("INSERT INTO portal_payments (subscriber_id, amount, fee, days, token, payment_id, trx_id, status, message) "
                              "VALUES (%s, 1, 0, 30, 'ci-dup-token3', '', 'CIPORTAL9', 'completed', '')", (_nsid,))
                _c9.commit()
            except _pm.err.IntegrityError:
                _dup_portal = True
                _c9.rollback()
            _cur9.execute("DELETE FROM portal_payments WHERE trx_id = 'CIPORTAL9'")
            _c9.commit()
    finally:
        _c9.close()
    check(_dup_top and _dup_portal
          and one("SELECT COUNT(*) AS c FROM topups WHERE trx_id = 'CIBK0001'")["c"] == 1,
          "the database itself refuses a TrxID booked twice (UNIQUE on topups and portal_payments), so two adds at once cannot double-book it")
    # ===== Bill collector tools: search suggestions, the map, dues nearby, door visits; no Bangla on their pages
    run("UPDATE subscribers SET status = 'active', balance = 0, net_disabled = 0, grace_until = NULL, expiry_date = CURDATE() - INTERVAL 4 DAY, "
        "expiry_time = NULL, area = 'CI-Lane', lat = 23.810000, lng = 90.410000 WHERE id = %s", (_dsub["id"],))
    run("UPDATE subscribers SET lat = 23.900000, lng = 90.500000 WHERE id = %s", (_rsub["id"],))
    _sg_area = json.loads(_cc.get("/collect/suggest?q=CI-La").get_data(as_text=True))
    _sg_name = json.loads(_cc.get("/collect/suggest?q=%s" % _dsub["username"]).get_data(as_text=True))
    _sg_other = json.loads(_cc.get("/collect/suggest?q=%s" % _asub["username"]).get_data(as_text=True))
    _mp = _cc.get("/collect/map").get_data(as_text=True)
    _md = json.loads(_cc.get("/collect/map/data").get_data(as_text=True))
    _mine_pt = next((p for p in _md if p["id"] == _dsub["id"]), None)
    _nr = json.loads(_cc.get("/collect/near?lat=23.8101&lng=90.4101&r=500").get_data(as_text=True))
    _nr_far = [r["id"] for r in _nr.get("rows", [])]
    _near_sort = _cc.get("/collect?sort=near&lat=23.8101&lng=90.4101").get_data(as_text=True)
    # a visit with a promise for today puts them under Promised today
    _vs = _cc.post("/collect/%d/visit" % _dsub["id"], data={"_csrf": "ci", "outcome": "promised", "follow_up": _dt.date.today().isoformat(),
                                                          "note": "pays after salary"})
    _vrow = one("SELECT outcome, follow_up, created_by FROM sub_calls WHERE subscriber_id = %s ORDER BY id DESC LIMIT 1", (_dsub["id"],))
    _prom = _cc.get("/collect?show=promised").get_data(as_text=True)
    _bad_visit = _cc.post("/collect/%d/visit" % _dsub["id"], data={"_csrf": "ci", "outcome": "promised"}, follow_redirects=True).get_data(as_text=True)
    _office_visit = _cc.post("/collect/%d/visit" % _asub["id"], data={"_csrf": "ci", "outcome": "visit_not_home"}).status_code
    _pages = [_cc.get(u).get_data(as_text=True) for u in ("/collect", "/collect/map", "/collect/%d" % _dsub["id"], "/collect/report")]
    _bn_free = not any(re.search("[ঀ-৿]", h.split("<main", 1)[-1]) for h in _pages)
    check(any(a["name"] == "CI-Lane" for a in _sg_area["areas"]) and any(s["id"] == _dsub["id"] and s["due"] > 0 for s in _sg_name["subs"])
          and not _sg_other["subs"] and 'data-suggest-mode="map"' in _mp and "Dues near me" in _mp
          and _mine_pt and _mine_pt["s"] == "expired" and _mine_pt["due"] > 0 and _mine_pt["url"].endswith("/collect/%d" % _dsub["id"])
          and _nr["ok"] and _dsub["id"] in _nr_far and _rsub["id"] not in _nr_far and "m away" in _near_sort
          and _vs.status_code == 302 and _vrow["outcome"] == "promised" and _vrow["created_by"] == "ci_col"
          and ("/collect/%d\"" % _dsub["id"]) in _prom and "Promised today" in _prom and "promised to pay" in _bad_visit.lower()
          and _office_visit in (403, 404) and _bn_free,
          "Bill collector: search suggests areas and customers (their own only) as they type; the map shows who owes and "
          "finds dues near a point; Nearest to me sorts by distance; a door visit with a promise date shows under Promised "
          "today; no Bangla text on their pages " + repr((_sg_area, _nr.get("n"), _vrow)))
    # ===== Auto renew charges the customer's own price (as Activation), can be reverted; counts follow the real end time
    _ar = one("SELECT s.id, s.username FROM subscribers s JOIN panel_admins a ON a.username = s.created_by JOIN user_plans up "
              "ON up.user_id = a.id AND up.plan_id = s.plan_id JOIN plans p ON p.id = s.plan_id WHERE a.role = 'reseller' "
              "AND up.price <> p.price ORDER BY s.id LIMIT 1")
    run("UPDATE panel_admins SET balance = 100000 WHERE id = %s", (ids["reseller"],))
    run("DELETE FROM payments WHERE subscriber_id = %s AND paid_at >= NOW() - INTERVAL 1 DAY", (_ar["id"],))
    run("UPDATE subscribers SET auto_renew = 1, status = 'active', net_disabled = 0, grace_until = NULL, balance = 1000, "
        "expiry_date = CURDATE() - INTERVAL 1 DAY, expiry_time = NULL WHERE id = %s", (_ar["id"],))
    _ar_before = one("SELECT expiry_date, balance FROM subscribers WHERE id = %s", (_ar["id"],))
    _rb_before = float(one("SELECT balance FROM panel_admins WHERE id = %s", (ids["reseller"],))["balance"])
    with flask_app.test_request_context():
        import mod_subs as _ms2
        _arsub = one("SELECT * FROM subscribers WHERE id = %s", (_ar["id"],))
        _want_price = _ms2.customer_price(_arsub, _ms2._plan(_arsub["plan_id"]))
    import maintenance as _mt2
    _c7 = db.connect()
    with _c7.cursor() as _cur:
        _mt2.subscriber_automation(_c7, _cur)
    _c7.close()
    _arp = one("SELECT * FROM payments WHERE subscriber_id = %s ORDER BY id DESC LIMIT 1", (_ar["id"],))
    _ar_mid = one("SELECT expiry_date, balance FROM subscribers WHERE id = %s", (_ar["id"],))
    _rv2 = adm.post("/subscribers/%d/revert" % _ar["id"], data={"_csrf": "ci", "payment_id": str(_arp["id"])})
    _ar_after = one("SELECT expiry_date, balance FROM subscribers WHERE id = %s", (_ar["id"],))
    _rb_after = float(one("SELECT balance FROM panel_admins WHERE id = %s", (ids["reseller"],))["balance"])
    _gone2 = one("SELECT COUNT(*) AS c FROM payments_live WHERE id = %s", (_arp["id"],))["c"]      # marked void: not in the live rows
    run("UPDATE subscribers SET auto_renew = 0 WHERE id = %s", (_ar["id"],))
    # the package's Auto Renew switch renews its customers even with their own switch off; one with no balance is not renewed
    _pk = one("SELECT plan_id FROM subscribers WHERE id = %s", (_ar["id"],))["plan_id"]
    _pk_was = one("SELECT auto_renew FROM plans WHERE id = %s", (_pk,))["auto_renew"]
    _poor = one("SELECT id FROM subscribers WHERE plan_id = %s AND id <> %s ORDER BY id LIMIT 1", (_pk, _ar["id"]))
    run("UPDATE plans SET auto_renew = 1 WHERE id = %s", (_pk,))
    run("UPDATE subscribers SET auto_renew = 0, status = 'active', net_disabled = 0, balance = 1000, "
        "expiry_date = CURDATE() - INTERVAL 1 DAY, expiry_time = NULL WHERE id = %s", (_ar["id"],))
    if _poor:
        run("UPDATE subscribers SET auto_renew = 1, status = 'active', net_disabled = 0, balance = 0, "
            "expiry_date = CURDATE() - INTERVAL 3 DAY WHERE id = %s", (_poor["id"],))
    _pk_n0 = one("SELECT COUNT(*) AS c FROM payments WHERE subscriber_id = %s", (_ar["id"],))["c"]
    _c8 = db.connect()
    with _c8.cursor() as _cur:
        _mt2.subscriber_automation(_c8, _cur)
    _c8.close()
    _pk_row = one("SELECT expiry_date, balance FROM subscribers WHERE id = %s", (_ar["id"],))
    _pk_n1 = one("SELECT COUNT(*) AS c FROM payments WHERE subscriber_id = %s", (_ar["id"],))["c"]
    _pk_page = adm.get("/subscribers/%d" % _ar["id"]).get_data(as_text=True)
    _poor_row = one("SELECT expiry_date FROM subscribers WHERE id = %s", (_poor["id"],)) if _poor else None
    run("UPDATE plans SET auto_renew = %s WHERE id = %s", (_pk_was, _pk))
    if _poor:
        run("UPDATE subscribers SET auto_renew = 0 WHERE id = %s", (_poor["id"],))
    check(_pk_n1 == _pk_n0 + 1 and _pk_row["expiry_date"] > _dt.date.today() and float(_pk_row["balance"]) < 1000
          and "Already on for everyone on this package" in _pk_page
          and (not _poor or _poor_row["expiry_date"] < _dt.date.today()),
          "Auto renew: the package's Auto Renew switch renews a customer with a balance even when their own switch is "
          "off; a customer with no balance is not renewed " + repr((_pk_n0, _pk_n1, _pk_row, _poor)))
    # auto renew takes only the customer's own balance: with the sub-reseller and reseller at 0 it still renews; the
    # sub-reseller gets their profit (customer price - 450), the reseller their 50 margin; Revert takes it all back
    _rid4, _sid4 = ids["reseller"], ids["subreseller"]
    _jw4 = one("SELECT * FROM subscribers WHERE username = 'badda.jewel'")
    _up4 = run_q("SELECT * FROM user_plans WHERE user_id IN (%s, %s)", (_rid4, _sid4))
    _bal4 = {r["id"]: r["balance"] for r in run_q("SELECT id, balance FROM panel_admins WHERE id IN (%s, %s)", (_rid4, _sid4))}
    _P4 = one("SELECT id FROM plans WHERE validity_days > 0 ORDER BY id LIMIT 1")["id"]
    run("DELETE FROM user_plans WHERE user_id IN (%s, %s) AND plan_id = %s", (_rid4, _sid4, _P4))
    run("INSERT INTO user_plans (user_id, plan_id, price, sub_profit, subreseller_profit) VALUES (%s, %s, 400, 0, 50), "
        "(%s, %s, 450, 100, 0)", (_rid4, _P4, _sid4, _P4))
    run("UPDATE panel_admins SET balance = 0 WHERE id IN (%s, %s)", (_rid4, _sid4))
    run("UPDATE subscribers SET plan_id = %s, auto_renew = 1, status = 'active', net_disabled = 0, grace_until = NULL, "
        "discount = 0, balance = 0, expiry_date = CURDATE() - INTERVAL 1 DAY, expiry_time = NULL WHERE id = %s", (_P4, _jw4["id"]))
    _price4 = float(one("SELECT " + db.CUSTOMER_PRICE + " AS price FROM subscribers s WHERE s.id = %s", (_jw4["id"],))["price"])
    run("UPDATE subscribers SET balance = %s WHERE id = %s", (_price4, _jw4["id"]))
    _c10 = db.connect()
    with _c10.cursor() as _cur:
        _mt2.subscriber_automation(_c10, _cur)
    _c10.close()
    _jw4b = one("SELECT expiry_date, balance FROM subscribers WHERE id = %s", (_jw4["id"],))
    _b4 = {r["id"]: float(r["balance"]) for r in run_q("SELECT id, balance FROM panel_admins WHERE id IN (%s, %s)", (_rid4, _sid4))}
    _ren4 = one("SELECT * FROM payments WHERE subscriber_id = %s ORDER BY id DESC LIMIT 1", (_jw4["id"],))
    _prof4 = adm.get("/reports?tab=profit").get_data(as_text=True)
    adm.post("/subscribers/%d/revert" % _jw4["id"], data={"_csrf": "ci", "payment_id": str(_ren4["id"])})
    _b4r = {r["id"]: float(r["balance"]) for r in run_q("SELECT id, balance FROM panel_admins WHERE id IN (%s, %s)", (_rid4, _sid4))}
    _jw4r = one("SELECT expiry_date, balance FROM subscribers WHERE id = %s", (_jw4["id"],))
    run("DELETE FROM user_plans WHERE user_id IN (%s, %s)", (_rid4, _sid4))
    for _r in _up4:
        run("INSERT INTO user_plans (user_id, plan_id, price, sub_profit, subreseller_profit) VALUES (%s, %s, %s, %s, %s)",
            (_r["user_id"], _r["plan_id"], _r["price"], _r["sub_profit"], _r["subreseller_profit"]))
    for _k, _v in _bal4.items():
        run("UPDATE panel_admins SET balance = %s WHERE id = %s", (_v, _k))
    run("UPDATE subscribers SET plan_id = %s, auto_renew = %s, status = %s, balance = %s, expiry_date = %s, expiry_time = %s, "
        "discount = %s WHERE id = %s", (_jw4["plan_id"], _jw4["auto_renew"], _jw4["status"], _jw4["balance"], _jw4["expiry_date"],
                                        _jw4["expiry_time"], _jw4["discount"], _jw4["id"]))
    check(_jw4b["expiry_date"] > _dt.date.today() and float(_jw4b["balance"]) == 0.0
          and _b4 == {_rid4: 50.0, _sid4: round(_price4 - 450, 2)} and _ren4["payer_id"] == _sid4
          and float(_ren4["cost"]) == 450.0 and _ren4["cost_paid"] == 0
          and _b4r == {_rid4: 0.0, _sid4: 0.0} and float(_jw4r["balance"]) == _price4 and _jw4r["expiry_date"] < _dt.date.today(),
          "Auto renew takes only the customer's own balance (sub-reseller and reseller at 0 still renew): the sub-reseller "
          "gets their profit, the reseller the 50 margin; Revert takes both back and refunds nothing extra "
          + repr((_price4, _jw4b, _b4, _b4r)))
    # Fixed Expire Time: a new package time replaces the customers' own saved end times; auto renew keeps the package time
    _fx_plan = one("SELECT * FROM plans WHERE id = %s", (_pk,))
    _fx_fees = [r["fee_id"] for r in run_q("SELECT fee_id FROM plan_fees WHERE plan_id = %s", (_pk,))]
    run("UPDATE plans SET fixed_expire_time = NULL WHERE id = %s", (_pk,))
    run("UPDATE subscribers SET expiry_time = '14:30', expiry_date = CURDATE() + INTERVAL 10 DAY WHERE id = %s", (_ar["id"],))
    _fx_form = {"_csrf": "ci", "id": str(_pk), "description": _fx_plan["description"] or _fx_plan["label"],
                "price": str(_fx_plan["price"] or 0), "duration": str(_fx_plan["duration"] or 30),
                "duration_type": _fx_plan["duration_type"] or "day", "pool_name": _fx_plan["pool_name"] or "",
                "policy_group": _fx_plan["policy_group"], "fixed_expire_time_on": "1", "fixed_expire_time": "12:00"}
    _fx_save = adm.post("/plans/save", data=_fx_form)
    _fx_t1 = one("SELECT expiry_time FROM subscribers WHERE id = %s", (_ar["id"],))["expiry_time"]
    _fx_rad = (one("SELECT value FROM radcheck WHERE username = %s AND attribute = 'Expiration'", (_ar["username"],)) or {}).get("value", "")
    run("UPDATE subscribers SET expiry_time = '14:30', expiry_date = CURDATE() - INTERVAL 1 DAY, balance = 1000, status = 'active' "
        "WHERE id = %s", (_ar["id"],))
    run("UPDATE plans SET auto_renew = 1 WHERE id = %s", (_pk,))
    _c9 = db.connect()
    with _c9.cursor() as _cur:
        _mt2.subscriber_automation(_c9, _cur)
    _c9.close()
    _fx_t2 = one("SELECT expiry_time, expiry_date FROM subscribers WHERE id = %s", (_ar["id"],))
    _fx_help = adm.get("/plans/%d/edit" % _pk).get_data(as_text=True)
    # put the package back as it was (the form above leaves the switches and quotas it did not send off)
    _fx_cols = [k for k in _fx_plan if k not in ("id", "name", "created_at")]
    run("UPDATE plans SET " + ", ".join("%s = %%s" % k for k in _fx_cols) + " WHERE id = %s",
        [_fx_plan[k] for k in _fx_cols] + [_pk])
    run("DELETE FROM plan_fees WHERE plan_id = %s", (_pk,))
    for _fid in _fx_fees:
        run("INSERT INTO plan_fees (plan_id, fee_id) VALUES (%s, %s)", (_pk, _fid))
    check(_fx_save.status_code == 302 and _fx_t1 is None and "12:00:00" in _fx_rad
          and _fx_t2["expiry_time"] is None and _fx_t2["expiry_date"] > _dt.date.today()
          and "before/after expiration" not in _fx_help and "on the expiry day" in _fx_help,
          "Fixed Expire Time: setting it on a package replaces its customers' own end times (RADIUS ends at the package "
          "time); auto renew keeps the package time; the Auto Renew help says when it renews " + repr((_fx_t1, _fx_rad, _fx_t2)))
    # paid while sitting in the expired notice / policy (also on the day it ended): the live session is reconnected, by
    # auto renew too, so it leaves the restricted IP; a customer who was not restricted is not disconnected
    run("UPDATE plans SET auto_renew = 1 WHERE id = %s", (_pk,))
    run("UPDATE subscribers SET status = 'active', net_disabled = 0, quota_hit = '', grace_until = NULL, balance = 1000, "
        "expiry_date = CURDATE(), expiry_time = '00:00' WHERE id = %s", (_ar["id"],))
    run("DELETE FROM radusergroup WHERE username = %s", (_ar["username"],))
    run("INSERT INTO radusergroup (username, groupname, priority) VALUES (%s, 'expired-notice', 1)", (_ar["username"],))
    run("DELETE FROM coa_queue WHERE username = %s", (_ar["username"],))
    _c10 = db.connect()
    with _c10.cursor() as _cur:
        _mt2.subscriber_automation(_c10, _cur)
    _c10.close()
    _rq_auto = one("SELECT COUNT(*) AS c FROM coa_queue WHERE username = %s AND reason = 'back to the package'", (_ar["username"],))["c"]
    _rq_groups = [r["groupname"] for r in run_q("SELECT groupname FROM radusergroup WHERE username = %s", (_ar["username"],))]
    run("DELETE FROM coa_queue WHERE username = %s", (_ar["username"],))
    with flask_app.test_request_context():
        _c11 = db.connect()
        with _c11.cursor() as _cur:
            _rrow = one("SELECT * FROM subscribers WHERE id = %s", (_ar["id"],))
            __import__("radius").sync_subscriber(_cur, _rrow["username"], _fx_plan, "active", _rrow["expiry_date"], _rrow["static_ip"])
        _c11.commit()
        _c11.close()
    _rq_again = one("SELECT COUNT(*) AS c FROM coa_queue WHERE username = %s", (_ar["username"],))["c"]
    run("UPDATE plans SET auto_renew = %s WHERE id = %s", (_fx_plan["auto_renew"], _pk))
    check(_rq_auto == 1 and "expired-notice" not in _rq_groups and _fx_plan["name"] in _rq_groups and _rq_again == 0,
          "Payment out of the expired notice (on the day it ended too, by auto renew as well): the live session is "
          "reconnected so it leaves the restricted IP; one already on the package is not disconnected "
          + repr((_rq_auto, _rq_groups, _rq_again)))
    # Take payment (All Subscribers) with a minus amount: a reseller takes back what was added too much
    run("UPDATE panel_admins SET balance = 5000 WHERE id = %s", (ids["reseller"],))
    run("UPDATE subscribers SET balance = 0 WHERE id = %s", (_rsub["id"],))
    _tb = []
    for _am in ("100", "-100", "-1"):
        _rc2.post("/subscribers/%d/balance" % _rsub["id"], data={"_csrf": "ci", "amount": _am, "method": "cash", "next": "/subscribers"})
        _tb.append((float(one("SELECT balance FROM subscribers WHERE id = %s", (_rsub["id"],))["balance"]),
                    float(one("SELECT balance FROM panel_admins WHERE id = %s", (ids["reseller"],))["balance"]),
                    one("SELECT note FROM sub_ledger WHERE subscriber_id = %s ORDER BY id DESC LIMIT 1", (_rsub["id"],))["note"]))
    _tb_inp = _re2.search(r'<input id="pay-amt"[^>]*>', _rc2.get("/subscribers").get_data(as_text=True))
    check(_tb == [(100.0, 4900.0, "Payment (Cash)"), (0.0, 5000.0, "Taken back (Cash)"), (0.0, 5000.0, "Taken back (Cash)")]
          and _tb_inp and "min=" not in _tb_inp.group(0) and "inputmode" not in _tb_inp.group(0),
          "Take payment: a minus amount takes money back to the reseller, never below zero, and the form accepts it %r" % (_tb,))
    # Ledger > Reverse: only the administrator undoes a top-up made by mistake; a reseller's money goes back to them;
    # once only; never when the money is already spent
    run("UPDATE panel_admins SET balance = 5000 WHERE id = %s", (ids["reseller"],))
    run("UPDATE subscribers SET balance = 0 WHERE id = %s", (_rsub["id"],))
    _rv_r0 = float(one("SELECT balance FROM panel_admins WHERE id = %s", (ids["reseller"],))["balance"])
    _rc2.post("/subscribers/%d/balance" % _rsub["id"], data={"_csrf": "ci", "amount": "120", "note": "by mistake"})
    _rv_line = one("SELECT * FROM sub_ledger WHERE subscriber_id = %s ORDER BY id DESC LIMIT 1", (_rsub["id"],))
    _rv_r1 = float(one("SELECT balance FROM panel_admins WHERE id = %s", (ids["reseller"],))["balance"])
    _rv_url = "/subscribers/%d/ledger/%d/reverse" % (_rsub["id"], _rv_line["id"])
    _rv_by_res = _rc2.post(_rv_url, data={"_csrf": "ci"}).status_code
    _rv_by_staff = st.post(_rv_url, data={"_csrf": "ci"}).status_code
    _rv_page_res = _rc2.get("/subscribers/%d" % _rsub["id"]).get_data(as_text=True)
    _rv_page_adm = adm.get("/subscribers/%d" % _rsub["id"]).get_data(as_text=True)
    _rv_ok = adm.post(_rv_url, data={"_csrf": "ci"}).status_code
    _rv_sub = float(one("SELECT balance FROM subscribers WHERE id = %s", (_rsub["id"],))["balance"])
    _rv_r2 = float(one("SELECT balance FROM panel_admins WHERE id = %s", (ids["reseller"],))["balance"])
    _rv_rev = one("SELECT * FROM sub_ledger WHERE subscriber_id = %s ORDER BY id DESC LIMIT 1", (_rsub["id"],))
    _rv_uled = one("SELECT * FROM user_ledger WHERE user_id = %s ORDER BY id DESC LIMIT 1", (ids["reseller"],))
    adm.post(_rv_url, data={"_csrf": "ci"})
    _rv_twice = float(one("SELECT balance FROM panel_admins WHERE id = %s", (ids["reseller"],))["balance"])
    _rv_after_page = adm.get("/subscribers/%d" % _rsub["id"]).get_data(as_text=True)
    # spent: an administrator's top-up already used, so the balance is lower than it
    adm.post("/subscribers/%d/balance" % _rsub["id"], data={"_csrf": "ci", "amount": "80"})
    _rv_sp = one("SELECT id FROM sub_ledger WHERE subscriber_id = %s ORDER BY id DESC LIMIT 1", (_rsub["id"],))
    run("UPDATE subscribers SET balance = 30 WHERE id = %s", (_rsub["id"],))
    adm.post("/subscribers/%d/ledger/%d/reverse" % (_rsub["id"], _rv_sp["id"]), data={"_csrf": "ci"})
    _rv_sp_bal = float(one("SELECT balance FROM subscribers WHERE id = %s", (_rsub["id"],))["balance"])
    _rv_sp_row = one("SELECT reversed_at FROM sub_ledger WHERE id = %s", (_rv_sp["id"],))
    run("UPDATE subscribers SET balance = 0 WHERE id = %s", (_rsub["id"],))
    check(_rv_line["kind"] == "topup" and abs(_rv_r0 - _rv_r1 - 120) < 0.01
          and _rv_by_res == 403 and _rv_by_staff in (403, 404) and "/reverse" not in _rv_page_res and _rv_url in _rv_page_adm
          and _rv_ok == 302 and _rv_sub == 0 and abs(_rv_r2 - _rv_r0) < 0.01
          and _rv_rev["kind"] == "reversal" and float(_rv_rev["amount"]) == -120
          and float(_rv_uled["amount"]) == 120 and abs(_rv_twice - _rv_r2) < 0.01
          and _rv_url not in _rv_after_page and "Reversed" in _rv_after_page
          and _rv_sp_bal == 30 and _rv_sp_row["reversed_at"] is None,
          "Ledger > Reverse: only the administrator undoes a balance top-up; the reseller who gave it gets it back; it "
          "is undone once; a top-up already spent is not reversed "
          + repr((_rv_line["kind"], _rv_by_res, _rv_by_staff, _rv_ok, _rv_sub, _rv_r0, _rv_r1, _rv_r2, _rv_twice, _rv_sp_bal)))
    # Owner's rule (2026-12-24): the administrator's Add Balance on a seller's customer is taken from the seller the
    # customer belongs to; taking it back returns it; too little there: nothing changes; company customers: nobody pays
    def _bp_state():
        return (float(one("SELECT balance FROM panel_admins WHERE id = %s", (ids["reseller"],))["balance"]),
                float(one("SELECT balance FROM subscribers WHERE id = %s", (_rsub["id"],))["balance"]))
    _bp_url = "/subscribers/%d/balance" % _rsub["id"]
    _bp_old = one("SELECT created_by FROM subscribers WHERE id = %s", (_rsub["id"],))["created_by"]
    run("UPDATE subscribers SET created_by = (SELECT username FROM panel_admins WHERE id = %s), balance = 0 WHERE id = %s", (ids["reseller"], _rsub["id"]))
    run("UPDATE panel_admins SET balance = 500 WHERE id = %s", (ids["reseller"],))
    adm.post(_bp_url, data={"_csrf": "ci", "amount": "200"})
    _bp_add = _bp_state()
    _bp_line = one("SELECT id, seller_id FROM sub_ledger WHERE subscriber_id = %s ORDER BY id DESC LIMIT 1", (_rsub["id"],))
    _bp_ul = one("SELECT amount, balance_after, created_by FROM user_ledger WHERE user_id = %s ORDER BY id DESC LIMIT 1", (ids["reseller"],))
    adm.post(_bp_url, data={"_csrf": "ci", "amount": "-50"})
    _bp_back = _bp_state()
    adm.post(_bp_url, data={"_csrf": "ci", "amount": "351"})             # the reseller has 350
    _bp_short = _bp_state()
    adm.post("/subscribers/mass-payment", data={"_csrf": "ci", "ids": [str(_rsub["id"])], "method": "Nagad", "amount": "100"})
    _bp_mass = _bp_state()
    adm.post("/subscribers/mass-payment", data={"_csrf": "ci", "ids": [str(_rsub["id"])], "method": "Nagad", "amount": "251"})
    _bp_mass_short = _bp_state()
    adm.post("/subscribers/%d/ledger/%d/reverse" % (_rsub["id"], _bp_line["id"]), data={"_csrf": "ci"})
    _bp_rev = _bp_state()
    run("UPDATE subscribers SET created_by = 'admin' WHERE id = %s", (_rsub["id"],))
    adm.post(_bp_url, data={"_csrf": "ci", "amount": "40"})
    _bp_own = _bp_state()
    check(_bp_add == (300, 200) and _bp_line["seller_id"] == ids["reseller"]
          and (float(_bp_ul["amount"]), float(_bp_ul["balance_after"]), _bp_ul["created_by"]) == (-200, 300, "admin")
          and _bp_back == (350, 150) and _bp_short == _bp_back
          and _bp_mass == (250, 250) and _bp_mass_short == _bp_mass
          and _bp_rev == (450, 50) and _bp_own == (450, 90),
          "Admin's Add Balance / Mass Payment on a reseller's customer: taken from the reseller, returned on withdrawal and "
          "Reverse, refused when the reseller has too little; a company customer costs nobody "
          + repr((_bp_add, _bp_line, _bp_back, _bp_short, _bp_mass, _bp_mass_short, _bp_rev, _bp_own)))
    run("UPDATE subscribers SET created_by = %s, balance = 0 WHERE id = %s", (_bp_old, _rsub["id"]))
    run("UPDATE panel_admins SET balance = 5000 WHERE id = %s", (ids["reseller"],))
    # one rule for "expired" everywhere: the Home counters, the reports and the list agree, also on the day it ends
    if _dt.datetime.now().hour >= 1:
        run("UPDATE subscribers SET status = 'active', expiry_date = CURDATE(), expiry_time = %s, grace_until = NULL WHERE id = %s",
            ((_dt.datetime.now() - _dt.timedelta(hours=1)).strftime("%H:%M"), _ar["id"]))
    import dash as _dash
    with flask_app.test_request_context():
        from flask import g as _g2
        _g2.me = {"id": ids["admin"], "username": "admin", "role": "admin", "parent_id": None}
        _g2.perms = __import__("core").load_perms("admin")
        _dsub_stats = _dash.subscriber()
    _list_exp = adm.get("/subscribers?status=expired&per=500").get_data(as_text=True)
    _n_list = int(re.search(r"<b>\(([0-9,]+)\)</b>", _list_exp).group(1).replace(",", ""))
    _dash_exp = int(str(next((c[1] for c in _dsub_stats["cards"] if "xpired" in c[0] and "nline" not in c[0]), -1)).replace(",", ""))
    check(_arp and _arp["received_by"] == "auto" and abs(float(_arp["amount"]) - _want_price) < 0.01
          and abs(float(_ar_before["balance"]) - float(_ar_mid["balance"]) - _want_price) < 0.01
          and _arp["prev_expiry"] == _ar_before["expiry_date"] and _rv2.status_code == 302 and _gone2 == 0
          and _ar_after["expiry_date"] == _ar_before["expiry_date"] and float(_ar_after["balance"]) == float(_ar_before["balance"])
          and abs(_rb_after - _rb_before) < 0.01 and _dash_exp == _n_list,
          "Auto renew charges the customer's own price (a reseller's price, as Activation) and can be reverted (expiry, "
          "balance and the reseller's cost back); the Home Expired counter matches the Expired list "
          + repr((_want_price, _arp and _arp["amount"], _dash_exp, _n_list)))
    # ===== My Profile: an unknown form section is refused; a new password signs the account out everywhere else
    _sp_row = one("SELECT id, full_name, password_hash FROM panel_admins WHERE id = %s", (ids["staff"],))
    run("INSERT INTO role_funcs (role, fkey, allowed) VALUES ('support', 'prof.edit', 0) ON DUPLICATE KEY UPDATE allowed = 0")
    _pa, _pb = client(ids["staff"]), client(ids["staff"])
    _sec = _pa.post("/profile", data={"_csrf": "ci", "section": "anything", "full_name": "CI bypass", "phone": "", "email": ""}).status_code
    _name_kept = one("SELECT full_name FROM panel_admins WHERE id = %s", (ids["staff"],))["full_name"] == _sp_row["full_name"]
    run("DELETE FROM role_funcs WHERE role = 'support' AND fkey = 'prof.edit'")
    run("UPDATE panel_admins SET password_hash = %s WHERE id = %s", (generate_password_hash("OldPass123!"), ids["staff"]))
    _b_before = _pb.get("/").status_code
    _chg = _pa.post("/profile", data={"_csrf": "ci", "section": "password", "current": "OldPass123!", "new": "NewPass456!",
                                      "again": "NewPass456!"}, follow_redirects=True).get_data(as_text=True)
    _a_after = _pa.get("/")
    _b_after = _pb.get("/")
    _sv = one("SELECT session_ver FROM panel_admins WHERE id = %s", (ids["staff"],))["session_ver"]
    run("UPDATE panel_admins SET password_hash = %s WHERE id = %s", (_sp_row["password_hash"], ids["staff"]))
    check(_sec == 400 and _name_kept and _b_before == 200 and "signed out" in _chg and _a_after.status_code == 200
          and _b_after.status_code == 302 and "/login" in _b_after.headers.get("Location", "") and int(_sv) >= 1,
          "My Profile: an unknown form section is refused (no way around the Edit tick); changing the password signs the "
          "account out on every other device and keeps this one signed in")
    # ===== P1 fix: a password set by someone else also signs the account out everywhere else
    run("UPDATE panel_admins SET session_ver = 0 WHERE id = %s", (ids["staff"],))
    _sv0 = int(one("SELECT session_ver FROM panel_admins WHERE id = %s", (ids["staff"],))["session_ver"])
    _pz = client(ids["staff"])
    _pz_before = _pz.get("/").status_code
    _rst = adm.post("/admins/%d/password" % ids["staff"], data={"_csrf": "ci", "password": "Forced789!"}).status_code
    _pz_after = _pz.get("/")
    _sv1 = int(one("SELECT session_ver FROM panel_admins WHERE id = %s", (ids["staff"],))["session_ver"])
    run("UPDATE panel_admins SET password_hash = %s WHERE id = %s", (_sp_row["password_hash"], ids["staff"]))
    check(_sv0 == 0 and _pz_before == 200 and _rst == 302 and _pz_after.status_code == 302
          and "/login" in _pz_after.headers.get("Location", "") and _sv1 == _sv0 + 1,
          "Admin password reset: a password set by the administrator signs the account out on every other device too")
    # ...and an administrator setting their own password on the Users page stays signed in here, signed out elsewhere
    _ad_hash = one("SELECT password_hash FROM panel_admins WHERE id = %s", (ids["admin"],))["password_hash"]
    _ad_other = client(ids["admin"])
    _ad_other.get("/")
    _own_rst = adm.post("/admins/%d/password" % ids["admin"], data={"_csrf": "ci", "password": "OwnReset789!"}).status_code
    _own_here = adm.get("/").status_code
    _own_other = _ad_other.get("/")
    run("UPDATE panel_admins SET password_hash = %s WHERE id = %s", (_ad_hash, ids["admin"]))
    check(_own_rst == 302 and _own_here == 200 and _own_other.status_code == 302
          and "/login" in _own_other.headers.get("Location", ""),
          "Users page, own password: the browser that changed it stays signed in, other devices are signed out "
          + repr((_own_rst, _own_here, _own_other.status_code)))
    # ===== Review fixes: templates office-only; import only own customers; one bKash TrxID once; safe CSV; login limit
    _tpl_before = one("SELECT body FROM message_templates WHERE kind = 'sms' AND name = 'payment'")
    _tr_page = _rc2.get("/templates?kind=sms").get_data(as_text=True)
    _tr_save = _rc2.post("/templates/save", data={"_csrf": "ci", "kind": "sms", "name": "payment", "body": "CI reseller text"}).status_code
    _tpl_after = one("SELECT body FROM message_templates WHERE kind = 'sms' AND name = 'payment'")
    _ta_save = adm.post("/templates/save", data={"_csrf": "ci", "kind": "sms", "name": "ci_office_tpl", "body": "CI office text"}).status_code
    _ta_row = one("SELECT id FROM message_templates WHERE kind = 'sms' AND name = 'ci_office_tpl'")
    _tr_del = _rc2.post("/templates/%d/delete" % _ta_row["id"], data={"_csrf": "ci"}).status_code if _ta_row else 0
    # CSV import: a reseller's "update" touches only their own customers
    import io as _io2
    _off = one("SELECT id, username, full_name FROM subscribers WHERE created_by NOT IN (SELECT username FROM panel_admins WHERE role IN "
               "('reseller', 'subreseller', 'retailer')) ORDER BY id LIMIT 1")
    _own = one("SELECT id, username, full_name FROM subscribers WHERE created_by = %s ORDER BY id LIMIT 1", (_rname2,))
    _csv = "username,full_name" + chr(10) + "%s,CI taken over" % _off["username"] + chr(10) + "%s,CI own rename" % _own["username"] + chr(10)
    _imp = _rc2.post("/import", data={"_csrf": "ci", "mode": "update", "file": (_io2.BytesIO(_csv.encode()), "x.csv")},
                     content_type="multipart/form-data").get_data(as_text=True)
    _off_name = one("SELECT full_name FROM subscribers WHERE id = %s", (_off["id"],))["full_name"]
    _own_name = one("SELECT full_name FROM subscribers WHERE id = %s", (_own["id"],))["full_name"]
    run("UPDATE subscribers SET full_name = %s WHERE id = %s", (_own["full_name"], _own["id"]))
    # one bKash TrxID, one booking: the collector cannot reuse an SMS payment's TrxID; an SMS for a collected TrxID is not booked
    run("INSERT IGNORE INTO sms_payments (trx_id, amount, payer, ref, sms_text, status, source) VALUES ('CIDUP0001', 100, '017', '', '', 'renewed', 'phone')")
    run("UPDATE subscribers SET status = 'active', balance = 0, expiry_date = CURDATE() - INTERVAL 3 DAY WHERE id = %s", (_dsub["id"],))
    _fd = _cc.get("/collect/%d" % _dsub["id"]).get_data(as_text=True)
    _dup_c = _cc.post("/collect/%d" % _dsub["id"], data={"_csrf": "ci", "form_token": _tok(_fd), "method": "bkash", "amount": "10",
                                                        "trx_id": "CIDUP0001", "repeat_ok": "1"}, follow_redirects=True).get_data(as_text=True)
    _dup_n = one("SELECT COUNT(*) AS c FROM collections WHERE trx_id = 'CIDUP0001'")["c"]
    run("INSERT INTO collections (receipt_no, subscriber_id, username, collector_id, amount, method, trx_id) VALUES "
        "('CI-DUP-2', %s, %s, %s, 100, 'bkash', 'CIDUP0002')", (_dsub["id"], _dsub["username"], _col["id"]))
    setv("bksms_on", "1")
    import mod_bksms as _bk2, core as _core2
    with flask_app.test_request_context():
        _code = _core2.sub_code(_dsub["id"])
        _ing = _bk2.ingest("You have received Tk 100.00 from 01700000000. Ref %s. Fee Tk 0.00. Balance Tk 1.00. TrxID CIDUP0002 "
                           "at 01/12/2026 09:05" % _code, "bKash", "phone")
    _sms_row = one("SELECT status, message FROM sms_payments WHERE trx_id = 'CIDUP0002'")
    # exports: a name typed as a formula stays text
    run("UPDATE subscribers SET full_name = '=HYPERLINK(\"http://x\")' WHERE id = %s", (_own["id"],))
    _exp = adm.get("/subscribers/export.csv?q=%s" % _own["username"]).get_data(as_text=True)
    run("UPDATE subscribers SET full_name = %s WHERE id = %s", (_own["full_name"], _own["id"]))
    # sign-in: many failures for one account from different addresses stop it for a while
    for k in range(20):
        run("INSERT INTO audit_log (admin, action, target, detail, ip) VALUES ('ci_target', 'login_failed', 'ci_target', '', %s)",
            ("10.9.%d.%d" % (k // 200, k % 200),))
    _lgc = flask_app.test_client()
    with _lgc.session_transaction() as _ls:
        _ls["csrf"] = "ci"
    _lg = _lgc.post("/login", data={"_csrf": "ci", "username": "ci_target", "password": "x"})
    _lg_txt = _lg.get_data(as_text=True)
    run("DELETE FROM audit_log WHERE target = 'ci_target'")
    check("New template" not in _tr_page and _tr_save == 403 and (_tpl_after or {}).get("body") == (_tpl_before or {}).get("body")
          and _ta_save == 302 and _ta_row and _tr_del == 403
          and _off_name == _off["full_name"] and _own_name == "CI own rename" and "belongs to another account" in _imp
          and "already booked" in _dup_c and _dup_n == 0 and _ing.get("status") == "duplicate" and _sms_row and _sms_row["status"] == "ignored"
          and "'=HYPERLINK" in _exp and "for this account" in _lg_txt,
          "Review fixes: only the office edits message templates; a reseller's CSV update leaves other owners' customers alone; "
          "one bKash TrxID books once (collector / SMS); exports never run formulas; sign-in limited per account "
          + repr((_tr_save, _tr_del, _off_name, _ing, _sms_row, _lg.status_code)))
    # ---- UI top-10 (2026-11-26): money, confirms, tap targets, charts, collapsibles, settings, cards, chips, de-inline
    _money = flask_app.jinja_env.filters["money"]
    _subs = adm.get("/subscribers").get_data(as_text=True)
    _dash = adm.get("/").get_data(as_text=True)
    _sett = adm.get("/settings").get_data(as_text=True)
    _tick = adm.get("/tickets").get_data(as_text=True)
    check(_money(1200) == "1,200.00" and _money(1200.5) == "1,200.50" and _money(0) == "0.00"
          and 'data-card="key"' in _subs,
          "money always shows two decimals (1,200.00, never 1,200), and the subscriber list shows Balance/Due on phone cards")
    run("INSERT INTO sub_charges (subscriber_id, name, amount) VALUES (%s, 'CI chips', 5000)", (_rsub["id"],))
    _cf = _cc.get("/collect/%d" % _rsub["id"]).get_data(as_text=True)   # the form is the collector's page: the office gets 403 here
    check('data-confirm="Receive this payment?"' in _cf and "if (!e.defaultPrevented) go.disabled = true;" in _cf
          and 'data-amt="500.00"' in _cf and 'data-amt="1000.00"' in _cf and 'data-amt="2000.00"' in _cf,
          "the collect form asks before posting a payment (and the ask does not break the submit), with 500/1000/2000 quick chips")
    check('data-confirm="Resolve the ticked tickets? The customers are told they are solved and asked to rate it."' in _tick
          and 'data-confirm="Close the ticked tickets?"' in _tick and "data-bulk-apply" in _subs,
          "bulk ticket Resolve/Close ask first (only Resolve tells the customer), and the subscriber bulk Apply names its action")
    check('class="dash-v subs-v"' in _subs and "data-bulk-apply" in _subs and 'id="subsTable"' in _subs,
          "subscriber list: the violet layout, with the bulk actions and the table as before")
    _dash_src = open(os.path.join(ROOT, "panel", "templates", "dashboard.html"), encoding="utf-8").read()
    check(_dash.count("data-panel-toggle") == 6 and _dash_src.count("data-panel-toggle") == 7
          and 'aria-current="page"' in _sett and 'class="set-nav-d"' in _sett,
          "the dashboard has a collapse toggle on every section (6 for the office, 7 in the template incl. the sellers' own list; the bandwidth and revenue panels were removed), "
          "and Settings marks the open page and collapses its long nav on phones")
    _css = open(os.path.join(ROOT, "panel", "static", "css", "app.css"), encoding="utf-8").read()
    _cjs = open(os.path.join(ROOT, "panel", "static", "js", "charts.js"), encoding="utf-8").read()
    _ajs = open(os.path.join(ROOT, "panel", "static", "js", "app.js"), encoding="utf-8").read()
    check(".btn.sm { height: 40px; }" in _css and ".cl-chip, .cl-quick button, .cl-filters select { height: 40px; }" in _css
          and ".cl-acts .btn, .cl-cash .btn, .clm-near .btn { height: 44px; }" in _css
          and ".btn.tb" not in _css and ".btn.blue" not in _css and ".btn.primary.green" in _css
          and ".note-box.info" in _css and ".set-nav-d" in _css,
          "phones get 44px primary buttons and 40px small buttons/chips; the dead .btn.tb/.btn.blue variants are gone")
    check("setSvgLabel" in _cjs and "tabindex" in _cjs and '"sr-only"' in _cjs
          and "data-autosubmit" in _ajs and "tok-eye" in _ajs and 'applyBtn.dataset.confirm = "Apply \\""' in _ajs and "isp-dash-" in _ajs,
          "charts are keyboard-readable with a hidden data table, and the moved settings scripts and bulk/dashboard helpers live in app.js")
    _tbl_fn = _cjs.split("function addTable", 1)[1].split("\n  }\n", 1)[0] if "function addTable" in _cjs else ""
    check('box.className = "sr-only"' in _tbl_fn and "t.className" not in _tbl_fn and "box.appendChild(t)" in _tbl_fn,
          "a chart's hidden data table sits in a 1px div (a table itself ignores height: 1px and stretched the page "
          "into endless blank scroll)")
    _bk = open(os.path.join(ROOT, "panel", "templates", "settings_backup.html"), encoding="utf-8").read()
    _st = open(os.path.join(ROOT, "panel", "templates", "settings.html"), encoding="utf-8").read()
    _sl = open(os.path.join(ROOT, "panel", "templates", "settings_logs.html"), encoding="utf-8").read()
    _ex = open(os.path.join(ROOT, "panel", "templates", "expired_notice.html"), encoding="utf-8").read()
    check('style="' not in _bk and "<script" not in _st and "<script" not in _sl and "<style>" in _ex,
          "Backup settings has no inline styles left and the two moved settings scripts are gone; "
          "the expired-notice page keeps its inline style on purpose (captive portal)")
    _cf_src = open(os.path.join(ROOT, "panel", "templates", "collect_form.html"), encoding="utf-8").read()
    check("for chip in (500, 1000, 2000)" in _cf_src and "due.total >= chip" in _cf_src,
          "quick chips are rendered only when the due covers them")
    _gate_stack.close()                                           # the payment-entry gate is back in force
    # ---- Payment entry: Payments > add (money received by the company) is Administrator-only; resellers and sub-resellers pay for their OWN customers
    # on the customer routes (tests/test_money_integrity.py: PAY.sellers_allowed, PAY.non_admin_denied)
    _pe_sub = one("SELECT id, username, created_by FROM subscribers WHERE created_by = 'karim' LIMIT 1") or one("SELECT id, username, created_by FROM subscribers LIMIT 1")
    _pe_pay = one("SELECT COUNT(*) AS n FROM payments")["n"]
    for _who, _uid in (("reseller", ids["reseller"]), ("sub-reseller", ids["subreseller"])):
        _c = client(_uid)
        _codes = (_c.post("/payments/add", data={"_csrf": "ci", "username": _pe_sub["username"], "amount": "10", "method": "cash"}).status_code,
                  _c.post("/admins/balance", data={"_csrf": "ci", "user_id": str(ids["reseller"]), "amount": "10", "method": "cash"}).status_code,
                  _c.post("/bkash-payments/add", data={"_csrf": "ci", "user_id": str(ids["reseller"]), "trx_id": "PEGATE0001", "amount": "10"}).status_code)
        check(_codes == (403, 403, 403), "payment entry: %s is refused on payments/add, a seller's balance recharge and a seller's bKash recharge (got %s)" % (_who, _codes))
    check(one("SELECT COUNT(*) AS n FROM payments")["n"] == _pe_pay, "payment entry: the refused requests recorded nothing")
    _ap = adm.post("/payments/add", data={"_csrf": "ci", "username": _pe_sub["username"], "amount": "10", "method": "cash"}).status_code
    check(_ap in (200, 302) and one("SELECT COUNT(*) AS n FROM payments")["n"] == _pe_pay + 1, "payment entry: the administrator can record a payment")
    check(client(ids["reseller"]).get("/payments").status_code < 500 and adm.get("/payments").status_code == 200,
          "payment entry: payment history pages still open (the rule is about entering, not reading)")
    # ---- S0: no unsafe password value reaches FreeRADIUS (audit finding N-01); the checks live in tests/test_password_safety.py
    import test_password_safety
    test_password_safety.run_checks(check, flask_app, ids, db, radius)
    return bad


# ===================================================================== page walk
SKIP = re.compile(r"ping|sync|test|export|download|backup|kick|disconnect|delete|logout|restore|reload|sample|walk|poll|probe|"
                  r"send|run|bkash_callback|portal_bkash|print_all")


def blocked(*a, **k):
    raise OSError("blocked in the page test (no processes or network)")


def main():
    conn = db.connect()
    print("== seeding sample data")
    ids = seed(conn)
    conn.close()

    subprocess.run = subprocess.Popen = subprocess.check_output = subprocess.call = blocked
    urllib.request.urlopen = blocked
    import app as panel
    flask_app = panel.app
    flask_app.config.update(TESTING=False, PROPAGATE_EXCEPTIONS=True)
    import opkey_client
    flask_app.test_client_class = opkey_client.OpKeyClient      # every POST carries a fresh request key, like a browser form

    cur_conn = db.connect(); c = cur_conn.cursor()
    c.execute("SELECT token FROM portal_payments WHERE id = 1"); token = c.fetchone()["token"]
    cur_conn.close()
    values = {"key": token, "slug": "bkash", "kind": "logo", "role": "support", "name": "none.sql.gz"}

    rules = [r for r in flask_app.url_map.iter_rules() if "GET" in r.methods and r.endpoint != "static"]
    users = [("admin", ids["admin"]), ("reseller", ids["reseller"]), ("staff", ids["staff"]), ("portal", None)]
    results, failures = {}, []
    for role, uid in users:
        client = flask_app.test_client()
        with client.session_transaction() as s:
            s["csrf"] = "ci"
            if uid:
                s["uid"] = uid
            else:
                s["cid"] = ids["portal_sub"]
        for r in rules:
            if SKIP.search(r.endpoint) or (role == "portal") != r.endpoint.startswith("portal"):
                continue
            url = r.rule
            for arg in r.arguments:
                url = re.sub(r"<(?:[a-z]+:)?%s>" % arg, str(values.get(arg, 1)), url)
            t0 = time.time()
            try:
                code = client.get(url).status_code
                err = None
            except Exception as exc:
                code, err = 500, exc
            ms = int((time.time() - t0) * 1000)
            results[code] = results.get(code, 0) + 1
            if os.environ.get("PAGES_VERBOSE"):
                print("  %s %-8s %s" % (code, role, url))
            if code >= 500:
                where, msg = "panel/app.py", "HTTP %s" % code
                if err is not None:
                    frames = [f for f in traceback.extract_tb(err.__traceback__) if f.filename.startswith(ROOT)]
                    if frames:
                        where = "%s:%s" % (os.path.relpath(frames[-1].filename, ROOT).replace(os.sep, "/"), frames[-1].lineno)
                    msg = "%s: %s" % (type(err).__name__, str(err)[:160])
                failures.append((role, url, r.endpoint, where, msg))
            elif ms > 3000:
                print("  slow: %s %s %d ms" % (role, url, ms))

    print("== results:", ", ".join("%s x%d" % (k, v) for k, v in sorted(results.items())))
    for role, url, ep, where, msg in failures:
        print("FAIL %-8s %-40s %s  (%s)" % (role, url, msg, where))
        if GH:
            f, _, line = where.partition(":")
            print("::error file=%s,line=%s::%s %s (as %s): %s" % (f, line or 1, ep, url, role, msg.replace("\n", " ")))
    print("== %d page(s) failed" % len(failures) if failures else "== all pages answered without errors")
    print("== business rules")
    try:
        broken = check_rules(flask_app, ids)
    finally:
        restore_payment_gate()          # the production rule is back in force whatever happened above
    for b in broken:
        if GH:
            print("::error file=tests/test_pages.py,line=1::Rule failed: %s" % b)
    print("== %d rule(s) failed" % len(broken) if broken else "== all rules hold")
    return 1 if failures or broken else 0


if __name__ == "__main__":
    sys.exit(main())
