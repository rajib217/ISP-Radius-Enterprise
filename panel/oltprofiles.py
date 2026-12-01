"""Vendor OID maps for OLT health (CPU, memory, temperature) and PON ports.

Huawei, BDCOM and VSOL keep this data in their own private MIBs, under different OIDs, indexes and units, so every
vendor (and PON type, where the trees differ) has its own profile. Nothing is shared except the standard MIBs
(SNMPv2-MIB system group, IF-MIB). Anything a profile leaves out is shown as "not supported" rather than guessed.

Sources (checked December 2026):
  Huawei MA5800  LibreNMS resources/definitions/os_discovery/smartax.yaml (HWMUSA-DEV-MIB, HUAWEI-XPON-MIB),
                 Zabbix "HUAWEI OLT" template (d0nth4x/huawei-olt-zabbix-template)
  BDCOM          LibreNMS resources/definitions/os_discovery/bdcom.yaml (NMS-CHASSIS, NMS-IF-MIB, NMS-EPON-OLT-PON,
                 NMS-GPON-MIB), LibreNMS PR 19846, ixnfo.com "SNMP OIDs for BDCOM P3310B"
  VSOL           LibreNMS PR 14853 (V1600D EPON, V1600D MIB), LibreNMS PR 19368 (V1600GS GPON, V1600G MIB),
                 Zabbix template LuizQuintana/TEMPLATES_OLT_VSOL_GPON (V1600G)
Firmware differs between models, so an OLT can override the CPU / memory / temperature OIDs on its edit page.
"""
import re

SYSTEM = {"descr": "1.3.6.1.2.1.1.1.0", "object_id": "1.3.6.1.2.1.1.2.0", "uptime": "1.3.6.1.2.1.1.3.0",
          "name": "1.3.6.1.2.1.1.5.0", "location": "1.3.6.1.2.1.1.6.0"}
IF_DESCR, IF_OPER = "1.3.6.1.2.1.2.2.1.2", "1.3.6.1.2.1.2.2.1.8"
ENTERPRISE = {"huawei": "1.3.6.1.4.1.2011.", "bdcom": "1.3.6.1.4.1.3320.", "vsol": "1.3.6.1.4.1.37950."}
VENDOR_NAMES = {"huawei": "Huawei", "bdcom": "BDCOM", "vsol": "VSOL"}


def metric(oid, scale=1, lo=None, hi=None, skip=(), skip_gt=None, src=""):
    """One numeric column. Values are raw / scale, kept only inside lo..hi; `skip` and > skip_gt mean "no reading"."""
    return {"oid": oid, "scale": scale, "lo": lo, "hi": hi, "skip": tuple(skip), "skip_gt": skip_gt, "src": src}


CPU = dict(lo=0, hi=100)
TEMP = dict(lo=-40, hi=150)
DBM = dict(lo=-40, hi=20)

# ---- Huawei MA5800 (GPON): health per service / control board, PON optics per PON ifIndex
_HW_CPU = metric("1.3.6.1.4.1.2011.2.6.7.1.1.2.1.5", src="HWMUSA-DEV-MIB hwMusaBoardCpuRate (per board)", **CPU)
_HW_TEMP = metric("1.3.6.1.4.1.2011.6.3.3.2.1.13", src="HUAWEI-DEVICE-MIB board temperature (per slot)", **TEMP)
HUAWEI_GPON = {
    "cpu": _HW_CPU, "mem": None, "temp": _HW_TEMP,
    "pon": {"index": "ifindex",                       # the PON tables are indexed by the PON port's ifIndex
            "list": "1.3.6.1.4.1.2011.6.128.1.1.2.21.1.10",          # hwGponDeviceOltControl link state
            "status": ("1.3.6.1.4.1.2011.6.128.1.1.2.21.1.10", {1: "up", 2: "down"}),
            "onu_total": metric("1.3.6.1.4.1.2011.6.128.1.1.2.21.1.16", lo=0, hi=1024,
                                src="hwGponDeviceOltControlOntNum"),
            "tx": metric("1.3.6.1.4.1.2011.6.128.1.1.2.23.1.4", scale=100, skip_gt=999999,
                         src="hwGponOltOpticsDdmInfoTxPower (0.01 dBm)", **DBM),
            "temp": metric("1.3.6.1.4.1.2011.6.128.1.1.2.23.1.1", skip_gt=999999,
                           src="hwGponOltOpticsDdmInfoTemperature", **TEMP)},
}
# Huawei EPON boards use other XPON tables that no source above confirms: health only, PON ports from IF-MIB.
HUAWEI_EPON = {"cpu": _HW_CPU, "mem": None, "temp": _HW_TEMP,
               "pon": {"index": "ifindex", "names_re": r"(?i)^EPON\s*\d+/\d+/\d+$"}}

# ---- BDCOM (EPON P33xx / GPON GP36xx): NMS-CHASSIS card table, PON ports are IF-MIB interfaces
_BD_HEALTH = {
    "cpu": metric("1.3.6.1.4.1.3320.3.6.10.1.11", src="NMS-CHASSIS nmscardCPUUtilization", **CPU),
    "mem": metric("1.3.6.1.4.1.3320.3.6.10.1.12", lo=0, hi=100, src="NMS-CHASSIS card memory usage"),
    "temp": metric("1.3.6.1.4.1.3320.3.6.10.1.13", src="NMS-CHASSIS nmscardTemperature", **TEMP),
}
_BD_SFP = {"tx": metric("1.3.6.1.4.1.3320.9.63.1.7.1.2", scale=100, skip=(-65535,),
                        src="NMS-IF-MIB ifSfpParameterTable txPower", **DBM),
           "temp": metric("1.3.6.1.4.1.3320.9.63.1.7.1.4", scale=256, skip=(-65535,),
                          src="NMS-IF-MIB ifSfpParameterTable temperature (1/256 C)", **TEMP)}
