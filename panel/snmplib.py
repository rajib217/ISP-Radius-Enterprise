"""A small SNMP v1 / v2c / v3 client (GET, GETNEXT, GETBULK, walk).

v1 and v2c need nothing outside the standard library. v3 (user-based security: MD5 / SHA / SHA-256 authentication,
AES-128 / DES privacy) uses python3-cryptography, which install.sh already installs.
Values come back as Python ints or strings.
"""
import hashlib
import hmac
import os
import socket
import time


class SnmpError(Exception):
    pass


# ----------------------------------------------------------------- BER encoding
def _len(n):
    if n < 128:
        return bytes([n])
    b = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(b)]) + b


def _tlv(tag, body):
    return bytes([tag]) + _len(len(body)) + body


def _int(v):
    n = max((v.bit_length() + 8) // 8, 1)
    return _tlv(0x02, v.to_bytes(n, "big", signed=True))


def _oid(arcs):
    arcs = list(arcs)
    if len(arcs) < 2:
        raise SnmpError("OID too short")
    out = bytearray([40 * arcs[0] + arcs[1]])
    for a in arcs[2:]:
        chunk = [a & 0x7F]
        a >>= 7
        while a:
            chunk.append(0x80 | (a & 0x7F))
            a >>= 7
        out += bytes(reversed(chunk))
    return _tlv(0x06, bytes(out))


def parse_oid(text):
    try:
        arcs = tuple(int(p) for p in str(text).strip().strip(".").split("."))
    except ValueError:
        raise SnmpError("Not a valid OID: %r" % text)
    if len(arcs) < 2 or arcs[0] > 2:
        raise SnmpError("Not a valid OID: %r" % text)
    return arcs


def fmt_oid(arcs):
    return ".".join(str(a) for a in arcs)


# ----------------------------------------------------------------- BER decoding
def _read(buf, pos):
    tag = buf[pos]
    ln = buf[pos + 1]
    pos += 2
    if ln & 0x80:
        k = ln & 0x7F
        ln = int.from_bytes(buf[pos:pos + k], "big")
        pos += k
    if pos + ln > len(buf):
        raise SnmpError("Truncated SNMP reply")
    return tag, buf[pos:pos + ln], pos + ln


def _decode_oid(body):
    if not body:
        return ()
    arcs = [body[0] // 40, body[0] % 40]
    v = 0
    for b in body[1:]:
        v = (v << 7) | (b & 0x7F)
        if not b & 0x80:
            arcs.append(v)
            v = 0
    return tuple(arcs)


def _decode_value(tag, body):
    if tag == 0x02:
        return int.from_bytes(body, "big", signed=True)
    if tag in (0x41, 0x42, 0x43, 0x46):
        return int.from_bytes(body, "big")
    if tag == 0x04 or tag == 0x44:
        return body
    if tag == 0x05:
        return None
    if tag == 0x06:
        return fmt_oid(_decode_oid(body))
    if tag == 0x40 and len(body) == 4:
        return ".".join(str(b) for b in body)
    if tag in (0x80, 0x81):
        return "NOSUCH"
    if tag == 0x82:
        return "END"
    return body


def _pdu(pdu_tag, reqid, a, b, oids):
    binds = b"".join(_tlv(0x30, _oid(o) + b"\x05\x00") for o in oids)
    return _tlv(pdu_tag, _int(reqid) + _int(a) + _int(b) + _tlv(0x30, binds))


def _build(version, community, pdu_tag, reqid, a, b, oids):
    return _tlv(0x30, _int(0 if version == "v1" else 1) + _tlv(0x04, community.encode())
                + _pdu(pdu_tag, reqid, a, b, oids))


def _binds(pdu):
    """(request id, error status, [(oid, tag, value)]) of a PDU body."""
    pos = 0
    _, rid, pos = _read(pdu, pos)
    _, status, pos = _read(pdu, pos)
    _, _, pos = _read(pdu, pos)                   # error index
    _, vb, _ = _read(pdu, pos)
    out, pos = [], 0
    while pos < len(vb):
        _, bind, pos = _read(vb, pos)
        t, o, p2 = _read(bind, 0)
        t2, v, _ = _read(bind, p2)
        out.append((_decode_oid(o), t2, _decode_value(t2, v)))
    return int.from_bytes(rid, "big", signed=True), int.from_bytes(status, "big"), out


def _parse(packet, reqid):
    tag, body, _ = _read(packet, 0)
    if tag != 0x30:
        raise SnmpError("Not an SNMP reply")
    pos = 0
    _, _, pos = _read(body, pos)                  # version
    _, _, pos = _read(body, pos)                  # community
    ptag, pdu, _ = _read(body, pos)
    if ptag != 0xA2:
        raise SnmpError("Unexpected SNMP packet type")
    rid, status, out = _binds(pdu)
    if rid != reqid:
        return None                               # an old, late reply
    return status, out


# ----------------------------------------------------------------- SNMPv3 (RFC 3412 / 3414 / 3826 / 7860)
# User-based security: HMAC-MD5-96, HMAC-SHA-96 or HMAC-SHA-256-192 authentication, DES-CBC or AES-128-CFB privacy.
# The keys are the passwords localized to the OLT's engine id; the crypto comes from python3-cryptography.
AUTH = {"MD5": (hashlib.md5, 12), "SHA": (hashlib.sha1, 12), "SHA256": (hashlib.sha256, 24)}
PRIV = ("AES", "DES")
LEVELS = ("noAuthNoPriv", "authNoPriv", "authPriv")
_REPORTS = {
    "1.3.6.1.6.3.15.1.1.1.0": "The OLT does not allow this security level for the SNMPv3 user.",
    "1.3.6.1.6.3.15.1.1.3.0": "The OLT does not know this SNMPv3 user name.",
    "1.3.6.1.6.3.15.1.1.5.0": "Wrong SNMPv3 authentication key or authentication protocol.",
    "1.3.6.1.6.3.15.1.1.6.0": "The OLT could not decrypt the request. Check the privacy key and protocol (AES / DES).",
}
_NOT_IN_TIME, _UNKNOWN_ENGINE = "1.3.6.1.6.3.15.1.1.2.0", "1.3.6.1.6.3.15.1.1.4.0"


def localize_key(password, engine_id, auth):
    """RFC 3414 A.2: hash 1 MB of the repeated password, then bind the result to the engine id."""
    h = AUTH[auth][0]
    pw = password.encode() if isinstance(password, str) else password
    if not pw:
        raise SnmpError("The SNMPv3 key is empty.")
    ku = h((pw * (1048576 // len(pw) + 1))[:1048576]).digest()
    return h(ku + engine_id + ku).digest()


def _cipher(priv, key, iv):
    from cryptography.hazmat.primitives.ciphers import Cipher, modes
    if priv == "AES":
        from cryptography.hazmat.primitives.ciphers.algorithms import AES
        try:                                        # cryptography 47+ moved CFB with the old ciphers
            from cryptography.hazmat.decrepit.ciphers.modes import CFB
        except ImportError:
            CFB = modes.CFB
        return Cipher(AES(key[:16]), CFB(iv))
    try:                                            # cryptography 43+ moved Triple DES with the old ciphers
        from cryptography.hazmat.decrepit.ciphers.algorithms import TripleDES
    except ImportError:
        from cryptography.hazmat.primitives.ciphers.algorithms import TripleDES
    return Cipher(TripleDES(key[:8] * 3), modes.CBC(iv))   # the same key three times makes Triple DES plain DES


def encrypt_scoped(priv, key, boots, etime, salt, plain):
    """Encrypt a scoped PDU. Returns (cipher text, privacy parameters)."""
    if priv == "AES":
        params = (salt & 0xFFFFFFFFFFFFFFFF).to_bytes(8, "big")
        iv = boots.to_bytes(4, "big") + etime.to_bytes(4, "big") + params
    else:
        params = boots.to_bytes(4, "big") + (salt & 0xFFFFFFFF).to_bytes(4, "big")
        iv = bytes(a ^ b for a, b in zip(key[8:16], params))
        plain += b"\x00" * (-len(plain) % 8)
    enc = _cipher(priv, key, iv).encryptor()
    return enc.update(plain) + enc.finalize(), params


def decrypt_scoped(priv, key, boots, etime, params, data):
    if len(params) != 8 or (priv == "DES" and len(data) % 8):
        raise SnmpError("Bad SNMPv3 privacy parameters.")
    if priv == "AES":
        iv = boots.to_bytes(4, "big") + etime.to_bytes(4, "big") + params
    else:
        iv = bytes(a ^ b for a, b in zip(key[8:16], params))
    dec = _cipher(priv, key, iv).decryptor()
    return dec.update(data) + dec.finalize()


def v3_pack(msgid, flags, engine, boots, etime, user, scoped, auth=None, auth_key=b"", priv=None, priv_key=b"",
            salt=0):
    """A whole SNMPv3 message. flags: 1 = authenticated, 2 = encrypted, 4 = reportable."""
    data, priv_params = scoped, b""
    if flags & 2:
        cipher, priv_params = encrypt_scoped(priv, priv_key, boots, etime, salt, scoped)
        data = _tlv(0x04, cipher)
    alen = AUTH[auth][1] if flags & 1 else 0
    head = _int(3) + _tlv(0x30, _int(msgid) + _int(65507) + _tlv(0x04, bytes([flags])) + _int(3))

    def build(auth_params):
        sec = _tlv(0x30, _tlv(0x04, engine) + _int(boots) + _int(etime) + _tlv(0x04, user)
                   + _tlv(0x04, auth_params) + _tlv(0x04, priv_params))
        return _tlv(0x30, head + _tlv(0x04, sec) + data)

    msg = build(b"\x00" * alen)
    if alen:                                      # the digest has the placeholder's length, so nothing moves
        msg = build(hmac.new(auth_key, msg, AUTH[auth][0]).digest()[:alen])
    return msg


def v3_unpack(packet):
    """The parts of an SNMPv3 message. `data` is the scoped PDU body, or the cipher text when `encrypted`."""
    tag, body, _ = _read(packet, 0)
    if tag != 0x30:
        raise SnmpError("Not an SNMP reply")
    _, ver, pos = _read(body, 0)
    if int.from_bytes(ver, "big") != 3:
        raise SnmpError("Not an SNMPv3 reply")
    _, glob, pos = _read(body, pos)
    _, sec, pos = _read(body, pos)
    dtag, data, _ = _read(body, pos)
    _, msgid, p = _read(glob, 0)
    _, _, p = _read(glob, p)                      # max size
    _, flags, p = _read(glob, p)
    _, sp, _ = _read(sec, 0)
    parts, p = [], 0
    while p < len(sp):
        _, v, p = _read(sp, p)
        parts.append(v)
    if len(parts) != 6:
        raise SnmpError("Bad SNMPv3 security parameters")
    return {"msgid": int.from_bytes(msgid, "big"), "flags": flags[0] if flags else 0, "engine": parts[0],
            "boots": int.from_bytes(parts[1], "big"), "time": int.from_bytes(parts[2], "big"), "user": parts[3],
            "auth_params": parts[4], "priv_params": parts[5], "data": data, "encrypted": dtag == 0x04}


def v3_verify(packet, info, auth, auth_key):
    """True when the message digest matches (the digest field zeroed, as it was when it was computed)."""
    ap, (h, alen) = info["auth_params"], AUTH[auth]
    if len(ap) != alen:
        return False
    at = packet.find(_tlv(0x04, ap))
    if at < 0:
        return False
    zeroed = packet[:at + 2] + b"\x00" * alen + packet[at + 2 + alen:]
    return hmac.compare_digest(hmac.new(auth_key, zeroed, h).digest()[:alen], ap)


def check_v3(v3):
    """Raise SnmpError with a plain message when the SNMPv3 settings cannot work."""
    if not v3 or not 1 <= len(v3.get("user") or "") <= 32:
        raise SnmpError("Enter the SNMPv3 user name (up to 32 characters).")
    if v3.get("level") not in LEVELS:
        raise SnmpError("Choose the SNMPv3 security level.")
    if v3["level"] != "noAuthNoPriv":
        if v3.get("auth") not in AUTH:
            raise SnmpError("Choose the SNMPv3 authentication protocol.")
        if not 8 <= len(v3.get("auth_key") or "") <= 64:
            raise SnmpError("The SNMPv3 authentication key must be 8 to 64 characters.")
    if v3["level"] == "authPriv":
        if v3.get("priv") not in PRIV:
            raise SnmpError("Choose the SNMPv3 privacy protocol (AES or DES).")
        if not 8 <= len(v3.get("priv_key") or "") <= 64:
            raise SnmpError("The SNMPv3 privacy key must be 8 to 64 characters.")


class Snmp:
    def __init__(self, host, community="public", version="v2c", port=161, timeout=5, retries=3, v3=None):
        if version not in ("v1", "v2c", "v3"):
            raise SnmpError("Only SNMP v1, v2c and v3 are supported.")
        self.host, self.community, self.version = host, community or "", version
        self.port, self.timeout, self.retries = int(port), max(float(timeout), 0.5), max(int(retries), 0)
        self.sock = None
        if version == "v3":
            check_v3(v3)
            self.v3 = dict(v3)
            self.auth = v3["auth"] if v3["level"] != "noAuthNoPriv" else None
            self.priv = v3["priv"] if v3["level"] == "authPriv" else None
            self._engine, self._keys, self._synced = None, None, False
            self._boots = self._etime = 0
            self._etime_at = time.monotonic()
            self._salt = int.from_bytes(os.urandom(8), "big")

    def close(self):
        if self.sock:
            self.sock.close()
            self.sock = None

    def _exchange(self, packet, parse):
        """Send a packet and return parse(reply) for the first reply parse accepts (it returns None for others)."""
        if self.sock is None:
            try:
                info = socket.getaddrinfo(self.host, self.port, 0, socket.SOCK_DGRAM)[0]
                self.sock = socket.socket(info[0], socket.SOCK_DGRAM)
                self.sock.connect(info[4])
            except OSError as exc:
                raise SnmpError("Cannot reach %s: %s" % (self.host, exc))
        for _ in range(self.retries + 1):
            try:
                self.sock.send(packet)
                self.sock.settimeout(self.timeout)
                end = time.time() + self.timeout
                while True:
                    reply = parse(self.sock.recv(65535))
                    if reply is not None:
                        return reply
                    if time.time() > end:
                        break
            except socket.timeout:
                continue
            except ConnectionRefusedError:
                raise SnmpError("%s:%d refused the connection. Check the SNMP port and any firewall." % (self.host, self.port))
            except (OSError, IndexError, ValueError) as exc:
                raise SnmpError("SNMP error: %s" % exc)
        if self.version == "v3":
            raise SnmpError("No answer from %s:%d. Check the IP, the SNMP port, the SNMPv3 user and keys and that "
                            "SNMP is enabled on the OLT." % (self.host, self.port))
        raise SnmpError("No answer from %s:%d. Check the IP, the SNMP port, the community and that SNMP is enabled "
                        "on the OLT." % (self.host, self.port))

    def _ask(self, pdu_tag, a, b, oids):
        if self.version == "v3":
            return self._ask_v3(pdu_tag, a, b, oids)
        reqid = int.from_bytes(os.urandom(3), "big")
        packet = _build(self.version, self.community, pdu_tag, reqid, a, b, oids)
        return self._exchange(packet, lambda p: _parse(p, reqid))

    # ---- SNMPv3
    def _ids(self):
        return int.from_bytes(os.urandom(3), "big"), int.from_bytes(os.urandom(3), "big")

    def _clock(self, info):
        self._boots, self._etime, self._etime_at = info["boots"], info["time"], time.monotonic()

    def _discover(self):
        """Learn the OLT's engine id (and usually its clock) from the report it sends to an empty request."""
        reqid, msgid = self._ids()
        scoped = _tlv(0x30, _tlv(0x04, b"") + _tlv(0x04, b"") + _pdu(0xA0, reqid, 0, 0, []))
        packet = v3_pack(msgid, 4, b"", 0, 0, b"", scoped)

        def parse(p):
            info = v3_unpack(p)
            return info if info["msgid"] == msgid else None
        info = self._exchange(packet, parse)
        if not info["engine"]:
            raise SnmpError("The OLT did not send its SNMPv3 engine id.")
        self._engine, self._keys = info["engine"], None
        self._clock(info)

    def _key_pair(self):
        if self._keys is None:
            ak = pk = b""
            if self.auth:
                ak = localize_key(self.v3["auth_key"], self._engine, self.auth)
            if self.priv:
                pk = localize_key(self.v3["priv_key"], self._engine, self.auth)
            self._keys = (ak, pk)
        return self._keys

    def _ask_v3(self, pdu_tag, a, b, oids):
        for _ in range(4):
            if self._engine is None:
                self._discover()
            reqid, msgid = self._ids()
            ak, pk = self._key_pair()
            scoped = _tlv(0x30, _tlv(0x04, self._engine) + _tlv(0x04, b"") + _pdu(pdu_tag, reqid, a, b, oids))
            self._salt += 1
            etime = self._etime + int(time.monotonic() - self._etime_at)
            flags = 4 | (1 if self.auth else 0) | (2 if self.priv else 0)
            packet = v3_pack(msgid, flags, self._engine, self._boots, etime, self.v3["user"].encode(), scoped,
                             self.auth, ak, self.priv, pk, self._salt)
            kind, result = self._exchange(packet, lambda p: self._unpack(p, msgid, reqid, ak, pk))
            if kind == "pdu":
                return result
            if result == _NOT_IN_TIME:
                continue                          # _unpack took the OLT's clock from the report; send again
            if result == _UNKNOWN_ENGINE:
                self._engine = None
                continue
            raise SnmpError(_REPORTS.get(result, "The OLT refused the SNMPv3 request (report %s)." % result))
        raise SnmpError("The OLT kept rejecting the SNMPv3 time window. Check the SNMPv3 settings on the OLT.")

    def _unpack(self, packet, msgid, reqid, ak, pk):
        info = v3_unpack(packet)
        if info["msgid"] != msgid:
            return None                           # an old, late reply
        authed = bool(self.auth and info["flags"] & 1)
        if authed and not v3_verify(packet, info, self.auth, ak):
            raise SnmpError("The OLT's SNMPv3 reply failed the authentication check. Check the authentication key "
                            "and protocol.")
        if authed or not self._synced:            # trust the clock of an authenticated reply over earlier reports
            if info["engine"] == self._engine:
                self._clock(info)
                self._synced = authed
        data = info["data"]
        try:
            if info["encrypted"]:
                if not self.priv:
                    raise SnmpError("The OLT sent an encrypted reply; set the security level to authPriv.")
                plain = decrypt_scoped(self.priv, pk, info["boots"], info["time"], info["priv_params"], data)
                _, data, _ = _read(plain, 0)
            _, _, p = _read(data, 0)              # context engine id
            _, _, p = _read(data, p)              # context name
            ptag, pdu, _ = _read(data, p)
            rid, status, binds = _binds(pdu)
        except (SnmpError, IndexError, ValueError):
            if info["encrypted"]:
                raise SnmpError("Could not decrypt the OLT's SNMPv3 reply. Check the privacy key and protocol "
                                "(AES / DES).")
            raise
        if ptag == 0xA8:                          # report: why the request was refused
            return "report", fmt_oid(binds[0][0]) if binds else ""
        if ptag != 0xA2:
            raise SnmpError("Unexpected SNMP packet type")
        if rid != reqid:
            return None
        if self.auth and not authed:
            raise SnmpError("The OLT sent an SNMPv3 reply without authentication.")
        return "pdu", (status, binds)

    def get(self, oid):
        status, binds = self._ask(0xA0, 0, 0, [parse_oid(oid)])
        if status:
            raise SnmpError("The device refused that OID (error %d)." % status)
        o, t, v = binds[0]
        return None if v in ("NOSUCH", "END") else v

    def get_many(self, oids):
        """{oid text: value (None when missing)} for several OIDs in one request. A v1 agent refuses the whole
        request when one OID is missing, so then each OID is asked on its own."""
        if not oids:
            return {}
        status, binds = self._ask(0xA0, 0, 0, [parse_oid(o) for o in oids])
        if status or len(binds) != len(oids):
            out = {}
            for o in oids:
                try:
                    out[o] = self.get(o)
                except SnmpError:
                    out[o] = None
            return out
        return {o: (None if v in ("NOSUCH", "END") else v) for o, (_, _, v) in zip(oids, binds)}

    def walk(self, base, max_rows=20000, bulk=25, any_order=False):
        """Yield (oid_tuple, value) for everything under base. any_order: for tables a device does not sort (the MAC table of
        BDCOM OLTs), like snmpwalk -Cc: follow the device, and stop with an error when it starts to repeat itself."""
        base = parse_oid(base)
        cur, seen, known = base, 0, set()
        while seen < max_rows:
            if self.version == "v1":
                status, binds = self._ask(0xA1, 0, 0, [cur])
                if status == 2:
                    return
            else:
                status, binds = self._ask(0xA5, 0, bulk, [cur])
            if status:
                raise SnmpError("The device refused the walk (error %d)." % status)
            if not binds:
                return
            progressed = False
            for oid, tag, value in binds:
                if any_order and value != "END" and oid[:len(base)] == base:
                    if oid in known:
                        raise SnmpError("The device repeats itself in this table.")
                    known.add(oid)
                elif value == "END" or oid[:len(base)] != base or oid <= cur:
                    if not progressed and oid <= cur and value != "END" and oid[:len(base)] == base:
                        raise SnmpError("The device returned OIDs out of order.")
                    return
                yield oid, value
                cur, progressed = oid, True
                seen += 1
            if not progressed:
                return


def text(value):
    """Show an SNMP value as text; binary strings become hex (a MAC shows as AA:BB:...)."""
    if isinstance(value, bytes):
        try:
            s = value.decode("utf-8")
            if s.isprintable():
                return s.strip()
        except UnicodeDecodeError:
            pass
        return ":".join("%02X" % b for b in value)
    return "" if value is None else str(value)
