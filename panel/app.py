"""ISP RADIUS Panel - web admin for FreeRADIUS + MariaDB (PPPoE subscribers)."""
import tracelog
import csv
import io
import json
import ipaddress
import os
import sys
import re
import secrets
import shutil
import subprocess
from collections import deque
from datetime import date, datetime, timedelta, timezone
from functools import wraps

from flask import (Flask, Response, abort, flash, g, jsonify, redirect,
                   render_template, request, session, url_for)
from markupsafe import Markup
from flask.sessions import SecureCookieSessionInterface
from itsdangerous import BadSignature
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

import core
import dash
import db
import nav
import permcatalog
import radius
import totp
from core import (BASE_FROM, EMAIL_RE, NAS_NAME_RE, PASSWORD_RE, PER_PAGE_CHOICES, PHONE_RE, PLAN_RE,  # noqa: F401
                  POOL_RE, RATE_RE, USERNAME_RE, admin_required, audit, cfg, commit, get_db, insert, n,
                  pager, parse_date, q, safe_next, service_state, sub_filters, x)

# which permission module each of the original pages belongs to (new pages declare their own)
core.ENDPOINT_MODULE.update({
    "subscribers": "subscribers", "subscriber_new": "subscribers", "subscriber_edit": "subscribers",
    "subscriber_view": "subscribers", "subscriber_toggle": "subscribers", "subscriber_kick": "subscribers",
    "subscriber_delete": "subscribers", "subscribers_bulk": "subscribers", "subscribers_export": "subscribers",
    "import_sample": "subscribers", "import_csv": "subscribers",
    "subscriber_renew": ("subscribers", "accounting"), "receipt": ("subscribers", "accounting"),
    "online": "online", "online_disconnect": "online", "api_traffic": "online",
    "plans": "plans", "plan_save": "plans", "plan_delete": "plans",
    "nas_list": "network", "nas_save": "network", "nas_delete": "network", "tools": "network",
    "tools_reload": "network", "logs": "logs",
})
core.ENDPOINT_NEED["tools"] = "view"   # testing a login changes nothing

from flask import Request as _FlaskRequest


class PanelRequest(_FlaskRequest):
    """N-10: the body limit is per page. Only the backup upload may be large (4 GB); every other page stops reading at 20 MB, also when
    the request has no Content-Length (chunked), which the check in gate() cannot see."""
    @property
    def max_content_length(self):
        return 4 * 1024 ** 3 if self.endpoint == "backup_upload" else 20 * 1024 * 1024

    @max_content_length.setter
    def max_content_length(self, value):          # newer Flask may assign it; the rule above stays
        pass


app = Flask(__name__)
app.request_class = PanelRequest
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)
app.secret_key = os.environ.get("PANEL_SECRET_KEY") or ""
if not app.secret_key:
    if "gunicorn" in os.path.basename(sys.argv[0] if sys.argv else ""):
        # Four workers with four different random keys would sign cookies differently and sign people out at random (audit N-09)
        raise RuntimeError("PANEL_SECRET_KEY is not set in /etc/isp-panel/panel.env: refusing to start the panel without it.")
    app.secret_key = secrets.token_hex(32)       # tests, the demo server, tools: one process, a fresh key is fine
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("PANEL_COOKIE_SECURE", "0") == "1",
    PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
    MAX_CONTENT_LENGTH=4 * 1024 ** 3,   # the default; PanelRequest holds every page but the backup upload to 20 MB, also without a Content-Length
)

CUSTOMER_SESSION = timedelta(days=400)     # browsers keep a cookie 400 days at most; every visit starts it again
STAFF_KEYS = ("uid", "pending_uid", "pending_since", "pending_next")


class PanelSessions(SecureCookieSessionInterface):
    """Staff (admins, resellers, ...) are signed out after 12 hours without a page. A customer signed in to the portal
    stays signed in, like a phone app, until they press Sign out (or their password changes, see mod_portal._need):
    their cookie lives 400 days and every visit renews it. A browser holding both keeps the staff limit for the staff
    part only."""

    @staticmethod
    def customer_only(data):
        return bool(data.get("cid")) and not any(data.get(k) for k in STAFF_KEYS)

    def open_session(self, app, request):
        s = self.get_signing_serializer(app)
        if s is None:
            return None
        val = request.cookies.get(self.get_cookie_name(app))
        if not val:
            return self.session_class()
        try:
            data, stamp = s.loads(val, max_age=int(CUSTOMER_SESSION.total_seconds()), return_timestamp=True)
        except BadSignature:
            return self.session_class()
        if not self.customer_only(data):
            age = datetime.now(stamp.tzinfo) - stamp
            if age > app.permanent_session_lifetime:
                if not data.get("cid"):
                    return self.session_class()
                data = {k: v for k, v in data.items() if k in ("cid", "cpw", "csrf", "_permanent")}
        return self.session_class(data)

    def get_expiration_time(self, app, session):
        if session.permanent and self.customer_only(session):
            return datetime.now(timezone.utc) + CUSTOMER_SESSION
        return super().get_expiration_time(app, session)


app.session_interface = PanelSessions()



# ====================================================================
#  database helpers
# ====================================================================


















# ====================================================================
#  health check (update.sh and the GitHub deploy check this after every update)
# ====================================================================
_REVISION = None


@app.route("/healthz")
def healthz():
    """200 + {"ok": true, "revision": ...} when this worker runs and the database answers; 503 otherwise.
    Shows nothing private: no versions of other software, no counts, no errors."""
    global _REVISION
    if _REVISION is None:
        try:
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "REVISION")) as f:
                _REVISION = f.read().strip()[:40]
        except OSError:
            _REVISION = "unknown"
    try:
        q("SELECT 1")
        ok = True
    except Exception:
        ok = False
    resp = jsonify({"ok": ok, "revision": _REVISION})
    resp.status_code = 200 if ok else 503
    resp.headers["Cache-Control"] = "no-store"
    return resp

# ====================================================================
#  template helpers
# ====================================================================
@app.template_filter("subid")
def subid_filter(sid):
    """{{ sub.id|subid }} -> RN01 (Settings > Subscriber > Subscriber ID Prefix)."""
    return core.sub_code(sid)


@app.template_filter("bytes")
def f_bytes(value):
    value = float(value or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return ("%d %s" % (value, unit)) if unit == "B" else ("%.1f %s" % (value, unit))
        value /= 1024.0


@app.template_filter("clock")
def f_clock(value):
    """'15:30' -> '3:30 PM'."""
    try:
        h, m = (int(v) for v in str(value).split(":")[:2])
    except (TypeError, ValueError):
        return value or ""
    return "%d:%02d %s" % (h % 12 or 12, m, "AM" if h < 12 else "PM")


@app.template_filter("bps")
def f_bps(value):
    """Bits per second in network units (1000-based): 940 Kbps, 18.4 Mbps, 1.84 Gbps."""
    value = float(value or 0)
    for unit in ("bps", "Kbps", "Mbps", "Gbps"):
        if value < 1000 or unit == "Gbps":
            return ("%d %s" % (value, unit)) if unit == "bps" else ("%.2f %s" % (value, unit) if value < 100 else "%.0f %s" % (value, unit))
        value /= 1000.0


@app.template_filter("dur")
def f_dur(seconds):
    s = int(seconds or 0)
    d, s = divmod(s, 86400)
    h, s = divmod(s, 3600)
    m, s = divmod(s, 60)
    if d:
        return "%dd %dh" % (d, h)
    if h:
        return "%dh %dm" % (h, m)
    if m:
        return "%dm" % m
    return "%ds" % s


@app.template_filter("dt")
def f_dt(value, fmt="%d %b %Y, %H:%M"):
    return value.strftime(fmt) if value else "—"


@app.template_filter("d")
def f_d(value):
    return value.strftime("%d %b %Y") if value else "—"


@app.template_filter("money")
def f_money(value):
    # One rendering everywhere: always two decimals, thousands separated.
    # Whole amounts used to lose ".00" (1,200 next to 1,200.50 in one column).
    value = float(value or 0)
    return "{:,.2f}".format(value)


@app.template_filter("ago")
def f_ago(value):
    if not value:
        return "never"
    secs = int((datetime.now() - value).total_seconds())
    if secs < 60:
        return "just now"
    return f_dur(secs) + " ago"


def asset_url(name):
    """Static file URL with its modification time, so browsers (and nginx's 7 day cache) fetch new versions."""
    try:
        v = int(os.path.getmtime(os.path.join(app.static_folder, name)))
    except OSError:
        v = 0
    return url_for("static", filename=name, v=v)


def _sees_live():
    """ISP-wide live numbers (/api/live, the topbar pill): admin, or staff with Online sessions access. Never sellers."""
    me = getattr(g, "me", None)
    if not me:
        return False
    # a reseller's own technician / collector is limited to that reseller's customers too (my_downline)
    return me["role"] == "admin" or (core.my_downline() is None and core.can("online"))


def _portal_unread():
    """Unread in-app notifications of the signed-in customer (portal pages only)."""
    if not session.get("cid") or not (request.endpoint or "").startswith("portal"):
        return 0
    try:
        return q("SELECT COUNT(*) AS c FROM sub_notifications WHERE subscriber_id = %s AND read_at IS NULL",
                 (session["cid"],), one=True)["c"]
    except Exception as _exc:
        tracelog.swallowed("app._portal_unread", _exc)
        return 0


def _pwa_name():
    try:
        return cfg().get("isp_name") or "ISP Panel"
    except Exception as _exc:            # no database yet (first start): the page still renders
        tracelog.swallowed("app._pwa_name", _exc)
        return "ISP Panel"


def _pwa_icon_key():
    try:
        import mod_pwa
        return mod_pwa.icon_key()
    except Exception as _exc:
        tracelog.swallowed("app._pwa_icon_key", _exc)
        return "mark"


@app.context_processor
def inject():
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)
    nav_nodes = nav.build() if getattr(g, "me", None) else []
    live_online = None
    if _sees_live():          # the topbar "online" pill: ISP-wide count, so admin and staff with Online access only
        live_online = q("SELECT COUNT(DISTINCT username) AS c FROM radacct WHERE acctstoptime IS NULL", one=True)["c"]
    return {
        "full_width": nav.full_width() if getattr(g, "me", None) else False,
        "me": getattr(g, "me", None),
        "switched_from": session.get("real_uid"),
        "secrets_warning": db.secrets_unprotected() if getattr(g, "me", None) and g.me["role"] == "admin" else "",
        "isp_name": cfg()["isp_name"] if "uid" in session else "ISP Panel",
        "brand": mod_settings.brand_urls(),
        "theme": mod_settings.theme_view(),
        "gateways": mod_settings.GATEWAYS,
        "ptype_of": mod_people._ptype,
        "app_cfg": cfg() if "uid" in session else {},
        "show_credit": cfg()["show_credit"] == "1" if "uid" in session else False,
        "copyright_text": cfg()["copyright_text"] if "uid" in session else "",
        "currency": cfg()["currency"] if "uid" in session else "",
        "csrf_input": lambda: Markup('<input type="hidden" name="_csrf" value="%s">' % session["csrf"]) + core.op_key_input(),
        "csrf_value": session["csrf"],
        "endpoint": request.endpoint or "",
        "today": date.today(),
        "asset": asset_url,
        "pwa_name": _pwa_name(),
        "portal_unread": _portal_unread(),
        "portal_support_on": "cid" in session and cfg().get("ticket_portal_on") == "1" and "tickets" not in core.modules_off(),
        "switched_off": core.modules_off() if ("uid" in session or "cid" in session) else set(),
        "pwa_icon_key": _pwa_icon_key(),
        "can": core.can,
        "can_fn": core.can_fn,
        "export_choices": export_choices,
        "bw": core.bw_text,
        "nav": nav_nodes,
        "bottom_nav": nav.bottom_nav(nav_nodes) if nav_nodes else [],
        "live_online": live_online,
    }




# ====================================================================
#  security: CSRF + login gate
# ====================================================================
# While a restore runs the database is being replaced: anything saved now is lost or lands half way (audit E19). Every request that
# writes is refused, and the three pages that book a bKash payment on a GET too. Sign-in and the backup pages stay open.
_HOLD_OPEN = ("login", "login_2fa", "logout", "healthz", "settings_backup", "backup_", "drive_")
_HOLD_GET_MONEY = ("portal_bkash", "portal_receipt", "bkash_callback")


def _restore_blocks_request():
    ep = request.endpoint or ""
    writes = request.method not in ("GET", "HEAD", "OPTIONS")
    if not ((writes and not ep.startswith(_HOLD_OPEN)) or ep in _HOLD_GET_MONEY):
        return False
    import backuplib
    return backuplib.restore_hold()


