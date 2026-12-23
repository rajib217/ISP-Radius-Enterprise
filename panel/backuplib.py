"""Database backup and restore, plus the Google Drive copy.

Used three ways:
  * imported by the panel pages (mod_backup.py) for listing, Google sign-in and file checks
  * run by the panel as a detached worker:  python3 backuplib.py backup | restore NAME | fetch FILE_ID
  * run by the systemd timer every 10 minutes:  python3 backuplib.py scheduled

A backup is one .tar file holding everything needed to bring the panel back:
  database.sql.gz      a gzip-compressed SQL dump of the whole panel + RADIUS database (customers, ledgers, payments,
                       packages, users, every setting, tickets, RADIUS users and accounting)
  files/photos/ ...    the files the panel keeps outside the database: customer photos, documents, ticket work photos
                       and the logo / branding images (FILE_DIRS)
  manifest.json        what is inside
Older backups are a bare .sql.gz (database only); they still restore. Not included on purpose: /etc/isp-panel/panel.env
(PANEL_SETTINGS_KEY reads the encrypted secret settings; keep a copy of it apart from the backups).
"""
import tracelog
import glob
import gzip
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import fcntl
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

DATA_DIR = os.environ.get("PANEL_DATA_DIR", "/var/lib/isp-panel")
DIR = os.path.join(DATA_DIR, "backups")
STATUS = os.path.join(DIR, "status.json")
LOCK = os.path.join(DIR, ".lock")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,118}\.(sql\.gz|tar)$")
FILE_DIRS = ("photos", "documents", "ticket_photos", "branding")     # folders in DATA_DIR that go into a backup
DB_MEMBER = "database.sql.gz"
APP_DIR = os.path.dirname(os.path.abspath(__file__))
MAX_UPLOAD = 4 * 1024 ** 3
SCOPE = "https://www.googleapis.com/auth/drive.file"
FOLDER_NAME = "ISP Panel Backups"


class BackupError(Exception):
    pass


# ------------------------------------------------------------------ files
def ensure_dir():
    os.makedirs(DIR, mode=0o750, exist_ok=True)


def valid_name(name):
    return bool(NAME_RE.match(name or "")) and ".." not in name


def path_of(name):
    if not valid_name(name):
        raise BackupError("That is not a backup file name.")
    return os.path.join(DIR, name)


def kind_of(name):
    for k in ("pre-restore", "uploaded", "drive"):
        if name.startswith(k + "-"):
            return k
    return "auto" if name.startswith("auto-") else "manual"


def list_backups():
    ensure_dir()
    out = []
    for p in glob.glob(os.path.join(DIR, "*.sql.gz")) + glob.glob(os.path.join(DIR, "*.tar")):
        name = os.path.basename(p)
        if not valid_name(name):
            continue
        st = os.stat(p)
        out.append({"name": name, "size": st.st_size, "mtime": datetime.fromtimestamp(st.st_mtime), "kind": kind_of(name),
                    "full": name.endswith(".tar")})
    out.sort(key=lambda r: r["mtime"], reverse=True)
    return out


def disk_free():
    ensure_dir()
    return shutil.disk_usage(DIR).free


# ------------------------------------------------------------------ status + lock
def read_status():
    try:
        with open(STATUS) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def write_status(**kw):
    ensure_dir()
    data = read_status()
    data.update(kw)
    tmp = STATUS + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f)
    os.replace(tmp, STATUS)


def busy():
    """True while a backup or restore worker holds the lock."""
    ensure_dir()
    fd = os.open(LOCK, os.O_CREAT | os.O_RDWR, 0o640)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    except OSError:
        return True
    finally:
        os.close(fd)


class Lock:
    def __enter__(self):
        ensure_dir()
        self.fd = os.open(LOCK, os.O_CREAT | os.O_RDWR, 0o640)
        try:
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(self.fd)
            raise BackupError("Another backup or restore is already running.")
        return self

    def __exit__(self, *a):
        fcntl.flock(self.fd, fcntl.LOCK_UN)
        os.close(self.fd)


def start_worker(*args):
    """Start this file as a detached process so the web request returns at once."""
    ensure_dir()
    subprocess.Popen([sys.executable, os.path.abspath(__file__)] + [str(a) for a in args],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True, close_fds=True)


# ------------------------------------------------------------------ database tools
def _tool(*names):
    for n in names:
        p = shutil.which(n)
        if p:
            return p
    raise BackupError("%s is not installed (apt install mariadb-client)." % names[0])


class _Creds:
    """A temporary 0600 option file so the database password never appears on a command line."""

    def __enter__(self):
        ensure_dir()
        fd, self.path = tempfile.mkstemp(prefix=".my-", suffix=".cnf", dir=DIR)
        with os.fdopen(fd, "w") as f:
            f.write("[client]\nuser=%s\npassword=\"%s\"\nhost=%s\nport=%s\n" % (
                os.environ.get("DB_USER", "radius_panel"),
                os.environ.get("DB_PASS", "").replace("\\", "\\\\").replace('"', '\\"'),
                os.environ.get("DB_HOST", "127.0.0.1"), os.environ.get("DB_PORT", "3306")))
        os.chmod(self.path, 0o600)
        return self.path

    def __exit__(self, *a):
        try:
            os.remove(self.path)
        except OSError:
            pass


DBNAME = lambda: os.environ.get("DB_NAME", "radius")  # noqa: E731


