"""OLT collector checks (panel/oltcollect.py + oltprofiles.py). No database: python3 tests/test_oltcollect.py

Small SNMP v2c agents answer with the vendor tables each profile reads (Huawei MA5800 GPON, BDCOM EPON and GPON,
VSOL GPON), so the checks prove each vendor's own OIDs, indexes and units are used, not one shared map.
"""
import os
import socket
import sys
import threading

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "panel"))
import oltcollect  # noqa: E402
import oltprofiles  # noqa: E402
import snmplib  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from snmp_agent import Agent  # noqa: E402

FAILED = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else "  " + str(detail)))
    if not ok:
        FAILED.append(name)


def system(descr, obj):
    return {"1.3.6.1.2.1.1.1.0": descr, "1.3.6.1.2.1.1.2.0": "oid:" + obj, "1.3.6.1.2.1.1.3.0": ("ticks", 864000 * 100 + 360000),
            "1.3.6.1.2.1.1.5.0": b"ci-olt", "1.3.6.1.2.1.1.6.0": b"POP-1\x07\n"}


def cfg(vendor, pon, port, community="ci-ro", **kw):
    c = {"vendor": vendor, "pon_type": pon, "version": "v2c", "community": community, "port": port, "timeout": 1,
         "retries": 0, "oid_cpu": "", "oid_mem": "", "oid_olt_temp": ""}
    c.update(kw)
    return c


DEV = {"id": 1, "ip": "127.0.0.1"}

# ---------------------------------------------------------------- Huawei MA5800 GPON
HW = system(b"Huawei Integrated Access Software MA5800-X7", "1.3.6.1.4.1.2011.2.248")
P0, P1 = 0xFA000000 + 1 * 8192, 0xFA000000 + 1 * 8192 + 256          # GPON 0/1/0 and 0/1/1
HW.update({
    "1.3.6.1.2.1.2.2.1.2.%d" % P0: b"GPON 0/1/0", "1.3.6.1.2.1.2.2.1.2.%d" % P1: b"GPON 0/1/1",
    "1.3.6.1.4.1.2011.2.6.7.1.1.2.1.5.0.1": 23, "1.3.6.1.4.1.2011.2.6.7.1.1.2.1.5.0.9": 41,     # board CPU
    "1.3.6.1.4.1.2011.2.6.7.1.1.2.1.5.0.10": -1,
    "1.3.6.1.4.1.2011.6.3.3.2.1.13.0.1": 38, "1.3.6.1.4.1.2011.6.3.3.2.1.13.0.9": 47,           # board temp
    "1.3.6.1.4.1.2011.6.128.1.1.2.21.1.10.%d" % P0: 1, "1.3.6.1.4.1.2011.6.128.1.1.2.21.1.10.%d" % P1: 2,
    "1.3.6.1.4.1.2011.6.128.1.1.2.21.1.16.%d" % P0: 57, "1.3.6.1.4.1.2011.6.128.1.1.2.21.1.16.%d" % P1: 0,
    "1.3.6.1.4.1.2011.6.128.1.1.2.23.1.4.%d" % P0: 512, "1.3.6.1.4.1.2011.6.128.1.1.2.23.1.4.%d" % P1: 2147483647,
    "1.3.6.1.4.1.2011.6.128.1.1.2.23.1.1.%d" % P0: 44,
    # BDCOM's CPU column exists here too: a Huawei OLT must never be read with it
    "1.3.6.1.4.1.3320.3.6.10.1.11.1": 99,
})
ag = Agent(HW)
r = oltcollect.collect(DEV, cfg("huawei", "GPON", ag.port))
check("Huawei: answers, system info read", r["ok"] and r["system"]["name"] == "ci-olt" and "MA5800" in r["system"]["descr"], r)
check("Huawei: uptime from sysUpTime", r["system"]["uptime_s"] == 864000 + 3600, r["system"])
check("Huawei: text cleaned of control characters", r["system"]["location"] == "POP-1", r["system"])
check("Huawei: CPU is the busiest board (invalid -1 skipped), memory not claimed", r["health"] == {"cpu": 41, "mem": None, "temp": 47}, r["health"])
pons = {p["name"]: p for p in r["pons"]}
check("Huawei: PON ports by ifIndex with IF-MIB names", list(pons) == ["GPON 0/1/0", "GPON 0/1/1"], pons)
check("Huawei: link state, ONT count, TX 0.01 dBm, temperature",
      pons["GPON 0/1/0"]["status"] == "up" and pons["GPON 0/1/0"]["onu_total"] == 57 and pons["GPON 0/1/0"]["tx"] == 5.12
      and pons["GPON 0/1/0"]["temp"] == 44, pons["GPON 0/1/0"])
