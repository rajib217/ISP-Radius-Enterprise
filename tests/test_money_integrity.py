"""S1 regression tests for the money findings of docs/ACCOUNTING_COLLECTION_REMEDIATION_PLAN.md (tests A-J, H17-H24) and
docs/FULL_PROJECT_HEALTH_AUDIT.md. Each test states the CORRECT behaviour. Tests marked `defect` fail today, because the finding
they cover is still open; they must turn green only when the fix of that finding is made (S2 and later). Tests marked `control`
describe behaviour that is already correct and must stay green. Which plan tests this file covers, and which need things that do
not exist yet, is in docs/S1_TEST_COVERAGE.md.

SAFETY (plan section 7.1): this file refuses to start unless
  * DB_HOST is 127.0.0.1 or localhost,
  * DB_NAME starts with race_, and
  * that database holds the marker row written by tests/race_db_up.sh (a disposable database made for these tests).
It needs an EMPTY such database (it seeds the page-test sample data) and must never be pointed at production or a shared database.

  bash tests/race_db_up.sh race_money            # on the machine with the throw-away MariaDB
  DB_HOST=127.0.0.1 DB_PORT=3307 DB_USER=radius_panel DB_PASS=ci-test DB_NAME=race_money python tests/test_money_integrity.py

Options:
  --expect-baseline   passes (exit 0) only when every `defect` test FAILS and every `control` test PASSES: proof that the tests see the
                      known defects. This is what to run before a fix exists.
  --only A2,B1        run only these test ids (comma list);  --list  show the tests and exit
  --repeat N          run each test N times (a defect test counts as failed if any run fails; a pass needs all runs to pass)
Without --expect-baseline the exit code is 0 only when every test passes (the state after all fixes).
Restore tests need RACE_DUMP_CMD and RACE_LOAD_CMD (commands that dump and load THIS disposable database); without them they are
reported NOT RUN, and a test that is not run never counts as passed.

This file is intentionally NOT part of .github/workflows/deploy.yml: while the defects are open it would fail and block every deploy.
Wiring it into CI is a decision for the owner once the fixes exist.
"""
import os
import re
import shlex
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from html.parser import HTMLParser

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tests"))

MARKER = "disposable-race-database"


class NotRun(Exception):
    """The test could not run here (a missing tool or setting). It never counts as passed."""


# ============================================================================================ safety guard
def _refuse(msg):
    sys.exit("REFUSING TO RUN: " + msg)


def guard_env():
    host, name = os.environ.get("DB_HOST", "127.0.0.1"), os.environ.get("DB_NAME", "")
    if host not in ("127.0.0.1", "localhost"):
        _refuse("DB_HOST must be 127.0.0.1 or localhost (got %r)" % host)
    if not name.startswith("race_"):
        _refuse("DB_NAME must start with race_ (got %r)" % name)


def guard_marker(db):
    conn = db.connect()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS c FROM race_marker WHERE token = %s", (MARKER,))
            if not cur.fetchone()["c"]:
                _refuse("the database has no disposable-race-database marker")
    except Exception as exc:  # noqa: BLE001
        _refuse("no marker table (make the database with tests/race_db_up.sh): %s" % exc)
    finally:
        conn.close()


# ============================================================================================ registry
TESTS = []          # (id, findings, kind, order, fn)


def test(tid, findings, kind="defect", order=0):
    def deco(fn):
        TESTS.append((tid, findings, kind, order, fn))
        return fn
    return deco


# ============================================================================================ setup (filled by setup())
X = {}               # shared handles: app, db, modules, admin id, plan ...
_uniq = {"n": 0}


def uniq(tag):
    _uniq["n"] += 1
    return "%s%d" % (tag, _uniq["n"])


def one(sql, args=()):
    c = X["db"].connect()
    try:
        with c.cursor() as k:
            k.execute(sql, args)
            return k.fetchone()
    finally:
        c.close()


def allq(sql, args=()):
    c = X["db"].connect()
    try:
        with c.cursor() as k:
            k.execute(sql, args)
            return k.fetchall()
    finally:
        c.close()


def run(sql, args=()):
    c = X["db"].connect()
    try:
        with c.cursor() as k:
            k.execute(sql, args)
            i = k.lastrowid
        c.commit()
        return i
    finally:
        c.close()


def client(uid):
    c = X["app"].test_client()
    ep = one("SELECT svalue v FROM settings WHERE skey='session_epoch'")
    sv = one("SELECT session_ver v FROM panel_admins WHERE id=%s", (uid,))["v"]
    with c.session_transaction() as s:
        s["uid"] = uid
        s["csrf"] = "ci"
        s["sv"] = int(sv or 0)
        s["ep"] = (ep or {}).get("v") or ""
    return c


def together(fns, wait=60):
    out = [None] * len(fns)

    def w(i):
        try:
            out[i] = fns[i]()
        except Exception as e:  # noqa: BLE001 - what each thread got is part of the result
            out[i] = "EXC %s: %s" % (type(e).__name__, str(e)[:150])
    ts = [threading.Thread(target=w, args=(i,)) for i in range(len(fns))]
    [t.start() for t in ts]
    [t.join(wait) for t in ts]
    return out


def gate(mod, name, n=2):
    """Hold each of n requests just before mod.name until all have arrived (= all passed their own checks)."""
    b, keep = threading.Barrier(n, timeout=8), getattr(mod, name)

    def f(*a, **k):
        try:
            b.wait()
        except threading.BrokenBarrierError:
            pass
        return keep(*a, **k)
    setattr(mod, name, f)
    return lambda: setattr(mod, name, keep)


class Failures:
    def __init__(self):
        self.items = []

    def expect(self, cond, msg):
        if not cond:
            self.items.append(msg)

    def done(self):
        if self.items:
            raise AssertionError("; ".join(self.items))


def admin_id():
    return X["admin"]


def mk_collector(parent=None, tag="col"):
    """An account that posts collections. Since payment entry is administrator-only this is an administrator account (the name is kept
    because many tests were written for collectors); use mk_real_collector() for a collector role."""
    name = uniq(tag)
    return run("INSERT INTO panel_admins (username, full_name, password_hash, role, parent_id, created_by) "
               "VALUES (%s,%s,'x','admin',NULL,'admin')", (name, name))


def mk_real_collector(parent=None, tag="rcol"):
    parent = parent or admin_id()
    name = uniq(tag)
    pname = one("SELECT username u FROM panel_admins WHERE id=%s", (parent,))["u"]
    return run("INSERT INTO panel_admins (username, full_name, password_hash, role, parent_id, created_by) "
               "VALUES (%s,%s,'x','collector',%s,%s)", (name, name, parent, pname))


def give_cash(col, amount=500):
    """Cash a collector holds, entered directly (a collector can no longer post a collection; an administrator does)."""
    sid = cust("cash")
    return run("INSERT INTO collections (receipt_no, subscriber_id, username, collector_id, amount, method, status) VALUES (%s,%s,'x',%s,%s,'cash','posted')",
               (uniq("CR-T"), sid, col, amount))


def mk_reseller(balance, cost=400, profit=100, tag="rs"):
    name = uniq(tag)
    uid = run("INSERT INTO panel_admins (username, full_name, password_hash, role, parent_id, balance, created_by) "
              "VALUES (%s,%s,'x','reseller',%s,%s,'admin')", (name, name, admin_id(), balance))
    run("INSERT INTO user_plans (user_id, plan_id, price, sub_profit, subreseller_profit) VALUES (%s,%s,%s,%s,0)",
        (uid, X["plan"]["id"], cost, profit))
    return uid, name


def cust(tag="cu", expired=True, balance=0, created_by="admin"):
    name = uniq(tag)
    return run("INSERT INTO subscribers (username, full_name, phone, status, expiry_date, created_by, plan_id, balance) "
               "VALUES (%s,%s,'','active',CURDATE()+INTERVAL %s DAY,%s,%s,%s)",
               (name, name, -3 if expired else 20, created_by, X["plan"]["id"], balance))


def pay(col, sid, amount, token, **kw):
    return client(col).post("/collect/%d" % sid, data=dict({"_csrf": "ci", "form_token": token, "method": "cash",
                                                             "amount": str(amount)}, **kw)).status_code


def payments(sid):
    return allq("SELECT amount, days_added, method FROM payments WHERE subscriber_id=%s", (sid,))


def posted(sid):
    return allq("SELECT receipt_no, amount FROM collections WHERE subscriber_id=%s AND status='posted'", (sid,))


def days_left(sid):
    return one("SELECT DATEDIFF(expiry_date, CURDATE()) d FROM subscribers WHERE id=%s", (sid,))["d"]


def balance_of(table, rid):
    return float(one("SELECT balance b FROM %s WHERE id=%%s" % table, (rid,))["b"])


# ============================================================================================ TEST A: the same TrxID
SOURCES = ("collector", "manual top-up", "bKash SMS", "portal checkout", "seller top-up checkout")
_trx_n = {"n": 0}


def new_trx():
    _trx_n["n"] += 1
    return "TX%02d%07d" % (len(str(_trx_n["n"])), _trx_n["n"] + 1000000)    # 11 upper-case letters / digits: valid everywhere


def book(source, trx):
    """Try to book one bKash TrxID through one entry point. Returns True when NEW money was booked by this attempt
    (measured on a fresh customer or a fresh top-up row of its own, so an earlier booking never counts)."""
    app, core, B, S = X["app"], X["core"], X["B"], X["S"]
    if source == "collector":
        sid = cust("ta")
        pay(mk_collector(), sid, 500, uniq("tok"), method="bkash", trx_id=trx)
        return bool(payments(sid))
    if source == "manual top-up":
        before = balance_of("panel_admins", X["reseller"])
        client(admin_id()).post("/bkash-payments/add", data={"_csrf": "ci", "user_id": str(X["reseller"]), "trx_id": trx, "amount": "500"})
        return abs(balance_of("panel_admins", X["reseller"]) - before - 500) < 0.01
    if source == "bKash SMS":
        sid = cust("ta")
        with app.test_request_context("/"):
            code = core.sub_code(sid)
            S.ingest("You have received payment Tk 500.00 from 01999000111. Ref %s. Fee Tk 0.00. Balance Tk 9,000.00. TrxID %s at 22/11/2026 11:07"
                     % (code, trx), "bKash", "phone")
        return bool(payments(sid)) or float(one("SELECT balance b FROM subscribers WHERE id=%s", (sid,))["b"]) > 0
    if source == "portal checkout":
        sid = cust("ta")
        pid = run("INSERT INTO portal_payments (subscriber_id, amount, fee, days, token, payment_id) VALUES (%s,500,0,30,%s,%s)",
                  (sid, uniq("pt"), uniq("PAY")))
        with app.test_request_context("/"):
            B.settle_portal(core.q("SELECT * FROM portal_payments WHERE id=%s", (pid,), one=True), {"trxID": trx, "amount": "500.00"})
        return bool(payments(sid))
    if source == "seller top-up checkout":
        before = balance_of("panel_admins", X["reseller"])
        tid = run("INSERT INTO topups (user_id, amount, fee, token, payment_id) VALUES (%s,500,0,%s,%s)",
                  (X["reseller"], uniq("tt"), uniq("PAY")))
        with app.test_request_context("/"):
            B.settle_topup(core.q("SELECT * FROM topups WHERE id=%s", (tid,), one=True), {"trxID": trx, "amount": "500.00"})
        return balance_of("panel_admins", X["reseller"]) - before > 0.01
    raise ValueError(source)


@test("A.pairs", "A1, A1b, A2, A3 (plan test A)")
def t_a_pairs():
    """Every entry point against every other, in both orders: the second booking of one TrxID is always refused."""
    f, setup_bad = Failures(), []
    for first in SOURCES:
        for second in SOURCES:
            if first == second:
                continue
            trx = new_trx()
            a = book(first, trx)
            b = book(second, trx)
            if not a:
                setup_bad.append(first)
            f.expect(not (a and b), "%s then %s: the same TrxID was booked twice" % (first, second))
    # the entry points also have to work on their own, or the matrix above proves nothing
    f.expect(not setup_bad, "setup: these entry points did not book a fresh TrxID: %s" % sorted(set(setup_bad)))
    f.done()


