"""PON traffic counter maths and SNMP reading (panel/pontraffic.py). No database: python3 tests/test_pontraffic.py"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "panel"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pontraffic  # noqa: E402
from pontraffic import WRAP32, rate  # noqa: E402
from snmp_agent import Agent  # noqa: E402

FAILED = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else "  " + str(detail)))
    if not ok:
        FAILED.append(name)


GPON_DOWN = pontraffic.CAPACITY["GPON"][0]


def r(c, t, up=100000, disc=0, bits=64):
    return {"c": c, "t": t, "up": up, "disc": disc, "bits": bits}


# ---------------------------------------------------------------- counter differences
bps, why = rate(r(10 ** 12, 1000.0), r(10 ** 12 + 1250000000, 1030.0), 64, GPON_DOWN)
check("64-bit: 1.25 GB in 30 s = 333.3 Mbit/s", round(bps) == 333333333 and why == "", (bps, why))
bps, why = rate(r(5, 1000.0, bits=32), r(5 + 3750000, 1030.0, bits=32), 32, GPON_DOWN)
check("32-bit: normal difference", round(bps) == 1000000, bps)
bps, why = rate(r(WRAP32 - 1000, 1000.0, bits=32), r(2750, 1030.0, bits=32), 32, GPON_DOWN)
check("32-bit: a wrap past 2^32 adds 2^32 (3750 bytes -> 1000 bit/s)", round(bps) == 1000, (bps, why))
bps, why = rate(r(2 ** 63 + 10, 1000.0), r(500, 1030.0), 64, GPON_DOWN)
check("64-bit: a counter that went down was reset, no rate", bps is None and why == "counter reset", why)
bps, why = rate(r(10 ** 9, 1000.0, up=900000), r(10 ** 9 + 100, 1030.0, up=3000), 64, GPON_DOWN)
check("OLT restart (sysUpTime went back): no rate", bps is None and why == "OLT restarted", why)
bps, why = rate(r(10 ** 9, 1000.0, disc=500), r(10 ** 9 + 100, 1030.0, disc=7000), 64, GPON_DOWN)
check("interface restart (ifCounterDiscontinuityTime changed): no rate", bps is None and why == "interface counters reset", why)
bps, why = rate(r(10 ** 9, 1000.0, disc=None), r(10 ** 9 + 100, 1030.0, disc=None), 64, GPON_DOWN)
check("an OLT without ifCounterDiscontinuityTime still gets rates", round(bps) == 27, bps)
bps, why = rate(r(10 ** 9, 1000.0), r(10 ** 9 + 100, 2000.0), 64, GPON_DOWN)
check("gap over 15 minutes: no rate", bps is None and why == "gap", why)
bps, why = rate(r(10 ** 9, 1000.0), r(10 ** 9 + 100, 1000.0), 64, GPON_DOWN)
check("no time between readings: no rate", bps is None, why)
bps, why = rate(r(0, 1000.0), r(10 ** 12, 1030.0), 64, GPON_DOWN)
check("faster than the port (glitch): no rate", bps is None and why == "faster than the port", why)
bps, why = rate(r(10 ** 9, 1000.0, bits=32), r(10 ** 9 + 100, 1030.0), 64, GPON_DOWN)
check("switch between 32- and 64-bit counters: no rate", bps is None and why == "counter type changed", why)
bps, why = rate({"c": None, "t": None, "bits": None}, r(5, 1030.0), 64, GPON_DOWN)
check("first reading: no rate", bps is None and why == "first reading", why)
bps, why = rate(r(10 ** 9, 1000.0), r(10 ** 9 + 10 ** 10, 1030.0), 64, 0)
check("unknown capacity: no glitch filter", bps is not None, bps)
check("capacity: GPON 2.488 / 1.244 Gbit/s, other types use the interface speed",
      pontraffic.capacity("GPON", 0) == (2488320000, 1244160000) and pontraffic.capacity("10G", 10 ** 10) == (10 ** 10, 10 ** 10))
check("fmt_bps", pontraffic.fmt_bps(333333333) == "333 Mbps" and pontraffic.fmt_bps(2488320000) == "2.49 Gbps"
      and pontraffic.fmt_bps(950) == "950 bps")

# ---------------------------------------------------------------- reading counters over SNMP
P1, P2 = 4194312192, 4194312448
base = {"1.3.6.1.2.1.1.3.0": ("ticks", 123456)}
mib64 = dict(base)
mib64.update({"1.3.6.1.2.1.31.1.1.1.6.%d" % P1: ("c64", 2 ** 40), "1.3.6.1.2.1.31.1.1.1.10.%d" % P1: ("c64", 2 ** 50),
              "1.3.6.1.2.1.2.2.1.8.%d" % P1: 1, "1.3.6.1.2.1.31.1.1.1.19.%d" % P1: ("ticks", 0),
              "1.3.6.1.2.1.31.1.1.1.15.%d" % P1: 2500,
              "1.3.6.1.2.1.31.1.1.1.6.%d" % P2: ("c64", 7), "1.3.6.1.2.1.31.1.1.1.10.%d" % P2: ("c64", 9),
              "1.3.6.1.2.1.2.2.1.8.%d" % P2: 2})
ag = Agent(mib64)
cfg = {"vendor": "huawei", "pon_type": "GPON", "version": "v2c", "community": "ci-ro", "port": ag.port, "timeout": 1,
       "retries": 0}
ports = [{"id": 1, "if_index": P1}, {"id": 2, "if_index": P2}]
res = pontraffic.read_olt({"id": 9, "ip": "127.0.0.1"}, cfg, ports)
check("64-bit counters read (above 2^32), sysUpTime and status",
      res["ok"] and res["bits"] == 64 and res["up"] == 123456 and res["ports"][1]["out"] == 2 ** 50
      and res["ports"][1]["oper"] == "up" and res["ports"][2]["oper"] == "down" and res["ports"][1]["speed"] == 2500 * 10 ** 6, res)
mib32 = dict(base)
mib32.update({"1.3.6.1.2.1.2.2.1.10.%d" % P1: ("c32", 4000000000), "1.3.6.1.2.1.2.2.1.16.%d" % P1: ("c32", 12),
              "1.3.6.1.2.1.2.2.1.8.%d" % P1: 1})
ag.set(mib32)
res = pontraffic.read_olt({"id": 9, "ip": "127.0.0.1"}, cfg, ports[:1])
check("no ifXTable: falls back to 32-bit counters", res["ok"] and res["bits"] == 32 and res["ports"][1]["in"] == 4000000000, res)
res = pontraffic.read_olt({"id": 9, "ip": "127.0.0.1"}, dict(cfg, community="wrong"), ports)
check("an OLT that does not answer: not ok, no exception", not res["ok"] and res["error"], res)
check("graph ranges: 10 minutes and 1 hour from raw samples", pontraffic.RANGES["10m"][:2] == (600, "raw")
      and pontraffic.RANGES["1h"][:2] == (3600, "raw"))

if FAILED:
    print("== %d PON traffic check(s) failed" % len(FAILED))
    sys.exit(1)
print("== all PON traffic checks hold")