check("Huawei: a down port and an invalid TX marker", pons["GPON 0/1/1"]["status"] == "down" and pons["GPON 0/1/1"]["tx"] is None,
      pons["GPON 0/1/1"])
check("Huawei: no vendor warning", r["warnings"] == [], r["warnings"])
r = oltcollect.collect(DEV, cfg("bdcom", "EPON", ag.port))
check("vendor mismatch is reported (Huawei OLT saved as BDCOM)", any("identifies as Huawei" in w for w in r["warnings"]), r["warnings"])
r = oltcollect.collect(DEV, cfg("huawei", "GPON", ag.port, community="wrong"))
check("wrong community: not ok, no exception", not r["ok"] and "No answer" in r["error"], r)

# ---------------------------------------------------------------- BDCOM EPON
BD = system(b"BDCOM(tm) P3310D Software", "1.3.6.1.4.1.3320.1.111")
BD.update({
    "1.3.6.1.2.1.2.2.1.2.11": b"EPON0/1", "1.3.6.1.2.1.2.2.1.2.12": b"EPON0/2", "1.3.6.1.2.1.2.2.1.2.13": b"EPON0/1:1",
    "1.3.6.1.2.1.2.2.1.2.5": b"GigaEthernet0/1",
    "1.3.6.1.2.1.2.2.1.8.11": 1, "1.3.6.1.2.1.2.2.1.8.12": 2, "1.3.6.1.2.1.2.2.1.8.13": 1, "1.3.6.1.2.1.2.2.1.8.5": 1,
    "1.3.6.1.4.1.3320.3.6.10.1.11.1": 17, "1.3.6.1.4.1.3320.3.6.10.1.12.1": 63, "1.3.6.1.4.1.3320.3.6.10.1.13.1": 52,
    "1.3.6.1.4.1.3320.101.6.1.1.21.11": 30, "1.3.6.1.4.1.3320.101.6.1.1.22.11": 4,
    "1.3.6.1.4.1.3320.9.63.1.7.1.2.11": 318, "1.3.6.1.4.1.3320.9.63.1.7.1.4.11": 10240,      # 3.18 dBm, 40 C
    "1.3.6.1.4.1.3320.9.63.1.7.1.2.5": -250,                                                  # uplink SFP
    "1.3.6.1.4.1.3320.9.63.1.7.1.2.12": -65535,
})
ag = Agent(BD)
r = oltcollect.collect(DEV, cfg("bdcom", "EPON", ag.port))
check("BDCOM EPON: card CPU / memory / temperature", r["health"] == {"cpu": 17, "mem": 63, "temp": 52}, r["health"])
pons = {p["name"]: p for p in r["pons"]}
check("BDCOM EPON: PON ports from IF-MIB (not ONU or uplink interfaces)", list(pons) == ["EPON0/1", "EPON0/2"], pons)
check("BDCOM EPON: active + inactive = total, SFP TX /100 and temp /256",
      pons["EPON0/1"]["onu_online"] == 30 and pons["EPON0/1"]["onu_total"] == 34 and pons["EPON0/1"]["tx"] == 3.18
      and pons["EPON0/1"]["temp"] == 40 and pons["EPON0/1"]["status"] == "up", pons["EPON0/1"])
