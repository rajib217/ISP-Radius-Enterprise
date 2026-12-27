"""Read the ONU list from an OLT over SNMP and keep the `onus` table in step.

Works from a DB cursor (dict rows) so the web panel and the maintenance job share it.
How each vendor exposes ONUs differs, so a vendor only chooses *defaults*; every OID can be edited on the OLT.
  * interfaces mode: ONUs show up as interfaces in the standard IF-MIB (common on EPON OLTs); a regex picks them.
  * table mode: separate OID tables for status / name / serial / power that share the same index.
The vendor presets below are starting points. Use "SNMP walk" on the OLT page to confirm them.
"""
import re
from datetime import datetime

import snmplib

IF_DESCR, IF_OPER = "1.3.6.1.2.1.2.2.1.2", "1.3.6.1.2.1.2.2.1.8"
PRESETS = {
    "huawei": {"mode": "table", "oid_status": "1.3.6.1.4.1.2011.6.128.1.1.2.46.1.15",
               "oid_name": "1.3.6.1.4.1.2011.6.128.1.1.2.43.1.9", "oid_serial": "1.3.6.1.4.1.2011.6.128.1.1.2.43.1.3",
               "oid_temp": "1.3.6.1.4.1.2011.6.128.1.1.2.51.1.1", "oid_tx": "1.3.6.1.4.1.2011.6.128.1.1.2.51.1.3",
               "oid_rx": "1.3.6.1.4.1.2011.6.128.1.1.2.51.1.4", "rx_div": 100,
               "status_map": "1=online,2=offline",
               # HUAWEI-XPON-MIB hwGponDeviceOntControlLastDownCause / LastUpTime / LastDownTime (DateAndTime)
               "oid_cause": "1.3.6.1.4.1.2011.6.128.1.1.2.46.1.24", "cause_map": "huawei",
               "oid_up": "1.3.6.1.4.1.2011.6.128.1.1.2.46.1.22", "oid_down": "1.3.6.1.4.1.2011.6.128.1.1.2.46.1.23"},
    # VSOL V1600G/GS GPON (V1600G MIB, index pon.onu): gOnuStaInfoPhaseSta (LibreNMS PR 19368),
    # serial (Zabbix V1600G template), gOnuOpticalInfoTable (text values such as "-18.20(dBm)")
    "vsol_gpon": {"mode": "table", "oid_status": "1.3.6.1.4.1.37950.1.1.6.1.1.1.1.5",
                  "status_map": "3=online,1=los,0=offline,2=offline,4=offline,5=offline,6=offline,7=offline,8=offline",
                  "status_cause": {1: "los", 4: "dying_gasp"},
                  "oid_serial": "1.3.6.1.4.1.37950.1.1.6.1.1.2.1.5",
                  "oid_rx": "1.3.6.1.4.1.37950.1.1.6.1.1.3.1.7", "oid_tx": "1.3.6.1.4.1.37950.1.1.6.1.1.3.1.6",
                  "oid_temp": "1.3.6.1.4.1.37950.1.1.6.1.1.3.1.3", "oid_volt": "1.3.6.1.4.1.37950.1.1.6.1.1.3.1.4",
                  "oid_curr": "1.3.6.1.4.1.37950.1.1.6.1.1.3.1.5"},
    "zte": {"mode": "table", "oid_status": "1.3.6.1.4.1.3902.1012.3.28.2.1.4",
            "oid_name": "1.3.6.1.4.1.3902.1012.3.28.1.1.2", "oid_serial": "1.3.6.1.4.1.3902.1012.3.28.1.1.5",
            "status_map": "4=online,2=los,1=offline,3=offline,5=offline,6=offline,7=offline"},
}
DEFAULT_REGEX = r":\d+$"      # EPON ONU interfaces are usually named like EPON0/1:3
VENDORS = [("bdcom", "BDCOM"), ("vsol", "VSOL"), ("cdata", "C-Data"), ("huawei", "Huawei"), ("zte", "ZTE"),
           ("nokia", "Nokia / Alcatel"), ("other", "Other / custom")]


