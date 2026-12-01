"""PON Traffic: live download / upload and utilization of every PON port, with 10-minute to 30-day graphs.
The numbers come from pontraffic.py (SNMP interface counters, sampled by the NOC service every 30 seconds)."""
from datetime import datetime

from flask import abort, jsonify, render_template, request

import alertlib
import core
import pontraffic
from core import get_db, q, route

RANGE_CHOICES = [("10m", "10 minutes"), ("1h", "1 hour"), ("6h", "6 hours"), ("24h", "24 hours"), ("7d", "7 days"),
                 ("30d", "30 days")]


def _ports(olt=None, pid=None):
    sc, sp = core.olt_scope("d")
    where, params = ["d.kind = 'olt'"], []
    if olt:
        where.append("d.id = %s")
        params.append(olt)
    if pid:
        where.append("p.id = %s")
        params.append(pid)
    rows = q("SELECT p.*, d.name AS olt_name, d.ip AS olt_ip, s.pon_type, s.down_since FROM olt_pon_ports p "
             "JOIN net_devices d ON d.id = p.olt_id LEFT JOIN olt_snmp s ON s.device_id = d.id WHERE "
             + " AND ".join(where) + sc + " ORDER BY d.name, p.name LIMIT 2000", params + sp)
    import oltcollect
    return sorted(rows, key=lambda r: (r["olt_name"], oltcollect._nat(r["name"])))


def _live(r, now):
    """Current numbers of one port; stale after 3 missed rounds of the sampler in use."""
    fresh = r["traffic_at"] and (now - r["traffic_at"]).total_seconds() < (_interval() * 3 + 30)
    f = lambda v: float(v) if v is not None else None
    return {"id": r["id"], "status": r["status"], "down": f(r["out_bps"]) if fresh else None,
            "up": f(r["in_bps"]) if fresh else None, "util_down": f(r["util_out"]) if fresh else None,
            "util_up": f(r["util_in"]) if fresh else None, "busy": bool(r["busy_since"]),
            "bits": r["c_bits"], "note": r["traffic_msg"] or "",
            "at": r["traffic_at"].strftime("%H:%M:%S") if r["traffic_at"] else None}


def _interval():
    """Seconds between samples: 30 with the NOC service running, else the 5-minute maintenance job."""
    if "pon_interval" not in core.g:
        with get_db().cursor() as cur:
            core.g.pon_interval = 30 if alertlib.noc_alive(cur) else 300
    return core.g.pon_interval


def _summary(rows, live):
    up = [x for x in live if x["down"] is not None]
    return {"ports": len(rows), "up": sum(1 for r in rows if r["status"] == "up"),
            "down": sum(1 for r in rows if r["status"] == "down"), "busy": sum(1 for x in live if x["busy"]),
            "total_down": sum(x["down"] for x in up), "total_up": sum(x["up"] or 0 for x in up)}


@route("/pon-traffic", module="network")
def pon_traffic():
    olt = int(request.args["olt"]) if request.args.get("olt", "").isdigit() else None
    rows = _ports(olt)
    now = datetime.now()
    live = [_live(r, now) for r in rows]
    sc, sp = core.olt_scope("d")
    olts = q("SELECT d.id, d.name FROM net_devices d WHERE d.kind = 'olt'" + sc + " ORDER BY d.name", sp)
    return render_template("pon_traffic.html", rows=rows, live={x["id"]: x for x in live}, sum=_summary(rows, live),
                           olts=olts, olt=olt, interval=_interval(), fmt=pontraffic.fmt_bps,
                           threshold=core.cfg().get("pon_util_pct") or "80")


@route("/api/pon-traffic", module="network")
def api_pon_traffic():
    """Live numbers for the PON Traffic page (it asks every 30 seconds). ?olt= limits it to one OLT."""
    olt = int(request.args["olt"]) if request.args.get("olt", "").isdigit() else None
    rows = _ports(olt)
    now = datetime.now()
    live = [_live(r, now) for r in rows]
    return jsonify(ports=live, summary=_summary(rows, live), interval=_interval(), time=now.strftime("%H:%M:%S"))


def _chart(p, span):
    with get_db().cursor() as cur:
        d = pontraffic.series(cur, p["id"], span, p["cap_down"], p["cap_up"])
    wait = "Collecting data.\nA sample is taken every %s; the graph fills in as they arrive." % (
        "30 seconds" if _interval() == 30 else "5 minutes")
    traffic = {"labels": d["labels"], "stamps": d["stamps"], "unit": "bps", "height": 260, "empty": wait,
               "series": [{"name": "Download", "color": "--c1", "values": d["down"]},
                          {"name": "Upload", "color": "--c2", "values": d["up"]}]}
    util = {"labels": d["labels"], "stamps": d["stamps"], "unit": "percent", "height": 200, "empty": wait,
            "series": [{"name": "Download %", "color": "--c1", "values": d["util_down"]},
                       {"name": "Upload %", "color": "--c2", "values": d["util_up"]}]} if p["cap_down"] else None
    peak = {"down": max(d["down"]) if d["down"] else None, "up": max(d["up"]) if d["up"] else None,
            "avg_down": sum(d["down"]) / len(d["down"]) if d["down"] else None,
            "avg_up": sum(d["up"]) / len(d["up"]) if d["up"] else None}
    return traffic, util, peak


@route("/pon-traffic/<int:pid>", module="network")
def pon_traffic_port(pid):
    rows = _ports(pid=pid)
    if not rows:
        abort(404)
    p = rows[0]
    span = request.args.get("range") if request.args.get("range") in pontraffic.RANGES else "1h"
    traffic, util, peak = _chart(p, span)
    return render_template("pon_traffic_port.html", p=p, live=_live(p, datetime.now()), span=span,
                           ranges=RANGE_CHOICES, traffic=traffic, util=util, peak=peak, fmt=pontraffic.fmt_bps,
                           interval=_interval())


@route("/api/pon-traffic/<int:pid>", module="network")
def api_pon_traffic_port(pid):
    """One port's live numbers and graph data (?range=10m|1h|6h|24h|7d|30d), for the page's 30-second refresh."""
    rows = _ports(pid=pid)
    if not rows:
        abort(404)
    p = rows[0]
    span = request.args.get("range") if request.args.get("range") in pontraffic.RANGES else "1h"
    traffic, util, peak = _chart(p, span)
    return jsonify(live=_live(p, datetime.now()), traffic=traffic, util=util, peak=peak)
