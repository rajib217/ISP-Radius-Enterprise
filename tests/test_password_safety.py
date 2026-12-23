"""S0 regression tests: no unsafe password value may reach FreeRADIUS (audit findings N-01 and N-16).

Background (docs/FULL_PROJECT_HEALTH_AUDIT.md, N-01): FreeRADIUS treats a stored value that starts and ends with a back quote as
an expression and evaluates it when the user is authorised, and it strips a pair of single or double quotes around a value.
The panel stores customer passwords as radcheck Cleartext-Password rows, so every place that writes a password must refuse
such values. This file checks the central rule (radius.password_hazard), the last-line guard inside radius.sync_subscriber and
every writer: staff create / edit form, staff password reset, CSV import and the customer portal. It also checks the read-only
scan query in deploy/scan-unsafe-radius-passwords.sql.

Two ways to run it:
  * from tests/test_pages.py (CI): run_checks() is called at the end of check_rules(), on the data that test seeded;
  * on its own:  python tests/test_password_safety.py   (needs the same DB_* variables and an EMPTY isolated test database)

Safe by construction: it only talks to 127.0.0.1 / localhost databases, and it uses harmless values (no SQL payloads).
"""
import ast
import io
import os
import re
import sys
import traceback

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PANEL = os.path.join(ROOT, "panel")

# values the panel must refuse (a back quote, single or double quote pair around the whole value; an expression marker;
# control characters)
UNSAFE = [
    "`abc123`",
    "`%{User-Name}`",
    "'abc123'",
    '"abc123"',
    "``",
    "pa%{x}ss",
    "abcd%{Packet-Type}",
    "ab\x01cd12",
    "ab\ncd12",
]
# values that must still be accepted (quotes or back quotes that do not wrap the whole value, ordinary text)
SAFE = ["Secret12", "pa'ss12", 'pa"ss12', "pa`ss12", "`abc123", "abc123`", "'abc123", "p%ss12", "pa{ss}12", "A$1{b}", "বাংলা123"]
# the staff rules also need printable ASCII without spaces, so only the first ones can go through the staff forms
STAFF_SAFE = ["Secret12", "pa'ss12", 'pa"ss12', "pa`ss12", "`abc123", "abc123`", "'abc123", "p%ss12", "pa{ss}12", "A$1{b}"]


def _is_local_db():
    return os.environ.get("DB_HOST", "127.0.0.1") in ("127.0.0.1", "localhost", "::1")


# settings these checks depend on (other tests of the suite may have changed them); the old values are put back afterwards
_NEEDED = {"sub_reset_pw": "1", "portal_on": "1", "identity_optional": "1", "phone_format_on": "0", "identity_format_on": "0",
           "dup_phone": "1", "dup_nid": "1"}


def run_checks(check, flask_app, ids, db, radius):
    """check(ok, what) records one result. flask_app, ids and db come from tests/test_pages.py (or main() below)."""
    if not _is_local_db():
        check(False, "S0 password tests refuse to run: DB_HOST is not a local database")
        return
    conn = db.connect()
    try:
        with conn.cursor() as cur:
            marks = ",".join(["%s"] * len(_NEEDED))
            cur.execute("SELECT skey, svalue FROM settings WHERE skey IN (%s)" % marks, tuple(_NEEDED))
            old = {r["skey"]: r["svalue"] for r in cur.fetchall()}
            for k, v in _NEEDED.items():
                cur.execute("INSERT INTO settings (skey, svalue) VALUES (%s, %s) ON DUPLICATE KEY UPDATE svalue = VALUES(svalue)", (k, v))
        conn.commit()
    finally:
        conn.close()
    try:
        _run_checks(check, flask_app, ids, db, radius)
    finally:
        conn = db.connect()
        try:
            with conn.cursor() as cur:
                for k in _NEEDED:
                    if k in old:
                        cur.execute("UPDATE settings SET svalue = %s WHERE skey = %s", (old[k], k))
                    else:
                        cur.execute("DELETE FROM settings WHERE skey = %s", (k,))
            conn.commit()
        finally:
            conn.close()


