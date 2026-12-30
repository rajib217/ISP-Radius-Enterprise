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
SOURCES = ("collector", "manual top-up", "bKash SMS", "admin SMS match", "portal checkout", "seller top-up checkout")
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
    if source == "admin SMS match":
        sid = cust("ta")
        run("INSERT IGNORE INTO sms_payments (trx_id, amount, status, subscriber_id, sms_text, paid_at) VALUES (%s,500,'unmatched',%s,'',NOW())", (trx, sid))
        smsid = one("SELECT id FROM sms_payments WHERE trx_id=%s", (trx,))["id"]
        uname = one("SELECT username u FROM subscribers WHERE id=%s", (sid,))["u"]
        client(admin_id()).post("/settings/bkash-sms/%d/apply" % smsid, data={"_csrf": "ci", "username": uname})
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


@test("A.pairs", "A1, A1b, A2, A3 (plan test A: all six entry points against each other, both orders)")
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
    assert r["status"] == "pending_reconciliation", "owner rule 2026-12-22: a payment bKash reports as paid with no TrxID must be kept as pending_reconciliation, not %r" % r["status"]
    assert not payments(sid) and days_left(sid) < 0, "the customer was renewed without a TrxID"
    # the customer stays expired by design now; move him out of the expired group so the next test (E11) is not disturbed by a
    # neighbouring expired username (its gap locks on radcheck made E11 time out when this test sorted next to it)
    run("UPDATE subscribers SET expiry_date = CURDATE() + INTERVAL 20 DAY WHERE id=%s", (sid,))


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
    client(admin_id()).post("/payments/%d/delete" % p["id"], data={"_csrf": "ci", "reason": "c1 test"})
    row = one("SELECT voided_at FROM payments WHERE id=%s", (p["id"],))
    still_there = bool(row) and row["voided_at"] is None          # a void marks the row: it only counts as gone when it is not live
    f = Failures()
    if not still_there:       # if it may be voided at all, everything it did must be undone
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
    client(admin_id()).post("/payments/%d/delete" % p["id"], data={"_csrf": "ci", "reason": "c2 test"})
    row = one("SELECT voided_at FROM payments WHERE id=%s", (p["id"],))
    gone = not row or row["voided_at"] is not None
    f = Failures()
    f.expect(not row or row["voided_at"] is not None, "the reseller customer's renewal was neither voided nor refused")
    if gone:
        f.expect(abs(balance_of("panel_admins", rid) - before) < 0.01, "payment gone but the reseller cost was not refunded (balance %.2f, was %.2f)" % (balance_of("panel_admins", rid), before))
        f.expect(not allq("SELECT 1 FROM payment_credits_live WHERE payment_id=%s", (p["id"],)), "payment gone but its profit rows are left behind")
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


@test("B3d.neighbour_deadlock", "B3d (collections of different customers with RADIUS rows: no deadlock reaches a user; NOT reproduced on the baseline in 6 pairs, nor in 24 pairs now; kept as a guard)", kind="control")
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
    for k in range(24):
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
    for rnd in range(10):                                     # ten rounds: a lock-order mistake shows up as a deadlock sooner or later
        res = together([give, give, admin_gives, admin_gives])
        total = balance_of("panel_admins", sid) + balance_of("panel_admins", child)
        assert not any(isinstance(r, str) for r in res), "round %d: a request failed with an error: %s" % (rnd, res)
        assert abs(total - 1000) < 0.01, "round %d: money was created or lost: seller + child = %.2f (should stay 1000)" % (rnd, total)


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


# the customer payment routes a reseller, sub-reseller or retailer may use for their own customers (owner, 2026-12-23); the rest stay Administrator-only
SELLER_ROUTES = {"renew", "activate", "mass-activate", "mass-payment", "bulk renew", "add balance", "charge paid"}     # "charges bulk paid" is the Accounting module's invoice tool: a seller never had it, still refused
SELLER_LABELS = ("reseller", "subreseller", "retailer")


@test("PAY.non_admin_denied", "Payment entry: collectors, staff and every other role are refused on every payment-entry route; resellers, sub-resellers and retailers are refused on the routes that record money received by the company (Payments > add, collect, bKash recharge, seller recharge); nothing is written")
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
            if label in SELLER_LABELS and rname_ in SELLER_ROUTES:
                continue                                    # allowed for their own customers: PAY.sellers_allowed
            before = _money_state()
            code = call(client(uid))
            after = _money_state()
            f.expect(code == 403, "%s on '%s': HTTP %s (should be 403)" % (label, rname_, code))
            f.expect(before == after, "%s on '%s': money tables changed" % (label, rname_))
    f.done()


@test("PAY.sellers_allowed", "Payment entry: a reseller, sub-reseller and retailer can record a payment for their OWN customer on every customer payment route (renew, activate, mass activate, mass payment, bulk renew, add balance, charge paid); not for another seller's customer; the invoice bulk tool stays refused", kind="control")
def t_pay_sellers():
    f = Failures()
    rid, rname = mk_reseller(5000)
    sr = run("INSERT INTO panel_admins (username, full_name, password_hash, role, parent_id, balance, created_by) VALUES (%s,%s,'x','subreseller',%s,3000,%s)",
             (uniq("sr"), "sr", rid, rname))
    srname = one("SELECT username u FROM panel_admins WHERE id=%s", (sr,))["u"]
    rt = run("INSERT INTO panel_admins (username, full_name, password_hash, role, parent_id, balance, created_by) VALUES (%s,%s,'x','retailer',%s,3000,%s)",
             (uniq("rt"), "rt", sr, srname))
    rtname = one("SELECT username u FROM panel_admins WHERE id=%s", (rt,))["u"]
    for uid_ in (sr, rt):                                   # the package must be theirs to sell (a permission the panel always had)
        run("INSERT INTO user_plans (user_id, plan_id, price, sub_profit, subreseller_profit) VALUES (%s,%s,%s,%s,0)", (uid_, X["plan"]["id"], 400, 50))
    for label, uid, owner in (("reseller", rid, rname), ("subreseller", sr, srname), ("retailer", rt, rtname)):
        for rname_, call in _entry_routes(owner):
            if rname_ not in SELLER_ROUTES:
                continue
            before = _money_state()
            code = call(client(uid))
            after = _money_state()
            f.expect(code in (200, 302), "%s on '%s': HTTP %s (should work for their own customer)" % (label, rname_, code))
            f.expect(before != after, "%s on '%s': nothing was recorded" % (label, rname_))
    # not another seller's customer: nothing recorded
    other_id, other_name = mk_reseller(5000)
    for rname_, call in _entry_routes(other_name):
        if rname_ not in SELLER_ROUTES:
            continue
        before = _money_state()
        call(client(rid))
        f.expect(before == _money_state(), "a reseller changed money for another reseller's customer on '%s'" % rname_)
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


@test("PAY.switched_profile", "Payment entry: a switched profile counts as the account switched into and never gains administrator rights (the Administrator-only routes stay refused)", kind="control")
def t_pay_switched():
    rid, rname = mk_reseller(5000)
    f = Failures()
    for label, real in (("administrator switched into a reseller", admin_id()), ("staff switched into a reseller", one("SELECT id FROM panel_admins WHERE role NOT IN ('admin','reseller','subreseller','retailer','collector') LIMIT 1")["id"])):
        c = client(rid)
        with c.session_transaction() as sess:
            sess["real_uid"] = real
        for name_, call in [r for r in _entry_routes(rname) if r[0] not in SELLER_ROUTES]:        # a switched reseller may do what the reseller may, not more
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


# ============================================================================================ S5: the TrxID registry (tests first)
# These tests describe the behaviour of docs/S5_TRXID_REGISTRY_PLAN.md and are RED on the code without the registry. The interfaces
# they rely on, besides the six entry points that exist today, are: table trx_claims(trx_norm, source, source_id, state), the settings
# keys trx_backfill_<table> (the highest source id the backfill has looked at), and the read-only report deploy/scan-trx-backfill.sql
# (three SELECTs: collisions, claim owners, malformed). They have NOT yet been run against an implementation.
CLAIM_SOURCE = {"collector": "collection", "manual top-up": "topup", "seller top-up checkout": "topup", "bKash SMS": "sms",
                "admin SMS match": "sms", "portal checkout": "portal"}


def claim_of(trx):
    try:
        return one("SELECT * FROM trx_claims WHERE trx_norm=%s", (trx,))
    except Exception:                                   # the table does not exist yet
        return None


def booked_rows(trx):
    """Every booking of this TrxID in the four source tables: [(table, id)]."""
    out = []
    for table, cond in (("collections", "status='posted'"), ("topups", "status='completed'"), ("portal_payments", "status='completed'"),
                        ("sms_payments", "status IN ('renewed','balance')")):
        out += [(table, r["id"]) for r in allq("SELECT id FROM %s WHERE trx_id=%%s AND %s" % (table, cond), (trx,))]
    return out


def attempt(source, trx, sid=None, owner="admin", reseller=None):
    """One booking attempt through one entry point. A refusal is a normal answer; only an error that would reach a user is returned
    (as text), so a test can say 'no error reached a request'. sid: an existing customer (None = a new one of `owner`)."""
    app, core, B, S = X["app"], X["core"], X["B"], X["S"]
    reseller = reseller or X["reseller"]
    try:
        if source == "collector":
            sid = sid or cust("ta", created_by=owner)
            pay(mk_collector(), sid, 500, uniq("tok"), method="bkash", trx_id=trx)
        elif source == "manual top-up":
            client(admin_id()).post("/bkash-payments/add", data={"_csrf": "ci", "user_id": str(reseller), "trx_id": trx, "amount": "500"})
        elif source == "bKash SMS":
            sid = sid or cust("ta", created_by=owner)
            with app.test_request_context("/"):
                code = core.sub_code(sid)
                S.ingest("You have received payment Tk 500.00 from 01999000111. Ref %s. Fee Tk 0.00. Balance Tk 9,000.00. TrxID %s at 22/11/2026 11:07"
                         % (code, trx), "bKash", "phone")
        elif source == "admin SMS match":
            sid = sid or cust("ta", created_by=owner)
            run("INSERT IGNORE INTO sms_payments (trx_id, amount, status, subscriber_id, sms_text, paid_at) VALUES (%s,500,'unmatched',%s,'',NOW())", (trx, sid))
            smsid = one("SELECT id FROM sms_payments WHERE trx_id=%s", (trx,))["id"]
            uname = one("SELECT username u FROM subscribers WHERE id=%s", (sid,))["u"]
            client(admin_id()).post("/settings/bkash-sms/%d/apply" % smsid, data={"_csrf": "ci", "username": uname})
        elif source == "portal checkout":
            sid = sid or cust("ta", created_by=owner)
            pid = run("INSERT INTO portal_payments (subscriber_id, amount, fee, days, token, payment_id) VALUES (%s,500,0,30,%s,%s)", (sid, uniq("pt"), uniq("PAY")))
            with app.test_request_context("/"):
                B.settle_portal(core.q("SELECT * FROM portal_payments WHERE id=%s", (pid,), one=True), {"trxID": trx, "amount": "500.00"})
        elif source == "seller top-up checkout":
            tid = run("INSERT INTO topups (user_id, amount, fee, token, payment_id) VALUES (%s,500,0,%s,%s)", (reseller, uniq("tt"), uniq("PAY")))
            with app.test_request_context("/"):
                B.settle_topup(core.q("SELECT * FROM topups WHERE id=%s", (tid,), one=True), {"trxID": trx, "amount": "500.00"})
        else:
            raise ValueError(source)
        return None
    except Exception as e:  # noqa: BLE001
        return "EXC %s: %s" % (type(e).__name__, str(e)[:160])


def _make_path_test(path):
    def t():
        f = Failures()
        trx = new_trx()
        err = attempt(path, trx)
        f.expect(err is None, "%s: an error reached the request: %s" % (path, err))
        rows = booked_rows(trx)
        f.expect(len(rows) == 1, "%s booked %d times (should be once): %s" % (path, len(rows), rows))
        c = claim_of(trx)
        f.expect(c is not None, "%s left no claim in trx_claims" % path)
        if c and rows:
            f.expect(c["source"] == CLAIM_SOURCE[path] and c["source_id"] == rows[0][1] and c["state"] == "booked",
                     "%s: the claim says %s #%s %s (should be %s #%s booked)" % (path, c["source"], c["source_id"], c["state"], CLAIM_SOURCE[path], rows[0][1]))
        for other in SOURCES:
            if other == path:
                continue
            before = _money_state()
            claim_before = claim_of(trx)
            err = attempt(other, trx)
            after = _money_state()
            f.expect(err is None, "%s after %s: an error reached the request: %s" % (other, path, err))
            f.expect(len(booked_rows(trx)) == 1, "%s booked the TrxID again after %s (%d bookings)" % (other, path, len(booked_rows(trx))))
            f.expect(claim_of(trx) == claim_before, "%s changed the claim made by %s" % (other, path))
            # a refusal writes nothing at all: the only change allowed is the customer row each attempt creates for itself
            moved = [i for i, (b, a) in enumerate(zip(before, after)) if b != a and i != 3]       # column 3 = top-up rows: the attempt makes its own pending one
            f.expect(not moved, "%s after %s wrote money records (columns %s)" % (other, path, moved))
        f.done()
    return t


for _p in SOURCES:
    test("S5.path_" + _p.replace(" ", "_").replace("-", "_"), "A1, A1b, A2 (entry point '%s': claim written, every other entry point refused, nothing written)" % _p)(_make_path_test(_p))


@test("S5.concurrent_pairs", "A2 (the same TrxID through two entry points at the same moment, both orders, repeated: exactly one booking, no error)")
def t_s5_concurrent():
    f = Failures()
    pairs = [("collector", "bKash SMS"), ("collector", "portal checkout"), ("bKash SMS", "portal checkout"), ("manual top-up", "seller top-up checkout"),
             ("collector", "manual top-up"), ("admin SMS match", "collector"), ("admin SMS match", "bKash SMS"), ("portal checkout", "seller top-up checkout")]
    for a, b in pairs:
        for rep in range(3):
            trx = new_trx()
            order = (a, b) if rep % 2 == 0 else (b, a)
            res = together([lambda s=order[0]: attempt(s, trx), lambda s=order[1]: attempt(s, trx)])
            n = len(booked_rows(trx))
            f.expect(n == 1, "%s + %s (run %d): booked %d times" % (a, b, rep, n))
            f.expect(not any(r for r in res), "%s + %s (run %d): an error reached a request: %s" % (a, b, rep, res))
            c = claim_of(trx)
            f.expect(c is not None and c["trx_norm"] == trx, "%s + %s (run %d): no claim" % (a, b, rep))
    f.done()


@test("S5.three_at_once_first_fails", "A2 / plan test E (three requests, one TrxID; the collector books, waits, then fails: exactly one of the others wins, and the failed one leaves no booking and no claim)")
def t_s5_three():
    C = X["C"]
    f = Failures()
    for rep in range(3):
        trx = new_trx()
        keep = C.post

        def failing_post(*a, **k):
            keep(*a, **k)                                      # the collection and (with the registry) its claim are written ...
            time.sleep(0.6)                                    # ... the SMS and the portal answer arrive and have to wait for the TrxID ...
            raise RuntimeError("forced failure after the booking steps")     # ... and then the collector fails: everything it wrote is rolled back
        C.post = failing_post
        try:
            res = together([lambda: attempt("collector", trx), lambda: (time.sleep(0.2), attempt("bKash SMS", trx))[1],
                            lambda: (time.sleep(0.2), attempt("portal checkout", trx))[1]])
        finally:
            C.post = keep
        rows = booked_rows(trx)
        c = claim_of(trx)
        f.expect(len(rows) == 1 and rows[0][0] != "collections", "run %d: bookings %s, answers %s (exactly one booking, and not the failed collector's)" % (rep, rows, res))
        f.expect(c is not None and len(rows) == 1 and c["source_id"] == rows[0][1] and c["source"] != "collection",
                 "run %d: the claim %s does not belong to the booking that won %s" % (rep, c and (c["source"], c["source_id"]), rows))
        f.expect(res[1] is None and res[2] is None or len(rows) == 1, "run %d: an error reached the SMS or the portal request: %s" % (rep, res))
    f.done()


@test("S5.refusal_leaves_nothing", "A1 (a refused attempt writes no payment, ledger, receipt, request key or claim)")
def t_s5_refusal():
    f = Failures()
    trx = new_trx()
    attempt("collector", trx)
    f.expect(claim_of(trx) is not None, "the booked TrxID has no claim")
    for other in ("portal checkout", "bKash SMS", "manual top-up", "seller top-up checkout", "admin SMS match"):
        keys = one("SELECT COUNT(*) c FROM op_requests")["c"]
        try:
            claims = one("SELECT COUNT(*) c FROM trx_claims")["c"]
        except Exception:
            claims = None
        before_pay, before_led = one("SELECT COUNT(*) c FROM payments")["c"], one("SELECT COUNT(*) c FROM user_ledger")["c"] + one("SELECT COUNT(*) c FROM sub_ledger")["c"]
        attempt(other, trx)
        f.expect(len(booked_rows(trx)) == 1, "%s booked again" % other)
        f.expect(one("SELECT COUNT(*) c FROM payments")["c"] == before_pay, "%s wrote a payment" % other)
        f.expect(one("SELECT COUNT(*) c FROM user_ledger")["c"] + one("SELECT COUNT(*) c FROM sub_ledger")["c"] == before_led, "%s wrote a ledger line" % other)
        f.expect(claims is not None and one("SELECT COUNT(*) c FROM trx_claims")["c"] == claims, "%s left a claim behind (or there is no claim table)" % other)
        f.expect(one("SELECT COUNT(*) c FROM op_requests")["c"] == keys, "%s left a request key behind" % other)
    f.done()


@test("S5.normalised", "U-02 (one canonical form: case, spaces and a trailing newline are the same TrxID; anything else is refused; already true today for the manual entry points and must stay true)", kind="control")
def t_s5_norm():
    f = Failures()
    trx = new_trx()
    attempt("collector", trx.lower())
    f.expect(len(booked_rows(trx)) == 1, "the lower-case TrxID was not booked as %s" % trx)
    for variant in (" %s " % trx.lower(), trx.lower() + "\n", "\t" + trx):
        before = len(booked_rows(trx))
        for src in ("manual top-up",):
            attempt(src, variant)
        f.expect(len(booked_rows(trx)) == before and len(booked_rows(trx.strip().upper())) == 1, "the variant %r booked the TrxID again" % variant)
    for bad in ("AB-12345678", "AB 12345678", "A" * 33, "ÄÖÜ12345"):
        n = one("SELECT COUNT(*) c FROM topups WHERE status='completed'")["c"]
        attempt("manual top-up", bad)
        f.expect(one("SELECT COUNT(*) c FROM topups WHERE status='completed'")["c"] == n, "the unusable TrxID %r was booked by the manual recharge" % bad)
    f.done()


@test("S5.gateway_bad_trxid", "E16 / owner rule 2026-12-22 (the gateway says paid but the TrxID is missing or unusable: the payment is kept as 'pending_reconciliation' with the gateway's original answer; no renewal, no balance, no claim; it cannot be booked again without a check)")
def t_s5_gateway():
    import json
    app, core, B = X["app"], X["core"], X["B"]
    f = Failures()
    for bad in ("", "   ", "AB-12345678", "A" * 33, None):
        sid = cust("gw")
        sbal = float(one("SELECT balance b FROM subscribers WHERE id=%s", (sid,))["b"])
        rbal = balance_of("panel_admins", X["reseller"])
        pid = run("INSERT INTO portal_payments (subscriber_id, amount, fee, days, token, payment_id) VALUES (%s,500,0,30,%s,%s)", (sid, uniq("pt"), uniq("PAY")))
        tid = run("INSERT INTO topups (user_id, amount, fee, token, payment_id) VALUES (%s,500,0,%s,%s)", (X["reseller"], uniq("tt"), uniq("PAY")))
        data = {"amount": "500.00", "transactionStatus": "Completed", "paymentID": "ORIG-%d" % pid} if bad is None else \
               {"trxID": bad, "amount": "500.00", "transactionStatus": "Completed", "paymentID": "ORIG-%d" % pid}
        claims0 = one("SELECT COUNT(*) c FROM trx_claims")["c"]
        with app.test_request_context("/"):
            B.settle_portal(core.q("SELECT * FROM portal_payments WHERE id=%s", (pid,), one=True), data)
            B.settle_topup(core.q("SELECT * FROM topups WHERE id=%s", (tid,), one=True), data)
        label = "answer %r" % (bad,)
        pr, tr = one("SELECT status FROM portal_payments WHERE id=%s", (pid,)), one("SELECT status FROM topups WHERE id=%s", (tid,))
        f.expect(pr["status"] == "pending_reconciliation" and tr["status"] == "pending_reconciliation",
                 "%s: portal row is %r and top-up row is %r (both must be pending_reconciliation: neither booked nor failed)" % (label, pr["status"], tr["status"]))
        f.expect(not payments(sid) and abs(float(one("SELECT balance b FROM subscribers WHERE id=%s", (sid,))["b"]) - sbal) < 0.001, "%s: the customer was renewed or credited" % label)
        f.expect(abs(balance_of("panel_admins", X["reseller"]) - rbal) < 0.001, "%s: the reseller's balance changed" % label)
        f.expect(one("SELECT COUNT(*) c FROM trx_claims")["c"] == claims0, "%s: a claim was made" % label)
        for flow, rid in (("portal", pid), ("topup", tid)):
            logs = allq("SELECT response FROM gateway_logs WHERE flow=%s AND ref_id=%s", (flow, rid))
            f.expect(any("ORIG-%d" % pid in (r["response"] or "") and "500.00" in (r["response"] or "") for r in logs),
                     "%s: the gateway's original answer for the %s row was not kept in gateway_logs" % (label, flow))
        # the same row, answered again later with a perfectly good TrxID: still not booked by itself
        good = new_trx()
        with app.test_request_context("/"):
            B.settle_portal(core.q("SELECT * FROM portal_payments WHERE id=%s", (pid,), one=True), dict(data, trxID=good))
            B.settle_topup(core.q("SELECT * FROM topups WHERE id=%s", (tid,), one=True), dict(data, trxID=good))
        f.expect(not payments(sid) and not booked_rows(good), "%s: a later answer with a good TrxID booked the payment without anyone checking it" % label)
        f.expect(one("SELECT status FROM portal_payments WHERE id=%s", (pid,))["status"] == "pending_reconciliation", "%s: the row left pending_reconciliation by itself" % label)
    f.done()


@test("S5.sms_states_hold_no_claim", "A4 (an SMS row that is ignored, unmatched or still working booked no money: it blocks nobody and holds no claim)")
def t_s5_sms_states():
    f = Failures()
    rows = {}
    for state in ("ignored", "unmatched", "working"):
        trx = new_trx()
        rows[state] = trx
        run("INSERT INTO sms_payments (trx_id, amount, status, sms_text, paid_at) VALUES (%s,500,%s,'',NOW())", (trx, state))
        f.expect(claim_of(trx) is None, "an SMS row in state %s already holds a claim" % state)
    for state, trx in rows.items():
        sid = cust("ss")
        pay(mk_collector(), sid, 500, uniq("sst"), method="bkash", trx_id=trx)
        f.expect(len(posted(sid)) == 1, "a collector could not book the TrxID of an SMS that was %s" % state)
    # the same SMS arriving twice is booked once, and an administrator can still book an unmatched one
    trx = new_trx()
    attempt("bKash SMS", trx)
    attempt("bKash SMS", trx)
    f.expect(len(booked_rows(trx)) == 1, "the same SMS twice booked %d times" % len(booked_rows(trx)))
    trx2 = new_trx()
    run("INSERT INTO sms_payments (trx_id, amount, status, sms_text, paid_at) VALUES (%s,500,'unmatched','',NOW())", (trx2,))
    attempt("admin SMS match", trx2)
    f.expect(len(booked_rows(trx2)) == 1, "an administrator could not book an unmatched SMS")
    f.done()


def plant(table, trx, state="booked", created="2026-01-01 10:00:00", uname=None):
    """A historic row as old code left it: booked (or not) with a TrxID and NO claim. Returns the new row id."""
    sid = cust("hist")
    if table == "collections":
        return run("INSERT INTO collections (receipt_no, subscriber_id, username, collector_id, amount, method, trx_id, status, created_at) "
                   "VALUES (%s,%s,'x',%s,500,'bkash',%s,%s,%s)", (uniq("CR-H"), sid, admin_id(), trx, "posted" if state == "booked" else "void", created))
    if table == "topups":
        return run("INSERT INTO topups (user_id, amount, fee, token, payment_id, trx_id, status, created_at) VALUES (%s,500,0,%s,%s,%s,%s,%s)",
                   (X["reseller"], uniq("tt"), uniq("PAY"), trx, "completed" if state == "booked" else "pending", created))
    if table == "portal_payments":
        return run("INSERT INTO portal_payments (subscriber_id, amount, fee, days, token, payment_id, trx_id, status, created_at) VALUES (%s,500,0,30,%s,%s,%s,%s,%s)",
                   (sid, uniq("pt"), uniq("PAY"), trx, "completed" if state == "booked" else "pending", created))
    if table == "sms_payments":
        return run("INSERT INTO sms_payments (trx_id, amount, status, sms_text, paid_at, subscriber_id, created_at) VALUES (%s,500,%s,'',NOW(),%s,%s)",
                   (trx, "renewed" if state == "booked" else "ignored", sid, created))
    raise ValueError(table)


def apply_schema_file():
    """Apply sql/panel_schema.sql to the disposable database the way install, update and restore do."""
    load = _cmd("RACE_LOAD_CMD")
    with open(os.path.join(ROOT, "sql", "panel_schema.sql"), "rb") as fh:
        r = subprocess.run(load, input=fh.read(), stderr=subprocess.PIPE, timeout=300)
    if r.returncode != 0:
        raise NotRun("the schema could not be applied: %s" % r.stderr.decode("utf-8", "replace")[:200])


LEGACY = ("collections", "topups", "portal_payments", "sms_payments")


def _legacy_checksum():
    out = []
    for t in LEGACY + ("payments", "sub_ledger", "user_ledger"):
        out.append(one("SELECT COUNT(*) c, COALESCE(SUM(CRC32(CONCAT_WS('|', id)) ), 0) h FROM %s" % t))
    for t, col in (("collections", "status"), ("topups", "status"), ("portal_payments", "status"), ("sms_payments", "status")):
        out.append(allq("SELECT %s, trx_id FROM %s ORDER BY id" % (col, t)))
    return str(out)