BDCOM_EPON = dict(_BD_HEALTH, pon=dict(_BD_SFP, index="ifindex", names_re=r"(?i)^EPON\s*\d+/\d+$",
                                       onu_online=metric("1.3.6.1.4.1.3320.101.6.1.1.21", lo=0, hi=1024,
                                                         src="nmsEponOltPonTable activeOnuNum"),
                                       onu_offline=metric("1.3.6.1.4.1.3320.101.6.1.1.22", lo=0, hi=1024,
                                                          src="nmsEponOltPonTable inactiveOnuNum")))
# NMS-GPON-MIB counts are indexed by gponOltPonPortPortIndex, which need not be the ifIndex: they are joined only
# when the indexes match a PON interface, otherwise listed as their own rows.
BDCOM_GPON = dict(_BD_HEALTH, pon=dict(_BD_SFP, index="ifindex", names_re=r"(?i)^GPON\s*\d+/\d+$",
                                       onu_online=metric("1.3.6.1.4.1.3320.10.2.1.1.4", lo=0, hi=1024,
                                                         src="NMS-GPON-MIB active ONUs"),
                                       onu_offline=metric("1.3.6.1.4.1.3320.10.2.1.1.5", lo=0, hi=1024,
                                                          src="NMS-GPON-MIB inactive ONUs")))

# ---- VSOL V1600 series: the 1.1.5 tree (V1600D MIB) holds system and PON port data on EPON and GPON firmware;
#      GPON firmware adds the 1.1.6 tree (V1600G MIB) with per-PON ONU counts. Optical values may come as text
#      such as "0.04 mW (-14.27 dBm)"; the number in dBm is taken from it.
_VS_BASE = {
    "cpu": metric("1.3.6.1.4.1.37950.1.1.5.10.12.3", src="V1600D cpuLoad", **CPU),
    "mem": None,
    "temp": metric("1.3.6.1.4.1.37950.1.1.5.10.12.5.9", src="V1600D systemInfo sysTemperature", **TEMP),
}
_VS_PON = {"index": "own",                          # VSOL's own PON index (1, 2, ...), names from its PON table
           "list": "1.3.6.1.4.1.37950.1.1.5.10.1.2.1.1.2",
           "status": ("1.3.6.1.4.1.37950.1.1.5.10.1.2.3.1.2", {1: "up", 0: "down"}),
           "tx": metric("1.3.6.1.4.1.37950.1.1.5.10.13.1.1.5", src="V1600D ponTransceiver transmitPower", **DBM),
           "temp": metric("1.3.6.1.4.1.37950.1.1.5.10.13.1.1.2", src="V1600D ponTransceiver temperature", **TEMP)}
VSOL_EPON = dict(_VS_BASE, pon=dict(_VS_PON))
VSOL_GPON = dict(_VS_BASE, pon=dict(_VS_PON,
                                    onu_online=metric("1.3.6.1.4.1.37950.1.1.6.1.1.18.1.3", lo=0, hi=1024,
                                                      src="V1600G ONUs online per PON"),
                                    onu_total=metric("1.3.6.1.4.1.37950.1.1.6.1.1.18.1.2", lo=0, hi=1024,
                                                     src="V1600G ONUs provisioned per PON")))

PROFILES = {("huawei", "GPON"): HUAWEI_GPON, ("huawei", "EPON"): HUAWEI_EPON,
            ("bdcom", "EPON"): BDCOM_EPON, ("bdcom", "GPON"): BDCOM_GPON,
            ("vsol", "EPON"): VSOL_EPON, ("vsol", "GPON"): VSOL_GPON}
# Any other vendor / PON type: standard MIBs only (system group, PON ports picked from IF-MIB by name).
GENERIC = {"cpu": None, "mem": None, "temp": None,
           "pon": {"index": "ifindex", "names_re": r"(?i)^(x?gs?-?|e)?pon\s*\d+(/\d+)+$"}}


def for_olt(vendor, pon_type):
    """The profile for this OLT. XGS-PON / XG-PON boards use the vendor's GPON tables."""
    pt = "GPON" if pon_type in ("GPON", "XGS-PON", "XG-PON") else "EPON"
    return PROFILES.get((vendor, pt), GENERIC)


_NUM = re.compile(r"-?\d+(?:\.\d+)?")
_DBM = re.compile(r"(-?\d+(?:\.\d+)?)\s*dBm", re.I)


def number(value):
    """A number from an SNMP value: integers as they are, text such as "-14.27 dBm" or "0.04 mW (-14.27 dBm)"."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, (bytes, bytearray)):
        try:
            value = bytes(value).decode("ascii")
        except UnicodeDecodeError:
            return None
    if not isinstance(value, str) or "n/a" in value.lower():
        return None
    m = _DBM.search(value) or _NUM.search(value)
    return float(m.group(1) if m.re is _DBM else m.group(0)) if m else None


def reading(spec, raw):
    """raw -> scaled value, or None when it is a "no reading" marker or outside the sensible range."""
    v = number(raw)
    if v is None or v in spec["skip"] or (spec["skip_gt"] is not None and v > spec["skip_gt"]):
        return None
    v = v / spec["scale"]
    if (spec["lo"] is not None and v < spec["lo"]) or (spec["hi"] is not None and v > spec["hi"]):
        return None
    return round(v, 2)


def vendor_of(object_id):
    """Which known vendor a sysObjectID belongs to (None when it is another brand)."""
    oid = str(object_id or "").lstrip(".") + "."
    return next((v for v, prefix in ENTERPRISE.items() if oid.startswith(prefix)), None)
