"""Sidebar menu: groups and links, filtered by what the signed-in user may open."""
from flask import g, request, url_for

import core


def _i(label, endpoint, match=None, args=None, none_of=None, module=None, admin=False, tier=None, fn=None, own=None, allow=None, office=False):
    # allow: the page decides who may open it (mod_coa.allowed), so the menu asks the same function
    # own: a function key that opens this one page on its own, even without the group's module (Ledger Reports and
    # bKash Payments: sellers get them only through that tick, staff through it or the Accounting module)
    return {"office": office, "allow": allow, "own": own, "fn": fn, "tier": tier, "admin": admin, "label": label, "endpoint": endpoint, "match": match or [endpoint], "args": args or {},
            "none_of": none_of or [], "module": module}


def _g(key, label, icon, items=None, endpoint=None, match=None, module=None, admin=False, sellers=False, fn=None, office=False,
       techs=False):
    # office: never shown to resellers / sub-resellers / retailers (administrators and office staff, by the items' ticks)
    return {"office": office, "techs": techs, "sellers": sellers, "fn": fn, "key": key, "label": label, "icon": icon, "items": items, "endpoint": endpoint,
            "match": match or ([endpoint] if endpoint else []), "module": module, "admin": admin}


STRUCTURE = [
    _g("home", "Home", "home", endpoint="dashboard"),
    _g("profile", "My Profile", "user", endpoint="profile", match=["profile", "account"], fn="prof.module"),
    _g("mypkg", "My Packages", "package", endpoint="my_packages"),
    _g("myusers", "My Users", "users", endpoint="my_users", match=["my_users", "user_transfer", "my_user_save", "my_user_packages", "my_user_delete"], sellers=True, fn="usr.module"),
    _g("mystmt", "Monthly Statement", "file", endpoint="statements", match=["statements"], sellers=True, fn="prof.module"),
    _g("users", "Users", "users", office=True, items=[
        _i("Roles", "roles", ["roles", "role_permissions"], fn="usr.role_module"),
        _i("Users", "admins", ["admins", "admin_save", "admin_toggle", "admin_delete", "admin_view", "admin_packages", "admin_hierarchy"], none_of=["group"], fn="usr.module"),
        _i("Staffs", "admins", args={"group": "staff"}, fn="usr.module"),
        _i("Resellers", "admins", args={"group": "reseller"}, tier="reseller", fn="usr.module"),
        _i("Sub-resellers", "admins", args={"group": "subreseller"}, tier="subreseller", fn="usr.module"),
        _i("Retailers", "admins", args={"group": "retailer"}, tier="retailer", fn="usr.module"),
    ]),
    _g("package", "Package", "layers", module="plans", items=[
        _i("Policy", "policy", ["policy", "policy_save", "policy_delete"]),
        _i("Packages", "plans", ["plans", "plan_save", "plan_delete", "plan_new", "plan_edit"]),
        _i("Allocation", "allocation", admin=True),
        _i("Tax/Extra Fee", "fees", ["fees", "fee_save", "fee_delete"]),
        _i("Package report", "plan_report"),
    ]),
    _g("subs", "Subscribers", "users3", module="subscribers", items=[
        _i("All", "subscribers", ["subscribers", "subscriber_view", "subscriber_edit", "subscriber_new", "subscriber_activation"], none_of=["status"]),
        _i("Online", "subscribers", args={"status": "online"}),
        _i("Stale", "subscribers", args={"status": "stale"}),
        _i("Offline", "subscribers", args={"status": "offline"}),
        # a list only shows to someone with the permission its customers are there for (renew, enable, MAC ...)
        _i("Expired", "subscribers", args={"status": "expired"}, fn=("sub.activation", "sub.mass_activation")),
        _i("Expired Online", "subscribers", args={"status": "expired_online"}, fn=("sub.activation", "sub.mass_activation")),
        _i("Profile Disabled Online", "subscribers", args={"status": "profile_disabled_online"}, fn=("sub.profile_on", "sub.profile_off")),
        _i("Internet Disabled Online", "subscribers", args={"status": "internet_disabled_online"}, fn=("sub.net_on", "sub.net_off")),
        _i("Internet Disabled", "subscribers", args={"status": "internet_disabled"}, fn=("sub.net_on", "sub.net_off")),
        _i("Expiring 1 Day", "subscribers", args={"status": "exp1"}, fn=("sub.activation", "sub.mass_activation")),
        _i("Expiring 3 Days", "subscribers", args={"status": "exp3"}, fn=("sub.activation", "sub.mass_activation")),
        _i("Expiring 1 Week", "subscribers", args={"status": "exp7"}, fn=("sub.activation", "sub.mass_activation")),
        _i("Expiring 2 Weeks", "subscribers", args={"status": "exp14"}, fn=("sub.activation", "sub.mass_activation")),
        _i("Expiring 4 Weeks", "subscribers", args={"status": "exp28"}, fn=("sub.activation", "sub.mass_activation")),
        _i("MAC Binded", "subscribers", args={"status": "mac"}, fn="sub.reset_mac"),
        _i("Grace Period On", "subscribers", args={"status": "grace"}, fn="sub.grace"),
        _i("Recent Auto Renew", "subscribers", args={"status": "renewed"}, fn=("sub.activation", "sub.mass_activation")),
        _i("Customer Baki", "baki", ["baki"], allow="baki"),
        _i("Extra Service Fees", "charges", ["charges", "charge_save", "charge_paid", "charge_delete"], fn="sub.fee_module"),
        _i("Suspended", "subscribers", args={"status": "suspended"}, fn=("sub.profile_on", "sub.profile_off")),
        _i("Follow-ups", "follow_ups", ["follow_ups"], fn="sub.note"),
        _i("Map", "customer_map", ["customer_map"]),
        _i("Online sessions", "online", module="online"),
        _i("Import / Export", "import_csv", ["import_csv"], fn=("sub.import", "sub.export")),
    ]),
    _g("acct", "Accounting", "dollar", module="accounting", items=[
        _i("Payments", "payments", ["payments", "receipt", "payment_add"]),
        _i("Cashflow", "cashflow", ["cashflow", "cashflow_categories", "expenses"], fn="cf.module"),
        _i("Income & expense", "acct_summary"),
        _i("Daily report", "daily_report", ["daily_report"], office=True),
        _i("Dues", "dues"),
        _i("Monthly statement", "statements", ["statements"], office=True),
        _i("Ledger Reports", "ledger", ["ledger", "ledger_csv", "ledger_xlsx"], own="led.module"),
        _i("Double Charges", "double_charge_list", ["double_charge_list"], admin=True),
        _i("bKash Payments", "bkash_payments", ["bkash_payments", "bkash_payments_csv", "bkash_payments_xlsx"], own="bkp.module"),
        _i("bKash SMS Payments", "bksms_payments", ["bksms_payments", "bksms_payments_csv", "bksms_payments_xlsx"], own="bks.module"),
    ]),
    _g("inv", "Inventory", "archive", module="inventory", items=[
        _i("Items", "inventory", none_of=["low"]),
        _i("Low stock", "inventory", args={"low": "1"}),
        _i("Stock log", "inventory_moves"),
    ]),
    _g("net", "Network", "globe", module="network", items=[
        _i("NAS", "nas_list", ["nas_list", "nas_save", "nas_delete", "nas_ping", "nas_ping_all"], fn="nas.module"),
        _i("NAS Group", "nas_groups", ["nas_groups", "nas_group_save", "nas_group_delete"], fn="nas.module"),
        _i("IP Pool", "ip_pools", ["ip_pools", "ip_pool_save", "ip_pool_delete"], fn="nas.module"),
        _i("MAC Vendor", "mac_vendors", ["mac_vendors", "mac_vendor_import", "mac_vendor_clear", "mac_vendor_update", "mac_vendor_export"], fn="nas.module"),
        _i("OLTs", "olts", ["olts", "olt_new", "olt_edit", "olt_save", "olt_delete", "olt_sync", "olt_sync_all", "olt_test", "olt_walk",
                            "olt_view", "olt_collect"], fn="olt.module"),
        _i("PON Traffic", "pon_traffic", ["pon_traffic", "pon_traffic_port"], fn="olt.module"),
        _i("Alarms", "alarms", ["alarms", "alarm_ack", "alarm_settings"], fn="olt.module"),
        _i("ONUs", "onus", ["onus", "onu_save", "onu_delete", "onu_view", "onu_map"], fn="onu.view"),
        _i("Diagram", "network_diagram", fn="nas.module"),
        _i("Test login", "tools", ["tools", "tools_reload"], fn="nas.module"),
        _i("CoA Request Log", "coa_log", allow="coa"),
    ]),
    _g("area", "Area", "pin", module="area", items=[
        _i("Areas", "areas"),
        _i("Area report", "area_report"),
    ]),
    _g("tickets", "Tickets", "ticket", module="tickets", items=[
        _i("All tickets", "tickets", ["tickets", "ticket_view"], none_of=["status", "mine", "view"]),
        _i("Open", "tickets", args={"status": "open"}),
        _i("Board", "ticket_board", ["ticket_board"], office=True),
        _i("My jobs", "jobs", ["jobs"], allow="jobs"),
        _i("My tickets", "tickets", args={"mine": "1"}, office=True),
        _i("New ticket", "ticket_new"),
        _i("Outages", "outages", ["outages"], office=True),
        _i("Report", "ticket_report", ["ticket_report"], office=True),
        _i("Settings", "ticket_settings", ["ticket_settings"], allow="ticket_admin"),
        _i("Technician map", "tech_map", ["tech_map"], allow="ticket_admin"),
        _i("Work & ratings", "tech_work", ["tech_work"], allow="techwork"),
    ]),
    _g("collect", "Bill Collection", "wallet", items=[
        _i("Due list", "collect", ["collect", "collect_one", "collect_receipt"], allow="collector"),
        _i("Collection map", "collect_map", ["collect_map"], allow="collector"),
        _i("My collections", "collect_report", ["collect_report"], allow="collector"),
        _i("Collectors", "collections", ["collections"], allow="collections"),
    ]),
    _g("alerts", "Job alerts", "bell", endpoint="staff_alerts", match=["staff_alerts"]),   # resellers too: ticket news
    _g("email", "Email", "mail", module="email", items=[
        _i("Compose", "email_compose"),
        _i("Templates", "templates_page", args={"kind": "email"}),
        _i("Sent log", "messages", args={"channel": "email"}),
    ]),
    _g("sms", "SMS", "phone", module="sms", items=[
        _i("Compose", "sms_compose"),
        _i("Templates", "templates_page", args={"kind": "sms"}),
        _i("Sent log", "messages", args={"channel": "sms"}),
    ]),
    _g("appnotify", "App Notification", "bell", endpoint="notify_send", module="subscribers",
       match=["notify_send", "notify_batch_delete"]),
    _g("logs", "Logs", "file", module="logs", items=[
        _i("Logs & System Health", "noc", ["noc", "noc_settings"]),
        _i("RADIUS logins", "radius_logins", fn="log.login"),
        _i("Panel activity", "logs", args={"tab": "activity"}, fn="log.act"),
        _i("Sessions", "logs_sessions", fn="log.sess"),
        _i("Bulk jobs", "bulk_jobs", ["bulk_jobs"]),
        _i("Payment gateway", "pgw_log", ["pgw_log"], fn="log.pgw", office=True),
        _i("Messages", "messages", none_of=["channel"], module=("sms", "email")),
        # the office bKash number's SMS (with its balance): administrators only, like Settings > bKash SMS
        _i("Modem SMS log", "gsm_log", admin=True),
    ]),
    _g("notes", "Notes", "note", endpoint="notes", module="notes"),
    _g("notices", "Notices", "alert", endpoint="notices", module="notices", match=["notices", "notice_save", "notice_delete"]),
    _g("reports", "Reports", "chart", module="reports", items=[      # same ticks as the page's own tabs (mod_reports)
        _i("Traffic", "reports", args={"tab": "traffic"}, fn="rep.bandwidth"),
        _i("Collection", "reports", args={"tab": "collection"}, fn="rep.payment"),
        _i("Customers", "reports", args={"tab": "customers"}, fn="rep.sales"),
        _i("Seller profit", "reports", args={"tab": "profit"}, fn="rep.sales"),
        _i("Server", "reports", args={"tab": "server"}, admin=True),
        _i("BTRC Report", "btrc_report", ["btrc_report", "btrc_settings", "btrc_xlsx"], fn="rep.btrc", office=True),
    ]),
    _g("docs", "Documents", "folder", endpoint="documents", module="documents"),
    _g("zones", "Department/Zone", "briefcase", endpoint="org", module="zones"),
    _g("settings", "Settings", "sliders", endpoint="settings", admin=True,
       match=["settings", "settings_email", "settings_sms", "settings_automation", "settings_software", "settings_logs", "settings_modules", "settings_gateway", "settings_subscriber", "settings_subscriber_portal", "settings_user", "settings_partners", "settings_backup", "settings_expired", "settings_theme"]),
]