def _run_checks(check, flask_app, ids, db, radius):
    if not _is_local_db():
        check(False, "S0 password tests refuse to run: DB_HOST is not a local database")
        return
    n = {"k": 0}

    def uniq(tag):
        n["k"] += 1
        return "s0.%s.%d" % (tag, n["k"])

    def q1(sql, args=None):
        c = db.connect()
        try:
            with c.cursor() as cur:
                cur.execute(sql, args)
                return cur.fetchone()
        finally:
            c.close()

    def qa(sql, args=None):
        c = db.connect()
        try:
            with c.cursor() as cur:
                cur.execute(sql, args)
                return cur.fetchall()
        finally:
            c.close()

    def exec_(sql, args=None):
        c = db.connect()
        try:
            with c.cursor() as cur:
                cur.execute(sql, args)
            c.commit()
        finally:
            c.close()

    def stored(username):
        r = q1("SELECT value FROM radcheck WHERE username = %s AND attribute = 'Cleartext-Password'", (username,))
        return r["value"] if r else None

    def sub_exists(username):
        return bool(q1("SELECT id FROM subscribers WHERE username = %s", (username,)))

    def guarded(fn, default=None):
        """A check that raises (for example the function does not exist yet) is a failed check, never a crash."""
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 - the point is to turn any error into a failed check
            print("      (%s: %s)" % (type(exc).__name__, str(exc)[:120]))
            return default

    def client(uid=None, cid=None):
        c = flask_app.test_client()
        ep = q1("SELECT svalue v FROM settings WHERE skey = 'session_epoch'")        # an earlier test may have set it (a restore)
        with c.session_transaction() as s:
            s["csrf"] = "ci"
            if uid:
                s["uid"] = uid
                s["sv"] = int((q1("SELECT session_ver v FROM panel_admins WHERE id = %s", (uid,)) or {}).get("v") or 0)
                s["ep"] = (ep or {}).get("v") or ""
            if cid:
                s["cid"] = cid
        return c

    plan = q1("SELECT id, name FROM plans ORDER BY id LIMIT 1")
    admin = client(uid=ids["admin"])

    def make_customer(tag, password="Start-Pw1"):
        """A customer created directly (not through a form), with a known good password."""
        user = uniq(tag)
        conn = db.connect()
        try:
            cur = conn.cursor()
            cur.execute("INSERT INTO subscribers (username, full_name, phone, status, plan_id, created_by) "
                        "VALUES (%s, 'S0 test', '01711111111', 'active', %s, 'admin')", (user, plan["id"]))
            sid = cur.lastrowid
            p = {"id": plan["id"], "name": plan["name"], "simultaneous_use": 1}
            radius.sync_subscriber(cur, user, p, "active", None, None, password=password)
            conn.commit()
        finally:
            conn.close()
        return sid, user

    def form(username, password, **extra):
        data = {"_csrf": "ci", "username": username, "password": password, "full_name": "S0 Test", "phone": "01711111111",
                "plan_id": str(plan["id"]), "status": "active", "expiry_date": "", "address": "", "area": "", "email": "",
                "static_ip": "", "identity": "", "notes": "", "where": ""}
        data.update(extra)
        return data

    # ------------------------------------------------------------------ 1. the central rule
    has_rule = hasattr(radius, "password_hazard")
    check(has_rule, "S0: radius.password_hazard() exists (the one rule every password writer uses)")
    hazard = getattr(radius, "password_hazard", lambda v: "")
    bad_refused = [v for v in UNSAFE if not guarded(lambda v=v: hazard(v), "")]
    check(has_rule and not bad_refused,
          "S0: the central rule refuses back-quote, quote-pair, expression and control-character values (missed: %d of %d)"
          % (len(bad_refused), len(UNSAFE)))
    good_kept = [v for v in SAFE if guarded(lambda v=v: hazard(v), "x")]
    check(has_rule and not good_kept,
          "S0: the central rule still accepts ordinary values and values with a quote only at one end or inside (wrongly refused: %d)"
          % len(good_kept))

    # ------------------------------------------------------------------ 2. last-line guard in sync_subscriber
    sid_g, user_g = make_customer("guard")
    kept = {}

    def try_sync(pw):
        conn = db.connect()
        try:
            cur = conn.cursor()
            p = {"id": plan["id"], "name": plan["name"], "simultaneous_use": 1}
            try:
                radius.sync_subscriber(cur, user_g, p, "active", None, None, password=pw)
                conn.commit()
                return "stored"
            except ValueError:
                conn.rollback()
                return "refused"
        finally:
            conn.close()

    results = {v: guarded(lambda v=v: try_sync(v), "error") for v in UNSAFE}
    check(all(r == "refused" for r in results.values()) and stored(user_g) == "Start-Pw1",
          "S0: radius.sync_subscriber refuses every unsafe value on its own and leaves the old password in place")
    check(guarded(lambda: try_sync("Fresh-Pw2"), "error") == "stored" and stored(user_g) == "Fresh-Pw2",
          "S0: radius.sync_subscriber still stores an ordinary new password")

    # ------------------------------------------------------------------ 3. staff form: create
    created = []
    for v in ("`abc123`", "'abc123'", '"abc123"', "pa%{x}ss"):
        u = uniq("new")
        r = admin.post("/subscribers/new", data=form(u, v))
        created.append((v, sub_exists(u), stored(u), r.status_code))
    check(all(not made and pw is None for _v, made, pw, _c in created),
          "S0: staff Add Subscriber refuses a quote-wrapped or expression password (no customer, no RADIUS row)")
    u_ok = uniq("new-ok")
    r_ok = admin.post("/subscribers/new", data=form(u_ok, "Secret'12"))
    check(sub_exists(u_ok) and stored(u_ok) == "Secret'12" and r_ok.status_code in (200, 302),
          "S0: staff Add Subscriber still accepts an ordinary password that has a quote inside")

    # ------------------------------------------------------------------ 4. staff form: edit
    sid_e, user_e = make_customer("edit")
    for v in ("`abc123`", "'abc123'", "pa%{x}ss"):
        admin.post("/subscribers/%d/edit" % sid_e, data=form(user_e, v))
    check(stored(user_e) == "Start-Pw1", "S0: staff Edit Subscriber refuses the same values and keeps the old password")
    admin.post("/subscribers/%d/edit" % sid_e, data=form(user_e, "Edited-Pw3"))
    check(stored(user_e) == "Edited-Pw3", "S0: staff Edit Subscriber still changes the password to an ordinary one")

    # ------------------------------------------------------------------ 5. staff password reset
    sid_r, user_r = make_customer("reset")
    for v in ("`abc123`", "'abc123'", '"abc123"', "pa%{x}ss"):
        admin.post("/subscribers/%d/password" % sid_r, data={"_csrf": "ci", "password": v})
    check(stored(user_r) == "Start-Pw1", "S0: staff Change Password refuses the same values and keeps the old password")
    admin.post("/subscribers/%d/password" % sid_r, data={"_csrf": "ci", "password": "Reset-Pw4"})
    check(stored(user_r) == "Reset-Pw4", "S0: staff Change Password still accepts an ordinary password")

    # ------------------------------------------------------------------ 6. CSV import
    names = {k: uniq("imp") for k in ("bq", "sq", "dq", "ex", "ok")}
    csv_text = ("username,password,plan\n"
                "%s,`abc123`,%s\n%s,'abc123',%s\n%s,\"\"\"abc123\"\"\",%s\n%s,pa%%{x}ss,%s\n%s,Import-Ok5,%s\n"
                % (names["bq"], plan["name"], names["sq"], plan["name"], names["dq"], plan["name"], names["ex"], plan["name"],
                   names["ok"], plan["name"]))
    r = admin.post("/import", data={"_csrf": "ci", "mode": "create", "file": (io.BytesIO(csv_text.encode("utf-8")), "s0.csv")},
                   content_type="multipart/form-data")
    bad_made = [k for k in ("bq", "sq", "dq", "ex") if sub_exists(names[k]) or stored(names[k]) is not None]
    check(r.status_code == 200 and not bad_made,
          "S0: CSV import refuses quote-wrapped and expression passwords row by row (created anyway: %s)" % (bad_made or "none"))
    check(sub_exists(names["ok"]) and stored(names["ok"]) == "Import-Ok5",
          "S0: CSV import still creates the rows with an ordinary password in the same file")
    # the update mode must refuse too
    sid_i, user_i = make_customer("impupd")
    upd = "username,password\n%s,`abc123`\n" % user_i
    admin.post("/import", data={"_csrf": "ci", "mode": "update", "file": (io.BytesIO(upd.encode("utf-8")), "s0u.csv")},
               content_type="multipart/form-data")
    check(stored(user_i) == "Start-Pw1", "S0: CSV import in update mode keeps the old password when the new one is unsafe")

    # ------------------------------------------------------------------ 7. customer portal
    sid_p, user_p = make_customer("portal", password="Portal-Old1")
    portal = client(cid=sid_p)
    for v in ("`abc123`", "'abc123'", '"abc123"', "pa%{x}ss", "ab\x01cd12"):
        portal.post("/portal/password", data={"_csrf": "ci", "current": "Portal-Old1", "new": v, "again": v})
    check(stored(user_p) == "Portal-Old1", "S0: the customer portal refuses the same values and keeps the old password")
    portal.post("/portal/password", data={"_csrf": "ci", "current": "Portal-Old1", "new": "Portal-New2", "again": "Portal-New2"})
    check(stored(user_p) == "Portal-New2", "S0: the customer portal still changes the password to an ordinary one")

    # ------------------------------------------------------------------ 8. coverage: no writer without the rule
    def writer_functions():
        found = []
        for fn in sorted(os.listdir(PANEL)):
            if not fn.endswith(".py"):
                continue
            src = open(os.path.join(PANEL, fn), encoding="utf-8").read()
            tree = ast.parse(src)
            for node in ast.walk(tree):
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                body = ast.get_source_segment(src, node) or ""
                for call in ast.walk(node):
                    if (isinstance(call, ast.Call) and getattr(call.func, "attr", getattr(call.func, "id", "")) == "sync_subscriber"):
                        for kw in call.keywords:
                            if kw.arg == "password" and not (isinstance(kw.value, ast.Constant) and kw.value.value is None):
                                # the create / edit pages read their form through read_sub_form(), which holds the rule
                                found.append((fn, node.name, "password_hazard" in body or "read_sub_form(" in body))
                                break
        return found

    writers = [w for w in writer_functions() if w[0] != "radius.py"]
    missing = sorted({"%s:%s" % (f, name) for f, name, ok in writers if not ok})
    check(bool(writers) and not missing,
          "S0: every function that passes a password to sync_subscriber checks it with password_hazard (without: %s)"
          % (", ".join(missing) or "none"))

    app_src = open(os.path.join(PANEL, "app.py"), encoding="utf-8").read()
    rsf = re.search(r"def read_sub_form\(.*?(?=\n@app\.route)", app_src, re.S)
    check(bool(rsf) and "password_hazard" in rsf.group(0),
          "S0: read_sub_form() (behind Add and Edit Subscriber) applies the password rule")

    # ------------------------------------------------------------------ 9. the read-only scan query
    scan_path = os.path.join(ROOT, "deploy", "scan-unsafe-radius-passwords.sql")
    scan_ok = os.path.isfile(scan_path)
    check(scan_ok, "S0: deploy/scan-unsafe-radius-passwords.sql exists")
    if scan_ok:
        text = open(scan_path, encoding="utf-8").read()
        code = re.sub(r"--[^\n]*", "", text)
        words = set(re.findall(r"[A-Za-z_]+", code.upper()))
        forbidden = words & {"INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "CREATE", "TRUNCATE", "REPLACE", "GRANT", "CALL", "SET"}
        statements = [s for s in code.split(";") if s.strip()]
        check(not forbidden and len(statements) == 1 and statements[0].strip().upper().startswith(("SELECT", "(SELECT")),
              "S0: the scan file is one read-only SELECT (no write keyword: %s)" % (", ".join(sorted(forbidden)) or "none"))
        check("VALUE" not in {c.strip().upper() for c in re.findall(r"AS\s+(\w+)", code, re.I)},
              "S0: the scan reports usernames and reasons, never the password itself")
        planted = {}
        for tag, val in (("bq", "`planted1`"), ("sq", "'planted2'"), ("ex", "pl%{x}anted"), ("ok", "Plain-Ok1")):
            u = uniq("scan-" + tag)
            exec_("INSERT INTO radcheck (username, attribute, op, value) VALUES (%s, 'Cleartext-Password', ':=', %s)", (u, val))
            planted[tag] = u
        try:
            rows = qa(code.strip().rstrip(";"))
            hit = {r.get("username") for r in rows}
            cols = set(rows[0].keys()) if rows else set()
            check({planted["bq"], planted["sq"], planted["ex"]} <= hit and planted["ok"] not in hit,
                  "S0: the scan finds the planted quote-wrapped and expression rows and not the ordinary one")
            check("value" not in {c.lower() for c in cols} and not any("planted" in str(v) for r in rows for v in r.values()),
                  "S0: the scan output holds no password text")
        finally:
            for u in planted.values():
                exec_("DELETE FROM radcheck WHERE username = %s", (u,))


def main():
    """Stand-alone run on an EMPTY isolated test database (same variables as tests/test_pages.py)."""
    sys.path.insert(0, os.path.join(ROOT, "tests"))
    import test_pages as T                      # noqa: E402 - sets up the import path, environment and shims
    import db                                   # noqa: E402
    import radius                               # noqa: E402
    if not _is_local_db():
        sys.exit("refusing to run: DB_HOST is not a local database")
    conn = db.connect()
    ids = T.seed(conn)
    conn.close()
    import subprocess
    import urllib.request
    subprocess.run = subprocess.Popen = subprocess.check_output = subprocess.call = T.blocked
    urllib.request.urlopen = T.blocked
    import app as panel
    flask_app = panel.app
    flask_app.config.update(TESTING=False, PROPAGATE_EXCEPTIONS=True)
    bad = []

    def check(ok, what):
        print("  %s %s" % ("ok  " if ok else "FAIL", what))
        if not ok:
            bad.append(what)
    try:
        run_checks(check, flask_app, ids, db, radius)
    except Exception:
        traceback.print_exc()
        bad.append("the test itself crashed")
    print("== %d password check(s) failed" % len(bad) if bad else "== all password checks hold")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
