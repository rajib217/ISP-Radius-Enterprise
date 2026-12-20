"""Live check with a real FreeRADIUS: a password the panel accepts is compared literally, never evaluated (audit finding N-01).

It starts a private FreeRADIUS on 127.0.0.1 (a random high port) in a temporary folder, with a SQLite file instead of
MariaDB (FreeRADIUS reads stored values the same way for every SQL driver) and the `pap` module, then sends real
Access-Requests with radclient. Nothing is installed or changed on the machine; the folder is removed afterwards.
It uses only harmless expressions (the user's own name), never SQL.

  1. SENSITIVITY: a back-quote-wrapped value IS evaluated by this FreeRADIUS (the user logs in with their own username as the
     password). If a future FreeRADIUS stops doing this the test says so, and the hazard should be re-assessed.
  2. SAFETY: every value that radius.password_hazard() accepts is compared literally: the exact password is accepted, the
     user's name and the unwrapped text are not.
  3. The values radius.password_hazard() refuses are exactly the values that behave differently in 1 (wrapped).

Skips (exit 0, says SKIP) when freeradius or radclient is not installed, or on Windows. Run:  python3 tests/test_freeradius_password_literal.py
"""
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "panel"))
import radius  # noqa: E402  (plain Python, no Flask needed)

CONF = """prefix = /usr
libdir = /usr/lib/freeradius
confdir = @D
raddbdir = @D
logdir = @D
run_dir = @D
radacctdir = @D
name = pwlit
pidfile = @D/pid
max_request_time = 10
security {
	max_attributes = 200
	reject_delay = 0
	status_server = no
	allow_vulnerable_openssl = yes
}
client local {
	ipaddr = 127.0.0.1
	secret = literal-test
}
thread pool {
	start_servers = 1
	max_servers = 2
	min_spare_servers = 1
	max_spare_servers = 2
}
modules {
	pap {
	}
	sql {
		driver = "rlm_sql_sqlite"
		dialect = "sqlite"
		sqlite {
			filename = "@D/t.db"
		}
		sql_user_name = "%{User-Name}"
		read_groups = no
		read_profiles = no
		authorize_check_query = "SELECT id, username, attribute, value, op FROM radcheck WHERE username = '%{SQL-User-Name}' ORDER BY id"
		authorize_reply_query = "SELECT id, username, attribute, value, op FROM radreply WHERE username = '%{SQL-User-Name}' ORDER BY id"
		pool {
			start = 3
			min = 3
			max = 5
			spare = 0
			uses = 0
			lifetime = 0
			idle_timeout = 60
		}
	}
}
server default {
	listen {
		type = auth
		ipaddr = 127.0.0.1
		port = @PORT
	}
	authorize {
		sql
		pap
	}
	authenticate {
		Auth-Type PAP {
			pap
		}
	}
}
"""

# (username, stored value). The first two are wrapped, so they are evaluated or stripped by FreeRADIUS.
WRAPPED = [("wbq", "`%{User-Name}`"), ("wsq", "'wsq-secret1'"), ("wdq", '"wdq-secret1"')]
ORDINARY = [("o1", "Plain-Secret1"), ("o2", "pa'ss-Secret2"), ("o3", "pa`ss-Secret3"), ("o4", "`open-Secret4"),
            ("o5", "close-Secret5`"), ("o6", "p%ss-Secret6"), ("o7", "br{ace}-Secret7")]


def skip(why):
    print("SKIP: %s" % why)
    sys.exit(0)