@app.before_request
def gate():
    if request.endpoint == "static":
        return None
    if core.switch_closes(request.endpoint):      # Settings > Software Modules: Job alerts / App Notification off
        abort(404)
    if (request.content_length or 0) > 20 * 1024 * 1024 and request.endpoint != "backup_upload":
        abort(413)
    if _restore_blocks_request():
        abort(503)
    if request.method == "POST" and request.endpoint != "sms_in":     # the bKash SMS phone signs with its own token
        sent = request.form.get("_csrf") or request.headers.get("X-CSRF-Token", "")
        if not session.get("csrf") or not secrets.compare_digest(sent, session["csrf"]):
            abort(400, "Your session expired. Reload the page and try again.")
    if request.endpoint in ("login", "login_2fa", "branding", "healthz", "expired_notice", "sms_in", "pwa_manifest", "pwa_sw", "pwa_icon", "pwa_offline") \
            or (request.endpoint or "").startswith("portal") or (request.endpoint is None and request.path.startswith("/portal")):
        return None          # the customer portal has its own sign-in (mod_portal.py)
    uid = session.get("uid")
    if not uid:
        nxt = request.full_path.rstrip("?") if request.method == "GET" else None
        return redirect(url_for("login", next=nxt))
    me = q("SELECT id, username, full_name, role, is_active, balance, photo, parent_id, session_ver FROM panel_admins WHERE id = %s",
           (uid,), one=True)
    if not me or not me["is_active"] or core.user_blocked(me["id"]):
        session.clear()
        return redirect(url_for("login"))
    # the account's password was changed on another device after this one signed in: sign this one out
    # N-08: a session switched into another account carries the version of the REAL person's password (set at their sign-in)
    real_ver = me.get("session_ver")
    if session.get("real_uid"):
        real = q("SELECT session_ver, is_active FROM panel_admins WHERE id = %s", (session["real_uid"],), one=True)
        real_ver = real["session_ver"] if real and real["is_active"] else -1
    if int(session.get("sv", 0)) != int(real_ver or 0):
        session.clear()
        flash("Your password was changed, so you were signed out. Sign in with the new password.", "warn")
        return redirect(url_for("login"))
    if session.get("ep", "") != (cfg().get("session_epoch") or ""):
        session.clear()                   # after Backup > Restore: the restored user ids may be other people now
        return redirect(url_for("login"))
    g.me = me
    core.apply_timezone(cfg().get("timezone"))
    core.upgrade_role_funcs()
    g.perms = core.load_perms(me["role"])
    g.funcs = core.load_funcs(me["role"], g.perms)
    sid = (request.view_args or {}).get("sid")
    if sid is not None and core.my_downline() is not None:
        own = q("SELECT created_by FROM subscribers WHERE id = %s", (sid,), one=True)
        if own and own["created_by"] not in core.my_downline():
            abort(403)
    mods = core.ENDPOINT_MODULE.get(request.endpoint)
    if mods:
        need = core.ENDPOINT_NEED.get(request.endpoint) or ("view" if request.method in ("GET", "HEAD") else "edit")
        if not core.can(mods, need):
            abort(403)
        # sellers never open the package pages (list, add / edit, policy, allocation, fees, package report), whatever
        # their role permissions say: they see only their allocated packages, under My Packages
        if me["role"] in core.SELLER_ROLES and "plans" in ((mods,) if isinstance(mods, str) else mods):
            abort(403)
    fn = permcatalog.ENDPOINT_FN.get(request.endpoint)
    if fn and me["role"] != "admin" and not any(core.can_fn(k) for k in ((fn,) if isinstance(fn, str) else fn)):
        abort(403)
    return None




@app.errorhandler(400)
@app.errorhandler(403)
@app.errorhandler(404)
@app.errorhandler(413)
def http_error(err):
    messages = {
        400: ("Request not accepted", err.description),
        403: ("Not allowed", "Your account does not have permission for this page."),
        404: ("Page not found", "That page does not exist or was removed."),
        413: ("File too large", "The upload is larger than 20 MB."),
    }
    title, text = messages.get(err.code, ("Error", str(err)))
    return render_template("error.html", code=err.code, title=title, text=text), err.code


@app.errorhandler(503)
def restoring(err):
    return render_template("error.html", code=503, title="Restore in progress",
                           text="The panel is being restored from a backup, so nothing can be saved right now. "
                                "Try again in a few minutes."), 503


@app.errorhandler(500)
def server_error(err):
    return render_template("error.html", code=500, title="Something went wrong",
                           text="The server could not finish this request. Check the panel log: "
                                "journalctl -u isp-panel"), 500


# ====================================================================
#  login / logout / account
# ====================================================================
LOGIN_PER_ACCOUNT = 20                   # failed sign-ins for one username in 10 minutes, from any addresses


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method != "POST":
        return _login()
    # N-08: the failure count is read, judged and written under one lock per address and per account, so ten parallel guesses cannot
    # all be counted before any of them is recorded
    with core.attempt_locks("ip:" + (request.remote_addr or ""), "user:" + request.form.get("username", "").strip()[:64]):
        return _login()


def _login():
    error = None
    if request.method == "POST":
        ip = request.remote_addr or ""
        username = request.form.get("username", "").strip()[:64]
        recent = q("SELECT COUNT(*) AS c FROM audit_log WHERE action = 'login_failed' "
                   "AND ip = %s AND created_at > NOW() - INTERVAL 10 MINUTE", (ip,), one=True)["c"]
        # the same account tried from many addresses (password guessing spread over IPs): a higher limit per account
        per_user = q("SELECT COUNT(*) AS c FROM audit_log WHERE action = 'login_failed' AND target = %s "
                     "AND created_at > NOW() - INTERVAL 10 MINUTE", (username,), one=True)["c"] if username else 0
        if recent >= 8:
            error = "Too many failed attempts from this address. Try again in 10 minutes."
        elif per_user >= LOGIN_PER_ACCOUNT:
            error = "Too many failed attempts for this account. Try again in 10 minutes."
        else:
            user = q("SELECT * FROM panel_admins WHERE username = %s", (username,), one=True)
            if user and user["is_active"] and check_password_hash(user["password_hash"],
                                                                  request.form.get("password", "")) \
                    and core.user_blocked(user["id"]):
                audit("login_blocked", target=username, who=username)
                commit()
                error = "This account is switched off."
            elif user and user["is_active"] and check_password_hash(user["password_hash"],
                                                                    request.form.get("password", "")):
                if user.get("totp_enabled"):
                    # password OK; the one-time code is still required
                    session.clear()
                    session["pending_uid"] = user["id"]
                    session["pending_since"] = int(datetime.now().timestamp())
                    session["pending_next"] = safe_next(request.args.get("next")) or ""
                    session["csrf"] = secrets.token_hex(16)
                    return redirect(url_for("login_2fa"))
                session.clear()
                session["uid"] = user["id"]
                session["sv"] = int(user.get("session_ver") or 0)
                session["ep"] = cfg().get("session_epoch") or ""
                session["csrf"] = secrets.token_hex(16)
                session.permanent = True
                x("UPDATE panel_admins SET last_login = NOW() WHERE id = %s", (user["id"],))
                audit("login", who=user["username"])
                commit()
                return redirect(safe_next(request.args.get("next")) or url_for("dashboard"))
            audit("login_failed", target=username, who=username)
            commit()
            error = "Wrong username or password."
    return render_template("login.html", error=error)


@app.route("/login/2fa", methods=["GET", "POST"])
def login_2fa():
    """Second step of sign-in for admins with TOTP two-factor enabled."""
    if request.method != "POST":
        return _login_2fa()
    with core.attempt_locks("ip:" + (request.remote_addr or ""), "2fa:%s" % session.get("pending_uid")):      # N-08, as for the password
        return _login_2fa()


def _login_2fa():
    uid = session.get("pending_uid")
    if not uid or int(datetime.now().timestamp()) - session.get("pending_since", 0) > 300:
        session.pop("pending_uid", None)
        return redirect(url_for("login"))
    user = q("SELECT * FROM panel_admins WHERE id = %s", (uid,), one=True)
    if not user or not user["is_active"] or not user.get("totp_enabled"):
        session.clear()
        return redirect(url_for("login"))
    error = None
    if request.method == "POST":
        ip = request.remote_addr or ""
        recent = q("SELECT COUNT(*) AS c FROM audit_log WHERE action = '2fa_failed' "
                   "AND (ip = %s OR target = %s) AND created_at > NOW() - INTERVAL 10 MINUTE",
                   (ip, user["username"]), one=True)["c"]
        if recent >= 5:
            session.clear()
            return redirect(url_for("login"))
        code = request.form.get("code", "").strip()
        step = totp.match_step(db.decrypt_value(user.get("totp_secret") or ""), code)
        ok = False
        if step is not None and step > int(user.get("totp_last_step") or 0):
            # the UPDATE only wins once per code, so two requests racing with the same code cannot both sign in
            ok = x("UPDATE panel_admins SET totp_last_step = %s WHERE id = %s AND totp_last_step < %s",
                   (step, user["id"], step)) == 1
        if not ok and code and step is None:
            # one-time backup code?
            try:
                hashes = json.loads(user.get("totp_backup_codes") or "[]")
            except (ValueError, TypeError):
                hashes = []
            h = totp.hash_backup_code(code)
            if h in hashes:
                # N-08: the code is used up only by the request that changes the stored list; a second request with the same
                # code finds the list changed and gets 0 rows
                rest = [c for c in hashes if c != h]
                ok = x("UPDATE panel_admins SET totp_backup_codes = %s WHERE id = %s AND totp_backup_codes = %s",
                       (json.dumps(rest), user["id"], user.get("totp_backup_codes"))) == 1
        if ok:
            nxt = session.get("pending_next") or ""
            session.clear()
            session["uid"] = user["id"]
            session["sv"] = int(user.get("session_ver") or 0)
            session["ep"] = cfg().get("session_epoch") or ""
            session["csrf"] = secrets.token_hex(16)
            session.permanent = True
            x("UPDATE panel_admins SET last_login = NOW() WHERE id = %s", (user["id"],))
            audit("login", who=user["username"])
            commit()
            return redirect(nxt or url_for("dashboard"))
        audit("2fa_failed", target=user["username"], who=user["username"])
        commit()
        error = "Wrong code. Check your authenticator app and try again."
    return render_template("login_2fa.html", error=error)


@app.route("/logout", methods=["POST"])
def logout():
    audit("logout")
    commit()
    session.clear()
    return redirect(url_for("login"))




# ====================================================================
#  dashboard
# ====================================================================
def server_info():
    info = {}
    try:
        info["load"] = os.getloadavg()
        info["cpus"] = os.cpu_count() or 1
    except OSError:
        pass
    try:
        mem = {}
        with open("/proc/meminfo") as fh:
            for line in fh:
                k, v = line.split(":", 1)
                mem[k] = int(v.split()[0]) * 1024
        info["mem_total"] = mem["MemTotal"]
        info["mem_used"] = mem["MemTotal"] - mem.get("MemAvailable", mem["MemFree"])
    except (OSError, KeyError, ValueError):
        pass
    try:
        du = shutil.disk_usage("/")
        info["disk_total"], info["disk_used"] = du.total, du.used
    except OSError:
        pass
    try:
        with open("/proc/uptime") as fh:
            info["uptime"] = int(float(fh.read().split()[0]))
    except OSError:
        pass
    return info


MAINT_EVERY_MIN = 5        # isp-panel-maint.timer runs the job every 5 minutes


def maint_health():
    """The admin dashboard card: the last maintenance run (maintenance_runs), its failed steps, and the last 24 hours.
    state: ok / failed (some steps failed) / stopped (the whole run broke off) / running / late (not run for 3 rounds) /
    never (no run recorded yet, e.g. update.sh not run)."""
    try:
        last = q("SELECT id, started_at, finished_at, failed, fatal, TIMESTAMPDIFF(SECOND, started_at, NOW()) AS age, "
                 "TIMESTAMPDIFF(SECOND, started_at, finished_at) AS took FROM maintenance_runs ORDER BY id DESC LIMIT 1",
                 one=True)
        day = q("SELECT COUNT(*) AS n, SUM(failed IS NOT NULL OR fatal <> '' OR finished_at IS NULL) AS bad "
                "FROM maintenance_runs WHERE started_at >= NOW() - INTERVAL 1 DAY", one=True)
    except Exception as _exc:          # the table appears after update.sh has applied the schema
        tracelog.swallowed("app.maint_health", _exc)
        return {"state": "never", "steps": [], "n": 0, "bad": 0}
    if not last:
        return {"state": "never", "steps": [], "n": 0, "bad": 0}
    import json
    try:
        steps = json.loads(last["failed"]) if last["failed"] else []
    except ValueError:
        steps = []
    age = int(last["age"] or 0)
    if last["finished_at"] is None:
        state = "running" if age < MAINT_EVERY_MIN * 3 * 60 else "stopped"
    elif last["fatal"]:
        state = "stopped"
    else:
        state = "failed" if steps else "ok"
    if state in ("ok", "failed") and age > MAINT_EVERY_MIN * 3 * 60:
        state = "late"                       # the timer stopped: its last run is older than three rounds
    return {"state": state, "at": last["started_at"], "age_min": age // 60, "took": last["took"], "steps": steps,
            "fatal": last["fatal"], "n": int(day["n"] or 0), "bad": int(day["bad"] or 0)}


def _notices():
    if not core.can("notices"):
        return []
    import mod_notices
    return mod_notices.active_notices()