def make_dump(label=""):
    """Dump the database into a new .sql.gz and return its name."""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    name = "%s-%s-%s.sql.gz" % (label or "manual", DBNAME(), stamp)
    final, part = os.path.join(DIR, name), os.path.join(DIR, name + ".part")
    tail = b""
    try:
        with _Creds() as cnf:
            cmd = [_tool("mariadb-dump", "mysqldump"), "--defaults-extra-file=" + cnf, "--single-transaction",
                   "--quick", "--routines", "--triggers", "--default-character-set=utf8mb4", DBNAME()]
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            with gzip.open(part, "wb", compresslevel=6) as out:
                while True:
                    chunk = proc.stdout.read(1024 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
                    tail = (tail + chunk)[-400:]
            err = proc.stderr.read().decode("utf-8", "replace").strip()
            if proc.wait() != 0:
                raise BackupError("The database dump failed: %s" % (err[-300:] or "unknown error"))
        if b"Dump completed" not in tail:
            raise BackupError("The dump ended early and was discarded.")
        os.chmod(part, 0o640)
        os.replace(part, final)
    finally:
        if os.path.exists(part):
            os.remove(part)
    write_checksum(final)
    return name


def check_dump(path, deep=False):
    """Raise BackupError unless the file (a path or an open binary file) looks like a complete dump. deep reads it all."""
    import zlib
    try:
        with gzip.open(path, "rb") if isinstance(path, str) else gzip.GzipFile(fileobj=path, mode="rb") as f:
            head = f.read(65536)
            if not re.search(rb"(MariaDB|MySQL) dump", head[:4096]):
                raise BackupError("This is not a database dump made by this panel.")
            if deep:
                tail = head[-400:]
                while True:
                    chunk = f.read(4 * 1024 * 1024)
                    if not chunk:
                        break
                    tail = (tail + chunk)[-400:]
                if b"Dump completed" not in tail:
                    raise BackupError("The file is incomplete (the dump has no end marker). Upload it again.")
    except (OSError, EOFError, gzip.BadGzipFile, zlib.error):
        raise BackupError("The file is not a valid .sql.gz archive or is damaged.")


# "DEFINER=`root`@`localhost`" on triggers / views / routines: the dump names who created them (root, when install.sh
# or update.sh loaded the schema). The panel's own database user may not create objects in someone else's name (that
# needs SUPER), so the restore would stop there. Dropped, the panel user owns them; they work the same.
DEFINER_RE = re.compile(rb"DEFINER\s*=\s*(`[^`]*`|'[^']*'|[^\s@]+)@(`[^`]*`|'[^']*'|[^\s*]+)\s*")


def load_dump(path):
    """Replace the database contents with the dump."""
    with _Creds() as cnf:
        cmd = [_tool("mariadb", "mysql"), "--defaults-extra-file=" + cnf, "--max-allowed-packet=512M",
               "--default-character-set=utf8mb4", DBNAME()]
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        try:
            with gzip.open(path, "rb") as f:
                for line in f:                  # line by line, so a DEFINER clause is never split between two reads
                    if b"DEFINER" in line and not line.startswith(b"INSERT "):     # never touch the data rows
                        line = DEFINER_RE.sub(b"", line)
                    proc.stdin.write(line)
            proc.stdin.close()
        except (BrokenPipeError, OSError):
            pass
        err = proc.stderr.read().decode("utf-8", "replace").strip()
        if proc.wait() != 0:
            raise BackupError(err[-300:] or "The database refused the file.")


# ------------------------------------------------------------------ S2: integrity, hold, numbering (audit E19-E21, E23, E12)
# These are interim protections inside the panel. The plan's full restore design (a root command that stops every service and
# locks the database account, encrypted archive, named operators: plan 16.2-16.5) is NOT built; see docs/REMEDIATION_MASTER_REPORT.md.
def checksum_path(path):
    return path + ".sha256"


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(4 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def write_checksum(path):
    """Write <file>.sha256 next to a finished backup (E23: a damaged or changed copy shows only when someone opens it)."""
    sidecar = checksum_path(path)
    with open(sidecar, "w") as f:
        f.write("%s  %s\n" % (_sha256_file(path), os.path.basename(path)))
    os.chmod(sidecar, 0o640)


def verify_checksum(path):
    """True when the file matches its .sha256, False when there is no checksum to compare with (older files, uploads,
    Drive downloads). Raises BackupError when it does not match."""
    sidecar = checksum_path(path)
    if not os.path.isfile(sidecar):
        return False
    try:
        want = open(sidecar).read().split()[0]
    except (OSError, IndexError):
        raise BackupError("The checksum file of this backup cannot be read, so the backup is not trusted.")
    if _sha256_file(path) != want:
        raise BackupError("This backup file has changed or is damaged since it was made (its checksum does not match).")
    return True


def remove_backup(name):
    """Delete a backup file and its checksum."""
    for p in (os.path.join(DIR, name), checksum_path(os.path.join(DIR, name))):
        try:
            os.remove(p)
        except OSError:
            pass


HOLD_STALE_SECONDS = 900      # a restore that wrote "running" but holds no lock for this long is treated as dead


def restore_hold():
    """True while a restore is running: the panel must book no money (E19). The worker holds the backup lock while it runs;
    a status that says 'running' with no lock counts only for HOLD_STALE_SECONDS, so a killed worker cannot close payments
    for ever. This is an interim layer, not the plan's full closing rule."""
    try:
        st = read_status()
        if st.get("state") != "running" or st.get("kind") != "restore":
            return False
        if busy():
            return True
        return time.time() - float(st.get("started") or 0) < HOLD_STALE_SECONDS
    except (OSError, ValueError, TypeError):
        return False


def drain_requests(conn, timeout=600):
    """After the hold is on: wait until no other transaction of this database is open, so a booking that began before the
    hold lands in the safety copy (plan H12). Returns when quiet; raises BackupError after `timeout` seconds (nothing changed)."""
    deadline, cur = time.time() + timeout, conn.cursor()
    while True:
        try:
            cur.execute("SELECT COUNT(*) AS c FROM information_schema.INNODB_TRX WHERE trx_mysql_thread_id <> CONNECTION_ID()")
            open_n = int(cur.fetchone()["c"])
        except Exception as _exc:                         # no PROCESS right: look at our own busy connections instead
            tracelog.swallowed("backuplib.drain_requests", _exc)
            cur.execute("SHOW FULL PROCESSLIST")
            me = conn.thread_id()
            open_n = sum(1 for r in cur.fetchall() if r.get("Id") != me and r.get("Command") not in ("Sleep", "Daemon", "Binlog Dump"))
        conn.rollback()
        if open_n == 0:
            return
        if time.time() > deadline:
            raise BackupError("Bookings are still running after %d seconds, so the restore did not start. Nothing was changed." % timeout)
        time.sleep(1)


def capture_counters(conn):
    """{table: next row number} for every table of this database, taken just before a restore loads an older dump."""
    cur = conn.cursor()
    cur.execute("SELECT table_name AS t, auto_increment AS a FROM information_schema.tables "
                "WHERE table_schema = DATABASE() AND table_type = 'BASE TABLE' AND auto_increment IS NOT NULL")
    out = {r["t"]: int(r["a"]) for r in cur.fetchall()}
    conn.rollback()
    return out


def apply_counters(conn, floors):
    """After the load: no table may hand out a number that was already used before the restore (E21). Receipt numbers,
    payment and ledger ids and customer ids all come from these counters. Returns how many tables were moved forward."""
    cur, moved = conn.cursor(), 0
    for table, floor in sorted(floors.items()):
        if not re.match(r"^[A-Za-z0-9_]+$", table):
            continue
        try:
            cur.execute("SELECT auto_increment AS a FROM information_schema.tables WHERE table_schema = DATABASE() AND table_name = %s", (table,))
            row = cur.fetchone()
            now = int(row["a"]) if row and row["a"] is not None else 0
            if row is not None and floor > now:
                cur.execute("ALTER TABLE `%s` AUTO_INCREMENT = %d" % (table, floor))
                moved += 1
        except Exception as _exc:                          # a table the restored data no longer has: nothing to move
            tracelog.swallowed("backuplib.apply_counters", _exc)
            conn.rollback()
    conn.commit()
    return moved


def table_times(conn):
    cur = conn.cursor()
    cur.execute("SELECT table_name AS t, create_time AS c FROM information_schema.tables WHERE table_schema = DATABASE() AND table_type = 'BASE TABLE'")
    out = {r["t"]: r["c"] for r in cur.fetchall()}
    conn.rollback()
    return out


# E25 part 3 / E12 / E26: what a restore takes away. Taken from the live database just before the load (the data is still all there),
# compared with the restored database afterwards. Nothing is re-created: it is a list for the office to check and enter again.
LOST_TABLES = (
    ("payments", "renewal payment", "CONCAT(username, ' ', amount, ' ', method, ' ', paid_at, ' by ', received_by)"),
    ("collections", "collection", "CONCAT(receipt_no, ' ', username, ' ', amount, ' ', method, ' trx ', IFNULL(trx_id, ''), ' ', created_at)"),
    ("collection_deposits", "collector hand-over", "CONCAT('collector ', collector_id, ' ', amount, ' ', status, ' ', created_at)"),
    ("topups", "bKash top-up", "CONCAT('user ', user_id, ' ', amount, ' ', status, ' trx ', IFNULL(trx_id, ''), ' ', created_at)"),
    ("portal_payments", "portal payment", "CONCAT('subscriber ', subscriber_id, ' ', amount, ' ', status, ' trx ', IFNULL(trx_id, ''), ' ', created_at)"),
    ("sms_payments", "bKash SMS payment", "CONCAT(trx_id, ' ', amount, ' ', status, ' ', username, ' ', IFNULL(paid_at, created_at))"),
    ("sub_ledger", "customer ledger line", "CONCAT('subscriber ', subscriber_id, ' ', amount, ' ', note, ' ', created_at)"),
    ("payment_voids", "VOID no longer in force (the payment counts again: void it again if the void was right)", "CONCAT(source_table, ' #', source_id, ' ', refund_due, ' ', reason, ' by ', voided_by, ' ', voided_at)"),
    ("user_ledger", "seller / staff ledger line", "CONCAT('user ', user_id, ' ', amount, ' ', method, ' ', note, ' ', created_at)"),
)
LOST_ROWS = 50000          # newest rows per table that are remembered (a restore loses the newest work, not the oldest)


def snapshot_money(conn):
    """{table: {id: one line}} of the newest money rows, before the restore. A table that cannot be read is left out (named in 'unread')."""
    snap, unread = {}, []
    cur = conn.cursor()
    for table, _label, expr in LOST_TABLES:
        try:
            cur.execute("SELECT id, %s AS line FROM `%s` ORDER BY id DESC LIMIT %d" % (expr, table, LOST_ROWS))
            snap[table] = {int(r["id"]): str(r["line"]) for r in cur.fetchall()}
        except Exception as _exc:
            tracelog.swallowed("backuplib.snapshot_money", _exc)
            unread.append(table)
        conn.rollback()
    snap["__unread__"] = unread
    return snap


def lost_after_restore(conn, snap, stamp=None):
    """Compare the snapshot with the restored database. Writes the list to DIR/lost-bookings-<time>.txt and returns a sentence for the
    restore result ('' when nothing is gone). Never raises: a failure here must not hide the restore result."""
    if not snap:
        return ""
    try:
        cur = conn.cursor()
        gone, counts, unread = [], {}, list(snap.get("__unread__", []))
        for table, label, _expr in LOST_TABLES:
            before = snap.get(table)
            if not before:
                continue
            lo = min(before)
            cur.execute("SELECT id FROM `%s` WHERE id >= %%s" % table, (lo,))
            now = {int(r["id"]) for r in cur.fetchall()}
            conn.rollback()
            missing = sorted(i for i in before if i not in now)
            if missing:
                counts[label] = len(missing)
                gone += ["%s | %s #%d | %s" % (table, label, i, before[i]) for i in missing]
        if not gone:
            return "No money row that existed before the restore is missing afterwards." + (
                " (Could not read: %s.)" % ", ".join(unread) if unread else "")
        stamp = stamp or time.strftime("%Y%m%d-%H%M%S")
        name = "lost-bookings-%s.txt" % stamp
        ensure_dir()
        with open(os.path.join(DIR, name), "w", encoding="utf-8") as f:
            f.write("Money rows that existed before the restore and are NOT in the restored database.\n"
                    "Nothing was re-created. Check each line against the money really received and enter what is real again.\n"
                    "The safety copy made before the restore still holds all of them.\n"
                    "Only the newest %d rows of each table are compared.\n\n" % LOST_ROWS)
            f.write("\n".join(gone) + "\n")
        os.chmod(os.path.join(DIR, name), 0o640)
        return ("%d money row(s) that existed before the restore are gone (%s). The list is the file %s in the backups folder; "
                "the safety copy still holds them. Check them against the money really received and enter again what is real.%s"
                % (len(gone), ", ".join("%d %s" % (n, l) for l, n in counts.items()), name,
                   " (Could not read: %s.)" % ", ".join(unread) if unread else ""))
    except Exception as _exc:
        tracelog.swallowed("backuplib.lost_after_restore", _exc)
        return "The list of money rows the restore took away could not be made; the safety copy still holds them."


# E12 (plan 11.3, history tables are only added to): these tables hold history that no booking depends on. A restore of an older backup would throw
# away every line written after it, so each is copied aside before the load and the missing lines are put back afterwards, with their old numbers.
# NOT in this list, on purpose: op_requests (every open form is refused after a restore because the session epoch changes, the keys are kept 30 days
# only, and a key whose booking was removed would answer "already saved" with a receipt that is gone); payment_voids and void_lines (a void put back
# next to a payment that the backup holds as not void would change the money: voids made after the backup are LISTED instead, see LOST_TABLES).
HISTORY_TABLES = ("audit_log", "reconcile_runs", "reconcile_findings", "restore_runs")


def keep_history(conn):
    """Copy every history table that exists aside before the load, checked by row count. Raises BackupError, with nothing changed, if a copy is
    not exact. Returns {table: name of the copy}."""
    stamp = time.strftime("%Y%m%d%H%M%S")
    cur = conn.cursor()
    out = {}
    try:
        for table in HISTORY_TABLES:
            cur.execute("SELECT 1 AS x FROM information_schema.tables WHERE table_schema = DATABASE() AND table_name = %s", (table,))
            exists = cur.fetchone()
            conn.rollback()
            if not exists:
                continue
            name = "hist_keep_%s_%s" % (table, stamp)
            out[table] = name
            cur.execute("CREATE TABLE `%s` LIKE `%s`" % (name, table))
            cur.execute("INSERT INTO `%s` SELECT * FROM `%s`" % (name, table))
            conn.commit()
            cur.execute("SELECT (SELECT COUNT(*) FROM `%s`) AS a, (SELECT COUNT(*) FROM `%s`) AS b" % (table, name))
            r = cur.fetchone()
            conn.rollback()
            if r["a"] != r["b"]:
                raise BackupError("%s could not be copied exactly (%s rows, %s copied)." % (table, r["a"], r["b"]))
    except Exception as e:
        drop_history_keep(conn, out)
        raise BackupError("The history tables could not be saved aside first: %s" % (e if isinstance(e, BackupError) else type(e).__name__))
    return out


def drop_history_keep(conn, copies):
    for name in (copies or {}).values():
        try:
            conn.cursor().execute("DROP TABLE IF EXISTS `%s`" % name)
            conn.commit()
        except Exception as _exc:
            tracelog.swallowed("backuplib.drop_history_keep", _exc)


def put_back_history(conn, copies):
    """After the load: put every history line that the restore removed back, with its old number. Lines that are already there are not touched.
    A copy is dropped only when every one of its rows is back. Returns (sentence for the restore result, {table: lines put back})."""
    notes, counts = [], {}
    for table, name in (copies or {}).items():
        try:
            cur = conn.cursor()
            cur.execute("SELECT k.column_name AS c FROM information_schema.columns k JOIN information_schema.columns a "
                        "ON a.column_name = k.column_name AND a.table_schema = k.table_schema AND a.table_name = %s "
                        "WHERE k.table_schema = DATABASE() AND k.table_name = %s ORDER BY k.ordinal_position", (table, name))
            cols = ", ".join("`%s`" % r["c"] for r in cur.fetchall())
            cur.execute("SELECT COLUMN_NAME AS c FROM information_schema.columns WHERE table_schema = DATABASE() AND table_name = %s "
                        "AND column_key = 'PRI' ORDER BY ordinal_position", (table,))
            pk = [r["c"] for r in cur.fetchall()]
            if not cols or not pk:
                raise BackupError("no shared columns")
            cur.execute("INSERT IGNORE INTO `%s` (%s) SELECT %s FROM `%s`" % (table, cols, cols, name))
            back = cur.rowcount
            conn.commit()
            on = " AND ".join("a.`%s` = k.`%s`" % (c, c) for c in pk)
            cur.execute("SELECT COUNT(*) AS n FROM `%s` k LEFT JOIN `%s` a ON %s WHERE a.`%s` IS NULL" % (name, table, on, pk[0]))
            missing = cur.fetchone()["n"]
            conn.rollback()
            if missing:
                notes.append("Putting %s back failed for %d line(s); the copy is kept as the table %s." % (table, missing, name))
                continue
            counts[table] = back
            drop_history_keep(conn, {table: name})
        except Exception as _exc:
            tracelog.swallowed("backuplib.put_back_history", _exc)
            conn.rollback()
            notes.append("Putting %s back failed; the copy is kept as the table %s." % (table, name))
    if counts.get("audit_log"):
        try:
            conn.cursor().execute("INSERT INTO audit_log (admin, action, target, detail) VALUES ('restore', 'restore_audit_back', '', %s)",
                                  ("%d audit line(s) written after the backup were put back by the restore" % counts["audit_log"],))
            conn.commit()
        except Exception as _exc:
            tracelog.swallowed("backuplib.put_back_history", _exc)
            conn.rollback()
        notes.insert(0, "%d audit log line(s) written after the backup were put back with their old numbers." % counts["audit_log"])
    others = {k: v for k, v in counts.items() if k != "audit_log" and v}
    if others:
        notes.append("History put back: %s." % ", ".join("%d %s line(s)" % (v, k) for k, v in others.items()))
    return " ".join(notes), counts


def record_restore_run(conn, backup, safety, lost_file, lost_rows, audit_back, state, started):
    """One permanent line per restore (plan 11.3 restore_runs): which backup, which safety copy and its SHA-256, what was lost, how it ended."""
    try:
        sha = ""
        try:
            sha = open(checksum_path(os.path.join(DIR, safety))).read().split()[0]
        except (OSError, IndexError):
            try:
                sha = _sha256_file(os.path.join(DIR, safety))      # no checksum file next to it: compute it now
            except OSError:
                pass
        cur = conn.cursor()
        cur.execute("INSERT INTO restore_runs (backup_name, safety_copy, safety_sha, lost_file, lost_rows, audit_back, state, started_at, finished_at) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, FROM_UNIXTIME(%s), NOW())",
                    (backup[:160], (safety or "")[:160], sha, (lost_file or "")[:160], int(lost_rows), int(audit_back), state, int(started)))
        conn.commit()
    except Exception as _exc:
        tracelog.swallowed("backuplib.record_restore_run", _exc)
        conn.rollback()


PRE_RESTORE_KEEP_DAYS = 5 * 365     # evidence copies are kept 5 years (practical default, docs/REMEDIATION_POLICY.md)


def prune_local(keep):
    """Keep the newest `keep` automatic / manual backups. Safety copies made before a restore are evidence: they stay
    PRE_RESTORE_KEEP_DAYS (5 years), not only the newest 3 (E20). Uploaded and Drive-downloaded files stay 30 days
    (the newest 3 always stay), so they cannot fill the disk."""
    rows = [r for r in list_backups() if r["kind"] in ("auto", "manual")]
    gone = rows[max(keep, 1):]
    gone += [r for r in list_backups() if r["kind"] == "pre-restore" and (datetime.now() - r["mtime"]).days > PRE_RESTORE_KEEP_DAYS]
    other = [r for r in list_backups() if r["kind"] in ("uploaded", "drive")]
    gone += [r for r in other[3:] if (datetime.now() - r["mtime"]).days > 30]
    for r in gone:
        remove_backup(r["name"])


def clean_leftovers():
    """Remove what a killed job can leave behind: the temporary database option file (it holds the password),
    half-written parts and unpacked folders older than an hour."""
    ensure_dir()
    now = time.time()
    for pat in (".my-*.cnf", "*.part", ".restore-*", ".unpack-*"):
        for p in glob.glob(os.path.join(DIR, pat)) + glob.glob(os.path.join(DATA_DIR, pat)):
            try:
                if now - os.path.getmtime(p) > 3600:
                    shutil.rmtree(p) if os.path.isdir(p) else os.remove(p)
            except OSError:
                pass


# ------------------------------------------------------------------ the full backup (.tar: database + files)
def _add_file(tar, path, arcname):
    """One plain file into the archive (no owner names, no links: only the bytes, its size, time and mode)."""
    st = os.stat(path)
    ti = tarfile.TarInfo(arcname)
    ti.size, ti.mtime, ti.mode = st.st_size, int(st.st_mtime), 0o640
    with open(path, "rb") as f:
        tar.addfile(ti, f)


def make_backup(label=""):
    """Dump the database, then pack it with the file folders (FILE_DIRS) into one .tar. Returns its name."""
    db_name = make_dump(label)
    db_path = os.path.join(DIR, db_name)
    name = db_name[:-len(".sql.gz")] + ".tar"
    final, part = os.path.join(DIR, name), os.path.join(DIR, name + ".part")
    counts = {}
    try:
        with tarfile.open(part, "w", format=tarfile.PAX_FORMAT) as tar:
            _add_file(tar, db_path, DB_MEMBER)
            for folder in FILE_DIRS:
                src = os.path.join(DATA_DIR, folder)
                d = tarfile.TarInfo("files/" + folder)
                d.type, d.mode, d.mtime = tarfile.DIRTYPE, 0o750, int(time.time())
                tar.addfile(d)                    # always there: a restore then knows to replace this folder
                n = 0
                for root, dirs, names in os.walk(src):
                    dirs[:] = [x for x in dirs if not x.startswith(".")]
                    for fn in names:
                        p = os.path.join(root, fn)
                        if fn.startswith(".") or os.path.islink(p) or not os.path.isfile(p):
                            continue
                        rel = os.path.relpath(p, src).replace(os.sep, "/")
                        _add_file(tar, p, "files/%s/%s" % (folder, rel))
                        n += 1
                counts[folder] = n
            info = json.dumps({"format": 1, "created": datetime.now().isoformat(timespec="seconds"), "database": DBNAME(),
                               "files": counts}).encode()
            m = tarfile.TarInfo("manifest.json")
            m.size, m.mtime, m.mode = len(info), int(time.time()), 0o640
            import io
            tar.addfile(m, io.BytesIO(info))
        os.chmod(part, 0o640)
        os.replace(part, final)
    finally:
        for p in (part, db_path, checksum_path(db_path)):
            if os.path.exists(p):
                os.remove(p)
    write_checksum(final)
    return name


def _members(tar):
    """The archive's members, refused unless every one is a plain file or folder inside the known layout."""
    out = []
    for m in tar.getmembers():
        n = m.name
        parts = n.split("/")
        if n.startswith("/") or "\\" in n or any(p in ("", ".", "..") for p in parts) or not (m.isfile() or m.isdir()):
            raise BackupError("The backup file holds something unexpected (%s) and was not used." % n[:80])
        if not (n in ("manifest.json", DB_MEMBER, "files") or (parts[0] == "files" and parts[1] in FILE_DIRS)):
            raise BackupError("The backup file holds something unexpected (%s) and was not used." % n[:80])
        out.append(m)
    return out


def check_backup(path, deep=False, as_name=None):
    """Raise BackupError unless `path` is a usable backup (.sql.gz, or a .tar with the database inside).
    as_name: the name the file will have (an upload is checked while it is still a .part file)."""
    if not (as_name or path).endswith(".tar"):
        return check_dump(path, deep)
    try:
        with tarfile.open(path, "r:") as tar:
            ms = {m.name: m for m in _members(tar)}
            if DB_MEMBER not in ms or not ms[DB_MEMBER].isfile():
                raise BackupError("This archive has no database in it, so it is not a panel backup.")
            check_dump(tar.extractfile(ms[DB_MEMBER]), deep)
    except (tarfile.TarError, OSError, EOFError):
        raise BackupError("The file is not a valid backup archive or is damaged.")


def backup_contents(path):
    """{'files': {folder: count}} from a .tar backup's manifest; {} for a database-only backup."""
    if not path.endswith(".tar"):
        return {}
    try:
        with tarfile.open(path, "r:") as tar:
            return json.loads(tar.extractfile("manifest.json").read().decode() or "{}")
    except (tarfile.TarError, OSError, KeyError, ValueError, AttributeError):
        return {}


def _db_file(path):
    """A path to the database dump of a backup: the file itself, or the dump unpacked from a .tar (temporary)."""
    if not path.endswith(".tar"):
        return path, False
    fd, tmp = tempfile.mkstemp(prefix=".restore-db-", suffix=".sql.gz", dir=DIR)
    with os.fdopen(fd, "wb") as out, tarfile.open(path, "r:") as tar:
        _members(tar)
        shutil.copyfileobj(tar.extractfile(DB_MEMBER), out, 1024 * 1024)
    return tmp, True


def restore_files(path):
    """Put the file folders of a .tar backup back: each folder in the archive replaces the one on disk. Returns
    {folder: count}. A database-only backup changes no files."""
    if not path.endswith(".tar"):
        return {}
    done = {}
    with tarfile.open(path, "r:") as tar:
        ms = _members(tar)
        for folder in FILE_DIRS:
            prefix = "files/%s" % folder
            if not any(m.name == prefix for m in ms):
                continue
            tmp = tempfile.mkdtemp(prefix=".unpack-%s-" % folder, dir=DATA_DIR)
            n = 0
            for m in ms:
                if not m.isfile() or not m.name.startswith(prefix + "/"):
                    continue
                dest = os.path.join(tmp, *m.name[len(prefix) + 1:].split("/"))
                if not os.path.abspath(dest).startswith(os.path.abspath(tmp) + os.sep):
                    raise BackupError("The backup file holds an unsafe path and was not used.")
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with tar.extractfile(m) as src, open(dest, "wb") as out:
                    shutil.copyfileobj(src, out, 1024 * 1024)
                n += 1
            live = os.path.join(DATA_DIR, folder)
            old = None
            if os.path.exists(live):
                old = os.path.join(DATA_DIR, ".restore-old-%s-%d" % (folder, int(time.time())))
                os.replace(live, old)
            os.replace(tmp, live)
            os.chmod(live, 0o750)
            if old:
                shutil.rmtree(old, ignore_errors=True)
            done[folder] = n
    return done


def _sql_dir():
    for d in (os.path.join(APP_DIR, "sql"), os.path.join(APP_DIR, "..", "sql")):
        if os.path.isfile(os.path.join(d, "panel_schema.sql")):
            return d
    return None


def apply_schema():
    """After a restore: bring the tables up to this version of the panel (panel_schema.sql, then the migrations not
    recorded yet), so an older backup does not miss tables or columns newer pages need. Returns a warning or ''."""
    d = _sql_dir()
    if not d:
        return "The schema files were not found next to the panel; run update.sh to bring the tables up to date."
    try:
        _run_sql_file(os.path.join(d, "panel_schema.sql"))
        import db
        conn = db.connect()
        try:
            with conn.cursor() as cur:
                cur.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version INT UNSIGNED NOT NULL PRIMARY KEY, "
                            "name VARCHAR(128) NOT NULL DEFAULT '', applied_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP) "
                            "ENGINE=InnoDB DEFAULT CHARSET=utf8mb4")
                cur.execute("SELECT version FROM schema_migrations")
                done = {int(r["version"]) for r in cur.fetchall()}
            conn.commit()
            for f in sorted(glob.glob(os.path.join(d, "migrations", "[0-9]*.sql"))):
                base = os.path.basename(f)
                ver = int(base.split("_", 1)[0])
                if ver in done:
                    continue
                _run_sql_file(f)
                with conn.cursor() as cur:
                    cur.execute("INSERT IGNORE INTO schema_migrations (version, name) VALUES (%s, %s)", (ver, base[:-4][:128]))
                conn.commit()
        finally:
            conn.close()
    except BackupError as e:
        return "The data was restored, but bringing the tables up to date failed (%s). Run update.sh." % e
    except Exception as e:                         # the database connection itself
        return "The data was restored, but bringing the tables up to date failed (%s). Run update.sh." % e
    return ""


def _run_sql_file(path):
    with _Creds() as cnf, open(path, "rb") as f:
        proc = subprocess.run([_tool("mariadb", "mysql"), "--defaults-extra-file=" + cnf, "--default-character-set=utf8mb4",
                               DBNAME()], stdin=f, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    if proc.returncode != 0:
        raise BackupError("%s: %s" % (os.path.basename(path), proc.stderr.decode("utf-8", "replace").strip()[-300:]))


def after_restore():
    """Sign everyone in again (the user ids in the restored data may belong to other people now), put right what an older
    backup brings back (E24, E25), and say whether saved secrets can be read with this server's key. Returns a warning or ''."""
    import db
    conn = db.connect()
    notes = []
    try:
        with conn.cursor() as cur:
            db.save_setting(cur, "session_epoch", "%d" % int(time.time() * 1000))
            cur.execute("SELECT skey, svalue FROM settings WHERE svalue LIKE 'enc:v1:%%'")
            bad = [r["skey"] for r in cur.fetchall() if db._try_decrypt(r["svalue"]) is None]
            # E24: messages and disconnects that were waiting when the backup was taken are old news: never send them now
            try:
                cur.execute("UPDATE outbox SET status = 'failed', error = 'Held back after a restore: it was waiting in the backup' "
                            "WHERE status = 'pending'")
                held = cur.rowcount
                cur.execute("DELETE FROM coa_queue")
                dropped = cur.rowcount
                if held or dropped:
                    notes.append("%d waiting message(s) were held back and %d queued disconnect(s) were dropped (they came with the backup)." % (held, dropped))
            except Exception as _exc:
                tracelog.swallowed("backuplib.after_restore", _exc)
                conn.rollback()
            # E12: a registry table that the backup did not have (an older backup) is KEPT by the restore, with the claims of bookings the restore
            # removed. Such a claim would refuse the same real payment when it is entered again. Only claims whose booking row is gone are
            # released, and every TrxID is named in the result: nothing is freed silently. (A backup that has the table brings it back as it was.)
            try:
                import core as _core
                freed, shown = 0, []
                for src, table in _core.CLAIM_TABLE.items():
                    cur.execute("SELECT c.trx_norm FROM trx_claims c LEFT JOIN `%s` t ON t.id = c.source_id WHERE c.source = %%s AND c.source_id > 0 "
                                "AND t.id IS NULL ORDER BY c.trx_norm" % table, (src,))
                    gone = [r["trx_norm"] for r in cur.fetchall()]
                    if gone:
                        cur.execute("DELETE FROM trx_claims WHERE source = %%s AND source_id > 0 AND trx_norm IN (%s)" % ", ".join(["%s"] * len(gone)), [src] + gone)
                        freed += len(gone)
                        shown += gone
                cur.execute("DELETE p FROM pos_claims p LEFT JOIN collections t ON t.id = p.source_id WHERE t.id IS NULL")
                pos_freed = cur.rowcount
                if freed or pos_freed:
                    notes.append("%d TrxID claim(s) and %d POS slip claim(s) belonged to bookings this restore removed and were released%s. "
                                 "If the money really came in, enter it again: it will be booked once."
                                 % (freed, pos_freed, (" (TrxID: " + ", ".join(shown[:8]) + (" and more" if len(shown) > 8 else "") + ")") if shown else ""))
            except Exception as _exc:
                tracelog.swallowed("backuplib.after_restore", _exc)
                conn.rollback()
            # E25: an unfinished bKash payment comes back as 'pending'. A payment that was booked after the backup is lost by the restore;
            # the panel's check asks bKash about each pending one and books it ONCE (a TrxID can be booked only once: S5), so the
            # lost booking is put back and nothing is credited twice, whoever books the same TrxID first.
            try:
                pend, shown = 0, []
                for table, kind in (("portal_payments", "renewal"), ("topups", "top-up")):
                    cur.execute("SELECT id, amount, payment_id FROM %s WHERE status = 'pending' AND payment_id <> '' ORDER BY id" % table)
                    for r in cur.fetchall():
                        pend += 1
                        if len(shown) < 8:
                            shown.append("%s #%s %.2f (payment ID %s)" % (kind, r["id"], float(r["amount"]), r["payment_id"]))
                if pend:
                    notes.append("%d unfinished bKash payment(s) came back as 'pending': %s%s. The panel will ask bKash about each one and book it "
                                 "only once (a bKash TrxID cannot be booked twice). A payment that was booked after the backup was lost by the "
                                 "restore; this puts it back. If you enter one by hand first, the check sees the TrxID is taken and does not "
                                 "book it again."
                                 % (pend, "; ".join(shown), " and more" if pend > len(shown) else ""))
            except Exception as _exc:
                tracelog.swallowed("backuplib.after_restore", _exc)
                conn.rollback()
        conn.commit()
    finally:
        conn.close()
    if bad:
        notes.insert(0, "%d saved secret setting(s) cannot be read with this server's key (the backup is from another server, or "
                        "PANEL_SETTINGS_KEY changed): %s. Copy that server's PANEL_SETTINGS_KEY into panel.env, or type them again."
                        % (len(bad), ", ".join(bad[:8])))
    return " ".join(notes)


# ------------------------------------------------------------------ Google Drive (OAuth for devices)
def _http(url, data=None, headers=None, method=None, timeout=60, raw=False):
    if isinstance(data, dict):
        data = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read()
            return (r, body) if raw else json.loads(body.decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            info = json.loads(e.read().decode())
        except (ValueError, OSError):
            info = {}
        err = info.get("error")
        msg = (err.get("message") if isinstance(err, dict) else err) or ""
        desc = info.get("error_description") or ""
        text = desc or msg
        if isinstance(err, str) and err and err not in text:   # keep Google's code (authorization_pending, access_denied...)
            text = "%s (%s)" % (text, err) if text else err
        raise BackupError("Google answered HTTP %s%s." % (e.code, (": " + text) if text else ""))
    except (urllib.error.URLError, OSError):
        raise BackupError("Could not reach Google. Check this server's internet connection.")


def drive_start(client_id):
    d = _http("https://oauth2.googleapis.com/device/code", {"client_id": client_id, "scope": SCOPE}, method="POST")
    if "device_code" not in d:
        raise BackupError("Google did not return a sign-in code.")
    return {"device_code": d["device_code"], "user_code": d["user_code"],
            "url": d.get("verification_url") or d.get("verification_uri") or "https://www.google.com/device",
            "expires": int(time.time()) + int(d.get("expires_in", 1800)), "interval": int(d.get("interval", 5))}


def drive_poll(client_id, secret, device_code):
    """Return the refresh token once the person has approved, None while still waiting."""
    try:
        d = _http("https://oauth2.googleapis.com/token",
                  {"client_id": client_id, "client_secret": secret, "device_code": device_code,
                   "grant_type": "urn:ietf:params:oauth:grant-type:device_code"}, method="POST")
    except BackupError as e:
        if "authorization_pending" in str(e) or "slow_down" in str(e) or "HTTP 428" in str(e):
            return None
        if "access_denied" in str(e):
            raise BackupError("Access was declined on the Google page.")
        if "expired" in str(e):
            raise BackupError("The code expired. Start again.")
        raise
    if not d.get("refresh_token"):
        raise BackupError("Google did not give a refresh token. Remove the app at myaccount.google.com/permissions and connect again.")
    return d["refresh_token"]


def _access_token(s):
    try:
        d = _http("https://oauth2.googleapis.com/token",
                  {"client_id": s["gdrive_client_id"], "client_secret": s["gdrive_client_secret"],
                   "refresh_token": s["gdrive_refresh_token"], "grant_type": "refresh_token"}, method="POST")
    except BackupError as e:
        if "invalid_grant" in str(e) or "Token has been expired" in str(e):
            raise BackupError("Google no longer accepts the saved sign-in. If the Google Cloud app is still in "
                              "Testing mode, move it to In production; then connect Google Drive again.")
        raise
    return d["access_token"]


def _auth(tok, extra=None):
    h = {"Authorization": "Bearer " + tok}
    h.update(extra or {})
    return h


def drive_folder(s, tok, cur=None):
    """The folder id (created on first use). Saved in settings."""
    fid = s.get("gdrive_folder_id")
    if fid:
        try:
            info = _http("https://www.googleapis.com/drive/v3/files/%s?fields=id,trashed" % urllib.parse.quote(fid),
                         headers=_auth(tok))
            if not info.get("trashed"):
                return fid
        except BackupError:
            pass
    q = "name = '%s' and mimeType = 'application/vnd.google-apps.folder' and trashed = false" % FOLDER_NAME
    found = _http("https://www.googleapis.com/drive/v3/files?" + urllib.parse.urlencode({"q": q, "fields": "files(id)"}),
                  headers=_auth(tok)).get("files", [])
    if found:
        fid = found[0]["id"]
    else:
        fid = _http("https://www.googleapis.com/drive/v3/files?fields=id",
                    json.dumps({"name": FOLDER_NAME, "mimeType": "application/vnd.google-apps.folder"}).encode(),
                    _auth(tok, {"Content-Type": "application/json"}), method="POST")["id"]
    if cur is not None:
        import db
        db.save_setting(cur, "gdrive_folder_id", fid)
    s["gdrive_folder_id"] = fid
    return fid


def drive_upload(path, s, cur=None):
    tok = _access_token(s)
    fid = drive_folder(s, tok, cur)
    size = os.path.getsize(path)
    meta = json.dumps({"name": os.path.basename(path), "parents": [fid]}).encode()
    r, _ = _http("https://www.googleapis.com/upload/drive/v3/files?uploadType=resumable&fields=id",
                 meta, _auth(tok, {"Content-Type": "application/json; charset=UTF-8",
                                   "X-Upload-Content-Type": "application/gzip", "X-Upload-Content-Length": str(size)}),
                 method="POST", raw=True)
    session = r.headers.get("Location")
    if not session:
        raise BackupError("Google did not start the upload.")
    with open(path, "rb") as f:
        req = urllib.request.Request(session, data=f, method="PUT",
                                     headers={"Content-Length": str(size), "Content-Type": "application/gzip"})
        try:
            with urllib.request.urlopen(req, timeout=300) as resp:
                resp.read()
        except urllib.error.HTTPError as e:
            raise BackupError("Google refused the upload (HTTP %s)." % e.code)
        except (urllib.error.URLError, OSError):
            raise BackupError("The upload to Google Drive was interrupted.")
    return tok, fid


def drive_files(s, tok=None):
    tok = tok or _access_token(s)
    fid = drive_folder(s, tok)
    out, page = [], ""
    while True:
        qs = {"q": "'%s' in parents and trashed = false" % fid, "pageSize": 200,
              "fields": "nextPageToken,files(id,name,size,createdTime)", "orderBy": "createdTime desc"}
        if page:
            qs["pageToken"] = page
        d = _http("https://www.googleapis.com/drive/v3/files?" + urllib.parse.urlencode(qs), headers=_auth(tok))
        out += d.get("files", [])
        page = d.get("nextPageToken")
        if not page or len(out) > 1000:
            return out


def drive_prune(s, keep):
    files = [f for f in drive_files(s) if valid_name(f.get("name", ""))]
    tok = _access_token(s)
    for f in files[max(keep, 1):]:
        try:
            _http("https://www.googleapis.com/drive/v3/files/%s" % urllib.parse.quote(f["id"]), headers=_auth(tok),
                  method="DELETE")
        except BackupError:
            pass


def drive_fetch(s, file_id):
    tok = _access_token(s)
    info = _http("https://www.googleapis.com/drive/v3/files/%s?fields=name" % urllib.parse.quote(file_id), headers=_auth(tok))
    name = info.get("name", "")
    if not valid_name(name):
        raise BackupError("That Drive file is not a panel backup.")
    dest = os.path.join(DIR, name if not os.path.exists(os.path.join(DIR, name)) else "drive-" + name)
    req = urllib.request.Request("https://www.googleapis.com/drive/v3/files/%s?alt=media" % urllib.parse.quote(file_id),
                                 headers=_auth(tok))
    try:
        with urllib.request.urlopen(req, timeout=300) as r, open(dest + ".part", "wb") as out:
            shutil.copyfileobj(r, out, 1024 * 1024)
    except (urllib.error.URLError, OSError):
        if os.path.exists(dest + ".part"):
            os.remove(dest + ".part")
        raise BackupError("The download from Google Drive failed.")
    os.replace(dest + ".part", dest)
    try:
        check_backup(dest, deep=True)
    except BackupError:
        os.remove(dest)
        raise
    return os.path.basename(dest)


# ------------------------------------------------------------------ jobs
def _settings():
    import db
    conn = db.connect()
    cur = conn.cursor()
    return conn, cur, db.load_settings(cur)


def _note(cur, conn, msg, ok):
    import db
    db.save_setting(cur, "backup_last_msg", msg)
    db.save_setting(cur, "backup_last_ok", "1" if ok else "0")
    db.save_setting(cur, "backup_last_time", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    conn.commit()


def job_backup(label="manual"):
    with Lock():
        write_status(state="running", kind="backup", started=int(time.time()), msg="Dumping the database and packing the files…")
        clean_leftovers()
        conn = cur = None
        try:
            name = make_backup("auto" if label == "auto" else "")
            conn, cur, s = _settings()
            prune_local(int(s.get("backup_keep") or 7))
            msg = "Backup %s saved." % name
            if s.get("gdrive_on") == "1" and s.get("gdrive_refresh_token"):
                write_status(msg="Copying to Google Drive…")
                try:
                    drive_upload(os.path.join(DIR, name), s, cur)
                    drive_prune(s, int(s.get("gdrive_keep") or 14))
                    msg += " Copied to Google Drive."
                except BackupError as e:
                    msg += " The Google Drive copy failed: %s" % e
                    write_status(state="error", msg=msg, finished=int(time.time()))
                    _note(cur, conn, msg, False)
                    return
            write_status(state="ok", msg=msg, finished=int(time.time()), file=name)
            _note(cur, conn, msg, True)
        except BackupError as e:
            write_status(state="error", msg=str(e), finished=int(time.time()))
            if conn:
                _note(cur, conn, str(e), False)
        finally:
            if conn:
                conn.close()


def job_restore(name):
    with Lock():
        path = path_of(name)
        # from here the panel books no money (restore_hold(): status 'running' + this lock)
        write_status(state="running", kind="restore", started=int(time.time()), msg="Checking the file…", file=name)
        clean_leftovers()
        safety, temps = None, []
        try:
            check_backup(path, deep=True)
            try:
                checked = verify_checksum(path)
            except BackupError as e:
                raise BackupError("Restore not started: %s Nothing was changed." % e)
            write_status(msg="Waiting for bookings that are still running…")
            import db
            gate = db.connect()
            try:
                drain_requests(gate)
                floors = capture_counters(gate)
                before = table_times(gate)
                money = snapshot_money(gate)
            finally:
                gate.close()
            write_status(msg="Saving the current data and files first…")
            safety = make_backup("pre-restore")
            started_at = time.time()
            gate = db.connect()
            try:
                hist_copy = keep_history(gate)
            finally:
                gate.close()
            write_status(msg="Restoring %s… the panel may show errors for a short while." % name)
            db_path, tmp = _db_file(path)
            if tmp:
                temps.append(db_path)
            try:
                load_dump(db_path)
            except BackupError as e:
                write_status(msg="The restore failed (%s). Putting the previous data back…" % e)
                try:
                    back, tmp2 = _db_file(os.path.join(DIR, safety))
                    if tmp2:
                        temps.append(back)
                    load_dump(back)
                    drop = db.connect()
                    try:
                        drop_history_keep(drop, hist_copy)
                    finally:
                        drop.close()
                    raise BackupError("The restore failed and the previous data was put back. Reason: %s" % e)
                except BackupError as inner:
                    if "previous data was put back" in str(inner):
                        raise
                    raise BackupError("The restore failed and putting the old data back also failed. The old data is in "
                                      "%s. Reason: %s" % (safety, e))
            notes = []
            if not checked:
                notes.append("This backup has no checksum, so it could not be checked against changes.")
            try:
                files = restore_files(path)
                if files:
                    notes.append("Files put back: %s." % ", ".join("%s %d" % (k.replace("_", " "), v) for k, v in files.items()))
            except (BackupError, OSError, tarfile.TarError) as e:
                notes.append("The database was restored but the files were not (%s); they are in %s." % (e, safety))
            write_status(msg="Bringing the tables up to date…")
            notes += [w for w in (apply_schema(), after_restore()) if w]
            after = db.connect()
            try:
                moved = apply_counters(after, floors)
                times = table_times(after)
                lost = lost_after_restore(after, money)
                audit_note, back_counts = put_back_history(after, hist_copy)
            finally:
                after.close()
            if lost:
                notes.append(lost)
            if audit_note:
                notes.append(audit_note)
            if moved:
                notes.append("Row numbers (receipts, payments, ledgers, customers) continue after the highest number used before the restore, so no number is used twice.")
            kept = sorted(t for t, c in before.items() if c is not None and times.get(t) == c)
            if kept:
                notes.append("Tables newer than this backup were kept as they are: %s." % ", ".join(kept[:20]))
            bad = any("failed" in n or "cannot be read" in n or "were not" in n for n in notes)
            rec = db.connect()
            try:
                mf = re.search(r"lost-bookings-[0-9-]+\.txt", lost or "")
                mn = re.match(r"(\d+) money row", lost or "")
                record_restore_run(rec, name, safety, mf.group(0) if mf else "", int(mn.group(1)) if mn else 0,
                                   back_counts.get("audit_log", 0), "error" if bad else "ok", started_at)
            finally:
                rec.close()
            write_status(state="error" if bad else "ok",
                         msg="Restored from %s. %s Everyone signs in again. The data before the restore is kept as %s."
                             % (name, " ".join(notes), safety), finished=int(time.time()))
        except BackupError as e:
            write_status(state="error", msg=str(e), finished=int(time.time()))
        finally:
            for p in temps:
                try:
                    os.remove(p)
                except OSError:
                    pass


def job_fetch(file_id):
    with Lock():
        write_status(state="running", kind="fetch", started=int(time.time()), msg="Downloading from Google Drive…")
        conn = None
        try:
            conn, cur, s = _settings()
            name = drive_fetch(s, file_id)
            write_status(state="ok", msg="Downloaded %s from Google Drive. You can restore it now." % name,
                         finished=int(time.time()), file=name)
        except BackupError as e:
            write_status(state="error", msg=str(e), finished=int(time.time()))
        finally:
            if conn:
                conn.close()


RETRY_MIN = 30          # a failed daily backup is tried again after this many minutes...
RETRY_MAX = 3           # ...up to this many tries a day


def job_scheduled():
    """The daily backup, from the timer every 10 minutes. A failed one is tried again (30 minutes apart, 3 a day)."""
    import core
    import db
    conn, cur, s = _settings()
    try:
        core.apply_timezone(s.get("timezone"))
        now = datetime.now()
        today = now.strftime("%Y-%m-%d")
        if s.get("backup_on") != "1" or now.hour < int(s.get("backup_hour") or 4) or s.get("backup_last_day") == today:
            return
        day, _sep, tries = (s.get("backup_tries") or "").partition(":")
        tries = int(tries) if day == today and tries.isdigit() else 0
        if tries >= RETRY_MAX or (tries and time.time() - float(s.get("backup_try_at") or 0) < RETRY_MIN * 60):
            return
        if busy():
            return
        db.save_setting(cur, "backup_tries", "%s:%d" % (today, tries + 1))
        db.save_setting(cur, "backup_try_at", "%d" % int(time.time()))
        conn.commit()
    finally:
        conn.close()
    job_backup("auto")
    conn, cur, s = _settings()
    try:
        if s.get("backup_last_ok") == "1":           # done for today only when it worked
            db.save_setting(cur, "backup_last_day", today)
            conn.commit()
    finally:
        conn.close()


if __name__ == "__main__":
    try:
        cmd = sys.argv[1] if len(sys.argv) > 1 else ""
        if cmd == "backup":
            job_backup("manual")
        elif cmd == "scheduled":
            job_scheduled()
        elif cmd == "restore" and len(sys.argv) > 2:
            job_restore(sys.argv[2])
        elif cmd == "fetch" and len(sys.argv) > 2:
            job_fetch(sys.argv[2])
        else:
            print("usage: backuplib.py backup | scheduled | restore NAME | fetch DRIVE_FILE_ID")
            sys.exit(2)
    except BackupError as exc:
        print("backup: %s" % exc, file=sys.stderr)
        sys.exit(1)