SNMP_COLS = ("vendor", "model", "pon_type", "version", "community", "port", "timeout", "retries", "auto_poll",
             "if_regex", "oid_status", "oid_name", "oid_serial", "oid_rx", "oid_mac", "status_map", "rx_div", "oid_tx",
             "oid_temp", "temp_div", "oid_volt", "oid_curr", "oid_dist", "volt_div", "curr_div",
             "v3_user", "v3_level", "v3_auth", "v3_auth_key", "v3_priv", "v3_priv_key", "oid_cpu", "oid_mem",
             "oid_olt_temp")
SECRETS = ("community", "v3_auth_key", "v3_priv_key")   # stored encrypted (db.encrypt_value), like secret settings
V3_SECRET = SECRETS[1:]


def cfg_of(d):
    """SNMP settings of an OLT row (net_devices joined with olt_snmp), with defaults for anything not saved yet.
    The web panel and the maintenance job both use this, so a background poll reads every OID the OLT form saved."""
    import db
    base = {"vendor": "other", "model": "", "pon_type": "EPON", "version": "v2c", "community": "public",
            "port": 161, "timeout": 5, "retries": 3, "auto_poll": 1, "if_regex": "", "oid_status": "",
            "oid_name": "", "oid_serial": "", "oid_rx": "", "oid_mac": "", "status_map": "", "rx_div": 1, "oid_tx": "",
            "oid_temp": "", "temp_div": 1, "oid_volt": "", "oid_curr": "", "oid_dist": "", "volt_div": 1, "curr_div": 1,
            "v3_user": "", "v3_level": "authPriv", "v3_auth": "SHA", "v3_auth_key": "", "v3_priv": "AES", "v3_priv_key": "",
            "oid_cpu": "", "oid_mem": "", "oid_olt_temp": ""}
    base.update({k: d[k] for k in SNMP_COLS if d.get(k) is not None})
    for k in SECRETS:
        base[k] = db.decrypt_value(base[k] or "")
    return base


def encrypt_saved_secrets(cur):
    """Encrypt OLT communities / SNMPv3 keys still stored as plain text (saved before encryption). Returns count."""
    import db
    if db.encrypt_value("x") == "x":               # no PANEL_SETTINGS_KEY: nothing to encrypt with
        return 0
    cur.execute("SELECT device_id, community, v3_auth_key, v3_priv_key FROM olt_snmp")
    n = 0
    for r in cur.fetchall():
        new = {k: db.encrypt_value(r[k]) for k in SECRETS if r[k] and not r[k].startswith("enc:v1:")}
        if new:
            cur.execute("UPDATE olt_snmp SET %s WHERE device_id = %%s" % ", ".join("%s = %%s" % k for k in new),
                        list(new.values()) + [r["device_id"]])
            n += 1
    return n


# HUAWEI-XPON-MIB hwGponDeviceOntControlLastDownCause values ("los" and "dying_gasp" drive the alarms)
HUAWEI_CAUSES = {1: "los", 2: "los", 3: "LOFi", 4: "SFi", 5: "LOAi", 6: "LOAMi", 7: "deactivate failed",
                 8: "deactivated", 9: "reset", 10: "re-registered", 11: "pop-up fail", 13: "dying_gasp", 15: "LOKi",
                 18: "deactivated (ring)", 30: "optics shut down", 31: "reset by ONT command",
                 32: "reset button", 33: "reset by ONT software", 34: "broadcast attack", 35: "operator check fail",
                 37: "rogue ONT"}
CAUSE_MAPS = {"huawei": HUAWEI_CAUSES}


def preset_for(cfg):
    """The vendor preset for this OLT's PON type (Huawei's tables are GPON ones; VSOL has one for GPON only)."""
    gpon = cfg.get("pon_type") in ("GPON", "XGS-PON", "XG-PON")
    if cfg.get("vendor") == "vsol":
        return PRESETS["vsol_gpon"] if gpon else {}
    if cfg.get("vendor") == "huawei" and not gpon:
        return {}
    return PRESETS.get(cfg.get("vendor"), {})


def date_and_time(value):
    """SNMP DateAndTime (8 or 11 bytes) as a naive datetime in the OLT's own clock; None when unset or invalid."""
    if not isinstance(value, (bytes, bytearray)) or len(value) not in (8, 11):
        return None
    try:
        return datetime(int.from_bytes(value[:2], "big"), value[2], value[3], value[4], value[5], min(value[6], 59))
    except ValueError:
        return None