check("BDCOM EPON: -65535 means no reading, down port", pons["EPON0/2"]["tx"] is None and pons["EPON0/2"]["status"] == "down",
      pons["EPON0/2"])
r2 = oltcollect.collect(DEV, cfg("bdcom", "EPON", ag.port, oid_cpu="1.3.6.1.4.1.3320.3.6.10.1.12.1"))
check("custom CPU OID overrides the vendor one (scalar read with GET)", r2["health"]["cpu"] == 63, r2["health"])

# ---------------------------------------------------------------- BDCOM GPON (count index is not the ifIndex)
BG = system(b"BDCOM(tm) GP3600 Software", "1.3.6.1.4.1.3320.1.200")
BG.update({"1.3.6.1.2.1.2.2.1.2.21": b"GPON0/1", "1.3.6.1.2.1.2.2.1.8.21": 1,
           "1.3.6.1.4.1.3320.10.2.1.1.4.1": 12, "1.3.6.1.4.1.3320.10.2.1.1.5.1": 3})
ag = Agent(BG)
r = oltcollect.collect(DEV, cfg("bdcom", "GPON", ag.port))
names = [p["name"] for p in r["pons"]]
check("BDCOM GPON: counts with their own index are listed, never pinned on the wrong port",
      names == ["GPON0/1", "PON index 1"] and r["pons"][1]["onu_total"] == 15 and r["pons"][0]["onu_total"] is None, r["pons"])
check("BDCOM: no memory/CPU/temp OIDs present -> None, still ok", r["ok"] and r["health"] == {"cpu": None, "mem": None, "temp": None}, r)

# ---------------------------------------------------------------- VSOL V1600G (GPON)
VS = system(b"V1600G1", "1.3.6.1.4.1.37950.1.1.6")
VS.update({
    "1.3.6.1.4.1.37950.1.1.5.10.12.3.0": 9, "1.3.6.1.4.1.37950.1.1.5.10.12.5.9.0": b"45",
    "1.3.6.1.4.1.37950.1.1.5.10.1.2.1.1.2.1": b"PON0/1", "1.3.6.1.4.1.37950.1.1.5.10.1.2.1.1.2.2": b"PON0/2",
    "1.3.6.1.4.1.37950.1.1.5.10.1.2.3.1.2.1": 1, "1.3.6.1.4.1.37950.1.1.5.10.1.2.3.1.2.2": 0,
    "1.3.6.1.4.1.37950.1.1.5.10.13.1.1.5.1": b"3.21", "1.3.6.1.4.1.37950.1.1.5.10.13.1.1.5.2": b"N/A",
    "1.3.6.1.4.1.37950.1.1.5.10.13.1.1.2.1": b"41.5",
    "1.3.6.1.4.1.37950.1.1.6.1.1.18.1.3.1": 20, "1.3.6.1.4.1.37950.1.1.6.1.1.18.1.2.1": 24,
    "1.3.6.1.4.1.37950.1.1.6.1.1.18.1.3.2": 0, "1.3.6.1.4.1.37950.1.1.6.1.1.18.1.2.2": 0,
})
ag = Agent(VS)
r = oltcollect.collect(DEV, cfg("vsol", "GPON", ag.port))
check("VSOL GPON: CPU and text temperature", r["health"] == {"cpu": 9, "mem": None, "temp": 45}, r["health"])
pons = {p["name"]: p for p in r["pons"]}
check("VSOL GPON: PON names and own index from the V1600 PON table", list(pons) == ["PON0/1", "PON0/2"], pons)
check("VSOL GPON: status 1/0, ONU online/provisioned, TX from text, N/A ignored",
      pons["PON0/1"]["status"] == "up" and pons["PON0/1"]["onu_online"] == 20 and pons["PON0/1"]["onu_total"] == 24
      and pons["PON0/1"]["tx"] == 3.21 and pons["PON0/1"]["temp"] == 41.5 and pons["PON0/2"]["status"] == "down"
      and pons["PON0/2"]["tx"] is None, pons)