# pages under the Subscribers menu outside its own items (a subscriber's profile and its sub-pages)
WIDE_EXTRA = ("subscriber_edit", "subscriber_new", "subscriber_activation", "subscriber_view", "diagnose_page",
              "ticket_report", "tech_work")   # wide tables: use the whole width


def full_width():
    """Subscribers menu pages (every item and the pages under them) use the whole width, with the sidebar open too."""
    ep = request.endpoint or ""
    grp = next(gr for gr in STRUCTURE if gr["key"] == "subs")
    return ep in WIDE_EXTRA or any(ep in it["match"] for it in grp["items"])


def _active(item, endpoint):
    if endpoint not in item["match"]:
        return False
    if any(request.args.get(k) != v for k, v in item["args"].items()):
        return False
    return not any(request.args.get(k) for k in item["none_of"])


def _allowed(key):
    if key == "coa":
        import mod_coa
        return mod_coa.allowed()
    if key == "ticket_admin":
        return g.me["role"] in ("admin", "manager")
    if key == "techwork":                 # technicians (their own), admin / manager, resellers (the technicians they added)
        return g.me["role"] in ("technician", "admin", "manager") + tuple(core.SELLER_ROLES)
    if key == "jobs":                     # office staff and any technician (a reseller's own too), never resellers
        return g.me["role"] not in core.SELLER_ROLES and g.me["role"] != "collector" and core.can("tickets")
    if key == "collector":                # the bill collector's own pages
        return g.me["role"] == "collector" and core.can_fn("col.module")
    if key == "baki":                     # what customers owe a seller: the sellers themselves and the administrator
        return g.me["role"] == "admin" or g.me["role"] in core.SELLER_ROLES
    if key == "collections":              # whoever hires collectors: administrators, resellers / sub-resellers / retailers
        return g.me["role"] == "admin" or g.me["role"] in core.SELLER_ROLES
    return False