def status_map(text):
    out = {}
    for part in (text or "").split(","):
        if "=" in part:
            k, v = part.split("=", 1)
            if k.strip().lstrip("-").isdigit() and v.strip() in ("online", "offline", "los"):
                out[int(k)] = v.strip()
    return out


def profile(cfg):
    """Resolve the mode and OIDs from the saved settings plus the vendor preset."""
    pre = preset_for(cfg)
    custom = any(cfg.get(k) for k in ("oid_status", "oid_name", "oid_serial", "oid_rx", "oid_tx", "oid_temp", "oid_volt", "oid_curr", "oid_dist", "oid_mac"))
    if custom or pre.get("mode") == "table":
        p = dict(pre) if pre.get("mode") == "table" else {}
        for k in ("oid_status", "oid_name", "oid_serial", "oid_rx", "oid_tx", "oid_temp", "oid_volt", "oid_curr", "oid_dist", "oid_mac", "status_map"):
            p[k] = cfg.get(k) or p.get(k, "")
        if not p.get("oid_status"):
            raise snmplib.SnmpError("Enter the OID that holds the ONU status.")
        p["mode"] = "table"
        p["map"] = status_map(p.get("status_map") or "1=online,2=offline")
        p["rx_div"] = max(int(cfg["rx_div"] or 1), 1)
        if p["rx_div"] == 1 and pre.get("mode") == "table":
            p["rx_div"] = pre.get("rx_div", 1)
        p["temp_div"] = max(int(cfg.get("temp_div") or 1), 1)
        p["volt_div"] = max(int(cfg.get("volt_div") or 1), 1)
        p["curr_div"] = max(int(cfg.get("curr_div") or 1), 1)
        return p
    return {"mode": "interfaces", "regex": cfg["if_regex"] or DEFAULT_REGEX}


def fmt_serial(v):
    """GPON serials are 8 bytes: 4 letters of vendor id + 4 bytes. Show them like HWTC-B203D6CE."""
    if isinstance(v, (bytes, bytearray)) and len(v) == 8 and all(48 <= c <= 90 or 97 <= c <= 122 for c in v[:4]):
        return "%s-%s" % (bytes(v[:4]).decode(), bytes(v[4:]).hex().upper())
    return snmplib.text(v)[:64]


def huawei_pon(index):
    """Huawei ifIndex of a PON port: 0xFA000000 + slot * 8192 + port * 256 -> frame/slot/port."""
    off = index - 0xFA000000
    if off < 0:
        return ""
    return "0/%d/%d" % (off >> 13, (off >> 8) & 0x1F)


def pon_text(vendor, suffix):
    if vendor == "huawei" and len(suffix) >= 2 and huawei_pon(suffix[-2]):
        return "%s:%d" % (huawei_pon(suffix[-2]), suffix[-1])
    if vendor == "vsol" and len(suffix) == 2:
        return "PON%d" % suffix[0]
    return ".".join(str(a) for a in suffix[:-1])[:32]


_IF_POS = re.compile(r"(\d+)/(\d+):(\d+)$")       # EPON0/1:3 -> slot 0, PON 1, ONU 3


def position(vendor, suffix):
    """(slot, PON port, ONU id) from a table index where the vendor's index format is known."""
    if vendor == "huawei" and len(suffix) >= 2 and huawei_pon(suffix[-2]):
        f_s_p = huawei_pon(suffix[-2]).split("/")
        return "%s/%s" % (f_s_p[0], f_s_p[1]), f_s_p[2], suffix[-1]
    if vendor == "vsol" and len(suffix) == 2:
        return "", str(suffix[0]), suffix[1]
    return "", "", None


def _num(value, div, lo, hi, digits=2):
    """A scaled optical / electrical reading from an int or a text value ("-18.20(dBm)"); None outside lo..hi."""
    import oltprofiles
    v = oltprofiles.number(value)
    if v is None:
        return None
    v = round(v / div, digits)
    return v if lo <= v <= hi else None


def p_mode_table(cfg):
    try:
        return profile(cfg)["mode"] == "table"
    except snmplib.SnmpError:
        return False