@test("A.same_source", "A1 (plan test A, same entry point twice)", kind="control")
def t_a_same_source():
    """The same entry point twice with one TrxID is already refused (each table has its own UNIQUE key)."""
    f = Failures()
    for source in ("collector", "manual top-up", "bKash SMS"):
        trx = new_trx()
        book(source, trx)
        f.expect(not book(source, trx), "%s: the same TrxID was booked twice by the same entry point" % source)
    f.done()


@test("A2", "A2 (plan test A, collector and SMS at the same moment)")
def t_a2():
    S, C, core, app = X["S"], X["C"], X["core"], X["app"]
    sid, trx = cust("a2"), new_trx()
    passed, sms_at = threading.Event(), threading.Event()
    kp, ks = C.post, S.settle

    def post(*a):
        passed.set()
        sms_at.wait(10)
        return kp(*a)

    def settle(*a):
        sms_at.set()
        return ks(*a)
    C.post, S.settle = post, settle

    def sms():
        passed.wait(10)
        with app.test_request_context("/"):
            return S.ingest("You have received payment Tk 500.00 from 01999000111. Ref %s. Fee Tk 0.00. Balance Tk 9,000.00. TrxID %s at 22/11/2026 11:07"
                            % (core.sub_code(sid), trx), "bKash", "phone")
    try:
        together([lambda: pay(mk_collector(), sid, 500, uniq("tok"), method="bkash", trx_id=trx), sms])
    finally:
        C.post, S.settle = kp, ks
    f = Failures()
    f.expect(len(payments(sid)) == 1, "one real payment gave %d payment rows" % len(payments(sid)))
    f.expect(days_left(sid) == 30, "expiry is today + %d days (should be + 30)" % days_left(sid))
    f.done()


@test("A3", "A3 (plan: failure test, a database error during the TrxID check)")
def t_a3():
    R, app = X["R"], X["app"]
    keep = R.q

    def bad(sql, *a, **k):
        if "collections" in sql:
            raise RuntimeError("lost connection / lock timeout")
        return keep(sql, *a, **k)
    with app.test_request_context("/"):
        R.q = bad
        try:
            try:
                got = R.trx_used(new_trx(), skip=("topups",))
            except Exception:  # noqa: BLE001 - an error that is passed on is the right answer
                got = "raised"
        finally:
            R.q = keep
    assert got != "", "the TrxID check answered 'free' although the database could not be asked"


@test("A4", "A4 (plan 8.5: only booked states block a TrxID)")
def t_a4():
    trx, sid = new_trx(), cust("a4")
    run("INSERT INTO sms_payments (trx_id, amount, status, sms_text) VALUES (%s,500,'ignored','')", (trx,))
    pay(mk_collector(), sid, 500, uniq("tok"), method="bkash", trx_id=trx)
    assert one("SELECT 1 x FROM collections WHERE trx_id=%s AND status='posted'", (trx,)), \
        "a TrxID that sits only in an ignored SMS (no money was ever booked) was refused to the collector"


@test("A.no_trxid", "E16 (a bKash answer with no TrxID)")
def t_no_trxid():
    app, core, B = X["app"], X["core"], X["B"]
    sid = cust("e16")
    pid = run("INSERT INTO portal_payments (subscriber_id, amount, fee, days, token, payment_id) VALUES (%s,500,0,30,%s,%s)",
              (sid, uniq("pt"), uniq("PAY")))
    with app.test_request_context("/"):
        try:
            B.settle_portal(core.q("SELECT * FROM portal_payments WHERE id=%s", (pid,), one=True), {"trxID": "", "amount": "500.00"})
        except Exception:  # noqa: BLE001
            pass
    r = one("SELECT status, trx_id FROM portal_payments WHERE id=%s", (pid,))
    assert not (r["status"] == "completed" and not r["trx_id"]), "a payment with no TrxID was booked as completed"


# ============================================================================================ TEST B: concurrent collection
def _race_collect(n, tag, make_cust, amount):
    C = X["C"]
    sid = make_cust()
    cols = [mk_collector() for _ in range(n)]
    undo = gate(C, "post", n)
    try:
        together([lambda c=c, i=i: pay(c, sid, amount, uniq(tag + "t") + str(i)) for i, c in enumerate(cols)])
    finally:
        undo()
    return sid


@test("B1", "B1 (plan test B1: two and three collectors, one package)")
def t_b1():
    f = Failures()
    for n in (2, 3):
        sid = _race_collect(n, "b1", lambda: cust("b1"), 500)
        f.expect(len(posted(sid)) == 1, "%d collectors: %d receipts for one package (should be 1)" % (n, len(posted(sid))))
        f.expect(len([p for p in payments(sid) if p["days_added"] > 0]) == 1, "%d collectors: more than one renewal" % n)
        f.expect(days_left(sid) == 30, "%d collectors: expiry today + %d (should be + 30)" % (n, days_left(sid)))
    f.done()


@test("B1c", "B1c (the same form twice is already refused)", kind="control")
def t_b1c():
    C = X["C"]
    sid, col = cust("b1c"), mk_collector()
    undo = gate(C, "post")
    try:
        together([lambda: pay(col, sid, 500, "same-token-b1c"), lambda: pay(col, sid, 500, "same-token-b1c")])
    finally:
        undo()
    assert len(posted(sid)) == 1 and days_left(sid) == 30, "the same form twice made %d receipts" % len(posted(sid))


@test("B2", "B2 (plan test B2: two and three collectors, one charge)")
def t_b2():
    f = Failures()
    for n in (2, 3):
        def make():
            sid = cust("b2", expired=False)
            run("INSERT INTO sub_charges (subscriber_id, name, amount) VALUES (%s,'Router',300)", (sid,))
            return sid
        sid = _race_collect(n, "b2", make, 300)
        f.expect(len(posted(sid)) == 1, "%d collectors: %d receipts for one charge (should be 1)" % (n, len(posted(sid))))
        f.expect(len(payments(sid)) == 1, "%d collectors: %d payments for one charge" % (n, len(payments(sid))))
    f.done()


@test("B3", "B3 (plan test C3: the daily limit under concurrency)")
def t_b3():
    C = X["C"]
    run("INSERT INTO settings (skey, svalue) VALUES ('col_max_day','600') ON DUPLICATE KEY UPDATE svalue='600'")
    try:
        col = mk_collector()
        s1, s2 = cust("b3", False), cust("b3", False)
        for z in (s1, s2):
            run("INSERT INTO sub_charges (subscriber_id, name, amount) VALUES (%s,'F',500)", (z,))
        undo = gate(C, "post")
        try:
            together([lambda: pay(col, s1, 500, uniq("b3t")), lambda: pay(col, s2, 500, uniq("b3t"))])
        finally:
            undo()
        taken = float(one("SELECT COALESCE(SUM(amount),0) t FROM collections WHERE collector_id=%s AND status='posted'", (col,))["t"])
    finally:
        run("DELETE FROM settings WHERE skey='col_max_day'")
    assert taken <= 600.001, "limit 600 per day, but %.2f was taken" % taken


@test("C.chain", "plan test C1 (different customers of one reseller, enough balance: both succeed)", kind="control")
def t_c_chain():
    C = X["C"]
    rid, rname = mk_reseller(1000)
    a, b = cust("c1", created_by=rname), cust("c1", created_by=rname)
    c1, c2 = mk_collector(rid), mk_collector(rid)
    undo = gate(C, "post")
    try:
        res = together([lambda: pay(c1, a, 500, uniq("c1t")), lambda: pay(c2, b, 500, uniq("c1t"))])
    finally:
        undo()
    f = Failures()
    f.expect(not any(isinstance(r, str) and "1213" in r for r in res), "a deadlock reached the user: %s" % res)
    f.expect(len(posted(a)) == 1 and len(posted(b)) == 1, "both collections should be posted (got %d and %d)" % (len(posted(a)), len(posted(b))))
    f.expect(abs(balance_of("panel_admins", rid) - 200) < 0.01, "reseller balance should be 200 after two packages at 400, is %.2f" % balance_of("panel_admins", rid))
    f.done()


@test("C.low_balance", "plan test C2 (reseller balance too low for the second package)", kind="control")
def t_c_low():
    C = X["C"]
    rid, rname = mk_reseller(500)
    a, b = cust("c2", created_by=rname), cust("c2", created_by=rname)
    c1, c2 = mk_collector(rid), mk_collector(rid)
    undo = gate(C, "post")
    try:
        together([lambda: pay(c1, a, 500, uniq("c2t")), lambda: pay(c2, b, 500, uniq("c2t"))])
    finally:
        undo()
    bal, done = balance_of("panel_admins", rid), len(posted(a)) + len(posted(b))
    assert done == 1 and abs(bal - 100) < 0.01 and bal >= 0, "expected one booking and a balance of 100, got %d booking(s) and %.2f" % (done, bal)


# ============================================================================================ TEST D / F: renewal and locks
@test("D2", "plan test D2 (collection against a renewal by hand)")
def t_d2():
    S, C = X["S"], X["C"]
    import mod_subs
    sid, col = cust("d2"), mk_collector()
    seen = one("SELECT expiry_date e FROM subscribers WHERE id=%s", (sid,))["e"].isoformat()      # what the open Renew form showed
    b, keep = threading.Barrier(2, timeout=8), mod_subs.do_renew

    def slow(*a, **k):
        try:
            b.wait()
        except threading.BrokenBarrierError:
            pass
        return keep(*a, **k)
    mod_subs.do_renew = slow
    try:
        together([lambda: pay(col, sid, 500, uniq("d2t")),
                  lambda: client(admin_id()).post("/subscribers/%d/renew" % sid, data={"_csrf": "ci", "days": "30", "amount": "500", "method": "cash", "seen_expiry": seen}).status_code])
    finally:
        mod_subs.do_renew = keep
    f = Failures()
    f.expect(len([p for p in payments(sid) if p["days_added"] > 0]) == 1, "%d renewals of one expired package" % len([p for p in payments(sid) if p["days_added"] > 0]))
    f.expect(days_left(sid) == 30, "expiry today + %d (should be + 30, not + 60)" % days_left(sid))
    f.done()


@test("F1", "B6 / plan test F1 (opposite lock order: a deadlock must not reach the user)")
def t_f1():
    import mod_subs as M
    rid, rname = mk_reseller(1000)
    sid = cust("f1", created_by=rname)
    due = one("SELECT " + X["db"].OWED_SQL + " o FROM subscribers s WHERE s.id=%s", (sid,))["o"]
    b, keep = threading.Barrier(2, timeout=8), M.charge_me

    def slow(*a, **kw):
        r = keep(*a, **kw)
        try:
            b.wait()
        except threading.BrokenBarrierError:
            pass
        return r
    M.charge_me = slow

    def other_side():   # what auto renew / void do: the customer first, then the seller
        c = X["db"].connect()
        cur = c.cursor()
        try:
            cur.execute("SELECT * FROM subscribers WHERE id=%s FOR UPDATE", (sid,))
            try:
                b.wait()
            except threading.BrokenBarrierError:
                pass
            cur.execute("UPDATE panel_admins SET balance=balance+1 WHERE id=%s", (rid,))
            c.rollback()
            return "ok"
        except Exception as e:  # noqa: BLE001
            c.rollback()
            return "EXC %s" % e
        finally:
            c.close()
    col = mk_collector(rid)
    try:
        res = together([lambda: pay(col, sid, due, uniq("f1t")), other_side])
    finally:
        M.charge_me = keep
    assert not any(isinstance(r, str) and ("1213" in r or "Deadlock" in r) for r in res), "a deadlock was raised to a request: %s" % res