@app.route("/")
def dashboard():
    if g.me["role"] == "collector" and "collect" not in core.modules_off():   # a bill collector's day starts at the due list
        return redirect(url_for("collect"))
    if g.me["role"] == "technician":             # their own day: jobs, calls, quick tools; no ISP numbers or graphs
        import mod_field
        return mod_field.tech_home(_notices())
    seller = core.my_downline() is not None
    tabs = dash.allowed_tabs()
    tab = request.args.get("tab") if request.args.get("tab") in dict(tabs) else (tabs[0][0] if tabs else "")
    tabdata = dash.load(tab) if tab else None
    if seller:
        # a seller's own customers (and their downline's) whose package ends within 7 days
        names = list(core.my_downline() or [])
        where = ("WHERE " + db.expiring_sql(7) + " "
                 "AND s.created_by IN (" + ",".join(["%s"] * len(names)) + ") ") if names else ""
        total = q("SELECT COUNT(*) AS c FROM subscribers s " + where, names, one=True)["c"] if names else 0
        per = 20                                        # 20 customers a page (the owner's choice)
        pages = max((total + per - 1) // per, 1)
        page = min(max(request.args.get("page", 1, type=int) or 1, 1), pages)
        exp_pg = {"page": page, "per": per, "pages": pages, "total": total, "offset": (page - 1) * per,
                  "first": (page - 1) * per + 1 if total else 0, "last": min(page * per, total)}
        my_expiring = q("SELECT s.id, s.username, s.full_name, s.phone, s.expiry_date, s.created_by, " + db.PKG_END + " AS ends_at, "
                        "COALESCE(p.label, p.name) AS plan_label FROM subscribers s LEFT JOIN plans p ON p.id = s.plan_id "
                        + where + "ORDER BY ends_at, s.username LIMIT %s OFFSET %s",
                        names + [per, exp_pg["offset"]]) if names else []
        return render_template("dashboard.html", seller=True, tabs=tabs, tab=tab, td=tabdata,
                               notices=_notices(), my_expiring=my_expiring, exp_pg=exp_pg,
                               exp_keep={"tab": tab} if request.args.get("tab") else {}, today=date.today())
    st = q("SELECT COUNT(*) AS total, "
           "SUM(s.status = 'suspended') AS suspended, "
           "SUM(" + db.ENDED + ") AS expired, "
           "SUM(" + db.RUNNING + ") AS active, "
           "SUM(" + db.expiring_sql(7) + ") AS expiring "
           "FROM subscribers s", one=True)
    stats = {k: n(v) for k, v in st.items()}
    online = q("SELECT COUNT(DISTINCT username) AS c FROM radacct WHERE acctstoptime IS NULL", one=True)["c"]

    snaps = q("SELECT ts, online FROM stats_snapshots WHERE ts >= NOW() - INTERVAL 24 HOUR ORDER BY ts")
    series = {"labels": [s["ts"].strftime("%H:%M") for s in snaps],
              "stamps": [s["ts"].strftime("%d %b %H:%M") for s in snaps],
              "values": [s["online"] for s in snaps]}
    peak = max(series["values"] + [online])

    auth = {r["reply"]: r["c"] for r in q(
        "SELECT reply, COUNT(*) AS c FROM radpostauth "
        "WHERE authdate >= NOW() - INTERVAL 24 HOUR GROUP BY reply")}
    plans = q("SELECT COALESCE(p.label, 'No plan') AS name, COUNT(*) AS c FROM subscribers s "
              "LEFT JOIN plans p ON p.id = s.plan_id GROUP BY p.id, p.label ORDER BY c DESC")
    by_nas = q("SELECT ra.nasipaddress AS ip, COALESCE(nas.shortname, ra.nasipaddress) AS name, "
               "COUNT(*) AS c FROM radacct ra LEFT JOIN nas ON nas.nasname = ra.nasipaddress "
               "WHERE ra.acctstoptime IS NULL GROUP BY ra.nasipaddress, nas.shortname ORDER BY c DESC")
    rejects = q("SELECT username, authdate FROM radpostauth WHERE reply = 'Access-Reject' "
                "ORDER BY id DESC LIMIT 6")
    expiring = q("SELECT s.id, s.username, s.full_name, s.expiry_date FROM subscribers s WHERE " + db.expiring_sql(7) +
                 " ORDER BY s.expiry_date, s.username LIMIT 6")
    month_start = date.today().replace(day=1)
    revenue = q("SELECT COALESCE(SUM(amount), 0) AS s, COUNT(*) AS c FROM payments_live WHERE paid_at >= %s",
                (month_start,), one=True)
    plan_mix = {"items": [{"name": p["name"], "value": p["c"]} for p in plans]}
    money = core.can("accounting")
    v3 = {
        "growth": dash.growth_pct(stats["total"]),
        "dues": dash.dues_total() if money else None,
        "money": money,
        "bw": core.can("online"),
        "now": dash.throughput_now() if core.can("online") else None,
        "mix": dash.status_mix(),
    }
    return render_template("dashboard.html", stats=stats, online=online, peak=peak, series=series,
                           plan_mix=plan_mix, v3=v3,
                           auth_ok=n(auth.get("Access-Accept")), auth_bad=n(auth.get("Access-Reject")),
                           plans=plans, by_nas=by_nas, rejects=rejects, expiring=expiring,
                           revenue=revenue, server=server_info(),
                           notices=_notices(), maint=maint_health() if g.me["role"] == "admin" else None,
                           seller=False, tabs=tabs, tab=tab, td=tabdata)


@app.route("/api/live")
def api_live():
    if g.get("me") and core.my_downline() is not None:
        abort(403)            # ISP-wide numbers; sellers (and their own staff) see only their own customers
    online = q("SELECT COUNT(DISTINCT username) AS c FROM radacct WHERE acctstoptime IS NULL", one=True)["c"]
    bad = q("SELECT COUNT(*) AS c FROM radpostauth WHERE reply = 'Access-Reject' "
            "AND authdate >= NOW() - INTERVAL 1 HOUR", one=True)["c"]
    return jsonify(online=online, rejects_hour=bad, time=datetime.now().strftime("%H:%M:%S"))


@app.route("/api/server")
def api_server():
    """Home > This server, every 5 seconds (administrators only). Read from /proc, never the database. CPU comes as the
    raw /proc/stat counters: the browser takes the difference between two answers, so nothing here waits or sleeps."""
    if not g.get("me") or g.me["role"] != "admin":
        abort(403)
    info = server_info()
    try:
        with open("/proc/stat") as fh:
            v = [int(x) for x in fh.readline().split()[1:9]]
        info["cpu_total"], info["cpu_idle"] = sum(v), v[3] + v[4]          # idle + iowait
    except (OSError, ValueError, IndexError):
        pass
    if "load" in info:
        info["load"] = [round(x, 2) for x in info["load"]]
    return jsonify(info)


@app.route("/api/traffic")
def api_traffic():
    """Bandwidth chart data for the dashboard's 1H / 24H / 7D / 30D buttons."""
    if core.my_downline() is not None:
        abort(403)
    rng = request.args.get("range", "24h")
    return jsonify(dash.traffic_series(rng if rng in dash.TRAFFIC_RANGES else "24h"))


# ====================================================================
#  subscribers
# ====================================================================
SORTS = {"id": "s.id", "username": "s.username", "name": "s.full_name", "plan": "p.label",
         "expiry": "s.expiry_date", "created": "s.created_at", "area": "s.area"}






def decorate(rows):
    today = date.today()
    for r in rows:
        if r["status"] == "suspended":
            r["state"] = "suspended"
        elif r.get("ended") if "ended" in r else (r["expiry_date"] and r["expiry_date"] < today):
            r["state"] = "expired"           # at the package's real end time (the list query says), else by the date
        else:
            r["state"] = "active"
        r["days_left"] = (r["expiry_date"] - today).days if r["expiry_date"] else None
    return rows




@app.route("/subscribers")
def subscribers():
    where, params = sub_filters(request.args)
    total = q("SELECT COUNT(*) AS c" + BASE_FROM + where, params, one=True)["c"]
    pg = pager(total, choices=core.SUB_PER_PAGE)
    sort = request.args.get("sort", "created")
    sort = sort if sort in SORTS else "created"
    direction = "ASC" if request.args.get("dir") == "asc" else "DESC"
    order = SORTS[sort] + " " + direction
    if sort == "expiry":                 # same day: the earlier time first (customer's own time, else the package's, else 23:59)
        order += ", COALESCE(s.expiry_time, p.fixed_expire_time, '23:59') " + direction
    rows = q("SELECT s.id, s.username, s.full_name, s.phone, s.area, s.status, s.expiry_date, s.expiry_time, s.grace_until, "
             "s.mac_bind, s.static_ip, s.created_by, s.balance, s.photo, s.plan_id, p.label AS plan_label, p.download_mbps, p.upload_mbps, p.bandwidth_value, p.bandwidth_type, "
             "p.fixed_expire_time, s.expiry_date IS NOT NULL AND " + db.PKG_END + " <= NOW() AS ended, "
             "p.price AS plan_price, p.validity_days AS plan_days, "
             "a.full_name AS seller_name, a.role AS seller_role, "
             "(SELECT value FROM radcheck rc WHERE rc.username = s.username AND rc.attribute = 'Cleartext-Password' "
             "LIMIT 1) AS password, "
             "(SELECT COALESCE(SUM(c.amount), 0) FROM sub_charges c WHERE c.subscriber_id = s.id AND c.paid = 0) "
             "AS due" + BASE_FROM + " LEFT JOIN panel_admins a ON a.username = s.created_by" + where +
             " ORDER BY " + order + ", s.id DESC LIMIT %s OFFSET %s",
             params + [pg["per"], pg["offset"]])
    decorate(rows)
    for r in rows:                       # the exact moment the package ends (date and time)
        try:
            r["ends"] = mod_subs.end_moment(r, {"fixed_expire_time": r.get("fixed_expire_time")})
        except (TypeError, ValueError):
            r["ends"] = None
    if rows:
        marks = ",".join(["%s"] * len(rows))
        names = [r["username"] for r in rows]
        live = {}       # username -> newest open session (IP, MAC, router)
        for a in q("SELECT username, framedipaddress, callingstationid, nasipaddress, acctstarttime FROM radacct "
                   "WHERE acctstoptime IS NULL AND username IN (%s) ORDER BY acctstarttime" % marks, names):
            live[a["username"]] = a
        for r in rows:
            a = live.get(r["username"])
            r["online"] = a is not None
            r["live_ip"] = (a["framedipaddress"] if a else "") or r["static_ip"] or ""
            r["live_mac"] = (a["callingstationid"] if a else "") or r["mac_bind"] or ""
            r["live_nas"] = a["nasipaddress"] if a else ""
    plans = core.filter_plans(q("SELECT id, label FROM plans ORDER BY download_mbps, label"))
    areas = [r["area"] for r in q("SELECT DISTINCT area FROM subscribers WHERE area <> '' ORDER BY area")]
    sellers = q("SELECT username, full_name, role FROM panel_admins ORDER BY username") if core.my_downline() is None else []
    dl = core.my_downline()
    sales = sellers if dl is None else (q("SELECT username, full_name, role FROM panel_admins WHERE username IN (%s) ORDER BY username"
                                          % ",".join(["%s"] * len(dl)), list(dl)) if dl else [])
    nas_rows = q("SELECT id, shortname, nasname FROM nas ORDER BY shortname") if dl is None else []
    keep = {k: v for k, v in request.args.items() if k != "page"}
    import mod_extras
    return render_template("subscribers.html", stale_min=core.stale_minutes(), rows=rows, pg=pg, plans=plans, transfer_to=mod_extras.transfer_targets(),
                           act_plans=core.filter_plans(q("SELECT * FROM plans ORDER BY download_mbps, label")), areas=areas, sellers=sellers,
                           sales=sales, nas_rows=nas_rows,
                           roles=core.role_labels(), keep=keep, sort=sort, direction=direction.lower(),
                           total_all=pg["total"])


def get_plan(plan_id):
    if not plan_id:
        return None
    return q("SELECT * FROM plans WHERE id = %s", (plan_id,), one=True)




def static_ip_pool_warning(ip):
    """A static IP inside a dynamic pool (Network > IP Pools) can be handed to another customer by the router as well:
    an IP conflict. A warning, not an error: the pool may be one kept only for static customers."""
    import mod_network
    try:
        n = int(ipaddress.IPv4Address(ip))
    except ValueError:
        return ""
    for pool in q("SELECT name, ranges FROM ip_pools ORDER BY name"):
        try:
            rng = mod_network.parse_ranges(pool["ranges"])
        except ValueError:
            continue
        if any(a <= n <= b for a, b in rng):
            return ("Static IP %s is inside the IP pool %s: the router may also give it to another customer (IP conflict). "
                    "Use an address outside the pool, or take it out of the pool's ranges on the router and on Network > "
                    "IP Pools." % (ip, pool["name"]))
    return ""


def read_sub_form(form, creating, sub_id=0):
    data = {k: form.get(k, "").strip() for k in
            ("username", "password", "full_name", "phone", "email", "address", "area",
             "plan_id", "status", "expiry_date", "static_ip", "notes", "identity")}
    errors = {}
    if creating:
        if not USERNAME_RE.match(data["username"]):
            errors["username"] = "3-64 characters: letters, numbers and . _ @ -"
        if not PASSWORD_RE.match(data["password"]):
            errors["password"] = "4-64 characters, no spaces."
    elif data["password"] and not PASSWORD_RE.match(data["password"]):
        errors["password"] = "4-64 characters, no spaces. Leave empty to keep the current one."
    if data["password"] and "password" not in errors:
        why = radius.password_hazard(data["password"])        # FreeRADIUS would evaluate or reshape such a value (N-01)
        if why:
            errors["password"] = "This password cannot be used: %s." % why
    if len(data["full_name"]) > 128:
        errors["full_name"] = "Too long (128 max)."
    if not PHONE_RE.match(data["phone"]):
        errors["phone"] = "Digits, + - ( ) and spaces only."
    c = cfg()
    if "phone" not in errors:
        bad = core.check_format(data["phone"], c["phone_format_on"], c["phone_format"])
        if bad:
            errors["phone"] = bad
    if len(data["identity"]) > 32:
        errors["identity"] = "Too long (32 max)."
    else:
        bad = core.check_format(data["identity"], c["identity_format_on"], c["identity_format"])
        if bad:
            errors["identity"] = bad
    if "phone" not in errors and data["phone"] and c["dup_phone"] != "1":
        if q("SELECT username FROM subscribers WHERE phone = %s AND id <> %s LIMIT 1", (data["phone"], sub_id), one=True):
            errors["phone"] = "Another subscriber already uses this phone number."
    if "identity" not in errors and data["identity"] and c["dup_nid"] != "1":
        if q("SELECT username FROM subscribers WHERE identity = %s AND id <> %s LIMIT 1", (data["identity"], sub_id), one=True):
            errors["identity"] = "Another subscriber already uses this NID/NIC."
    if not data["identity"] and c["identity_optional"] != "1":
        errors["identity"] = "Identity (NID/NIC) is required."
    if data["email"] and ("@" not in data["email"] or len(data["email"]) > 128):
        errors["email"] = "Enter a valid email address."
    if len(data["address"]) > 255:
        errors["address"] = "Too long (255 max)."
    if len(data["area"]) > 64:
        errors["area"] = "Too long (64 max)."
    current_plan = None
    if sub_id:
        old_row = q("SELECT plan_id FROM subscribers WHERE id = %s", (sub_id,), one=True)
        current_plan = old_row["plan_id"] if old_row else None
    if data["plan_id"] and (not data["plan_id"].isdigit() or not get_plan(int(data["plan_id"]))):
        errors["plan_id"] = "Pick one of the listed plans."
    elif data["plan_id"] and not core.plan_allowed(int(data["plan_id"]), current_plan):
        errors["plan_id"] = "You are not allowed to use this plan."
    if data["status"] not in ("active", "suspended"):
        data["status"] = "active"
    # Service Settings permissions: a field the person may not change keeps its saved value (when editing) or its default
    locks = (("plan_id", "svc.packages"), ("status", "svc.profile_status"), ("static_ip", "svc.ip"), ("password", "svc.conn_pw"))
    shut = [f for f, key in locks if not core.can_fn(key) and not (creating and f in ("plan_id", "password"))]
    if shut:
        was = {} if creating else (q("SELECT plan_id, status, static_ip FROM subscribers WHERE id = %s", (sub_id,), one=True) or {})
        for f in shut:
            if f == "password":
                data["password"] = ""
            elif f == "status":
                data["status"] = was.get("status") if not creating and was.get("status") in ("active", "suspended") else "active"
            elif f == "static_ip":
                data["static_ip"] = str(was.get("static_ip") or "") if not creating else ""
            else:
                data["plan_id"] = str(was.get("plan_id") or "")
    can_exp = core.can_fn("sub.expiry")
    if not can_exp:                # without the Expiration Date permission the date cannot be typed in or changed
        old = None if creating else q("SELECT expiry_date FROM subscribers WHERE id = %s", (sub_id,), one=True)
        was = old["expiry_date"] if old else None
        data["expiry_date"] = was.isoformat() if hasattr(was, "isoformat") else ""
    try:
        data["expiry"] = parse_date(data["expiry_date"])
    except ValueError as exc:
        data["expiry"] = None
        errors["expiry_date"] = str(exc)
    if not can_exp and creating:   # a new customer starts expired until the first activation
        data["expiry"] = date.today() - timedelta(days=1)
    if data["static_ip"]:
        try:
            ipaddress.IPv4Address(data["static_ip"])
            taken = q("SELECT username FROM subscribers WHERE static_ip = %s AND id <> %s",
                      (data["static_ip"], sub_id), one=True)
            if taken:
                errors["static_ip"] = "Already assigned to %s." % taken["username"]
            else:
                old_ip = None if creating else (q("SELECT static_ip FROM subscribers WHERE id = %s", (sub_id,), one=True)
                                                or {}).get("static_ip")
                if data["static_ip"] != old_ip:
                    data["ip_warn"] = static_ip_pool_warning(data["static_ip"])
        except ValueError:
            errors["static_ip"] = "Enter an IPv4 address like 10.20.0.15."
    if len(data["notes"]) > 2000:
        errors["notes"] = "Too long (2000 max)."
    # Map location (optional): a Google Maps link, "lat, lng", or filled by the "Use my location" button
    import mod_field
    data["where"] = form.get("where", "").strip()[:500]
    try:
        data["pos"] = mod_field.parse_location(data["where"])
    except ValueError as exc:
        data["pos"] = None
        errors["where"] = str(exc)
    return data, errors


@app.route("/subscribers/new", methods=["GET", "POST"])
def subscriber_new():
    plans = core.filter_plans(q("SELECT * FROM plans ORDER BY download_mbps, label"))
    form, errors = {"status": "active"}, {}
    if request.args.get("plan", "").isdigit():
        form["plan_id"] = request.args["plan"]
    from_req = None
    if request.method == "GET" and request.args.get("req"):
        # Network > CoA Request Log > New PPPoE requests: the router already asks for this username (and password)
        import mod_coa
        from_req = mod_coa.request_row(request.args["req"])
        if from_req:
            form.update(username=from_req["username"], password=from_req["pass"] or "",
                        notes="PPPoE request from router %s%s on %s." % (
                            from_req["nas_ip"] or "?", (", MAC " + from_req["mac"]) if from_req["mac"] else "",
                            from_req["authdate"].strftime("%d-%m-%Y %H:%M")))
        else:
            flash("That PPPoE request is gone or the username is already a customer.", "warn")
    if request.method == "POST":
        form, errors = read_sub_form(request.form, creating=True)
        # a customer a reseller's technician adds belongs to that reseller
        owner = core.seller_boss()["username"] if core.seller_boss() else g.me["username"]
        if g.me["role"] in core.SELLER_ROLES or core.seller_boss():   # Subscriber Limitation (panel_admins.max_subs)
            import mod_extras
            full = mod_extras.room_for(owner)
            if full:
                errors["username"] = "No room for a new customer: " + full
        if not errors.get("username") and (
                q("SELECT 1 AS x FROM subscribers WHERE username = %s", (form["username"],), one=True)
                or q("SELECT 1 AS x FROM radcheck WHERE username = %s LIMIT 1", (form["username"],), one=True)):
            errors["username"] = "This username is already in use."
        if not errors:
            plan = get_plan(int(form["plan_id"])) if form["plan_id"] else None
            sid = insert(
                "INSERT INTO subscribers (username, full_name, phone, email, address, area, plan_id, "
                "status, expiry_date, static_ip, notes, created_by, identity, serial) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (form["username"], form["full_name"], form["phone"], form["email"], form["address"],
                 form["area"], plan["id"] if plan else None, form["status"], form["expiry"],
                 form["static_ip"] or None, form["notes"], owner, form["identity"], core.next_serial()))
            with get_db().cursor() as cur:
                radius.sync_subscriber(cur, form["username"], plan, form["status"], form["expiry"],
                                       form["static_ip"] or None, password=form["password"])
            if form["pos"]:
                x("UPDATE subscribers SET lat = %s, lng = %s WHERE id = %s", (form["pos"][0], form["pos"][1], sid))
            core.remember_area(form["area"])
            core.notify("welcome", sid)
            audit("subscriber_created", form["username"])
            commit()
            flash("Subscriber %s created." % form["username"], "success")
            if form.get("ip_warn"):
                flash(form["ip_warn"], "warn")
            return redirect(url_for("subscriber_view", sid=sid))
        flash("Please fix the highlighted fields.", "error")
    return render_template("subscriber_form.html", mode="new", plans=plans, form=form, errors=errors, sub=None,
                           areas=core.area_names(), from_req=from_req)