def client(device, cfg):
    v3 = None
    if cfg["version"] == "v3":
        v3 = {"user": cfg.get("v3_user") or "", "level": cfg.get("v3_level") or "authPriv",
              "auth": cfg.get("v3_auth") or "SHA", "auth_key": cfg.get("v3_auth_key") or "",
              "priv": cfg.get("v3_priv") or "AES", "priv_key": cfg.get("v3_priv_key") or ""}
    return snmplib.Snmp(device["ip"], cfg["community"], cfg["version"], cfg["port"], cfg["timeout"], cfg["retries"],
                        v3=v3)


BDCOM_ONU_RX = "1.3.6.1.4.1.3320.101.10.5.1.5"    # 0.1 dBm by ONU ifIndex (LibreNMS PR 19846, ixnfo P3310B)
BDCOM_ONU_MAC = "1.3.6.1.4.1.3320.101.10.1.1.3"   # registration MAC by ONU ifIndex (same sources)


def _bdcom_onu_extra(c):
    """{ONU ifIndex: {"rx": dBm, "mac": "AA:BB:.."}} from the BDCOM EPON tables; {} where the OLT lacks them."""
    out = {}
    for oid, kind in ((BDCOM_ONU_RX, "rx"), (BDCOM_ONU_MAC, "mac")):
        try:
            rows = list(c.walk(oid, max_rows=5000))
        except snmplib.SnmpError:
            continue
        for o, v in rows:
            if kind == "rx" and isinstance(v, int) and v not in (0, 65535, -65535) and -600 <= v <= 100:
                out.setdefault(o[-1], {})["rx"] = round(v / 10, 2)
            elif kind == "mac" and isinstance(v, bytes) and len(v) == 6:
                out.setdefault(o[-1], {})["mac"] = ":".join("%02X" % b for b in v)   # never as text
    return out


def read_onus(device, cfg):
    """Return a list of dicts: key, name, serial, mac, pon, status, rx."""
    p = profile(cfg)
    c = client(device, cfg)
    out = []
    try:
        if p["mode"] == "interfaces":
            try:
                rx = re.compile(p["regex"])
            except re.error:
                raise snmplib.SnmpError("The ONU interface pattern is not a valid regular expression.")
            names = {o[-1]: snmplib.text(v) for o, v in c.walk(IF_DESCR)}
            oper = {o[-1]: v for o, v in c.walk(IF_OPER)}
            extra = _bdcom_onu_extra(c) if cfg["vendor"] == "bdcom" else {}
            for idx, name in names.items():
                if not rx.search(name):
                    continue
                pon = name.rsplit(":", 1)[0] if ":" in name else ""
                ex = extra.get(idx, {})
                m = _IF_POS.search(name)
                out.append({"key": str(idx), "name": name, "serial": "", "mac": ex.get("mac", ""), "pon": pon,
                            "rx": ex.get("rx"), "tx": None, "temp": None, "volt": None, "curr": None, "dist": None,
                            "status": "online" if oper.get(idx) == 1 else "offline", "cause": "",
                            "up_at": None, "down_at": None, "slot": m.group(1) if m else "",
                            "pon_no": m.group(2) if m else "", "onu_no": int(m.group(3)) if m else None})
        else:
            base = {k: snmplib.parse_oid(p[k]) for k in ("oid_status", "oid_name", "oid_serial", "oid_rx", "oid_tx", "oid_temp",
                                                         "oid_volt", "oid_curr", "oid_dist", "oid_mac", "oid_cause",
                                                         "oid_up", "oid_down")
                    if p.get(k)}
            cols = {}
            for k, b in base.items():
                try:
                    cols[k] = {o[len(b):]: v for o, v in c.walk(snmplib.fmt_oid(b))}
                except snmplib.SnmpError:
                    if k != "oid_status":
                        cols[k] = {}          # optional columns: a wrong OID must not stop the ONU list
                    else:
                        raise
            for suffix, raw in cols["oid_status"].items():
                onu_key = ".".join(str(a) for a in suffix)
                rx = tx = temp = volt = curr = dist = None
                rx = _num(cols.get("oid_rx", {}).get(suffix), p["rx_div"], -60, 10)
                tx = _num(cols.get("oid_tx", {}).get(suffix), p["rx_div"], -60, 40)
                temp = _num(cols.get("oid_temp", {}).get(suffix), p["temp_div"], -40, 150, 1)
                volt = _num(cols.get("oid_volt", {}).get(suffix), p["volt_div"], 0, 1000)
                curr = _num(cols.get("oid_curr", {}).get(suffix), p["curr_div"], 0, 10000)
                dist = _num(cols.get("oid_dist", {}).get(suffix), 1, 0, 200000)
                dist = int(dist) if dist is not None else None
                mac = cols.get("oid_mac", {}).get(suffix)
                code = raw if isinstance(raw, int) else -1
                status, cause = p["map"].get(code, "offline"), ""
                if status != "online":
                    cause = (p.get("status_cause") or {}).get(code, "")
                    cv = cols.get("oid_cause", {}).get(suffix)
                    if not cause and isinstance(cv, int) and cv > 0:
                        cause = CAUSE_MAPS.get(p.get("cause_map"), {}).get(cv, "code %d" % cv)
                    if cause == "los":
                        status = "los"
                slot, pon_no, onu_no = position(cfg["vendor"], suffix)
                out.append({"key": onu_key[:64], "name": snmplib.text(cols.get("oid_name", {}).get(suffix))[:64],
                            "serial": fmt_serial(cols.get("oid_serial", {}).get(suffix)),
                            "mac": ":".join("%02X" % b for b in mac) if isinstance(mac, bytes) and len(mac) == 6 else "",
                            "pon": pon_text(cfg["vendor"], suffix), "rx": rx, "tx": tx, "temp": temp, "volt": volt,
                            "curr": curr, "dist": dist, "status": status, "cause": cause[:32],
                            "up_at": date_and_time(cols.get("oid_up", {}).get(suffix)),
                            "down_at": date_and_time(cols.get("oid_down", {}).get(suffix)),
                            "slot": slot, "pon_no": pon_no, "onu_no": onu_no})
    finally:
        c.close()
    return out


