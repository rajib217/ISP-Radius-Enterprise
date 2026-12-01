"""SNMPv3 checks for panel/snmplib.py. No database needed: python3 tests/test_snmpv3.py

1. Key localization against the RFC 3414 A.3 test vectors.
2. The panel's client against a small SNMPv3 agent run here (GET, walk, wrong key, unknown user, clock re-sync).
3. When net-snmp's snmpget / snmpwalk are installed: those real tools against the same agent, which proves the
   digests and the AES / DES encryption match another implementation, not just our own.
"""
import os
import shutil
import socket
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "panel"))
import snmplib  # noqa: E402
from snmplib import _int, _oid, _read, _tlv, _binds, _pdu  # noqa: E402

FAILED = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else "  " + str(detail)))
    if not ok:
        FAILED.append(name)


# ---------------------------------------------------------------- 1. RFC 3414 A.3 test vectors
_engine = bytes.fromhex("000000000000000000000002")
check("RFC 3414 A.3.1 MD5 key", snmplib.localize_key("maplesyrup", _engine, "MD5").hex()
      == "526f5eed9fcce26f8964c2930787d82b")
check("RFC 3414 A.3.2 SHA key", snmplib.localize_key("maplesyrup", _engine, "SHA").hex()
      == "6695febc9288e36282235fc7151f128497b38f3f")


# ---------------------------------------------------------------- 2. a small SNMPv3 agent
SYS = {(1, 3, 6, 1, 2, 1, 1, 1, 0): b"CI OLT MA5800-X7", (1, 3, 6, 1, 2, 1, 1, 3, 0): None,
       (1, 3, 6, 1, 2, 1, 1, 5, 0): b"ci-olt-v3"}
ONU = {(1, 3, 6, 1, 4, 1, 2011, 6, 128, 1, 1, 2, 46, 1, 15, 4194304000, n): n % 3 + 1 for n in range(1, 41)}