r = oltcollect.collect(DEV, cfg("vsol", "EPON", ag.port))
check("VSOL EPON profile has no GPON ONU counts", all(p["onu_total"] is None for p in r["pons"]), r["pons"])

# ---------------------------------------------------------------- helpers
check("number(): dBm inside text", oltprofiles.number(b"0.04 mW (-14.27 dBm)") == -14.27)
check("number(): plain text and N/A", oltprofiles.number("3.5") == 3.5 and oltprofiles.number(b"N/A") is None)
check("profiles differ per vendor", len({oltprofiles.for_olt(v, "GPON")["cpu"]["oid"] for v in ("huawei", "bdcom", "vsol")}) == 3)
check("XGS-PON uses the GPON profile", oltprofiles.for_olt("huawei", "XGS-PON") is oltprofiles.HUAWEI_GPON)
check("unknown vendor uses only standard MIBs", oltprofiles.for_olt("zte", "GPON") is oltprofiles.GENERIC)
check("vendor_of(sysObjectID)", oltprofiles.vendor_of(".1.3.6.1.4.1.37950.1.1") == "vsol" and oltprofiles.vendor_of("1.3.6.1.4.1.9.1") is None)
check("duration()", oltcollect.duration(90061) == "1d 1h" and oltcollect.duration(3700) == "1h 1m" and oltcollect.duration(5) == "1m")

# ---------------------------------------------------------------- ONU tables (oltsync.read_onus) per vendor
import oltsync  # noqa: E402


def onu_cfg(vendor, pon, port):
    c = {"vendor": vendor, "pon_type": pon, "version": "v2c", "community": "ci-ro", "port": port, "timeout": 1,
         "retries": 0, "if_regex": "", "status_map": "", "rx_div": 1, "temp_div": 1, "volt_div": 1, "curr_div": 1}
    for k in ("oid_status", "oid_name", "oid_serial", "oid_rx", "oid_tx", "oid_temp", "oid_volt", "oid_curr",
              "oid_dist", "oid_mac"):
        c[k] = ""
    return c


def dt(y, mo, d, h, mi, s):
    return y.to_bytes(2, "big") + bytes([mo, d, h, mi, s, 0])


X = "1.3.6.1.4.1.2011.6.128.1.1.2."
HO = {}
for ont, (st, cause, rx) in enumerate([(1, -1, -1850), (2, 13, 2147483647), (2, 1, 2147483647), (2, 9, 2147483647)]):
    i = "%d.%d" % (P0, ont)
    HO.update({X + "46.1.15." + i: st, X + "46.1.24." + i: cause, X + "51.1.4." + i: rx,
               X + "43.1.9." + i: b"cust-%d" % ont, X + "43.1.3." + i: b"HWTC\xb2\x03\xd6" + bytes([ont]),
               X + "46.1.22." + i: dt(2026, 11, 30, 8, 0, ont), X + "46.1.23." + i: dt(2026, 12, 1, 9, 15, 0)})
ag = Agent(HO)
onus_ = {o["serial"]: o for o in oltsync.read_onus(DEV, onu_cfg("huawei", "GPON", ag.port))}
keys = {o["key"] for o in onus_.values()}
check("Huawei ONUs: every ONU keeps its own key (ifIndex.ontid)", len(keys) == 4 and "%d.2" % P0 in keys, keys)
o0, o1, o2, o3 = (onus_["HWTC-B203D6%02X" % n] for n in range(4))
check("Huawei ONU: online, RX in 0.01 dBm, position 0/1 : PON 0 : ONU 0",
      o0["status"] == "online" and o0["rx"] == -18.5 and o0["cause"] == "" and (o0["slot"], o0["pon_no"], o0["onu_no"]) == ("0/1", "0", 0), o0)
