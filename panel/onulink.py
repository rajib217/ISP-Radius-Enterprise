"""Link each ONU to the customer who uses it, by itself (after every ONU sync: oltsync.poll).

What tells who uses an ONU:
  1. the ONU's name or serial on the OLT is the customer's PPPoE username
  2. the ONU's MAC is the customer's bound MAC, or the calling MAC of their live PPPoE session (router-mode ONU)
  3. a MAC the OLT learned behind the ONU (the customer's own router) is one of those (learned_macs, where the OLT tells)

It links only when everything found names one single customer. Two customers behind one ONU, or one customer on two
ONUs, is left for a person. A link (or "no customer") set by hand is never touched: onus.link_src is
  ''        not decided: may be linked here when it has no customer (a customer saved before this existed counts as by hand)
  'auto'    linked here; follows the customer to another ONU, and the ONU to another customer once the first was offline for 3 days
  'manual'  a person chose it
On an OLT added by a reseller only customers of that reseller and everyone below them are used."""
import random
import re
import time

import snmplib

SELLERS = ("reseller", "subreseller", "retailer")
HOW = {"ONU name": "the ONU name on the OLT", "MAC": "the customer's MAC binding",
       "live session": "the MAC of the customer's live PPPoE session", "MAC behind ONU": "the customer's MAC, seen behind this ONU"}
MAC_EVERY_MIN = 30          # the OLT's MAC table can be long: read at most this often, and only while an ONU has no customer
MAC_SECONDS = 60            # ... and give up on a slow OLT (BDCOM: about 0.06 s for one ONU)
_BDCOM_PORT_MACS = "1.3.6.1.4.1.3320.152.1.1.3"             # NMS-MAC-MIB, index ifIndex.VLAN.MAC: answers only when one port is asked
_VSOL_ONU_MACS = "1.3.6.1.4.1.37950.1.1.5.12.1.26.1.5"      # V1600D MIB onuMacAddress, index PON.ONU.number (mibs.observium.org)
_Q_FDB, _FDB = "1.3.6.1.2.1.17.7.1.2.2.1.2", "1.3.6.1.2.1.17.4.3.1.2"     # Q-BRIDGE-MIB / BRIDGE-MIB: MAC -> bridge port
_BASE_IF = "1.3.6.1.2.1.17.1.4.1.2"                        # BRIDGE-MIB: bridge port -> ifIndex


def mac12(value):
    if isinstance(value, (bytes, bytearray)) and len(value) == 6:
        return ":".join("%02X" % b for b in value)
    h = re.sub(r"[^0-9A-Fa-f]", "", snmplib.text(value) if value else "").upper()
    return ":".join(h[i:i + 2] for i in range(0, 12, 2)) if len(h) == 12 else ""


# --------------------------------------------------------------------- MACs the OLT learned behind each ONU
def learned_macs(client, cfg, onus, seconds=MAC_SECONDS):
    """{ONU key: {MAC, ...}} for OLTs that show each ONU as an interface (EPON). {} when this OLT does not tell, or did not
    finish in time: half a table could hide that two customers are behind one ONU."""
    end = time.monotonic() + seconds

    def walk(oid, **how):
        for o, v in client.walk(oid, **how):
            if time.monotonic() > end:
                raise snmplib.SnmpError("the MAC table is too long")
            yield o, v
    out = {}
    try:
        if cfg.get("vendor") == "vsol":
            at = {(str(o.get("pon_no") or ""), o.get("onu_no")): o["key"] for o in onus}
            base = len(snmplib.parse_oid(_VSOL_ONU_MACS))
            for o, v in walk(_VSOL_ONU_MACS):
                ix, mac = o[base:], mac12(v)
                key = at.get((str(ix[0]), ix[1])) if len(ix) == 3 else None
                if key and mac:
                    out.setdefault(key, set()).add(mac)
            if out:
                return out
        if cfg.get("vendor") == "bdcom":
            out = _bdcom_macs(client, onus, end)
            if out:
                return out
        keys = {o["key"] for o in onus}
        port_if = {o[-1]: str(v) for o, v in walk(_BASE_IF)}
        for table in (_Q_FDB, _FDB):
            for o, port in walk(table, any_order=True):
                key = port_if.get(port) if port_if else str(port)
                if key in keys:                      # not an ONU: the uplink or a whole PON port
                    out.setdefault(key, set()).add(":".join("%02X" % (b & 255) for b in o[-6:]))
            if out:
                break
    except (snmplib.SnmpError, ValueError, TypeError):
        return {}
    return out