class Agent(threading.Thread):
    def __init__(self, user, auth, auth_key, priv, priv_key, clock_in_discovery=True):
        super().__init__(daemon=True)
        self.user, self.auth, self.priv = user.encode(), auth, priv
        self.engine = b"\x80\x00\x1f\x88\x04" + b"ci-olt"
        self.boots, self.t0 = 7, time.monotonic() - 1000
        self.ak = snmplib.localize_key(auth_key, self.engine, auth) if auth else b""
        self.pk = snmplib.localize_key(priv_key, self.engine, auth) if priv else b""
        self.clock_in_discovery = clock_in_discovery
        self.salt = 99
        self.mib = dict(ONU)
        self.mib.update(SYS)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.seen_levels = set()

    def now(self):
        return int(time.monotonic() - self.t0)

    def value(self, oid):
        v = self.mib[oid]
        if oid == (1, 3, 6, 1, 2, 1, 1, 3, 0):
            return _tlv(0x43, (self.now() * 100).to_bytes(4, "big"))
        return _tlv(0x04, v) if isinstance(v, bytes) else _int(v)

    def report(self, addr, msgid, reqid, oid, signed=False):
        pdu = _tlv(0xA8, _int(reqid) + _int(0) + _int(0) +
                   _tlv(0x30, _tlv(0x30, _oid(snmplib.parse_oid(oid)) + _tlv(0x41, b"\x01"))))
        scoped = _tlv(0x30, _tlv(0x04, self.engine) + _tlv(0x04, b"") + pdu)
        boots, now = (self.boots, self.now()) if (self.clock_in_discovery or signed) else (0, 0)
        msg = snmplib.v3_pack(msgid, 1 if signed else 0, self.engine, boots, now, self.user if signed else b"",
                              scoped, self.auth, self.ak)
        self.sock.sendto(msg, addr)

    def answer(self, ptag, a, b, binds):
        out = []
        keys = sorted(self.mib)
        if ptag == 0xA0:
            for oid, _, _ in binds:
                out.append(_oid(oid) + (self.value(oid) if oid in self.mib else b"\x80\x00"))
        else:                                     # GETNEXT / GETBULK
            reps = 1 if ptag == 0xA1 else max(b, 1)
            for oid, _, _ in binds:
                nxt = [k for k in keys if k > oid][:reps]
                for k in nxt:
                    out.append(_oid(k) + self.value(k))
                if len(nxt) < reps:
                    out.append(_oid(nxt[-1] if nxt else oid) + b"\x82\x00")
        return b"".join(_tlv(0x30, x) for x in out)

    def run(self):
        while True:
            try:
                pkt, addr = self.sock.recvfrom(65535)
            except OSError:
                return
            try:
                self.handle(pkt, addr)
            except Exception as exc:              # a broken packet must not stop the agent
                print("agent: %r" % exc)

    def handle(self, pkt, addr):
        info = snmplib.v3_unpack(pkt)
        data = info["data"]
        if not info["encrypted"]:
            _, _, p = _read(data, 0)
            _, _, p = _read(data, p)
            _, pdu, _ = _read(data, p)
            reqid = _binds(pdu)[0]
        else:
            reqid = 0
        if not info["engine"]:
            return self.report(addr, info["msgid"], reqid, "1.3.6.1.6.3.15.1.1.4.0")
        if info["user"] != self.user:
            return self.report(addr, info["msgid"], reqid, "1.3.6.1.6.3.15.1.1.3.0")
        flags = info["flags"] & 3
        self.seen_levels.add(flags)
        if self.auth and not flags & 1:
            return self.report(addr, info["msgid"], reqid, "1.3.6.1.6.3.15.1.1.1.0")
        if flags & 1 and not snmplib.v3_verify(pkt, info, self.auth, self.ak):
            return self.report(addr, info["msgid"], reqid, "1.3.6.1.6.3.15.1.1.5.0")
        if flags & 1 and (info["boots"] != self.boots or abs(info["time"] - self.now()) > 150):
            return self.report(addr, info["msgid"], reqid, "1.3.6.1.6.3.15.1.1.2.0", signed=True)
        if info["encrypted"]:
            try:
                plain = snmplib.decrypt_scoped(self.priv, self.pk, info["boots"], info["time"], info["priv_params"],
                                               data)
                _, data, _ = _read(plain, 0)
                _read(data, 0)
            except (snmplib.SnmpError, IndexError, ValueError):
                return self.report(addr, info["msgid"], reqid, "1.3.6.1.6.3.15.1.1.6.0")
        _, _, p = _read(data, 0)
        _, _, p = _read(data, p)
        ptag, pdu, p = _read(data, p)
        _, _, p2 = _read(pdu, 0)
        _, a, p2 = _read(pdu, p2)
        _, b, _ = _read(pdu, p2)
        reqid, _, binds = _binds(pdu)
        body = self.answer(ptag, int.from_bytes(a, "big"), int.from_bytes(b, "big"), binds)
        resp = _tlv(0xA2, _int(reqid) + _int(0) + _int(0) + _tlv(0x30, body))
        scoped = _tlv(0x30, _tlv(0x04, self.engine) + _tlv(0x04, b"") + resp)
        self.salt += 1
        msg = snmplib.v3_pack(info["msgid"], flags, self.engine, self.boots, self.now(), self.user, scoped,
                              self.auth, self.ak, self.priv, self.pk, self.salt)
        self.sock.sendto(msg, addr)


def client(agent, **kw):
    v3 = {"user": "ciuser", "level": "authPriv", "auth": agent.auth or "SHA", "auth_key": "ci-auth-key-1",
          "priv": agent.priv or "AES", "priv_key": "ci-priv-key-1"}
    if not agent.auth:
        v3["level"] = "noAuthNoPriv"
    elif not agent.priv:
        v3["level"] = "authNoPriv"
    v3.update(kw)
    return snmplib.Snmp("127.0.0.1", "", "v3", agent.port, timeout=1, retries=1, v3=v3)


COMBOS = [("SHA", "AES"), ("MD5", "DES"), ("SHA256", "AES"), ("SHA", "DES"), ("MD5", None), (None, None)]
for auth, priv in COMBOS:
    label = "%s/%s" % (auth or "noAuth", priv or "noPriv")
    ag = Agent("ciuser", auth, "ci-auth-key-1", priv, "ci-priv-key-1")
    ag.start()
    c = client(ag)
    try:
        name = c.get("1.3.6.1.2.1.1.5.0")
        rows = list(c.walk("1.3.6.1.4.1.2011.6.128.1.1.2.46.1.15"))
        check("v3 %s: GET sysName" % label, name == b"ci-olt-v3", name)
        check("v3 %s: walk of 40 ONU rows" % label, len(rows) == 40 and rows[0][1] == 2, (len(rows), rows[:1]))
        want = (1 if auth else 0) | (2 if priv else 0)
        check("v3 %s: requests used that security level" % label, ag.seen_levels == {want}, ag.seen_levels)
    except snmplib.SnmpError as exc:
        check("v3 %s works" % label, False, exc)
    finally:
        c.close()


