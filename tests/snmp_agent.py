"""A small SNMP v2c agent for the OLT tests (no database, no real OLT): answers GET, GETNEXT and GETBULK from a
dict {oid text: value}. Values: bytes -> OCTET STRING, int -> INTEGER, ("ticks", n) -> TimeTicks,
("c32", n) -> Counter32, ("c64", n) -> Counter64, "oid:1.3..." -> OBJECT IDENTIFIER. The dict can be changed
between requests (agent.set) to play counters that move, wrap or reset."""
import os
import socket
import sys
import threading

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "panel"))
from snmplib import _int, _oid, _read, _tlv, _binds, parse_oid  # noqa: E402


def _uint(tag, n):
    body = n.to_bytes(9, "big").lstrip(b"\x00") or b"\x00"
    if body[0] & 0x80:
        body = b"\x00" + body
    return _tlv(tag, body)


def enc(v):
    if isinstance(v, bytes):
        return _tlv(0x04, v)
    if isinstance(v, str) and v.startswith("oid:"):
        return _oid(parse_oid(v[4:]))
    if isinstance(v, tuple):
        return _uint({"ticks": 0x43, "c32": 0x41, "c64": 0x46}[v[0]], v[1])
    return _int(v)


class Agent(threading.Thread):
    """SNMP v2c agent over a dict {oid text: value}. Answers GET, GETNEXT and GETBULK; wrong community = silence."""

    def __init__(self, mib, community=b"ci-ro"):
        super().__init__(daemon=True)
        self.community = community
        self.set(mib)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.start()

    def set(self, mib):
        self.mib = {parse_oid(k): v for k, v in mib.items()}
        self.keys = sorted(self.mib)

    def run(self):
        while True:
            try:
                pkt, addr = self.sock.recvfrom(65535)
                _, body, _ = _read(pkt, 0)
                _, ver, p = _read(body, 0)
                _, comm, p = _read(body, p)
                ptag, pdu, _ = _read(body, p)
                if comm != self.community:
                    continue
                _, _, p2 = _read(pdu, 0)
                _, nr, p2 = _read(pdu, p2)
                _, mr, _ = _read(pdu, p2)
                reqid, _, binds = _binds(pdu)
                mib, keys, out = self.mib, self.keys, []
                for oid, _, _ in binds:
                    if ptag == 0xA0:
                        out.append(_oid(oid) + (enc(mib[oid]) if oid in mib else b"\x80\x00"))
                        continue
                    reps = 1 if ptag == 0xA1 else max(int.from_bytes(mr, "big"), 1)
                    nxt = [k for k in keys if k > oid][:reps]
                    out += [_oid(k) + enc(mib[k]) for k in nxt]
                    if len(nxt) < reps:
                        out.append(_oid(nxt[-1] if nxt else oid) + b"\x82\x00")
                vb = b"".join(_tlv(0x30, x) for x in out)
                resp = _tlv(0xA2, _int(reqid) + _int(0) + _int(0) + _tlv(0x30, vb))
                self.sock.sendto(_tlv(0x30, _tlv(0x02, ver) + _tlv(0x04, comm) + resp), addr)
            except OSError:
                return