def _edit_seen(sub):
    """The fields a renewal also changes, as the Edit page shows them (its hidden seen_* inputs)."""
    return {"expiry_date": sub["expiry_date"].isoformat() if sub["expiry_date"] else "", "expiry_time": sub.get("expiry_time") or "",
            "status": sub["status"] or "", "plan_id": str(sub["plan_id"] or "")}


@app.route("/subscribers/<int:sid>/edit", methods=["GET", "POST"])
def subscriber_edit(sid):
    if request.method == "POST":           # locked until the save, so a renewal running now is finished first and then seen
        sub = core.lock_customer(sid) or abort(404)
    else:
        sub = q("SELECT * FROM subscribers WHERE id = %s", (sid,), one=True) or abort(404)
    plans = core.filter_plans(q("SELECT * FROM plans ORDER BY download_mbps, label"))
    errors = {}
    form = dict(sub)
    form["expiry_date"] = sub["expiry_date"].isoformat() if sub["expiry_date"] else ""
    form["plan_id"] = str(sub["plan_id"] or "")
    form["static_ip"] = sub["static_ip"] or ""
    form["password"] = ""
    form["expiry_time"] = sub.get("expiry_time") or ""
    form["where"] = "%.6f, %.6f" % (sub["lat"], sub["lng"]) if sub.get("lat") is not None and sub.get("lng") is not None else ""
    if request.method == "POST":
        # a field the person left as the page showed it keeps what the customer has NOW: a renewal booked while the page was
        # open (bKash, a collector) is not undone by saving a new phone number (review 2026-12-26)
        posted, now_is = request.form.copy(), _edit_seen(sub)
        for k, now_val in now_is.items():
            if "seen_" + k in posted and posted.get(k, "").strip() == posted["seen_" + k]:
                posted[k] = now_val
        form, errors = read_sub_form(posted, creating=False, sub_id=sid)
        form["username"] = sub["username"]
        # the time the account ends: only the administrator sets it here (empty = the package's time, else 23:59);
        # everyone else keeps the customer's current time
        new_time = sub.get("expiry_time")
        if g.me["role"] == "admin" and "expiry_time" in posted:
            new_time = posted.get("expiry_time", "").strip()[:5] or None
            if new_time and not re.match(r"^([01]\d|2[0-3]):[0-5]\d$", new_time):
                errors["expiry_time"] = "Use a time like 14:30."
            if not form["expiry"]:
                new_time = None                # no expiry date: no time either
        form["expiry_time"] = new_time or ""
        if not errors:
            plan = get_plan(int(form["plan_id"])) if form["plan_id"] else None
            x("UPDATE subscribers SET full_name=%s, phone=%s, email=%s, address=%s, area=%s, plan_id=%s, "
              "status=%s, expiry_date=%s, static_ip=%s, notes=%s, identity=%s WHERE id=%s",
              (form["full_name"], form["phone"], form["email"], form["address"], form["area"],
               plan["id"] if plan else None, form["status"], form["expiry"],
               form["static_ip"] or None, form["notes"], form["identity"], sid))
            if new_time != sub.get("expiry_time"):        # before the RADIUS sync, which reads it for Expiration
                x("UPDATE subscribers SET expiry_time = %s WHERE id = %s", (new_time, sid))
            x("UPDATE subscribers SET lat = %s, lng = %s WHERE id = %s",
              (form["pos"][0] if form["pos"] else None, form["pos"][1] if form["pos"] else None, sid))
            with get_db().cursor() as cur:
                radius.sync_subscriber(cur, sub["username"], plan, form["status"], form["expiry"],
                                       form["static_ip"] or None, password=form["password"] or None)
            core.remember_area(form["area"])
            audit("subscriber_updated", sub["username"], "; ".join(t for t in (
                "password changed" if form["password"] else "",
                "expiry %s %s" % (form["expiry"] or "none", new_time or "package time")
                if (form["expiry"] != sub["expiry_date"] or new_time != sub.get("expiry_time")) else "") if t))
            commit()
            # the router keeps a live session on its old speed / IP / access until it reconnects: drop it when the
            # package, status or IP changed, or the new expiry ends the account now (the reconnect gets the new rows)
            now = datetime.now()
            old_end = radius.account_end(sub, get_plan(sub["plan_id"]) if sub["plan_id"] else None)
            new_end = radius.account_end(dict(sub, expiry_date=form["expiry"], expiry_time=new_time), plan)
            changed = ((plan["id"] if plan else None) != sub["plan_id"] or form["status"] != sub["status"]
                       or (form["static_ip"] or None) != (sub["static_ip"] or None)
                       or (new_end is not None and new_end <= now and (old_end is None or old_end > now)))
            kicked = failed = 0
            if changed:
                kicked, failed = kick_user(sub["username"])
                commit()                              # the CoA log rows
            if failed:
                flash("Changes saved, but the live session could not be disconnected: it keeps the old settings "
                      "until the customer reconnects (CoA Request Log).", "warn")
            else:
                flash("Changes saved%s." % (" and the live session was disconnected, so it reconnects with them"
                                            if kicked else ""), "success")
            if form.get("ip_warn"):
                flash(form["ip_warn"], "warn")
            return redirect(url_for("subscriber_view", sid=sid))
        flash("Please fix the highlighted fields.", "error")
    return render_template("subscriber_form.html", mode="edit", plans=plans, form=form, errors=errors, sub=sub, seen=_edit_seen(sub),
                           areas=core.area_names())


NOT_SENT = "Not sent: router %s is not in the NAS list, or CoA (disconnect) is switched off for it (Network > NAS)."


def nas_secrets():
    return {r["nasname"]: r["secret"] for r in q("SELECT nasname, secret FROM nas WHERE coa_enabled = 1")}


def kick_user(username, limit=None):
    """Ask the routers to drop every online session of this user. Returns (kicked, failed)."""
    sessions = q("SELECT radacctid, nasipaddress, acctsessionid, framedipaddress FROM radacct "
                 "WHERE username = %s AND acctstoptime IS NULL", (username,))
    secrets_by_nas, port = nas_secrets(), cfg()["coa_port"]
    kicked = failed = 0
    g.kick_not_sent = []
    for s in sessions:
        secret = secrets_by_nas.get(s["nasipaddress"])
        if not secret:
            # nothing can be sent: say so in the CoA log instead of failing silently
            failed += 1
            g.kick_not_sent.append(s["nasipaddress"])
            radius.log_coa(get_db().cursor(), username, s["nasipaddress"], False, NOT_SENT % s["nasipaddress"],
                           g.me["username"], cfg()["coa_log"])
            continue
        ok, msg = radius.disconnect_session(s["nasipaddress"], secret, port, username,
                                            s["acctsessionid"], s["framedipaddress"])
        radius.log_coa(get_db().cursor(), username, s["nasipaddress"], ok, msg, g.me["username"], cfg()["coa_log"])
        kicked += ok
        failed += (not ok)
    return kicked, failed