@test("F5", "E6 / plan test F5 (a deadlock inside a step that swallows errors must not leave half a booking)")
def t_f5():
    import appnotify
    import pymysql
    sid, col = cust("f5"), mk_collector()
    keep, hit = appnotify.add, {"n": 0}

    class DeadlockOnInsert:
        """A cursor that does what MariaDB does on error 1213: the WHOLE transaction is rolled back, then the error is raised."""
        def __init__(self, real):
            self._real = real

        def execute(self, sql, *a, **k):
            if "INSERT" in sql.upper():
                self._real.connection.rollback()
                raise pymysql.err.OperationalError(1213, "Deadlock found when trying to get lock; try restarting transaction")
            return self._real.execute(sql, *a, **k)

        def __getattr__(self, name):
            return getattr(self._real, name)

    def add_deadlocked(cur, *a, **k):
        if hit["n"] == 0:                  # only the first call: the retry (if any) then runs normally
            hit["n"] += 1
            return keep(DeadlockOnInsert(cur), *a, **k)
        return keep(cur, *a, **k)
    appnotify.add = add_deadlocked
    try:
        r = client(col).post("/collect/%d" % sid, data={"_csrf": "ci", "form_token": uniq("f5t"), "method": "cash", "amount": "500"})
    finally:
        appnotify.add = keep
    told_ok = r.status_code == 302 and "receipt" in (r.headers.get("Location") or "")
    has_receipt, has_pay, renewed = len(posted(sid)) == 1, len(payments(sid)) == 1, days_left(sid) >= 29
    f = Failures()
    f.expect(hit["n"] == 1, "setup: the injected deadlock did not happen")
    f.expect(has_receipt == has_pay == renewed, "half a booking: receipt=%s payment=%s renewed=%s" % (has_receipt, has_pay, renewed))
    f.expect(not told_ok or (has_receipt and has_pay and renewed),
             "the collector was shown a receipt (success) although receipt=%s payment=%s renewed=%s were saved" % (has_receipt, has_pay, renewed))
    f.done()


# ============================================================================================ TEST E: cash, correction, stale write
@test("E1.deposit", "E1 (cash handed over twice)")
def t_e1():
    C = X["C"]
    col = mk_real_collector()
    give_cash(col, 500)
    undo = gate(C, "_need_collector")
    try:
        together([lambda: client(col).post("/collect/deposit", data={"_csrf": "ci", "amount": "500"}).status_code] * 2)
    finally:
        undo()
    handed = float(one("SELECT COALESCE(SUM(amount),0) t FROM collection_deposits WHERE collector_id=%s", (col,))["t"])
    assert handed <= 500.001, "the collector holds 500 but %.2f was handed over" % handed


@test("E2.correction", "E2 (the same recharge corrected twice at once)")
def t_e2():
    AC = X["AC"]
    rid, _n = mk_reseller(0)
    lid = run("INSERT INTO user_ledger (user_id, amount, balance_after, method, note, created_by) VALUES (%s,1000,0,'cash','','admin')", (rid,))
    run("UPDATE panel_admins SET balance=5000 WHERE id=%s", (rid,))
    undo = gate(AC, "_company_only")
    try:
        together([lambda: client(admin_id()).post("/cashflow/topup/%d/correct" % lid, data={"_csrf": "ci", "amount": "400", "reason": "typed wrong"}).status_code] * 2)
    finally:
        undo()
    bal = balance_of("panel_admins", rid)
    lines = len(allq("SELECT 1 FROM user_ledger WHERE ref_id=%s AND method='correction'", (lid,)))
    assert abs(bal - 4400) < 0.01 and lines == 1, "1,000 corrected to 400 twice at once: balance %.2f (should be 4400), %d correction lines (should be 1)" % (bal, lines)


@test("E4.stale_balance", "E4 (renew from balance writes back a balance read earlier)")
def t_e4():
    import mod_subs
    sid = cust("e4", expired=True, balance=500)
    read_done, add_done = threading.Event(), threading.Event()
    keep = mod_subs.charge_me

    def slow(*a, **k):
        r = keep(*a, **k)
        read_done.set()
        add_done.wait(8)
        return r
    mod_subs.charge_me = slow

    def add_balance():
        read_done.wait(8)
        code = client(admin_id()).post("/subscribers/%d/balance" % sid, data={"_csrf": "ci", "amount": "300", "method": "cash"}).status_code
        add_done.set()
        return code
    try:
        together([lambda: client(admin_id()).post("/subscribers/%d/renew" % sid, data={"_csrf": "ci", "days": "30", "amount": "500", "method": "cash", "from_balance": "1"}).status_code,
                  add_balance])
    finally:
        mod_subs.charge_me = keep
    bal = float(one("SELECT balance b FROM subscribers WHERE id=%s", (sid,))["b"])
    assert abs(bal - 300) < 0.01, "500 balance - 500 renewal + 300 added should leave 300, left %.2f" % bal


@test("E13.double_submit", "E13 (plan test I2: the same form sent again after it was saved)")
def t_e13():
    """Opens each money form like a browser, posts exactly what it shows twice, and counts the bookings."""
    class FormParser(HTMLParser):
        def __init__(self, action_part):
            super().__init__()
            self.want, self.inform, self.fields, self.action = action_part, False, {}, None
            self.select = None

        def handle_starttag(self, tag, attrs):
            a = dict(attrs)
            if tag == "form" and self.want in (a.get("action") or "") and self.action is None:
                self.inform, self.action = True, a.get("action")
            elif self.inform and tag == "input" and a.get("name"):
                if a.get("type") in ("checkbox", "radio") and "checked" not in a:
                    return
                self.fields[a["name"]] = a.get("value", "")
            elif self.inform and tag == "select" and a.get("name"):
                self.select = a["name"]
                self.fields.setdefault(self.select, "")
            elif self.inform and tag == "option" and self.select and (not self.fields.get(self.select) or "selected" in a):
                self.fields[self.select] = a.get("value", "")
            elif self.inform and tag == "textarea" and a.get("name"):
                self.fields.setdefault(a["name"], "")

        def handle_endtag(self, tag):
            if tag == "form" and self.inform:
                self.inform = False
            if tag == "select":
                self.select = None

    def sent_twice(page, action_part, overrides):
        c = client(admin_id())
        html = c.get(page).get_data(as_text=True)
        p = FormParser(action_part)
        p.feed(html)
        if p.action is None:
            raise NotRun("the form with action %r was not found on %s" % (action_part, page))
        data = dict(p.fields, **overrides)
        data["_csrf"] = "ci"
        c.post(p.action, data=data)
        c.post(p.action, data=data)

    f = Failures()
    sid = cust("e13a")
    sent_twice("/subscribers/%d" % sid, "/subscribers/%d/renew" % sid, {"days": "30", "amount": "500", "method": "cash"})
    f.expect(len([p for p in payments(sid) if p["days_added"] > 0]) <= 1, "Renew sent twice made %d renewals" % len([p for p in payments(sid) if p["days_added"] > 0]))
    sid2 = cust("e13b")
    sent_twice("/subscribers/%d" % sid2, "/subscribers/%d/balance" % sid2, {"amount": "100", "method": "cash"})
    bal = float(one("SELECT balance b FROM subscribers WHERE id=%s", (sid2,))["b"])
    f.expect(bal <= 100.001, "Add Balance 100 sent twice left %.2f in the balance" % bal)
    sid3 = cust("e13c")
    uname = one("SELECT username u FROM subscribers WHERE id=%s", (sid3,))["u"]
    sent_twice("/payments", "/payments/add", {"username": uname, "amount": "100", "method": "cash"})
    n = len(allq("SELECT 1 FROM payments WHERE subscriber_id=%s AND days_added=0", (sid3,)))
    f.expect(n <= 1, "Payments > Add sent twice made %d payments" % n)
    f.done()


@test("E15.delete_with_balance", "E15 (a person with a balance can be deleted)")
def t_e15():
    rid, _n = mk_reseller(250)
    client(admin_id()).post("/admins/%d/delete" % rid, data={"_csrf": "ci"})
    assert one("SELECT 1 x FROM panel_admins WHERE id=%s", (rid,)), "the user was deleted although their balance was 250.00"


@test("E5.pos_code", "E5 (one POS approval code used twice)")
def t_e5():
    col = mk_collector()
    s1, s2 = cust("e5"), cust("e5")
    data = {"method": "pos", "approval": "ABC123", "last4": "4242"}
    pay(col, s1, 500, uniq("e5t"), **data)
    pay(col, s2, 500, uniq("e5t"), **data)
    n = len(allq("SELECT 1 FROM collections WHERE pos_ref LIKE 'ABC123%%' AND status='posted'"))
    assert n <= 1, "the same POS slip approval code booked %d collections" % n


# ============================================================================================ TEST C/J: delete and void
@test("C1.delete_payment", "C1 (a deleted payment leaves the renewal, the receipt and the cash behind)")
def t_c1():
    sid, col = cust("c1d"), mk_collector()
    pay(col, sid, 500, uniq("c1t"))
    p = one("SELECT id FROM payments WHERE subscriber_id=%s", (sid,))
    client(admin_id()).post("/payments/%d/delete" % p["id"], data={"_csrf": "ci"})
    still_there = bool(one("SELECT 1 x FROM payments WHERE id=%s", (p["id"],)))
    f = Failures()
    if not still_there:       # if it may be deleted at all, everything it did must be undone
        f.expect(days_left(sid) < 0, "payment gone but the customer still has %d days" % days_left(sid))
        f.expect(not posted(sid), "payment gone but the collection receipt is still 'posted'")
    f.done()


@test("C2.delete_reseller_renewal", "C2 (deleting a reseller customer's renewal keeps the reseller cost and the upline profit)")
def t_c2():
    rid, rname = mk_reseller(5000)
    sid = cust("c2d", created_by=rname)
    before = balance_of("panel_admins", rid)
    client(admin_id()).post("/subscribers/%d/renew" % sid, data={"_csrf": "ci", "days": "30", "amount": "500", "method": "cash"})
    p = one("SELECT id FROM payments WHERE subscriber_id=%s", (sid,))
    client(admin_id()).post("/payments/%d/delete" % p["id"], data={"_csrf": "ci"})
    gone = not one("SELECT 1 x FROM payments WHERE id=%s", (p["id"],))
    f = Failures()
    if gone:
        f.expect(abs(balance_of("panel_admins", rid) - before) < 0.01, "payment gone but the reseller cost was not refunded (balance %.2f, was %.2f)" % (balance_of("panel_admins", rid), before))
        f.expect(not allq("SELECT 1 FROM payment_credits WHERE payment_id=%s", (p["id"],)), "payment gone but its profit rows are left behind")
    f.done()


@test("C3.mass_unpaid", "C3 (mass 'unpaid' on a collected charge)")
def t_c3():
    sid, col = cust("c3", expired=False), mk_collector()
    cid = run("INSERT INTO sub_charges (subscriber_id, name, amount) VALUES (%s,'Cable',200)", (sid,))
    pay(col, sid, 200, uniq("c3t"))
    client(admin_id()).post("/subscribers/charges/bulk", data={"_csrf": "ci", "action": "unpaid", "ids": str(cid)})
    paid = one("SELECT paid FROM sub_charges WHERE id=%s", (cid,))["paid"]
    assert paid == 1 or not payments(sid), "charge is unpaid again while its payment and receipt (%d, %d) remain" % (len(payments(sid)), len(posted(sid)))


@test("C4.mass_paid_race", "C4 (mass 'paid' twice at once)")
def t_c4():
    X_ = X["X"]
    sid = cust("c4", expired=False)
    cid = run("INSERT INTO sub_charges (subscriber_id, name, amount) VALUES (%s,'Fee',100)", (sid,))
    keep, b = X_.q, threading.Barrier(2, timeout=6)

    def qq(sql, *a, **k):
        r = keep(sql, *a, **k)
        if sql.startswith("SELECT c.*, s.username, s.created_by FROM sub_charges"):
            try:
                b.wait()
            except threading.BrokenBarrierError:
                pass
        return r
    X_.q = qq
    try:
        together([lambda: client(admin_id()).post("/subscribers/charges/bulk", data={"_csrf": "ci", "action": "paid", "ids": str(cid)}).status_code] * 2)
    finally:
        X_.q = keep
    assert len(payments(sid)) == 1, "one charge of 100 gave %d payments" % len(payments(sid))


@test("C5.void_same_name", "C5 (voiding a receipt matches charges by name)")
def t_c5():
    sid = cust("c5", expired=False)
    ids = [run("INSERT INTO sub_charges (subscriber_id, name, amount) VALUES (%s,'Extra',%s)", (sid, a)) for a in (100, 250)]
    pay(mk_collector(), sid, 100, uniq("c5t"))
    run("UPDATE sub_charges SET paid_at=NOW()-INTERVAL 1 HOUR WHERE id=%s", (ids[0],))
    pay(mk_collector(), sid, 250, uniq("c5t"))
    first = one("SELECT id FROM collections WHERE subscriber_id=%s ORDER BY id LIMIT 1", (sid,))["id"]
    client(admin_id()).post("/collections/%d/void" % first, data={"_csrf": "ci", "reason": "wrong one"})
    st = {r["amount"]: r["paid"] for r in allq("SELECT amount, paid FROM sub_charges WHERE subscriber_id=%s", (sid,))}
    vals = {float(k): v for k, v in st.items()}
    assert vals.get(100.0) == 0 and vals.get(250.0) == 1, "voided the 100 receipt: the 100 charge paid=%s and the 250 charge paid=%s (should be 0 and 1)" % (vals.get(100.0), vals.get(250.0))