def refused(agent, want, **kw):
    c = client(agent, **kw)
    try:
        c.get("1.3.6.1.2.1.1.5.0")
        return False, "no error"
    except snmplib.SnmpError as exc:
        return want.lower() in str(exc).lower(), str(exc)
    finally:
        c.close()


ag = Agent("ciuser", "SHA", "ci-auth-key-1", "AES", "ci-priv-key-1")
ag.start()
check("v3: wrong auth key is reported plainly", *refused(ag, "authentication key", auth_key="not-the-key"))
check("v3: unknown user is reported plainly", *refused(ag, "user name", user="nobody"))
check("v3: wrong privacy key is reported plainly", *refused(ag, "privacy", priv_key="not-the-key"))
check("v3: wrong auth protocol is reported plainly", *refused(ag, "authentication", auth="MD5"))

late = Agent("ciuser", "SHA", "ci-auth-key-1", "AES", "ci-priv-key-1", clock_in_discovery=False)
late.start()
c = client(late)
try:
    check("v3: re-syncs the clock when discovery gave none", c.get("1.3.6.1.2.1.1.5.0") == b"ci-olt-v3")
except snmplib.SnmpError as exc:
    check("v3: re-syncs the clock when discovery gave none", False, exc)
finally:
    c.close()

for bad, want in (({"user": ""}, "user name"), ({"auth_key": "short"}, "8 to 64"), ({"priv": "3DES"}, "AES or DES"),
                  ({"level": "x"}, "security level")):
    v3 = {"user": "u", "level": "authPriv", "auth": "SHA", "auth_key": "12345678", "priv": "AES",
          "priv_key": "12345678"}
    v3.update(bad)
    try:
        snmplib.check_v3(v3)
        check("v3 settings check: %s" % want, False, "accepted")
    except snmplib.SnmpError as exc:
        check("v3 settings check: %s" % want, want in str(exc), exc)

try:                                              # v1 / v2c still build the same packets as before
    pkt = snmplib._build("v2c", "public", 0xA0, 5, 0, 0, [(1, 3, 6, 1, 2, 1, 1, 5, 0)])
    check("v2c packet unchanged", pkt.hex() == "302602010104067075626c6963a019020105020100020100300e300c"
          "06082b060102010105000500", pkt.hex())
except Exception as exc:
    check("v2c packet unchanged", False, exc)


# ---------------------------------------------------------------- 3. net-snmp against the same agent
if shutil.which("snmpget"):
    NET = {"SHA": "SHA", "MD5": "MD5", "SHA256": "SHA-256"}
    for auth, priv in COMBOS[:4]:
        label = "%s/%s" % (auth, priv)
        ag = Agent("ciuser", auth, "ci-auth-key-1", priv, "ci-priv-key-1")
        ag.start()
        base = ["-v3", "-l", "authPriv", "-u", "ciuser", "-a", NET[auth], "-A", "ci-auth-key-1", "-x", priv,
                "-X", "ci-priv-key-1", "-r", "1", "-t", "2", "-On", "127.0.0.1:%d" % ag.port]
        r = subprocess.run(["snmpget"] + base + ["1.3.6.1.2.1.1.5.0"], capture_output=True, text=True)
        if "Invalid" in r.stderr and ("privacy" in r.stderr.lower() or "authentication" in r.stderr.lower()):
            print("SKIP net-snmp %s: this net-snmp build lacks it (%s)" % (label, r.stderr.strip()))
            continue
        check("net-snmp snmpget %s against our agent" % label, "ci-olt-v3" in r.stdout, r.stdout + r.stderr)
        r = subprocess.run(["snmpwalk"] + base + ["1.3.6.1.4.1.2011.6.128.1.1.2.46.1.15"], capture_output=True,
                           text=True)
        check("net-snmp snmpwalk %s: 40 rows" % label, r.stdout.count("INTEGER") == 40, r.stdout[-300:] + r.stderr)
else:
    print("SKIP net-snmp checks: snmpget is not installed")

if FAILED:
    print("== %d SNMPv3 check(s) failed" % len(FAILED))
    sys.exit(1)
print("== all SNMPv3 checks hold")