@app.route("/subscribers/<int:sid>")
def subscriber_view(sid):
    sub = q("SELECT s.*, p.label AS plan_label, p.name AS plan_name, p.download_mbps, p.upload_mbps, p.bandwidth_value, p.bandwidth_type, "
            "p.price, p.validity_days, p.duration, p.duration_type, p.quota_total_gb, p.policy_group FROM subscribers s LEFT JOIN plans p ON p.id = s.plan_id "
            "WHERE s.id = %s", (sid,), one=True) or abort(404)
    decorate([sub])
    user = sub["username"]
    pw = q("SELECT value FROM radcheck WHERE username = %s AND attribute = 'Cleartext-Password' LIMIT 1",
           (user,), one=True)
    sessions = q("SELECT radacctid, nasipaddress, framedipaddress, callingstationid, acctstarttime, "
                 "acctinputoctets, acctoutputoctets, acctsessionid FROM radacct "
                 "WHERE username = %s AND acctstoptime IS NULL ORDER BY acctstarttime DESC", (user,))
    history = q("SELECT acctstarttime, acctstoptime, acctsessiontime, acctinputoctets, acctoutputoctets, "
                "framedipaddress, callingstationid, acctterminatecause FROM radacct "
                "WHERE username = %s AND acctstoptime IS NOT NULL ORDER BY radacctid DESC LIMIT 12", (user,))
    today = date.today()
    month = q("SELECT COALESCE(SUM(acctinputoctets), 0) AS up, COALESCE(SUM(acctoutputoctets), 0) AS down, "
              "COUNT(*) AS sessions FROM radacct WHERE username = %s AND acctstarttime >= %s",
              (user, today.replace(day=1)), one=True)
    start = today - timedelta(days=29)
    daily = {r["d"]: r for r in q(
        "SELECT DATE(acctstarttime) AS d, SUM(acctinputoctets) AS up, SUM(acctoutputoctets) AS down "
        "FROM radacct WHERE username = %s AND acctstarttime >= %s GROUP BY DATE(acctstarttime)",
        (user, start))}
    days = [start + timedelta(days=i) for i in range(30)]
    usage = {"labels": [d.strftime("%d %b") for d in days],
             "series": [{"name": "Download", "values": [n(daily.get(d, {}).get("down")) for d in days]},
                        {"name": "Upload", "values": [n(daily.get(d, {}).get("up")) for d in days]}]}
    auth = q("SELECT reply, authdate FROM radpostauth WHERE username = %s ORDER BY id DESC LIMIT 6", (user,))
    pays = q("SELECT * FROM payments_live WHERE subscriber_id = %s ORDER BY id DESC LIMIT 10", (sid,))
    plans = core.filter_plans(q("SELECT id, label, price, validity_days FROM plans ORDER BY download_mbps"))
    tickets = q("SELECT id, subject, status, priority, updated_at FROM tickets WHERE subscriber_id = %s "
                "ORDER BY id DESC LIMIT 5", (sid,))
    import mod_documents
    docs = mod_documents.for_subscriber(sid) if core.can("documents") else []
    notes = q("SELECT id, title, body, author, created_at FROM notes WHERE subscriber_id = %s "
              "AND (user_id = %s OR shared = 1) ORDER BY id DESC LIMIT 3", (sid, g.me["id"]))
    extra = mod_subview.context(sub, sessions)
    if sessions and sessions[0]["acctstarttime"]:
        extra["uptime"] = max(int((datetime.now() - sessions[0]["acctstarttime"]).total_seconds()), 0)
    import mod_extras
    transfer_to = [t_ for t_ in mod_extras.transfer_targets() if t_["username"] != sub["created_by"]]
    return render_template("subscriber_view.html", sub=sub, x=extra, t=mod_subview.tabs(sub, sessions), transfer_to=transfer_to,
                           month_gb=(n(month["up"]) + n(month["down"])) / mod_subview.GB,
                           password=pw["value"] if pw else "",
                           sessions=sessions, history=history, month=month, usage=usage, auth=auth,
                           pays=pays, plans=plans, tickets=tickets, docs=docs, notes=notes,
                           doc_categories=mod_documents.CATEGORIES, doc_upload_on=cfg().get("doc_upload") == "1",
                           open_renew=bool(request.args.get("renew")),
                           renew_amount=mod_policy.fee_total(mod_subs.discounted(mod_policy.seller_price(sub) or sub["price"], sub), sub["plan_id"]),
                           charge=mod_subs.charge_info(sub), calls=mod_field.calls_for(sid),
                           call_outcomes=mod_field.OUTCOMES, today=date.today())


@app.route("/subscribers/<int:sid>/renew", methods=["POST"])
@core.seller_enters_payments
@core.money_retry
@core.idempotent("renew", target=lambda k: k["sid"])
def subscriber_renew(sid):
    sub = core.lock_customer(sid) or abort(404)        # lock first, read the customer as he is now (audit B6, E4)
    seen = request.form.get("seen_expiry")
    now_exp = sub["expiry_date"].isoformat() if sub.get("expiry_date") else ""
    if seen is not None and seen != now_exp:
        # the form showed another expiry: a collection, an activation or another renewal changed it meanwhile (audit D2)
        get_db().rollback()
        flash("%s was renewed or changed while this page was open (expiry now %s, the page showed %s). Nothing was saved: check the customer, then renew again if it is still needed."
              % (sub["username"], now_exp or "none", seen or "none"), "error")
        return redirect(url_for("subscriber_view", sid=sid))
    back = safe_next(request.form.get("next")) or url_for("subscriber_view", sid=sid)   # the list's Renew drawer returns to the list
    try:
        days = int(request.form.get("days", "0"))
        amount = round(float(request.form.get("amount", "0") or 0), 2)
        assert 1 <= days <= 3650 and 0 <= amount < 10 ** 8
    except (ValueError, AssertionError):
        flash("Enter the number of days (1-3650) and a valid amount.", "error")
        return redirect(back)
    method = request.form.get("method", "cash")
    note, trx = request.form.get("note", ""), None
    if not request.form.get("from_balance"):
        try:                           # S5b: bKash money needs its TrxID, claimed before the seller is charged
            trx = core.bkash_pre_claim(method, "payment")
        except core.TrxRefused as e:
            get_db().rollback()
            flash("%s Nothing was changed." % e, "error")
            return redirect(back)
        if trx:
            note = ("bKash TrxID %s. %s" % (trx, note)).strip()
    # paid from the balance and it is too low: the seller the customer belongs to puts in the rest (owner's rule, 2026-12-25)
    from_bal, short, who = bool(request.form.get("from_balance")), 0.0, None
    if from_bal and g.me["role"] != "admin":
        # what is above the package cost becomes the seller's profit, so only the price may leave the customer's balance: the
        # rest is the customer's money, often bKash paid to the company (review 2026-12-26)
        plan = mod_subs._plan(sub["plan_id"])
        top = mod_subs.customer_price(sub, plan, days) if plan else 0.0
        if amount > top + 0.005:
            get_db().rollback()
            flash("Not renewed: %d days of this package cost %.2f, so %.2f cannot be taken from the customer's balance. Nothing was changed."
                  % (days, top, amount), "error")
            return redirect(back)
    if from_bal:
        who = mod_subs.payer_for(sub)
        if who:
            short = round(max(amount - max(float(sub["balance"] or 0), 0.0), 0.0), 2)
        if short and not mod_subs.cover_ok(short):
            get_db().rollback()
            flash("Not renewed: %s's balance (%.2f) is %.2f short. Confirm that the rest is taken from %s balance, or add balance to the customer. Nothing was changed."
                  % (sub["username"], float(sub["balance"] or 0), short, "your" if who["mine"] else who["username"] + "'s"), "error")
            return redirect(back)
    held = amount if core.company_bkash(sub, trx) else 0.0        # the money is on the company's bKash: as for a bKash SMS
    why = mod_subs.charge_me(sub, "Renewal %s +%d days" % (sub["username"], days), days,
                             used=amount - short if from_bal else 0, short=short, held=held)
    if why:
        flash("Not renewed: %s. Add balance first. Nothing was changed." % why, "error")
        return redirect(back)
    taken = round(amount - short, 2)
    if from_bal and short:
        note = "; ".join(t for t in (note, "%.2f paid from the customer's balance, %.2f from %s's balance" % (taken, short, who["username"])) if t)
        method = "balance"
    if from_bal and (taken or not short):
        have = float(sub["balance"] or 0)
        # taken from the balance in the database (guarded, relative), never "the balance I read earlier minus the amount" (audit E4)
        with get_db().cursor() as cur:
            cur.execute("UPDATE subscribers SET balance = balance - %s WHERE id = %s AND balance >= %s", (taken, sid, taken))
            if cur.rowcount != 1:
                get_db().rollback()
                flash("The balance (%.2f) is lower than the amount (%.2f). Nothing was changed." % (have, amount), "error")
                return redirect(back)
            cur.execute("SELECT balance FROM subscribers WHERE id = %s", (sid,))
            left = round(float(cur.fetchone()["balance"]), 2)
        insert("INSERT INTO sub_ledger (subscriber_id, amount, balance_after, note, created_by) VALUES (%s, %s, %s, %s, %s)",
               (sid, -taken, left, "Renewal +%d days" % days, g.me["username"]))
        method = "balance"
    new_expiry = mod_subs.do_renew(sub, days, amount, method, note,
                                   from_balance=taken if from_bal else 0)
    mod_subs.add_due(sub, who, short)
    core.hold_payment(g.get("last_payment"), held)
    try:
        core.bkash_bind(trx, "payment", g.get("last_payment") or 0, amount)
    except core.TrxRefused as e:
        get_db().rollback()
        flash("%s Nothing was changed." % e, "error")
        return redirect(back)
    audit("renewed", sub["username"], "+%d days, %s" % (days, amount))
    commit()
    flash("Renewed until %s." % new_expiry.strftime("%d %b %Y") + mod_subs.short_text(short, who), "success")
    return redirect(back)


@app.route("/subscribers/<int:sid>/toggle", methods=["POST"])
def subscriber_toggle(sid):
    sub = q("SELECT * FROM subscribers WHERE id = %s", (sid,), one=True) or abort(404)
    status = "active" if sub["status"] == "suspended" else "suspended"
    x("UPDATE subscribers SET status = %s WHERE id = %s", (status, sid))
    with get_db().cursor() as cur:
        radius.sync_subscriber(cur, sub["username"], get_plan(sub["plan_id"]), status,
                               sub["expiry_date"], sub["static_ip"])
    audit("suspended" if status == "suspended" else "activated", sub["username"])
    commit()
    if status == "suspended":
        kicked, failed = kick_user(sub["username"])
        flash("%s is suspended%s." % (sub["username"],
              " and was disconnected" if kicked else (" (could not disconnect the live session)" if failed else "")),
              "success" if not failed else "warn")
    else:
        flash("%s is active again." % sub["username"], "success")
    return redirect(request.form.get("next") and safe_next(request.form["next"]) or url_for("subscriber_view", sid=sid))


@app.route("/subscribers/<int:sid>/kick", methods=["POST"])
def subscriber_kick(sid):
    sub = q("SELECT username FROM subscribers WHERE id = %s", (sid,), one=True) or abort(404)
    kicked, failed = kick_user(sub["username"])
    audit("disconnected", sub["username"], "%d ok, %d failed" % (kicked, failed))
    commit()
    if kicked and not failed:
        flash("Disconnected. The router will let the customer reconnect right away.", "success")
    elif failed and getattr(g, "kick_not_sent", None):
        flash("Could not disconnect: router %s is not in the NAS list, or CoA (disconnect) is switched off for it. "
              "Turn it on under Network > NAS." % ", ".join(sorted(set(g.kick_not_sent))), "error")
    elif failed:
        flash("Could not disconnect %d session(s): the router refused or did not answer. Check the router's incoming "
              "RADIUS (CoA) setting and the shared secret." % failed, "error")
    else:
        flash("This customer has no live session.", "warn")
    return redirect(safe_next(request.form.get("next")) or url_for("subscriber_view", sid=sid))


@app.route("/subscribers/<int:sid>/delete", methods=["POST"])
@admin_required
def subscriber_delete(sid):
    sub = q("SELECT username FROM subscribers WHERE id = %s", (sid,), one=True) or abort(404)
    kick_user(sub["username"])
    with get_db().cursor() as cur:
        radius.remove_subscriber(cur, sub["username"])
    x("DELETE FROM subscribers WHERE id = %s", (sid,))
    audit("subscriber_deleted", sub["username"])
    commit()
    flash("%s was deleted. Accounting history is kept." % sub["username"], "success")
    return redirect(url_for("subscribers"))


MASS_TEXT = {"box_pop_no": 64, "box_pop_addr": 128, "mc_board": 64, "electricity": 64, "cable_type": 64,
             "uplink_port": 64, "fiber_code": 64, "fiber_color": 64}
CONN_TYPES = ("PPPoE", "Hotspot", "DHCP", "Static IP")


def _mass_settings_form(f):
    """Validate the Mass Service Settings form. Returns a dict, or an error string. Empty fields are left alone."""
    out = {"status": "", "expiry": None, "plan": None, "extra": {}}
    ex = out["extra"]
    st = f.get("profile_status", "")
    if st:
        if st not in ("active", "suspended"):
            return "Profile status must be Active or Suspended."
        out["status"] = st
    for field, col in (("sms_status", "sms_on"), ("email_status", "email_on"), ("auto_mac_status", "auto_mac")):
        v = f.get(field, "")
        if v:
            if v not in ("on", "off"):
                return "Choose Enabled or Disabled."
            ex[col] = 1 if v == "on" else 0
    ct = f.get("conn_type", "")
    if ct:
        if ct not in CONN_TYPES:
            return "Unknown connection type."
        ex["conn_type"] = ct
    if f.get("nas_id", "").isdigit():
        nas = q("SELECT nasname FROM nas WHERE id = %s", (int(f["nas_id"]),), one=True)
        if not nas:
            return "That NAS no longer exists."
        ex["nas_ip"] = nas["nasname"][:45]
    sp = f.get("salesperson", "").strip()
    if sp:
        names = core.my_downline()
        if (names is not None and sp not in names) or not q("SELECT id FROM panel_admins WHERE username = %s", (sp,), one=True):
            return "That salesperson is not available to you."
        ex["created_by"] = sp
    if f.get("plan_id", "").isdigit():
        plan = get_plan(int(f["plan_id"]))
        if not plan or not core.plan_allowed(plan["id"]):
            return "You cannot use that package."
        out["plan"] = plan
    if f.get("expiry", "").strip():
        try:
            out["expiry"] = date.fromisoformat(f["expiry"].strip())
        except ValueError:
            return "Expiration date must look like 2026-12-31."
    for field, col, kind in (("vol_total", "vol_total_gb", float), ("vol_used", "vol_used_gb", float),
                             ("sess_total", "sess_total_min", int), ("sess_used", "sess_used_min", int)):
        v = f.get(field, "").strip()
        if v:
            try:
                n = kind(v)
                assert 0 <= n < 10 ** 9
            except (ValueError, AssertionError):
                return "Volume and session values must be zero or more."
            ex[col] = n
    dt = f.get("disc_type", "")
    if dt:
        if dt not in ("fixed", "percent"):
            return "Choose Fixed or Percentage for the discount."
        ex["disc_type"] = dt
    dv = f.get("discount", "").strip()
    if dv:
        try:
            n = float(dv)
            assert 0 <= n < 10 ** 7 and (ex.get("disc_type", dt) != "percent" or n <= 100)
        except (ValueError, AssertionError):
            return "The discount must be zero or more (at most 100 for a percentage)."
        ex["discount"] = n
    for col, width in MASS_TEXT.items():
        v = f.get(col, "").strip()
        if v:
            ex[col] = v[:width]
    # Service Settings permissions: anything the person may not change is left out
    out["dropped"] = []
    for col, key, label in (("sms_on", "svc.sms", "SMS status"), ("email_on", "svc.email", "Email status"),
                            ("auto_mac", "svc.maclock", "Auto MAC lock"), ("conn_type", "svc.conn_type", "Connection type"),
                            ("nas_ip", "svc.nas", "NAS"), ("vol_total_gb", "svc.vol_total", "Total volume"),
                            ("vol_used_gb", "svc.vol_used", "Used volume"), ("sess_total_min", "svc.sess_total", "Total session"),
                            ("sess_used_min", "svc.sess_used", "Used session"), ("disc_type", "sub.discount", "Discount type"),
                            ("discount", "sub.discount", "Discount")):
        if col in ex and not core.can_fn(key):
            del ex[col]
            out["dropped"].append(label)
    if "created_by" in ex and not core.can_fn("usr.transfer"):       # giving a customer to someone else is a transfer
        del ex["created_by"]
        out["dropped"].append("Salesperson (needs Transfer Subscribers)")
    if out["status"] and not core.can_fn("svc.profile_status"):
        out["status"] = ""
        out["dropped"].append("Profile status")
    if out["plan"] and not core.can_fn("svc.packages"):
        out["plan"] = None
        out["dropped"].append("Package")
    return out