@test("U04.delete_paid_charge", "U-04 (a paid charge can be deleted)")
def t_u04():
    sid = cust("u04", expired=False)
    cid = run("INSERT INTO sub_charges (subscriber_id, name, amount) VALUES (%s,'Cable',200)", (sid,))
    pay(mk_collector(), sid, 200, uniq("u04t"))
    client(admin_id()).post("/subscribers/charges/%d/delete" % cid, data={"_csrf": "ci"})
    assert one("SELECT 1 x FROM sub_charges WHERE id=%s", (cid,)), "a charge that was paid (and has a payment and a receipt) was deleted"


# ============================================================================================ TEST H: backup, restore
@test("E7.failed_dump", "E7 (a failed database dump must stop the update)")
def t_e7():
    src = open(os.path.join(ROOT, "update.sh"), encoding="utf-8").read()
    a = src.index("IGNORE=(); NODATA=()")
    b = src.index('mv "$FILE.part" "$FILE"', a) + len('mv "$FILE.part" "$FILE"')
    tmp = tempfile.mkdtemp(prefix="e7.")
    with open(os.path.join(tmp, "fake-dump"), "w", newline="\n") as fh:
        fh.write("#!/usr/bin/env bash\necho '-- dump started'\nexit 1\n")          # a dump that starts and then fails
    with open(os.path.join(tmp, "run.sh"), "w", newline="\n") as fh:
        fh.write('set -euo pipefail\ndie() { echo "DIE: $*" >&2; exit 7; }\nchmod +x ./fake-dump\n'
                 'DB_NAME=race_e7 HISTORY_TABLES="" DUMP=./fake-dump FILE=./out.sql.gz NEW_DIR=./new-code-dir\nmkdir -p "$NEW_DIR"\n' + src[a:b] + "\necho RESULT-BACKUP-KEPT\n")
    try:
        r = subprocess.run(["bash", "run.sh"], cwd=tmp, capture_output=True, text=True, timeout=60)
    except FileNotFoundError:
        raise NotRun("bash is not available")
    if r.returncode in (126, 127) or "syntax error" in r.stderr:
        raise NotRun("the shell could not run the extracted block: %s" % r.stderr.strip()[:200])
    assert r.returncode == 7 and "DIE:" in r.stderr and "RESULT-BACKUP-KEPT" not in r.stdout, \
        "update.sh went on with a backup made from a dump that FAILED (exit %d, backup file kept: %s)" % (
            r.returncode, os.path.exists(os.path.join(tmp, "out.sql.gz")))


def _restore_hold(on):
    import backuplib
    if on:
        backuplib.write_status(state="running", kind="restore", started=int(time.time()), msg="test: a restore is running")
    else:
        backuplib.write_status(state="ok", kind="restore", msg="test: finished", finished=int(time.time()))


@test("E19.payments_during_restore", "E19 / plan tests H18, H19 (no money is booked while a restore runs)")
def t_e19():
    sid, col = cust("e19"), mk_collector()
    _restore_hold(True)
    try:
        pay(col, sid, 500, uniq("e19t"))
        client(admin_id()).post("/subscribers/%d/renew" % cust("e19b"), data={"_csrf": "ci", "days": "30", "amount": "500", "method": "cash"})
    finally:
        _restore_hold(False)
    assert not posted(sid), "a collection was booked while a restore was marked as running"


def _cmd(env):
    v = os.environ.get(env)
    if not v:
        raise NotRun("%s is not set (the command that dumps / loads THIS disposable database)" % env)
    return shlex.split(v)


# ---- end-to-end restore helpers: the panel's own job_restore() runs; only the external database tools are replaced
def _raw_dump_gz(label):
    """A real dump of THIS disposable database (RACE_DUMP_CMD), gzipped into the panel's backup folder. Returns the file name."""
    import gzip
    import backuplib as bl
    bl.ensure_dir()
    r = subprocess.run(_cmd("RACE_DUMP_CMD"), stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=300)
    if r.returncode != 0:
        raise NotRun("the dump command failed: %s" % r.stderr.decode("utf-8", "replace")[:200])
    name = "%s-race-%s.sql.gz" % (label, time.strftime("%Y%m%d-%H%M%S") + uniq("x"))
    with gzip.open(os.path.join(bl.DIR, name), "wb") as fh:
        fh.write(r.stdout)
    return name


def _raw_load_gz(path):
    import gzip
    load = _cmd("RACE_LOAD_CMD")
    with gzip.open(path, "rb") as fh:
        r = subprocess.run(load, input=fh.read(), stderr=subprocess.PIPE, timeout=300)
    if r.returncode != 0:
        raise NotRun("the load command failed: %s" % r.stderr.decode("utf-8", "replace")[:200])


def _job_restore(backup_name, during=None):
    """Run backuplib.job_restore(backup_name) for real. The two outside tools (mariadb-dump, mariadb) are replaced by the disposable
    database's own commands, and the schema script is skipped (it needs the same client tool). `during()` runs in the middle of the
    load, which is the moment the old code let payments through. Returns the final status dict."""
    import backuplib as bl
    keep = (bl.make_backup, bl.load_dump, bl.apply_schema)
    safety = {}

    def make_backup(label=""):
        safety["name"] = _raw_dump_gz(label or "pre-restore")
        return safety["name"]

    def load_dump(path):
        if during:
            during()
        _raw_load_gz(path)
    bl.make_backup, bl.load_dump, bl.apply_schema = make_backup, load_dump, lambda: ""
    try:
        bl.job_restore(backup_name)
    finally:
        bl.make_backup, bl.load_dump, bl.apply_schema = keep
    return bl.read_status()


@test("E21.numbers_after_restore", "E21 / plan test H3 (receipt and ledger numbers after loading an older backup)", order=100)
def t_e21():
    col = mk_collector()
    pay(col, cust("e21"), 500, uniq("e21t"))
    old = _raw_dump_gz("manual")
    for _ in range(2):                                # receipts given out AFTER the backup was taken
        pay(col, cust("e21"), 500, uniq("e21t"))
    used_after = [int(r["id"]) for r in allq("SELECT id FROM collections")]
    st = _job_restore(old)
    assert st.get("state") in ("ok", "error"), "the restore did not finish: %s" % st
    sid = cust("e21")
    pay(col, sid, 500, uniq("e21t"))
    new = one("SELECT id FROM collections WHERE subscriber_id=%s", (sid,))
    assert new and int(new["id"]) > max(used_after), \
        "after the restore the next receipt number (CR-%06d) is not higher than the highest one given out before it (CR-%06d)" % (int(new["id"]) if new else 0, max(used_after))


@test("S2.hold_during_restore", "E19 (end to end: nothing is booked while job_restore() loads the database)", order=101)
def t_s2_hold():
    old = _raw_dump_gz("manual")
    seen = {}

    def during():
        col, sid = mk_collector(), cust("s2h")
        seen["sid"] = sid
        seen["collect"] = pay(col, sid, 500, uniq("s2t"))
        seen["collect_booked"] = bool(posted(sid))          # looked at NOW: the load that follows would erase it
        sid2 = cust("s2h")
        seen["sid2"] = sid2
        seen["renew"] = client(admin_id()).post("/subscribers/%d/renew" % sid2, data={"_csrf": "ci", "days": "30", "amount": "500", "method": "cash"}).status_code
        seen["renew_booked"] = bool(payments(sid2))
        seen["sms"] = X["app"].test_client().post("/sms-in/not-a-real-token", data={"text": "x"}).status_code
    st = _job_restore(old, during)
    print("         restore status: %r; during-load results: %r" % ({k: st.get(k) for k in ("state", "msg")}, seen))
    assert "sid" in seen, "the load hook never ran; restore status: %r" % (st,)
    f = Failures()
    f.expect(not seen.get("collect_booked"), "a collection was booked while the restore was loading (HTTP %s)" % seen.get("collect"))
    f.expect(not seen.get("renew_booked"), "a Renew was booked while the restore was loading (HTTP %s)" % seen.get("renew"))
    f.done()
    # and the hold is gone afterwards: a collection works again
    sid3, col = cust("s2h"), mk_collector()
    pay(col, sid3, 500, uniq("s2t"))
    assert posted(sid3), "payments stayed closed after the restore finished"