check("Huawei ONU: last down cause 13 = Dying Gasp (status offline)", o1["status"] == "offline" and o1["cause"] == "dying_gasp", o1)
check("Huawei ONU: last down cause 1 = LOS (status los), invalid RX ignored", o2["status"] == "los" and o2["cause"] == "los" and o2["rx"] is None, o2)
check("Huawei ONU: other causes keep their name", o3["cause"] == "reset", o3)
check("Huawei ONU: last up / down time from the OLT (DateAndTime)",
      str(o1["up_at"]) == "2026-11-30 08:00:01" and str(o1["down_at"]) == "2026-12-01 09:15:00", (o1["up_at"], o1["down_at"]))

V = "1.3.6.1.4.1.37950.1.1.6.1.1."
VO = {V + "1.1.5.1.1": 3, V + "1.1.5.1.2": 4, V + "1.1.5.2.1": 1, V + "1.1.5.2.7": 6,
      V + "2.1.5.1.1": b"VSOL00000011", V + "2.1.5.1.2": b"VSOL00000012", V + "2.1.5.2.1": b"VSOL00000021",
      V + "2.1.5.2.7": b"VSOL00000027", V + "3.1.7.1.1": b"-18.20(dBm)", V + "3.1.6.1.1": b"2.11(dBm)",
      V + "3.1.3.1.1": b"41.0", V + "3.1.7.1.2": b"N/A"}
ag = Agent(VO)
vs = {o["serial"]: o for o in oltsync.read_onus(DEV, onu_cfg("vsol", "GPON", ag.port))}
check("VSOL GPON ONUs: phase state 3 Working = online, RX/TX/temp from text",
      vs["VSOL00000011"]["status"] == "online" and vs["VSOL00000011"]["rx"] == -18.2 and vs["VSOL00000011"]["tx"] == 2.11
      and vs["VSOL00000011"]["temp"] == 41.0, vs.get("VSOL00000011"))
check("VSOL GPON ONUs: 4 Dying Gasp, 1 LOS, 6 Offline",
      (vs["VSOL00000012"]["status"], vs["VSOL00000012"]["cause"]) == ("offline", "dying_gasp")
      and (vs["VSOL00000021"]["status"], vs["VSOL00000021"]["cause"]) == ("los", "los")
      and (vs["VSOL00000027"]["status"], vs["VSOL00000027"]["cause"]) == ("offline", ""), vs)
check("VSOL GPON ONUs: index pon.onu gives PON and ONU id", vs["VSOL00000027"]["pon"] == "PON2"
      and (vs["VSOL00000027"]["pon_no"], vs["VSOL00000027"]["onu_no"]) == ("2", 7), vs["VSOL00000027"])
check("VSOL EPON has no GPON ONU preset", oltsync.preset_for({"vendor": "vsol", "pon_type": "EPON"}) == {}
      and oltsync.preset_for({"vendor": "huawei", "pon_type": "EPON"}) == {})

BO = {"1.3.6.1.2.1.2.2.1.2.13": b"EPON0/1:3", "1.3.6.1.2.1.2.2.1.8.13": 1, "1.3.6.1.2.1.2.2.1.2.11": b"EPON0/1",
      "1.3.6.1.2.1.2.2.1.8.11": 1, "1.3.6.1.4.1.3320.101.10.5.1.5.13": -215,
      "1.3.6.1.4.1.3320.101.10.1.1.3.13": b"LAB012"}
ag = Agent(BO)
bd = oltsync.read_onus(DEV, onu_cfg("bdcom", "EPON", ag.port))
check("BDCOM EPON ONU: interface EPON0/1:3 -> slot 0, PON 1, ONU 3; RX 0.1 dBm; MAC never read as text",
      len(bd) == 1 and (bd[0]["slot"], bd[0]["pon_no"], bd[0]["onu_no"]) == ("0", "1", 3) and bd[0]["rx"] == -21.5
      and bd[0]["mac"] == "4C:41:42:30:31:32", bd)
check("DateAndTime: unset value is None", oltsync.date_and_time(b"\x00" * 8) is None)

if FAILED:
    print("== %d OLT collector check(s) failed" % len(FAILED))
    sys.exit(1)
print("== all OLT collector checks hold")