@app.route("/subscribers/bulk", methods=["POST"])
def subscribers_bulk():
    ids = [int(i) for i in request.form.getlist("ids") if i.isdigit()][:1000]
    action = request.form.get("action", "")
    back = safe_next(request.form.get("next")) or url_for("subscribers")
    if not ids or action not in ("suspend", "activate", "plan", "extend", "delete", "renew", "grace", "unbind", "settings", "transfer"):
        flash("Select at least one subscriber and an action.", "warn")
        return redirect(back)
    if action == "delete" and g.me["role"] != "admin":
        abort(403)
    if action == "renew":
        core.require_seller_payment_entry()       # a bulk renewal records a payment for every customer (the Administrator or a seller, own customers)
    if action == "settings" and not core.can_fn("sub.mass_settings"):
        abort(403)                       # Mass Settings needs its own tick
    marks = ",".join(["%s"] * len(ids))
    subs = q("SELECT * FROM subscribers WHERE id IN (%s)" % marks, ids)
    names = core.my_downline()
    if names is not None:
        subs = [s for s in subs if s["created_by"] in names]
    if action == "transfer":                 # Users > Roles > User Profile > Transfer Subscribers
        import mod_extras
        mine = {s["id"] for s in subs}
        core.lock_customers(mine)            # a payment being booked finishes first; then the rows as they are now
        subs = [s for s in q("SELECT * FROM subscribers WHERE id IN (%s)" % marks, ids) if s["id"] in mine and (names is None or s["created_by"] in names)]
        ask = mod_extras.transfer_question(subs, request.form.get("to_user", ""))
        if ask:
            get_db().rollback()
            return ask
        moved, why = mod_extras.transfer(subs, request.form.get("to_user", ""))
        if why:
            flash(why, "error")
            get_db().rollback()
            mod_bulkjobs.record("transfer", len(subs), 0, len(subs), note=why)
            commit()
        else:
            mod_bulkjobs.record("transfer", len(subs), moved, len(subs) - moved, note="to " + request.form.get("to_user", ""))
            commit()
            flash("%d customer%s moved to %s." % (moved, "" if moved == 1 else "s", request.form.get("to_user")), "success")
        return redirect(back)
    plan = None
    if action == "plan" and not core.can_fn("svc.packages"):
        flash("You are not allowed to change packages here.", "error")
        return redirect(back)
    if action == "plan":
        plan = get_plan(int(request.form["plan_id"])) if request.form.get("plan_id", "").isdigit() else None
        if not plan or not core.plan_allowed(plan["id"]):
            flash("Choose a plan first.", "warn")
            return redirect(back)
    days = 0
    if action == "extend" and not core.can_fn("sub.expiry"):
        flash("You are not allowed to change expiry dates. Use Activation, which takes the package cost from your balance.", "error")
        return redirect(back)
    if action == "extend":
        try:
            days = int(request.form.get("days", "0"))
            assert 1 <= days <= 3650
        except (ValueError, AssertionError):
            flash("Enter the number of days to add (1-3650).", "error")
            return redirect(back)
    grace_days = 0
    if action == "grace" and not core.can_fn("sub.grace"):
        flash("You are not allowed to set a grace period.", "error")
        return redirect(back)
    if action == "grace":
        try:
            grace_days = int(request.form.get("days", "0"))
            assert 0 <= grace_days <= 90
        except (ValueError, AssertionError):
            flash("Grace days must be between 0 and 90.", "error")
            return redirect(back)
    mass = {}
    if action == "settings":
        mass = _mass_settings_form(request.form)
        if isinstance(mass, str):
            flash(mass, "error")
            return redirect(back)
        if mass["dropped"]:
            flash("Not changed, because you are not allowed to: %s." % ", ".join(mass["dropped"]), "warn")
        if mass["expiry"] and not core.can_fn("sub.expiry"):
            mass["expiry"] = None
            flash("The expiry date was not changed: you are not allowed to change expiry dates.", "warn")
        if not (mass["extra"] or mass["status"] or mass["expiry"] or mass["plan"]):
            flash("Nothing to change: choose or fill at least one setting.", "warn")
            return redirect(back)
    plans_by_id = {p["id"]: p for p in q("SELECT * FROM plans")}
    kicked_names, failures = [], 0
    if action == "renew":
        # Mass payment: each customer pays their own plan price and gets the plan's validity
        done = skipped = 0
        stopped = ""
        busy = 0
        core.op_check()
        already = 0
        for s in subs:
            # one customer per transaction (audit E8): lock him first, book, commit; a deadlock or a lock timeout skips only him
            try:                       # one request-key row per customer: a re-sent form renews only the customers not done yet (E13)
                core.set_op("bulk_renew", s["id"], s["id"])
                s = core.lock_customer(s["id"])
            except core.OpReplay:
                already += 1
                continue
            if not s:
                skipped += 1
                continue
            p = plans_by_id.get(s["plan_id"])
            if not p:
                skipped += 1
                continue
            try:
                why = mod_subs.charge_me(s, "Mass activation %s +%d days" % (s["username"], int(p["validity_days"] or 30)))
                if why:
                    get_db().rollback()
                    stopped = why
                    break
                # the customer's own price (a reseller's price, taxes / fees), as with Activation
                mod_subs.do_renew(s, int(p["validity_days"] or 30), mod_subs.customer_price(s, p, int(p["validity_days"] or 30)),
                                  "cash", "Mass payment")
                commit()
                done += 1
            except Exception as exc:  # noqa: BLE001
                if not db.is_lock_error(exc):
                    raise
                get_db().rollback()
                busy += 1
        get_db().rollback()            # a customer that was skipped has no booking: his key row must not be saved
        audit("bulk_renew", "%d subscribers" % done)
        mod_bulkjobs.record("renew", len(subs), done, len(subs) - done,
                            note=("Stopped: %s" % stopped) if stopped else ("%d skipped (no plan)" % skipped if skipped else ""))
        commit()
        flash("%d payment(s) recorded and renewed%s." % (done, ", %d skipped (no plan)" % skipped if skipped else ""),
              "success")
        if already:
            flash("Skipped %d customer(s): this form had already renewed them." % already, "warn")
        if busy:
            flash("%d customer(s) were busy (another booking was running) and were not renewed. Nothing was saved for them: renew them again." % busy, "warn")
        if stopped:
            flash("Stopped: %s. Add balance first, then renew the rest." % stopped, "error")
        return redirect(back)
    if action == "plan":
        # one customer per transaction, as Mass Activation: a package that still runs costs the difference for the days left
        # (mod_subs.change_package), taken from the customer's balance
        done, same, failed, charged, stopped = 0, 0, [], 0.0, ""
        for s in subs:
            try:
                s = core.lock_customer(s["id"])
                if not s or (names is not None and s["created_by"] not in names):      # deleted or moved meanwhile
                    get_db().rollback()
                    failed.append((s or {}).get("username") or "?")
                    continue
                if s["plan_id"] == plan["id"]:
                    get_db().rollback()
                    same += 1
                    continue
                res = mod_subs.change_package(s, plan, label="Bulk package change")
                if not res["ok"]:
                    get_db().rollback()
                    if res.get("seller"):
                        stopped = res["error"]
                        break
                    failed.append(s["username"])
                    continue
                commit()
                done += 1
                charged += res["price"]
            except Exception as exc:  # noqa: BLE001 - only a busy customer is skipped
                if not db.is_lock_error(exc):
                    raise
                get_db().rollback()
                failed.append(s["username"] if s else "?")
        audit("bulk_plan", "%d subscribers" % done, "to %s, %.2f charged" % (plan["name"], charged))
        mod_bulkjobs.record("plan", len(subs), done, len(subs) - done - same,
                            note=("Stopped: %s" % stopped) if stopped else (", ".join(failed) and "Not changed: " + ", ".join(failed)))
        commit()
        if done:
            flash("%d customer(s) moved to %s, %.2f charged for the days left." % (done, plan["label"] or plan["name"], charged), "success")
        if same:
            flash("%d customer(s) already had this package." % same, "warn")
        if failed:
            flash("Not changed %d (the balance is lower than the difference for the days left, or only the Administrator may charge it): %s."
                  % (len(failed), mod_subs._names(failed)), "warn")
        if stopped:
            flash("Stopped after %d: %s" % (done, stopped), "error")
        return redirect(back)
    mine = {s["id"] for s in subs}
    core.lock_customers(mine)              # a renewal running now finishes first, then the rows as they are: the whole row is
    subs = [s for s in q("SELECT * FROM subscribers WHERE id IN (%s)" % marks, ids)               # written below, expiry included
            if s["id"] in mine and (names is None or s["created_by"] in names)]
    if mass.get("extra", {}).get("created_by"):
        import mod_extras
        to = mass["extra"]["created_by"]
        full = mod_extras.room_for(to, sum(1 for s in subs if s["created_by"] != to))
        if full:
            get_db().rollback()
            flash("Nothing was changed. " + full, "error")
            return redirect(back)
    with get_db().cursor() as cur:
        for s in subs:
            cur_plan = plans_by_id.get(s["plan_id"])
            status, expiry, pid = s["status"], s["expiry_date"], s["plan_id"]
            if action == "delete":
                radius.remove_subscriber(cur, s["username"])
                cur.execute("DELETE FROM subscribers WHERE id = %s", (s["id"],))
                kicked_names.append(s["username"])   # as a single delete: a deleted customer must not stay online
                continue
            if action == "suspend":
                status = "suspended"
                kicked_names.append(s["username"])
            elif action == "activate":
                status = "active"
            elif action == "extend":
                expiry = max(expiry or date.today(), date.today()) + timedelta(days=days)
                status = "active"
            elif action == "grace":
                cur.execute("UPDATE subscribers SET grace_until = %s WHERE id = %s",
                            ((date.today() + timedelta(days=grace_days)) if grace_days else None, s["id"]))
            elif action == "unbind":
                cur.execute("UPDATE subscribers SET mac_bind = '' WHERE id = %s", (s["id"],))
            elif action == "settings":
                if mass["status"]:
                    status = mass["status"]
                    if status == "suspended" and s["status"] != "suspended":
                        kicked_names.append(s["username"])
                if mass["expiry"]:
                    expiry = mass["expiry"]
                if mass["plan"]:
                    pid, cur_plan = mass["plan"]["id"], mass["plan"]
                if mass["extra"]:
                    cols = list(mass["extra"])
                    cur.execute("UPDATE subscribers SET " + ", ".join("%s = %%s" % c for c in cols) + " WHERE id = %s",
                                [mass["extra"][c] for c in cols] + [s["id"]])
            cur.execute("UPDATE subscribers SET status = %s, expiry_date = %s, plan_id = %s WHERE id = %s",
                        (status, expiry, pid, s["id"]))
            radius.sync_subscriber(cur, s["username"], cur_plan, status, expiry, s["static_ip"])
    audit("bulk_" + action, "%d subscribers" % len(subs))
    commit()
    msg = "%d subscriber(s) updated." % len(subs)
    done, retry = 0, []
    if (action == "suspend" and request.form.get("kick") == "1") or (action in ("settings", "delete") and kicked_names):
        for i, name in enumerate(kicked_names[:300]):
            k, f = kick_user(name)
            done += k
            failures += f
            if f:
                retry.append(name)
            if failures >= 5 and not done:
                retry += kicked_names[i + 1:]
                break
        else:
            retry += kicked_names[300:]
        if retry:
            # not sent now (router busy / refused, or past the 300 done here): the NOC service retries them from the
            # queue, so a suspended or deleted customer never silently stays online
            try:
                with get_db().cursor() as cur:
                    cur.executemany("INSERT INTO coa_queue (username, reason, created_by) VALUES (%s, %s, %s)",
                                    [(n, "bulk " + action, g.me["username"]) for n in dict.fromkeys(retry)])
                commit()
            except Exception as _exc:      # table missing until install.sh is re-run
                tracelog.swallowed("app.subscribers_bulk", _exc)
                get_db().rollback()
        msg += " %d live session(s) disconnected%s." % (done, ", %d queued to retry" % len(set(retry)) if retry else "")
    mod_bulkjobs.record(action, len(subs), len(subs), 0, kicked=done, kick_failed=retry)
    commit()
    flash(msg, "success")
    return redirect(back)


EXPORT_COLUMNS = ["username", "password", "full_name", "phone", "email", "identity", "address", "area", "zone", "plan",
                  "status", "expiry_date", "static_ip", "mac_bind", "nas_ip", "salesperson", "balance", "created_at"]
# Profile Status choices in the export dialog (keys understood by core.sub_filters)
EXPORT_STATUSES = [("active", "Active (running)"), ("expired", "Expired"), ("suspended", "Suspended"),
                   ("internet_disabled", "Internet disabled"), ("online", "Online now"), ("offline", "Offline now")]
EXPORT_EXPIRING = [("1", "Within 1 day"), ("3", "Within 3 days"), ("7", "Within 7 days"), ("14", "Within 14 days"),
                   ("28", "Within 28 days")]