def main():
    if os.name == "nt":
        skip("needs Linux (FreeRADIUS)")
    fr, rc = shutil.which("freeradius") or shutil.which("freeradius", path="/usr/sbin"), shutil.which("radclient")
    if not fr or not rc:
        skip("freeradius or radclient is not installed")
    if not os.path.exists("/usr/lib/freeradius/rlm_sql_sqlite.so"):
        skip("the FreeRADIUS SQLite driver (freeradius-sqlite or the base package) is not installed")
    bad = []

    def check(ok, what):
        print("  %s %s" % ("ok  " if ok else "FAIL", what))
        if not ok:
            bad.append(what)

    work = tempfile.mkdtemp(prefix="pwlit.")
    server = None
    try:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        with open(os.path.join(work, "dictionary"), "w") as f:
            f.write("$INCLUDE /usr/share/freeradius/dictionary\n")
        with open(os.path.join(work, "radiusd.conf"), "w") as f:
            f.write(CONF.replace("@D", work).replace("@PORT", str(port)))
        db = sqlite3.connect(os.path.join(work, "t.db"))
        db.executescript("CREATE TABLE radcheck(id integer primary key, username, attribute, op, value);"
                         "CREATE TABLE radreply(id integer primary key, username, attribute, op, value);"
                         "CREATE TABLE radusergroup(username, groupname, priority);"
                         "CREATE TABLE radgroupcheck(id integer primary key, groupname, attribute, op, value);"
                         "CREATE TABLE radgroupreply(id integer primary key, groupname, attribute, op, value);")
        for user, value in WRAPPED + ORDINARY:
            db.execute("INSERT INTO radcheck(username, attribute, op, value) VALUES (?, 'Cleartext-Password', ':=', ?)", (user, value))
        db.commit()
        db.close()
        log = open(os.path.join(work, "server.log"), "w")
        server = subprocess.Popen([fr, "-X", "-d", work, "-l", "stdout"], stdout=log, stderr=subprocess.STDOUT)
        ready = False
        for _ in range(40):
            time.sleep(0.25)
            if "Ready to process requests" in open(os.path.join(work, "server.log")).read():
                ready = True
                break
        if not ready:
            print(open(os.path.join(work, "server.log")).read()[-1500:])
            skip("the private FreeRADIUS did not start here")

        def login(user, password):
            p = subprocess.run([rc, "-t", "3", "-r", "1", "127.0.0.1:%d" % port, "auth", "literal-test"],
                               input='User-Name = "%s"\nUser-Password = "%s"\n' % (user, password.replace("\\", "\\\\").replace('"', '\\"')),
                               capture_output=True, text=True, timeout=15)
            out = p.stdout + p.stderr
            if os.environ.get("PWLIT_DEBUG"):
                print("    [%s / %s] -> %s" % (user, password, out.strip().replace("\n", " | ")[:200]))
            return "Received Access-Accept" in out

        # 1. sensitivity: the hazard is real on this FreeRADIUS
        evaluated = login("wbq", "wbq")                     # `%{User-Name}` stored: the user's own name opens the account
        stripped = login("wsq", "wsq-secret1") and not login("wsq", "'wsq-secret1'")
        check(evaluated, "this FreeRADIUS evaluates a back-quote-wrapped stored value (the hazard the panel must keep out)")
        check(stripped, "this FreeRADIUS strips a single-quote pair around a stored value (so the customer's real password fails)")
        # 3. the rule names exactly the values that misbehave
        hazard = getattr(radius, "password_hazard", None)
        check(hazard is not None, "radius.password_hazard() exists")
        if hazard:
            check(all(hazard(v) for _u, v in WRAPPED), "the panel's rule refuses every value that behaves differently above")
            check(not any(hazard(v) for _u, v in ORDINARY), "the panel's rule accepts every ordinary value tested below")
            # 2. safety: what the rule accepts is compared literally
            for user, value in ORDINARY:
                ok_exact = login(user, value)
                not_name = not login(user, user)
                check(ok_exact and not_name, "accepted value %r is compared literally (exact password in, user name out)" % value)
    finally:
        if server:
            server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
        shutil.rmtree(work, ignore_errors=True)
    print("== %d live check(s) failed" % len(bad) if bad else "== all live FreeRADIUS checks hold")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