def build():
    endpoint = request.endpoint or ""
    is_admin = g.me["role"] == "admin"
    # office-only menu items are hidden from resellers and from a reseller's own technician
    seller = g.me["role"] in core.SELLER_ROLES or core.seller_boss() is not None
    out = []
    switched_off = core.modules_off()     # Settings > Software Modules: the whole group goes, its extra links too
    for grp in STRUCTURE:
        if grp["module"] in switched_off or grp["key"] in switched_off:     # key: Job alerts, App Notification
            continue
        if grp["admin"] and not is_admin:
            continue
        if grp.get("office") and seller:
            continue
        if grp.get("techs") and g.me["role"] in core.SELLER_ROLES:
            continue                      # office staff and technicians (a reseller's own too), never resellers
        if grp["fn"] and not grp["sellers"] and not any(core.can_fn(k) for k in (
                (grp["fn"],) if isinstance(grp["fn"], str) else grp["fn"])):
            continue
        if grp["key"] == "mypkg" and (seller or g.me["role"] in core.ROLE_LOCKS) and not core.can_fn("pkg.module"):
            continue                      # Users > Roles > My Packages > Module
        if grp["sellers"] and (g.me["role"] not in core.SELLER_ROLES or not core.can_fn(grp["fn"])):
            continue
        mod_ok = not grp["module"] or core.can(grp["module"])
        if not mod_ok and not any(it.get("own") or it.get("allow") for it in grp["items"] or []):
            continue
        if grp["module"] == "plans" and g.me["role"] in core.SELLER_ROLES:
            continue                      # sellers see their packages under My Packages only
        node = {"key": grp["key"], "label": grp["label"], "icon": grp["icon"]}
        if grp["items"] is not None:
            kids = []
            off = core.tiers_off()
            for it in grp["items"]:
                if it.get("tier") in off:
                    continue
                if it.get("office") and seller:
                    continue
                if it.get("allow"):
                    if not _allowed(it["allow"]):
                        continue
                    kids.append({"label": it["label"], "url": url_for(it["endpoint"], **it["args"]), "active": _active(it, endpoint)})
                    continue
                if it.get("own"):              # same rule as the page itself (mod_ledger / mod_bkash_report _allowed)
                    if not (core.can_fn(it["own"]) if seller else (mod_ok or core.can_fn(it["own"]))):
                        continue
                elif not mod_ok:
                    continue
                if it["module"] and not core.can(it["module"]):
                    continue
                if it["fn"] and not any(core.can_fn(k) for k in ((it["fn"],) if isinstance(it["fn"], str) else it["fn"])):
                    continue
                if it["admin"] and not is_admin:
                    continue
                kids.append({"label": core.tier_name(it["tier"], True) if it.get("tier") else it["label"], "url": url_for(it["endpoint"], **it["args"]),
                             "active": _active(it, endpoint)})
            if not kids:
                continue
            node["children"] = kids
            node["active"] = node["open"] = any(k["active"] for k in kids)
        else:
            node["url"] = url_for(grp["endpoint"])
            node["active"] = endpoint in grp["match"]
        out.append(node)
    return out