def export_choices():
    """Lists for the Export dialog (admins only: the template asks only when me.role is admin)."""
    return {"statuses": EXPORT_STATUSES, "expiring": EXPORT_EXPIRING,
            "sellers": q("SELECT username, full_name, role FROM panel_admins WHERE role IN ('reseller', 'subreseller', 'retailer') "
                         "ORDER BY username"),
            "plans": q("SELECT id, name, label FROM plans ORDER BY download_mbps, label"),
            "nas": q("SELECT nasname, shortname FROM nas ORDER BY shortname"),
            "areas": q("SELECT name FROM areas ORDER BY name"),
            "zones": q("SELECT id, name FROM zones ORDER BY name")}


def _export_where(form):
    """WHERE for the export: core.sub_filters for status and the date ranges, then the many-choice filters.
    Every value goes in as a parameter; anything not in the right shape is ignored, never guessed."""
    one_val = {k: form.get(k, "") for k in ("q", "exp_from", "exp_to", "join_from", "join_to", "act_from", "act_to")}
    where, params = sub_filters(one_val)
    extra = []
    # Profile Status: several may be ticked; a customer matching any of them is exported
    picked = [v for v in dict.fromkeys(form.getlist("status")) if v in dict(EXPORT_STATUSES)]
    if picked:
        ors = []
        for st in picked:
            w, p = sub_filters({"status": st})      # admin: no owner scope, so the clause is the status alone
            ors.append(w[len(" WHERE "):])
            params += p
        extra.append(" OR ".join("(%s)" % o for o in ors))

    def many(key, ok):
        return [v for v in dict.fromkeys(x.strip() for x in form.getlist(key)) if v and ok(v)][:500]
    sellers = many("seller", lambda v: len(v) <= 64)
    if sellers:
        extra.append("s.created_by IN (%s)" % ",".join(["%s"] * len(sellers)))
        params += sellers
    plans = [int(v) for v in many("plan", str.isdigit)]
    if plans:
        extra.append("s.plan_id IN (%s)" % ",".join(["%s"] * len(plans)))
        params += plans
    nas_ips = many("nas", lambda v: NAS_NAME_RE.match(v))
    if nas_ips:
        marks = ",".join(["%s"] * len(nas_ips))
        extra.append("(s.nas_ip IN (%s) OR s.username IN (SELECT username FROM radacct WHERE acctstoptime IS NULL "
                     "AND nasipaddress IN (%s)))" % (marks, marks))
        params += nas_ips + nas_ips
    areas = many("area", lambda v: len(v) <= 64)
    if areas:
        extra.append("s.area IN (%s)" % ",".join(["%s"] * len(areas)))
        params += areas
    zones = [int(v) for v in many("zone", str.isdigit)]
    if zones:
        extra.append("s.area IN (SELECT name FROM areas WHERE zone_id IN (%s))" % ",".join(["%s"] * len(zones)))
        params += zones
    grace = form.get("grace", "")
    if grace == "on":
        extra.append(core.GRACE_ON)
    elif grace == "off":
        extra.append("NOT COALESCE(" + core.GRACE_ON + ", 0)")
    days = form.get("expiring", "")
    if days in dict(EXPORT_EXPIRING):
        extra.append("s.status = 'active' AND s.expiry_date IS NOT NULL AND " + core.PKG_END + " > NOW() AND "
                     + core.PKG_END + " <= NOW() + INTERVAL %d DAY" % int(days))
    if extra:
        where = (where + " AND " if where else " WHERE ") + " AND ".join("(%s)" % e for e in extra)
    return where, params


@app.route("/subscribers/export.csv", methods=["GET", "POST"])
@admin_required
def subscribers_export():
    """Admins only. One row per subscriber: the password comes from that same username's RADIUS row (a subquery, so a
    row can never pick up another customer's password or appear twice)."""
    form = request.form if request.method == "POST" else request.args
    where, params = _export_where(form)
    rows = q("SELECT s.id, s.username, (SELECT rc.value FROM radcheck rc WHERE rc.username = s.username "
             "AND rc.attribute = 'Cleartext-Password' ORDER BY rc.id DESC LIMIT 1) AS password, s.full_name, s.phone, "
             "s.email, s.identity, s.address, s.area, (SELECT z.name FROM areas a JOIN zones z ON z.id = a.zone_id "
             "WHERE a.name = s.area LIMIT 1) AS zone, p.name AS plan, "
             "CASE WHEN s.status = 'suspended' THEN 'suspended' WHEN " + db.ENDED + " THEN 'expired' ELSE 'active' END AS status, "
             "s.expiry_date, s.static_ip, s.mac_bind, s.nas_ip, s.created_by AS salesperson, s.balance, s.created_at"
             + BASE_FROM + where + " ORDER BY s.username", params)
    data = [[r[c] if r[c] is not None else "" for c in EXPORT_COLUMNS] for r in rows]
    for line in data:                  # dates and money as plain text/numbers so both file types read the same
        for i, v in enumerate(line):
            if isinstance(v, (date, datetime)):
                line[i] = v.isoformat(sep=" ") if isinstance(v, datetime) else v.isoformat()
            elif not isinstance(v, (str, int, float)):
                line[i] = float(v) if EXPORT_COLUMNS[i] == "balance" else str(v)
    kind = "xlsx" if form.get("type") == "xlsx" else "csv"     # the dialog sends xlsx by default; old links get CSV
    audit("export", "subscribers", "%d rows, with passwords, %s" % (len(rows), kind))
    commit()
    stamp = date.today().isoformat()
    if kind == "xlsx":
        import mod_ledger
        # every text cell is an inline string: Excel keeps 017.. phones and 0012 passwords as typed and never runs them,
        # so the username, password and phone columns go out exactly as stored
        raw = {EXPORT_COLUMNS.index(c) for c in ("username", "password", "phone")}
        return Response(mod_ledger._xlsx(EXPORT_COLUMNS, data, raw=raw, sheet="Subscribers"),
                        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": "attachment; filename=subscribers-%s.xlsx" % stamp,
                                 "Cache-Control": "no-store"})
    out = io.StringIO()
    out.write("﻿")
    writer = core.csv_writer(out)
    writer.writerow(EXPORT_COLUMNS)
    writer.writerows(data)
    return Response(out.getvalue(), mimetype="text/csv; charset=utf-8", headers={
        "Content-Disposition": "attachment; filename=subscribers-%s.csv" % stamp, "Cache-Control": "no-store"})


# ====================================================================
#  CSV import
# ====================================================================
IMPORT_FIELDS = ["username", "password", "plan", "full_name", "phone", "email", "address", "area",
                 "expiry", "static_ip", "status"]


@app.route("/import/sample.csv")
def import_sample():
    """A sample that imports as it is: this user's own package names and expiry dates in the future."""
    names = [p["name"] for p in core.filter_plans(q("SELECT id, name FROM plans ORDER BY id"))][:2] or ["10Mbps"]
    names = (names * 2)[:2]
    soon, later = date.today() + timedelta(days=30), date.today() + timedelta(days=45)
    out = io.StringIO()
    writer = core.csv_writer(out)
    writer.writerow(["username", "password", "plan", "full_name", "phone", "email", "address", "area", "expiry",
                     "static_ip", "status"])
    writer.writerow(["rahim01", "Pass1234", names[0], "Abdur Rahim", "01711000000", "rahim@example.com",
                     "House 4, Road 2", "Pahartali", soon.isoformat(), "", "active"])
    writer.writerow(["karim02", "Net5678", names[1], "Karim Uddin", "01811000000", "", "Agrabad", "Agrabad",
                     later.isoformat(), "10.20.0.15", "active"])
    return Response(out.getvalue(), mimetype="text/csv; charset=utf-8", headers={
        "Content-Disposition": "attachment; filename=subscribers-sample.csv", "Cache-Control": "no-store"})


def _import_choices():
    """Dropdowns on the import page: the NAS and the salesperson (reseller / sub-reseller / retailer) for every imported row."""
    dl = core.my_downline()
    if dl is None:
        sales = q("SELECT username, full_name, role FROM panel_admins WHERE role <> 'admin' AND is_active = 1 ORDER BY username")
    else:
        sales = q("SELECT username, full_name, role FROM panel_admins WHERE username IN (%s) ORDER BY username"
                  % ",".join(["%s"] * len(dl)), list(dl)) if dl else []
    nas_rows = q("SELECT id, shortname, nasname FROM nas ORDER BY shortname") if core.can_fn("svc.nas") else []
    return {"sales": sales, "nas_rows": nas_rows}


@app.route("/import", methods=["GET", "POST"])
def import_csv():
    import mod_extras
    report = None
    choices = _import_choices()
    if request.method == "POST":
        upload = request.files.get("file")
        if not upload or not upload.filename:
            flash("Choose a CSV file first.", "warn")
            return render_template("import.html", report=None, **choices)
        try:
            text = upload.read().decode("utf-8-sig")
        except UnicodeDecodeError:
            flash("The file is not UTF-8. In Excel use Save As > CSV UTF-8.", "error")
            return render_template("import.html", report=None, **choices)
        reader = csv.DictReader(io.StringIO(text))
        reader.fieldnames = [(h or "").strip().lower() for h in (reader.fieldnames or [])]
        if "expiry_date" in reader.fieldnames and "expiry" not in reader.fieldnames:
            # a file from Export (column expiry_date) imports back as it is
            reader.fieldnames = ["expiry" if h == "expiry_date" else h for h in reader.fieldnames]
        if "username" not in reader.fieldnames:
            flash("The first row must contain a 'username' column. Download the sample to see the layout.", "error")
            return render_template("import.html", report=None, **choices)
        nas_ip, owner = "", ""
        if request.form.get("nas_id", "").isdigit():
            hit = next((n for n in choices["nas_rows"] if n["id"] == int(request.form["nas_id"])), None)
            if not hit:
                flash("That NAS is not available. Nothing was imported.", "error")
                return render_template("import.html", report=None, **choices)
            nas_ip = hit["nasname"][:45]
        if request.form.get("salesperson", "").strip():
            owner = request.form["salesperson"].strip()
            if owner not in {r["username"] for r in choices["sales"]}:
                flash("That salesperson is not available to you. Nothing was imported.", "error")
                return render_template("import.html", report=None, **choices)
        update = request.form.get("mode") == "update"
        plans = {p["name"].lower(): p for p in core.filter_plans(q("SELECT * FROM plans"))}
        # usernames compare without case, as the database does: Rahim01 in the file is the existing rahim01
        existing = {r["username"].lower() for r in q("SELECT username FROM subscribers")}
        done_at = 0
        report = {"created": 0, "updated": 0, "skipped": 0, "failed": 0, "errors": []}
        with get_db().cursor() as cur:
            for line, row in enumerate(reader, start=2):
                row = {k: (v or "").strip() for k, v in row.items() if k}
                user = row.get("username", "")
                cur.execute("SAVEPOINT import_row")   # a row that fails half way leaves nothing behind
                try:
                    if not USERNAME_RE.match(user):
                        raise ValueError("invalid username")
                    pw = row.get("password", "")
                    if pw and not PASSWORD_RE.match(pw):
                        raise ValueError("password must be 4-64 characters without spaces")
                    if pw and radius.password_hazard(pw):
                        raise ValueError("password cannot be used: %s" % radius.password_hazard(pw))
                    plan = None
                    if row.get("plan"):
                        plan = plans.get(row["plan"].lower())
                        if not plan:
                            raise ValueError("unknown plan '%s'" % row["plan"])
                    expiry = parse_date(row.get("expiry", "")) if core.can_fn("sub.expiry") else None
                    ip = row.get("static_ip") or None
                    if ip:
                        ipaddress.IPv4Address(ip)
                        cur.execute("SELECT username FROM subscribers WHERE static_ip = %s AND username <> %s LIMIT 1",
                                    (ip, user))
                        taken = cur.fetchone()
                        if taken:
                            raise ValueError("static IP %s is already assigned to %s" % (ip, taken["username"]))
                    status = row.get("status", "active").lower()
                    status = status if status in ("active", "suspended") else "active"
                    if user.lower() in existing:
                        if not update:
                            report["skipped"] += 1
                            continue
                        cur.execute("SELECT * FROM subscribers WHERE username = %s FOR UPDATE", (user,))      # as they are now
                        old = cur.fetchone()
                        mine = core.my_downline()
                        if mine is not None and old["created_by"] not in mine:
                            # a reseller updates only their own (and their downline's) customers, never another's
                            raise ValueError("this username belongs to another account, so it was not changed")
                        if owner and owner != old["created_by"]:
                            if not core.can_fn("usr.transfer"):
                                raise ValueError("moving a customer to another salesperson needs the Transfer Subscribers permission")
                            full = mod_extras.room_for(owner)
                            if full:
                                raise ValueError(full)
                        if not core.can_fn("svc.packages"):
                            plan = None
                        if not core.can_fn("svc.profile_status"):
                            status = old["status"]
                        if not core.can_fn("svc.conn_pw"):
                            pw = ""
                        if not core.can_fn("svc.ip"):
                            ip = None
                        if not plan and old["plan_id"]:
                            # no package in the file (or not allowed to change it): keep the customer's current one,
                            # even when it is not in this user's own package list
                            cur.execute("SELECT * FROM plans WHERE id = %s", (old["plan_id"],))
                            plan = cur.fetchone()
                        fields = {k: row[k] for k in ("full_name", "phone", "email", "address", "area") if row.get(k)}
                        sets = ["expiry_date = %s", "static_ip = %s", "status = %s", "plan_id = %s"]
                        args = [expiry or old["expiry_date"], ip or old["static_ip"], status,
                                plan["id"] if plan else None]
                        if nas_ip:
                            sets.append("nas_ip = %s")
                            args.append(nas_ip)
                        if owner:
                            sets.append("created_by = %s")
                            args.append(owner)
                        for k, v in fields.items():
                            sets.append(k + " = %s")
                            args.append(v[:255])
                        cur.execute("UPDATE subscribers SET " + ", ".join(sets) + " WHERE id = %s", args + [old["id"]])
                        radius.sync_subscriber(cur, user, plan, status, expiry or old["expiry_date"],
                                               ip or old["static_ip"], password=pw or None)
                        report["updated"] += 1
                    else:
                        if not pw:
                            raise ValueError("password is required for new subscribers")
                        full = mod_extras.room_for(owner or g.me["username"])
                        if full:
                            raise ValueError(full)
                        cur.execute(
                            "INSERT INTO subscribers (username, full_name, phone, email, address, area, plan_id, "
                            "status, expiry_date, static_ip, created_by, serial, nas_ip) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                            (user, row.get("full_name", "")[:128], row.get("phone", "")[:32],
                             row.get("email", "")[:128], row.get("address", "")[:255], row.get("area", "")[:64],
                             plan["id"] if plan else None, status,
                             expiry or (None if core.can_fn("sub.expiry") else date.today() - timedelta(days=1)),
                             ip, owner or g.me["username"], core.next_serial(), nas_ip))
                        radius.sync_subscriber(cur, user, plan, status,
                                               expiry or (None if core.can_fn("sub.expiry") else date.today() - timedelta(days=1)),
                                               ip, password=pw)
                        existing.add(user.lower())
                        report["created"] += 1
                except Exception as exc:  # one bad row must not stop the import
                    cur.execute("ROLLBACK TO SAVEPOINT import_row")
                    report["failed"] += 1
                    if len(report["errors"]) < 40:
                        report["errors"].append((line, user or "-", str(exc)))
                done = report["created"] + report["updated"]
                if done and done % 500 == 0 and done != done_at:
                    done_at = done
                    get_db().commit()
        audit("import", upload.filename, ("%(created)d new, %(updated)d updated, %(failed)d failed" % report)
              + (", salesperson %s" % owner if owner else "") + (", NAS %s" % nas_ip if nas_ip else ""))
        commit()
        flash("Import finished: %(created)d created, %(updated)d updated, %(skipped)d skipped, "
              "%(failed)d failed." % report, "success" if not report["failed"] else "warn")
    return render_template("import.html", report=report, **choices)