def _macs_behind(device, cfg, found):
    """The MACs the OLT learned behind each ONU (onulink.learned_macs); {} when the OLT does not tell."""
    import onulink
    if p_mode_table(cfg):                      # only OLTs that show each ONU as an interface
        return {}
    c = None
    try:
        c = client(device, cfg)
        return onulink.learned_macs(c, cfg, found)
    except (snmplib.SnmpError, ValueError):
        return {}
    finally:
        if c:
            c.close()


def poll(cur, device, cfg, macs=False):
    """Read the OLT and update `onus`, then link ONUs to their customers (onulink.py). macs: also read the OLT's MAC table
    when it is time (background jobs only, it can take a while). Returns (ok, message). Never raises for SNMP trouble."""
    import onulink
    now = datetime.now()
    try:
        found = read_onus(device, cfg)
        if not found:
            raise snmplib.SnmpError("The OLT answered but no ONUs were found. Open SNMP walk on the OLT page to find "
                                    "the right OID, or adjust the ONU interface pattern.")
    except (snmplib.SnmpError, ValueError) as exc:
        cur.execute("UPDATE olt_snmp SET last_poll = %s, last_ok = 0, last_msg = %s WHERE device_id = %s",
                    (now, str(exc)[:255], device["id"]))
        cur.execute("UPDATE net_devices SET last_status = 'down', last_checked = %s WHERE id = %s", (now, device["id"]))
        return False, str(exc)
    behind, macs = {}, macs and onulink.macs_due(cur, device["id"])
    if macs:                                   # before the first write below: nothing is locked while the OLT answers
        behind = _macs_behind(device, cfg, found)
    cur.execute("SELECT id, onu_key, status FROM onus WHERE olt_id = %s AND onu_key <> ''", (device["id"],))
    have = {r["onu_key"]: (r["id"], r["status"]) for r in cur.fetchall()}
    seen, events = set(), []
    online = 0
    for o in found:
        seen.add(o["key"])
        online += o["status"] == "online"
        o.setdefault("cause", "")
        for k in ("up_at", "down_at", "slot", "pon_no", "onu_no"):
            o.setdefault(k, None)
        up_now, down_now = o["status"] == "online", o["status"] != "online"
        if o["key"] in have:
            oid, was = have[o["key"]]
            was_up = was == "online"
            # an ONU that changed state gets an event; the OLT's own up / down time wins over the time we noticed
            up_at = o["up_at"] or (now if up_now and not was_up else None)
            down_at = o["down_at"] or (now if down_now and was_up else None)
            if up_now != was_up:
                events.append((oid, device["id"], (up_at if up_now else down_at) or now, "up" if up_now else "down",
                               "" if up_now else o["cause"]))
            cur.execute("UPDATE onus SET status = %s, rx_dbm = COALESCE(%s, rx_dbm), tx_dbm = COALESCE(%s, tx_dbm), "
                        "temp_c = COALESCE(%s, temp_c), volt_v = COALESCE(%s, volt_v), curr_ma = COALESCE(%s, curr_ma), "
                        "dist_m = COALESCE(%s, dist_m), pon_port = %s, last_seen = %s, "
                        "name = IF(source = 'snmp', %s, name), serial = IF(%s <> '', %s, serial), "
                        "mac = IF(%s <> '', %s, mac), down_cause = %s, last_up_at = COALESCE(%s, last_up_at), "
                        "last_down_at = COALESCE(%s, last_down_at), slot_no = COALESCE(%s, slot_no), "
                        "pon_no = COALESCE(%s, pon_no), onu_no = COALESCE(%s, onu_no) WHERE id = %s",
                        (o["status"], o["rx"], o["tx"], o["temp"], o["volt"], o["curr"], o["dist"], o["pon"], now, o["name"],
                         o["serial"], o["serial"], o["mac"], o["mac"], "" if up_now else o["cause"], up_at, down_at,
                         o["slot"] or None, o["pon_no"] or None, o["onu_no"], oid))
        else:
            cur.execute("INSERT INTO onus (olt_id, onu_key, name, serial, mac, pon_port, rx_dbm, tx_dbm, temp_c, volt_v, "
                        "curr_ma, dist_m, status, last_seen, source, down_cause, last_up_at, last_down_at, slot_no, "
                        "pon_no, onu_no) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'snmp', %s, %s, %s, %s, %s, %s)",
                        (device["id"], o["key"], o["name"], o["serial"], o["mac"], o["pon"], o["rx"], o["tx"],
                         o["temp"], o["volt"], o["curr"], o["dist"], o["status"], now, "" if up_now else o["cause"],
                         o["up_at"] or (now if up_now else None), o["down_at"], o["slot"] or "", o["pon_no"] or "",
                         o["onu_no"]))
    gone = [i for k, (i, st) in have.items() if k not in seen]
    events += [(i, device["id"], now, "down", "removed from OLT") for k, (i, st) in have.items()
               if k not in seen and st == "online"]
    for i in range(0, len(gone), 500):
        part = gone[i:i + 500]
        cur.execute("UPDATE onus SET last_down_at = IF(status = 'online', %%s, last_down_at), status = 'offline' "
                    "WHERE id IN (%s)" % ",".join(["%s"] * len(part)), [now] + part)
    if events:
        cur.executemany("INSERT INTO onu_events (onu_id, olt_id, ts, kind, cause) VALUES (%s, %s, %s, %s, %s)", events)
    cur.execute("INSERT INTO onu_metrics (onu_id, ts, rx_dbm, tx_dbm, temp_c) SELECT id, %s, rx_dbm, tx_dbm, temp_c "
                "FROM onus WHERE olt_id = %s AND source = 'snmp' AND status = 'online' AND last_seen = %s "
                "AND (rx_dbm IS NOT NULL OR tx_dbm IS NOT NULL OR temp_c IS NOT NULL)", (now, device["id"], now))
    linked = onulink.after_poll(cur, device["id"], behind)
    if macs:
        cur.execute("UPDATE olt_snmp SET macs_at = %s WHERE device_id = %s", (now, device["id"]))
    msg = "%d ONUs read, %d online" % (len(found), online)
    if p_mode_table(cfg):
        msg += " (RX %d, TX %d, temp %d)" % (sum(o["rx"] is not None for o in found),
                                              sum(o["tx"] is not None for o in found),
                                              sum(o["temp"] is not None for o in found))
    if linked:
        msg += ", %d linked to their customer" % linked
    cur.execute("UPDATE olt_snmp SET last_poll = %s, last_ok = 1, last_msg = %s WHERE device_id = %s",
                (now, msg, device["id"]))
    cur.execute("UPDATE net_devices SET last_status = 'up', last_checked = %s WHERE id = %s", (now, device["id"]))
    return True, msg