# Phone bottom navigation (DESIGN.md B6): four shortcuts picked from build() output, so the
# permission filtering above is never bypassed, plus a "More" button that opens the full menu.
_BOTTOM = {
    "staff": [("dashboard", "Home", "home"), ("subscribers", "Subscribers", "users3"),
              ("online", "Online", "activity"), ("payments", "Payments", "dollar")],
    "tech": [("dashboard", "Home", "home"), ("jobs", "My jobs", "ticket"),
             ("customer_map", "Map", "pin"), ("subscribers", "Customers", "users3")],
    "collector": [("collect", "Due list", "wallet"), ("collect_map", "Map", "pin"),
                  ("collect_report", "My cash", "dollar"), ("subscribers", "Customers", "users3")],
    "seller": [("dashboard", "Home", "home"), ("subscribers", "Subscribers", "users3"),
               ("subscriber_activation", "Activate", "bolt"), ("add_balance", "Balance", "wallet")],
}


def bottom_nav(nodes=None):
    """Up to 4 {label, url, icon, active} shortcuts for the phone bottom bar, from build() nodes."""
    nodes = build() if nodes is None else nodes
    if not nodes:
        return []
    by_url, group_active = {}, {}
    for node in nodes:
        if node.get("url"):
            by_url[node["url"]] = node.get("active", False)
        for kid in node.get("children") or []:
            by_url.setdefault(kid["url"], kid.get("active", False))
            if kid.get("active"):
                group_active[node["key"]] = True
    # two seller shortcuts are pages, not menu items; gate them exactly as the dashboard does
    extra_ok = {"subscriber_activation": lambda: core.can("subscribers", "edit"),
                "add_balance": lambda: g.me["role"] in core.SELLER_ROLES}
    want = _BOTTOM["seller" if g.me["role"] in core.SELLER_ROLES else (g.me["role"] if g.me["role"] in ("collector",) else (
        "tech" if g.me["role"] == "technician" else "staff"))]
    out = []
    for endpoint, label, icon in want:
        try:
            url = url_for(endpoint)
        except Exception:
            continue
        if url in by_url:
            active = by_url[url] or (endpoint == "subscribers" and group_active.get("subs", False))
        elif endpoint in extra_ok and extra_ok[endpoint]():
            active = (request.endpoint or "") == endpoint
        else:
            continue                       # not in this user's menu: skip the slot, never invent a link
        out.append({"label": label, "url": url, "icon": icon, "active": bool(active)})
    return out[:4]