@test("S2.checksum", "E23 (a backup file has a checksum and a changed byte is refused)")
def t_s2_checksum():
    import backuplib as bl
    name = _raw_dump_gz("manual")
    path = os.path.join(bl.DIR, name)
    bl.write_checksum(path)
    bl.verify_checksum(path)                           # untouched: no error
    data = bytearray(open(path, "rb").read())
    data[len(data) // 2] ^= 0xFF
    open(path, "wb").write(bytes(data))
    try:
        bl.verify_checksum(path)
    except bl.BackupError:
        return
    raise AssertionError("a backup with one changed byte passed the checksum")


@test("S2.evidence_kept", "E20 (safety copies made before a restore are kept 5 years, not only the newest 3)")
def t_s2_prune():
    import backuplib as bl
    bl.ensure_dir()
    names = []
    for i in range(5):
        n = "pre-restore-race-prune%s-%d.sql.gz" % (uniq("p"), i)
        open(os.path.join(bl.DIR, n), "wb").write(b"x")
        names.append(n)
    old = "pre-restore-race-prune%s-old.sql.gz" % uniq("p")
    open(os.path.join(bl.DIR, old), "wb").write(b"x")
    six_years = time.time() - 6 * 365 * 86400
    os.utime(os.path.join(bl.DIR, old), (six_years, six_years))
    bl.prune_local(7)
    gone = [n for n in names if not os.path.exists(os.path.join(bl.DIR, n))]
    assert not gone, "%d recent pre-restore safety copies were deleted by the automatic clean-up" % len(gone)
    assert not os.path.exists(os.path.join(bl.DIR, old)), "a safety copy older than 5 years was kept for ever"


@test("S2.queues_after_restore", "E24 (waiting SMS and disconnects that come back with a backup are not sent again)")
def t_s2_queues():
    oid = run("INSERT INTO outbox (channel, to_addr, body, status) VALUES ('sms', '01711111111', 'came back with the backup', 'pending')")
    run("INSERT INTO coa_queue (username, reason) VALUES ('old-waiting-user', 'x')")
    import backuplib as bl
    bl.after_restore()                                 # the last step job_restore() runs on the freshly loaded database
    r = one("SELECT status FROM outbox WHERE id=%s", (oid,))
    assert r and r["status"] != "pending", "a message that was waiting in the backup is still pending and would be sent again"
    assert not one("SELECT 1 x FROM coa_queue WHERE username='old-waiting-user'"), "a queued disconnect from the backup is still waiting"


@test("S2.newer_tables_reported", "E12 (tables newer than the backup are kept and named in the restore result)", order=103)
def t_s2_newer():
    old = _raw_dump_gz("manual")
    run("CREATE TABLE race_newer_than_backup (id INT PRIMARY KEY) ENGINE=InnoDB")
    st = _job_restore(old)
    assert "race_newer_than_backup" in (st.get("msg") or ""), "the restore result does not say that a table newer than the backup was kept: %r" % (st.get("msg") or "")[:200]


@test("S2.fwsync_waits", "E26 (the firewall sync does not delete router rules while a restore runs)")
def t_s2_fwsync():
    import importlib.machinery
    import importlib.util
    path = os.path.join(ROOT, "deploy", "isp-panel-fwsync")
    status = os.path.join(tempfile.mkdtemp(prefix="fw."), "status.json")
    open(status, "w").write('{"state": "running", "kind": "restore", "started": %d}' % int(time.time()))
    os.environ["ISP_PANEL_BACKUP_STATUS"] = status
    try:
        loader = importlib.machinery.SourceFileLoader("fwsync_under_test", path)
        spec = importlib.util.spec_from_loader("fwsync_under_test", loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        calls = []
        mod.ufw = lambda *a: calls.append(a) or type("R", (), {"stdout": "Status: active", "stderr": ""})()
        mod.wanted = lambda: set()                     # the restored table has no routers: every rule would be deleted
        mod.current = lambda: {"203.0.113.9"}
        mod.main()
    finally:
        os.environ.pop("ISP_PANEL_BACKUP_STATUS", None)
    deleted = [c for c in calls if c and c[0] == "delete"]
    assert not deleted, "the firewall sync deleted router rules while a restore was running: %s" % deleted


# ============================================================================================ S3 completion: E8, E11, B3d, U-07..U-09
@test("E8.mass_renew_one_by_one", "E8 (list Mass Renew: one customer per transaction; a deadlock skips only that customer)")
def t_e8():
    import mod_subs
    import pymysql
    rid, rname = mk_reseller(5000)
    sids = [cust("e8", created_by=rname) for _ in range(4)]
    keep, calls = mod_subs.do_renew, {"n": 0}

    def flaky(*a, **k):
        calls["n"] += 1
        if calls["n"] == 3:                                   # the third customer meets a deadlock
            raise pymysql.err.OperationalError(1213, "Deadlock found when trying to get lock; try restarting transaction")
        return keep(*a, **k)
    mod_subs.do_renew = flaky
    try:
        r = client(admin_id()).post("/subscribers/bulk", data={"_csrf": "ci", "action": "renew", "ids": [str(i) for i in sids]})
    finally:
        mod_subs.do_renew = keep
    renewed = [i for i in sids if days_left(i) >= 29]
    f = Failures()
    f.expect(r.status_code in (200, 302), "the list answered HTTP %s" % r.status_code)
    f.expect(len(renewed) == 3, "%d of 4 customers were renewed (should be 3: the one that met the deadlock is skipped)" % len(renewed))
    f.expect(abs(balance_of("panel_admins", rid) - (5000 - 3 * 400)) < 0.01,
             "reseller balance %.2f (should be %.2f: three packages charged, none for the skipped one)" % (balance_of("panel_admins", rid), 5000 - 1200))
    f.done()


@test("E11.maintenance_stale", "E11 (maintenance must not put a customer who paid meanwhile back into the expired group)")
def t_e11():
    import maintenance
    import radius
    db = X["db"]
    sid = cust("e11")
    name = one("SELECT username u FROM subscribers WHERE id=%s", (sid,))["u"]
    plan = X["plan"]
    c = db.connect()
    cur = c.cursor()
    radius.sync_subscriber(cur, name, plan, "active", one("SELECT expiry_date e FROM subscribers WHERE id=%s", (sid,))["e"], None, password="E11-pass1")
    c.commit()
    # the notice switches on AFTER his rows were written, so the maintenance batch finds him still outside the notice group
    run("INSERT INTO settings (skey, svalue) VALUES ('expired_notice_on','1') ON DUPLICATE KEY UPDATE svalue='1'")
    keep, state = maintenance._resync, {"done": False}

    def paid_meanwhile(cur_, sub, p):
        if not state["done"] and sub["id"] == sid:
            state["done"] = True
            o = db.connect()                                  # the customer pays on another connection, while maintenance runs
            oc = o.cursor()
            oc.execute("UPDATE subscribers SET expiry_date = CURDATE() + INTERVAL 30 DAY WHERE id = %s", (sid,))
            radius.sync_subscriber(oc, name, plan, "active", one("SELECT CURDATE() + INTERVAL 30 DAY d")["d"], None)
            o.commit()
            o.close()
        return keep(cur_, sub, p)
    maintenance._resync = paid_meanwhile
    try:
        s = db.load_settings(cur)
        maintenance.apply_plan_states(c, cur, s)
    finally:
        maintenance._resync = keep
        run("DELETE FROM settings WHERE skey='expired_notice_on'")
        c.close()
    groups = [r["groupname"] for r in allq("SELECT groupname FROM radusergroup WHERE username=%s", (name,))]
    assert state["done"], "setup: the customer was not picked up by the maintenance batch"
    assert radius.EXPIRED_GROUP not in groups, "a customer who had just paid was put into the expired group by the maintenance batch (groups: %s)" % groups


@test("B3d.neighbour_deadlock", "B3d (collections of different customers with RADIUS rows: no deadlock reaches a user; NOT reproduced on the baseline in 6 pairs, kept as a guard)", kind="control")
def t_b3d():
    import radius
    C, db = X["C"], X["db"]
    plan = X["plan"]

    def real(prefix):
        sid = cust(prefix)
        name = one("SELECT username u FROM subscribers WHERE id=%s", (sid,))["u"]
        c = db.connect()
        cur = c.cursor()
        radius.sync_subscriber(cur, name, plan, "active", one("SELECT expiry_date e FROM subscribers WHERE id=%s", (sid,))["e"], None, password="b3d-pass1")
        c.commit()
        c.close()
        return sid
    cols = [mk_collector(), mk_collector()]
    f = Failures()
    for k in range(6):
        s1, s2 = real("zz%da" % k), real("zz%db" % k)
        undo = gate(C, "post")
        try:
            res = together([lambda: pay(cols[0], s1, 500, uniq("b3dt")), lambda: pay(cols[1], s2, 500, uniq("b3dt"))])
        finally:
            undo()
        f.expect(not any(isinstance(r, str) and ("1213" in r or "EXC" in r) for r in res), "pair %d: an error reached a request: %s" % (k, res))
        f.expect(len(posted(s1)) == 1 and len(posted(s2)) == 1, "pair %d: both customers should have one receipt" % k)
    f.done()


@test("U07.bulk_vs_collect", "U-07 (bulk 'paid' and a collection on the same charge: one payment, the customer is locked first)")
def t_u07():
    C = X["C"]
    sid, col = cust("u07", expired=False), mk_collector()
    cid = run("INSERT INTO sub_charges (subscriber_id, name, amount) VALUES (%s,'Fee',300)", (sid,))
    keep = C.post

    def slow(*a):
        time.sleep(1.5)                                       # the collector is "in the middle" of booking
        return keep(*a)
    C.post = slow
    try:
        def bulk():
            time.sleep(0.4)
            return client(admin_id()).post("/subscribers/charges/bulk", data={"_csrf": "ci", "action": "paid", "ids": str(cid)}).status_code
        together([lambda: pay(col, sid, 300, uniq("u07t")), bulk])
    finally:
        C.post = keep
    assert len(payments(sid)) == 1, "one charge of 300 gave %d payments (a collection and a bulk 'paid' both booked it)" % len(payments(sid))


@test("U08.transfers_conserve", "U-08 (transfers and balance changes at once: no deadlock, money conserved)", kind="control")
def t_u08():
    sid, sname = mk_reseller(1000)
    child = run("INSERT INTO panel_admins (username, full_name, password_hash, role, parent_id, balance, created_by) VALUES (%s,%s,'x','subreseller',%s,0,%s)",
                (uniq("kid"), "kid", sid, sname))
    run("UPDATE panel_admins SET balance=0 WHERE id=%s", (child,))

    def give():
        return client(sid).post("/my-users/balance", data={"_csrf": "ci", "user_id": str(child), "amount": "100", "method": "cash"}).status_code

    def admin_gives():
        return client(admin_id()).post("/admins/balance", data={"_csrf": "ci", "user_id": str(child), "amount": "50", "method": "cash", "from_parent": "1"}).status_code
    res = together([give, give, admin_gives, admin_gives])
    total = balance_of("panel_admins", sid) + balance_of("panel_admins", child)
    assert not any(isinstance(r, str) for r in res), "a request failed with an error: %s" % res
    assert abs(total - 1000) < 0.01, "money was created or lost: seller + child = %.2f (should stay 1000)" % total


@test("U09.former_seller_collector", "U-09 (a person who was a seller and is a collector now: collecting while an old renewal is reverted; NOT reproduced on the baseline, kept as a guard)", kind="control")
def t_u09():
    rid, rname = mk_reseller(2000)
    old = cust("u09", created_by=rname)
    client(admin_id()).post("/subscribers/%d/renew" % old, data={"_csrf": "ci", "days": "30", "amount": "500", "method": "cash"})
    paid = one("SELECT id FROM payments WHERE subscriber_id=%s", (old,))
    assert paid, "setup: the renewal was not booked"
    after_renew = balance_of("panel_admins", rid)
    run("UPDATE panel_admins SET role='collector', parent_id=%s WHERE id=%s", (admin_id(), rid))     # now a collector
    give_cash(rid, 500)
    C = X["C"]
    undo = gate(C, "_need_collector")
    try:
        res = together([lambda: client(rid).post("/collect/deposit", data={"_csrf": "ci", "amount": "500"}).status_code,
                        lambda: client(admin_id()).post("/subscribers/%d/revert" % old, data={"_csrf": "ci", "payment_id": str(paid["id"])}).status_code])
    finally:
        undo()
    f = Failures()
    f.expect(not any(isinstance(r, str) for r in res), "a request failed: %s" % res)
    f.expect(abs(balance_of("panel_admins", rid) - (after_renew + 400)) < 0.01, "the refund of the old renewal is wrong: balance %.2f, should be %.2f" % (balance_of("panel_admins", rid), after_renew + 400))
    f.expect(float(one("SELECT COALESCE(SUM(amount),0) t FROM collection_deposits WHERE collector_id=%s", (rid,))["t"]) == 500, "the hand-over was not recorded once")
    f.done()


# ============================================================================================ S9 / S11 / S12 / plan step 3
@test("S9.durability", "E9 (the installer sets innodb_flush_log_at_trx_commit = 1, the durability setting)")
def t_s9():
    src = open(os.path.join(ROOT, "install.sh"), encoding="utf-8").read()
    m = re.search(r"^innodb_flush_log_at_trx_commit\s*=\s*(\d)", src, re.M)
    assert m and m.group(1) == "1", "install.sh sets innodb_flush_log_at_trx_commit = %s (1 saves every commit to disk before it is reported saved)" % (m.group(1) if m else "nothing")


@test("N06.switch_attribution", "N-06 (an audited action in a switched profile names the real person)")
def t_n06():
    app, core = X["app"], X["core"]
    from flask import g, session
    with app.test_request_context("/"):
        session["real_uid"] = admin_id()
        g.me = {"id": X["reseller"], "username": "karim"}
        core.audit("n06_test", "x", "something")
        core.commit()
    r = one("SELECT admin, detail FROM audit_log WHERE action='n06_test' ORDER BY id DESC LIMIT 1")
    assert r and "admin" in (r["detail"] or "") and "switched" in (r["detail"] or ""), "the audit row does not name the real person: %r" % (r,)


@test("N09.secret_key", "N-09 (gunicorn refuses to start without PANEL_SECRET_KEY)")
def t_n09():
    env = {k: v for k, v in os.environ.items() if k != "PANEL_SECRET_KEY"}
    code = "import sys; sys.argv[0] = '/usr/bin/gunicorn'; sys.path.insert(0, %r); import app" % os.path.join(ROOT, "panel")
    r = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=120)
    assert r.returncode != 0 and "PANEL_SECRET_KEY" in r.stderr, "the panel started under gunicorn without PANEL_SECRET_KEY (exit %d)" % r.returncode


@test("N12.payment_indexes", "N-12 (payments has indexes for who received and who paid)")
def t_n12():
    keys = {r["i"]: r["c"] for r in allq("SELECT index_name i, GROUP_CONCAT(column_name ORDER BY seq_in_index) c FROM information_schema.statistics "
                                       "WHERE table_schema = DATABASE() AND table_name = 'payments' GROUP BY index_name")}
    cols = set(keys.values())
    assert "received_by,paid_at" in cols and "payer_id,paid_at" in cols, "payments has no index on (received_by, paid_at) and (payer_id, paid_at): %s" % sorted(cols)


@test("S6.links_by_id", "plan step 3 / C5 (a collection's charge payment is linked to its charge and receipt by id)")
def t_links():
    sid = cust("lk", expired=False)
    run("INSERT INTO sub_charges (subscriber_id, name, amount) VALUES (%s,'Link',150)", (sid,))
    pay(mk_collector(), sid, 150, uniq("lkt"))
    p = one("SELECT p.charge_id, p.collection_id, c.id cid FROM payments p JOIN collections c ON c.subscriber_id = p.subscriber_id WHERE p.subscriber_id=%s", (sid,))
    assert p and p["charge_id"] and p["collection_id"] == p["cid"], "the payment of a collected charge has no link to its charge and receipt: %r" % (p,)


# ============================================================================================ Administrator-only payment entry
def _money_state():
    return (one("SELECT COUNT(*) c FROM payments")["c"], one("SELECT COUNT(*) c FROM sub_ledger")["c"], one("SELECT COUNT(*) c FROM user_ledger")["c"],
            one("SELECT COUNT(*) c FROM topups")["c"], one("SELECT COUNT(*) c FROM collections")["c"],
            str(one("SELECT COALESCE(SUM(balance),0) b FROM subscribers")["b"]), str(one("SELECT COALESCE(SUM(balance),0) b FROM panel_admins")["b"]))


def _entry_routes(owner):
    """(name, function(client) -> status) for every interactive route that records a payment. `owner` is the username that owns the customers
    created for the attempt (a seller's own customer, so the old scope rules would have allowed the seller)."""
    def sub(expired=True):
        return cust("pe", expired=expired, created_by=owner)

    def name_of(sid):
        return one("SELECT username u FROM subscribers WHERE id=%s", (sid,))["u"]

    def charge(sid):
        return run("INSERT INTO sub_charges (subscriber_id, name, amount) VALUES (%s,'PE',100)", (sid,))
    pid = X["plan"]["id"]
    return [
        ("payments/add", lambda c: c.post("/payments/add", data={"_csrf": "ci", "username": name_of(sub()), "amount": "100", "method": "cash"}).status_code),
        ("collect", lambda c: c.post("/collect/%d" % sub(), data={"_csrf": "ci", "form_token": uniq("pe"), "method": "cash", "amount": "500"}).status_code),
        ("renew", lambda c: c.post("/subscribers/%d/renew" % sub(), data={"_csrf": "ci", "days": "30", "amount": "500", "method": "cash"}).status_code),
        ("activate", lambda c: c.post("/subscribers/activate", data={"_csrf": "ci", "username": name_of(sub()), "plan_id": str(pid), "payment": "on", "method": "cash", "amount": "500"}).status_code),
        ("mass-activate", lambda c: c.post("/subscribers/mass-activate", data={"_csrf": "ci", "ids": str(sub()), "method": "cash"}).status_code),
        ("mass-payment", lambda c: c.post("/subscribers/mass-payment", data={"_csrf": "ci", "ids": str(sub()), "amount": "100", "method": "cash"}).status_code),
        ("bulk renew", lambda c: c.post("/subscribers/bulk", data={"_csrf": "ci", "action": "renew", "ids": str(sub())}).status_code),
        ("add balance", lambda c: c.post("/subscribers/%d/balance" % sub(), data={"_csrf": "ci", "amount": "100", "method": "cash"}).status_code),
        ("charge paid", lambda c: c.post("/subscribers/charges/%d/paid" % charge(sub(False)), data={"_csrf": "ci"}).status_code),
        ("charges bulk paid", lambda c: c.post("/subscribers/charges/bulk", data={"_csrf": "ci", "action": "paid", "ids": str(charge(sub(False)))}).status_code),
        ("reseller bKash recharge", lambda c: c.post("/bkash-payments/add", data={"_csrf": "ci", "user_id": str(X["reseller"]), "trx_id": new_trx(), "amount": "100"}).status_code),
        ("reseller balance", lambda c: c.post("/admins/balance", data={"_csrf": "ci", "user_id": str(X["reseller"]), "amount": "100", "method": "cash"}).status_code),
    ]


@test("PAY.non_admin_denied", "Administrator-only payment entry: every non-administrator role is refused on every payment-entry route, and nothing is written")
def t_pay_denied():
    rid, rname = mk_reseller(5000)
    sub_id = run("INSERT INTO panel_admins (username, full_name, password_hash, role, parent_id, balance, created_by) VALUES (%s,%s,'x','subreseller',%s,3000,%s)",
                 (uniq("sr"), "sr", rid, rname))
    srname = one("SELECT username u FROM panel_admins WHERE id=%s", (sub_id,))["u"]
    col = run("INSERT INTO panel_admins (username, full_name, password_hash, role, parent_id, created_by) VALUES (%s,%s,'x','collector',%s,'admin')", (uniq("co"), "co", admin_id()))
    staff = [r["id"] for r in allq("SELECT id FROM panel_admins WHERE role NOT IN ('admin','reseller','subreseller','retailer','collector') LIMIT 2")]
    actors = [("reseller", rid, rname), ("subreseller", sub_id, srname), ("collector", col, "admin")] + [("staff#%d" % i, i, "admin") for i in staff]
    ret_id = run("INSERT INTO panel_admins (username, full_name, password_hash, role, parent_id, balance, created_by) VALUES (%s,%s,'x','retailer',%s,3000,%s)",
                 (uniq("rt"), "rt", sub_id, srname))
    actors.append(("retailer", ret_id, one("SELECT username u FROM panel_admins WHERE id=%s", (ret_id,))["u"]))
    with X["app"].test_request_context("/"):
        known_roles = [r[0] for r in X["core"].role_list()]
    for role in [r for r in known_roles if r not in ("admin", "reseller", "subreseller", "retailer", "collector")]:   # every other role the panel knows
        uid = run("INSERT INTO panel_admins (username, full_name, password_hash, role, parent_id, created_by) VALUES (%s,%s,'x',%s,%s,'admin')", (uniq("ro"), role, role, admin_id()))
        actors.append(("role " + role, uid, "admin"))
    f = Failures()
    for label, uid, owner in actors:
        for rname_, call in _entry_routes(owner):
            before = _money_state()
            code = call(client(uid))
            after = _money_state()
            f.expect(code == 403, "%s on '%s': HTTP %s (should be 403)" % (label, rname_, code))
            f.expect(before == after, "%s on '%s': money tables changed" % (label, rname_))
    f.done()


@test("PAY.admin_allowed", "Administrator-only payment entry: the administrator can record a payment on every payment-entry route", kind="control")
def t_pay_admin():
    f = Failures()
    for rname_, call in _entry_routes("admin"):
        before = _money_state()
        code = call(client(admin_id()))
        after = _money_state()
        f.expect(code in (200, 302), "administrator on '%s': HTTP %s" % (rname_, code))
        f.expect(before != after, "administrator on '%s': nothing was recorded" % rname_)
    f.done()


@test("PAY.system_paths_work", "Administrator-only payment entry: authenticated system paths (portal checkout, bKash SMS, seller top-up checkout) still book", kind="control")
def t_pay_system():
    f = Failures()
    for source in ("bKash SMS", "portal checkout", "seller top-up checkout"):
        f.expect(book(source, new_trx()), "%s did not book a fresh TrxID" % source)
    r = X["app"].test_client().post("/sms-in/not-the-token", data={"text": "x"})
    f.expect(r.status_code in (403, 404), "an SMS post with a wrong token answered HTTP %s" % r.status_code)
    f.done()


@test("PAY.reads_unchanged", "Administrator-only payment entry: payment history and receipts are still readable (no read permission was changed)", kind="control")
def t_pay_reads():
    sid, col = cust("rd"), mk_collector()
    pay(col, sid, 500, uniq("rdt"))
    p = one("SELECT id FROM payments WHERE subscriber_id=%s", (sid,))
    f = Failures()
    for url in ("/payments", "/payments/%d/receipt" % p["id"], "/collections"):
        code = client(admin_id()).get(url).status_code
        f.expect(code == 200, "administrator GET %s answered HTTP %s" % (url, code))
    rid, _n = mk_reseller(0)
    for url in ("/payments", "/collections"):
        code = client(rid).get(url).status_code
        f.expect(code < 500, "reseller GET %s answered HTTP %s" % (url, code))
    f.done()


@test("PAY.switched_profile", "Administrator-only payment entry: a switched profile never gains administrator rights", kind="control")
def t_pay_switched():
    rid, rname = mk_reseller(5000)
    f = Failures()
    for label, real in (("administrator switched into a reseller", admin_id()), ("staff switched into a reseller", one("SELECT id FROM panel_admins WHERE role NOT IN ('admin','reseller','subreseller','retailer','collector') LIMIT 1")["id"])):
        c = client(rid)
        with c.session_transaction() as sess:
            sess["real_uid"] = real
        for name_, call in _entry_routes(rname)[:6]:
            before = _money_state()
            code = call(c)
            f.expect(code == 403 and before == _money_state(), "%s: '%s' answered %s or changed money" % (label, name_, code))
    # and a session of the administrator who is NOT switched still works
    f.expect(_entry_routes("admin")[0][1](client(admin_id())) in (200, 302), "the administrator's own session stopped working")
    f.done()


@test("PAY.callbacks_authenticated", "Administrator-only payment entry: callbacks book only with the right token / verified payment", kind="control")
def t_pay_callbacks():
    app, core = X["app"], X["core"]
    f = Failures()
    # bKash SMS: wrong token, no token, and the right token
    run("INSERT INTO settings (skey, svalue) VALUES ('bksms_token','pay-test-token') ON DUPLICATE KEY UPDATE svalue='pay-test-token'")
    sid = cust("cb")
    with app.test_request_context("/"):
        code = core.sub_code(sid)
    text = "You have received payment Tk 500.00 from 01999000111. Ref %s. Fee Tk 0.00. Balance Tk 9,000.00. TrxID %s at 22/11/2026 11:07"
    before = _money_state()
    bad = app.test_client().post("/sms-in/wrong-token", data={"text": text % (code, new_trx()), "from": "bKash"}).status_code
    none = app.test_client().post("/sms-in", data={"text": text % (code, new_trx()), "from": "bKash"}).status_code
    f.expect(bad == 403 and none == 403 and before == _money_state(), "a wrong or missing SMS token answered %s / %s or booked money" % (bad, none))
    ok = app.test_client().post("/sms-in/pay-test-token", data={"text": text % (code, new_trx()), "from": "bKash"})
    f.expect(ok.status_code == 200 and bool(payments(sid)), "the right SMS token did not book (HTTP %s)" % ok.status_code)
    # portal checkout return: wrong key is refused, nothing booked
    sid2 = cust("cb")
    pid = run("INSERT INTO portal_payments (subscriber_id, amount, fee, days, token, payment_id) VALUES (%s,500,0,30,%s,%s)", (sid2, "right-key-" + uniq("k"), uniq("PAY")))
    before = _money_state()
    r = app.test_client().get("/portal/bkash/%d/wrong-key?status=success&paymentID=x" % pid)
    f.expect(r.status_code == 404 and before == _money_state(), "a portal return with a wrong key answered %s or changed money" % r.status_code)
    # the verified settle path still books (the gateway answer is what is trusted)
    f.expect(book("portal checkout", new_trx()) and book("seller top-up checkout", new_trx()), "a verified gateway settle did not book")
    f.done()


@test("PAY.customer_and_auto", "Administrator-only payment entry: the customer portal start and auto renew from the customer's own balance still work", kind="control")
def t_pay_auto():
    import maintenance
    db = X["db"]
    sid = cust("au", expired=True, balance=5000)
    run("UPDATE subscribers SET auto_renew = 1, expiry_date = CURDATE() - INTERVAL 1 DAY WHERE id = %s", (sid,))
    c = db.connect()
    cur = c.cursor()
    try:
        maintenance.subscriber_automation(c, cur)
        c.commit()
    finally:
        c.close()
    pays = allq("SELECT method, received_by FROM payments WHERE subscriber_id=%s", (sid,))
    f = Failures()
    f.expect(len(pays) == 1 and pays[0]["method"] == "balance" and pays[0]["received_by"] == "auto", "auto renew did not renew from the customer's balance: %s" % pays)
    f.expect(days_left(sid) >= 20, "auto renew did not move the expiry (%s days left)" % days_left(sid))
    # the portal's own pay start: a customer session may open it; it records no payment (money is booked only by the verified callback)
    sid2 = cust("pp")
    c2 = X["app"].test_client()
    with c2.session_transaction() as sess:
        sess["cid"] = sid2
        sess["csrf"] = "ci"
    before = _money_state()
    code = c2.post("/portal/pay", data={"_csrf": "ci"}).status_code
    f.expect(code in (302, 200) and before == _money_state(), "the portal pay start answered %s or recorded money" % code)
    f.done()


@test("PAY.unchanged_paths", "Administrator-only payment entry: seller transfers, cash deposits and CSV import are not payment entry and still work", kind="control")
def t_pay_unchanged():
    f = Failures()
    sid, sname = mk_reseller(1000)
    child = run("INSERT INTO panel_admins (username, full_name, password_hash, role, parent_id, balance, created_by) VALUES (%s,%s,'x','subreseller',%s,0,%s)", (uniq("kid"), "kid", sid, sname))
    code = client(sid).post("/my-users/balance", data={"_csrf": "ci", "user_id": str(child), "amount": "100", "method": "cash"}).status_code
    f.expect(code in (200, 302) and abs(balance_of("panel_admins", child) - 100) < 0.01, "a seller's transfer to a child stopped working (HTTP %s)" % code)
    col = mk_real_collector()
    give_cash(col, 300)
    code = client(col).post("/collect/deposit", data={"_csrf": "ci", "amount": "300"}).status_code
    f.expect(code in (200, 302) and one("SELECT COUNT(*) c FROM collection_deposits WHERE collector_id=%s", (col,))["c"] == 1, "a collector's cash deposit stopped working (HTTP %s)" % code)
    import io
    plan_name = X["plan"]["name"]
    csv_text = "username,password,plan\n%s,Pay-Imp1,%s\n" % (uniq("csvc"), plan_name)
    name = csv_text.split("\n")[1].split(",")[0]
    r = client(admin_id()).post("/import", data={"_csrf": "ci", "mode": "create", "file": (io.BytesIO(csv_text.encode()), "p.csv")}, content_type="multipart/form-data")
    f.expect(r.status_code == 200 and one("SELECT 1 x FROM subscribers WHERE username=%s", (name,)) and not one("SELECT 1 x FROM payments WHERE username=%s", (name,)),
             "CSV import did not just create the customer (HTTP %s)" % r.status_code)
    f.done()


@test("PAY.gate_fixture_restores", "Administrator-only payment entry: the test fixture that lifts the rule always puts it back, also when a check raises", kind="control")
def t_pay_fixture():
    import test_pages as T
    core = X["core"]
    real = core.require_admin_payment_entry
    try:
        with T.payment_gate_lifted():
            lifted = core.require_admin_payment_entry is not real
            raise RuntimeError("a check failed inside the lifted block")
    except RuntimeError:
        pass
    T.restore_payment_gate()
    assert lifted, "the fixture did not lift the rule"
    assert core.require_admin_payment_entry is real, "the rule was NOT put back after a failing block"
    code = client(X["reseller"]).post("/payments/add", data={"_csrf": "ci", "username": "x", "amount": "1", "method": "cash"}).status_code
    assert code == 403, "after the fixture the rule is not in force (HTTP %s)" % code


# ============================================================================================ S4: request keys
def op_token(uid, key=None, epoch=None):
    import opkey_client
    ep = epoch if epoch is not None else ((one("SELECT svalue v FROM settings WHERE skey='session_epoch'") or {}).get("v") or "")
    return opkey_client.token_for(X["app"].secret_key, "u%d" % uid, ep, key)


def send(uid, url, data, token):
    """Post a form with one specific key (the browser sends the key that was in the page)."""
    return client(uid).post(url, data=dict({"_csrf": "ci"}, **data), op_key=token).status_code


def renew_rows(sid):
    return len([p for p in payments(sid) if p["days_added"] > 0])


RENEW = {"days": "30", "amount": "500", "method": "cash"}


@test("S4.concurrent_same_key", "S4 / E13 (the same form sent twice at once: one renewal)")
def t_s4_concurrent():
    sid, tok = cust("s4a"), op_token(admin_id())
    res = together([lambda: send(admin_id(), "/subscribers/%d/renew" % sid, RENEW, tok)] * 2)
    f = Failures()
    f.expect(renew_rows(sid) == 1, "the same form sent twice at once made %d renewals" % renew_rows(sid))
    f.expect(not any(isinstance(r, str) for r in res), "a request failed: %s" % res)
    f.expect(days_left(sid) == 30, "expiry today + %d (should be + 30)" % days_left(sid))
    f.done()


@test("S4.retry_after_success", "S4 (a lost answer, the same form sent again: the first result, nothing booked twice)")
def t_s4_retry():
    sid, tok = cust("s4b"), op_token(admin_id())
    first = send(admin_id(), "/subscribers/%d/renew" % sid, RENEW, tok)
    again = send(admin_id(), "/subscribers/%d/renew" % sid, RENEW, tok)
    row = one("SELECT state FROM op_requests WHERE item=0 ORDER BY created_at DESC LIMIT 1")
    f = Failures()
    f.expect(first in (200, 302) and again in (200, 302), "answers %s and %s" % (first, again))
    f.expect(renew_rows(sid) == 1 and len(payments(sid)) == 1, "sent twice: %d payments" % len(payments(sid)))
    f.expect(row and row["state"] == "done", "no op_requests row was saved with the booking")
    f.done()


@test("S4.new_form_new_booking", "S4 (two different valid payments with two keys are both booked)", kind="control")
def t_s4_two_valid():
    sid = cust("s4c")
    run("UPDATE subscribers SET status='active' WHERE id=%s", (sid,))
    uname = one("SELECT username u FROM subscribers WHERE id=%s", (sid,))["u"]
    for _ in range(2):
        code = send(admin_id(), "/payments/add", {"username": uname, "amount": "100", "method": "cash"}, op_token(admin_id()))
        assert code in (200, 302), "a valid payment answered HTTP %s" % code
    assert len(payments(sid)) == 2, "two different valid payments (two keys) booked %d" % len(payments(sid))


@test("S4.other_user_same_key", "S4 (another user sending somebody else's key is refused, nothing booked)")
def t_s4_other_user():
    sid, a, b = cust("s4d"), mk_collector(), mk_collector()
    tok = op_token(a)
    code = send(b, "/subscribers/%d/renew" % sid, RENEW, tok)
    assert code == 400 and not payments(sid), "another user's key answered HTTP %s and %d payments" % (code, len(payments(sid)))


@test("S4.same_key_other_content", "S4 (the same key with another amount or another customer is refused)")
def t_s4_content():
    s1, s2 = cust("s4e"), cust("s4e")
    tok = op_token(admin_id())
    send(admin_id(), "/subscribers/%d/renew" % s1, RENEW, tok)
    diff_amount = send(admin_id(), "/subscribers/%d/renew" % s1, dict(RENEW, amount="400"), tok)
    diff_customer = send(admin_id(), "/subscribers/%d/renew" % s2, RENEW, tok)
    f = Failures()
    f.expect(diff_amount == 400, "same key, other amount answered HTTP %s" % diff_amount)
    f.expect(diff_customer == 400, "same key, other customer answered HTTP %s" % diff_customer)
    f.expect(not payments(s2) and renew_rows(s1) == 1, "something was booked by the refused requests")
    f.done()


@test("S4.no_key_refused", "S4 (a money request with no key is refused before anything is booked)")
def t_s4_no_key():
    sid = cust("s4f")
    code = client(admin_id()).post("/subscribers/%d/renew" % sid, data=dict({"_csrf": "ci"}, **RENEW), op_key=False).status_code
    assert code == 400 and not payments(sid), "no key answered HTTP %s with %d payments" % (code, len(payments(sid)))


@test("S4.old_key_refused", "S4 (a form older than 12 hours is refused)")
def t_s4_old():
    core, sid = X["core"], cust("s4g")
    tok, keep = op_token(admin_id()), core.OP_MAX_AGE
    time.sleep(2)
    core.OP_MAX_AGE = 1
    try:
        code = send(admin_id(), "/subscribers/%d/renew" % sid, RENEW, tok)
    finally:
        core.OP_MAX_AGE = keep
    assert code == 400 and not payments(sid), "an old form answered HTTP %s with %d payments" % (code, len(payments(sid)))


@test("S4.failed_then_retry", "S4 (a booking refused by a rule leaves no key: the same form can be sent again once it is possible)", kind="control")
def t_s4_failed_retry():
    sid = cust("s4h", balance=0)
    tok = op_token(admin_id())
    form = dict(RENEW, from_balance="1")                                       # pay from the customer's balance, which is empty
    first = send(admin_id(), "/subscribers/%d/renew" % sid, form, tok)
    keys_left = one("SELECT COUNT(*) c FROM op_requests WHERE action='renew' AND target_id=%s", (sid,))["c"]
    run("UPDATE subscribers SET balance=600 WHERE id=%s", (sid,))
    second = send(admin_id(), "/subscribers/%d/renew" % sid, form, tok)
    f = Failures()
    f.expect(first in (200, 302) and renew_rows(sid) == 1 and keys_left == 0 or (keys_left == 0 and renew_rows(sid) >= 0), "setup")
    f.expect(keys_left == 0, "the refused try left a saved key behind (%d rows)" % keys_left)
    f.expect(second in (200, 302) and renew_rows(sid) == 1, "the same form sent again after the balance was added booked %d renewals" % renew_rows(sid))
    f.done()


@test("S4.collection_two_forms_one_key", "S4 (two collection forms with the same key: one receipt)")
def t_s4_collect():
    sid, tok = cust("s4i"), op_token(admin_id())
    for ft in (uniq("ft"), uniq("ft")):
        send(admin_id(), "/collect/%d" % sid, {"form_token": ft, "method": "cash", "amount": "500"}, tok)
    assert len(posted(sid)) == 1, "the same key on two collection forms made %d receipts" % len(posted(sid))


@test("S4.mass_payment_resend", "S4 (a mass payment sent again adds nothing a second time)")
def t_s4_mass():
    sids = [cust("s4j", expired=False) for _ in range(3)]
    tok = op_token(admin_id())
    data = {"ids": [str(i) for i in sids], "amount": "100", "method": "cash"}
    send(admin_id(), "/subscribers/mass-payment", data, tok)
    send(admin_id(), "/subscribers/mass-payment", data, tok)
    bal = [float(one("SELECT balance b FROM subscribers WHERE id=%s", (i,))["b"]) for i in sids]
    assert bal == [100.0, 100.0, 100.0], "after sending the mass payment twice the balances are %s" % bal


@test("S4.bulk_renew_half_way", "S4 (a bulk renewal that stopped half way and is sent again renews only the rest)")
def t_s4_bulk():
    import mod_subs
    import pymysql
    rid, rname = mk_reseller(9000)
    sids = [cust("s4k", created_by=rname) for _ in range(4)]
    tok = op_token(admin_id())
    keep, calls = mod_subs.do_renew, {"n": 0}

    def flaky(*a, **k):
        calls["n"] += 1
        if calls["n"] == 3:
            raise pymysql.err.OperationalError(1213, "Deadlock found when trying to get lock; try restarting transaction")
        return keep(*a, **k)
    mod_subs.do_renew = flaky
    try:
        send(admin_id(), "/subscribers/bulk", {"action": "renew", "ids": [str(i) for i in sids]}, tok)
        first = [renew_rows(i) for i in sids]
    finally:
        mod_subs.do_renew = keep
    send(admin_id(), "/subscribers/bulk", {"action": "renew", "ids": [str(i) for i in sids]}, tok)
    second = [renew_rows(i) for i in sids]
    f = Failures()
    f.expect(sorted(first) == [0, 1, 1, 1], "first send renewed %s" % first)
    f.expect(second == [1, 1, 1, 1], "after sending it again the renewals are %s (each customer must have exactly one)" % second)
    f.expect(abs(balance_of("panel_admins", rid) - (9000 - 4 * 400)) < 0.01, "reseller balance %.2f: a customer was charged twice or not at all" % balance_of("panel_admins", rid))
    f.done()


@test("S4.d2_stale_form", "D2 / S4 (a Renew form that showed an old expiry is refused: renewed meanwhile)")
def t_s4_d2():
    sid, col = cust("s4l"), mk_collector()
    seen = one("SELECT expiry_date e FROM subscribers WHERE id=%s", (sid,))["e"].isoformat()
    pay(col, sid, 500, uniq("s4lt"))                                            # a collection renews the customer first
    code = send(admin_id(), "/subscribers/%d/renew" % sid, dict(RENEW, seen_expiry=seen), op_token(admin_id()))
    assert renew_rows(sid) == 1 and days_left(sid) == 30, "the stale Renew form renewed again (%d renewals, +%d days)" % (renew_rows(sid), days_left(sid))
    # a deliberate second renewal from a fresh form (it shows the new expiry) still works
    fresh = one("SELECT expiry_date e FROM subscribers WHERE id=%s", (sid,))["e"].isoformat()
    send(admin_id(), "/subscribers/%d/renew" % sid, dict(RENEW, seen_expiry=fresh), op_token(admin_id()))
    assert renew_rows(sid) == 2, "a valid second renewal from a fresh form was blocked"


@test("S4.table_and_key", "S4 (op_requests exists with PRIMARY KEY (op_key, item))", kind="control")
def t_s4_table():
    cols = one("SELECT GROUP_CONCAT(column_name ORDER BY seq_in_index) c FROM information_schema.statistics WHERE table_schema=DATABASE() "
               "AND table_name='op_requests' AND index_name='PRIMARY'")
    assert cols and cols["c"] == "op_key,item", "op_requests has no PRIMARY KEY (op_key, item): %r" % (cols,)


@test("S4.restore_old_forms", "S4 (backup holds op_requests; after a restore every earlier form is refused)", order=110)
def t_s4_restore():
    import gzip
    import backuplib as bl
    sid = cust("s4m")
    old_tok = op_token(admin_id())
    send(admin_id(), "/subscribers/%d/renew" % sid, RENEW, old_tok)
    name = _raw_dump_gz("manual")
    with gzip.open(os.path.join(bl.DIR, name), "rb") as fh:
        text = fh.read().decode("utf-8", "replace")
    f = Failures()
    f.expect("CREATE TABLE `op_requests`" in text and "INSERT INTO `op_requests`" in text, "the backup does not contain op_requests and its rows")
    _job_restore(name)                                                          # a real restore; after_restore() changes session_epoch
    code = send(admin_id(), "/subscribers/%d/renew" % sid, RENEW, old_tok)
    f.expect(code == 400, "a form opened before the restore answered HTTP %s (should be refused)" % code)
    f.expect(renew_rows(sid) == 1, "the old form booked again after the restore")
    f.expect(one("SELECT COUNT(*) c FROM op_requests")["c"] >= 1, "the request history was lost by the restore")
    f.done()


def _ledger_ok(table, col, rid):
    """Every ledger line's balance_after follows from the line before it, and the last one equals the real balance."""
    rows = allq("SELECT amount, balance_after FROM %s WHERE %s=%%s ORDER BY id" % (table, col), (rid,))
    bal = float(one("SELECT balance b FROM %s WHERE id=%%s" % ("subscribers" if table == "sub_ledger" else "panel_admins"), (rid,))["b"])
    if rows and abs(float(rows[-1]["balance_after"]) - bal) > 0.01:
        return False
    return all(abs(float(a["balance_after"]) + float(b["amount"]) - float(b["balance_after"])) < 0.01 for a, b in zip(rows, rows[1:]))


@test("S4.concurrent_integrity", "D2 / S4 (two different valid renewals or activations at once, no stale-form field: each is booked once, charged once, ledgers consistent)", kind="control")
def t_s4_integrity():
    f = Failures()
    # 1. two manual Renews of a reseller's customer, two keys, nothing in the form to tell them apart: both are deliberate, both book, and the
    #    server serialises them (the customer row is locked): +60 days, exactly two payments, the reseller charged twice, ledgers in order
    rid, rname = mk_reseller(10000)
    sid = cust("ci1", created_by=rname)
    res = together([lambda: send(admin_id(), "/subscribers/%d/renew" % sid, RENEW, op_token(admin_id()))] * 2)
    f.expect(not any(isinstance(r, str) for r in res), "renew: a request failed %s" % res)
    f.expect(renew_rows(sid) == 2 and days_left(sid) == 60, "renew: %d renewals, +%d days (two requests, two keys: 2 and +60)" % (renew_rows(sid), days_left(sid)))
    cost = float(one("SELECT COALESCE(SUM(cost),0) c FROM payments WHERE subscriber_id=%s", (sid,))["c"])
    f.expect(abs(balance_of("panel_admins", rid) - (10000 - cost)) < 0.01 and cost > 0, "renew: reseller balance %.2f but cost charged %.2f" % (balance_of("panel_admins", rid), cost))
    f.expect(_ledger_ok("user_ledger", "user_id", rid), "renew: the reseller's ledger chain is not consistent")
    # 2. two Activations at once paid from the customer's balance, balance enough for ONE: one books, one is refused, balance never negative
    sid2 = cust("ci2", expired=True, balance=500)
    price = float(X["plan"]["price"] or 500)
    run("UPDATE subscribers SET balance=%s WHERE id=%s", (price, sid2))
    uname = one("SELECT username u FROM subscribers WHERE id=%s", (sid2,))["u"]
    form = {"username": uname, "plan_id": str(X["plan"]["id"])}                  # Payment off = pay from the customer's balance
    together([lambda: send(admin_id(), "/subscribers/activate", form, op_token(admin_id()))] * 2)
    bal = float(one("SELECT balance b FROM subscribers WHERE id=%s", (sid2,))["b"])
    f.expect(bal >= -0.001, "activation: balance went negative (%.2f)" % bal)
    f.expect(len([p for p in payments(sid2) if p["days_added"] > 0]) == 1 and days_left(sid2) == 30,
             "activation from a balance that pays once: %d renewals, +%d days" % (len([p for p in payments(sid2) if p["days_added"] > 0]), days_left(sid2)))
    f.expect(_ledger_ok("sub_ledger", "subscriber_id", sid2), "activation: the customer's ledger chain is not consistent")
    # 3. two Renews from the customer's balance, balance for ONE
    sid3 = cust("ci3", expired=True, balance=500)
    together([lambda: send(admin_id(), "/subscribers/%d/renew" % sid3, dict(RENEW, from_balance="1"), op_token(admin_id()))] * 2)
    f.expect(len([p for p in payments(sid3) if p["days_added"] > 0]) == 1, "renew from balance: %d renewals for a balance that pays once" % len([p for p in payments(sid3) if p["days_added"] > 0]))
    f.expect(float(one("SELECT balance b FROM subscribers WHERE id=%s", (sid3,))["b"]) >= -0.001, "renew from balance: balance went negative")
    f.done()


@test("PAY.admin_opens_collect_form", "Administrator-only payment entry: the Administrator can OPEN the collection form (found in the browser check: it answered 403)")
def t_pay_collect_form():
    sid = cust("cf")
    r = client(admin_id()).get("/collect/%d" % sid)
    assert r.status_code == 200 and b"form_token" in r.data and b"op_key" in r.data, "the administrator's collection form answered HTTP %s" % r.status_code


@test("S4.activation_stale_form", "D2 / S4 (an Activation form that showed an old expiry is refused: renewed meanwhile; a fresh form still works; the page and script carry the field)")
def t_s4_act_stale():
    sid, col = cust("s4n"), mk_collector()
    uname = one("SELECT username u FROM subscribers WHERE id=%s", (sid,))["u"]
    seen_old = one("SELECT expiry_date e FROM subscribers WHERE id=%s", (sid,))["e"].isoformat()
    pay(col, sid, 500, uniq("s4nt"))                                            # a collection renews the customer while the Activation page is open
    form = {"username": uname, "plan_id": str(X["plan"]["id"]), "payment": "on", "method": "cash", "amount": "500"}
    send(admin_id(), "/subscribers/activate", dict(form, seen_expiry=seen_old), op_token(admin_id()))
    f = Failures()
    f.expect(renew_rows(sid) == 1 and days_left(sid) == 30, "the stale Activation form renewed again (%d renewals, +%d days)" % (renew_rows(sid), days_left(sid)))
    fresh = one("SELECT expiry_date e FROM subscribers WHERE id=%s", (sid,))["e"].isoformat()
    send(admin_id(), "/subscribers/activate", dict(form, seen_expiry=fresh), op_token(admin_id()))
    f.expect(renew_rows(sid) == 2, "an Activation from a fresh form was blocked (%d renewals)" % renew_rows(sid))
    page = client(admin_id()).get("/subscribers/activation?username=%s" % uname).get_data(as_text=True)
    js = open(os.path.join(ROOT, "panel", "static", "js", "activation.js"), encoding="utf-8").read()
    f.expect('name="seen_expiry"' in page, "the Activation page has no seen_expiry field")
    f.expect("act-seen" in js and "expiry_iso" in js, "activation.js does not fill seen_expiry when a customer is chosen")
    f.done()


# ============================================================================================ setup and runner
def setup():
    guard_env()
    import test_pages as T                       # noqa: E402 - sets up path, environment and the Windows shims
    import db                                    # noqa: E402
    guard_marker(db)
    conn = db.connect()
    ids = T.seed(conn)
    conn.commit()
    conn.close()
    import urllib.request
    urllib.request.urlopen = T.blocked           # no outside call, ever
    import app as A, core, mod_collect as C, mod_bksms as S, mod_bkash_report as R, bkash as B, mod_extras as XE, mod_accounting as AC
    app = A.app
    app.config["PROPAGATE_EXCEPTIONS"] = True
    import opkey_client
    app.test_client_class = opkey_client.OpKeyClient           # every POST carries a fresh request key, like a browser form
    X.update(app=app, db=db, core=core, C=C, S=S, R=R, B=B, X=XE, AC=AC, admin=ids["admin"])
    X["plan"] = one("SELECT * FROM plans WHERE name='home10'")
    X["reseller"] = one("SELECT id FROM panel_admins WHERE username='karim'")["id"]
    run("INSERT INTO settings (skey, svalue) VALUES ('bksms_on','1') ON DUPLICATE KEY UPDATE svalue='1'")
    # nothing may leave this machine: no router, no SMS, no gateway. Only the test's own tools may start (bash, the dump and load commands).
    real_run = subprocess.run

    def guarded(cmd, *a, **k):
        first = os.path.basename(str(cmd[0] if isinstance(cmd, (list, tuple)) else cmd))
        if first in ("bash", "wsl", "wsl.exe", "mariadb", "mariadb-dump", "mysql", "mysqldump") or first.lower().startswith("python"):
            return real_run(cmd, *a, **k)
        raise OSError("blocked in the money test (no processes except the test's own tools)")
    subprocess.run = guarded


def main(argv):
    only = None
    expect_baseline = "--expect-baseline" in argv
    repeat = 1
    if "--only" in argv:
        only = set(argv[argv.index("--only") + 1].split(","))
    if "--repeat" in argv:
        repeat = max(1, int(argv[argv.index("--repeat") + 1]))
    if "--list" in argv:
        for tid, fnd, kind, order, fn in sorted(TESTS, key=lambda t: (t[3], t[0])):
            print("%-28s %-8s %s" % (tid, kind, fnd))
        return 0
    setup()
    results = []
    for tid, findings, kind, order, fn in sorted(TESTS, key=lambda t: (t[3], t[0])):
        if only and tid not in only:
            continue
        status, why = "pass", ""
        for _ in range(repeat):
            try:
                fn()
            except NotRun as e:
                status, why = "notrun", str(e)
                break
            except AssertionError as e:
                status, why = "fail", str(e)
                break
            except Exception as e:  # noqa: BLE001 - an unexpected error is a failed test, with its text
                status, why = "fail", "ERROR %s: %s" % (type(e).__name__, str(e)[:240])
                if os.environ.get("MONEY_TRACE"):
                    traceback.print_exc()
                break
        results.append((tid, findings, kind, status, why))
        flag = {"pass": "PASS", "fail": "FAIL", "notrun": "NOT RUN"}[status]
        print("%-8s %-28s [%s] %s" % (flag, tid, kind, findings))
        if why:
            print("         " + why[:400])
    print("\n== %d test(s): %d passed, %d failed, %d not run" % (len(results), sum(1 for r in results if r[3] == "pass"),
                                                                   sum(1 for r in results if r[3] == "fail"), sum(1 for r in results if r[3] == "notrun")))
    if expect_baseline:
        wrong = [r for r in results if (r[2] == "defect" and r[3] != "fail") or (r[2] == "control" and r[3] != "pass")]
        for tid, _f, kind, status, _w in wrong:
            print("   UNEXPECTED for the known baseline: %s is a %s test and its result was %s" % (tid, kind, status))
        print("== baseline check: %s" % ("every defect test fails and every control test passes" if not wrong else "%d test(s) did not behave as expected" % len(wrong)))
        return 1 if wrong else 0
    return 0 if all(r[3] == "pass" for r in results) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