def _scan_statements():
    path = os.path.join(ROOT, "deploy", "scan-trx-backfill.sql")
    if not os.path.isfile(path):
        raise AssertionError("deploy/scan-trx-backfill.sql (the collision, claim-owner and malformed-TrxID report) does not exist")
    text = open(path, encoding="utf-8").read()
    code = re.sub(r"--[^\n]*", "", text)
    stmts = [x.strip() for x in code.split(";") if x.strip()]
    words = set(re.findall(r"[A-Za-z_]+", code.upper()))
    bad = words & {"INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "CREATE", "TRUNCATE", "REPLACE", "GRANT", "CALL"}
    assert not bad and len(stmts) == 3 and all(x.upper().startswith(("SELECT", "(SELECT")) for x in stmts), \
        "the report must be three read-only SELECTs (collisions; claim owners; malformed or empty TrxIDs); found %d statements, write words %s" % (len(stmts), sorted(bad))
    return stmts


@test("S5.backfill_collisions", "A1 / plan 2.5 (a TrxID booked twice in the past: the oldest booking owns the claim, nothing is changed, and the others are REPORTED, never dropped silently)", order=120, kind="control")
def t_s5_backfill():
    f = Failures()
    dup, solo, odd = "HIST%06d" % int(time.time() % 1000000), "SOLO%06d" % int(time.time() % 1000000), "ODD-%d" % int(time.time() % 100000)
    ids = {}
    ids["collections"] = plant("collections", dup, created="2026-01-01 10:00:00")          # the oldest: owns the claim
    ids["topups"] = plant("topups", dup, created="2026-01-02 10:00:00")
    ids["portal_payments"] = plant("portal_payments", dup, created="2026-01-03 10:00:00")
    ids["sms_payments"] = plant("sms_payments", dup, created="2026-01-04 10:00:00")
    plant("topups", solo, created="2026-02-01 10:00:00")
    pend, igno = "PEND%06d" % int(time.time() % 1000000), "IGNO%06d" % int(time.time() % 1000000)
    plant("portal_payments", pend, state="not booked")                                          # pending: never claimed
    plant("sms_payments", igno, state="not booked")                                             # ignored: never claimed
    voided = "VOID%06d" % int(time.time() % 1000000)
    plant("collections", voided, state="void")                                          # a voided receipt: not claimed
    plant("topups", odd, created="2026-02-02 10:00:00")                                  # malformed: reported
    before = _legacy_checksum()
    for _ in range(3):
        apply_schema_file()                                                              # idempotent: three times
    f.expect(before == _legacy_checksum(), "the backfill changed or deleted a historic financial record")
    c = claim_of(dup)
    f.expect(c is not None and c["source"] == "collection" and c["source_id"] == ids["collections"], "the oldest booking does not own the claim: %r" % (c,))
    f.expect(claim_of(solo) is not None, "a TrxID booked once has no claim")
    f.expect(claim_of(odd) is None, "a malformed TrxID got a claim")
    f.expect(claim_of(voided) is None and claim_of(pend) is None and claim_of(igno) is None, "a voided, pending or ignored row got a claim")
    stmts = _scan_statements()
    collisions, owners, malformed = (allq(x) for x in stmts)
    hit = [r for r in collisions if dup in [str(v) for v in r.values()]]
    f.expect(len(hit) == 1, "the collision report does not list %s exactly once (%d rows)" % (dup, len(hit)))
    if hit:
        txt = " ".join(str(v) for v in hit[0].values())
        f.expect(all(t in txt for t in LEGACY), "the collision report does not name all four tables: %s" % txt)
    f.expect(any(dup in [str(v) for v in r.values()] for r in owners), "the claim-owner list does not show the owner of %s" % dup)
    f.expect(any(odd in [str(v) for v in r.values()] for r in malformed), "the malformed list does not show %s" % odd)
    # nothing is dropped silently: every valid booked TrxID is a claim owner or is named in the collision report
    valid = []
    for tbl, cond in (("topups", "status='completed'"), ("collections", "status='posted'"), ("portal_payments", "status='completed'"), ("sms_payments", "status IN ('renewed','balance')")):
        valid += allq("SELECT trx_id FROM %s WHERE %s AND trx_id REGEXP '^[A-Za-z0-9]{6,32}$'" % (tbl, cond))
    missing = [r["trx_id"] for r in valid if claim_of(r["trx_id"].upper()) is None]
    f.expect(not missing, "booked TrxIDs without a claim and without a report line: %s" % missing[:5])
    f.done()


@test("S5.backfill_incremental", "plan 2.5 (the backfill looks only at rows added since its last run; a restore or a missing table rebuilds from scratch)", order=121, kind="control")
def t_s5_incremental():
    f = Failures()
    t1 = "INC1%06d" % int(time.time() % 1000000)
    apply_schema_file()
    if claim_of("NONE") is None and not one("SELECT COUNT(*) c FROM information_schema.tables WHERE table_schema=DATABASE() AND table_name='trx_claims'")["c"]:
        raise AssertionError("there is no trx_claims table after the schema was applied")
    mark_row = one("SELECT svalue v FROM settings WHERE skey='trx_backfill_topups'")
    mx = one("SELECT COALESCE(MAX(id),0) m FROM topups")["m"]
    f.expect(mark_row is not None and int(mark_row["v"]) == int(mx), "the backfill did not record how far it has looked (settings trx_backfill_topups = %r, highest id %s)" % (mark_row, mx))
    # an old row that already has a claim: the claim is removed by hand; a re-run must NOT bring it back (the old rows are not scanned again)
    old = plant("topups", t1, created="2026-03-01 10:00:00")
    apply_schema_file()
    f.expect(claim_of(t1) is not None, "a row added since the last run was not claimed")
    run("DELETE FROM trx_claims WHERE trx_norm=%s", (t1,))
    apply_schema_file()
    f.expect(claim_of(t1) is None, "an old row was scanned again by the backfill (the full scan ran again)")
    # a row added after that is picked up
    t2 = "INC2%06d" % int(time.time() % 1000000)
    plant("topups", t2, created="2026-03-02 10:00:00")
    apply_schema_file()
    f.expect(claim_of(t2) is not None, "the next new row was not claimed")
    # no claims table and no marks (a database from before the registry, or a damaged one): everything is rebuilt
    run("DROP TABLE trx_claims")
    run("DELETE FROM settings WHERE skey LIKE 'trx_backfill_%%'")
    apply_schema_file()
    f.expect(claim_of(t1) is not None and claim_of(t2) is not None, "a missing registry was not rebuilt from the four tables")
    f.done()


@test("S5.restore_rebuilds", "plan 2.5 / E25 (after a restore of an older backup the registry matches the restored tables: no claim for a lost booking, a claim for every surviving one)", order=122)
def t_s5_restore():
    f = Failures()
    kept = new_trx()
    attempt("collector", kept)
    name = _raw_dump_gz("manual")
    lost = new_trx()
    attempt("collector", lost)
    f.expect(claim_of(lost) is not None, "setup: the booking made after the backup has no claim")
    _job_restore(name)
    f.expect(claim_of(lost) is None, "the registry still holds a claim for a booking the restore removed")
    f.expect(claim_of(kept) is not None, "the registry lost the claim of a booking that survived the restore")
    err = attempt("collector", lost)
    f.expect(err is None and len(booked_rows(lost)) == 1, "the TrxID of the lost booking cannot be booked again after the restore")
    f.done()


@test("S5.lock_order_all_paths", "B6 (every pair of the six entry points, on the SAME customer and the same reseller, the same TrxID and different TrxIDs: no deadlock reaches a request, never two bookings of one TrxID, ledgers consistent)", order=123)
def t_s5_lock_order():
    f = Failures()
    runs = 0
    for i, a in enumerate(SOURCES):
        for b in SOURCES[i:]:
            for same_trx in (True, False):
                rid, rname = mk_reseller(100000)
                sid = cust("lo", created_by=rname)
                ta, tb = new_trx(), None
                tb = ta if same_trx else new_trx()
                res = together([lambda: attempt(a, ta, sid=sid, owner=rname, reseller=rid), lambda: attempt(b, tb, sid=sid, owner=rname, reseller=rid)])
                runs += 1
                label = "%s + %s (%s TrxID)" % (a, b, "same" if same_trx else "different")
                f.expect(not any(res), "%s: an error reached a request: %s" % (label, res))
                if same_trx:
                    f.expect(len(booked_rows(ta)) <= 1, "%s: the TrxID was booked %d times" % (label, len(booked_rows(ta))))
                f.expect(_ledger_ok("user_ledger", "user_id", rid) and _ledger_ok("sub_ledger", "subscriber_id", sid), "%s: a ledger chain is not consistent" % label)
    assert runs >= 40
    f.done()


@test("S5.legacy_rows_block", "plan 2.3 step 4 (a booking left by old code, with a TrxID and no claim, still blocks every entry point)")
def t_s5_legacy():
    f = Failures()
    for table in LEGACY:
        trx = new_trx()
        plant(table, trx)
        for src in SOURCES:
            before = len(booked_rows(trx))
            err = attempt(src, trx)
            f.expect(err is None, "%s against an old %s row: an error reached the request: %s" % (src, table, err))
            f.expect(len(booked_rows(trx)) == before, "%s booked a TrxID that an old %s row already holds" % (src, table))
    f.done()


# ---- S5 step 2: the claim primitive (core.norm_trx, core.claim_trx) and the table. The six entry points are NOT wired yet.
def _claim(trx, source, sid, commit=True):
    """claim_trx inside its own request context (= its own transaction). Returns 'ok' or the refusal text."""
    core = X["core"]
    with X["app"].test_request_context("/"):
        try:
            core.claim_trx(trx, source, sid, 500)
            if commit:
                core.commit()
            return "ok"
        except core.TrxRefused as e:
            core.get_db().rollback()
            return "refused: %s" % e


@test("S5.norm_trx", "U-02 (one canonical form, one rule: strip, upper-case, 6-32 ASCII letters and digits; anything else is not a TrxID)", kind="control")
def t_s5_norm_fn():
    core = X["core"]
    f = Failures()
    for raw, want in (("abc12345", "ABC12345"), ("  AbC12345\n", "ABC12345"), ("\tTX9988776655", "TX9988776655"), ("A" * 32, "A" * 32), ("123456", "123456")):
        f.expect(core.norm_trx(raw) == want, "norm_trx(%r) = %r (should be %r)" % (raw, core.norm_trx(raw), want))
    for bad in ("", "   ", None, "AB123", "A" * 33, "AB-12345678", "AB 12345678", "AB_12345678", "straße12", "١٢٣٤٥٦٧٨", "ÄÖÜ12345", 12345):
        f.expect(core.norm_trx(bad) is None, "norm_trx(%r) = %r (should be None)" % (bad, core.norm_trx(bad)))
    f.done()


@test("S5.claim_basics", "A1 (a claim is written once; the same booking may repeat it; another booking, any spelling of the same TrxID, or an unusable TrxID is refused)", kind="control")
def t_s5_claim_basics():
    f = Failures()
    trx = new_trx()
    f.expect(_claim(trx, "collection", 11) == "ok", "the first claim was refused")
    f.expect(_claim(trx, "collection", 11) == "ok", "the same booking repeating its claim was refused")
    r = _claim(trx, "portal", 12)
    f.expect(r.startswith("refused"), "another booking claimed a TrxID that is taken: %s" % r)
    f.expect(_claim(" " + trx.lower() + "\n", "topup", 13).startswith("refused"), "another spelling of the same TrxID was accepted")
    f.expect(_claim("AB-123456789", "sms", 14).startswith("refused") and _claim("", "sms", 15).startswith("refused"), "an unusable TrxID was accepted")
    rows = allq("SELECT source, source_id, state FROM trx_claims WHERE trx_norm=%s", (trx,))
    f.expect(len(rows) == 1 and rows[0]["source"] == "collection" and rows[0]["source_id"] == 11 and rows[0]["state"] == "booked", "the table holds %s" % rows)
    f.expect(one("SELECT COUNT(*) c FROM trx_claims WHERE trx_norm LIKE 'TX%%' AND trx_norm NOT REGEXP '^[A-Z0-9]{6,32}$'")["c"] == 0, "the table holds a TrxID that is not in canonical form")
    f.done()


@test("S5.claim_database_unique", "A1 (the database itself refuses two rows for one TrxID, whatever the code does)", kind="control")
def t_s5_claim_unique():
    import pymysql
    trx = new_trx()
    run("INSERT INTO trx_claims (trx_norm, source, source_id) VALUES (%s,'collection',1)", (trx,))
    try:
        run("INSERT INTO trx_claims (trx_norm, source, source_id) VALUES (%s,'portal',2)", (trx,))
    except pymysql.err.IntegrityError:
        return
    raise AssertionError("the database accepted a second row for one TrxID")


@test("S5.claim_atomic_concurrent", "A2 (eight requests claim one TrxID at the same moment, each holding its transaction open: exactly one wins, the others wait and are refused; repeated)", kind="control")
def t_s5_claim_race():
    core = X["core"]
    f = Failures()
    for rep in range(4):
        trx = new_trx()

        def one_claim(i):
            with X["app"].test_request_context("/"):
                try:
                    core.claim_trx(trx, "collection", 1000 + i, 500)
                    time.sleep(0.3)                          # still inside the transaction: the others must wait for the commit
                    core.commit()
                    return "ok"
                except core.TrxRefused:
                    core.get_db().rollback()
                    return "refused"
                except Exception as e:  # noqa: BLE001
                    return "EXC %s: %s" % (type(e).__name__, str(e)[:100])
        res = together([lambda i=i: one_claim(i) for i in range(8)])
        f.expect(res.count("ok") == 1 and res.count("refused") == 7, "run %d: answers %s (one ok and seven refused)" % (rep, res))
        f.expect(one("SELECT COUNT(*) c FROM trx_claims WHERE trx_norm=%s", (trx,))["c"] == 1, "run %d: the table does not hold exactly one claim" % rep)
    f.done()


@test("S5.claim_rollback_releases", "plan test E (a claim lives and dies with its transaction: a rolled-back claim leaves nothing, and the request that was waiting for it wins)", kind="control")
def t_s5_claim_rollback():
    core = X["core"]
    f = Failures()
    trx = new_trx()

    def failing():
        with X["app"].test_request_context("/"):
            core.claim_trx(trx, "collection", 21, 500)
            time.sleep(0.5)
            core.get_db().rollback()                          # the booking failed after the claim
            return "rolled back"

    def waiting():
        time.sleep(0.15)
        return _claim(trx, "sms", 22)
    res = together([failing, waiting])
    f.expect(res == ["rolled back", "ok"], "answers %s (the waiting request must win after the first one rolled back)" % res)
    rows = allq("SELECT source, source_id FROM trx_claims WHERE trx_norm=%s", (trx,))
    f.expect(rows == [{"source": "sms", "source_id": 22}], "the table holds %s" % rows)
    t2 = new_trx()
    _claim(t2, "collection", 31, commit=False)                # a claim that is never committed
    f.expect(claim_of(t2) is None, "an uncommitted claim is visible to other requests")
    f.done()


# ---- S5 step 3: pending_reconciliation and the Administrator's reconcile route
def held(flow, bad="", amount=500):
    """A gateway payment that bKash says is paid, with a TrxID that is missing or unusable: returns (row id, subscriber id, payment id)."""
    import json
    app, core, B = X["app"], X["core"], X["B"]
    pay_id = uniq("PAYID")
    if flow == "portal":
        sid = cust("rc")
        rid = run("INSERT INTO portal_payments (subscriber_id, amount, fee, days, token, payment_id) VALUES (%s,%s,0,30,%s,%s)", (sid, amount, uniq("pt"), pay_id))
    else:
        sid = None
        rid = run("INSERT INTO topups (user_id, amount, fee, token, payment_id) VALUES (%s,%s,0,%s,%s)", (X["reseller"], amount, uniq("tt"), pay_id))
    data = {"amount": "%.2f" % amount, "transactionStatus": "Completed", "statusCode": "0000", "paymentID": pay_id, "trxID": bad}
    with app.test_request_context("/"):
        t = core.q("SELECT * FROM %s WHERE id=%%s" % ("portal_payments" if flow == "portal" else "topups"), (rid,), one=True)
        (B.settle_portal if flow == "portal" else B.settle_topup)(t, data)
    return rid, sid, pay_id


def _tbl(flow):
    return "portal_payments" if flow == "portal" else "topups"


def _reconcile(uid, flow, rid, trx):
    return client(uid).post("/settings/gateway/reconcile/%s/%d" % (flow, rid), data={"_csrf": "ci", "trx_id": trx}).status_code


def _state(flow, rid):
    return one("SELECT status, trx_id, gateway_response, message FROM %s WHERE id=%%s" % _tbl(flow), (rid,))


@test("S5.reconcile_books_once", "owner rule 2026-12-22 (the Administrator checks a held payment and books it: the claim is taken, the customer is renewed or the seller credited, once; a second try books nothing)")
def t_s5_reconcile_ok():
    f = Failures()
    for flow in ("portal", "topup"):
        rid, sid, pay_id = held(flow)
        f.expect(_state(flow, rid)["status"] == "pending_reconciliation", "%s: the payment was not held" % flow)
        trx = new_trx()
        rbal = balance_of("panel_admins", X["reseller"])
        code = _reconcile(admin_id(), flow, rid, " " + trx.lower() + " ")
        st = _state(flow, rid)
        f.expect(code in (302, 303) and st["status"] == "completed" and st["trx_id"] == trx, "%s: HTTP %s, row is %s" % (flow, code, st))
        c = claim_of(trx)
        f.expect(c is not None and c["source"] == flow and c["source_id"] == rid, "%s: claim is %s" % (flow, c))
        if flow == "portal":
            f.expect(len(payments(sid)) == 1 and days_left(sid) >= 27, "portal: the customer was not renewed exactly once (%d payments)" % len(payments(sid)))
        else:
            f.expect(abs(balance_of("panel_admins", X["reseller"]) - rbal - 500) < 0.01, "topup: the seller's balance did not rise by 500")
        who = one("SELECT reconciled_by b FROM %s WHERE id=%%s" % _tbl(flow), (rid,))["b"]
        f.expect(bool(who), "%s: nobody is recorded as having reconciled it" % flow)
        again = new_trx()
        _reconcile(admin_id(), flow, rid, again)
        f.expect(claim_of(again) is None and (flow != "portal" or len(payments(sid)) == 1)
                 and abs(balance_of("panel_admins", X["reseller"]) - rbal - (500 if flow == "topup" else 0)) < 0.01,
                 "%s: a second reconcile booked again" % flow)
    f.done()


@test("S5.reconcile_failures_change_nothing", "owner rule 2026-12-22 (a reconcile that fails leaves the held payment exactly as it was: wrong payment ID, wrong amount, not Completed, unusable TrxID, TrxID already booked, answer not stored)")
def t_s5_reconcile_fail():
    import json
    f = Failures()
    for flow in ("portal", "topup"):
        rid, sid, pay_id = held(flow)
        base = _state(flow, rid)
        rbal = balance_of("panel_admins", X["reseller"])
        cases = []
        for label, patch in (("another payment ID", {"paymentID": "OTHER"}), ("another amount", {"amount": "499.00"}),
                             ("not Completed", {"transactionStatus": "Initiated"})):
            st = json.loads(base["gateway_response"]); st.update(patch)
            run("UPDATE %s SET gateway_response=%%s WHERE id=%%s" % _tbl(flow), (json.dumps(st), rid))
            cases.append((label, new_trx(), json.dumps(st)))
        run("UPDATE %s SET gateway_response=NULL WHERE id=%%s" % _tbl(flow), (rid,))
        cases.append(("no stored answer", new_trx(), None))
        run("UPDATE %s SET gateway_response=%%s WHERE id=%%s" % _tbl(flow), (base["gateway_response"], rid))
        taken = new_trx()
        run("INSERT INTO trx_claims (trx_norm, source, source_id) VALUES (%s,'collection',999999)", (taken,))
        cases += [("unusable TrxID", "AB-12", base["gateway_response"]), ("empty TrxID", "  ", base["gateway_response"]), ("TrxID already booked", taken, base["gateway_response"])]
        for label, trx, resp in cases:
            run("UPDATE %s SET gateway_response=%%s WHERE id=%%s" % _tbl(flow), (resp, rid))
            before = _state(flow, rid)
            _reconcile(admin_id(), flow, rid, trx)
            after = _state(flow, rid)
            f.expect(after == before and after["status"] == "pending_reconciliation", "%s, %s: the held payment changed: %s -> %s" % (flow, label, before["status"], after["status"]))
            f.expect(claim_of(trx) is None or label == "TrxID already booked", "%s, %s: a claim was made" % (flow, label))
            f.expect((flow != "portal" or not payments(sid)) and abs(balance_of("panel_admins", X["reseller"]) - rbal) < 0.01, "%s, %s: money moved" % (flow, label))
    f.done()


@test("S5.reconcile_admin_only", "owner rule 2026-12-22 (only the Administrator can reconcile: every other role and a signed-out request is refused and nothing changes; the Administrator can)")
def t_s5_reconcile_auth():
    f = Failures()
    rid_, rname = mk_reseller(5000)
    col = run("INSERT INTO panel_admins (username, full_name, password_hash, role, parent_id, created_by) VALUES (%s,%s,'x','collector',%s,'admin')", (uniq("co"), "co", admin_id()))
    ret = run("INSERT INTO panel_admins (username, full_name, password_hash, role, parent_id, balance, created_by) VALUES (%s,%s,'x','retailer',%s,3000,%s)", (uniq("rt"), "rt", rid_, rname))
    actors = [("reseller", rid_), ("collector", col), ("retailer", ret)]
    with X["app"].test_request_context("/"):
        known = [r[0] for r in X["core"].role_list()]
    for role in [r for r in known if r not in ("admin", "reseller", "subreseller", "retailer", "collector")][:6]:
        actors.append(("role " + role, run("INSERT INTO panel_admins (username, full_name, password_hash, role, parent_id, created_by) VALUES (%s,%s,'x',%s,%s,'admin')", (uniq("ro"), role, role, admin_id()))))
    for flow in ("portal", "topup"):
        rid, sid, _ = held(flow)
        before = _state(flow, rid)
        for label, uid in actors:
            trx = new_trx()
            code = _reconcile(uid, flow, rid, trx)
            f.expect(code == 403, "%s on %s: HTTP %s (should be 403)" % (label, flow, code))
            f.expect(_state(flow, rid) == before and claim_of(trx) is None, "%s on %s: something changed" % (label, flow))
        anon = X["app"].test_client().post("/settings/gateway/reconcile/%s/%d" % (flow, rid), data={"trx_id": new_trx()})
        f.expect(anon.status_code in (302, 400, 401, 403) and _state(flow, rid) == before, "signed out on %s: HTTP %s" % (flow, anon.status_code))
        f.expect(_reconcile(admin_id(), flow, rid, new_trx()) in (302, 303) and _state(flow, rid)["status"] == "completed", "the Administrator could not reconcile %s" % flow)
    f.done()


@test("S5.reconcile_same_trx_twice", "owner rule 2026-12-22 (two held payments, one TrxID, reconciled at the same moment: exactly one is booked, the other keeps waiting)")
def t_s5_reconcile_race():
    f = Failures()
    for rep in range(3):
        a, sa, _ = held("portal")
        b, sb, _ = held("portal")
        c, _, _ = held("topup")
        trx = new_trx()
        res = together([lambda: _reconcile(admin_id(), "portal", a, trx), lambda: _reconcile(admin_id(), "portal", b, trx), lambda: _reconcile(admin_id(), "topup", c, trx)])
        f.expect(all(r in (302, 303) for r in res), "run %d: answers %s" % (rep, res))
        done = [x for x in (("portal", a), ("portal", b), ("topup", c)) if _state(*x)["status"] == "completed"]
        f.expect(len(done) == 1, "run %d: %d payments were booked with one TrxID" % (rep, len(done)))
        f.expect(len(allq("SELECT 1 FROM trx_claims WHERE trx_norm=%s", (trx,))) == 1, "run %d: claim count is wrong" % rep)
        want = sum(1 for x in (("portal", a), ("portal", b)) if x in done)
        f.expect(len(payments(sa)) + len(payments(sb)) == want, "run %d: the customers were renewed %d times (booked portal payments: %d)" % (rep, len(payments(sa)) + len(payments(sb)), want))
    f.done()


@test("S5.backfill_gap_late_booking", "owner rule 2026-12-22 (a payment that was pending when the backfill passed it and was booked later by OLD code has no claim: the old check still blocks the TrxID, and the final full pass gives it its claim)")
def t_s5_gap():
    f = Failures()
    pend = run("INSERT INTO topups (user_id, amount, fee, token, payment_id) VALUES (%s,500,0,%s,%s)", (X["reseller"], uniq("tt"), uniq("PAY")))
    apply_schema_file()                                         # the backfill passes the pending row
    trx = new_trx()
    run("UPDATE topups SET status='completed', trx_id=%s WHERE id=%s", (trx, pend))   # old code books it afterwards
    f.expect(claim_of(trx) is None, "the late booking already has a claim before any pass")
    f.expect(not book("portal checkout", trx) and not book("collector", trx), "a TrxID booked by old code was booked again (second line failed)")
    run("DELETE FROM settings WHERE skey LIKE 'trx_backfill_%%'")                         # the final pass of the release resets the marks
    apply_schema_file()
    c = claim_of(trx)
    f.expect(c is not None and c["source"] == "topup" and c["source_id"] == pend, "the final full pass did not claim it: %s" % c)
    gate = " ".join(l for l in open(os.path.join(ROOT, "deploy", "verify-trx-claims.sql"), encoding="utf-8").read().splitlines() if not l.startswith("--")).strip().rstrip(";")
    left = list(allq(gate))
    f.expect(not left, "the gate script still lists booked TrxIDs without a claim: %s" % (left[:3],))
    f.done()


@test("S5.legacy_late_all_paths", "pre-commit review 2026-12-23 (a row that was still pending when the backfill passed it, and was booked later by OLD code, has no claim: with the early look blinded, every one of the six entry points still refuses its TrxID, for each of the four source tables)")
def t_s5_legacy_late():
    import inspect
    import mod_bkash_report as M
    f = Failures()
    real = M.trx_used
    early = ("collect_one", "bkash_payment_add", "ingest", "bksms_apply")        # the callers that look BEFORE their claim
    seen = {"blind": 0, "who": set()}

    def blind(trx, skip=()):
        if sys._getframe(1).f_code.co_name in early:
            seen["blind"] += 1
            seen["who"].add(sys._getframe(1).f_code.co_name)
            return ""                                       # as if the old code's booking had not happened yet at that moment
        return real(trx, skip)
    booked_state = {"collections": "posted", "topups": "completed", "portal_payments": "completed", "sms_payments": "renewed"}
    for table in LEGACY:
        trx = new_trx()
        rid = plant(table, trx, state="pending")
        apply_schema_file()                                 # the backfill passes the pending row: the watermark moves on
        run("UPDATE %s SET status=%%s WHERE id=%%s" % table, (booked_state[table], rid))          # old code books it afterwards
        f.expect(claim_of(trx) is None, "%s: the late booking already has a claim (the test needs it to have none)" % table)
        M.trx_used = blind
        try:
            for src in SOURCES:
                run("DELETE FROM sms_payments WHERE trx_id=%s AND status IN ('ignored','working','unmatched')", (trx,))   # the SMS row an earlier attempt left
                before = len(booked_rows(trx))
                err = attempt(src, trx)
                f.expect(err is None, "%s against a late %s booking: an error reached the request: %s" % (src, table, err))
                f.expect(len(booked_rows(trx)) == before, "%s booked a TrxID that a late old-code %s booking already holds" % (src, table))
                c = claim_of(trx)
                f.expect(c is None, "%s against a late %s booking: a claim was left behind: %s" % (src, table, c))
        finally:
            M.trx_used = real
        with X["app"].test_request_context("/"):
            f.expect(real(trx), "%s: the legacy look itself does not see the late booking" % table)
        run("DELETE FROM settings WHERE skey LIKE 'trx_backfill_%%'")
        apply_schema_file()                                 # the release's final full pass
        c = claim_of(trx)
        f.expect(c is not None and c["source"] == CLAIM_SOURCE_OF_TABLE[table] and c["source_id"] == rid, "%s: the final pass gave the claim to %s" % (table, c))
    f.expect(seen["who"] == set(early), "the early look was blinded for %s only (it must be all of %s, or the test proves nothing)" % (sorted(seen["who"]), sorted(early)))
    f.done()


CLAIM_SOURCE_OF_TABLE = {"collections": "collection", "topups": "topup", "portal_payments": "portal", "sms_payments": "sms"}


@test("S5.reconcile_listed", "step-4 browser finding (a payment held for reconciliation reads 'Needs reconciliation' in the bKash Payments list, has its own card and filter, and is not counted as Pending or Completed)", kind="control")
def t_s5_listed():
    f = Failures()
    rid, sid, _ = held("topup")
    page = client(admin_id()).get("/bkash-payments?status=pending_reconciliation").get_data(as_text=True)
    f.expect("Needs reconciliation" in page, "the label 'Needs reconciliation' is not on the page")
    f.expect("Pending_reconciliation" not in page, "the raw status text is shown")
    f.expect("TOP-%d" % rid in page, "the held top-up is not listed under its own filter")
    full = client(admin_id()).get("/bkash-payments").get_data(as_text=True)
    f.expect("kcard-k\">Needs reconciliation" in full, "there is no card for it")
    f.done()


# ---- E5: one POS slip, one booking (owner rule A, 2026-12-23: approval code + card last 4 + amount + calendar day)
def _pos_posted(code):
    return allq("SELECT id, amount FROM collections WHERE pos_ref LIKE %s AND status='posted'", (code.upper() + " /%",))


@test("E5.pos_rule", "E5 / rule A (the same slip, same amount, same day cannot be booked twice, in any letter case; another amount, another card or another code is a different slip; a refused attempt writes nothing)")
def t_e5_rule():
    f = Failures()
    col = mk_collector()
    code = ("Q" + uniq("pz")).upper()[:10]
    s1, s2, s3, s4, s5, s6 = (cust("e5r") for _ in range(6))
    pay(col, s1, 500, uniq("e5t"), method="pos", approval=code, last4="4242")
    before = (len(allq("SELECT 1 FROM collections")), len(allq("SELECT 1 FROM payments")))
    pay(col, s2, 500, uniq("e5t"), method="pos", approval=code.lower(), last4="4242")
    f.expect(len(_pos_posted(code)) == 1, "the same slip (code in lower case) was booked %d times" % len(_pos_posted(code)))
    f.expect((len(allq("SELECT 1 FROM collections")), len(allq("SELECT 1 FROM payments"))) == before, "the refused attempt wrote a receipt or a payment")
    f.expect(not payments(s2) and days_left(s2) < 0, "the refused attempt renewed the customer")
    pay(col, s3, 400, uniq("e5t"), method="pos", approval=code, last4="4242")        # another amount (a partial amount of the due is allowed)
    pay(col, s4, 500, uniq("e5t"), method="pos", approval=code, last4="1111")        # another card
    pay(col, s5, 500, uniq("e5t"), method="pos", approval=code + "X", last4="4242")  # another code
    f.expect(len(_pos_posted(code)) == 3 and len(_pos_posted(code + "X")) == 1, "a different slip was refused: %d / %d" % (len(_pos_posted(code)), len(_pos_posted(code + "X"))))
    f.done()


@test("E5.pos_concurrent", "E5 / rule A (four collections with one slip at the same moment: exactly one is booked)")
def t_e5_race():
    f = Failures()
    for rep in range(2):
        code = ("R" + uniq("pz")).upper()[:10]
        sids = [cust("e5c") for _ in range(4)]
        cols = [mk_collector() for _ in sids]
        res = together([lambda c=c, s=s: pay(c, s, 500, uniq("e5t"), method="pos", approval=code, last4="9999") for c, s in zip(cols, sids)])
        f.expect(all(isinstance(r, int) for r in res), "run %d: an error reached a request: %s" % (rep, res))
        f.expect(len(_pos_posted(code)) == 1, "run %d: the slip was booked %d times" % (rep, len(_pos_posted(code))))
    f.done()


@test("E5.pos_backfill", "E5 / rule A (old collections that already used one slip twice on one day: the oldest keeps the claim, nothing is changed or deleted; the same slip on another day is another claim)")
def t_e5_backfill():
    f = Failures()
    ref = "H%s / ****5555" % uniq("pz")
    sid = cust("e5h")
    ids = []
    for day, n in (("2026-03-01 10:00:00", 1), ("2026-03-01 15:00:00", 2), ("2026-03-02 10:00:00", 3)):
        ids.append(run("INSERT INTO collections (receipt_no, subscriber_id, username, collector_id, amount, method, pos_ref, status, created_at) "
                       "VALUES (%s,%s,'x',%s,500,'pos',%s,'posted',%s)", (uniq("CR-P"), sid, admin_id(), ref, day)))
    apply_schema_file()
    try:
        owners = allq("SELECT source_id FROM pos_claims WHERE source_id IN (%s,%s,%s) ORDER BY source_id", tuple(ids))
    except Exception as e:  # noqa: BLE001
        raise AssertionError("table pos_claims is missing: %s" % e)
    f.expect([o["source_id"] for o in owners] == [ids[0], ids[2]], "the claims are %s (the oldest of the first day and the one of the second day: %s)" % ([o["source_id"] for o in owners], [ids[0], ids[2]]))
    f.expect(len(allq("SELECT 1 FROM collections WHERE pos_ref=%s AND status='posted'", (ref,))) == 3, "a historic collection was changed or removed")
    apply_schema_file()
    f.expect(len(allq("SELECT 1 FROM pos_claims WHERE source_id IN (%s,%s,%s)", tuple(ids))) == 2, "a second run of the schema changed the claims")
    f.done()


# ---- S5b (U-01): a TrxID wherever bKash money is entered by hand (policy D6/D14): payments add, add balance, activation, renew, reseller balance
def _b_routes():
    """name -> function(client, trx_or_None, method) -> HTTP status; each makes a fresh customer / uses the reseller. Positive money only."""
    def name_of(sid):
        return one("SELECT username u FROM subscribers WHERE id=%s", (sid,))["u"]

    def data(d, trx):
        if trx is not None:
            d["trx_id"] = trx
        return d
    return {
        "payments/add": lambda c, trx, m: c.post("/payments/add", data=data({"_csrf": "ci", "username": name_of(cust("bb")), "amount": "100", "method": m}, trx)).status_code,
        "add balance": lambda c, trx, m: c.post("/subscribers/%d/balance" % cust("bb"), data=data({"_csrf": "ci", "amount": "100", "method": m}, trx)).status_code,
        "activate": lambda c, trx, m: c.post("/subscribers/activate", data=data({"_csrf": "ci", "username": name_of(cust("bb")), "plan_id": str(X["plan"]["id"]), "payment": "on",
                                                                                  "method": "bKash" if m == "bkash" else m, "amount": "500"}, trx)).status_code,
        "renew": lambda c, trx, m: c.post("/subscribers/%d/renew" % cust("bb"), data=data({"_csrf": "ci", "days": "30", "amount": "500", "method": m}, trx)).status_code,
        "reseller balance": lambda c, trx, m: c.post("/admins/balance", data=data({"_csrf": "ci", "user_id": str(X["reseller"]), "amount": "100", "method": m}, trx)).status_code,
    }


ENTRY_SOURCES = ("payment", "subledger", "userledger")


@test("S5b.trx_required", "U-01 / D6 (every hand entry of bKash money needs a usable TrxID: none, empty, spaces or a bad format books nothing and writes no claim)")
def t_s5b_required():
    f = Failures()
    adm = client(admin_id())
    for name, call in _b_routes().items():
        for bad in (None, "", "   ", "AB-12", "A" * 33):
            before, claims = _money_state(), one("SELECT COUNT(*) c FROM trx_claims")["c"]
            code = call(adm, bad, "bkash")
            f.expect(code in (200, 302), "%s with TrxID %r: HTTP %s" % (name, bad, code))
            f.expect(_money_state() == before, "%s with TrxID %r: money was booked" % (name, bad))
            f.expect(one("SELECT COUNT(*) c FROM trx_claims")["c"] == claims, "%s with TrxID %r: a claim was written" % (name, bad))
    f.done()


@test("S5b.trx_books_once", "U-01 / D6 (a good TrxID books the entry once and writes its claim with the booking's real id; the same TrxID is then refused by every other entry route and by the six S5 paths, and the other way round)")
def t_s5b_once():
    f = Failures()
    adm = client(admin_id())
    routes = _b_routes()
    for name, call in routes.items():
        trx = new_trx()
        before = _money_state()
        code = call(adm, " " + trx.lower() + " ", "bkash")
        f.expect(code in (200, 302) and _money_state() != before, "%s: a good TrxID did not book (HTTP %s)" % (name, code))
        c = claim_of(trx)
        f.expect(c is not None and c["source"] in ENTRY_SOURCES and c["source_id"] > 0, "%s: claim is %s" % (name, c))
        for other, ocall in routes.items():
            b2 = _money_state()
            ocall(adm, trx, "bkash")
            f.expect(_money_state() == b2, "%s booked a TrxID that '%s' already booked" % (other, name))
        for src in SOURCES:
            f.expect(attempt(src, trx) is None and not booked_rows(trx), "S5 path '%s' booked a TrxID taken by '%s'" % (src, name))
    for src in SOURCES:                                      # the other direction: a TrxID booked by a S5 path
        trx = new_trx()
        book(src, trx)
        for name, call in routes.items():
            b2 = _money_state()
            call(adm, trx, "bkash")
            f.expect(_money_state() == b2, "'%s' booked a TrxID taken by the S5 path '%s'" % (name, src))
    f.done()


@test("S5b.cash_and_takeback_unchanged", "U-01 / D6 (cash needs no TrxID; taking balance back with bKash as the label needs none; a seller's own transfer is unchanged)", kind="control")
def t_s5b_cash():
    f = Failures()
    adm = client(admin_id())
    for name, call in _b_routes().items():
        before = _money_state()
        call(adm, None, "cash")
        f.expect(_money_state() != before, "%s: cash without a TrxID did not book" % name)
    sid = cust("bt", balance=500)
    before = _money_state()
    adm.post("/subscribers/%d/balance" % sid, data={"_csrf": "ci", "amount": "-100", "method": "bkash"})
    f.expect(_money_state() != before and abs(float(one("SELECT balance b FROM subscribers WHERE id=%s", (sid,))["b"]) - 400) < 0.01, "a take-back with bKash as the label was refused")
    before = _money_state()
    adm.post("/admins/balance", data={"_csrf": "ci", "user_id": str(X["reseller"]), "amount": "-50", "method": "bkash"})
    f.expect(_money_state() != before, "a reseller take-back with bKash as the label was refused")
    f.done()


@test("S5b.mass_payment_no_bkash", "U-01 / D14 (Mass Payment no longer takes bKash: nothing is booked; cash still works)")
def t_s5b_mass():
    f = Failures()
    adm = client(admin_id())
    for trx in (None, new_trx()):
        sids = [cust("mp") for _ in range(2)]
        before = _money_state()
        data = {"_csrf": "ci", "ids": [str(i) for i in sids], "amount": "100", "method": "bKash"}
        if trx:
            data["trx_id"] = trx
        adm.post("/subscribers/mass-payment", data=data)
        f.expect(_money_state() == before, "Mass Payment booked with bKash (TrxID %r)" % trx)
        f.expect(not trx or claim_of(trx) is None, "a claim was written by Mass Payment")
    before = _money_state()
    adm.post("/subscribers/mass-payment", data={"_csrf": "ci", "ids": str(cust("mp")), "amount": "100", "method": "cash"})
    f.expect(_money_state() != before, "Mass Payment with cash stopped working")
    f.done()


@test("S5b.concurrent_entries", "U-01 / D6 (one TrxID through five entry routes at the same moment, repeated: exactly one booking, no error, no claim left open)")
def t_s5b_race():
    f = Failures()
    routes = list(_b_routes().items())
    for rep in range(3):
        trx = new_trx()
        before = _money_state()
        res = together([lambda c=call: c(client(admin_id()), trx, "bkash") for _, call in routes])
        f.expect(all(r in (200, 302) for r in res), "run %d: answers %s" % (rep, res))
        c = claim_of(trx)
        f.expect(c is not None and c["source_id"] > 0, "run %d: claim is %s" % (rep, c))
        after = _money_state()
        gained = sum(1 for a, b in zip(after[:3], before[:3]) if a != b)
        f.expect(one("SELECT COUNT(*) c FROM trx_claims WHERE trx_norm=%s", (trx,))["c"] == 1 and gained >= 1, "run %d: claim or booking missing" % rep)
        # exactly one route booked: the new rows that name this TrxID in a note
        booked = (len(allq("SELECT 1 FROM payments WHERE note LIKE %s", ("%" + trx + "%",))) + len(allq("SELECT 1 FROM sub_ledger WHERE note LIKE %s", ("%" + trx + "%",)))
                  + len(allq("SELECT 1 FROM user_ledger WHERE note LIKE %s", ("%" + trx + "%",))))
        f.expect(booked >= 1, "run %d: the booking does not name its TrxID in its note" % rep)
        f.expect(booked <= 2, "run %d: %d notes name it (one booking may write at most a ledger line and a payment line)" % (rep, booked))
    f.expect(one("SELECT COUNT(*) c FROM trx_claims WHERE source_id=0")["c"] == 0, "a claim with source_id 0 stayed open")
    f.done()


# ---- S6 parts 1 and 2: the void function (panel/voidlib.py), its tables, and the read-only scan of unlinked money
def _void(pid, reason="test void", commit=True, who="admin", **kw):
    """Void one payment through voidlib in its own request context. Returns ('ok', void id) or ('refused', text)."""
    import voidlib
    app, core = X["app"], X["core"]
    with app.test_request_context("/"):
        from flask import g
        g.me = {"username": who, "role": "admin", "id": admin_id()}
        try:
            vid = voidlib.void_payment(pid, reason, **kw)
            if commit:
                core.commit()
            return ("ok", vid)
        except voidlib.VoidRefused as e:
            core.get_db().rollback()
            return ("refused", str(e))


def _void_state():
    return (_money_state(), one("SELECT COUNT(*) c FROM payment_voids")["c"], one("SELECT COUNT(*) c FROM void_lines")["c"],
            one("SELECT COUNT(*) c FROM payments WHERE voided_at IS NOT NULL")["c"])


def _renew(sid, amount="500", method="cash", **kw):
    client(admin_id()).post("/subscribers/%d/renew" % sid, data=dict({"_csrf": "ci", "days": "30", "amount": amount, "method": method}, **kw))
    return one("SELECT id FROM payments WHERE subscriber_id=%s AND days_added>0 ORDER BY id DESC LIMIT 1", (sid,))["id"]


@test("S6.void_schema", "S6 part 2 (tables, one void per row enforced by the database, payments keep their rows)", kind="control")
def t_s6_schema():
    import pymysql
    f = Failures()
    for t in ("payment_voids", "void_lines"):
        f.expect(one("SELECT COUNT(*) c FROM information_schema.tables WHERE table_schema=DATABASE() AND table_name=%s", (t,))["c"] == 1, "table %s is missing" % t)
    for t, c in (("payments", "voided_at"), ("payments", "void_id"), ("payment_credits", "voided_at")):
        f.expect(one("SELECT COUNT(*) c FROM information_schema.columns WHERE table_schema=DATABASE() AND table_name=%s AND column_name=%s", (t, c))["c"] == 1, "%s.%s is missing" % (t, c))
    try:
        run("INSERT INTO payment_voids (source_table, source_id, kind, reason, voided_by) VALUES ('payments', 987654, 'payment', 'a', 'x')")
        run("INSERT INTO payment_voids (source_table, source_id, kind, reason, voided_by) VALUES ('payments', 987654, 'payment', 'b', 'x')")
        f.expect(False, "the database accepted two voids of one row")
    except pymysql.err.IntegrityError:
        pass
    f.done()


@test("S6.void_renewal_effects", "S6 part 2 / C1 (voiding a renewal undoes it completely and keeps every row: expiry and status back, a void record with its lines, the payment marked and not deleted; a second void changes nothing)")
def t_s6_renewal():
    f = Failures()
    sid = cust("v1")
    before_exp = one("SELECT expiry_date e, status s FROM subscribers WHERE id=%s", (sid,))
    pid = _renew(sid)
    f.expect(days_left(sid) >= 27, "the renewal did not renew (test set-up)")
    r = _void(pid, "wrong customer")
    f.expect(r[0] == "ok", "void refused: %s" % (r,))
    after = one("SELECT expiry_date e, status s FROM subscribers WHERE id=%s", (sid,))
    f.expect(after == before_exp, "expiry and status are not back: %s (was %s)" % (after, before_exp))
    p = one("SELECT voided_at, void_id FROM payments WHERE id=%s", (pid,))
    f.expect(p is not None and p["voided_at"] is not None and p["void_id"], "the payment row was deleted or not marked: %s" % (p,))
    v = one("SELECT * FROM payment_voids WHERE source_table='payments' AND source_id=%s", (pid,))
    f.expect(v and v["reason"] == "wrong customer" and v["voided_by"] == "admin" and v["customer_id"] == sid, "void record is wrong: %s" % (v,))
    f.expect(allq("SELECT 1 FROM void_lines WHERE void_id=%s", (v["id"],)) if v else False, "the void has no lines")
    state = _void_state()
    r2 = _void(pid, "again")
    f.expect(r2[0] == "refused" and _void_state() == state, "a second void was accepted or changed something: %s" % (r2,))
    f.done()


@test("S6.void_reseller_effects", "S6 part 2 / C2 (voiding a reseller customer's renewal refunds the reseller's cost and takes the upline profit back, through new ledger lines; nothing is deleted)")
def t_s6_reseller():
    f = Failures()
    rid, rname = mk_reseller(5000)
    up_id, up_name = mk_reseller(1000, tag="up")
    sid = cust("v2", created_by=rname)
    bal0 = balance_of("panel_admins", rid)
    pid = _renew(sid)
    f.expect(abs(balance_of("panel_admins", rid) - (bal0 - 400)) < 0.01, "set-up: the renewal did not charge the reseller (%.2f)" % balance_of("panel_admins", rid))
    run("INSERT INTO payment_credits (payment_id, user_id, amount) VALUES (%s,%s,30)", (pid, up_id))
    run("UPDATE panel_admins SET balance = balance + 30 WHERE id=%s", (up_id,))
    up_before = balance_of("panel_admins", up_id)
    ledger0 = one("SELECT COUNT(*) c FROM user_ledger")["c"]
    r = _void(pid, "reseller test")
    f.expect(r[0] == "ok", "void refused: %s" % (r,))
    f.expect(abs(balance_of("panel_admins", rid) - bal0) < 0.01, "the reseller's cost was not refunded (%.2f, was %.2f)" % (balance_of("panel_admins", rid), bal0))
    f.expect(abs(balance_of("panel_admins", up_id) - (up_before - 30)) < 0.01, "the upline profit was not taken back")
    f.expect(one("SELECT COUNT(*) c FROM user_ledger")["c"] >= ledger0 + 2, "the refund and the take-back left no ledger lines")
    c = one("SELECT voided_at FROM payment_credits WHERE payment_id=%s", (pid,))
    f.expect(c is not None and c["voided_at"] is not None, "the profit row was deleted or not marked: %s" % (c,))
    f.done()


@test("S6.void_balance_renewal", "S6 part 2 (a renewal paid from the customer's balance gives that money back to the balance, with its own ledger line)")
def t_s6_balance():
    f = Failures()
    sid = cust("v3", balance=500)
    pid = _renew(sid, amount="500", from_balance="1")
    bal_after = float(one("SELECT balance b FROM subscribers WHERE id=%s", (sid,))["b"])
    r = _void(pid, "balance test")
    bal = float(one("SELECT balance b FROM subscribers WHERE id=%s", (sid,))["b"])
    f.expect(r[0] == "ok", "void refused: %s" % (r,))
    f.expect(abs(bal - 500) < 0.01, "balance after the void is %.2f (was 500, %.2f after the renewal)" % (bal, bal_after))
    v = one("SELECT id FROM payment_voids WHERE source_id=%s AND source_table='payments'", (pid,))
    f.expect(v and allq("SELECT 1 FROM void_lines WHERE void_id=%s AND table_name='sub_ledger'", (v["id"],)), "no sub_ledger void line")
    f.done()


def _act(sid, who=None, **kw):
    """The Activation window: paid from the customer's balance unless method / amount say otherwise."""
    name = one("SELECT username u FROM subscribers WHERE id=%s", (sid,))["u"]
    return client(who or admin_id()).post("/subscribers/activate", data=dict(
        {"_csrf": "ci", "username": name, "plan_id": str(X["plan"]["id"]), "payment": "on", "method": "balance", "cover_ok": "9999"}, **kw))


@test("OWN.balance_paid_once", "owner's rule 2026-12-25 (a renewal from a balance the reseller already paid is not taken from the reseller again; money the reseller already holds still costs them; a void puts it all back)")
def t_balance_paid_once():
    f = Failures()
    me, name = mk_reseller(1000)                                  # package cost 400, the customer pays 500

    def state(sid):
        return round(balance_of("panel_admins", me), 2), round(balance_of("subscribers", sid), 2)

    def is_(label, sid, want):
        f.expect(state(sid) == want, "%s: reseller, customer = %s, expected %s" % (label, state(sid), want))

    def last(sid):
        return one("SELECT id, cost, cost_paid, payer_id FROM payments WHERE subscriber_id=%s AND days_added>0 ORDER BY id DESC LIMIT 1", (sid,))

    def topup(sid, amount, who=None):
        client(who or admin_id()).post("/subscribers/%d/balance" % sid, data={"_csrf": "ci", "amount": str(amount)})

    def reset(balance):
        run("UPDATE panel_admins SET balance=%s WHERE id=%s", (balance, me))

    # every way of renewing by hand from the balance: 500 paid in, then only the 100 profit comes back
    ways = (("Renew", lambda s: _renew(s, amount="500", from_balance="1")), ("Activation", _act), ("Activation by the reseller", lambda s: _act(s, me)),
            ("Mass Activation", lambda s: client(admin_id()).post("/subscribers/mass-activate", data={"_csrf": "ci", "ids": [str(s)], "plan_id": "current", "method": "balance"})))
    for label, go in ways:
        reset(500)                                                # nothing is left after the top-up: the renewal must still work
        sid = cust("po", created_by=name)
        topup(sid, 500, me if "reseller" in label else None)
        is_(label + ", top-up", sid, (0, 500))
        go(sid)
        is_(label, sid, (100, 0))
        p = last(sid)
        f.expect(p and p["payer_id"] == me and float(p["cost"] or 0) == 400 and p["cost_paid"] == 0, "%s: payment row %s" % (label, p))
        v = _void(p["id"]) if p else ("none", "")
        f.expect(v[0] == "ok", "%s: void refused %s" % (label, v))
        is_(label + ", void", sid, (0, 500))
        go(sid)                                                   # the money given back by the void is still the reseller's
        is_(label + ", again after the void", sid, (100, 0))
        f.expect(_ledger_ok("user_ledger", "user_id", me) or label != "Renew", "the reseller's ledger chain is broken")

    # part in cash: 300 in hand, 200 from the balance the reseller paid: 400 - 200 = 200 more
    reset(1000)
    s2 = cust("po", created_by=name)
    topup(s2, 200)
    _act(s2, method="cash", amount="300")
    is_("part cash", s2, (600, 0))
    _void(last(s2)["id"])
    is_("part cash, void", s2, (800, 200))
    # not enough for the rest: refused, nothing changes
    reset(150)
    _act(s2, method="cash", amount="300")
    is_("the rest is not covered", s2, (150, 200))

    # money the reseller did not pay in: the package cost is taken as before
    reset(1000)
    s3 = cust("po", created_by=name)
    _act(s3, method="cash", amount="1000")                        # 500 extra in cash goes to the balance
    is_("extra cash", s3, (100, 500))                             # 400 for the package, 500 paid in
    p1 = last(s3)
    _act(s3)
    is_("renewal from extra cash", s3, (200, 0))
    p3 = last(s3)
    _void(p3["id"])
    is_("renewal from extra cash, void", s3, (100, 500))
    _void(p1["id"])
    is_("extra cash, void", s3, (1000, 0))
    reset(1000)
    s4 = cust("po", created_by=name)
    run("UPDATE subscribers SET balance=500 WHERE id=%s", (s4,))
    run("INSERT INTO sub_ledger (subscriber_id, amount, balance_after, note, created_by, kind, sms_id) VALUES (%s,500,500,'bKash (SMS)','sms','topup',1)", (s4,))
    _act(s4)
    is_("renewal from an SMS booking of before this rule (the reseller has that money)", s4, (600, 0))
    s5 = cust("po", created_by=name)
    run("UPDATE subscribers SET balance=500 WHERE id=%s", (s5,))
    run("INSERT INTO sub_ledger (subscriber_id, amount, balance_after, note, created_by, kind) VALUES (%s,500,500,'old','admin','topup')", (s5,))
    _act(s5)
    is_("renewal from an old top-up by the administrator", s5, (700, 0))
    # a mix: 300 from the reseller, 200 of extra cash the reseller already holds
    reset(1000)
    s6 = cust("po", created_by=name)
    run("UPDATE subscribers SET balance=200 WHERE id=%s", (s6,))
    run("INSERT INTO sub_ledger (subscriber_id, amount, balance_after, note, created_by, kind) VALUES (%s,200,200,'Extra from activation payment (received 700.00, package 500.00)','admin','')", (s6,))
    topup(s6, 300)
    _act(s6)
    is_("a mixed balance", s6, (600, 0))
    # paid in cash with the reseller's money waiting: the balance is not used, so the cost is taken as before
    reset(1000)
    s7 = cust("po", created_by=name)
    topup(s7, 500)
    _act(s7, method="cash", amount="500")
    is_("paid in cash", s7, (100, 500))
    topup(s7, -500)                                                # taken back: nothing of the reseller's is left in it
    is_("withdrawn", s7, (600, 0))
    # a company customer: nobody is charged, as before
    s8 = cust("po")
    topup(s8, 500)
    _act(s8)
    is_("company customer", s8, (600, 0))
    info = client(me).get("/subscribers/charge-info", query_string={"u": one("SELECT username u FROM subscribers WHERE id=%s", (s6,))["u"], "plan": X["plan"]["id"]}).get_json()
    f.expect(info["charge"]["given"] == 0 and info["charge"]["cost"] == 400, "charge-info: %s" % (info,))
    f.done()


@test("OWN.balance_paid_once_upline", "owner's rule 2026-12-25 (a sub-reseller's customer: the sub-reseller gets the profit, the reseller above the margin, as auto renew does; a void takes both back)")
def t_balance_paid_once_upline():
    f = Failures()
    up, _ = mk_reseller(0, cost=400)
    sub_id, sub_name = mk_reseller(500, cost=450, profit=50)
    run("UPDATE panel_admins SET role='subreseller', parent_id=%s WHERE id=%s", (up, sub_id))
    sid = cust("pu", created_by=sub_name)

    def state():
        return tuple(round(balance_of(t, i), 2) for t, i in (("panel_admins", up), ("panel_admins", sub_id), ("subscribers", sid)))
    client(admin_id()).post("/subscribers/%d/balance" % sid, data={"_csrf": "ci", "amount": "500"})
    f.expect(state() == (0, 0, 500), "top-up: %s" % (state(),))
    _act(sid)
    f.expect(state() == (50, 50, 0), "renewal: %s" % (state(),))
    pid = one("SELECT id FROM payments WHERE subscriber_id=%s ORDER BY id DESC LIMIT 1", (sid,))["id"]
    f.expect(_void(pid)[0] == "ok" and state() == (0, 0, 500), "void: %s" % (state(),))
    f.done()


@test("OWN.auto_renew_paid_once", "owner's rule 2026-12-25 (auto renew: the reseller's price is taken only when the balance is money they already hold: extra cash, or an SMS from before this rule)")
def t_auto_renew_paid_once():
    import maintenance
    f = Failures()
    me, name = mk_reseller(1000)                                  # package cost 400, the customer pays 500

    def auto():
        c = X["db"].connect()
        try:
            with c.cursor() as cur:
                maintenance.subscriber_automation(c, cur)
            c.commit()
        finally:
            c.close()

    def state(sid):
        return round(balance_of("panel_admins", me), 2), round(balance_of("subscribers", sid), 2)

    def line(sid, amount, after, note, by="admin", kind="", sms=None):
        run("INSERT INTO sub_ledger (subscriber_id, amount, balance_after, note, created_by, kind, sms_id) VALUES (%s,%s,%s,%s,%s,%s,%s)",
            (sid, amount, after, note, by, kind, sms))

    def case(label, fill, start, want, paid, void=True):
        run("UPDATE panel_admins SET balance=%s WHERE id=%s", (start, me))
        sid = cust("ar", created_by=name)
        fill(sid)
        before = state(sid)
        f.expect(before[1] == 500, "%s: set-up %s" % (label, before))
        run("UPDATE subscribers SET auto_renew=1, status='active', expiry_date=CURDATE()-INTERVAL 1 DAY WHERE id=%s", (sid,))
        auto()
        f.expect(state(sid) == want, "%s: reseller, customer = %s, expected %s" % (label, state(sid), want))
        p = one("SELECT id, cost, cost_paid FROM payments WHERE subscriber_id=%s AND note='Auto renew' ORDER BY id DESC LIMIT 1", (sid,))
        if paid is None:
            f.expect(p is None, "%s: it was renewed" % label)
            f.expect(one("SELECT COUNT(*) c FROM audit_log WHERE action='auto_renew_failed' AND target=(SELECT username FROM subscribers WHERE id=%s)", (sid,))["c"] == 1,
                     "%s: the reason is not in the audit log" % label)
            run("UPDATE subscribers SET auto_renew=0 WHERE id=%s", (sid,))
            return
        f.expect(p and float(p["cost"]) == 400 and p["cost_paid"] == paid, "%s: payment %s" % (label, p))
        run("UPDATE subscribers SET auto_renew=0 WHERE id=%s", (sid,))
        f.expect(p and _void(p["id"])[0] == "ok" and state(sid) == before, "%s, void: %s, expected %s" % (label, state(sid), before))
        run("UPDATE subscribers SET auto_renew=1, expiry_date=CURDATE()-INTERVAL 1 DAY WHERE id=%s", (sid,))
        auto()                                                     # the money given back keeps what it was
        f.expect(state(sid) == want, "%s, again after the void: %s, expected %s" % (label, state(sid), want))
        run("UPDATE subscribers SET auto_renew=0 WHERE id=%s", (sid,))

    def topup(sid):
        client(admin_id()).post("/subscribers/%d/balance" % sid, data={"_csrf": "ci", "amount": "500"})

    def sms(sid):
        run("UPDATE subscribers SET balance=500 WHERE id=%s", (sid,))
        line(sid, 500, 500, "bKash ABC1234567 (SMS)", "sms", "topup", 1)

    def sms_old(sid):                                              # before sms_id and kind
        run("UPDATE subscribers SET balance=500 WHERE id=%s", (sid,))
        line(sid, 500, 500, "bKash ABC1234568 (SMS)", "sms")

    def extra(sid):
        _act(sid, method="cash", amount="1000")

    def half(sid):                                                 # 200 by SMS, 300 from the reseller
        run("UPDATE subscribers SET balance=200 WHERE id=%s", (sid,))
        line(sid, 200, 200, "bKash ABC1234569 (SMS)", "sms", "topup", 1)
        client(admin_id()).post("/subscribers/%d/balance" % sid, data={"_csrf": "ci", "amount": "300"})

    def old_admin(sid):
        run("UPDATE subscribers SET balance=500 WHERE id=%s", (sid,))
        line(sid, 500, 500, "old", "admin", "topup")

    def no_line(sid):
        run("UPDATE subscribers SET balance=500 WHERE id=%s", (sid,))

    case("the reseller's own money", topup, 500, (100, 0), 0)
    case("an SMS booking", sms, 1000, (600, 0), 1)
    case("an old SMS booking", sms_old, 1000, (600, 0), 1)
    case("extra cash", extra, 1000, (200, 0), 0)                   # 400 and 500 with the first activation, 100 profit now
    case("a mix", half, 1000, (600, 0), 0)                         # 300 paid in, 100 more now
    case("an old top-up by the administrator", old_admin, 0, (100, 0), 0)
    case("a balance with no ledger line", no_line, 0, (100, 0), 0)
    case("an SMS booking, the reseller is short", sms, 399, (399, 500), None)
    # by hand the answer is the same as by auto renew, for every kind of old balance
    for label, by, note, want in (("old top-up by the reseller", name, "", 100), ("old extra cash taken by the reseller", name, "Extra from activation payment (received 1000.00, package 500.00)", 0)):
        run("UPDATE panel_admins SET balance=%s WHERE id=%s", (0 if want else 400, me))
        sid = cust("ar", created_by=name)
        run("UPDATE subscribers SET balance=500 WHERE id=%s", (sid,))
        line(sid, 500, 500, note, by)
        _act(sid)
        f.expect(state(sid) == (want, 0), "%s: %s" % (label, state(sid)))
    for label, fill in (("an old top-up by the administrator, by hand", old_admin), ("a balance with no ledger line, by hand", no_line)):
        run("UPDATE panel_admins SET balance=0 WHERE id=%s", (me,))
        sid = cust("ar", created_by=name)
        fill(sid)
        _act(sid)
        f.expect(state(sid) == (100, 0), "%s: %s" % (label, state(sid)))
    f.done()


@test("OWN.balance_short_from_seller", "owner's rule 2026-12-25 (a renewal by hand from a balance that is too low: the rest comes from the balance of the seller the customer belongs to; too little there, or a company customer: refused; a void puts it back)")
def t_balance_short():
    f = Failures()
    me, name = mk_reseller(1000)                                  # package cost 400, the customer pays 500

    def state(sid):
        return round(balance_of("panel_admins", me), 2), round(balance_of("subscribers", sid), 2)

    def renews(sid):
        return one("SELECT COUNT(*) c FROM payments WHERE subscriber_id=%s AND days_added>0 AND voided_at IS NULL", (sid,))["c"]

    def renew(sid):
        client(admin_id()).post("/subscribers/%d/renew" % sid, data={"_csrf": "ci", "days": "30", "amount": "500", "method": "cash", "from_balance": "1", "cover_ok": "500"})

    for label, go in (("Renew", renew), ("Activation", _act), ("Payment off", lambda s: _act(s, payment="")),
                      ("by the reseller", lambda s: _act(s, me))):
        for have, by, start, want in ((300, "reseller", 1000, 600),      # 300 + 200 put in = 500, 100 profit back
                                      (300, "sms", 1000, 600),            # 200 put in, 200 more for the package cost
                                      (0, "", 1000, 600), (0, "", 400, 0)):
            tag = "%s, %s from %s" % (label, have, by or "nobody")
            run("UPDATE panel_admins SET balance=%s WHERE id=%s", (start, me))
            sid = cust("sh", created_by=name)
            if by == "reseller":
                client(admin_id()).post("/subscribers/%d/balance" % sid, data={"_csrf": "ci", "amount": "300"})
            elif by:
                run("UPDATE subscribers SET balance=300 WHERE id=%s", (sid,))
                run("INSERT INTO sub_ledger (subscriber_id, amount, balance_after, note, created_by, kind, sms_id) VALUES (%s,300,300,'bKash A (SMS)','sms','topup',1)", (sid,))
            before = state(sid)
            top = one("SELECT COALESCE(MAX(id),0) m FROM user_ledger")["m"]
            go(sid)
            f.expect(state(sid) == (want, 0) and renews(sid) == 1, "%s: %s, expected %s" % (tag, state(sid), want))
            lines = allq("SELECT amount, balance_after FROM user_ledger WHERE user_id=%s AND id>%s ORDER BY id", (me, top))
            f.expect(lines and float(lines[-1]["amount"]) == have - 500 and float(lines[-1]["balance_after"]) == want
                     and abs(before[0] + sum(float(r["amount"]) for r in lines) - want) < 0.01
                     and all(float(r["balance_after"]) >= 0 for r in lines), "%s: the reseller's ledger %s" % (tag, lines))
            f.expect(_ledger_ok("sub_ledger", "subscriber_id", sid), "%s: the customer's ledger chain" % tag)
            p = one("SELECT id, amount, from_balance, method, cost FROM payments WHERE subscriber_id=%s ORDER BY id DESC LIMIT 1", (sid,))
            f.expect(p and float(p["amount"]) == 500 and float(p["from_balance"]) == have and p["method"] == "balance" and float(p["cost"]) == 400, "%s: payment %s" % (tag, p))
            f.expect(p and _void(p["id"])[0] == "ok" and state(sid) == before, "%s, void: %s, expected %s" % (tag, state(sid), before))
        # the reseller cannot cover it: nothing changes
        run("UPDATE panel_admins SET balance=399 WHERE id=%s", (me,))
        s2 = cust("sh", created_by=name)
        go(s2)
        f.expect(state(s2) == (399, 0) and renews(s2) == 0, "%s, reseller short: %s" % (label, state(s2)))
        if "reseller" not in label:                                # a company customer has nobody to cover it
            s3 = cust("sh", balance=300)
            go(s3)
            f.expect(renews(s3) == 0 and balance_of("subscribers", s3) == 300, "%s: a company customer with a low balance was renewed" % label)
    # money received by hand that is too little is still refused (nothing is taken from the reseller silently)
    run("UPDATE panel_admins SET balance=1000 WHERE id=%s", (me,))
    s4 = cust("sh", created_by=name)
    _act(s4, method="cash", amount="300")
    f.expect(state(s4) == (1000, 0) and renews(s4) == 0, "part cash: %s" % (state(s4),))
    # Mass Activation from the balance still skips customers whose balance is too low
    client(admin_id()).post("/subscribers/mass-activate", data={"_csrf": "ci", "ids": [str(s4)], "plan_id": "current", "method": "balance"})
    f.expect(state(s4) == (1000, 0) and renews(s4) == 0, "mass: %s" % (state(s4),))
    f.done()


@test("OWN.extra_cash_paid_in", "owner's rule 2026-12-25 (cash beyond the price goes into the customer's balance and is taken from the reseller at once, in Activation and in a collection: a reseller cannot make balance out of cash that never came; too little there: refused; voids put it back)")
def t_extra_cash():
    f = Failures()
    me, name = mk_reseller(6000)                                  # package cost 400, the customer pays 500

    def is_(label, sid, want):
        got = (round(balance_of("panel_admins", me), 2), round(balance_of("subscribers", sid), 2))
        f.expect(got == want, "%s: reseller, customer = %s, expected %s" % (label, got, want))
        f.expect(_ledger_ok("sub_ledger", "subscriber_id", sid) and _ledger_ok("user_ledger", "user_id", me), "%s: a ledger chain is broken" % label)

    # the way it could be misused: 5500 "received", then 5000 taken off the balance again
    s1 = cust("ex", created_by=name)
    _act(s1, me, method="cash", amount="5500")
    is_("5500 typed by the reseller", s1, (600, 5000))
    client(me).post("/subscribers/%d/balance" % s1, data={"_csrf": "ci", "amount": "-5000"})
    is_("taken off again", s1, (5600, 0))
    # too little for the extra: nothing changes, not even the package cost
    me, name = mk_reseller(600)
    s2 = cust("ex", created_by=name)
    _act(s2, method="cash", amount="800")
    is_("the reseller cannot pay the extra in", s2, (600, 0))
    f.expect(days_left(s2) < 0, "it was renewed all the same")
    # old extra cash (the reseller was never debited): taking it off gives them nothing
    s3 = cust("ex", created_by=name)
    run("UPDATE subscribers SET balance=700 WHERE id=%s", (s3,))
    run("INSERT INTO sub_ledger (subscriber_id, amount, balance_after, note, created_by) VALUES (%s,700,700,'Extra from activation payment (received 1200.00, package 500.00)',%s)", (s3, name))
    client(me).post("/subscribers/%d/balance" % s3, data={"_csrf": "ci", "amount": "-700"})
    is_("old extra cash taken off", s3, (600, 0))
    # a collection that does not cover the package: the money waits in the balance, paid in by the reseller
    s4 = cust("ex", created_by=name)
    client(admin_id()).post("/collect/%d" % s4, data={"_csrf": "ci", "form_token": uniq("ex"), "method": "cash", "amount": "300"})
    is_("collection of 300", s4, (300, 300))
    v = _fn_void("void_collection", one("SELECT id FROM collections WHERE subscriber_id=%s ORDER BY id DESC LIMIT 1", (s4,))["id"], "typed by mistake")
    f.expect(v[0] == "ok", "the receipt could not be voided: %s" % (v,))
    is_("collection of 300, void", s4, (600, 0))
    # a company customer: nobody is debited
    s5 = cust("ex")
    _act(s5, method="cash", amount="700")
    is_("a company customer", s5, (600, 200))
    f.done()


@test("OWN.sms_withdraw", "owner's rule 2026-12-25 (bKash money the customer sent to the company, by SMS or online, never goes into a reseller's balance: a reseller cannot take it off, the administrator can; what the reseller paid in still goes back)")
def t_sms_withdraw():
    f = Failures()
    me, name = mk_reseller(1000)

    def is_(label, sid, want):
        got = (round(balance_of("panel_admins", me), 2), round(balance_of("subscribers", sid), 2))
        f.expect(got == want, "%s: reseller, customer = %s, expected %s" % (label, got, want))

    def move(who, sid, amount):
        client(who).post("/subscribers/%d/balance" % sid, data={"_csrf": "ci", "amount": str(amount)})

    s1 = cust("wd", created_by=name)
    _sms_pay(s1, new_trx(), 300)
    move(me, s1, -300)
    is_("the reseller takes the SMS money", s1, (1000, 300))
    move(me, s1, 200)
    is_("200 paid in", s1, (800, 500))
    move(me, s1, -201)
    is_("the reseller takes 201", s1, (800, 500))
    move(me, s1, -150)
    is_("the reseller takes 150 of their own", s1, (950, 350))
    move(admin_id(), s1, -250)                                    # 50 is the reseller's, 200 is bKash money
    is_("the administrator takes 250", s1, (1000, 100))
    move(admin_id(), s1, -100)
    is_("the administrator takes the rest", s1, (1000, 0))
    # a renewal uses the bKash money first; what is left is the reseller's own; a void puts both back
    s2 = cust("wd", created_by=name)
    _sms_pay(s2, new_trx(), 300)
    move(me, s2, 400)
    _act(s2)
    is_("renewed from both", s2, (700, 200))                      # 600 + 100 profit
    move(me, s2, -200)
    is_("the reseller takes what is left", s2, (900, 0))
    move(me, s2, 200)
    _void(one("SELECT id FROM payments WHERE subscriber_id=%s ORDER BY id DESC LIMIT 1", (s2,))["id"])
    is_("void", s2, (600, 700))
    move(me, s2, -500)
    is_("after the void the reseller cannot take the SMS money", s2, (600, 700))
    move(me, s2, -400)
    is_("after the void the reseller takes 400", s2, (1000, 300))
    f.done()


@test("OWN.portal_profit_only", "owner's rule 2026-12-25 (a customer's online bKash payment: the reseller gets one line, the profit, not the money and then the cost; income still counts it; a void puts it back, the money becomes the customer's and is still the company's)")
def t_portal_profit():
    f = Failures()
    db = X["db"]
    me, name = mk_reseller(1000)

    def is_(label, sid, want):
        got = (round(balance_of("panel_admins", me), 2), round(balance_of("subscribers", sid), 2))
        f.expect(got == want, "%s: reseller, customer = %s, expected %s" % (label, got, want))

    def direct():
        return round(float(one("SELECT COALESCE(SUM(sp.amount),0) t " + db.DIRECT_INCOME_FROM)["t"]), 2)

    inc = direct()
    s1 = cust("pp", created_by=name)
    row = _portal_pay(s1, new_trx())
    is_("paid online", s1, (1100, 0))
    lines = [(float(r["amount"]), r["method"]) for r in allq("SELECT amount, method FROM user_ledger WHERE user_id=%s ORDER BY id", (me,))]
    f.expect(lines == [(100.0, "profit")], "the reseller's ledger: %s" % lines)
    f.expect(direct() == inc + 500, "income moved by %s" % (direct() - inc))
    page = client(admin_id()).get("/cashflow")
    f.expect(page.status_code == 200 and "online bKash from customer" in page.get_data(as_text=True), "Cashflow does not list it (HTTP %s)" % page.status_code)
    f.expect(_void(row["payment_ref"])[0] == "ok", "void refused")
    is_("void", s1, (1000, 500))
    f.expect(direct() == inc + 500, "the money is still the company's: income moved by %s" % (direct() - inc))
    client(me).post("/subscribers/%d/balance" % s1, data={"_csrf": "ci", "amount": "-500"})
    is_("the reseller cannot take it", s1, (1000, 500))
    _act(s1)
    is_("renewed from it", s1, (1100, 0))
    s2 = cust("pp", created_by=name)
    row = _portal_pay(s2, new_trx())
    f.expect(_void(row["payment_ref"], refund_outside=True)[0] == "ok", "void with a refund outside refused")
    is_("repaid outside", s2, (1100, 0))
    f.expect(direct() == inc + 500, "money repaid outside is still income")
    # the seller's price is above what was paid and their balance is empty: the customer who paid is renewed all the same
    run("UPDATE user_plans SET price=600 WHERE user_id=%s", (me,))
    run("UPDATE panel_admins SET balance=0 WHERE id=%s", (me,))
    s3 = cust("pp", created_by=name)
    _portal_pay(s3, new_trx())
    f.expect(days_left(s3) > 0, "a customer who paid was not renewed")
    is_("price above the payment", s3, (0, 0))
    f.done()


@test("OWN.customer_baki", "owner's request 2026-12-25 (what a seller puts in for a customer is written as Customer Baki, only after it was confirmed; received in parts, by its own seller or the administrator only; a void closes it)")
def t_customer_baki():
    f = Failures()
    me, name = mk_reseller(1000)
    other, _n = mk_reseller(1000)
    s1 = cust("bk", created_by=name)
    due = lambda sid: one("SELECT * FROM seller_dues WHERE subscriber_id=%s ORDER BY id DESC LIMIT 1", (sid,))
    # not confirmed, or another amount confirmed: nothing happens
    for ok in ("", "499"):
        _act(s1, cover_ok=ok)
        client(admin_id()).post("/subscribers/%d/renew" % s1, data={"_csrf": "ci", "days": "30", "amount": "500", "method": "cash", "from_balance": "1", "cover_ok": ok})
    f.expect(balance_of("panel_admins", me) == 1000 and days_left(s1) < 0 and not due(s1), "renewed without the confirmation")
    client(admin_id()).post("/subscribers/%d/balance" % s1, data={"_csrf": "ci", "amount": "200"})
    _act(s1, cover_ok="300")
    d = due(s1)
    f.expect(d and d["seller_id"] == me and float(d["amount"]) == 300 and balance_of("panel_admins", me) == 600, "the baki: %s, reseller %s" % (d, balance_of("panel_admins", me)))
    page = client(me).get("/baki").get_data(as_text=True)
    f.expect(d["username"] in page and d["username"] in client(admin_id()).get("/baki").get_data(as_text=True), "it is not in the list")
    f.expect(d["username"] not in client(other).get("/baki").get_data(as_text=True), "another reseller sees it")
    f.expect("Customer Baki" in client(me).get("/subscribers/%d" % s1).get_data(as_text=True), "the customer's page does not say it")
    pay = lambda who, amount: client(who).post("/baki/%d/received" % d["id"], data={"_csrf": "ci", "amount": str(amount)}).status_code
    f.expect(pay(other, 100) == 403, "another reseller could close it")
    pay(me, 301)
    f.expect(float(due(s1)["received"]) == 0, "more than owed was accepted")
    pay(me, 100)
    f.expect(float(due(s1)["received"]) == 100 and not due(s1)["closed_at"], "part payment: %s" % due(s1))
    pay(admin_id(), 200)
    pay(me, 50)
    f.expect(float(due(s1)["received"]) == 300 and due(s1)["closed_at"] and balance_of("panel_admins", me) == 600, "closing it: %s" % due(s1))
    s2 = cust("bk", created_by=name)
    client(admin_id()).post("/subscribers/%d/renew" % s2, data={"_csrf": "ci", "days": "30", "amount": "500", "method": "cash", "from_balance": "1", "cover_ok": "500"})
    f.expect(due(s2) and float(due(s2)["amount"]) == 500, "Renew wrote no baki")
    _void(due(s2)["payment_id"])
    f.expect(due(s2)["voided_at"] and due(s2)["username"] not in client(me).get("/baki").get_data(as_text=True), "a voided renewal is still owed")
    f.done()


@test("OWN.double_charge_list", "owner's request 2026-12-25 (the list of renewals taken from a reseller twice under the old rule: right rows and amounts, administrator only, changes nothing)")
def t_double_list():
    f = Failures()
    me, name = mk_reseller(1000)

    def old(sid, lines, have):
        """lines of the ledger as the old release wrote them, then its renewal: the full cost taken, cost_paid = 1."""
        bal = 0
        for amount, note, by, kind, seller in lines:
            bal += amount
            run("INSERT INTO sub_ledger (subscriber_id, amount, balance_after, note, created_by, kind, seller_id, created_at) VALUES (%s,%s,%s,%s,%s,%s,%s,NOW()-INTERVAL 2 DAY)", (sid, amount, bal, note, by, kind, seller))
        run("INSERT INTO sub_ledger (subscriber_id, amount, balance_after, note, created_by) VALUES (%s,%s,%s,'Activation +30 days','admin')", (sid, -have, bal - have))
        return run("INSERT INTO payments (subscriber_id, username, amount, days_added, method, received_by, payer_id, cost, from_balance, cost_paid) "
                   "VALUES (%s,(SELECT username FROM subscribers WHERE id=%s),500,30,'balance','admin',%s,400,%s,1)", (sid, sid, me, have))

    paid = old(cust("db", created_by=name), [(500, "", name, "topup", None)], 500)
    rule = old(cust("db", created_by=name), [(700, "", "admin", "topup", me)], 500)
    mix = old(cust("db", created_by=name), [(200, "", name, "topup", me), (300, "bKash X (SMS)", "sms", "topup", None)], 500)
    old(cust("db", created_by=name), [(500, "", "admin", "topup", 0)], 500)                # nobody paid it in
    old(cust("db", created_by=name), [(500, "Extra from activation payment (received 1000.00, package 500.00)", name, "", None)], 500)
    now = cust("db", created_by=name)                                                      # today's rule: not a double charge
    client(admin_id()).post("/subscribers/%d/balance" % now, data={"_csrf": "ci", "amount": "500"})
    _act(now)
    before = (balance_of("panel_admins", me), one("SELECT COUNT(*) c FROM user_ledger")["c"])
    import csv as _csv
    import io as _io
    r = client(admin_id()).get("/double-charges.csv?seller=" + name)
    got = {int(x["payment"]): float(x["to_give_back"]) for x in _csv.DictReader(_io.StringIO(r.get_data(as_text=True).lstrip("\ufeff")))}
    f.expect(got == {paid: 500.0, rule: 500.0, mix: 200.0}, "the list: %s, expected %s" % (got, {paid: 500.0, rule: 500.0, mix: 200.0}))
    page = client(admin_id()).get("/double-charges")
    f.expect(page.status_code == 200 and name in page.get_data(as_text=True), "the page: HTTP %s" % page.status_code)
    f.expect(client(me).get("/double-charges").status_code == 403 and client(me).get("/double-charges.csv").status_code == 403, "a reseller can open it")
    f.expect(before == (balance_of("panel_admins", me), one("SELECT COUNT(*) c FROM user_ledger")["c"]), "opening the list moved money")
    f.done()


@test("S6.void_refusals", "S6 part 2 / D-S6-3 (every unsafe void is refused and changes nothing: not the last payment, expiry changed since, balance spent, no revert data, a collection's payment, a gateway payment, a short reason)")
def t_s6_refusals():
    f = Failures()

    def refused(label, pid, reason="a good reason"):
        st = _void_state()
        r = _void(pid, reason)
        f.expect(r[0] == "refused", "%s: the void was accepted (%s)" % (label, r))
        f.expect(_void_state() == st, "%s: something changed" % label)
    s1 = cust("v4")
    first = _renew(s1)
    _renew(s1)
    refused("not the customer's last payment", first)
    s2 = cust("v4")
    p2 = _renew(s2)
    run("UPDATE subscribers SET expiry_date = expiry_date + INTERVAL 5 DAY WHERE id=%s", (s2,))
    refused("expiry changed after it", p2)
    s3 = cust("v4")
    uname3 = one("SELECT username u FROM subscribers WHERE id=%s", (s3,))["u"]
    client(admin_id()).post("/subscribers/activate", data={"_csrf": "ci", "username": uname3, "plan_id": str(X["plan"]["id"]), "payment": "on", "method": "cash", "amount": "5000"})
    p3 = one("SELECT id, from_balance fb FROM payments WHERE subscriber_id=%s AND days_added>0 ORDER BY id DESC LIMIT 1", (s3,))
    f.expect(float(p3["fb"]) < 0 and float(one("SELECT balance b FROM subscribers WHERE id=%s", (s3,))["b"]) > 0, "set-up: the overpayment did not go into the balance")
    run("UPDATE subscribers SET balance = 0 WHERE id=%s", (s3,))                          # the extra money was spent
    refused("the balance money the renewal added was spent", p3["id"])
    s4 = cust("v4")
    p4 = _renew(s4)
    refused("a reason of two letters", p4, "ab")
    refused("an empty reason", p4, "")
    s5 = cust("v4")
    p5 = _renew(s5)
    run("UPDATE payments SET prev_status=NULL WHERE id=%s", (p5,))
    refused("a renewal with no revert data (old row)", p5)
    s6 = cust("v4")
    p6 = _renew(s6)
    cid = run("INSERT INTO collections (receipt_no, subscriber_id, username, collector_id, amount, method, status) VALUES (%s,%s,'x',%s,500,'cash','posted')", (uniq("CR-V"), s6, admin_id()))
    run("UPDATE payments SET collection_id=%s WHERE id=%s", (cid, p6))
    refused("a payment of a collection receipt", p6)
    _rid, rname7 = mk_reseller(5000)
    s7 = cust("v4", created_by=rname7)
    p7 = _renew(s7)
    run("INSERT INTO portal_payments (subscriber_id, amount, fee, days, token, payment_id, status, payment_ref) VALUES (%s,500,0,30,%s,%s,'completed',%s)", (s7, uniq("pt"), uniq("PAY"), p7))
    refused("a seller's customer's bKash renewal whose seller credit has no exact link (E3, S6 part 3)", p7)
    refused("a payment that does not exist", 99999999)
    f.done()


@test("SUB.profile_transfer", "Subscriber page: one customer can be transferred to another reseller from the profile page by someone with Transfer Subscribers; not without it, not another seller's customer, not to a wrong target; open tickets follow; money is untouched", kind="control", order=129)
def t_profile_transfer():
    f = Failures()
    a_id, a_name = mk_reseller(5000)
    b_id, b_name = mk_reseller(5000)
    sid = cust("tr", created_by=a_name, balance=70)
    tk = run("INSERT INTO tickets (subscriber_id, seller, subject, status) VALUES (%s, %s, 'x', 'open')", (sid, a_name))
    owner = lambda: one("SELECT created_by o, balance b FROM subscribers WHERE id=%s", (sid,))
    url = "/subscribers/%d/transfer" % sid
    adm = client(admin_id())
    page = adm.get("/subscribers/%d" % sid).get_data(as_text=True)
    f.expect('id="transfer-dlg"' in page and 'data-open="transfer-dlg"' in page and b_name in page, "the Administrator's customer page has no Transfer button and list")
    # a reseller without the permission: no button, 403, nothing moves
    rp = client(a_id).get("/subscribers/%d" % sid).get_data(as_text=True)
    f.expect('data-open="transfer-dlg"' not in rp, "a reseller without Transfer Subscribers sees the button")
    r = client(a_id).post(url, data={"_csrf": "ci", "to_user": b_name})
    f.expect(r.status_code == 403 and owner()["o"] == a_name, "a reseller without the permission moved a customer (HTTP %s)" % r.status_code)
    # another seller's customer
    r = client(b_id).post(url, data={"_csrf": "ci", "to_user": b_name})
    f.expect(r.status_code == 403 and owner()["o"] == a_name, "a seller took another seller's customer (HTTP %s)" % r.status_code)
    # a target that does not exist
    adm.post(url, data={"_csrf": "ci", "to_user": "nobody-such"})
    f.expect(owner()["o"] == a_name, "moved to a target that does not exist")
    pays = one("SELECT COUNT(*) n FROM payments")["n"]
    r = adm.post(url, data={"_csrf": "ci", "to_user": b_name})
    o = owner()
    f.expect(r.status_code == 302 and o["o"] == b_name and float(o["b"]) == 70, "the Administrator's transfer did not work (HTTP %s, owner %s, balance %s)" % (r.status_code, o["o"], o["b"]))
    f.expect(one("SELECT seller s FROM tickets WHERE id=%s", (tk,))["s"] == b_name, "the open ticket did not follow the customer")
    f.expect(one("SELECT COUNT(*) n FROM payments")["n"] == pays, "a transfer wrote a payment")
    f.expect(one("SELECT COUNT(*) n FROM audit_log WHERE action='subscribers_transferred' AND target=%s", (b_name,))["n"] >= 1, "no audit line")
    f.done()


@test("OWN.transfer_profit", "owner's rule 2026-12-25 (a customer moved to another reseller: the profit of the running period goes along, all of it in the first 3 days, half later; asked first; never the package price; none for the office, an ended period or an open baki; a void gives it back)")
def t_transfer_profit():
    from datetime import date, timedelta
    f = Failures()
    adm = client(admin_id())
    a, an = mk_reseller(5000)
    b, bn = mk_reseller(5000)
    c, cn = mk_reseller(5000)
    bal = lambda: (balance_of("panel_admins", a), balance_of("panel_admins", b), balance_of("panel_admins", c))
    owner = lambda sid: one("SELECT created_by o FROM subscribers WHERE id=%s", (sid,))["o"]
    last = lambda sid: one("SELECT id FROM payments WHERE subscriber_id=%s ORDER BY id DESC LIMIT 1", (sid,))["id"]

    def post(sid, to, **kw):
        return adm.post("/subscribers/%d/transfer" % sid, data=dict({"_csrf": "ci", "to_user": to}, **kw))

    def aged(sid, days):
        run("UPDATE payments SET period_to=period_to-INTERVAL %s DAY, paid_at=paid_at-INTERVAL %s DAY WHERE id=%s", (days, days, last(sid)))
        run("UPDATE subscribers SET expiry_date=expiry_date-INTERVAL %s DAY WHERE id=%s", (days, sid))

    def paid(days=0, by=an):
        sid = cust("tp", created_by=by)
        _act(sid, method="cash", amount="500")
        f.expect(days_left(sid) >= 27, "set-up: not renewed")
        aged(sid, days)
        return sid

    def moved(what, before, da, db_, dc=0):
        now = bal()
        got = tuple(round(n - o, 2) for n, o in zip(now, before))
        f.expect(got == (da, db_, dc), "%s: balances moved by %s, expected %s" % (what, got, (da, db_, dc)))

    # asked first; a wrong total is asked again; then all of it up to day 3
    for days, share in ((0, 100), (3, 100), (4, 50), (20, 50)):
        sid = paid(days)
        was = bal()
        page = post(sid, bn).get_data(as_text=True)
        f.expect('name="share"' in page and 'value="%.2f"' % share in page and owner(sid) == an, "day %d: not asked with %s" % (days, share))
        post(sid, bn, share="yes", share_ok="1.00")
        moved("day %d before the answer" % days, was, 0, 0)
        f.expect(owner(sid) == an, "moved with a total the person did not see")
        r = post(sid, bn, share="yes", share_ok="%.2f" % share)
        moved("day %d" % days, was, -share, share)
        f.expect(r.status_code == 302 and owner(sid) == bn, "day %d: not transferred" % days)
        post(sid, bn, share="yes", share_ok="%.2f" % share)
        moved("day %d, sent twice" % days, was, -share, share)
    for uid in (a, b):
        rows = allq("SELECT amount, balance_after FROM user_ledger WHERE user_id=%s ORDER BY id", (uid,))
        run_bal = balance_of("panel_admins", uid)
        f.expect(rows and abs(float(rows[-1]["balance_after"]) - run_bal) < 0.01, "the ledger does not end at the balance")
    # moved on: half of what the present seller holds; a void puts everything back
    was = bal()
    post(sid, cn, share="yes", share_ok="25.00")
    moved("moved on", was, 0, -25, 25)
    r = _void(last(sid))
    f.expect(r[0] == "ok", "void refused: %s" % (r,))
    moved("void after two transfers", was, 400 + 50, -50, 0)
    # a wrong transfer undone the same day
    sid = paid(20)
    was = bal()
    post(sid, bn, share="yes", share_ok="50.00")
    post(sid, an, share="yes", share_ok="50.00")
    moved("there and back the same day", was, 0, 0)
    # without the profit, to the office, an ended period, an open baki: only the customer moves
    was = bal()
    post(sid, bn, share="no")
    f.expect(owner(sid) == bn, "not transferred without the profit")
    sid = paid(1)
    was2 = bal()
    office = one("SELECT username u FROM panel_admins WHERE id=%s", (admin_id(),))["u"]
    post(sid, office)
    f.expect(owner(sid) == office, "not transferred to the office")
    moved("to the office", was2, 0, 0)
    sid = paid(1)
    run("UPDATE subscribers SET expiry_date=CURDATE()-INTERVAL 1 DAY WHERE id=%s", (sid,))
    was2 = bal()
    post(sid, bn)
    f.expect(owner(sid) == bn, "an ended customer was not transferred")
    moved("ended period", was2, 0, 0)
    sid = cust("tp", created_by=an)
    _act(sid)
    was2 = bal()
    post(sid, bn)
    f.expect(owner(sid) == bn and one("SELECT 1 x FROM seller_dues WHERE subscriber_id=%s", (sid,)), "the customer with baki was not transferred")
    moved("open baki", was2, 0, 0)
    # the giver's balance is too low: nothing moves
    d, dn = mk_reseller(400)
    sid = paid(1, dn)
    post(sid, bn, share="yes", share_ok="100.00")
    f.expect(owner(sid) == dn and balance_of("panel_admins", d) == 0, "transferred although the balance is too low")
    # several at once from the list: the same question and the same amounts
    s1, s2 = paid(1), paid(9)
    was = bal()
    many = {"_csrf": "ci", "action": "transfer", "to_user": bn, "ids": [str(s1), str(s2)]}
    page = adm.post("/subscribers/bulk", data=many).get_data(as_text=True)
    f.expect('value="150.00"' in page and page.count('name="ids"') == 2 and owner(s1) == an, "the list did not ask")
    adm.post("/subscribers/bulk", data=dict(many, share="yes", share_ok="150.00"))
    moved("two from the list", was, -150, 150)
    f.expect(owner(s1) == bn and owner(s2) == bn, "the list did not transfer both")
    # the profit report follows
    import mod_reports
    with X["app"].test_request_context("/"):
        X["core"].g.me = {"id": admin_id(), "username": office, "role": "admin"}
        today = date.today()
        got = {r["id"]: r["below"] for r in mod_reports._credit_rows((today - timedelta(days=60), today))}
    f.expect(got.get(a, 0) < 0 < got.get(b, 0), "the profit report does not show the moved profit: %s, %s" % (got.get(a), got.get(b)))
    f.done()


@test("U10.ordinary_correction", "U-10: an old payment that cannot be voided exactly gets one ordinary correction by the Administrator (reason and amount cap; record only, or the amount goes to the customer's balance); nothing else moves; a payment that can be voided is refused; one correction per payment", kind="control", order=128)
def t_u10():
    f = Failures()
    adm = client(admin_id())
    seller_id, seller_name = mk_reseller(500)
    def corr(client_, **kw):
        data = {"_csrf": "ci"}
        data.update({k: str(v) for k, v in kw.items()})
        return client_.post("/payments/correct", data=data).status_code

    def snap(sid, pid):
        sb = one("SELECT balance b, expiry_date e, status st FROM subscribers WHERE id=%s", (sid,))
        pr = one("SELECT voided_at v, amount a FROM payments WHERE id=%s", (pid,))
        return (float(sb["b"]), str(sb["e"]), sb["st"], pr["v"], float(pr["a"]), float(balance_of("panel_admins", seller_id)),
                one("SELECT COUNT(*) n FROM payment_voids")["n"])
    # an old renewal: its undo data was not kept, so void_payment refuses it
    s1 = cust("u10")
    p1 = _renew(s1)
    run("UPDATE payments SET prev_status=NULL WHERE id=%s", (p1,))
    amt = float(one("SELECT amount a FROM payments WHERE id=%s", (p1,))["a"])
    st0 = snap(s1, p1)
    f.expect(_void(p1, "a good reason")[0] == "refused", "set-up: the old renewal can be voided")
    # not an administrator
    col = mk_real_collector()
    corr(client(col), payment_id=p1, amount=100, effect="record", reason="should not work")
    f.expect(snap(s1, p1) == st0, "a collector changed something")
    corr(client(seller_id), payment_id=p1, amount=100, effect="record", reason="should not work")
    f.expect(snap(s1, p1) == st0, "a seller changed something")
    # refused: no reason, amount 0, above the payment, unknown effect
    for label, kw in (("no reason", dict(amount=100, effect="record", reason="")), ("amount 0", dict(amount=0, effect="record", reason="why not")),
                      ("above the payment", dict(amount=amt + 1, effect="record", reason="why not")), ("no effect", dict(amount=100, effect="", reason="why not")),
                      ("a seller effect", dict(amount=100, effect="seller", reason="why not"))):
        corr(adm, payment_id=p1, **kw)
        f.expect(snap(s1, p1) == st0, "%s: something changed" % label)
    # record only: nothing moves, the refund is recorded as owed outside the panel
    corr(adm, payment_id=p1, amount=100, effect="record", reason="charged twice in the old system")
    v = one("SELECT * FROM payment_voids WHERE source_table='payments' AND source_id=%s", (p1,))
    f.expect(v is not None and v["kind"] == "correction" and float(v["refund_due"]) == 100 and v["reason"] == "charged twice in the old system", "record only: the record is wrong: %r" % (v,))
    after = snap(s1, p1)
    f.expect(after[:6] == st0[:6], "record only: the customer, the payment or the seller changed: %s vs %s" % (after, st0))
    f.expect(one("SELECT COUNT(*) n FROM void_lines WHERE void_id=%s", (v["id"],))["n"] >= 2 if v else False, "record only: the correction has too few lines")
    f.expect(one("SELECT COUNT(*) n FROM audit_log WHERE action='payment_corrected' AND detail LIKE %s", ("payment #%d:%%" % p1,))["n"] == 1, "no audit line")
    # one correction per payment, and a correction is not a void
    corr(adm, payment_id=p1, amount=50, effect="record", reason="a second try")
    f.expect(one("SELECT COUNT(*) n FROM payment_voids WHERE source_table='payments' AND source_id=%s", (p1,))["n"] == 1, "a second correction was accepted")
    f.expect(_void(p1, "after a correction")[0] == "refused", "a corrected payment could be voided")
    # to the customer's balance
    s2 = cust("u10")
    p2 = _renew(s2)
    run("UPDATE payments SET prev_status=NULL WHERE id=%s", (p2,))
    b0 = float(one("SELECT balance b FROM subscribers WHERE id=%s", (s2,))["b"])
    e0 = str(one("SELECT expiry_date e FROM subscribers WHERE id=%s", (s2,))["e"])
    corr(adm, payment_id=p2, amount=120, effect="customer", reason="overcharged")
    sb = one("SELECT balance b, expiry_date e FROM subscribers WHERE id=%s", (s2,))
    f.expect(abs(float(sb["b"]) - (b0 + 120)) < 0.005 and str(sb["e"]) == e0, "to the balance: balance %s (wanted %s), expiry %s (wanted %s)" % (sb["b"], b0 + 120, sb["e"], e0))
    ln = one("SELECT amount a, balance_after ba FROM sub_ledger WHERE subscriber_id=%s ORDER BY id DESC LIMIT 1", (s2,))
    f.expect(ln and float(ln["a"]) == 120 and abs(float(ln["ba"]) - (b0 + 120)) < 0.005, "to the balance: the ledger line is wrong: %r" % (ln,))
    f.expect(one("SELECT refund_due r FROM payment_voids WHERE source_table='payments' AND source_id=%s", (p2,))["r"] == 0, "to the balance: a refund is still shown as owed")
    # a payment that CAN be voided exactly is refused
    s3 = cust("u10")
    p3 = _renew(s3)
    before = one("SELECT COUNT(*) n FROM payment_voids")["n"]
    corr(adm, payment_id=p3, amount=100, effect="record", reason="should be a void")
    f.expect(one("SELECT COUNT(*) n FROM payment_voids")["n"] == before, "a payment that can be voided was corrected")
    # the reconcile report does not call a correction a void without a mark
    import reconcile
    conn = X["db"].connect()
    try:
        cur = conn.cursor()
        res = reconcile.run(cur, "ci")
        conn.commit()
    finally:
        conn.close()
    bad = allq("SELECT ref FROM reconcile_findings WHERE run_id=(SELECT MAX(id) FROM reconcile_runs) AND check_name='void_record_without_mark'")
    f.expect(not bad, "the reconcile report flags a correction as a void without a mark: %s" % (bad,))
    page = adm.get("/payments/voids?kind=correction").get_data(as_text=True)
    f.expect("correction" in page and "overcharged" in page, "the Voids page does not show the correction")
    f.expect(adm.get("/payments/correct").status_code == 200 and client(seller_id).get("/payments/correct").status_code == 403, "the correction page is not Administrator-only")
    f.done()


@test("S6.void_plain_and_trxid", "S6 part 2 / C6 / D-S6-1 (a plain payment is marked void; a paid charge is reopened by id; the bKash TrxID of a voided hand entry is released and can be booked again, and not before)")
def t_s6_plain():
    f = Failures()
    sid = cust("v5", expired=False)
    adm = client(admin_id())
    trx = new_trx()
    adm.post("/payments/add", data={"_csrf": "ci", "username": one("SELECT username u FROM subscribers WHERE id=%s", (sid,))["u"], "amount": "150", "method": "bkash", "trx_id": trx, "note": "fee"})
    pid = one("SELECT id FROM payments WHERE subscriber_id=%s ORDER BY id DESC LIMIT 1", (sid,))["id"]
    f.expect(claim_of(trx) is not None, "set-up: no claim for the hand entry")
    f.expect(not attempt("collector", trx) and len(booked_rows(trx)) == 0, "set-up: the TrxID was bookable before the void")
    r = _void(pid, "typed wrongly")
    f.expect(r[0] == "ok", "void refused: %s" % (r,))
    c = claim_of(trx)
    f.expect(c is not None and c["state"] == "released", "the claim was not released: %s" % (c,))
    v = one("SELECT trx_released FROM payment_voids WHERE source_id=%s AND source_table='payments'", (pid,))
    f.expect(v and v["trx_released"] == trx, "the void record does not name the released TrxID: %s" % (v,))
    f.expect(attempt("manual top-up", trx) is None and len(booked_rows(trx)) == 1, "the released TrxID could not be booked again")
    c2 = claim_of(trx)
    f.expect(c2 is not None and c2["state"] == "booked" and c2["source"] == "topup", "the new booking did not take the claim: %s" % (c2,))
    ch = run("INSERT INTO sub_charges (subscriber_id, name, amount, paid, paid_at) VALUES (%s,'Cable',200,1,NOW())", (sid,))
    pid2 = run("INSERT INTO payments (subscriber_id, username, amount, days_added, method, note, received_by, charge_id) VALUES (%s,'x',200,0,'cash','Extra fee: Cable; x','admin',%s)", (sid, ch))
    r2 = _void(pid2, "charge paid by mistake")
    f.expect(r2[0] == "ok" and one("SELECT paid FROM sub_charges WHERE id=%s", (ch,))["paid"] == 0, "the charge was not reopened by its id (%s)" % (r2,))
    f.done()


@test("S6.void_concurrent", "S6 part 2 (four voids of one renewal at the same moment: exactly one is done, the reseller is refunded once)")
def t_s6_race():
    f = Failures()
    for rep in range(2):
        rid, rname = mk_reseller(5000)
        sid = cust("v6", created_by=rname)
        bal0 = balance_of("panel_admins", rid)
        pid = _renew(sid)
        res = together([lambda: _void(pid, "race") for _ in range(4)])
        oks = [r for r in res if isinstance(r, tuple) and r[0] == "ok"]
        f.expect(len(oks) == 1 and all(isinstance(r, tuple) for r in res), "run %d: answers %s" % (rep, res))
        f.expect(abs(balance_of("panel_admins", rid) - bal0) < 0.01, "run %d: the reseller balance is %.2f (was %.2f)" % (rep, balance_of("panel_admins", rid), bal0))
        f.expect(one("SELECT COUNT(*) c FROM payment_voids WHERE source_table='payments' AND source_id=%s", (pid,))["c"] == 1, "run %d: not exactly one void record" % rep)
    f.done()


@test("S6.void_rollback", "S6 part 2 (the function never commits by itself, and a failure half way, here the RADIUS rewrite, leaves nothing: no void, no ledger line, balances and expiry as before)")
def t_s6_rollback():
    import radius
    f = Failures()
    rid, rname = mk_reseller(5000)
    sid = cust("v7", created_by=rname)
    pid = _renew(sid)
    st = _void_state()
    r = _void(pid, "not committed", commit=False)
    f.expect(r[0] == "ok" and _void_state() == st, "the function committed by itself or did nothing: %s" % (r,))
    keep = radius.sync_subscriber

    def boom(*a, **k):
        raise RuntimeError("simulated RADIUS failure")
    radius.sync_subscriber = boom
    try:
        try:
            _void(pid, "half way")
            f.expect(False, "the failure was swallowed")
        except RuntimeError:
            pass
    finally:
        radius.sync_subscriber = keep
    f.expect(_void_state() == st, "a failed void left rows or changes behind")
    f.expect(one("SELECT voided_at FROM payments WHERE id=%s", (pid,))["voided_at"] is None, "the payment was marked void")
    f.done()


@test("S6.scan_unlinked", "S6 part 1 (deploy/scan-unlinked-money.sql is four read-only SELECTs and lists a renewal made before Revert data existed)")
def t_s6_scan():
    path = os.path.join(ROOT, "deploy", "scan-unlinked-money.sql")
    assert os.path.isfile(path), "deploy/scan-unlinked-money.sql does not exist"
    code = re.sub(r"--[^\n]*", "", open(path, encoding="utf-8").read())
    stmts = [x.strip() for x in code.split(";") if x.strip()]
    bad = set(re.findall(r"[A-Za-z_]+", code.upper())) & {"INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "CREATE", "TRUNCATE", "REPLACE", "GRANT", "CALL"}
    assert not bad and len(stmts) == 4 and all(x.upper().startswith("SELECT") for x in stmts), "must be four read-only SELECTs; found %d, write words %s" % (len(stmts), sorted(bad))
    sid = cust("v8")
    pid = run("INSERT INTO payments (subscriber_id, username, amount, days_added, method, note, received_by) VALUES (%s,'x',500,30,'cash','old','admin')", (sid,))
    summary = allq(stmts[0].replace("%", "%%"))
    n = [r for r in summary if str(r["kind"]).startswith("renewal without revert data")][0]["n"]
    assert n >= 1, "the summary does not count the renewal without revert data"
    assert pid in [r["payment_id"] for r in allq(stmts[1].replace("%", "%%"))], "the list of old renewals does not show payment %d" % pid
    for st in stmts[2:]:
        allq(st.replace("%", "%%"))


# ---- S6 part 3: collection void and Revert Last Invoice through voidlib; E3 (bKash renewal); C6 (TrxID of a voided receipt)
def _void_c(cid, reason="test void", commit=True):
    import voidlib
    app, core = X["app"], X["core"]
    with app.test_request_context("/"):
        from flask import g
        g.me = {"username": "admin", "role": "admin", "id": admin_id()}
        try:
            vid = voidlib.void_collection(cid, reason)
            if commit:
                core.commit()
            return ("ok", vid)
        except voidlib.VoidRefused as e:
            core.get_db().rollback()
            return ("refused", str(e))


def _receipt(sid, amount, **data):
    """A collection through the real form; returns the collections row."""
    pay(mk_collector(), sid, amount, uniq("rc"), **data)
    return one("SELECT * FROM collections WHERE subscriber_id=%s ORDER BY id DESC LIMIT 1", (sid,))


def _void_state2():
    return _void_state() + (one("SELECT COUNT(*) c FROM payments")["c"], one("SELECT COUNT(*) c FROM sub_ledger")["c"], one("SELECT COUNT(*) c FROM sub_charges WHERE paid=1")["c"],
                            one("SELECT COUNT(*) c FROM collections WHERE status='void'")["c"])


@test("S6.collection_void_effects", "S6 part 3 / C1 / C5 (a receipt void undoes the renewal, reopens the charge by id and takes the extra balance back; every row stays, marked; the links are exact)")
def t_s6_coll():
    f = Failures()
    sid = cust("cv1")
    ch = run("INSERT INTO sub_charges (subscriber_id, name, amount) VALUES (%s,'Cable',200)", (sid,))
    exp0 = one("SELECT expiry_date e FROM subscribers WHERE id=%s", (sid,))["e"]
    pay(mk_collector(), sid, 700, uniq("cv"))
    c = one("SELECT * FROM collections WHERE subscriber_id=%s ORDER BY id DESC LIMIT 1", (sid,))
    f.expect(c is not None and c["links_exact"] == 1, "the new receipt is missing or not marked as exactly linked")
    if c is None:
        f.done()
    f.expect(one("SELECT COUNT(*) c FROM payments WHERE collection_id=%s", (c["id"],))["c"] == 2, "the renewal and the charge payment do not both name the receipt by id")
    pays0 = one("SELECT COUNT(*) c FROM payments")["c"]
    r = _void_c(c["id"], "taken from the wrong customer")
    f.expect(r[0] == "ok", "void refused: %s" % (r,))
    f.expect(one("SELECT expiry_date e FROM subscribers WHERE id=%s", (sid,))["e"] == exp0, "the expiry is not back")
    f.expect(one("SELECT paid FROM sub_charges WHERE id=%s", (ch,))["paid"] == 0, "the charge was not reopened")
    f.expect(one("SELECT COUNT(*) c FROM payments")["c"] == pays0 and one("SELECT COUNT(*) c FROM payments WHERE collection_id=%s AND voided_at IS NOT NULL", (c["id"],))["c"] == 2,
             "a payment row was deleted or not marked")
    cc = one("SELECT status, void_by, void_reason FROM collections WHERE id=%s", (c["id"],))
    f.expect(cc["status"] == "void" and cc["void_reason"] == "taken from the wrong customer", "the receipt is not marked void: %s" % (cc,))
    v = one("SELECT id FROM payment_voids WHERE source_table='collections' AND source_id=%s", (c["id"],))
    f.expect(v and one("SELECT COUNT(*) c FROM void_lines WHERE void_id=%s", (v["id"],))["c"] >= 4, "the void record has too few lines")
    f.expect(_void_c(c["id"], "again")[0] == "refused", "a second void was accepted")
    # a part payment: no renewal, the charge is paid and the rest waits in the balance; the void takes the balance money back by its id
    s2 = cust("cv1")
    ch2 = run("INSERT INTO sub_charges (subscriber_id, name, amount) VALUES (%s,'Cable',200)", (s2,))
    pay(mk_collector(), s2, 300, uniq("cv"))
    c2 = one("SELECT * FROM collections WHERE subscriber_id=%s ORDER BY id DESC LIMIT 1", (s2,))
    f.expect(c2 is not None and abs(balance_of("subscribers", s2) - 100) < 0.01, "set-up: the rest did not wait in the balance (%s)" % (balance_of("subscribers", s2),))
    f.expect(one("SELECT COUNT(*) c FROM sub_ledger WHERE collection_id=%s", (c2["id"],))["c"] >= 1, "the balance line does not name the receipt by id")
    f.expect(_void_c(c2["id"], "part payment void")[0] == "ok" and abs(balance_of("subscribers", s2)) < 0.01 and one("SELECT paid FROM sub_charges WHERE id=%s", (ch2,))["paid"] == 0,
             "the part payment was not undone (balance %s)" % (balance_of("subscribers", s2),))
    f.done()


@test("S6.collection_void_old_receipt", "S6 part 3 / owner decision 2026-12-23 (a receipt made before the id links is voided by its unique receipt number; a charge payment known only by the charge's name is refused)")
def t_s6_old_receipt():
    f = Failures()
    sid = cust("cv2")
    c = _receipt(sid, 500)
    run("UPDATE collections SET links_exact=0 WHERE id=%s", (c["id"],))                       # as a receipt of the old release
    run("UPDATE payments SET collection_id=NULL WHERE subscriber_id=%s AND days_added>0", (sid,))
    run("UPDATE sub_ledger SET collection_id=NULL WHERE subscriber_id=%s", (sid,))
    exp0 = days_left(sid)
    r = _void_c(c["id"], "old receipt")
    f.expect(r[0] == "ok" and days_left(sid) < 0, "the old receipt was not voided by its number: %s" % (r,))
    s2 = cust("cv2")
    ch = run("INSERT INTO sub_charges (subscriber_id, name, amount) VALUES (%s,'Cable',200)", (s2,))
    c2 = _receipt(s2, 700)
    run("UPDATE collections SET links_exact=0 WHERE id=%s", (c2["id"],))
    run("UPDATE payments SET charge_id=NULL WHERE subscriber_id=%s AND days_added=0", (s2,))   # known only by the charge's name
    st = _void_state2()
    r2 = _void_c(c2["id"], "old receipt with a name-only charge")
    f.expect(r2[0] == "refused" and _void_state2() == st, "a name-only charge payment was voided (%s) or something changed" % (r2,))
    f.done()


@test("S6.collection_void_trxid_and_pos", "S6 part 3 / C6 / D-S6-1 / E5 (voiding a bKash receipt releases its TrxID, a POS receipt its slip; before the void both stay blocked)")
def t_s6_coll_trx():
    f = Failures()
    trx = new_trx()
    sid = cust("cv3")
    c = _receipt(sid, 500, method="bkash", trx_id=trx)
    f.expect(c["trx_id"] == trx and claim_of(trx), "set-up: the bKash receipt has no TrxID or claim")
    f.expect(attempt("manual top-up", trx) is None and len(booked_rows(trx)) == 1, "set-up: the TrxID was bookable while the receipt stood")
    r = _void_c(c["id"], "wrong TrxID typed")
    f.expect(r[0] == "ok", "void refused: %s" % (r,))
    f.expect(one("SELECT trx_id FROM collections WHERE id=%s", (c["id"],))["trx_id"] is None, "the receipt still holds the TrxID")
    f.expect(claim_of(trx)["state"] == "released", "the claim was not released")
    v = one("SELECT trx_released FROM payment_voids WHERE source_table='collections' AND source_id=%s", (c["id"],))
    f.expect(v and v["trx_released"] == trx, "the void record does not keep the TrxID: %s" % (v,))
    f.expect(attempt("manual top-up", trx) is None and len(booked_rows(trx)) == 1, "the released TrxID could not be booked again")
    s2 = cust("cv3")
    code = ("P" + uniq("pz")).upper()[:10]
    c2 = _receipt(s2, 500, method="pos", approval=code, last4="1234")
    s3 = cust("cv3")
    pay(mk_collector(), s3, 500, uniq("rc"), method="pos", approval=code, last4="1234")
    f.expect(len(_pos_posted(code)) == 1, "set-up: the slip was bookable twice")
    r2 = _void_c(c2["id"], "wrong customer")
    f.expect(r2[0] == "ok", "POS void refused: %s" % (r2,))
    pay(mk_collector(), s3, 500, uniq("rc"), method="pos", approval=code, last4="1234")
    f.expect(len(_pos_posted(code)) == 1 and one("SELECT COUNT(*) c FROM collections WHERE subscriber_id=%s AND status='posted'", (s3,))["c"] == 1, "the released slip could not be booked again")
    f.done()


@test("S6.collection_void_refusals", "S6 part 3 (a receipt void is refused and changes nothing when the customer was renewed again, when the balance money was spent, when it is already void; the route is Administrator-only and needs a reason)")
def t_s6_coll_refusals():
    f = Failures()
    s1 = cust("cv4")
    c1 = _receipt(s1, 500)
    _renew(s1)
    st = _void_state2()
    r = _void_c(c1["id"], "renewed again meanwhile")
    f.expect(r[0] == "refused" and _void_state2() == st, "a receipt whose renewal is not the last one was voided: %s" % (r,))
    s2 = cust("cv4")
    c2 = _receipt(s2, 500, method="cash")
    s3 = cust("cv4", expired=False)
    c3 = _receipt(s3, 100) if one("SELECT 1 x FROM sub_charges WHERE subscriber_id=%s", (s3,)) else None
    s4 = cust("cv4", expired=False)
    run("INSERT INTO sub_charges (subscriber_id, name, amount) VALUES (%s,'Dev',50)", (s4,))
    c4 = _receipt(s4, 50)
    f.expect(c4 is not None and c4["status"] == "posted", "set-up: the charge receipt was not made")
    run("INSERT INTO collections (receipt_no, subscriber_id, username, collector_id, amount, method, status, links_exact) VALUES (%s,%s,'x',%s,100,'cash','posted',1)", (uniq("CR-Q"), s4, admin_id()))
    cx = one("SELECT id FROM collections WHERE subscriber_id=%s ORDER BY id DESC LIMIT 1", (s4,))["id"]
    lid = run("INSERT INTO sub_ledger (subscriber_id, amount, balance_after, note, created_by, collection_id) VALUES (%s,100,100,'x','admin',%s)", (s4, cx))
    run("UPDATE subscribers SET balance=0 WHERE id=%s", (s4,))                              # the 100 it left in the balance was spent
    st = _void_state2()
    r2 = _void_c(cx, "balance spent")
    f.expect(r2[0] == "refused" and _void_state2() == st, "a receipt whose balance money was spent was voided: %s" % (r2,))
    f.expect(_void_c(c2["id"], "ab")[0] == "refused", "a two-letter reason was accepted")
    f.expect(_void_c(c2["id"], "fine")[0] == "ok" and _void_c(c2["id"], "again please")[0] == "refused", "void then void again")
    rid, rname = mk_reseller(100)
    code = client(rid).post("/collections/%d/void" % c4["id"], data={"_csrf": "ci", "reason": "not allowed"}).status_code
    f.expect(code == 403 and one("SELECT status FROM collections WHERE id=%s", (c4["id"],))["status"] == "posted", "a non-administrator could void (HTTP %s)" % code)
    f.done()


@test("S6.collection_void_concurrent", "S6 part 3 (three void requests for one receipt at the same moment: one is done, the reseller is refunded once)")
def t_s6_coll_race():
    f = Failures()
    for rep in range(2):
        rid, rname = mk_reseller(5000)
        sid = cust("cv5", created_by=rname)
        bal0 = balance_of("panel_admins", rid)
        c = _receipt(sid, 500)
        f.expect(abs(balance_of("panel_admins", rid) - (bal0 - 400)) < 0.01, "set-up: the reseller was not charged (%.2f)" % balance_of("panel_admins", rid))
        res = together([lambda: client(admin_id()).post("/collections/%d/void" % c["id"], data={"_csrf": "ci", "reason": "race void"}).status_code for _ in range(3)])
        f.expect(all(r in (200, 302) for r in res), "run %d: answers %s" % (rep, res))
        f.expect(one("SELECT COUNT(*) c FROM payment_voids WHERE source_table='collections' AND source_id=%s", (c["id"],))["c"] == 1, "run %d: not exactly one void" % rep)
        f.expect(abs(balance_of("panel_admins", rid) - bal0) < 0.01, "run %d: the reseller balance is %.2f (was %.2f)" % (rep, balance_of("panel_admins", rid), bal0))
    f.done()


@test("S6.revert_route", "S6 part 3 / D-S6-4 (Revert Last Invoice: the Administrator can revert a renewal older than 48 hours; the payment stays, marked void; a reason is kept; a stale page is refused; nobody else is limited differently than before)")
def t_s6_revert():
    f = Failures()
    sid = cust("rv1")
    pid = _renew(sid)
    run("UPDATE payments SET paid_at = NOW() - INTERVAL 5 DAY WHERE id=%s", (pid,))
    adm = client(admin_id())
    r = adm.post("/subscribers/%d/revert" % sid, data={"_csrf": "ci", "payment_id": str(pid + 999), "reason": "stale page"})
    f.expect(one("SELECT voided_at FROM payments WHERE id=%s", (pid,))["voided_at"] is None, "a stale page reverted the renewal")
    adm.post("/subscribers/%d/revert" % sid, data={"_csrf": "ci", "payment_id": str(pid), "reason": "customer asked"})
    p = one("SELECT voided_at, void_id FROM payments WHERE id=%s", (pid,))
    f.expect(p["voided_at"] is not None and one("SELECT reason FROM payment_voids WHERE id=%s", (p["void_id"],))["reason"] == "customer asked", "the Administrator could not revert a 5-day-old renewal, or the reason was lost")
    f.expect(days_left(sid) < 0, "the expiry is not back")
    f.expect(one("SELECT COUNT(*) c FROM payments WHERE id=%s", (pid,))["c"] == 1, "the payment row is gone")
    s2 = cust("rv1")
    p2 = _renew(s2)
    run("UPDATE payments SET paid_at = NOW() - INTERVAL 5 DAY WHERE id=%s", (p2,))
    r2 = _void(p2, "an assistant", commit=True) if False else None
    import voidlib
    with X["app"].test_request_context("/"):
        from flask import g
        g.me = {"username": "x", "role": "support", "id": 0}
        try:
            voidlib.void_payment(p2, "limited", max_age_hours=48)
            f.expect(False, "a person with the 48-hour limit voided a 5-day-old renewal")
        except voidlib.VoidRefused:
            X["core"].get_db().rollback()
    f.done()


@test("S6.revert_bkash_renewal", "S6 part 3 / E3 / D-S6-2 (reverting a bKash renewal moves the customer's paid money into the balance and takes the seller's credit back by its exact link; its TrxID stays booked; an older renewal without the link is refused)")
def t_s6_e3():
    f = Failures()
    app, core, B = X["app"], X["core"], X["B"]

    def portal(sid, trx):
        pid = run("INSERT INTO portal_payments (subscriber_id, amount, fee, days, token, payment_id) VALUES (%s,500,0,30,%s,%s)", (sid, uniq("pt"), uniq("PAY")))
        with app.test_request_context("/"):
            B.settle_portal(core.q("SELECT * FROM portal_payments WHERE id=%s", (pid,), one=True), {"trxID": trx, "amount": "500.00"})
        return one("SELECT id, payment_ref FROM portal_payments WHERE id=%s", (pid,))
    trx = new_trx()
    s1 = cust("e3a")
    row = portal(s1, trx)
    f.expect(row["payment_ref"] and days_left(s1) >= 27, "set-up: the portal payment did not renew")
    bal0 = balance_of("subscribers", s1)
    r = _void(row["payment_ref"], "customer wants a refund")
    f.expect(r[0] == "ok", "void refused: %s" % (r,))
    f.expect(abs(balance_of("subscribers", s1) - (bal0 + 500)) < 0.01, "the money paid on bKash is not in the customer's balance (%.2f)" % balance_of("subscribers", s1))
    f.expect(days_left(s1) < 0, "the expiry is not back")
    c = claim_of(trx)
    f.expect(c is not None and c["state"] == "booked", "the TrxID of the kept money was released or lost: %s" % (c,))
    f.expect(attempt("manual top-up", trx) is None and not booked_rows(trx)[1:] and one("SELECT COUNT(*) c FROM topups WHERE trx_id=%s", (trx,))["c"] == 0, "the TrxID of money that stays in the balance could be booked again")
    rid, rname = mk_reseller(5000)
    s2 = cust("e3b", created_by=rname)
    bal_r = balance_of("panel_admins", rid)
    row2 = portal(s2, new_trx())
    f.expect(abs(balance_of("panel_admins", rid) - bal_r - 100) < 0.01, "set-up: the seller did not get just the profit")      # owner's rule 2026-12-25

    def as_before(row):
        """The same renewal as the release before 2026-12-25 wrote it: the seller credited with 500 (named by its link), then charged 400."""
        run("UPDATE portal_payments SET held_at=NULL, seller_id=NULL WHERE id=%s", (row["id"],))
        run("UPDATE payments SET cost_paid=1 WHERE id=%s", (row["payment_ref"],))
        run("DELETE FROM payment_credits WHERE payment_id=%s", (row["payment_ref"],))
        run("UPDATE user_ledger SET amount=500, balance_after=balance_after+400, method='bkash', payment_id=%s WHERE user_id=%s ORDER BY id DESC LIMIT 1", (row["payment_ref"], rid))
        run("INSERT INTO user_ledger (user_id, amount, balance_after, method, note, created_by) VALUES (%s,-400,%s,'activation','old','portal')", (rid, balance_of("panel_admins", rid)))
    r2 = _void(row2["payment_ref"], "seller customer refund")
    f.expect(r2[0] == "ok", "void refused: %s" % (r2,))
    f.expect(abs(balance_of("panel_admins", rid) - bal_r) < 0.01, "the seller's credit and cost were not both undone (%.2f, was %.2f)" % (balance_of("panel_admins", rid), bal_r))
    s4 = cust("e3d", created_by=rname)
    row4 = portal(s4, new_trx())
    as_before(row4)
    r4 = _void(row4["payment_ref"], "a renewal of the release before")
    f.expect(r4[0] == "ok" and abs(balance_of("panel_admins", rid) - bal_r) < 0.01 and abs(balance_of("subscribers", s4) - 500) < 0.01,
             "a renewal of the release before: %s, seller %.2f (was %.2f)" % (r4, balance_of("panel_admins", rid), bal_r))
    s3 = cust("e3c", created_by=rname)
    row3 = portal(s3, new_trx())
    as_before(row3)
    run("UPDATE user_ledger SET payment_id=NULL WHERE payment_id=%s", (row3["payment_ref"],))      # made before the links
    st = _void_state2()
    r3 = _void(row3["payment_ref"], "old gateway renewal")
    f.expect(r3[0] == "refused" and _void_state2() == st, "an old gateway renewal of a seller's customer was voided without its exact credit link: %s" % (r3,))
    f.done()


@test("S6.no_hard_deletes_in_void_paths", "S6 part 3 (the receipt void and Revert Last Invoice no longer delete payments or profit rows)", kind="control")
def t_s6_nodelete():
    for rel in ("mod_collect.py", "mod_extras.py"):
        text = open(os.path.join(ROOT, "panel", rel), encoding="utf-8").read()
        assert "DELETE FROM payments" not in text and "DELETE FROM payment_credits" not in text, "%s still deletes payments or profit rows" % rel
    assert "def undo_renewal" not in open(os.path.join(ROOT, "panel", "mod_extras.py"), encoding="utf-8").read(), "the deleting undo_renewal still exists"


@test("S6.charge_unpaid_voids", "S6 part 3 (marking a charge unpaid in bulk voids the payment written by marking it paid, found by the charge's id; the row stays, marked; the charge can be paid again)")
def t_s6_charge():
    f = Failures()
    sid = cust("cu1", expired=False)
    ch = run("INSERT INTO sub_charges (subscriber_id, name, amount) VALUES (%s,'Cable',200)", (sid,))
    adm = client(admin_id())
    adm.post("/subscribers/charges/bulk", data={"_csrf": "ci", "action": "paid", "ids": str(ch)})
    p = one("SELECT id, charge_id FROM payments WHERE subscriber_id=%s ORDER BY id DESC LIMIT 1", (sid,))
    f.expect(p is not None and p["charge_id"] == ch, "set-up: the payment does not name its charge")
    adm.post("/subscribers/charges/bulk", data={"_csrf": "ci", "action": "unpaid", "ids": str(ch)})
    f.expect(one("SELECT paid FROM sub_charges WHERE id=%s", (ch,))["paid"] == 0, "the charge is still paid")
    q2 = one("SELECT voided_at FROM payments WHERE id=%s", (p["id"],))
    f.expect(q2 is not None and q2["voided_at"] is not None, "the payment was deleted or not marked void")
    adm.post("/subscribers/charges/bulk", data={"_csrf": "ci", "action": "paid", "ids": str(ch)})
    f.expect(one("SELECT paid FROM sub_charges WHERE id=%s", (ch,))["paid"] == 1 and one("SELECT COUNT(*) c FROM payments WHERE charge_id=%s AND voided_at IS NULL", (ch,))["c"] == 1, "the charge could not be paid again")
    f.done()


@test("S6.readers_exclude_void", "S6 part 3 (a voided payment is not counted or listed anywhere it was before: payments list, dashboard, daily report, reports, accounting summary, the customer's payments, the profit report; its row is still in the table)")
def t_s6_readers():
    f = Failures()
    rid, rname = mk_reseller(5000)
    sid = cust("rd1", created_by=rname)
    adm = client(admin_id())
    pid = _renew(sid, amount="777.77")
    uname = one("SELECT username u FROM subscribers WHERE id=%s", (sid,))["u"]
    pages = ["/payments", "/", "/reports/daily", "/reports", "/reports?tab=profit", "/accounting/summary", "/ledger"]   # the customer's own page also lists the notice that was SENT to him ("payment received"): a message record, not a total
    before = {u: adm.get(u).get_data(as_text=True) for u in pages}
    f.expect("777.77" in before["/payments"], "set-up: the payment is not on the payments page before the void")
    run("UPDATE payment_credits SET amount=amount WHERE 1=0")
    r = _void(pid, "reader test")
    f.expect(r[0] == "ok", "void refused: %s" % (r,))
    for u in pages:
        page = adm.get(u).get_data(as_text=True)
        f.expect(page.count("777.77") < before[u].count("777.77") or "777.77" not in before[u], "%s still shows the voided payment (%d times, was %d)" % (u, page.count("777.77"), before[u].count("777.77")))
        if "777.77" in page:
            i = page.index("777.77")
            f.expect(False, "%s shows 777.77 after the void: ...%s..." % (u, re.sub(r"\s+", " ", page[max(0, i - 160):i + 40])))
    f.expect(one("SELECT COUNT(*) c FROM payments WHERE id=%s", (pid,))["c"] == 1 and one("SELECT COUNT(*) c FROM payments_live WHERE id=%s", (pid,))["c"] == 0, "the row is gone from the table, or still in the live view")
    f.done()


# ---- S6 part 4: gateway rows, SMS bookings (E14) and bKash top-ups
def _fn_void(name, *args, **kw):
    """voidlib.<name>(*args) in its own request context, committed. Returns ('ok', value) or ('refused', text)."""
    import voidlib
    app, core = X["app"], X["core"]
    with app.test_request_context("/"):
        from flask import g
        g.me = {"username": "admin", "role": "admin", "id": admin_id()}
        try:
            v = getattr(voidlib, name)(*args, **kw)
            core.commit()
            return ("ok", v)
        except voidlib.VoidRefused as e:
            core.get_db().rollback()
            return ("refused", str(e))


def _portal_pay(sid, trx, amount=500):
    app, core, B = X["app"], X["core"], X["B"]
    pid = run("INSERT INTO portal_payments (subscriber_id, amount, fee, days, token, payment_id) VALUES (%s,%s,0,30,%s,%s)", (sid, amount, uniq("pt"), uniq("PAY")))
    with app.test_request_context("/"):
        B.settle_portal(core.q("SELECT * FROM portal_payments WHERE id=%s", (pid,), one=True), {"trxID": trx, "amount": "%.2f" % amount})
    return one("SELECT * FROM portal_payments WHERE id=%s", (pid,))


def _sms_pay(sid, trx, amount):
    """An SMS booking through the real ingest: the customer's own reference in the text. Returns the sms_payments row."""
    app, core, S = X["app"], X["core"], X["S"]
    with app.test_request_context("/"):
        code = core.sub_code(sid)
        S.ingest("You have received payment Tk %.2f from 01999000111. Ref %s. Fee Tk 0.00. Balance Tk 9,000.00. TrxID %s at 22/11/2026 11:07" % (amount, code, trx), "bKash", "phone")
    return one("SELECT * FROM sms_payments WHERE trx_id=%s", (trx,))


def _plan_price():
    return float(one("SELECT price p FROM plans WHERE id=%s", (X["plan"]["id"],))["p"])


@test("S6.void_gateway_marks_row", "S6 part 4 / D-S6-2 (voiding a bKash online renewal marks the gateway row void; with 'repaid outside the panel' the customer's balance is not credited and the void record says how much is owed; the TrxID stays booked either way)")
def t_s6_gw_row():
    f = Failures()
    trx = new_trx()
    s1 = cust("g1")
    row = _portal_pay(s1, trx)
    bal0 = balance_of("subscribers", s1)
    r = _void(row["payment_ref"], "customer asked for the money back")
    f.expect(r[0] == "ok", "void refused: %s" % (r,))
    f.expect(one("SELECT status FROM portal_payments WHERE id=%s", (row["id"],))["status"] == "voided", "the portal row was not marked void")
    f.expect(abs(balance_of("subscribers", s1) - (bal0 + 500)) < 0.01, "the money did not go to the balance")
    f.expect(claim_of(trx)["state"] == "booked", "the TrxID of kept money was released")
    s2 = cust("g1")
    trx2 = new_trx()
    row2 = _portal_pay(s2, trx2)
    bal2 = balance_of("subscribers", s2)
    r2 = _void(row2["payment_ref"], "repaid on bKash", refund_outside=True)
    f.expect(r2[0] == "ok", "void with an outside refund refused: %s" % (r2,))
    f.expect(abs(balance_of("subscribers", s2) - bal2) < 0.01, "the balance was credited although the customer is repaid outside the panel")
    v = one("SELECT refund_due FROM payment_voids WHERE source_table='payments' AND source_id=%s", (row2["payment_ref"],))
    f.expect(v and abs(float(v["refund_due"]) - 500) < 0.01, "refund_due is %s (should be 500)" % (v,))
    pr = one("SELECT status, message FROM portal_payments WHERE id=%s", (row2["id"],))
    f.expect(pr["status"] == "voided" and "refund" in pr["message"].lower(), "the portal row does not show the refund due: %s" % (pr,))
    f.expect(claim_of(trx2)["state"] == "booked", "the TrxID of a refunded payment was released")
    f.done()


@test("S6.void_sms_renewal", "S6 part 4 (voiding an SMS-booked renewal undoes it and puts the SMS back under 'Needs a match', so it can be booked for the right customer once; no second seller credit)")
def t_s6_sms_renewal():
    f = Failures()
    rid, rname = mk_reseller(5000)
    wrong = cust("sm1", created_by=rname)
    right = cust("sm1", created_by=rname)
    trx = new_trx()
    bal0 = balance_of("panel_admins", rid)
    row = _sms_pay(wrong, trx, _plan_price())
    f.expect(row is not None and row["status"] == "renewed" and days_left(wrong) >= 27, "set-up: the SMS did not renew the customer (%s)" % (row and row["status"],))
    r = _fn_void("void_sms", row["id"], "booked for the wrong customer")
    f.expect(r[0] == "ok", "void refused: %s" % (r,))
    f.expect(abs(balance_of("subscribers", wrong)) < 0.01, "the wrong customer kept the money (%.2f) although the SMS can be booked again" % balance_of("subscribers", wrong))
    back = one("SELECT status, subscriber_id, payment_id FROM sms_payments WHERE id=%s", (row["id"],))
    f.expect(back["status"] == "unmatched" and back["subscriber_id"] is None and back["payment_id"] is None, "the SMS is not back under 'Needs a match': %s" % (back,))
    f.expect(days_left(wrong) < 0, "the wrong customer is still renewed")
    f.expect(abs(balance_of("panel_admins", rid) - bal0) < 0.01, "the seller's money is not back to what it was (%.2f, was %.2f)" % (balance_of("panel_admins", rid), bal0))
    uname = one("SELECT username u FROM subscribers WHERE id=%s", (right,))["u"]
    client(admin_id()).post("/settings/bkash-sms/%d/apply" % row["id"], data={"_csrf": "ci", "username": uname})
    f.expect(days_left(right) >= 27 and one("SELECT status FROM sms_payments WHERE id=%s", (row["id"],))["status"] == "renewed", "the SMS could not be booked for the right customer")
    f.expect(one("SELECT COUNT(*) c FROM trx_claims WHERE trx_norm=%s", (trx,))["c"] == 1, "the TrxID has not exactly one claim")
    f.done()


@test("OWN.sms_customer_only", "owner's rule 2026-12-25 (a bKash SMS goes to the customer's account only: the seller gets just the profit when it renews; a void puts it back; the company's income still counts it, and never a seller's profit)")
def t_sms_customer_only():
    import dailyreport
    import maintenance
    f = Failures()
    db = X["db"]
    me, name = mk_reseller(1000)                                  # package cost 400, the customer pays 500
    adm = client(admin_id())

    def state(sid):
        return round(balance_of("panel_admins", me), 2), round(balance_of("subscribers", sid), 2)

    def is_(label, sid, want):
        f.expect(state(sid) == want, "%s: reseller, customer = %s, expected %s" % (label, state(sid), want))

    def lines():
        return [(float(r["amount"]), r["method"]) for r in allq("SELECT amount, method FROM user_ledger WHERE user_id=%s ORDER BY id", (me,))]

    def income():
        return round(float(one("SELECT COALESCE(SUM(p.amount),0) t FROM payments_live p WHERE " + db.OWN_PAYMENT)["t"])
                     + float(one("SELECT COALESCE(SUM(" + db.TOPUP_AMOUNT + "),0) t " + db.TOPUP_FROM)["t"])
                     + float(one("SELECT COALESCE(SUM(sp.amount),0) t " + db.DIRECT_INCOME_FROM)["t"]), 2)

    def daily():
        c = db.connect()
        try:
            with c.cursor() as cur:
                import datetime
                return round(float(dailyreport.build(cur, datetime.date.today())["income"]["total"]), 2)
        finally:
            c.close()

    # the whole price by SMS: renewed at once, only the 100 profit reaches the reseller
    inc0, day0 = income(), daily()
    s1 = cust("so", created_by=name)
    row = _sms_pay(s1, new_trx(), 500)
    is_("the whole price", s1, (1100, 0))
    f.expect(row["status"] == "renewed" and lines() == [(100.0, "profit")], "the reseller's ledger: %s" % (lines(),))
    f.expect(income() == inc0 + 500 and daily() == day0 + 500, "company income moved by %s / %s (should be 500)" % (income() - inc0, daily() - day0))
    for page in ("/cashflow", "/cashflow.csv", "/accounting/summary", "/reports/daily"):
        r = adm.get(page)
        f.expect(r.status_code == 200 and ("cashflow" not in page or "bKash SMS from customer" in r.get_data(as_text=True)), "%s: HTTP %s, or the SMS is not listed" % (page, r.status_code))
    v = _fn_void("void_sms", row["id"], "wrong customer")
    f.expect(v[0] == "ok" and days_left(s1) < 0, "void: %s" % (v,))
    is_("the whole price, void", s1, (1000, 0))
    f.expect(income() == inc0, "the voided SMS is still income")
    # in two parts: the first waits in the customer's account and the reseller sees nothing
    s2 = cust("so", created_by=name)
    r1 = _sms_pay(s2, new_trx(), 300)
    is_("300 waiting", s2, (1000, 300))
    f.expect(r1["status"] == "balance", "the first part is %s" % r1["status"])
    r2 = _sms_pay(s2, new_trx(), 200)
    is_("the rest", s2, (1100, 0))
    f.expect(_fn_void("void_sms", r2["id"], "second part")[0] == "ok", "the second part could not be voided")
    is_("the rest, void", s2, (1000, 300))
    f.expect(_fn_void("void_sms", r1["id"], "first part")[0] == "ok", "the first part could not be voided")
    is_("300, void", s2, (1000, 0))
    # more than the price: the extra stays with the customer and pays the next renewal the same way, by hand and by auto renew
    for label, go in (("by hand", _act), ("auto renew", None)):
        run("UPDATE panel_admins SET balance=0 WHERE id=%s", (me,))
        s3 = cust("so", created_by=name)
        _sms_pay(s3, new_trx(), 1000)
        is_(label + ", 1000 received", s3, (100, 500))
        if go:
            go(s3)
        else:
            run("UPDATE subscribers SET auto_renew=1, status='active', expiry_date=CURDATE()-INTERVAL 1 DAY WHERE id=%s", (s3,))
            c = db.connect()
            try:
                with c.cursor() as cur:
                    maintenance.subscriber_automation(c, cur)
                c.commit()
            finally:
                c.close()
            run("UPDATE subscribers SET auto_renew=0 WHERE id=%s", (s3,))
        is_(label + ", the next renewal", s3, (200, 0))
        pid = one("SELECT id FROM payments WHERE subscriber_id=%s AND voided_at IS NULL ORDER BY id DESC LIMIT 1", (s3,))["id"]
        f.expect(_void(pid)[0] == "ok", label + ": void refused")
        is_(label + ", the next renewal, void", s3, (100, 500))
    # 300 by SMS, renewed by hand: the missing 200 comes from the reseller, who gets the 100 profit
    run("UPDATE panel_admins SET balance=1000 WHERE id=%s", (me,))
    s4 = cust("so", created_by=name)
    _sms_pay(s4, new_trx(), 300)
    _act(s4)
    is_("300 by SMS, by hand", s4, (900, 0))
    # an SMS booked before this rule (the seller was credited, the line says nothing): still voided with its credit
    s5, trx5 = cust("so", created_by=name), new_trx()
    row5 = _sms_pay(s5, trx5, 100)
    run("UPDATE sub_ledger SET seller_part=NULL WHERE sms_id=%s", (row5["id"],))
    run("UPDATE sms_payments SET held_at=NULL, seller_id=NULL WHERE id=%s", (row5["id"],))
    run("UPDATE panel_admins SET balance=balance+100 WHERE id=%s", (me,))
    run("INSERT INTO user_ledger (user_id, amount, balance_after, method, note, created_by, sms_id) VALUES (%s,100,1000,'bkash','old','sms',%s)", (me, row5["id"]))
    f.expect(_fn_void("void_sms", row5["id"], "an old booking")[0] == "ok", "an old booking could not be voided")
    is_("an old booking, void", s5, (900, 0))
    # a company customer: as before, nobody else's balance moves
    s6 = cust("so")
    inc1 = income()
    f.expect(_sms_pay(s6, new_trx(), 500)["status"] == "renewed" and state(s6) == (900, 0) and income() == inc1 + 500, "company customer: %s" % (state(s6),))
    f.done()


@test("S6.void_sms_balance", "S6 part 4 / E14 (money an SMS put into the WRONG customer's balance can be undone: the customer's balance and the seller's credit come back, the SMS is free to be booked again; new lines carry their ids, older ones are found by the unique TrxID, an ambiguous match is refused)")
def t_s6_sms_balance():
    f = Failures()
    rid, rname = mk_reseller(5000)
    wrong = cust("sm2", created_by=rname)
    trx = new_trx()
    bal_r = balance_of("panel_admins", rid)
    row = _sms_pay(wrong, trx, 100)
    f.expect(row is not None and row["status"] == "balance", "set-up: the SMS did not go to the balance (%s)" % (row and row["status"],))
    line = one("SELECT id, kind, sms_id FROM sub_ledger WHERE subscriber_id=%s AND amount>0 ORDER BY id DESC LIMIT 1", (wrong,))
    f.expect(line and line["kind"] == "topup" and line["sms_id"] == row["id"], "the balance line has no kind or no SMS link: %s" % (line,))
    code = client(admin_id()).post("/subscribers/%d/ledger/%d/reverse" % (wrong, line["id"]), data={"_csrf": "ci"}).status_code
    f.expect(abs(balance_of("subscribers", wrong) - 100) < 0.01, "the old ledger reverse changed the balance of an SMS line (it must send you to the SMS void)")
    r = _fn_void("void_sms", row["id"], "wrong customer")
    f.expect(r[0] == "ok", "void refused: %s" % (r,))
    f.expect(abs(balance_of("subscribers", wrong)) < 0.01 and abs(balance_of("panel_admins", rid) - bal_r) < 0.01, "balances are not back (customer %.2f, seller %.2f)" % (balance_of("subscribers", wrong), balance_of("panel_admins", rid)))
    f.expect(one("SELECT status FROM sms_payments WHERE id=%s", (row["id"],))["status"] == "unmatched", "the SMS is not free to be booked again")
    f.expect(_fn_void("void_sms", row["id"], "again")[0] == "refused", "a second void was accepted")
    # an older booking (no ids): found by the unique TrxID
    w2, trx2 = cust("sm2", created_by=rname), new_trx()
    row2 = _sms_pay(w2, trx2, 100)
    run("UPDATE sub_ledger SET sms_id=NULL WHERE subscriber_id=%s", (w2,))
    run("UPDATE user_ledger SET sms_id=NULL WHERE sms_id=%s", (row2["id"],))
    f.expect(_fn_void("void_sms", row2["id"], "old booking")[0] == "ok" and abs(balance_of("subscribers", w2)) < 0.01, "an older booking was not voided by its TrxID")
    w3, trx3 = cust("sm2", created_by=rname), new_trx()
    row3 = _sms_pay(w3, trx3, 100)
    run("UPDATE sub_ledger SET sms_id=NULL WHERE subscriber_id=%s", (w3,))
    run("INSERT INTO sub_ledger (subscriber_id, amount, balance_after, note, created_by) VALUES (%s,100,200,%s,'admin')", (w3, "bKash %s (SMS) duplicate note" % trx3))
    st = _void_state2()
    r3 = _fn_void("void_sms", row3["id"], "ambiguous")
    f.expect(r3[0] == "refused" and _void_state2() == st, "an ambiguous older booking was voided: %s" % (r3,))
    f.done()


@test("S6.void_topup", "S6 part 4 / C6 (cancelling a bKash recharge, correction to 0: the seller's balance comes back through a correction line, the top-up row is marked void, a hand-typed TrxID is released, a gateway top-up's stays booked; refused when the seller has spent it)")
def t_s6_topup():
    f = Failures()
    rid, rname = mk_reseller(100)
    adm = client(admin_id())
    trx = new_trx()
    adm.post("/bkash-payments/add", data={"_csrf": "ci", "user_id": str(rid), "trx_id": trx, "amount": "700", "note": "typed wrongly"})
    top = one("SELECT id, ledger_id, status FROM topups WHERE trx_id=%s", (trx,))
    f.expect(top and top["ledger_id"], "set-up: the top-up row does not name its ledger line: %s" % (top,))
    lid = top["ledger_id"]
    f.expect(attempt("collector", trx) is None and not [b for b in booked_rows(trx) if b[0] != "topups"], "set-up: the TrxID was bookable before the void")
    run("UPDATE panel_admins SET balance = 50 WHERE id=%s", (rid,))                       # the seller spent most of it
    st = _void_state2()
    adm.post("/cashflow/topup/%d/correct" % lid, data={"_csrf": "ci", "amount": "0", "reason": "typed wrongly"})
    f.expect(one("SELECT status FROM topups WHERE id=%s", (top["id"],))["status"] == "completed" and _void_state2() == st, "a recharge the seller already spent was cancelled without the allow-negative tick")
    run("UPDATE panel_admins SET balance = 800 WHERE id=%s", (rid,))
    adm.post("/cashflow/topup/%d/correct" % lid, data={"_csrf": "ci", "amount": "0", "reason": "typed wrongly"})
    f.expect(abs(balance_of("panel_admins", rid) - 100) < 0.01, "the seller's balance is %.2f (should be 800 - 700)" % balance_of("panel_admins", rid))
    t2 = one("SELECT status, trx_id FROM topups WHERE id=%s", (top["id"],))
    f.expect(t2["status"] == "voided" and t2["trx_id"] is None, "the top-up row is %s" % (t2,))
    f.expect(claim_of(trx)["state"] == "released", "the hand-typed TrxID was not released")
    f.expect(one("SELECT COUNT(*) c FROM user_ledger WHERE method='correction' AND ref_id=%s", (lid,))["c"] == 1, "no correction line for the void")
    v = one("SELECT trx_released FROM payment_voids WHERE source_table='user_ledger' AND source_id=%s", (lid,))
    f.expect(v and v["trx_released"] == trx, "the void record does not keep the TrxID: %s" % (v,))
    f.expect(attempt("collector", trx) is None and len([b for b in booked_rows(trx)]) == 1, "the released TrxID could not be booked again")
    # a gateway top-up: the TrxID stays booked
    trx2 = new_trx()
    tid = run("INSERT INTO topups (user_id, amount, fee, token, payment_id) VALUES (%s,300,0,%s,%s)", (rid, uniq("tt"), uniq("PAY")))
    with X["app"].test_request_context("/"):
        X["B"].settle_topup(X["core"].q("SELECT * FROM topups WHERE id=%s", (tid,), one=True), {"trxID": trx2, "amount": "300.00"})
    lid2 = one("SELECT ledger_id FROM topups WHERE id=%s", (tid,))["ledger_id"]
    f.expect(lid2, "set-up: the gateway top-up row has no ledger link")
    adm.post("/cashflow/topup/%d/correct" % lid2, data={"_csrf": "ci", "amount": "0", "reason": "gateway top-up cancelled"})
    f.expect(one("SELECT status FROM topups WHERE id=%s", (tid,))["status"] == "voided" and claim_of(trx2)["state"] == "booked", "the gateway top-up was not voided, or its TrxID was released")
    # two cancellations at once
    trx3 = new_trx()
    adm.post("/bkash-payments/add", data={"_csrf": "ci", "user_id": str(rid), "trx_id": trx3, "amount": "100", "note": "race"})
    lid3 = one("SELECT ledger_id FROM topups WHERE trx_id=%s", (trx3,))["ledger_id"]
    bal = balance_of("panel_admins", rid)
    res = together([lambda: client(admin_id()).post("/cashflow/topup/%d/correct" % lid3, data={"_csrf": "ci", "amount": "0", "reason": "race void", "allow_negative": "1"}).status_code for _ in range(3)])
    f.expect(all(r in (200, 302) for r in res), "answers %s" % (res,))
    f.expect(abs(balance_of("panel_admins", rid) - (bal - 100)) < 0.01, "three cancellations took %.2f off (should be 100)" % (bal - balance_of("panel_admins", rid)))
    f.done()


@test("S6.void_sms_route", "S6 part 4 (the SMS void route is Administrator-only, needs a reason, and returns the SMS to 'Needs a match')")
def t_s6_sms_route():
    f = Failures()
    sid = cust("sm3")
    row = _sms_pay(sid, new_trx(), _plan_price())
    rid, rname = mk_reseller(100)
    st = _void_state2()
    code = client(rid).post("/bkash-sms-payments/%d/void" % row["id"], data={"_csrf": "ci", "reason": "not allowed"}).status_code
    f.expect(code == 403 and _void_state2() == st, "a non-administrator could void (HTTP %s)" % code)
    client(admin_id()).post("/bkash-sms-payments/%d/void" % row["id"], data={"_csrf": "ci", "reason": "ab"})
    f.expect(one("SELECT status FROM sms_payments WHERE id=%s", (row["id"],))["status"] == "renewed", "a two-letter reason was accepted")
    client(admin_id()).post("/bkash-sms-payments/%d/void" % row["id"], data={"_csrf": "ci", "reason": "booked by mistake"})
    f.expect(one("SELECT status FROM sms_payments WHERE id=%s", (row["id"],))["status"] == "unmatched" and days_left(sid) < 0, "the route did not undo the booking")
    f.done()


# ---- S6 parts 5 and 6: nothing is hard-deleted; voids are listed; voiding returns every report to what it was before the payment
@test("S6.payment_delete_is_a_void", "S6 part 6 (the old Delete payment is a void: a reason is required, the row stays marked, a plain payment may be voided by who could delete it, a renewal only by the Administrator; no code path deletes from payments or payment_credits)")
def t_s6_delete():
    f = Failures()
    adm = client(admin_id())
    sid = cust("pd1", expired=False)
    uname = one("SELECT username u FROM subscribers WHERE id=%s", (sid,))["u"]
    adm.post("/payments/add", data={"_csrf": "ci", "username": uname, "amount": "150", "method": "cash", "note": "device"})
    pid = one("SELECT id FROM payments WHERE subscriber_id=%s ORDER BY id DESC LIMIT 1", (sid,))["id"]
    adm.post("/payments/%d/delete" % pid, data={"_csrf": "ci"})
    f.expect(one("SELECT voided_at FROM payments WHERE id=%s", (pid,))["voided_at"] is None, "a payment was voided without a reason")
    adm.post("/payments/%d/delete" % pid, data={"_csrf": "ci", "reason": "typed twice"})
    f.expect(one("SELECT COUNT(*) c FROM payments WHERE id=%s", (pid,))["c"] == 1 and one("SELECT voided_at FROM payments WHERE id=%s", (pid,))["voided_at"] is not None, "the payment was deleted or not marked void")
    s2 = cust("pd1")
    rp = _renew(s2)
    staff = [r["id"] for r in allq("SELECT id FROM panel_admins WHERE role NOT IN ('admin','reseller','subreseller','retailer','collector') LIMIT 1")]
    if staff:
        code = client(staff[0]).post("/payments/%d/delete" % rp, data={"_csrf": "ci", "reason": "staff tries"}).status_code
        f.expect(one("SELECT voided_at FROM payments WHERE id=%s", (rp,))["voided_at"] is None, "a non-administrator voided a renewal (HTTP %s)" % code)
    adm.post("/payments/%d/delete" % rp, data={"_csrf": "ci", "reason": "renewal void by the Administrator"})
    f.expect(one("SELECT voided_at FROM payments WHERE id=%s", (rp,))["voided_at"] is not None and days_left(s2) < 0, "the Administrator could not void a renewal from Payments")
    import glob
    for fn in glob.glob(os.path.join(ROOT, "panel", "*.py")):
        t = open(fn, encoding="utf-8").read()
        f.expect("DELETE FROM payments" not in t and "DELETE FROM payment_credits" not in t, "%s still deletes payments or profit rows" % os.path.basename(fn))
    f.done()


@test("S6.voids_page", "S6 part 6 (the Voids page lists every void with its reason, who, what it did, the refund still owed and the TrxID released; Administrator only)")
def t_s6_voids_page():
    f = Failures()
    sid = cust("pv1")
    pid = _renew(sid)
    _void(pid, "listed void reason")
    rid, rname = mk_reseller(10)
    f.expect(client(rid).get("/payments/voids").status_code == 403, "a non-administrator opened the Voids page")
    page = client(admin_id()).get("/payments/voids").get_data(as_text=True)
    f.expect("listed void reason" in page and "payments #%d" % pid in page and "payment marked void" in page, "the void is not listed with its reason and effects")
    page2 = client(admin_id()).get("/payments/voids?q=listed+void&kind=renewal").get_data(as_text=True)
    f.expect("listed void reason" in page2, "the filter lost the void")
    f.expect("listed void reason" not in client(admin_id()).get("/payments/voids?kind=topup").get_data(as_text=True), "the kind filter does not filter")
    f.done()


def _money_tokens(html):
    """Every amount with two decimals shown on a page, as a sorted list (the report totals and rows), without the page chrome."""
    body = html[html.find("<main"):] if "<main" in html else html
    return sorted(re.findall(r"\d[\d,]*\.\d\d", re.sub(r"<script.*?</script>", "", body, flags=re.S)))


@test("S6.totals_before_after", "S6 part 5 (voiding returns every report to exactly what it was before the money came in: payments list, dashboard, daily report, reports, profit, accounting summary, cashflow; for a reseller renewal, a receipt with a charge and a recharge)")
def t_s6_totals():
    f = Failures()
    adm = client(admin_id())
    # the Ledger page is left out on purpose: it is the HISTORY of balance movements, and a void adds its own reversing lines to it (append-only)
    pages = ["/payments", "/reports", "/reports?tab=profit", "/reports/daily", "/accounting/summary", "/cashflow"]

    def snap():
        return {u: _money_tokens(adm.get(u).get_data(as_text=True)) for u in pages}

    def same(label, a, b):
        for u in pages:
            if a[u] != b[u]:
                extra = [x for x in b[u] if x not in a[u]][:4]
                f.expect(False, "%s: %s differs after the void (new figures %s)" % (label, u, extra))
    rid, rname = mk_reseller(5000)
    sid = cust("tb1", created_by=rname)
    base = snap()
    pid = _renew(sid, amount="613.37")
    during = snap()
    f.expect(any(during[u] != base[u] for u in pages), "set-up: the renewal changed no report at all")
    f.expect(_void(pid, "totals check")[0] == "ok", "void refused")
    same("reseller renewal", base, snap())
    s2 = cust("tb2")
    run("INSERT INTO sub_charges (subscriber_id, name, amount) VALUES (%s,'Cable',211.11)", (s2,))
    base2 = snap()
    pay(mk_collector(), s2, 711.11, uniq("tb"))
    c = one("SELECT id FROM collections WHERE subscriber_id=%s ORDER BY id DESC LIMIT 1", (s2,))
    f.expect(_void_c(c["id"], "totals check")[0] == "ok", "receipt void refused")
    after2 = snap()
    for u in pages:
        if u in ("/payments", "/reports", "/reports?tab=profit", "/accounting/summary"):   # lists of receipts/collections are another module: only the payment figures are compared
            f.expect(base2[u] == after2[u], "receipt: %s differs after the void" % u)
    base3 = snap()
    trx = new_trx()
    adm.post("/bkash-payments/add", data={"_csrf": "ci", "user_id": str(rid), "trx_id": trx, "amount": "422.22", "note": "totals"})
    lid = one("SELECT ledger_id FROM topups WHERE trx_id=%s", (trx,))["ledger_id"]
    f.expect(snap()["/cashflow"] != base3["/cashflow"], "set-up: the recharge changed no cashflow figure")
    adm.post("/cashflow/topup/%d/correct" % lid, data={"_csrf": "ci", "amount": "0", "reason": "totals check", "allow_negative": "1"})
    after3 = snap()
    for u in ("/payments", "/reports", "/reports/daily", "/accounting/summary"):
        f.expect(base3[u] == after3[u], "recharge: %s differs after the cancel" % u)
    f.done()


# ---- S7: reconciliation job, append-only void tables, audit retention (constraints: tests/test_guarded_constraints.sh)
def _rec_run(by="test"):
    import reconcile
    c = X["db"].connect()
    try:
        with c.cursor() as cur:
            res = reconcile.run(cur, by)
        c.commit()
    finally:
        c.close()
    return res


def _findings(run_id, check=None):
    sql = "SELECT * FROM reconcile_findings WHERE run_id=%s" + (" AND check_name=%s" if check else "")
    return list(allq(sql, (run_id, check) if check else (run_id,)))


@test("S7.reconcile_agrees_after_real_flows", "S7 / N-05 (after real bookings through every route and their voids, the balances agree with their ledgers: no mismatch concerns any customer or seller these flows touched)")
def t_s7_clean():
    f = Failures()
    adm = client(admin_id())
    rid, rname = mk_reseller(5000)
    sids = [cust("rc1"), cust("rc1", created_by=rname), cust("rc1", created_by=rname), cust("rc1")]
    mine = {one("SELECT username u FROM subscribers WHERE id=%s", (i,))["u"] for i in sids} | {rname}
    pid1 = _renew(sids[0])
    _renew(sids[1])
    pay(mk_collector(), sids[2], 500, uniq("rc"))
    adm.post("/subscribers/%d/balance" % sids[3], data={"_csrf": "ci", "amount": "300", "method": "cash"})
    trx = new_trx()
    adm.post("/bkash-payments/add", data={"_csrf": "ci", "user_id": str(rid), "trx_id": trx, "amount": "250", "note": "rc"})
    lid = one("SELECT ledger_id FROM topups WHERE trx_id=%s", (trx,))["ledger_id"]
    _sms_pay(sids[3], new_trx(), 100)
    _portal_pay(cust("rc1"), new_trx())
    f.expect(_void(pid1, "rc void")[0] == "ok", "set-up: void refused")
    c = one("SELECT id FROM collections WHERE subscriber_id=%s ORDER BY id DESC LIMIT 1", (sids[2],))
    f.expect(_void_c(c["id"], "rc void")[0] == "ok", "set-up: receipt void refused")
    adm.post("/cashflow/topup/%d/correct" % lid, data={"_csrf": "ci", "amount": "0", "reason": "rc void", "allow_negative": "1"})
    res = _rec_run()
    sub_ids = {"sub_ledger #%d" % r["id"] for r in allq("SELECT id FROM sub_ledger WHERE subscriber_id IN (%s)" % ",".join(str(i) for i in sids))}
    usr_ids = {"user_ledger #%d" % r["id"] for r in allq("SELECT id FROM user_ledger WHERE user_id=%s", (rid,))}
    bad = []
    for fnd in _findings(res["id"]):
        if fnd["severity"] != "error":
            continue
        ref = fnd["ref"]
        if any(n in ref for n in mine) or ref in sub_ids or ref in usr_ids:
            bad.append((fnd["check_name"], ref, fnd["expected"], fnd["found"]))
    f.expect(not bad, "the job reports mismatches in records these routes wrote: %s" % (bad[:6],))
    f.done()


@test("S7.reconcile_detects_and_changes_nothing", "S7 / N-05 / D-S7-4 (each kind of mismatch is reported with both numbers; the job changes no money row; a second run reports the same)")
def t_s7_detect():
    f = Failures()
    sid = cust("rc2")
    un = one("SELECT username u FROM subscribers WHERE id=%s", (sid,))["u"]
    run("UPDATE subscribers SET balance = 77.00 WHERE id=%s", (sid,))                                    # a balance with no ledger line
    rid, rname = mk_reseller(100)
    run("INSERT INTO user_ledger (user_id, amount, balance_after, method, note, created_by) VALUES (%s, 50, 999, 'cash', 'bad chain', 'admin')", (rid,))
    pid = run("INSERT INTO payments (subscriber_id, username, amount, days_added, method, note, received_by, voided_at) VALUES (%s,%s,9,0,'cash','x','admin',NOW())", (sid, un))
    v = run("INSERT INTO payment_voids (source_table, source_id, kind, reason, voided_by) VALUES ('payments', %s, 'payment', 'planted', 'x')", (pid + 100000,))
    run("INSERT INTO topups (user_id, amount, fee, token, payment_id, trx_id, status) VALUES (%s,10,0,%s,%s,%s,'completed')", (rid, uniq("tt"), uniq("PAY"), new_trx()))
    run("INSERT INTO topups (user_id, amount, fee, token, payment_id, status, created_at) VALUES (%s,10,0,%s,%s,'pending_reconciliation', NOW())", (rid, uniq("tt"), uniq("PAY")))
    before = _money_state()
    r1 = _rec_run()
    f.expect(_money_state() == before, "the job changed a money table")
    got = {(x["check_name"], x["ref"]) for x in _findings(r1["id"])}
    f.expect(any(c == "customer_balance" and un in ref for c, ref in got), "a balance with no ledger line was not reported")
    cb = [x for x in _findings(r1["id"], "customer_balance") if un in x["ref"]]
    f.expect(cb and cb[0]["expected"] in ("0", "0.00") and cb[0]["found"] == "77.00", "the customer finding does not show both numbers: %s" % (cb[:1],))
    f.expect(any(c == "seller_balance" and rname in ref for c, ref in got) or any(c == "user_ledger_chain" for c, ref in got), "a broken seller ledger was not reported")
    f.expect(any(c == "void_marked_without_record" and ("#%d" % pid) in ref for c, ref in got), "a payment marked void without a record was not reported")
    f.expect(any(c == "void_without_lines" and ("#%d" % v) in ref for c, ref in got), "a void without lines was not reported")
    f.expect(any(c == "booked_without_claim" for c, ref in got), "a completed top-up without a claim was not reported")
    f.expect(any(c == "waiting_for_reconciliation" and x["severity"] == "info" for c, ref in got for x in _findings(r1["id"], c)), "a payment waiting for reconciliation was not listed as an open item")
    r2 = _rec_run()
    g1 = {(x["check_name"], x["ref"], x["expected"], x["found"]) for x in _findings(r1["id"])}
    g2 = {(x["check_name"], x["ref"], x["expected"], x["found"]) for x in _findings(r2["id"])}
    f.expect(g1 == g2, "a second run found different things (%d vs %d findings)" % (len(g1), len(g2)))
    f.expect(r2["id"] > r1["id"] and one("SELECT finished_at f FROM reconcile_runs WHERE id=%s", (r1["id"],))["f"] is not None, "the run record is incomplete")
    f.done()


@test("S7.reconcile_page_and_daily", "S7 (the Reconcile page is Administrator-only, shows the findings and runs on a button; the daily call runs once per 20 hours)")
def t_s7_page():
    import reconcile
    f = Failures()
    sid = cust("rc3")
    un = one("SELECT username u FROM subscribers WHERE id=%s", (sid,))["u"]
    run("UPDATE subscribers SET balance = 13.00 WHERE id=%s", (sid,))
    rid, rname = mk_reseller(10)
    f.expect(client(rid).get("/accounting/reconcile").status_code == 403 and client(rid).post("/accounting/reconcile", data={"_csrf": "ci"}).status_code == 403, "a non-administrator reached the Reconcile page")
    n0 = one("SELECT COUNT(*) c FROM reconcile_runs")["c"]
    client(admin_id()).post("/accounting/reconcile", data={"_csrf": "ci"})
    f.expect(one("SELECT COUNT(*) c FROM reconcile_runs")["c"] == n0 + 1, "the button did not make a run")
    page = client(admin_id()).get("/accounting/reconcile").get_data(as_text=True)
    f.expect(un in page and "Customer balance" in page and "never changes a balance" in page, "the page does not show the finding")
    f.expect("Reconcile" in client(admin_id()).get("/payments").get_data(as_text=True), "no Reconcile button on Payments")
    c = X["db"].connect()
    try:
        with c.cursor() as cur:
            f.expect(reconcile.run_if_due(c, cur) is None, "the daily call ran again within 20 hours")
            cur.execute("UPDATE reconcile_runs SET started_at = NOW() - INTERVAL 21 HOUR")
            c.commit()
            f.expect(reconcile.run_if_due(c, cur) is not None, "the daily call did not run when it was due")
    finally:
        c.close()
    f.done()


@test("S7.void_tables_append_only", "S7 / D-S7-2 (the database itself refuses to change or delete a void or a void line; only refund_due and trx_released may be added to a void)")
def t_s7_triggers():
    import pymysql
    f = Failures()
    v = run("INSERT INTO payment_voids (source_table, source_id, kind, reason, voided_by) VALUES ('payments', %s, 'payment', 'trigger test', 'x')", (900000 + _uniq["n"],))
    ln = run("INSERT INTO void_lines (void_id, table_name, row_id, amount, effect) VALUES (%s, 'payments', 1, 1, 'e')", (v,))
    for label, sql, args in (("a void's reason changed", "UPDATE payment_voids SET reason='changed' WHERE id=%s", (v,)),
                             ("a void's source changed", "UPDATE payment_voids SET source_id=source_id+1 WHERE id=%s", (v,)),
                             ("a void deleted", "DELETE FROM payment_voids WHERE id=%s", (v,)),
                             ("a void line changed", "UPDATE void_lines SET amount=2 WHERE id=%s", (ln,)),
                             ("a void line deleted", "DELETE FROM void_lines WHERE id=%s", (ln,))):
        try:
            run(sql, args)
            f.expect(False, "%s: the database accepted it" % label)
        except pymysql.err.OperationalError as e:
            f.expect("append-only" in str(e), "%s: refused, but not by the trigger (%s)" % (label, str(e)[:80]))
    run("UPDATE payment_voids SET refund_due = 5, trx_released = 'LATEFACT01' WHERE id=%s", (v,))
    f.expect(float(one("SELECT refund_due r FROM payment_voids WHERE id=%s", (v,))["r"]) == 5, "refund_due could not be added to a void")
    f.done()


@test("S7.audit_retention", "S7 / U-05 / D-S7-3 (the nightly purge keeps the audit log for 5 years, not 365 days)")
def t_s7_audit():
    import maintenance
    f = Failures()
    run("INSERT INTO audit_log (admin, action, target, detail, created_at) VALUES ('t','s7_keep','a','2 years old', NOW() - INTERVAL 730 DAY), ('t','s7_keep','b','4 years old', NOW() - INTERVAL 1460 DAY), ('t','s7_drop','c','6 years old', NOW() - INTERVAL 2200 DAY)")
    c = X["db"].connect()
    try:
        with c.cursor() as cur:
            maintenance.purge_audit(cur)
        c.commit()
    finally:
        c.close()
    f.expect(one("SELECT COUNT(*) c FROM audit_log WHERE action='s7_keep'")["c"] == 2, "a row younger than 5 years was purged")
    f.expect(one("SELECT COUNT(*) c FROM audit_log WHERE action='s7_drop'")["c"] == 0, "a row older than 5 years was kept")
    f.done()


@test("S7.integrity_scan_file", "S7 (deploy/scan-integrity.sql is two read-only SELECTs and counts what would break each constraint)", kind="control")
def t_s7_scan():
    path = os.path.join(ROOT, "deploy", "scan-integrity.sql")
    assert os.path.isfile(path), "deploy/scan-integrity.sql does not exist"
    code = re.sub(r"--[^\n]*", "", open(path, encoding="utf-8").read())
    stmts = [x.strip() for x in code.split(";") if x.strip()]
    bad = set(re.findall(r"[A-Za-z_]+", code.upper())) & {"INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "CREATE", "TRUNCATE", "REPLACE", "GRANT", "CALL"}
    assert not bad and len(stmts) == 2, "must be two read-only SELECTs; found %d, write words %s" % (len(stmts), sorted(bad))
    sid = cust("sc1")
    run("INSERT INTO topups (user_id, amount, fee, token, payment_id, status) VALUES (%s,0,0,%s,%s,'pending')", (X["reseller"], uniq("tt"), uniq("PAY")))
    rows = {r["constraint_name"]: r["breaking_rows"] for r in allq(stmts[0])}
    assert rows.get("chk_topups_amount", 0) >= 1, "the scan does not count a zero top-up"
    list(allq(stmts[1]))


# ---- S8: portal and gateway edge cases (E10, E18) and a stuck SMS row (U-03); E17 is tests/test_maint_pause.sh
def _sweep():
    app, B = X["app"], X["B"]
    with app.test_request_context("/"):
        return B.sweep()


@test("S8.deleted_customer_payment", "S8 / E10 (bKash money for a customer who no longer exists is held for an Administrator, not retried for ever; nothing is booked and no claim is made; reconcile refuses it with a clear message)")
def t_s8_e10():
    f = Failures()
    app, core, B = X["app"], X["core"], X["B"]
    sid = cust("e10")
    pid = run("INSERT INTO portal_payments (subscriber_id, amount, fee, days, token, payment_id) VALUES (%s,500,0,30,%s,%s)", (sid, uniq("pt"), uniq("PAY")))
    run("DELETE FROM sub_ledger WHERE subscriber_id=%s", (sid,))
    run("DELETE FROM subscribers WHERE id=%s", (sid,))
    trx = new_trx()
    claims0 = one("SELECT COUNT(*) c FROM trx_claims")["c"]
    with app.test_request_context("/"):
        got = B.settle_portal(core.q("SELECT * FROM portal_payments WHERE id=%s", (pid,), one=True), {"trxID": trx, "amount": "500.00", "transactionStatus": "Completed", "paymentID": "X"})
    row = one("SELECT status, message, gateway_response FROM portal_payments WHERE id=%s", (pid,))
    f.expect(got is False and row["status"] == "pending_reconciliation", "the payment of a deleted customer is %s (should be held)" % row["status"])
    f.expect("no longer exists" in (row["message"] or "") and row["gateway_response"], "the hold does not say why or keep bKash's answer: %s" % (row,))
    f.expect(one("SELECT COUNT(*) c FROM trx_claims")["c"] == claims0 and claim_of(trx) is None, "a claim was made")
    code = client(admin_id()).post("/settings/gateway/reconcile/portal/%d" % pid, data={"_csrf": "ci", "trx_id": trx}).status_code
    row2 = one("SELECT status FROM portal_payments WHERE id=%s", (pid,))
    f.expect(row2["status"] == "pending_reconciliation" and claim_of(trx) is None, "reconcile booked a payment for a deleted customer")
    n = one("SELECT COUNT(*) c FROM audit_log WHERE action='bkash_pending_reconciliation'")["c"]
    f.expect(n >= 1, "no audit line for the hold")
    f.done()


@test("S8.stuck_payment_held", "S8 / E18 (a bKash payment still pending after 3 days is held for the Administrator, who can ask bKash again or close it as not paid; a younger one is untouched; a payment bKash said was paid cannot be closed)")
def t_s8_e18():
    f = Failures()
    app, core, B = X["app"], X["core"], X["B"]
    old = run("INSERT INTO topups (user_id, amount, fee, token, payment_id, created_at) VALUES (%s,300,0,%s,%s, NOW() - INTERVAL 4 DAY)", (X["reseller"], uniq("tt"), uniq("PAY")))
    new = run("INSERT INTO topups (user_id, amount, fee, token, payment_id, created_at) VALUES (%s,300,0,%s,%s, NOW() - INTERVAL 1 DAY)", (X["reseller"], uniq("tt"), uniq("PAY")))
    n = _sweep()
    so, sn = one("SELECT status, message FROM topups WHERE id=%s", (old,)), one("SELECT status FROM topups WHERE id=%s", (new,))
    f.expect(so["status"] == "pending_reconciliation" and "did not confirm" in so["message"], "the 4-day-old payment is %s (should be held)" % (so,))
    f.expect(sn["status"] == "pending", "a 1-day-old payment was touched")
    f.expect(n >= 1, "sweep did not count the held payment")
    f.expect(_sweep() == 0 or one("SELECT status s FROM topups WHERE id=%s", (old,))["s"] == "pending_reconciliation", "a second sweep moved it again")
    adm = client(admin_id())
    rbal = balance_of("panel_admins", X["reseller"])
    keep, keep_cfg = B.confirm, B.configured
    try:
        B.configured = lambda: True                                   # the test panel has no bKash credentials
        B.confirm = lambda pid, flow="", ref=0: ("unknown", {})
        adm.post("/settings/gateway/recheck/topup/%d" % old, data={"_csrf": "ci"})
        f.expect(one("SELECT status s FROM topups WHERE id=%s", (old,))["s"] == "pending_reconciliation", "'no answer' changed the payment")
        B.confirm = lambda pid, flow="", ref=0: ("completed", {"trxID": new_trx_val, "amount": "300.00", "transactionStatus": "Completed", "statusCode": "0000", "paymentID": pid})
        new_trx_val = new_trx()
        adm.post("/settings/gateway/recheck/topup/%d" % old, data={"_csrf": "ci"})
    finally:
        B.confirm, B.configured = keep, keep_cfg
    f.expect(one("SELECT status s FROM topups WHERE id=%s", (old,))["s"] == "completed" and abs(balance_of("panel_admins", X["reseller"]) - rbal - 300) < 0.01, "asking bKash again did not book a confirmed payment once")
    old2 = run("INSERT INTO topups (user_id, amount, fee, token, payment_id, created_at) VALUES (%s,300,0,%s,%s, NOW() - INTERVAL 5 DAY)", (X["reseller"], uniq("tt"), uniq("PAY")))
    _sweep()
    adm.post("/settings/gateway/close/topup/%d" % old2, data={"_csrf": "ci", "reason": "x"})
    f.expect(one("SELECT status s FROM topups WHERE id=%s", (old2,))["s"] == "pending_reconciliation", "a payment was closed without a reason")
    adm.post("/settings/gateway/close/topup/%d" % old2, data={"_csrf": "ci", "reason": "not found on bKash"})
    f1 = one("SELECT status s, message m FROM topups WHERE id=%s", (old2,))
    f.expect(f1["s"] == "failed" and "not paid" in f1["m"], "the payment was not closed as not paid: %s" % (f1,))
    paid_row, _, _ = held("topup")                                   # bKash said Completed, the TrxID was missing
    adm.post("/settings/gateway/close/topup/%d" % paid_row, data={"_csrf": "ci", "reason": "not found on bKash"})
    f.expect(one("SELECT status s FROM topups WHERE id=%s", (paid_row,))["s"] == "pending_reconciliation", "a payment bKash said was paid was closed as not paid")
    rid, rname = mk_reseller(10)
    code = client(rid).post("/settings/gateway/close/topup/%d" % old2, data={"_csrf": "ci", "reason": "no"}).status_code
    f.expect(code == 403, "a non-administrator could use the close route (HTTP %s)" % code)
    f.done()


@test("S8.stuck_sms_released", "S8 / U-03 (an SMS payment left 'working' by a stopped service for over 10 minutes goes under 'Needs a match'; a fresh one is left alone; it can then be booked by hand)")
def t_s8_u03():
    import maintenance
    f = Failures()
    sid = cust("u03")
    uname = one("SELECT username u FROM subscribers WHERE id=%s", (sid,))["u"]
    stuck, fresh = new_trx(), new_trx()
    a = run("INSERT INTO sms_payments (trx_id, amount, status, sms_text, paid_at, created_at) VALUES (%s,500,'working','',NOW(), NOW() - INTERVAL 30 MINUTE)", (stuck,))
    b = run("INSERT INTO sms_payments (trx_id, amount, status, sms_text, paid_at, created_at) VALUES (%s,500,'working','',NOW(), NOW() - INTERVAL 2 MINUTE)", (fresh,))
    c = X["db"].connect()
    try:
        with c.cursor() as cur:
            n = maintenance.release_stuck_sms(cur)
        c.commit()
    finally:
        c.close()
    f.expect(n >= 1 and one("SELECT status s FROM sms_payments WHERE id=%s", (a,))["s"] == "unmatched", "the stuck SMS was not released")
    f.expect(one("SELECT status s FROM sms_payments WHERE id=%s", (b,))["s"] == "working", "a fresh working SMS was touched")
    client(admin_id()).post("/settings/bkash-sms/%d/apply" % a, data={"_csrf": "ci", "username": uname})
    f.expect(one("SELECT status s FROM sms_payments WHERE id=%s", (a,))["s"] in ("renewed", "balance"), "the released SMS could not be booked by hand")
    f.done()


# ---- E25: a bKash payment that is pending in the backup, after a restore (S5's TrxID registry is what keeps it to one booking)
@test("E25.pending_after_restore", "E25 (payments pending in the backup, paid and booked after it, the restore removes the booking: the panel's check books each TrxID once, not twice, whoever else booked it first, in any order, even with two checks at once; bKash saying failed or nothing changes nothing; the restore notice tells the truth)")
def t_e25():
    import backuplib as bl
    B = X["B"]
    f = Failures()
    # ---- before the backup: pending rows with a payment ID each
    rid, rname = mk_reseller(5000)
    cases = {}

    def pend_portal(tag, owner="admin"):
        sid = cust("e25" + tag, created_by=owner)
        pid = run("INSERT INTO portal_payments (subscriber_id, amount, fee, days, token, payment_id, created_at) VALUES (%s,500,0,30,%s,%s, NOW() - INTERVAL 1 HOUR)", (sid, uniq("pt"), uniq("PAY")))
        cases[tag] = {"row": pid, "sid": sid, "pay": one("SELECT payment_id p FROM portal_payments WHERE id=%s", (pid,))["p"], "trx": new_trx(), "flow": "portal"}
    for tag in ("a", "b", "c", "d", "e", "f"):
        pend_portal(tag, rname if tag == "a" else "admin")
    tid = run("INSERT INTO topups (user_id, amount, fee, token, payment_id, created_at) VALUES (%s,300,0,%s,%s, NOW() - INTERVAL 1 HOUR)", (rid, uniq("tt"), uniq("PAY")))
    cases["t"] = {"row": tid, "pay": one("SELECT payment_id p FROM topups WHERE id=%s", (tid,))["p"], "trx": new_trx(), "flow": "topup"}
    bal_seller0 = balance_of("panel_admins", rid)
    name = _raw_dump_gz("manual")
    # ---- after the backup: bKash confirms and the panel books every one of them (all of this is lost by the restore)
    app, core = X["app"], X["core"]

    def answer(c):
        return {"trxID": c["trx"], "amount": "%.2f" % (300 if c["flow"] == "topup" else 500), "transactionStatus": "Completed", "statusCode": "0000", "paymentID": c["pay"]}
    for c in cases.values():
        with app.test_request_context("/"):
            tbl = "portal_payments" if c["flow"] == "portal" else "topups"
            (B.settle_portal if c["flow"] == "portal" else B.settle_topup)(core.q("SELECT * FROM %s WHERE id=%%s" % tbl, (c["row"],), one=True), answer(c))
    bal_after_booking = balance_of("panel_admins", rid)
    f.expect(all(claim_of(c["trx"]) for c in cases.values()), "set-up: the bookings after the backup have no claims")
    _job_restore(name)
    f.expect(all(claim_of(c["trx"]) is None for c in cases.values()), "the restore left claims of bookings it removed")
    f.expect(all(one("SELECT status s FROM %s WHERE id=%%s" % ("portal_payments" if c["flow"] == "portal" else "topups"), (c["row"],))["s"] == "pending" for c in cases.values()), "the rows are not pending after the restore")
    f.expect(abs(balance_of("panel_admins", rid) - bal_seller0) < 0.01, "the seller balance is not the backup's")
    # ---- the notice
    note = bl.after_restore()
    f.expect("only once" in note and "may book it again" not in note, "the restore notice does not tell the truth about the check: %r" % note[-300:])
    f.expect(cases["a"]["pay"] in note, "the notice does not list the pending payments")
    # ---- after the restore: other routes book some of the TrxIDs first
    attempt("collector", cases["b"]["trx"])                                   # b: booked by hand first, the sweep comes later
    attempt("bKash SMS", cases["c"]["trx"])                                   # c: an SMS got there first
    ANSWERS = {}
    for tag, c in cases.items():
        ANSWERS[c["pay"]] = ("completed", answer(c))
    ANSWERS[cases["d"]["pay"]] = ("failed", {"statusMessage": "refused"})     # d: bKash says it failed
    ANSWERS[cases["e"]["pay"]] = ("unknown", {})                              # e: bKash cannot be asked
    keep, keep_cfg = B.confirm, B.configured
    try:
        B.configured = lambda: True
        B.confirm = lambda pid, flow="", ref=0: ANSWERS[pid]
        together([_sweep, _sweep])                                            # two checks at the same moment (also covers f and t)
        _sweep()                                                              # and again
    finally:
        B.confirm, B.configured = keep, keep_cfg
    tbl = lambda c: "portal_payments" if c["flow"] == "portal" else "topups"
    st = {tag: one("SELECT status s, message m FROM %s WHERE id=%%s" % tbl(c), (c["row"],)) for tag, c in cases.items()}
    f.expect(st["a"]["s"] == "completed" and len(booked_rows(cases["a"]["trx"])) == 1 and len(payments(cases["a"]["sid"])) == 1, "a: pending row booked %s times (%s)" % (len(payments(cases["a"]["sid"])), st["a"]["s"]))
    for tag in ("b", "c"):
        f.expect(st[tag]["s"] == "failed" and "already booked" in st[tag]["m"], "%s: the sweep did not refuse a TrxID that was booked first (%s)" % (tag, st[tag]))
        f.expect(len(booked_rows(cases[tag]["trx"])) == 1 and not payments(cases[tag]["sid"]), "%s: the TrxID was booked twice, or the customer was renewed by the gateway row" % tag)
    f.expect(st["d"]["s"] == "failed" and not payments(cases["d"]["sid"]) and claim_of(cases["d"]["trx"]) is None, "d: a failed payment was booked or claimed")
    f.expect(st["e"]["s"] == "pending" and not payments(cases["e"]["sid"]), "e: a payment bKash could not be asked about changed (%s)" % st["e"]["s"])
    f.expect(st["f"]["s"] == "completed" and len(payments(cases["f"]["sid"])) == 1 and len(booked_rows(cases["f"]["trx"])) == 1, "f: two checks at once booked it %d times" % len(payments(cases["f"]["sid"])))
    f.expect(st["t"]["s"] == "completed" and len(booked_rows(cases["t"]["trx"])) == 1, "t: the top-up was not booked exactly once")
    # the seller: his credit and cost for 'a' and the top-up 't', each once (what they were right after the first booking)
    f.expect(abs(balance_of("panel_admins", rid) - bal_after_booking) < 0.01, "the seller balance is %.2f (it was %.2f after the original bookings: each credited once)" % (balance_of("panel_admins", rid), bal_after_booking))
    f.expect(one("SELECT COUNT(*) c FROM trx_claims WHERE source_id IN (%s,%s) AND source IN ('portal','topup') AND trx_norm IN (%s)" % (cases["a"]["row"], cases["t"]["row"], ",".join("'%s'" % cases[k]["trx"] for k in ("a", "t"))))["c"] == 2, "a and t do not have exactly one claim each")
    f.done()


# ============================================================================================ setup and runner
# ----------------------------------------------------------------------------------------------- N-03: the bKash SMS endpoint
def _n03_set(**kv):
    for k, v in kv.items():
        run("INSERT INTO settings (skey, svalue) VALUES (%s, %s) ON DUPLICATE KEY UPDATE svalue = VALUES(svalue)", (k, str(v)))


def _n03_reset():
    _n03_set(bksms_token="n03-token", bksms_path_token="1", bksms_max_each="0", bksms_max_day="0", bksms_max_age_hours="0", bksms_on="1")


def _n03_text(sid, trx, amount=500, hours_ago=None):
    """A bKash 'received' SMS for this customer; hours_ago is the time written inside it (None: no time in the text)."""
    app, core = X["app"], X["core"]
    with app.test_request_context("/"):
        code = core.sub_code(sid)
    t = "You have received payment Tk %.2f from 01999000111. Ref %s. Fee Tk 0.00. Balance Tk 9,000.00. TrxID %s" % (amount, code, trx)
    if hours_ago is not None:
        from datetime import datetime, timedelta
        t += " at " + (datetime.now() - timedelta(hours=hours_ago)).strftime("%d/%m/%Y %H:%M")
    return t


def _n03_post(path, text, headers=None, ip="10.30.0.1"):
    return X["app"].test_client().post(path, data={"text": text, "from": "bKash"}, headers=headers or {}, environ_overrides={"REMOTE_ADDR": ip})


def _n03_audits(action, ip=None):
    if ip:
        return one("SELECT COUNT(*) c FROM audit_log WHERE action=%s AND ip=%s", (action, ip))["c"]
    return one("SELECT COUNT(*) c FROM audit_log WHERE action=%s", (action,))["c"]


@test("N03.header_mode", "N-03: the token can be kept out of the address; switching makes a new token and the address form is refused", kind="control")
def t_n03_header():
    f = Failures()
    _n03_reset()
    try:
        s1, s2, s3, s4, s5 = (cust("n3") for _ in range(5))
        # default (not set / on): the address form books, as before
        f.expect(_n03_post("/sms-in/n03-token", _n03_text(s1, new_trx())).status_code == 200 and bool(payments(s1)), "the address form stopped booking while it is still on")
        adm = client(admin_id())
        r = adm.post("/settings/bkash-sms", data={"_csrf": "ci", "bksms_on": "1", "bksms_senders": "bKash", "path_mode": "header"})
        new = one("SELECT svalue v FROM settings WHERE skey='bksms_token'")["v"]
        f.expect(r.status_code in (200, 302) and new != "n03-token" and one("SELECT svalue v FROM settings WHERE skey='bksms_path_token'")["v"] == "0",
                 "switching to header mode did not make a new token / turn the address form off")
        page = adm.get("/settings/bkash-sms").get_data(as_text=True)
        f.expect(("/sms-in/" + new) not in page and new in page and "n03-token" not in page,
                 "the settings page still prints the token inside an address (or lost the token)")
        before = _money_state()
        old_p = _n03_post("/sms-in/n03-token", _n03_text(s2, new_trx()))
        new_p = _n03_post("/sms-in/" + new, _n03_text(s2, new_trx()))
        f.expect(old_p.status_code == 403 and new_p.status_code == 403 and before == _money_state(),
                 "the address form was accepted in header mode (%s / %s) or changed money" % (old_p.status_code, new_p.status_code))
        f.expect("X-Token" in new_p.get_data(as_text=True) and "n03-token" not in new_p.get_data(as_text=True) and new not in new_p.get_data(as_text=True),
                 "the refusal for the right token in the address does not point to the header, or prints a token")
        f.expect(_n03_post("/sms-in", _n03_text(s2, new_trx()), {"X-Token": "n03-token"}).status_code == 403, "the OLD token worked in the header")
        f.expect(_n03_post("/sms-in", _n03_text(s3, new_trx()), {"X-Token": new}).status_code == 200 and bool(payments(s3)), "X-Token did not book")
        f.expect(_n03_post("/sms-in", _n03_text(s4, new_trx()), {"Authorization": "Bearer " + new}).status_code == 200 and bool(payments(s4)), "Bearer did not book")
        f.expect(not payments(s2), "a refused request booked money")
        # the audit log names the problem without a token
        f.expect(_n03_audits("bkash_sms_pathoff") == 1, "the phone still using the address is not named once in the audit log")
        bad = one("SELECT COUNT(*) c FROM audit_log WHERE detail LIKE %s OR target LIKE %s", ("%" + new + "%", "%" + new + "%"))["c"]
        f.expect(bad == 0, "the token is in the audit log")
        # and back: the address form again, with a new token again
        adm.post("/settings/bkash-sms", data={"_csrf": "ci", "bksms_on": "1", "bksms_senders": "bKash", "path_mode": "path"})
        new2 = one("SELECT svalue v FROM settings WHERE skey='bksms_token'")["v"]
        f.expect(new2 != new and _n03_post("/sms-in/" + new2, _n03_text(s5, new_trx())).status_code == 200 and bool(payments(s5)), "allowing the address form again did not work")
    finally:
        _n03_reset()
    f.done()


@test("N03.limits", "N-03: a payment above the limit for one SMS or the day is held for one click; two at once cannot both slip under", kind="control")
def t_n03_limits():
    import threading
    f = Failures()
    _n03_reset()
    try:
        a, b, c, d = (cust("n3") for _ in range(4))
        _n03_set(bksms_max_each=300)
        t1 = new_trx()
        r = _n03_post("/sms-in/n03-token", _n03_text(a, t1))
        row = one("SELECT * FROM sms_payments WHERE trx_id=%s", (t1,))
        f.expect(r.status_code == 200 and row["status"] == "unmatched" and row["subscriber_id"] == a and row["message"].startswith("Held") and not payments(a),
                 "a payment above the limit for one SMS was booked or not held with the customer filled in (%s)" % (row and row["status"]))
        f.expect(_n03_audits("bkash_sms_held") >= 1, "the hold is not in the audit log")
        uname = one("SELECT username u FROM subscribers WHERE id=%s", (a,))["u"]
        client(admin_id()).post("/settings/bkash-sms/%d/apply" % row["id"], data={"_csrf": "ci", "username": uname})
        f.expect(bool(payments(a)) and one("SELECT status s FROM sms_payments WHERE id=%s", (row["id"],))["s"] in ("renewed", "balance"),
                 "the held payment cannot be booked with one click")
        # the day's total
        run("UPDATE sms_payments SET created_at = created_at - INTERVAL 3 DAY")            # earlier tests' bookings are not today's
        _n03_set(bksms_max_each=0, bksms_max_day=800)
        r1 = _n03_post("/sms-in/n03-token", _n03_text(b, new_trx()))
        t2 = new_trx()
        r2 = _n03_post("/sms-in/n03-token", _n03_text(c, t2))
        f.expect(bool(payments(b)) and not payments(c) and one("SELECT status s FROM sms_payments WHERE trx_id=%s", (t2,))["s"] == "unmatched",
                 "the second 500 was not held by the 800 daily limit")
        t3 = new_trx()                                                # 250 is less than the package: it goes to the balance, not a payment row
        f.expect(_n03_post("/sms-in/n03-token", _n03_text(d, t3, amount=250)).status_code == 200
                 and one("SELECT status s FROM sms_payments WHERE trx_id=%s", (t3,))["s"] == "balance",
                 "an SMS that fits under the daily limit was held")
        # two at once, room for one
        run("UPDATE sms_payments SET created_at = created_at - INTERVAL 3 DAY")
        _n03_set(bksms_max_day=600)
        e, g2 = cust("n3"), cust("n3")
        out = {}

        trxs = {"e": new_trx(), "g": new_trx()}

        def go(k, sid):
            out[k] = _n03_post("/sms-in/n03-token", _n03_text(sid, trxs[k], amount=400), ip="10.30.0.%d" % (10 + len(out))).status_code
        ths = [threading.Thread(target=go, args=(k, s)) for k, s in (("e", e), ("g", g2))]
        [t.start() for t in ths]
        [t.join() for t in ths]
        booked = one("SELECT COUNT(*) c FROM sms_payments WHERE trx_id IN (%s, %s) AND status IN ('renewed','balance')", (trxs["e"], trxs["g"]))["c"]
        f.expect(booked == 1, "%d of two simultaneous 400 SMS were booked under a 600 daily limit (HTTP %s)" % (booked, out))
    finally:
        _n03_reset()
    f.done()


@test("N03.freshness", "N-03: an SMS whose own time is old or in the future is held; no time in the text, or a recent one, books", kind="control")
def t_n03_age():
    f = Failures()
    _n03_reset()
    try:
        _n03_set(bksms_max_age_hours=48)
        old, fresh, fut, none = (cust("n3") for _ in range(4))
        t_old = new_trx()
        _n03_post("/sms-in/n03-token", _n03_text(old, t_old, hours_ago=72))
        _n03_post("/sms-in/n03-token", _n03_text(fresh, new_trx(), hours_ago=1))
        t_fut = new_trx()
        _n03_post("/sms-in/n03-token", _n03_text(fut, t_fut, hours_ago=-5))
        _n03_post("/sms-in/n03-token", _n03_text(none, new_trx()))
        f.expect(not payments(old) and one("SELECT status s FROM sms_payments WHERE trx_id=%s", (t_old,))["s"] == "unmatched", "an SMS 72 hours old was booked")
        f.expect(not payments(fut) and one("SELECT status s FROM sms_payments WHERE trx_id=%s", (t_fut,))["s"] == "unmatched", "an SMS from the future was booked")
        f.expect(bool(payments(fresh)), "a one-hour-old SMS was held")
        f.expect(bool(payments(none)), "an SMS with no time in the text was held")
        _n03_set(bksms_max_age_hours=0)                       # 0 = no check
        late = cust("n3")
        _n03_post("/sms-in/n03-token", _n03_text(late, new_trx(), hours_ago=500))
        f.expect(bool(payments(late)), "the age check cannot be switched off with 0")
    finally:
        _n03_reset()
    f.done()


@test("N03.bad_tokens", "N-03: ten wrong tokens from one address lock that address for a while, audited without the token; the phone's own address is never locked", kind="control")
def t_n03_throttle():
    f = Failures()
    _n03_reset()
    try:
        ip, sid, sid2 = "10.77.7.7", cust("n3"), cust("n3")
        guess = "guess-%s" % uniq("t")
        codes = [_n03_post("/sms-in/%s-%d" % (guess, i), "x", ip=ip).status_code for i in range(10)]
        f.expect(codes == [403] * 10, "the first ten wrong tokens answered %s" % codes)
        rows = _n03_audits("bkash_sms_badtoken", ip)
        f.expect(rows == 10, "%d audit rows for ten wrong tokens" % rows)
        f.expect(one("SELECT COUNT(*) c FROM audit_log WHERE detail LIKE %s OR target LIKE %s", ("%" + guess + "%", "%" + guess + "%"))["c"] == 0, "a wrong token was written to the audit log")
        r11 = _n03_post("/sms-in/n03-token", _n03_text(sid, new_trx()), ip=ip)
        f.expect(r11.status_code == 429 and not payments(sid), "the right token from the locked address answered %s or booked" % r11.status_code)
        f.expect(_n03_audits("bkash_sms_badtoken", ip) == 10, "a locked address can keep filling the audit log")
        f.expect(_n03_post("/sms-in/n03-token", _n03_text(sid2, new_trx()), ip="10.77.7.8").status_code == 200 and bool(payments(sid2)), "another address was locked too")
        run("UPDATE audit_log SET created_at = NOW() - INTERVAL 20 MINUTE WHERE action='bkash_sms_badtoken' AND ip=%s", (ip,))
        sid3 = cust("n3")
        f.expect(_n03_post("/sms-in/n03-token", _n03_text(sid3, new_trx()), ip=ip).status_code == 200 and bool(payments(sid3)), "the address stayed locked after the wait")
        # header mode: the office phone still on the address form is refused again and again but never locked out
        _n03_set(bksms_path_token="0")
        ph = "10.88.8.8"
        codes = [_n03_post("/sms-in/n03-token", _n03_text(sid3, new_trx()), ip=ph).status_code for _ in range(12)]
        f.expect(codes == [403] * 12, "the phone using the address form got %s" % codes)
        f.expect(_n03_post("/sms-in", _n03_text(cust("n3"), new_trx()), {"X-Token": "n03-token"}, ip=ph).status_code == 200, "the phone was locked out after using the old address")
    finally:
        _n03_reset()
    f.done()


# ----------------------------------------------------------------------------------------------- N-08: sign-in limits and one-time codes
def _n08_user(pw="Passw0rd-n08"):
    from werkzeug.security import generate_password_hash
    name = uniq("n8")
    return run("INSERT INTO panel_admins (username, full_name, password_hash, role, parent_id, created_by) VALUES (%s,%s,%s,'admin',NULL,'admin')",
               (name, name, generate_password_hash(pw))), name


@test("N08.backup_code_once", "N-08: one 2FA backup code signs in only one of two simultaneous requests", kind="control")
def t_n08_backup():
    import json, time
    import totp
    f = Failures()
    uid, _name = _n08_user()
    secret = totp.new_secret()
    codes = ["1234-5678", "8765-4321"]
    run("UPDATE panel_admins SET totp_secret=%s, totp_enabled=1, totp_backup_codes=%s, totp_last_step=0 WHERE id=%s",
        (X["db"].encrypt_value(secret), json.dumps([totp.hash_backup_code(c) for c in codes]), uid))

    def attempt(ip):
        c = X["app"].test_client()
        with c.session_transaction() as s:
            s["pending_uid"], s["pending_since"], s["csrf"] = uid, int(time.time()), "ci"
        c.post("/login/2fa", data={"_csrf": "ci", "code": codes[0]}, environ_overrides={"REMOTE_ADDR": ip})
        with c.session_transaction() as s:
            return s.get("uid") == uid
    for round_ in range(3):                     # a race is not certain each time: try it a few times with a fresh code
        run("UPDATE panel_admins SET totp_backup_codes=%s WHERE id=%s", (json.dumps([totp.hash_backup_code(c) for c in codes]), uid))
        out = together([lambda: attempt("10.81.0.1"), lambda: attempt("10.81.0.2"), lambda: attempt("10.81.0.3")])
        f.expect(out.count(True) == 1, "round %d: %d of 3 simultaneous requests signed in with ONE backup code (%s)" % (round_, out.count(True), out))
        left = json.loads(one("SELECT totp_backup_codes b FROM panel_admins WHERE id=%s", (uid,))["b"])
        f.expect(left == [totp.hash_backup_code(codes[1])], "round %d: the used code was not removed exactly once" % round_)
    f.done()


@test("N08.login_burst", "N-08: a burst of wrong passwords is counted before it is judged: no more failures are recorded than the limit allows", kind="control")
def t_n08_burst():
    f = Failures()
    uid, name = _n08_user()
    ip = "10.82.0.9"

    def attempt():
        c = X["app"].test_client()
        with c.session_transaction() as s:
            s["csrf"] = "ci"
        return c.post("/login", data={"_csrf": "ci", "username": name, "password": "wrong-password"}, environ_overrides={"REMOTE_ADDR": ip}).status_code
    out = together([attempt for _ in range(24)], wait=120)
    failed = one("SELECT COUNT(*) c FROM audit_log WHERE action='login_failed' AND target=%s", (name,))["c"]
    f.expect(failed == 8, "%d wrong passwords were recorded from one address in a burst of 24 (the limit is 8; answers %s)" % (failed, sorted(set(map(str, out)))))
    f.done()


@test("N08.switched_session", "N-08: a switched session ends when the REAL person's password is changed, and keeps going when only the other account's is", kind="control")
def t_n08_switched():
    f = Failures()
    real, _n = _n08_user()
    target = mk_real_collector()
    app = X["app"]
    c = client(target)
    with c.session_transaction() as s:
        s["real_uid"] = real
        s["sv"] = int(one("SELECT session_ver v FROM panel_admins WHERE id=%s", (real,))["v"] or 0)
    with app.test_request_context("/"):
        from flask import url_for
        home = url_for("dashboard")
    def ended(r):
        return r.status_code == 302 and "/login" in (r.headers.get("Location") or "")
    r = c.get(home)
    f.expect(not ended(r), "the switched session did not open the dashboard (%s %s)" % (r.status_code, r.headers.get("Location")))
    run("UPDATE panel_admins SET session_ver = session_ver + 1 WHERE id=%s", (target,))
    r = c.get(home)
    f.expect(not ended(r), "changing the OTHER account's password signed the switched session out (%s)" % r.status_code)
    run("UPDATE panel_admins SET session_ver = session_ver + 1 WHERE id=%s", (real,))
    r = c.get(home)
    f.expect(ended(r), "the REAL person's password change did not end the switched session (%s %s)" % (r.status_code, r.headers.get("Location")))
    f.done()


# ----------------------------------------------------------------------------------------------- N-15: disconnect queue
@test("N15.queue_limit_setting", "N-15: the time a queued disconnect may wait is a setting (default 24 hours); a row older than it is dropped and logged, a younger one stays", kind="control", order=127)
def t_n15_limit():
    import noc
    f = Failures()
    keep = noc._disconnect
    noc._disconnect = lambda row, secret, port: (False, "refused")
    run("DELETE FROM coa_queue WHERE username LIKE 'n15l-%%'")
    ip = "10.15.16.16"
    run("INSERT INTO nas (nasname, shortname, type, secret, description, group_id, coa_enabled) VALUES (%s, 'n15l-nas', 'other', 'n15-secret', '', 0, 1)", (ip,))
    for u in ("n15l-5h", "n15l-30h", "n15l-bad"):                  # a live session each: a queue row of an offline customer is cleared anyway
        run("INSERT INTO radacct (acctsessionid, acctuniqueid, username, nasipaddress, framedipaddress, acctstarttime, acctupdatetime) "
            "VALUES (%s, %s, %s, %s, '10.0.16.1', NOW() - INTERVAL 1 HOUR, NOW())", (u + "-s", u + "-u", u, ip))
    run("INSERT INTO coa_queue (username, reason, created_at) VALUES ('n15l-5h', 'renewal', NOW() - INTERVAL 5 HOUR), ('n15l-30h', 'renewal', NOW() - INTERVAL 30 HOUR)")
    conn = X["db"].connect()
    try:
        cur = conn.cursor()
        noc._failed_kicks.clear()
        noc._failed_loaded = False
        base = {"coa_port": "3799", "auto_kick_expired": "0", "coa_log": "1"}
        noc.coa_round(conn, cur, dict(base), set())                           # no setting: 24 hours
        conn.commit()
        f.expect(one("SELECT COUNT(*) c FROM coa_queue WHERE username='n15l-30h'")["c"] == 0, "default: a 30-hour-old row stayed")
        f.expect(one("SELECT COUNT(*) c FROM coa_queue WHERE username='n15l-5h'")["c"] == 1, "default: a 5-hour-old row was dropped")
        noc.coa_round(conn, cur, dict(base, coa_queue_max_hours="2"), set())   # 2 hours
        conn.commit()
        f.expect(one("SELECT COUNT(*) c FROM coa_queue WHERE username='n15l-5h'")["c"] == 0, "2 hours: a 5-hour-old row stayed")
        f.expect(one("SELECT COUNT(*) c FROM coa_log WHERE username='n15l-5h' AND message LIKE 'dropped: waited over 2 hour(s)%%'")["c"] == 1, "the CoA log does not say the limit")
        run("INSERT INTO coa_queue (username, reason, created_at) VALUES ('n15l-bad', 'renewal', NOW() - INTERVAL 30 HOUR)")
        noc.coa_round(conn, cur, dict(base, coa_queue_max_hours="oops"), set())  # a broken value falls back to 24
        conn.commit()
        f.expect(one("SELECT COUNT(*) c FROM coa_queue WHERE username='n15l-bad'")["c"] == 0, "a broken setting stopped the drop")
        page = client(admin_id()).post("/settings/software", data={"_csrf": "ci", "interim_interval": "600", "stale_minutes": "0", "coa_port": "3799", "coa_queue_max_hours": "0"})
        f.expect(one("SELECT svalue v FROM settings WHERE skey='coa_queue_max_hours'") in (None, ) or one("SELECT svalue v FROM settings WHERE skey='coa_queue_max_hours'")["v"] != "0", "0 hours was saved")
    finally:
        noc._disconnect = keep
        conn.close()
    f.done()


@test("N15.queue_and_backoff", "N-15: a day-old queued disconnect is dropped with a CoA log line; the back-off of a failed kick survives a restart", kind="control")
def t_n15():
    import noc
    f = Failures()
    keep = noc._disconnect
    calls = []
    cfg_ = {"coa_port": "3799", "auto_kick_expired": "0", "coa_log": "1"}
    ip = "10.15.15.15"
    run("DELETE FROM coa_queue WHERE username LIKE 'n15-%%'")
    run("INSERT INTO nas (nasname, shortname, type, secret, description, group_id, coa_enabled) VALUES (%s, 'n15-nas', 'other', 'n15-secret', '', 0, 1)", (ip,))
    rid = run("INSERT INTO radacct (acctsessionid, acctuniqueid, username, nasipaddress, framedipaddress, acctstarttime, acctupdatetime) "
              "VALUES ('n15-sess', 'n15-sess-u', 'n15-live', %s, '10.0.15.1', NOW() - INTERVAL 1 HOUR, NOW())", (ip,))
    conn = X["db"].connect()
    try:
        cur = conn.cursor()

        def restart():                                   # what a restart of the service forgets
            noc._failed_kicks.clear()
            noc._failed_loaded = False
        # 1) the stale row: gone, and said so in the CoA log
        run("INSERT INTO coa_queue (username, reason, created_at) VALUES ('n15-old', 'renewal', NOW() - INTERVAL 2 DAY)")
        run("INSERT INTO coa_queue (username, reason) VALUES ('n15-new', 'renewal')")
        noc._disconnect = lambda row, secret, port: (calls.append(row["username"]) or (False, "refused"))
        restart()
        noc.coa_round(conn, cur, cfg_, set())
        f.expect(one("SELECT COUNT(*) c FROM coa_queue WHERE username='n15-old'")["c"] == 0, "the two-day-old row stayed in the queue")
        f.expect(one("SELECT COUNT(*) c FROM coa_log WHERE username='n15-old' AND message LIKE 'dropped%%'")["c"] == 1, "the dropped disconnect left no CoA log line")
        # 2) a queued kick for a live session fails: the back-off is written to the table
        run("INSERT INTO coa_queue (username, reason) VALUES ('n15-live', 'renewal')")
        calls.clear()
        restart()
        noc.coa_round(conn, cur, cfg_, set())
        f.expect(calls.count("n15-live") == 1, "the live session was not tried once (%s)" % calls)
        f.expect(one("SELECT COUNT(*) c FROM coa_failed WHERE radacctid=%s", (rid,))["c"] == 1, "the failed kick was not written to coa_failed")
        # 3) 'restart': the memory is empty, the table is read: the session is NOT hammered again
        calls.clear()
        restart()
        noc.coa_round(conn, cur, cfg_, set())
        f.expect("n15-live" not in calls, "after a restart the failed session was tried again at once (%s)" % calls)
        # 4) after the back-off it is tried again; a success clears the row
        run("UPDATE coa_failed SET failed_at = NOW() - INTERVAL 1 HOUR WHERE radacctid=%s", (rid,))
        restart()
        noc._disconnect = lambda row, secret, port: (calls.append(row["username"]) or (True, "ok"))
        calls.clear()
        noc.coa_round(conn, cur, cfg_, set())
        f.expect("n15-live" in calls, "the session was not tried after the back-off had passed")
        f.expect(one("SELECT COUNT(*) c FROM coa_failed WHERE radacctid=%s", (rid,))["c"] == 0, "a successful kick left its back-off row")
    finally:
        noc._disconnect = keep
        conn.close()
        run("DELETE FROM coa_queue WHERE username LIKE 'n15-%%'")
        run("DELETE FROM radacct WHERE acctsessionid = 'n15-sess'")
        run("DELETE FROM nas WHERE nasname = %s", (ip,))
        run("DELETE FROM coa_failed")
    f.done()


# ----------------------------------------------------------------------------------------------- N-10: request size
@test("N10.body_limit", "N-10: a 21 MB body is refused on an ordinary page with or without a Content-Length; the backup upload keeps its own limit", kind="control")
def t_n10():
    import io
    f = Failures()
    body = b"a=" + b"x" * (21 * 1024 * 1024)
    c = client(admin_id())
    r1 = c.post("/settings/bkash-sms", data=body, content_type="application/x-www-form-urlencoded")
    c2 = client(admin_id())
    # chunked: no Content-Length at all, the length is only known when the body has been read
    r2 = c2.post("/settings/bkash-sms", input_stream=io.BytesIO(body), content_type="application/x-www-form-urlencoded",
                 environ_overrides={"wsgi.input_terminated": True})
    f.expect(r1.status_code == 413, "21 MB with a Content-Length answered %s" % r1.status_code)
    f.expect(r2.status_code == 413, "21 MB without a Content-Length answered %s" % r2.status_code)
    small = client(admin_id()).post("/settings/bkash-sms", data={"_csrf": "ci", "bksms_on": "1", "bksms_senders": "bKash"})
    f.expect(small.status_code in (200, 302), "an ordinary small form answered %s" % small.status_code)
    from flask import request
    with X["app"].test_request_context("/settings/backup/upload", method="POST"):
        f.expect(request.endpoint == "backup_upload" and request.max_content_length == 4 * 1024 ** 3, "the backup upload lost its own limit (%s)" % request.max_content_length)
    with X["app"].test_request_context("/settings/bkash-sms", method="POST"):
        f.expect(request.max_content_length == 20 * 1024 * 1024, "an ordinary page does not stop at 20 MB (%s)" % request.max_content_length)
    f.done()


# ----------------------------------------------------------------------------------------------- N-13: swallowed failures leave a trace
@test("N13.swallowed_trace", "N-13: the log writes and counters that must not stop their caller now say in the service log when they fail", kind="control")
def t_n13():
    import io, contextlib
    import bkash, mod_bulkjobs
    core = X["core"]
    f = Failures()
    err = io.StringIO()
    real_x = core.x
    boom = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("table gone SECRET-VALUE-" + "z" * 400))
    try:
        core.x = boom
        mod_bulkjobs.x = boom
        with contextlib.redirect_stderr(err):
            bkash.drop_token()                                         # must not raise
            with X["app"].test_request_context("/"):
                from flask import g
                g.me = {"username": "n13"}
                mod_bulkjobs.record("n13", 1, 1)                      # must not raise
    finally:
        core.x = real_x
        mod_bulkjobs.x = real_x
    text = err.getvalue()
    f.expect("swallowed in bkash token cache drop: RuntimeError" in text, "the failed token-cache drop left no line")
    f.expect("swallowed in bulk job record: RuntimeError" in text, "the failed bulk job record left no line")
    f.expect("z" * 200 not in text, "a long value was copied into the log line")
    f.done()


# ----------------------------------------------------------------------------------------------- E12: restore of a backup older than the registry
@test("E12.old_backup_claims", "E12: a backup that has no TrxID registry keeps the registry table; claims of bookings the restore removed are released and named", kind="control", order=124)
def t_e12():
    f = Failures()
    kept, lost = new_trx(), new_trx()
    attempt("collector", kept)
    run("RENAME TABLE trx_claims TO trx_claims_hold")           # the backup is taken as if the registry did not exist yet
    try:
        name = _raw_dump_gz("manual")
    finally:
        run("RENAME TABLE trx_claims_hold TO trx_claims")
    attempt("collector", lost)
    f.expect(claim_of(lost) is not None, "setup: the booking made after the backup has no claim")
    st = _job_restore(name)
    msg = st.get("msg") or ""
    f.expect(claim_of(lost) is None, "a claim of a booking the restore removed is still there: the same payment would be refused")
    f.expect(claim_of(kept) is not None, "the claim of a booking that survived was released")
    f.expect(lost in msg and "released" in msg, "the restore result does not name the released TrxID (%s)" % msg[:300])
    f.expect(attempt("collector", lost) is None and len(booked_rows(lost)) == 1, "the lost payment cannot be entered again after the restore")
    f.done()


@test("E25.lost_bookings_list", "E25 part 3 / E26: money rows made after the backup are listed by the restore (file and notice); a restore that loses nothing says so", kind="control", order=125)
def t_e25_lost():
    import backuplib
    f = Failures()
    name = _raw_dump_gz("manual")
    made = new_trx()
    attempt("collector", made)                                  # a booking made after the backup
    rows = booked_rows(made)
    f.expect(len(rows) == 1, "setup: the booking made after the backup was not found")
    st = _job_restore(name)
    msg = st.get("msg") or ""
    m = re.search(r"(lost-bookings-[0-9-]+\.txt)", msg)
    f.expect(bool(m), "the restore result names no list of lost money rows: %s" % msg[:300])
    f.expect(len(booked_rows(made)) == 0, "setup: the restore did not remove the booking made after the backup")
    if m:
        text = open(os.path.join(backuplib.DIR, m.group(1)), encoding="utf-8").read()
        f.expect(made in text, "the list does not name the lost booking (TrxID %s)" % made)
        f.expect("collections" in text and "sub_ledger" in text or "user_ledger" in text or "payments" in text,
                 "the list names no money table")
    # control: a restore of a backup taken just now loses nothing and says so, with no new file
    name2 = _raw_dump_gz("manual")
    st2 = _job_restore(name2)
    msg2 = st2.get("msg") or ""
    f.expect("No money row that existed before the restore is missing" in msg2, "a lossless restore does not say so: %s" % msg2[:300])
    f.expect("lost-bookings-" not in msg2, "a lossless restore names a list")
    f.done()


@test("E12.audit_log_back", "E12 (plan 11.3): audit and reconcile history written after the backup is put back by a restore with its old numbers; a void made after it is listed, not put back; one restore_runs line per restore; no copy table is left", kind="control", order=126)
def t_e12_audit():
    f = Failures()
    name = _raw_dump_gz("manual")
    runs0 = one("SELECT COUNT(*) n FROM restore_runs")["n"]
    ids = []
    for k in range(3):
        ids.append(run("INSERT INTO audit_log (admin, action, target, detail) VALUES ('tester', 'e12_audit_after', %s, 'written after the backup')", ("t%d" % k,)))
    rid = run("INSERT INTO reconcile_runs (run_by, errors, notes) VALUES ('tester', 0, 0)")      # a history line of another table
    vid = run("INSERT INTO payment_voids (source_table, source_id, kind, reason, voided_by) VALUES ('payments', 987654, 'payment', 'e12 test void', 'tester')")
    before = one("SELECT COUNT(*) n FROM audit_log")["n"]
    st = _job_restore(name)
    msg = st.get("msg") or ""
    f.expect(one("SELECT id FROM reconcile_runs WHERE id = %s AND run_by = 'tester'", (rid,)) is not None, "the reconcile run made after the backup was not put back")
    f.expect(one("SELECT id FROM payment_voids WHERE id = %s", (vid,)) is None, "a void made after the backup was put back next to a payment the backup holds as not void")
    import backuplib
    m = re.search(r"(lost-bookings-[0-9-]+\.txt)", msg)
    f.expect(bool(m), "the restore result names no list: %s" % msg[:300])
    if m:
        text = open(os.path.join(backuplib.DIR, m.group(1)), encoding="utf-8").read()
        f.expect("payment_voids" in text and "987654" in text, "the list does not name the void that is no longer in force")
    run1 = one("SELECT * FROM restore_runs ORDER BY id DESC LIMIT 1")
    f.expect(run1 is not None and run1["backup_name"] == name and run1["audit_back"] == 3 and run1["lost_rows"] >= 1 and run1["state"] == "ok"
             and len(run1["safety_sha"]) == 64 and run1["safety_copy"].startswith("pre-restore"),
             "the restore_runs line is missing or wrong: %r" % (run1,))
    got = allq("SELECT id, target FROM audit_log WHERE action = 'e12_audit_after' ORDER BY id")
    f.expect([r["id"] for r in got] == ids, "the audit lines written after the backup are not back with their old numbers: %s (wanted %s)" % ([r["id"] for r in got], ids))
    f.expect("3 audit log line(s)" in msg, "the restore result does not say how many audit lines were put back: %s" % msg[:300])
    # the put-back adds exactly one line of its own
    after = one("SELECT COUNT(*) n FROM audit_log")["n"]
    f.expect(after == before + 1, "audit lines before %s, after %s: expected exactly one new line (the put-back note)" % (before, after))
    f.expect(one("SELECT COUNT(*) n FROM audit_log WHERE action = 'restore_audit_back'")["n"] >= 1, "the put-back left no audit line of its own")
    f.expect(not allq("SELECT table_name FROM information_schema.tables WHERE table_schema = DATABASE() AND table_name LIKE 'hist\\_keep\\_%%'"),
             "a temporary copy of a history table is still there")
    # control: restoring a backup taken now loses no audit line and says nothing about it
    name2 = _raw_dump_gz("manual")
    st2 = _job_restore(name2)
    f.expect("audit log line(s)" not in (st2.get("msg") or ""), "a lossless restore claims it put audit lines back")
    f.expect(one("SELECT COUNT(*) n FROM restore_runs")["n"] == runs0 + 2, "restore_runs should hold one line per restore (%d), has %s" % (runs0 + 2, one("SELECT COUNT(*) n FROM restore_runs")["n"]))
    f.done()


# ----------------------------------------------------------------------------------------------- U-06: what update.sh's own backup leaves out
@test("U06.update_backup_tables", "U-06: the tables the update backup leaves out hold no money, no evidence and no claim; the panel's own backup leaves out none", kind="control")
def t_u06():
    import re
    f = Failures()
    text = open(os.path.join(ROOT, "update.sh"), encoding="utf-8").read()
    m = re.search(r'^HISTORY_TABLES="([^"]+)"', text, re.M)
    left_out = set(m.group(1).split()) if m else set()
    f.expect(bool(left_out), "HISTORY_TABLES was not found in update.sh")
    # every table that has an amount or a balance column is money: none of them may be left out
    money = {r["t"] for r in allq("SELECT DISTINCT table_name t FROM information_schema.columns WHERE table_schema = DATABASE() "
                                   "AND (column_name IN ('amount', 'balance', 'balance_after', 'price', 'fee', 'credit', 'debit') OR column_name LIKE 'amount\\_%%')")}
    evidence = {"payments", "payment_credits", "collections", "topups", "portal_payments", "sms_payments", "user_ledger", "sub_ledger", "sub_charges",
                "trx_claims", "pos_claims", "op_requests", "payment_voids", "void_lines", "audit_log", "subscribers", "panel_admins", "settings", "expenses"}
    f.expect(len(money) > 8, "the money-table query found only %d tables: the test would prove nothing" % len(money))
    f.expect(not (left_out & money), "the update backup leaves out table(s) with money columns: %s" % sorted(left_out & money))
    f.expect(not (left_out & evidence), "the update backup leaves out evidence table(s): %s" % sorted(left_out & evidence))
    f.expect(left_out <= {"radacct_archive", "radpostauth", "traffic_snapshots", "traffic_last", "gateway_logs", "stats_snapshots"},
             "a new table was added to HISTORY_TABLES without a review: %s" % sorted(left_out - {"radacct_archive", "radpostauth", "traffic_snapshots", "traffic_last", "gateway_logs", "stats_snapshots"}))
    # their structure is still dumped (the NODATA part), so a restore of this backup has the tables
    f.expect("--no-data --skip-add-drop-table" in text, "the update backup no longer dumps the structure of the left-out tables")
    # the panel's own (nightly / manual) backup is complete
    f.expect("--ignore-table" not in open(os.path.join(ROOT, "panel", "backuplib.py"), encoding="utf-8").read(), "the panel's own backup leaves a table out")
    f.done()


# ----------------------------------------------------------------------------------------------- N-14: secrets stored as readable text
@test("N14.secrets_warning", "N-14: an administrator is told on the Settings pages when secret settings are not encrypted (no key or no cryptography)", kind="control")
def t_n14():
    db = X["db"]
    f = Failures()
    try:
        from cryptography.fernet import Fernet
    except ImportError:
        raise NotRun("python3-cryptography is not installed here")
    saved = (db._fernet, db._fernet_tried, os.environ.get("PANEL_SETTINGS_KEY"))
    try:
        db._fernet, db._fernet_tried = None, True              # as on a server with no key or no cryptography
        os.environ["PANEL_SETTINGS_KEY"] = ""
        why = db.secrets_unprotected()
        f.expect("PANEL_SETTINGS_KEY is not set" in why, "no key: the reason is %r" % why)
        os.environ["PANEL_SETTINGS_KEY"] = "not-a-valid-key"
        f.expect("python3-cryptography" in db.secrets_unprotected(), "an invalid key is not named")
        page = client(admin_id()).get("/settings/bkash-sms").get_data(as_text=True)
        f.expect("Secrets not encrypted" in page, "the Settings page shows no warning to the administrator")
        reseller = client(X["reseller"]).get("/").get_data(as_text=True)
        f.expect("NOT encrypted" not in reseller and "Secrets not encrypted" not in reseller, "a reseller sees the warning")
        # with a working key: nothing to say
        key = Fernet.generate_key().decode()
        db._fernet, db._fernet_tried = Fernet(key.encode()), True
        os.environ["PANEL_SETTINGS_KEY"] = key
        f.expect(db.secrets_unprotected() == "", "a working key still gives a warning")
        page = client(admin_id()).get("/settings/bkash-sms").get_data(as_text=True)
        f.expect("Secrets not encrypted" not in page, "the warning stays although secrets are encrypted")
    finally:
        db._fernet, db._fernet_tried = saved[0], saved[1]
        if saved[2] is None:
            os.environ.pop("PANEL_SETTINGS_KEY", None)
        else:
            os.environ["PANEL_SETTINGS_KEY"] = saved[2]
    f.done()


# ----------------------------------------------------------------------------------------------- E24 / plan test H23: old work does not run again
@test("E24.old_work_not_run", "E24 / H23: a waiting SMS, a waiting email and a queued disconnect that came back with a backup are never sent by the real sender and the real disconnect round; new ones still are", kind="control", order=125)
def t_e24():
    import sender, sendlib, noc
    f = Failures()
    ip = "10.24.24.24"
    run("DELETE FROM outbox WHERE to_addr LIKE 'e24-%%'")
    run("INSERT INTO nas (nasname, shortname, type, secret, description, group_id, coa_enabled) VALUES (%s, 'e24-nas', 'other', 'e24-secret', '', 0, 1)", (ip,))
    run("INSERT INTO radacct (acctsessionid, acctuniqueid, username, nasipaddress, framedipaddress, acctstarttime, acctupdatetime) "
        "VALUES ('e24-sess', 'e24-sess-u', 'e24-live', %s, '10.0.24.1', NOW() - INTERVAL 1 HOUR, NOW())", (ip,))
    run("INSERT INTO outbox (channel, to_addr, subject, body, status) VALUES ('sms', 'e24-old-sms', '', 'old sms', 'pending'), ('email', 'e24-old@example.com', 'old', 'old mail', 'pending')")
    run("INSERT INTO coa_queue (username, reason) VALUES ('e24-live', 'old renewal')")
    name = _raw_dump_gz("manual")                                       # all three are waiting in this backup
    _job_restore(name)
    sms_sent, mail_sent, kicked = [], [], []
    keep = (sendlib.send_sms, sendlib.Mailer, noc._disconnect)
    conn = X["db"].connect()
    try:
        sendlib.send_sms = lambda s, to, body: sms_sent.append(to)

        class FakeMailer:
            def __init__(self, s): pass
            def send(self, to, subject, body): mail_sent.append(to)
            def close(self): pass
        sendlib.Mailer = FakeMailer
        noc._disconnect = lambda row, secret, port: (kicked.append(row["username"]) or (True, "ok"))
        cur = conn.cursor()
        cfg_ = {"sms_url": "http://sms.invalid/send", "sms_via": "", "sms_rate": 6000, "smtp_host": "smtp.invalid", "email_rate": 6000, "modules_off": "",
                "coa_port": "3799", "auto_kick_expired": "0", "coa_log": "0"}
        noc._failed_kicks.clear()
        noc._failed_loaded = False
        sender.work(conn, cur, cfg_)
        noc.coa_round(conn, cur, cfg_, set())
        f.expect("e24-old-sms" not in sms_sent, "the sender sent an SMS that was only waiting in the backup")
        f.expect("e24-old@example.com" not in mail_sent, "the sender sent an email that was only waiting in the backup")
        f.expect("e24-live" not in kicked, "a disconnect that was only waiting in the backup was sent")
        # the sender and the disconnect round still work for NEW work
        run("INSERT INTO outbox (channel, to_addr, subject, body, status) VALUES ('sms', 'e24-new-sms', '', 'new sms', 'pending')")
        run("INSERT INTO coa_queue (username, reason) VALUES ('e24-live', 'new renewal')")
        sender.work(conn, cur, cfg_)
        noc.coa_round(conn, cur, cfg_, set())
        f.expect("e24-new-sms" in sms_sent, "the sender no longer sends a new SMS (the test proves nothing)")
        f.expect("e24-live" in kicked, "the disconnect round no longer sends a new disconnect (the test proves nothing)")
    finally:
        sendlib.send_sms, sendlib.Mailer, noc._disconnect = keep
        conn.close()
        run("DELETE FROM outbox WHERE to_addr LIKE 'e24-%%'")
        run("DELETE FROM coa_queue WHERE username = 'e24-live'")
        run("DELETE FROM radacct WHERE acctsessionid = 'e24-sess'")
        run("DELETE FROM nas WHERE nasname = %s", (ip,))
    f.done()


@test("N13.no_silent_except", "N-13: no `except Exception` in the panel swallows a failure without a trace, a re-raise or a message, except the reviewed clean-ups", kind="control")
def t_n13_lint():
    import ast
    import glob
    LOUD = {"swallowed", "log", "print", "exception", "warning", "error", "audit", "flash", "info", "debug", "log_coa", "abort", "jsonify", "critical", "print_exc"}
    # reviewed: closing a connection, releasing a lock, printing itself failing, reading a setting that may be absent, the health answer
    ALLOW = {("app.py", "healthz"), ("core.py", "close_db"), ("core.py", "attempt_locks"), ("db.py", "_get_fernet"), ("db.py", "_try_decrypt"),
             ("noc.py", "one_round"), ("noc.py", "traffic_loop"), ("sendlib.py", "close"), ("nav.py", "bottom_nav"), ("tracelog.py", "swallowed"), ("sender.py", "main")}
    f = Failures()
    seen = 0
    for path in sorted(glob.glob(os.path.join(ROOT, "panel", "*.py"))):
        tree = ast.parse(open(path, encoding="utf-8").read())
        parents = {c: n for n in ast.walk(tree) for c in ast.iter_child_nodes(n)}
        for h in ast.walk(tree):
            if not isinstance(h, ast.ExceptHandler):
                continue
            names = [] if h.type is None else ([h.type] if not isinstance(h.type, ast.Tuple) else list(h.type.elts))
            if h.type is not None and not any(isinstance(n, ast.Name) and n.id in ("Exception", "BaseException") for n in names):
                continue
            seen += 1
            loud = False
            for n in ast.walk(ast.Module(body=h.body, type_ignores=[])):
                if isinstance(n, ast.Raise):
                    loud = True
                if isinstance(n, ast.Call):
                    fn = n.func
                    if (fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", "")) in LOUD:
                        loud = True
                if h.name and isinstance(n, ast.Name) and n.id == h.name:
                    loud = True
            if loud:
                continue
            q_, func = h, "<module>"
            while q_ in parents:
                q_ = parents[q_]
                if isinstance(q_, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    func = q_.name
                    break
            if (os.path.basename(path), func) not in ALLOW:
                f.expect(False, "%s:%d (%s) swallows a failure without a trace: add tracelog.swallowed(...) or review it into ALLOW" % (os.path.basename(path), h.lineno, func))
    f.expect(seen > 60, "the scan saw only %d except blocks: the test proves nothing" % seen)
    f.done()


# ============================================================================================ code review of 2026-12-26 (REV.*)
def _sees(uid, *keys):
    """The ticks of permcatalog this user's role has now."""
    with X["app"].test_request_context("/"):
        core = X["core"]
        role = one("SELECT role r FROM panel_admins WHERE id=%s", (uid,))["r"]
        have = core.load_funcs(role, core.load_perms(role))
        return [k for k in keys if k in have]


@test("REV.fixed_day_short_renewal", "review 2026-12-26 no. 1 (a package with a fixed expire day: a renewal for a few days gives those days, not the days up to the fixed day; a full period still ends on the fixed day)")
def t_rev_fixed_day():
    f = Failures()
    rid, rname = mk_reseller(5000)
    pid, val = X["plan"]["id"], int(X["plan"]["validity_days"] or 30)
    day = (one("SELECT CURDATE() + INTERVAL 20 DAY d")["d"]).day
    day = min(day, 28)
    was = one("SELECT fixed_expire_day v FROM plans WHERE id=%s", (pid,))["v"]
    run("UPDATE plans SET fixed_expire_day=%s WHERE id=%s", (day, pid))
    try:
        sid = cust("fx1", created_by=rname)
        before = balance_of("panel_admins", rid)
        client(rid).post("/subscribers/%d/renew" % sid, data={"_csrf": "ci", "days": "1", "amount": "20", "method": "cash"})
        paid = round(before - balance_of("panel_admins", rid), 2)
        f.expect(days_left(sid) == 1, "1 day was paid (%.2f) and %d days were given" % (paid, days_left(sid)))
        s2 = cust("fx2", created_by=rname)
        client(rid).post("/subscribers/%d/renew" % s2, data={"_csrf": "ci", "days": str(val), "amount": "500", "method": "cash"})
        f.expect(one("SELECT DAY(expiry_date) d FROM subscribers WHERE id=%s", (s2,))["d"] == day, "a full period does not end on the fixed day any more")
    finally:
        run("UPDATE plans SET fixed_expire_day=%s WHERE id=%s", (was, pid))
    f.done()


@test("REV.renew_balance_cap", "review 2026-12-26 no. 2 (Renew paid from the customer's balance: a seller cannot take more than the price, so bKash money the customer sent to the company does not become the seller's; the administrator may)")
def t_rev_cap():
    f = Failures()
    rid, rname = mk_reseller(1000)
    price = _price_of(rname)
    sid = cust("cap", created_by=rname, balance=5000)
    run("INSERT INTO sub_ledger (subscriber_id, amount, balance_after, note, created_by, seller_part, direct_part) VALUES (%s,5000,5000,'bKash CAPX (SMS)','bksms',5000,5000)", (sid,))
    before = balance_of("panel_admins", rid)
    client(rid).post("/subscribers/%d/renew" % sid, data={"_csrf": "ci", "days": "30", "amount": "5000", "method": "cash", "from_balance": "1"})
    gained = balance_of("panel_admins", rid) - before
    f.expect(gained <= price, "the seller took %.2f of the customer's bKash money into their own balance" % gained)
    f.expect(balance_of("subscribers", sid) >= 5000 - price - 0.01, "%.2f left the customer's balance for a package of %.2f" % (5000 - balance_of("subscribers", sid), price))
    s2 = cust("cap2", created_by=rname, balance=5000)
    client(rid).post("/subscribers/%d/renew" % s2, data={"_csrf": "ci", "days": "30", "amount": "%.2f" % price, "method": "cash", "from_balance": "1"})
    f.expect(days_left(s2) >= 28 and abs(balance_of("subscribers", s2) - (5000 - price)) < 0.01, "a renewal at the normal price does not work any more")
    f.done()


def _price_of(rname):
    r = one("SELECT up.price + up.sub_profit p FROM user_plans up JOIN panel_admins a ON a.id = up.user_id WHERE a.username=%s AND up.plan_id=%s", (rname, X["plan"]["id"]))
    return float(r["p"])


@test("REV.refund_outside_admin", "review 2026-12-26 no. 3 (only the administrator may mark a reverted bKash renewal 'repaid outside the panel'; for a seller the money stays the customer's balance)")
def t_rev_refund():
    f = Failures()
    src = open(os.path.join(ROOT, "panel", "mod_extras.py"), encoding="utf-8").read()
    body = src[src.index("def subscriber_revert("):]
    body = body[:body.index("\n@route")]
    seen = {}
    import voidlib
    keep = voidlib.void_payment

    def spy(pid, reason, **k):
        seen["v"] = k.get("refund_outside")
        raise voidlib.VoidRefused("spy")
    rid, rname = mk_reseller(2000)
    role_had = one("SELECT allowed a FROM role_funcs WHERE role='reseller' AND fkey='sub.revert'")
    run("INSERT INTO role_funcs (role, fkey, allowed) VALUES ('reseller','sub.revert',1) ON DUPLICATE KEY UPDATE allowed=1")
    voidlib.void_payment = spy
    try:
        for who, want in ((rid, False), (admin_id(), True)):
            sid = cust("ro", created_by=rname)
            client(admin_id()).post("/subscribers/%d/renew" % sid, data={"_csrf": "ci", "days": "30", "amount": "500", "method": "cash"})
            pay_id = one("SELECT MAX(id) i FROM payments WHERE subscriber_id=%s", (sid,))["i"]
            seen.clear()
            client(who).post("/subscribers/%d/revert" % sid, data={"_csrf": "ci", "payment_id": str(pay_id), "reason": "test", "refund_outside": "1"})
            f.expect(seen.get("v") is want, "refund_outside for %s is %r" % ("the administrator" if want else "a seller", seen.get("v")))
    finally:
        voidlib.void_payment = keep
        if role_had:
            run("UPDATE role_funcs SET allowed=%s WHERE role='reseller' AND fkey='sub.revert'", (role_had["a"],))
        else:
            run("DELETE FROM role_funcs WHERE role='reseller' AND fkey='sub.revert'")
    f.done()


@test("REV.reverse_topup_trxid", "review 2026-12-26 no. 4 (Ledger > Reverse of a bKash top-up releases its TrxID, so the money can be booked for the right customer; a top-up without a TrxID is reversed as before)")
def t_rev_reverse_trx():
    f = Failures()
    adm, trx = client(admin_id()), new_trx()
    wrong, right = cust("rvw"), cust("rvr")
    adm.post("/subscribers/%d/balance" % wrong, data={"_csrf": "ci", "amount": "300", "method": "bkash", "trx_id": trx})
    f.expect(balance_of("subscribers", wrong) == 300, "set-up: the top-up was not booked")
    lid = one("SELECT MAX(id) i FROM sub_ledger WHERE subscriber_id=%s", (wrong,))["i"]
    adm.post("/subscribers/%d/balance" % right, data={"_csrf": "ci", "amount": "300", "method": "bkash", "trx_id": trx})
    f.expect(balance_of("subscribers", right) == 0, "one TrxID was booked twice")
    adm.post("/subscribers/%d/ledger/%d/reverse" % (wrong, lid), data={"_csrf": "ci"})
    f.expect(balance_of("subscribers", wrong) == 0, "the top-up was not reversed")
    adm.post("/subscribers/%d/balance" % right, data={"_csrf": "ci", "amount": "300", "method": "bkash", "trx_id": trx})
    f.expect(balance_of("subscribers", right) == 300, "after the reversal the TrxID cannot be booked for the right customer")
    f.done()


@test("REV.reverse_topup_direct", "review 2026-12-26 no. 5 (reversing a seller's top-up that is already used never pays the seller from the bKash money the customer sent later)")
def t_rev_reverse_direct():
    f = Failures()
    rid, rname = mk_reseller(2000)
    sid = cust("rvd", created_by=rname)
    client(rid).post("/subscribers/%d/balance" % sid, data={"_csrf": "ci", "amount": "500", "method": "cash"})
    lid = one("SELECT MAX(id) i FROM sub_ledger WHERE subscriber_id=%s", (sid,))["i"]
    client(rid).post("/subscribers/%d/renew" % sid, data={"_csrf": "ci", "days": "30", "amount": "500", "method": "cash", "from_balance": "1"})
    f.expect(balance_of("subscribers", sid) == 0, "set-up: the money was not used")
    run("UPDATE subscribers SET balance=600 WHERE id=%s", (sid,))
    run("INSERT INTO sub_ledger (subscriber_id, amount, balance_after, note, created_by, seller_part, direct_part) VALUES (%s,600,600,'bKash RVDX (SMS)','bksms',600,600)", (sid,))
    before = balance_of("panel_admins", rid)
    client(admin_id()).post("/subscribers/%d/ledger/%d/reverse" % (sid, lid), data={"_csrf": "ci"})
    f.expect(abs(balance_of("panel_admins", rid) - before) < 0.01 and balance_of("subscribers", sid) == 600,
             "the used top-up was reversed out of the customer's bKash money: seller %+.2f, customer %.2f" % (balance_of("panel_admins", rid) - before, balance_of("subscribers", sid)))
    f.done()


@test("REV.mass_activate_fresh", "review 2026-12-26 no. 6 (Mass Activation books each customer as he is when his turn comes, not as he was when the button was pressed)")
def t_rev_mass_fresh():
    f = Failures()
    M, core = sys.modules["mod_subs"], X["core"]
    sid = cust("mf", balance=5000)
    other = one("SELECT * FROM plans WHERE id <> %s ORDER BY id LIMIT 1", (X["plan"]["id"],))
    keep = core.lock_customer

    def late(i):
        if i == sid:                       # another person changes his package after the list was read
            run("UPDATE subscribers SET plan_id=%s WHERE id=%s", (other["id"], sid))
        return keep(i)
    core.lock_customer = late
    try:
        client(admin_id()).post("/subscribers/mass-activate", data={"_csrf": "ci", "ids": str(sid), "method": "cash", "plan_id": "current"})
    finally:
        core.lock_customer = keep
    got = one("SELECT plan_id p FROM subscribers WHERE id=%s", (sid,))["p"]
    amount = float(payments(sid)[0]["amount"]) if payments(sid) else None
    f.expect(got == other["id"], "the package chosen meanwhile was put back")
    f.expect(amount is not None and amount != float(X["plan"]["price"]) or float(other["price"]) == float(X["plan"]["price"]), "booked at the old package's price %s" % amount)
    f.done()


@test("REV.charge_paid_link", "review 2026-12-26 no. 7 (Mark paid on ONE charge names the charge on its payment, as the bulk button does, so Mark unpaid and a void find it)")
def t_rev_charge():
    f = Failures()
    sid = cust("chp", expired=False)
    ch = run("INSERT INTO sub_charges (subscriber_id, name, amount) VALUES (%s,'Router',700)", (sid,))
    adm = client(admin_id())
    adm.post("/subscribers/charges/%d/paid" % ch, data={"_csrf": "ci"})
    p = one("SELECT id, charge_id FROM payments WHERE subscriber_id=%s ORDER BY id DESC LIMIT 1", (sid,))
    f.expect(p is not None and p["charge_id"] == ch, "the payment does not name its charge")
    adm.post("/subscribers/charges/bulk", data={"_csrf": "ci", "action": "unpaid", "ids": str(ch)})
    f.expect(one("SELECT paid FROM sub_charges WHERE id=%s", (ch,))["paid"] == 0, "Mark unpaid did nothing")
    f.done()


@test("REV.transfer_double_click", "review 2026-12-26 no. 8 (My Users > Add Balance sent twice by a double click moves the money once)")
def t_rev_transfer():
    f = Failures()
    rid, rname = mk_reseller(1000)
    kid = uniq("sr")
    kid_id = run("INSERT INTO panel_admins (username, full_name, password_hash, role, parent_id, created_by) VALUES (%s,%s,'x','subreseller',%s,%s)", (kid, kid, rid, rname))
    run("INSERT INTO role_funcs (role, fkey, allowed) VALUES ('reseller','usr.balance',1) ON DUPLICATE KEY UPDATE allowed=1")
    tok = op_token(rid)
    for _ in range(2):
        send(rid, "/my-users/balance", {"user_id": str(kid_id), "amount": "200", "method": "cash"}, tok)
    f.expect(balance_of("panel_admins", kid_id) == 200, "the same form sent twice gave %.2f" % balance_of("panel_admins", kid_id))
    f.expect(balance_of("panel_admins", rid) == 800, "the giver has %.2f" % balance_of("panel_admins", rid))
    f.done()


@test("REV.message_log_scope", "review 2026-12-26 no. 9 (a seller sees, retries and cancels only the messages of their own customers and people, and writes only to their own customers; the office sees all)")
def t_rev_messages():
    f = Failures()
    rid, rname = mk_reseller(100)
    mine, theirs = cust("msm", created_by=rname), cust("msx")
    run("UPDATE subscribers SET phone='01711222333' WHERE id IN (%s,%s)", (mine, theirs))
    a = run("INSERT INTO outbox (channel, to_addr, body, subscriber_id, status, created_by) VALUES ('sms','8801900000001','OWN-MSG',%s,'pending','admin')", (mine,))
    b = run("INSERT INTO outbox (channel, to_addr, body, subscriber_id, status, created_by) VALUES ('sms','8801900000002','OFFICE-MSG',%s,'pending','admin')", (theirs,))
    c = client(rid)
    r = c.get("/messages")
    if r.status_code == 403:
        raise NotRun("a reseller has no SMS module in this database")
    page = r.get_data(as_text=True)
    f.expect("OWN-MSG" in page, "the seller does not see their own customer's message")
    f.expect("OFFICE-MSG" not in page and "8801900000002" not in page, "a seller reads the messages and phone numbers of customers that are not theirs")
    f.expect("OFFICE-MSG" in client(admin_id()).get("/messages").get_data(as_text=True), "the office does not see every message")
    c.post("/messages/cancel", data={"_csrf": "ci"})
    f.expect(one("SELECT id FROM outbox WHERE id=%s", (b,)) is not None, "a seller cancelled the whole company's waiting messages")
    f.expect(one("SELECT id FROM outbox WHERE id=%s", (a,)) is None, "the seller could not cancel their own")
    uname = one("SELECT username u FROM subscribers WHERE id=%s", (theirs,))["u"]
    c.post("/sms/compose", data={"_csrf": "ci", "audience": "single", "username": uname, "body": "FROM-SELLER {name}"})
    f.expect(one("SELECT id FROM outbox WHERE subscriber_id=%s AND body LIKE 'FROM-SELLER%%'", (theirs,)) is None, "a seller wrote to a customer that is not theirs")
    run("DELETE FROM outbox WHERE id=%s", (b,))
    f.done()


@test("REV.edit_keeps_renewal", "review 2026-12-26 no. 10 (a renewal booked while the Edit page was open is not undone by saving the page; a date the person really changes is still saved)")
def t_rev_edit():
    f = Failures()
    sid = cust("ed")
    old = one("SELECT expiry_date d, username u FROM subscribers WHERE id=%s", (sid,))
    adm = client(admin_id())
    page = adm.get("/subscribers/%d/edit" % sid).get_data(as_text=True)
    m = re.search(r'name="seen_expiry_date" value="([^"]*)"', page)
    form = {"_csrf": "ci", "full_name": "New Name", "phone": "", "plan_id": str(X["plan"]["id"]), "status": "active", "expiry_date": old["d"].isoformat(), "identity": "1"}
    if m:
        form["seen_expiry_date"] = m.group(1)
    adm.post("/subscribers/%d/renew" % sid, data={"_csrf": "ci", "days": "30", "amount": "500", "method": "cash"})
    adm.post("/subscribers/%d/edit" % sid, data=form)
    f.expect(days_left(sid) == 30, "saving the open Edit page took the paid renewal away: %d days left" % days_left(sid))
    f.expect(one("SELECT full_name n FROM subscribers WHERE id=%s", (sid,))["n"] == "New Name", "the other changes were not saved")
    now = one("SELECT expiry_date d, CURDATE() + INTERVAL 50 DAY n FROM subscribers WHERE id=%s", (sid,))
    adm.post("/subscribers/%d/edit" % sid, data=dict(form, seen_expiry_date=now["d"].isoformat(), expiry_date=now["n"].isoformat()))
    f.expect(days_left(sid) == 50, "a date the person changed was not saved")
    f.done()


@test("REV.bulk_keeps_renewal", "review 2026-12-26 no. 11 (a bulk action on the list keeps a renewal that was booked while it ran)")
def t_rev_bulk():
    f = Failures()
    A = sys.modules["app"]
    sid = cust("bk")
    keep, done = A.q, {}

    def late(sql, *a, **k):
        out = keep(sql, *a, **k)
        if sql.startswith("SELECT * FROM plans") and not done:            # after the customers were read
            done["x"] = 1
            t = threading.Thread(target=lambda: run("UPDATE subscribers SET expiry_date = CURDATE() + INTERVAL 30 DAY WHERE id=%s", (sid,)))
            t.start()
            t.join(2)
            done["t"] = t
        return out
    A.q = late
    try:
        client(admin_id()).post("/subscribers/bulk", data={"_csrf": "ci", "ids": str(sid), "action": "unbind"})
    finally:
        A.q = keep
    done["t"].join(20)
    f.expect(days_left(sid) == 30, "the renewal was overwritten: %d days left" % days_left(sid))
    f.done()


@test("REV.delete_seller_with_customers", "review 2026-12-26 no. 12 (a seller who still has customers, or open Customer Baki, is not deleted: the customers would become the office's and renew without anyone paying the package cost)")
def t_rev_del_seller():
    f = Failures()
    rid, rname = mk_reseller(0)
    sid = cust("ds", created_by=rname)
    client(admin_id()).post("/admins/%d/delete" % rid, data={"_csrf": "ci"})
    f.expect(one("SELECT id FROM panel_admins WHERE id=%s", (rid,)) is not None, "a seller with a customer was deleted")
    run("UPDATE subscribers SET created_by='admin' WHERE id=%s", (sid,))
    client(admin_id()).post("/admins/%d/delete" % rid, data={"_csrf": "ci"})
    f.expect(one("SELECT id FROM panel_admins WHERE id=%s", (rid,)) is None, "a seller with nothing left could not be deleted")
    f.done()


@test("REV.transfer_side_doors", "review 2026-12-26 no. 13 (Mass Settings > Salesperson and Import do not move customers for someone without the Transfer Subscribers permission, and keep the subscriber limit)")
def t_rev_side_doors():
    f = Failures()
    import io as _io
    rid, rname = mk_reseller(1000)
    kid = uniq("sk")
    run("INSERT INTO panel_admins (username, full_name, password_hash, role, parent_id, created_by, max_subs) VALUES (%s,%s,'x','subreseller',%s,%s,1)", (kid, kid, rid, rname))
    if _sees(rid, "usr.transfer"):
        raise NotRun("resellers may transfer in this database")
    for k in ("sub.mass_settings", "sub.import"):
        run("INSERT INTO role_funcs (role, fkey, allowed) VALUES ('reseller',%s,1) ON DUPLICATE KEY UPDATE allowed=1", (k,))
    sid = cust("sd", created_by=rname)
    owner = lambda: one("SELECT created_by o, username u FROM subscribers WHERE id=%s", (sid,))
    client(rid).post("/subscribers/bulk", data={"_csrf": "ci", "ids": str(sid), "action": "settings", "salesperson": kid})
    f.expect(owner()["o"] == rname, "Mass Settings moved the customer without the Transfer permission")
    run("UPDATE subscribers SET created_by=%s WHERE id=%s", (rname, sid))
    client(rid).post("/import", data={"_csrf": "ci", "mode": "update", "salesperson": kid, "file": (_io.BytesIO(("username\n%s\n" % owner()["u"]).encode()), "x.csv")}, content_type="multipart/form-data")
    f.expect(owner()["o"] == rname, "Import moved the customer without the Transfer permission")
    a, b = uniq("im"), uniq("im")
    client(rid).post("/import", data={"_csrf": "ci", "salesperson": kid, "file": (_io.BytesIO(("username,password\n%s,Pass12345\n%s,Pass12345\n" % (a, b)).encode()), "x.csv")}, content_type="multipart/form-data")
    n = one("SELECT COUNT(*) c FROM subscribers WHERE created_by=%s", (kid,))["c"]
    f.expect(n == 1, "Import gave %d customers to a seller limited to 1" % n)
    f.done()


@test("REV.income_after_transfer", "review 2026-12-26 no. 14 (moving a reseller's customer to the office does not turn what the reseller earned from them into company income)")
def t_rev_income():
    f = Failures()
    rid, rname = mk_reseller(1000)
    sid = cust("inc", created_by=rname)
    sql = "SELECT COALESCE(SUM(p.amount),0) t FROM payments_live p WHERE p.subscriber_id=%s AND " + X["db"].OWN_PAYMENT
    client(rid).post("/subscribers/%d/renew" % sid, data={"_csrf": "ci", "days": "30", "amount": "500", "method": "cash"})
    f.expect(renew_rows(sid) == 1 and float(one(sql, (sid,))["t"]) == 0, "set-up: a reseller's sale counts as company income")
    run("UPDATE subscribers SET created_by='admin' WHERE id=%s", (sid,))
    f.expect(float(one(sql, (sid,))["t"]) == 0, "after the move %.2f of the reseller's old sales counts as company income" % float(one(sql, (sid,))["t"]))
    client(admin_id()).post("/subscribers/%d/renew" % sid, data={"_csrf": "ci", "days": "30", "amount": "500", "method": "cash"})
    f.expect(float(one(sql, (sid,))["t"]) == 500, "the office's own later sale is not counted")
    f.done()


@test("REV.seller_free_time", "owner's decision 2026-12-26, no. 15 (a reseller / sub-reseller / retailer never gives time, grace or another package without paying, whatever is ticked; Activation on another package still works for them, and the administrator can still do all of it)")
def t_rev_free_time():
    f = Failures()
    import io as _io
    keys = ("sub.expiry", "sub.grace", "sub.migration", "svc.packages", "sub.mass_settings", "sub.import", "sub.edit", "sub.add")
    was = allq("SELECT role, fkey, allowed FROM role_funcs WHERE role='reseller'")
    for k in keys:                                                # even when an administrator ticked them
        run("INSERT INTO role_funcs (role, fkey, allowed) VALUES ('reseller',%s,1) ON DUPLICATE KEY UPDATE allowed=1", (k,))
    dear = one("SELECT * FROM plans WHERE id <> %s ORDER BY id LIMIT 1", (X["plan"]["id"],))
    try:
        rid, rname = mk_reseller(2000)
        run("INSERT INTO user_plans (user_id, plan_id, price, sub_profit, subreseller_profit) VALUES (%s,%s,900,100,0)", (rid, dear["id"]))
        sid = cust("ft", expired=False, created_by=rname)
        uname = one("SELECT username u FROM subscribers WHERE id=%s", (sid,))["u"]
        row = lambda i=sid: one("SELECT expiry_date e, grace_until g, plan_id p, status s FROM subscribers WHERE id=%s", (i,))
        old = row()
        far = one("SELECT CURDATE() + INTERVAL 365 DAY d")["d"].isoformat()
        rs, adm = client(rid), client(admin_id())
        form = {"_csrf": "ci", "full_name": "N", "phone": "", "plan_id": str(dear["id"]), "status": "active", "expiry_date": far, "identity": "1"}
        ways = {
            "Edit": lambda c: c.post("/subscribers/%d/edit" % sid, data=form),
            "Grace Period": lambda c: c.post("/subscribers/%d/grace" % sid, data={"_csrf": "ci", "days": "90"}),
            "Migration": lambda c: c.post("/subscribers/%d/migrate" % sid, data={"_csrf": "ci", "plan_id": str(dear["id"])}),
            "bulk grace": lambda c: c.post("/subscribers/bulk", data={"_csrf": "ci", "ids": str(sid), "action": "grace", "days": "90"}),
            "bulk extend": lambda c: c.post("/subscribers/bulk", data={"_csrf": "ci", "ids": str(sid), "action": "extend", "days": "90"}),
            "bulk package": lambda c: c.post("/subscribers/bulk", data={"_csrf": "ci", "ids": str(sid), "action": "plan", "plan_id": str(dear["id"])}),
            "Mass Settings": lambda c: c.post("/subscribers/bulk", data={"_csrf": "ci", "ids": str(sid), "action": "settings", "plan_id": str(dear["id"]), "expiry": far}),
            "Import": lambda c: c.post("/import", data={"_csrf": "ci", "mode": "update", "file": (_io.BytesIO(("username,plan,expiry\n%s,%s,%s\n" % (uname, dear["name"], far)).encode()), "x.csv")},
                                       content_type="multipart/form-data"),
        }
        for name, go in ways.items():
            go(rs)
            f.expect(row() == old, "%s: a reseller changed %s to %s for free" % (name, old, row()))
            run("UPDATE subscribers SET expiry_date=%s, grace_until=%s, plan_id=%s, status=%s WHERE id=%s", (old["e"], old["g"], old["p"], old["s"], sid))
        f.expect(abs(balance_of("panel_admins", rid) - 2000) < 0.01, "the reseller's balance moved")
        run("UPDATE subscribers SET balance=20000 WHERE id=%s", (sid,))      # Migration and the bulk change take the days left from it (rule 2026-12-30)
        for name, go in ways.items():                             # the administrator: as before
            go(adm)
            f.expect(row() != old, "%s: the administrator cannot do it any more" % name)
            run("UPDATE subscribers SET expiry_date=%s, grace_until=%s, plan_id=%s, status=%s WHERE id=%s", (old["e"], old["g"], old["p"], old["s"], sid))
        run("UPDATE panel_admins SET balance=2000 WHERE id=%s", (rid,))
        new = uniq("ftn")
        rs.post("/subscribers/new", data=dict(form, username=new, password="Pass12345"))
        n = one("SELECT expiry_date < CURDATE() x, plan_id p FROM subscribers WHERE username=%s", (new,))
        f.expect(n is not None and n["x"] == 1 and n["p"] == dear["id"], "a reseller's new customer: %s (should exist, start expired, with the chosen package)" % (n,))
        s2 = cust("ft2", created_by=rname)
        rs.post("/subscribers/activate", data={"_csrf": "ci", "username": one("SELECT username u FROM subscribers WHERE id=%s", (s2,))["u"], "plan_id": str(dear["id"]),
                                               "payment": "on", "method": "cash", "amount": "1050"})
        f.expect(row(s2)["p"] == dear["id"] and days_left(s2) > 0 and balance_of("panel_admins", rid) < 2000 - 800, "an ended customer cannot be activated on another package for its cost any more: package %s (wanted %s), %s days left, the reseller has %.2f. %s"
                 % (row(s2)["p"], dear["id"], days_left(s2), balance_of("panel_admins", rid), re.findall(r"(?:Not activated|Nothing)[^<]{0,200}", rs.get("/subscribers").get_data(as_text=True))))
        page = rs.get("/subscribers").get_data(as_text=True)
        f.expect('<option value="grace">' not in page and '<option value="plan">' not in page, "the list still offers a reseller the bulk grace / package change")
    finally:
        run("DELETE FROM role_funcs WHERE role='reseller'")
        for r in was:
            run("INSERT INTO role_funcs (role, fkey, allowed) VALUES (%s,%s,%s)", (r["role"], r["fkey"], r["allowed"]))
    f.done()


@test("REV.hand_bkash", "review 2026-12-26 no. 16 (bKash money the administrator books by hand for a reseller's customer follows the bKash SMS rule: the company keeps the cost, the reseller gets the profit, it is company income once, and a void puts all of it back; cash, and a reseller's own entry, stay as they were)")
def t_rev_hand_bkash():
    f = Failures()
    db = X["db"]
    adm = client(admin_id())
    uname = lambda s: one("SELECT username u FROM subscribers WHERE id=%s", (s,))["u"]

    def income():
        return round(float(one("SELECT COALESCE(SUM(p.amount),0) t FROM payments_live p WHERE " + db.OWN_PAYMENT)["t"])
                     + float(one("SELECT COALESCE(SUM(sp.amount),0) t " + db.DIRECT_INCOME_FROM)["t"]), 2)

    def activate(c, s, amount, method="bKash"):
        c.post("/subscribers/activate", data={"_csrf": "ci", "username": uname(s), "plan_id": str(X["plan"]["id"]), "payment": "on", "method": method, "amount": str(amount), "trx_id": new_trx()})
        return "payments", (one("SELECT MAX(id) i FROM payments WHERE subscriber_id=%s", (s,)) or {}).get("i")

    def renew(c, s, amount, method="bkash"):
        c.post("/subscribers/%d/renew" % s, data={"_csrf": "ci", "days": "30", "amount": str(amount), "method": method, "trx_id": new_trx()})
        return "payments", (one("SELECT MAX(id) i FROM payments WHERE subscriber_id=%s", (s,)) or {}).get("i")

    def collect(c, s, amount, method="bkash"):
        return "collections", _receipt(s, amount, method=method, trx_id=new_trx())["id"]

    # (what, how, received, the reseller gets, the customer's balance, renewed)
    for what, go, got, gain, left, done in (("Activation", activate, 500, 100, 0, True), ("Activation, 200 more than the price", activate, 700, 100, 200, True),
                                            ("Renew", renew, 500, 100, 0, True), ("Collection", collect, 500, 100, 0, True),
                                            ("Collection, part of the price", collect, 300, 0, 300, False)):
        rid, rname = mk_reseller(1000)
        s = cust("hb", created_by=rname)
        inc = income()
        table, i = go(adm, s, got)
        state = (balance_of("panel_admins", rid), balance_of("subscribers", s), days_left(s) > 0, round(income() - inc, 2))
        f.expect(state == (1000 + gain, left, done, got), "%s of %d: reseller, customer, renewed, company income = %s, expected %s" % (what, got, state, (1000 + gain, left, done, got)))
        if left:
            with X["app"].test_request_context("/"):
                with X["core"].get_db().cursor() as cur:
                    import mod_subs
                    m = mod_subs.money_parts(cur, s)
            f.expect(abs(m["direct"] - left) < 0.01, "%s: %.2f of the %d left is marked as money sent to the company" % (what, m["direct"], left))
        for page in ("/cashflow", "/cashflow.csv"):
            f.expect(uname(s) in adm.get(page).get_data(as_text=True), "%s: not listed on %s" % (what, page))
        v = _fn_void("void_payment" if table == "payments" else "void_collection", i, "wrong customer")
        state = (balance_of("panel_admins", rid), balance_of("subscribers", s), days_left(s) > 0, round(income() - inc, 2))
        f.expect(v[0] == "ok" and state == (1000, 0, False, 0), "%s, void: %s, state %s" % (what, v[:2], state))
    # paid in two parts: the first waits as the company's money, then the second renews
    rid, rname = mk_reseller(1000)
    s = cust("hb2", created_by=rname)
    inc = income()
    collect(adm, s, 300)
    collect(adm, s, 200)
    f.expect((balance_of("panel_admins", rid), balance_of("subscribers", s), days_left(s) > 0, round(income() - inc, 2)) == (1100, 0, True, 500),
             "two parts: reseller %.2f, customer %.2f, income %.2f" % (balance_of("panel_admins", rid), balance_of("subscribers", s), income() - inc))
    # money that renews nothing is income as well
    inc = income()
    adm.post("/payments/add", data={"_csrf": "ci", "username": uname(s), "amount": "150", "method": "bkash", "trx_id": new_trx()})
    f.expect(round(income() - inc, 2) == 150 and balance_of("panel_admins", rid) == 1100, "Payments > Add: income moved by %.2f, the reseller has %.2f" % (income() - inc, balance_of("panel_admins", rid)))
    # as before: cash by the administrator, bKash typed by the reseller (their own number), and the office's own customer
    for what, who, go, meth in (("cash by the administrator", None, activate, "cash"), ("the reseller's own bKash entry", 1, activate, "bKash"), ("the reseller's own bKash renewal", 1, renew, "bkash")):
        rid, rname = mk_reseller(1000)
        s = cust("hb3", created_by=rname)
        inc = income()
        go(client(rid) if who else adm, s, 500, meth)
        f.expect((balance_of("panel_admins", rid), round(income() - inc, 2)) == (600, 0), "%s: the reseller has %.2f and income moved by %.2f" % (what, balance_of("panel_admins", rid), income() - inc))
    s = cust("hb4")
    inc = income()
    activate(adm, s, 500)
    f.expect(round(income() - inc, 2) == 500, "the office's own customer: income moved by %.2f" % (income() - inc))
    f.done()


@test("REV.income_keeps_owner", "review 2026-12-26 no. 17 (every payment remembers whose customer it was: moving or deleting the customer later never changes past company income)")
def t_rev_income_owner():
    f = Failures()
    adm = client(admin_id())
    total = lambda: round(float(one("SELECT COALESCE(SUM(p.amount),0) t FROM payments_live p WHERE " + X["db"].OWN_PAYMENT)["t"]), 2)
    rid, rname = mk_reseller(1000)
    office, theirs = cust("ow"), cust("ow", created_by=rname)
    t0 = total()
    for s in (office, theirs):
        adm.post("/subscribers/%d/renew" % s, data={"_csrf": "ci", "days": "30", "amount": "500", "method": "cash"})
        adm.post("/payments/add", data={"_csrf": "ci", "username": one("SELECT username u FROM subscribers WHERE id=%s", (s,))["u"], "amount": "50", "method": "cash"})
    f.expect(round(total() - t0, 2) == 550, "set-up: income moved by %.2f, expected the office's 550" % (total() - t0))
    run("UPDATE subscribers SET created_by=%s WHERE id=%s", (rname, office))
    run("UPDATE subscribers SET created_by='admin' WHERE id=%s", (theirs,))
    f.expect(round(total() - t0, 2) == 550, "after moving both customers the past income is %.2f instead of 550" % (total() - t0))
    run("DELETE FROM subscribers WHERE id IN (%s,%s)", (office, theirs))
    f.expect(round(total() - t0, 2) == 550, "after deleting both customers the past income is %.2f instead of 550" % (total() - t0))
    f.done()


@test("REV.mid_change", "owner's rule 2026-12-26, no. 18 (Mid-Period Package Change: a package changed while it still runs costs only the difference for the days left, for the customer and for the seller; the expiry stays; only with the tick; a void puts all of it back)")
def t_rev_mid_change():
    f = Failures()
    was = allq("SELECT role, fkey, allowed FROM role_funcs WHERE role='reseller'")
    adm = client(admin_id())
    uname = lambda s: one("SELECT username u FROM subscribers WHERE id=%s", (s,))["u"]
    mk = lambda name, price: (run("INSERT INTO plans (name, label, download_mbps, upload_mbps, price, validity_days) VALUES (%s,%s,10,10,%s,30)", (name, name, price)),
                              one("SELECT * FROM plans WHERE name=%s", (name,)))[1]
    cheap, dear = mk(uniq("mcl"), 500), mk(uniq("mch"), 1000)
    tick = lambda on: run("INSERT INTO role_funcs (role, fkey, allowed) VALUES ('reseller','sub.mid_change',%s) ON DUPLICATE KEY UPDATE allowed=VALUES(allowed)", (on,))
    state = lambda s: one("SELECT plan_id p, expiry_date e, expiry_time t, status st, balance b FROM subscribers WHERE id=%s", (s,))
    pays = lambda s: one("SELECT COUNT(*) c FROM payments_live WHERE subscriber_id=%s", (s,))["c"]

    def seller(money):
        rid, rname = mk_reseller(money)
        for p, cost in ((cheap, 400), (dear, 800)):
            run("INSERT INTO user_plans (user_id, plan_id, price, sub_profit, subreseller_profit) VALUES (%s,%s,%s,%s,0)", (rid, p["id"], cost, float(p["price"]) - cost))
        return rid, rname

    def mkcust(rname, plan=cheap, left=20, **k):
        s = cust("mc", created_by=rname, **k)
        run("UPDATE subscribers SET plan_id=%s, expiry_date=CURDATE() + INTERVAL %s DAY, expiry_time='23:30', status='active' WHERE id=%s", (plan["id"], left, s))
        return s

    def go(c, s, plan, amount=None, **k):
        d = {"_csrf": "ci", "username": uname(s), "plan_id": str(plan["id"])}
        if amount is not None:
            d.update(payment="on", method="cash", amount=str(amount))
        c.post("/subscribers/activate", data=dict(d, **k))

    try:
        rid, rname = seller(1000)
        c = client(rid)
        s = mkcust(rname)
        old = state(s)
        tick(0)
        go(c, s, dear, 333.33)
        f.expect(state(s) == old and balance_of("panel_admins", rid) == 1000 and pays(s) == 0, "without the tick a reseller changed a running package: %s" % state(s))
        j = c.get("/subscribers/charge-info?u=%s&plan=%d" % (uname(s), dear["id"])).get_json()
        f.expect("Mid-Period" in (j.get("error") or ""), "without the tick the window does not say why: %s" % j)
        tick(1)
        j = c.get("/subscribers/charge-info?u=%s&plan=%d" % (uname(s), dear["id"])).get_json()
        f.expect((j.get("price"), (j.get("charge") or {}).get("cost"), j.get("switch")) == (333.33, 266.67, 20), "the window shows %s" % j)
        # cash, 20 days left: 500 -> 1000 costs 333.33, the reseller pays 266.67
        go(c, s, dear, 333.33)
        n = state(s)
        f.expect((n["p"], n["e"], n["t"], n["st"], float(n["b"])) == (dear["id"], old["e"], old["t"], "active", 0), "after the change: %s" % n)
        f.expect(balance_of("panel_admins", rid) == 733.33, "the reseller has %.2f instead of 733.33" % balance_of("panel_admins", rid))
        p = one("SELECT * FROM payments WHERE subscriber_id=%s ORDER BY id DESC LIMIT 1", (s,)) or {}
        f.expect((float(p.get("amount") or 0), float(p.get("cost") or 0), p.get("days_added"), p.get("swap_days")) == (333.33, 266.67, 0, 20), "the payment: %s" % p)
        grp = [r["groupname"] for r in allq("SELECT groupname FROM radusergroup WHERE username=%s", (uname(s),))]
        f.expect(dear["name"] in grp and cheap["name"] not in grp, "RADIUS still has %s" % grp)
        for page in ("/subscribers/%d" % s, "/payments/%d/receipt" % p["id"]):
            r = adm.get(page)
            f.expect(r.status_code != 200 or "ackage change" in r.get_data(as_text=True), "%s does not name the package change" % page)
        # a page opened before the change must not turn into a paid renewal
        go(c, s, dear, 333.33, seen_expiry=old["e"].isoformat(), seen_plan=str(cheap["id"]))
        f.expect(state(s) == n and balance_of("panel_admins", rid) == 733.33, "an old page booked a second time: %s" % state(s))
        # the same package while it runs is an ordinary renewal, as before
        s2 = mkcust(rname)
        go(c, s2, cheap, 500)
        f.expect(days_left(s2) == 50 and balance_of("panel_admins", rid) == 333.33, "an ordinary renewal: %s days, the reseller has %.2f" % (days_left(s2), balance_of("panel_admins", rid)))
        # void puts the package and the money back
        v = _fn_void("void_payment", p["id"], "wrong package")
        f.expect(v[0] == "ok" and state(s) == old and balance_of("panel_admins", rid) == 600, "void: %s, %s, the reseller has %.2f" % (v[:2], state(s), balance_of("panel_admins", rid)))
        # to a cheaper package: nothing is charged and nothing is returned
        s3 = mkcust(rname, plan=dear)
        e3 = state(s3)["e"]
        go(c, s3, cheap, 0)
        n = state(s3)
        f.expect((n["p"], n["e"], float(n["b"])) == (cheap["id"], e3, 0) and balance_of("panel_admins", rid) == 600, "to a cheaper package: %s, the reseller has %.2f" % (n, balance_of("panel_admins", rid)))
        # a typed date cannot be mixed in, and a suspended customer with days left is no way round
        run("INSERT INTO role_funcs (role, fkey, allowed) VALUES ('reseller','sub.custom_expiry',1) ON DUPLICATE KEY UPDATE allowed=1")
        s4 = mkcust(rname)
        o4 = state(s4)
        go(c, s4, dear, 5000, custom="on", expiry=one("SELECT CURDATE() + INTERVAL 21 DAY d")["d"].isoformat())
        f.expect(state(s4) == o4, "Custom Expiry together with a change: %s" % state(s4))
        run("UPDATE subscribers SET status='suspended' WHERE id=%s", (s4,))
        o4 = state(s4)
        tick(0)
        go(c, s4, dear, 1000)
        f.expect(state(s4) == o4, "a suspended customer with 20 days left got the dear package without the tick: %s" % state(s4))
        # an ended customer: the full month, no tick needed
        s5 = mkcust(rname, left=-3)
        rid2, rname2 = seller(1000)
        run("UPDATE subscribers SET created_by=%s WHERE id=%s", (rname2, s5))
        go(client(rid2), s5, dear, 1000)
        f.expect(state(s5)["p"] == dear["id"] and days_left(s5) == 30 and balance_of("panel_admins", rid2) == 200, "an ended customer: %s, the reseller has %.2f" % (state(s5), balance_of("panel_admins", rid2)))
        # the seller cannot pay the cost: nothing changes
        tick(1)
        rid3, rname3 = seller(200)
        s6 = mkcust(rname3)
        o6 = state(s6)
        go(client(rid3), s6, dear, 333.33)
        f.expect(state(s6) == o6 and balance_of("panel_admins", rid3) == 200, "a reseller with 200 paid 266.67: %s" % state(s6))
        # Mass Activation on another package, paid from the customers' balance: the running one pays only the difference
        rid4, rname4 = seller(1000)
        s7, s8 = mkcust(rname4), mkcust(rname4)
        run("INSERT INTO role_funcs (role, fkey, allowed) VALUES ('reseller','sub.mass_activation',1) ON DUPLICATE KEY UPDATE allowed=1")
        adm.post("/subscribers/%d/balance" % s7, data={"_csrf": "ci", "amount": "400", "method": "cash"})          # taken from the reseller: 600 left
        o7 = state(s7)
        client(admin_id()).post("/subscribers/mass-activate", data={"_csrf": "ci", "ids": [str(s7), str(s8)], "plan_id": str(dear["id"]), "method": "balance"})
        n = state(s7)
        f.expect((n["p"], n["e"], round(float(n["b"]), 2)) == (dear["id"], o7["e"], 66.67) and state(s8)["p"] == cheap["id"], "Mass Activation: %s and %s" % (n, state(s8)))
        f.expect(balance_of("panel_admins", rid4) == 666.66, "Mass Activation: the reseller has %.2f instead of 666.66 (600 + 66.66 profit)" % balance_of("panel_admins", rid4))
        # bKash booked by the administrator: the company keeps it, the reseller gets the profit
        s9 = mkcust(rname4)
        go(adm, s9, dear, 333.33, method="bKash", trx_id=new_trx())
        f.expect(state(s9)["p"] == dear["id"] and balance_of("panel_admins", rid4) == 733.32, "bKash by the administrator: the reseller has %.2f instead of 733.32" % balance_of("panel_admins", rid4))
        # a sub-reseller at 450 / 900 pays 300, the reseller above (400 / 800) gets 33.33 of it; a void takes both back
        up, _n = seller(1000)
        sub, subname = seller(1000)
        run("UPDATE panel_admins SET role='subreseller', parent_id=%s WHERE id=%s", (up, sub))
        run("UPDATE user_plans SET price=IF(plan_id=%s,450,900), sub_profit=IF(plan_id=%s,50,100) WHERE user_id=%s", (cheap["id"], cheap["id"], sub))
        s10 = mkcust(subname)
        go(adm, s10, dear, 333.33)
        f.expect((balance_of("panel_admins", sub), balance_of("panel_admins", up)) == (700, 1033.33), "sub-reseller %.2f and reseller %.2f instead of 700 and 1033.33" % (balance_of("panel_admins", sub), balance_of("panel_admins", up)))
        _fn_void("void_payment", one("SELECT MAX(id) i FROM payments WHERE subscriber_id=%s", (s10,))["i"], "wrong package")
        f.expect((balance_of("panel_admins", sub), balance_of("panel_admins", up)) == (1000, 1000), "void: sub-reseller %.2f and reseller %.2f" % (balance_of("panel_admins", sub), balance_of("panel_admins", up)))
        # moved to another reseller within the first days: this profit moves too
        rid5, rname5 = seller(0)
        with X["app"].test_request_context("/"):
            m = X["X"].running_profit([one("SELECT * FROM subscribers WHERE id=%s", (s9,))], one("SELECT * FROM panel_admins WHERE id=%s", (rid5,)))
        f.expect([(x["share"], x["days"]) for x in m] == [(66.66, 0)], "transfer: %s" % [(x["share"], x["days"]) for x in m])
    finally:
        run("DELETE FROM role_funcs WHERE role='reseller'")
        for r in was:
            run("INSERT INTO role_funcs (role, fkey, allowed) VALUES (%s,%s,%s)", (r["role"], r["fkey"], r["allowed"]))
    f.done()


@test("REV.migration_charge", "owner's rule 2026-12-30, no. 19 (Migration and the bulk package change always charge the days left, as Activation does: the difference, for the customer and the seller; the expiry and a suspension stay; nothing when no days are left; once only; a void puts all of it back)")
def t_rev_migration_charge():
    f = Failures()
    adm = client(admin_id())
    mk = lambda name, price: (run("INSERT INTO plans (name, label, download_mbps, upload_mbps, price, validity_days) VALUES (%s,%s,10,10,%s,30)", (name, name, price)),
                              one("SELECT * FROM plans WHERE name=%s", (name,)))[1]
    cheap, dear = mk(uniq("mgl"), 500), mk(uniq("mgh"), 1000)
    state = lambda s: one("SELECT plan_id p, expiry_date e, expiry_time t, status st, balance b FROM subscribers WHERE id=%s", (s,))
    pays = lambda s: one("SELECT COUNT(*) c FROM payments_live WHERE subscriber_id=%s", (s,))["c"]
    last = lambda s: one("SELECT * FROM payments WHERE subscriber_id=%s ORDER BY id DESC LIMIT 1", (s,)) or {}

    def seller(money):
        rid, rname = mk_reseller(money)
        for p, cost in ((cheap, 400), (dear, 800)):
            run("INSERT INTO user_plans (user_id, plan_id, price, sub_profit, subreseller_profit) VALUES (%s,%s,%s,%s,0)", (rid, p["id"], cost, float(p["price"]) - cost))
        return rid, rname

    def mkcust(by, plan=cheap, left=20, bal=0, status="active"):
        s = cust("mg", created_by=by)
        run("UPDATE subscribers SET plan_id=%s, expiry_date=CURDATE() + INTERVAL %s DAY, expiry_time='23:30', status=%s, balance=%s WHERE id=%s", (plan["id"], left, status, bal, s))
        return s

    mig = lambda s, plan, c=None, **k: (c or adm).post("/subscribers/%d/migrate" % s, data=dict({"_csrf": "ci", "plan_id": str(plan["id"])}, **k))
    # a company customer, from the balance, and the same form sent twice
    s = mkcust("admin", bal=400)
    old = state(s)
    mig(s, dear)
    mig(s, dear)
    n = state(s)
    f.expect((n["p"], n["e"], n["t"], float(n["b"]), pays(s)) == (dear["id"], old["e"], old["t"], 66.67, 1), "from the balance, sent twice: %s, %s payments" % (n, pays(s)))
    f.expect((float(last(s)["amount"]), last(s)["swap_days"], last(s)["days_added"]) == (333.33, 20, 0), "the payment: %s" % last(s))
    v = _fn_void("void_payment", last(s)["id"], "wrong package")
    f.expect(v[0] == "ok" and state(s) == old, "void: %s, %s" % (v[:2], state(s)))
    # the balance is too low, or the window showed another price: nothing changes
    s = mkcust("admin", bal=100)
    old = state(s)
    mig(s, dear)
    mig(s, dear, method="cash", seen_price="300.00")
    f.expect(state(s) == old and pays(s) == 0, "balance too low / another price shown: %s" % state(s))
    mig(s, dear, method="cash", seen_price="333.33")
    f.expect((state(s)["p"], float(state(s)["b"]), pays(s)) == (dear["id"], 100, 1), "cash: %s" % state(s))
    # a reseller's customer: the reseller pays 266.67; a short balance only after it was confirmed
    rid, rname = seller(1000)
    s = mkcust(rname)
    mig(s, dear, method="cash")
    f.expect(state(s)["p"] == dear["id"] and balance_of("panel_admins", rid) == 733.33, "a reseller's customer, cash: the reseller has %.2f instead of 733.33" % balance_of("panel_admins", rid))
    s = mkcust(rname)
    mig(s, dear)
    f.expect(state(s)["p"] == cheap["id"] and balance_of("panel_admins", rid) == 733.33, "the shortfall was taken without a confirmation")
    mig(s, dear, cover_ok="333.33")
    f.expect(state(s)["p"] == dear["id"] and balance_of("panel_admins", rid) == 466.66
             and float(one("SELECT COALESCE(SUM(amount),0) t FROM seller_dues WHERE subscriber_id=%s", (s,))["t"]) == 333.33, "the reseller puts in the rest: %.2f instead of 466.66" % balance_of("panel_admins", rid))
    rid2, rname2 = seller(100)
    s = mkcust(rname2)
    old = state(s)
    mig(s, dear, method="cash")
    f.expect(state(s) == old and pays(s) == 0 and balance_of("panel_admins", rid2) == 100, "a reseller with 100 paid 266.67: %s" % state(s))
    # cheaper: nothing charged; ended: only the package; suspended: charged and still suspended
    s = mkcust("admin", plan=dear, bal=50)
    mig(s, cheap)
    f.expect((state(s)["p"], float(state(s)["b"])) == (cheap["id"], 50), "to a cheaper package: %s" % state(s))
    s = mkcust("admin", left=-3, bal=50)
    old = state(s)
    mig(s, dear)
    f.expect(state(s) == dict(old, p=dear["id"]) and pays(s) == 0, "an ended customer: %s" % state(s))
    s = mkcust("admin", bal=400, status="suspended")
    mig(s, dear)
    f.expect((state(s)["p"], state(s)["st"], float(state(s)["b"])) == (dear["id"], "suspended", 66.67), "a suspended customer: %s" % state(s))
    # ticked customers: each from the own balance, a low one is skipped
    a, b, c = mkcust("admin", bal=400), mkcust("admin", bal=10), mkcust("admin", plan=dear, bal=400)
    adm.post("/subscribers/bulk", data={"_csrf": "ci", "ids": [str(a), str(b), str(c)], "action": "plan", "plan_id": str(dear["id"])})
    f.expect([(state(i)["p"], float(state(i)["b"])) for i in (a, b, c)] == [(dear["id"], 66.67), (cheap["id"], 10), (dear["id"], 400)], "bulk change: %s" % [state(i) for i in (a, b, c)])
    # Expiry date and time: every day picked is paid for (the difference for the days left + the new package's price for the days after)
    day = lambda n: one("SELECT CURDATE() + INTERVAL %s DAY d", (n,))["d"].isoformat()
    rid4, rname4 = seller(1000)
    s = mkcust(rname4, bal=0)
    old = state(s)
    name = one("SELECT username u FROM subscribers WHERE id=%s", (s,))["u"]
    j = adm.get("/subscribers/charge-info?mig=1&u=%s&plan=%d&exp=%s&t=22:15" % (name, dear["id"], day(30))).get_json()
    f.expect((j.get("price"), j.get("switch"), j.get("extra"), (j.get("charge") or {}).get("cost")) == (666.66, 20, 10, 533.34) and "10:15" in (j.get("ends") or ""), "the window with 10 days more: %s" % j)
    f.expect((j.get("diff"), (j.get("new") or {}).get("price"), (j.get("old") or {}).get("price"), (j.get("old") or {}).get("days")) == (333.33, 1000, 500, 30), "the steps of the sum: %s" % j)
    mig(s, dear, method="cash", expiry=day(30), expiry_time="22:15", seen_price="666.66")
    n = state(s)
    f.expect((n["p"], n["e"].isoformat(), n["t"], float(n["b"]), pays(s)) == (dear["id"], day(30), "22:15", 0, 2), "10 days more: %s, %s payments" % (n, pays(s)))
    f.expect(balance_of("panel_admins", rid4) == 466.66, "10 days more: the reseller has %.2f instead of 466.66" % balance_of("panel_admins", rid4))
    for _i in range(2):                                            # the later payment first
        v = _fn_void("void_payment", one("SELECT MAX(id) i FROM payments_live WHERE subscriber_id=%s", (s,))["i"], "wrong package")
        f.expect(v[0] == "ok", "void: %s" % (v[:2],))
    f.expect(state(s) == old and balance_of("panel_admins", rid4) == 1000, "after both voids: %s, the reseller has %.2f" % (state(s), balance_of("panel_admins", rid4)))
    s = mkcust("admin", bal=500)                                   # enough for the first part only: neither is booked
    old = state(s)
    mig(s, dear, expiry=day(30))
    f.expect(state(s) == old and pays(s) == 0, "half of it was booked: %s, %s payments" % (state(s), pays(s)))
    mig(s, dear, expiry=day(10))
    f.expect(state(s) == old and pays(s) == 0, "an earlier date was accepted: %s" % state(s))
    mig(s, dear, expiry=day(20), expiry_time="21:00")              # the same date: only the difference; the time is free
    n = state(s)
    f.expect((n["p"], n["e"], n["t"], float(n["b"]), pays(s)) == (dear["id"], old["e"], "21:00", 166.67, 1), "the same date, another time: %s" % n)
    s = mkcust("admin", left=-3, bal=400)                          # ended: the days from today
    mig(s, dear, expiry=day(10), expiry_time="20:00")
    n = state(s)
    f.expect((n["p"], n["e"].isoformat(), n["t"], float(n["b"]), pays(s)) == (dear["id"], day(10), "20:00", 66.67, 1), "an ended customer, 10 days: %s" % n)
    # staff book no payments, so they cannot change a running package, whatever is ticked
    was = allq("SELECT role, fkey, allowed FROM role_funcs WHERE role='support'")
    try:
        for k in ("sub.migration", "svc.packages"):
            run("INSERT INTO role_funcs (role, fkey, allowed) VALUES ('support',%s,1) ON DUPLICATE KEY UPDATE allowed=1", (k,))
        rid3, _n = mk_reseller(0)
        run("UPDATE panel_admins SET role='support' WHERE id=%s", (rid3,))
        s = mkcust("admin", bal=400)
        old = state(s)
        mig(s, dear, c=client(rid3))
        f.expect(state(s) == old, "staff changed a running package: %s" % state(s))
    finally:
        run("DELETE FROM role_funcs WHERE role='support'")
        for r in was:
            run("INSERT INTO role_funcs (role, fkey, allowed) VALUES (%s,%s,%s)", (r["role"], r["fkey"], r["allowed"]))
    page = adm.get("/subscribers/%d" % a).get_data(as_text=True)
    f.expect('id="migrate-form"' in page and "js/migrate.js" in page and 'data-mg="sum"' in page and 'id="mg-exp"' in page and 'id="mg-time"' in page, "the Migration window does not show the price")
    j = adm.get("/subscribers/charge-info?u=%s&plan=%d" % (one("SELECT username u FROM subscribers WHERE id=%s", (b,))["u"], dear["id"])).get_json()
    f.expect((j.get("price"), j.get("switch"), j.get("balance")) == (333.33, 20, 10), "the window would show %s" % j)
    f.done()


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
    # the old tests send SMS with fixed 2026 dates: the age check (N-03, 48 hours) is off for them; N03.* tests switch it on
    run("INSERT INTO settings (skey, svalue) VALUES ('bksms_max_age_hours','0') ON DUPLICATE KEY UPDATE svalue='0'")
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