# ====================================================================
#  live sessions
# ====================================================================
def _online_scope():
    """(' AND ra.username IN (...)', params): a reseller (and their own staff) sees only their downline's sessions."""
    names = core.my_downline()
    if names is None:
        return "", []
    if not names:
        return " AND 1 = 0", []
    return (" AND ra.username IN (SELECT username FROM subscribers WHERE created_by IN (%s))"
            % ",".join(["%s"] * len(names))), list(names)


@app.route("/online")
def online():
    sc, sp = _online_scope()
    where, params = ["ra.acctstoptime IS NULL" + sc], list(sp)
    text = request.args.get("q", "").strip()
    if text:
        like = text + "%"
        where.append("(ra.username LIKE %s OR ra.framedipaddress LIKE %s OR ra.callingstationid LIKE %s)")
        params += [like, like, like]
    nas_ip = request.args.get("nas", "")
    if nas_ip:
        where.append("ra.nasipaddress = %s")
        params.append(nas_ip)
    cond = " WHERE " + " AND ".join(where)
    total = q("SELECT COUNT(*) AS c FROM radacct ra" + cond, params, one=True)["c"]
    pg = pager(total)
    rows = q("SELECT ra.radacctid, ra.username, ra.nasipaddress, ra.framedipaddress, ra.callingstationid, "
             "ra.acctstarttime, ra.acctinputoctets, ra.acctoutputoctets, s.id AS sid, s.full_name, "
             "COALESCE(nas.shortname, ra.nasipaddress) AS nas_name, "
             "TIMESTAMPDIFF(SECOND, ra.acctstarttime, NOW()) AS uptime "
             "FROM radacct ra LEFT JOIN subscribers s ON s.username = ra.username "
             "LEFT JOIN nas ON nas.nasname = ra.nasipaddress" + cond +
             " ORDER BY ra.acctstarttime DESC LIMIT %s OFFSET %s", params + [pg["per"], pg["offset"]])
    nases = q("SELECT ra.nasipaddress AS ip, COALESCE(nas.shortname, ra.nasipaddress) AS name, COUNT(*) AS c "
              "FROM radacct ra LEFT JOIN nas ON nas.nasname = ra.nasipaddress WHERE ra.acctstoptime IS NULL" + sc +
              " GROUP BY ra.nasipaddress, nas.shortname ORDER BY c DESC", sp)       # only routers their customers use
    keep = {k: v for k, v in request.args.items() if k != "page"}
    return render_template("online.html", rows=rows, pg=pg, nases=nases, keep=keep)


@app.route("/online/disconnect", methods=["POST"])
def online_disconnect():
    back = safe_next(request.form.get("next")) or url_for("online")
    sc, sp = _online_scope()
    sess = q("SELECT * FROM radacct ra WHERE ra.radacctid = %s AND ra.acctstoptime IS NULL" + sc,
             [request.form.get("id", "0")] + sp, one=True)       # someone else's customer: as if it had ended
    if not sess:
        flash("That session has already ended.", "warn")
        return redirect(back)
    secret = nas_secrets().get(sess["nasipaddress"])
    if not secret:
        ok, msg = False, "Router %s is not in the NAS list, so there is no shared secret to use." % sess["nasipaddress"]
    else:
        ok, msg = radius.disconnect_session(sess["nasipaddress"], secret, cfg()["coa_port"], sess["username"],
                                            sess["acctsessionid"], sess["framedipaddress"])
    radius.log_coa(get_db().cursor(), sess["username"], sess["nasipaddress"], ok, msg, g.me["username"], cfg()["coa_log"])
    if ok:
        audit("disconnected", sess["username"])
        flash("%s was disconnected." % sess["username"], "success")
    elif request.form.get("force") == "1" and g.me["role"] == "admin":
        x("UPDATE radacct SET acctstoptime = NOW(), acctterminatecause = 'Admin-Reset' "
          "WHERE radacctid = %s AND acctstoptime IS NULL", (sess["radacctid"],))
        audit("session_cleared", sess["username"], msg)
        flash("Session removed from the list. (%s)" % msg, "warn")
    else:
        flash("Could not disconnect %s: %s" % (sess["username"], msg), "error")
    commit()
    return redirect(back)


# ====================================================================
#  plans
# ====================================================================
@app.route("/plans/<int:pid>/delete", methods=["POST"])
def plan_delete(pid):
    plan = q("SELECT * FROM plans WHERE id = %s", (pid,), one=True) or abort(404)
    used = q("SELECT COUNT(*) AS c FROM subscribers WHERE plan_id = %s", (pid,), one=True)["c"]
    if used:
        flash("%d subscriber(s) still use %s. Move them to another plan first." % (used, plan["label"]), "error")
        return redirect(safe_next(request.form.get("next")) or url_for("plans"))
    with get_db().cursor() as cur:
        radius.remove_plan(cur, plan["name"])
    x("DELETE FROM plan_fees WHERE plan_id = %s", (pid,))
    x("DELETE FROM user_plans WHERE plan_id = %s", (pid,))
    x("DELETE FROM plans WHERE id = %s", (pid,))
    audit("plan_deleted", plan["name"])
    commit()
    flash("Plan %s deleted." % plan["label"], "success")
    return redirect(safe_next(request.form.get("next")) or url_for("plans"))


# ====================================================================
#  NAS / routers
# ====================================================================
def reload_radius():
    """("ok" | "check" | "fail", message): see radius.restart_freeradius."""
    return radius.restart_freeradius()


# ====================================================================
#  logs, reports
# ====================================================================
@app.route("/logs")
def logs():
    """Logs > Panel activity. The login log moved to Logs > RADIUS logins (mod_radlog); old links still lead there."""
    if request.args.get("tab") != "activity":
        if core.can_fn("log.login"):
            return redirect(url_for("radius_logins", **{k: v for k, v in request.args.items() if k in ("q", "result")}))
        if core.can_fn("log.act"):
            return redirect(url_for("logs", tab="activity"))
        abort(403)
    if not core.can_fn("log.act"):           # Activity Logs and Login Logs each have their own Module tick
        abort(403)
    try:
        page = max(int(request.args.get("page", 1)), 1)
    except ValueError:
        page = 1
    per, text = 50, request.args.get("q", "").strip()
    if text:
        rows = q("SELECT * FROM audit_log WHERE admin LIKE %s OR target LIKE %s OR action LIKE %s "
                 "ORDER BY id DESC LIMIT %s OFFSET %s", [text + "%"] * 3 + [per + 1, (page - 1) * per])
    else:
        rows = q("SELECT * FROM audit_log ORDER BY id DESC LIMIT %s OFFSET %s", (per + 1, (page - 1) * per))
    has_next = len(rows) > per
    keep = {k: v for k, v in request.args.items() if k != "page"}
    return render_template("logs.html", rows=rows[:per], page=page, has_next=has_next, keep=keep)




# ====================================================================
#  tools, settings, admins
# ====================================================================


def web_server_unit():
    """The web server in front of the panel: install.sh sets up Caddy (HTTPS); older or hand-made servers may use
    nginx. Show the one that is running, else Caddy."""
    for unit in ("caddy", "nginx"):
        if service_state(unit) == "active":
            return unit
    return "caddy"


RADIUS_LOGS = ("/var/log/freeradius/radius.log", "/var/log/freeradius/radius.log.1")


def radius_log(lines=80):
    """(text, file) of the newest non-empty FreeRADIUS log. FreeRADIUS only writes start-ups, warnings and errors
    there (logins go to the radpostauth table), and logrotate empties the file, so it is often blank."""
    first_error = None
    for path in RADIUS_LOGS:
        text = tail(path, lines)
        if text.startswith("Cannot read "):
            first_error = first_error or text
            continue
        if text.strip():
            return text, path
    return (first_error or ""), RADIUS_LOGS[0]


def tail(path, lines=80):
    try:
        with open(path, errors="replace") as fh:
            return "".join(deque(fh, maxlen=lines))
    except OSError as exc:
        return "Cannot read %s (%s)" % (path, exc.strerror)


@app.route("/tools", methods=["GET", "POST"])
def tools():
    result = None
    if request.method == "POST":
        user, pw = request.form.get("username", "").strip(), request.form.get("password", "")
        if not user or not pw:
            flash("Enter a username and password to test.", "warn")
        else:
            ok, out = radius.test_login(user, pw, os.environ.get("RADIUS_LOCAL_SECRET", ""))
            result = {"ok": ok, "output": out, "user": user}
    services = [(label, svc, service_state(svc)) for label, svc in
                (("RADIUS server", "freeradius"), ("Database", "mariadb"), ("Web server", web_server_unit()),
                 ("This panel", "isp-panel"), ("Maintenance timer", "isp-panel-maint.timer"))]
    log, log_file = radius_log()
    # every login the RADIUS server answered (FreeRADIUS writes these to the database, not to its log file)
    sql = "SELECT p.authdate, p.username, p.reply, p.reason, p.nas_ip FROM radpostauth p"
    names = core.my_downline()
    if names is None:
        logins = q(sql + " ORDER BY p.id DESC LIMIT 30")
    elif names:         # a seller: only their downline's customers
        logins = q(sql + " JOIN subscribers s ON s.username = p.username WHERE s.created_by IN (%s) ORDER BY p.id DESC LIMIT 30"
                   % ",".join(["%s"] * len(names)), list(names))
    else:
        logins = []
    return render_template("tools.html", result=result, services=services, log=log, log_file=log_file,
                           logins=logins, server=server_info())


@app.route("/tools/reload", methods=["POST"])
@admin_required
def tools_reload():
    st, msg = reload_radius()
    audit("radius_reload", detail=msg)
    commit()
    if st == "ok":
        flash("FreeRADIUS restarted.", "success")
    elif st == "check":
        flash("Not restarted: FreeRADIUS would not start with its current settings (%s). Nothing was stopped. "
              "Fix this first; sudo freeradius -XC on the server shows the details." % msg, "error")
    else:
        flash("Restart failed: %s" % (msg or "unknown error"), "error")
    return redirect(url_for("tools"))


import mod_people  # noqa: E402,F401  (each module registers its pages with core.route)
import mod_accounting  # noqa: E402,F401
import mod_inventory  # noqa: E402,F401
import mod_network  # noqa: E402,F401
import mod_tickets  # noqa: E402,F401
import mod_messages  # noqa: E402,F401
import mod_notify  # noqa: E402,F401
import mod_coa  # noqa: E402,F401
import mod_bksms  # noqa: E402,F401
import mod_settings  # noqa: E402,F401
import mod_notes  # noqa: E402,F401
import mod_documents  # noqa: E402,F401
import mod_reports  # noqa: E402,F401
import mod_policy  # noqa: E402,F401
import mod_subs  # noqa: E402,F401
import mod_plans  # noqa: E402,F401
import mod_nas  # noqa: E402,F401
import mod_olt  # noqa: E402,F401
import mod_subview  # noqa: E402,F401
import mod_notices  # noqa: E402,F401
import mod_backup  # noqa: E402,F401
import mod_diag  # noqa: E402,F401
import mod_topup  # noqa: E402,F401
import mod_portal  # noqa: E402,F401
import mod_ledger  # noqa: E402,F401
import mod_bkash_report  # noqa: E402,F401
import mod_btrc  # noqa: E402,F401
import mod_noc  # noqa: E402,F401
import mod_radlog  # noqa: E402,F401
import mod_expired  # noqa: E402,F401
import mod_pwa  # noqa: E402,F401
import mod_field  # noqa: E402,F401
import mod_ops  # noqa: E402,F401
import mod_support  # noqa: E402,F401
import mod_staffpush  # noqa: E402,F401
import mod_extras  # noqa: E402,F401
import mod_collect  # noqa: E402,F401
import mod_baki  # noqa: E402,F401
import mod_pontraffic  # noqa: E402,F401
import mod_alarms  # noqa: E402,F401
import mod_bulkjobs  # noqa: E402,F401

core.attach(app)


@app.after_request
def _permissions_policy(resp):
    """Say plainly which phone features the panel's own pages may ask for: location (Use my location, the map) and
    the camera (job photos, profile pictures). Nothing else, and never for frames from other sites. The panel is
    never framed by another site (SAMEORIGIN), and browsers must not sniff a response's type (nosniff). A strict
    Content-Security-Policy is not set here yet: 357 inline styles and 82 inline scripts would break under one,
    so that waits for the de-inline work."""
    resp.headers.setdefault("Permissions-Policy", "geolocation=(self), camera=(self), microphone=(), payment=()")
    resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    return resp

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=8000, debug=False)