def _bdcom_macs(client, onus, end):
    """BDCOM, one ONU after the other. Each ONU is read whole or left out, so what was read before the time is over can be
    used; the order changes every time, so the others get their turn. {} when this OLT does not have the table."""
    todo = [o["key"] for o in onus if o.get("status", "online") == "online" and str(o["key"]).isdigit()]
    random.shuffle(todo)
    out = {}
    for n, key in enumerate(todo):
        if time.monotonic() > end or (n >= 25 and not out):
            break
        try:
            macs = {mac12(v) for _, v in client.walk("%s.%s" % (_BDCOM_PORT_MACS, key), bulk=10, any_order=True)} - {""}
        except snmplib.SnmpError:
            if not out:
                return {}
            continue
        if macs:
            out[key] = macs
    return out


def macs_due(cur, olt_id):
    """Is it time to read this OLT's MAC table? Yes for a new OLT and while one of its ONUs may still be linked here."""
    cur.execute("SELECT (macs_at IS NULL OR macs_at < NOW() - INTERVAL %s MINUTE) AS due FROM olt_snmp WHERE device_id = %s",
                (MAC_EVERY_MIN, olt_id))
    r = cur.fetchone()
    if not r or not r["due"]:
        return False
    cur.execute("SELECT COUNT(*) AS n, COALESCE(SUM(link_src = 'auto' OR (link_src = '' AND username = '')), 0) AS open_n "
                "FROM onus WHERE olt_id = %s", (olt_id,))
    r = cur.fetchone()
    return not r["n"] or r["open_n"] > 0


# --------------------------------------------------------------------- the match
def _in(cur, sql, values):
    """Rows of `sql` (with one %s for the list) for a list of any length."""
    values, rows = list(values), []
    for i in range(0, len(values), 500):
        part = values[i:i + 500]
        cur.execute(sql % ",".join(["%s"] * len(part)), part)
        rows += cur.fetchall()
    return rows


def _allowed(cur, olt_id):
    """Whose customers may be linked on this OLT: usernames, or None for everyone (the company's OLT)."""
    cur.execute("SELECT a.id, a.username, a.role FROM net_devices d JOIN panel_admins a ON a.username = d.created_by WHERE d.id = %s", (olt_id,))
    owner = cur.fetchone()
    if not owner or owner["role"] not in SELLERS:
        return None
    cur.execute("SELECT id, username, parent_id FROM panel_admins")
    kids = {}
    for r in cur.fetchall():
        kids.setdefault(r["parent_id"], []).append(r)
    names, todo, seen = {owner["username"].lower()}, [owner["id"]], {owner["id"]}
    while todo:
        for r in kids.get(todo.pop(), []):
            if r["id"] not in seen:
                seen.add(r["id"])
                names.add(r["username"].lower())
                todo.append(r["id"])
    return names


def link(cur, olt_id, behind=None):
    """Link the ONUs of one OLT. behind: {onu_key: MACs} from learned_macs. Returns how many links changed."""
    cur.execute("SELECT id, onu_key, name, serial, mac, username, link_src, status FROM onus WHERE olt_id = %s "
                "AND (link_src = 'auto' OR (link_src = '' AND username = ''))", (olt_id,))
    todo = cur.fetchall()
    if not todo:
        return 0
    behind, words, macs = behind or {}, {}, {}
    for r in todo:
        words[r["id"]] = {t.strip().lower() for t in (r["name"], r["serial"]) if (t or "").strip()}
        macs[r["id"]] = {mac12(r["mac"])} - {""}
    every = set().union(*macs.values(), *behind.values())
    by_mac = {}                                         # MAC -> {(username, how)}
    if every:
        for s in _in(cur, "SELECT username, mac_bind FROM subscribers WHERE mac_bind IN (%s)", every):
            by_mac.setdefault(mac12(s["mac_bind"]), set()).add((s["username"], "MAC"))
        cur.execute("SELECT username, callingstationid FROM radacct WHERE acctstoptime IS NULL AND callingstationid <> ''")
        for s in cur.fetchall():
            m = mac12(s["callingstationid"])
            if m in every:
                by_mac.setdefault(m, set()).add((s["username"], "live session"))
    names = set().union(*words.values()) | {u.lower() for hits in by_mac.values() for u, _ in hits}
    if not names:
        return 0
    allowed = _allowed(cur, olt_id)
    subs = {s["username"].lower(): s["username"] for s in _in(cur, "SELECT username, created_by FROM subscribers WHERE username IN (%s)", names)
            if allowed is None or (s["created_by"] or "").lower() in allowed}
    found = {}                                          # ONU id -> (username, how), only when one single customer fits
    for r in todo:
        hits = [(w, "ONU name") for w in words[r["id"]]]
        hits += [(u.lower(), how) for m in macs[r["id"]] for u, how in sorted(by_mac.get(m, ()))]
        hits += [(u.lower(), "MAC behind ONU") for m in behind.get(r["onu_key"], ()) for u, _ in by_mac.get(m, ())]
        hits = [(subs[u], how) for u, how in hits if u in subs]
        if hits and len({u for u, _ in hits}) == 1:
            found[r["id"]] = hits[0]
    if not found:
        return 0
    # one customer on several ONUs: the only one that is online (the others are old ones), else nobody
    online, claims = {r["id"] for r in todo if r["status"] == "online"}, {}
    for i, (u, _) in found.items():
        claims.setdefault(u, []).append(i)
    keep = set()
    for ids in claims.values():
        up = [i for i in ids if i in online]
        keep |= set(ids if len(ids) == 1 else up if len(up) == 1 else [])
    found = {i: h for i, h in found.items() if i in keep}
    elsewhere = {}
    for o in _in(cur, "SELECT id, username, link_src, status FROM onus WHERE username IN (%s)", {u for u, _ in found.values()} or {""}):
        elsewhere.setdefault(o["username"].lower(), []).append(o)
    changed = 0
    for r in todo:
        if r["id"] not in found:
            continue
        user, how = found[r["id"]]
        if r["username"].lower() == user.lower():
            continue
        if r["username"]:                               # linked here before: another customer only when that one is gone
            cur.execute("SELECT 1 AS y FROM radacct WHERE username = %s AND (acctstoptime IS NULL OR acctstoptime > NOW() - INTERVAL 3 DAY) "
                        "LIMIT 1", (r["username"],))
            if cur.fetchone():
                continue
        others = [o for o in elsewhere.get(user.lower(), []) if o["id"] != r["id"]]
        if any(o["link_src"] != "auto" or o["status"] == "online" for o in others):
            continue                                    # chosen by a person, or that ONU is still in use: not ours to move
        for o in others:                                # the customer got another ONU: the old one is free
            cur.execute("UPDATE onus SET username = '', link_src = '', link_how = '', link_at = NULL WHERE id = %s AND link_src = 'auto'", (o["id"],))
        # a person may have linked it since it was read above: their choice stays
        cur.execute("UPDATE onus SET username = %s, link_src = 'auto', link_how = %s, link_at = NOW() WHERE id = %s "
                    "AND (link_src = 'auto' OR (link_src = '' AND username = ''))", (user, how, r["id"]))
        changed += cur.rowcount
    return changed


def after_poll(cur, olt_id, behind=None):
    """link(), but never lets a failure undo the ONU list that was just read."""
    cur.execute("SAVEPOINT onulink")
    try:
        return link(cur, olt_id, behind)
    except Exception as exc:
        cur.execute("ROLLBACK TO SAVEPOINT onulink")
        print("ONU links of OLT #%s failed: %s" % (olt_id, exc))
        return 0
