"""Subscriber tools: renew helper, activation by username, grace period, MAC binding, extra service charges."""
import re
from datetime import date, datetime, timedelta

from flask import abort, flash, g, jsonify, redirect, render_template, request, url_for

import core
import db
import radius
from core import audit, commit, get_db, insert, pager, q, route, x

MAC_RE = re.compile(r"^[0-9A-Fa-f]{2}([:\-.]?[0-9A-Fa-f]{2}){5}$")


def norm_mac(text):
    text = (text or "").strip()
    if not text:
        return ""
    if not MAC_RE.match(text):
        raise ValueError("A MAC address looks like AA:BB:CC:DD:EE:FF.")
    h = re.sub(r"[^0-9A-Fa-f]", "", text).upper()
    return ":".join(h[i:i + 2] for i in range(0, 12, 2))


def _plan(plan_id):
    return q("SELECT * FROM plans WHERE id = %s", (plan_id,), one=True) if plan_id else None


def fixed_expiry(new_expiry, base, day):
    """Snap to the chosen day of the month (clamped to the month's length); never earlier than the start."""
    import calendar
    last = calendar.monthrange(new_expiry.year, new_expiry.month)[1]
    snapped = new_expiry.replace(day=min(int(day), last))
    if snapped <= base:
        y, m = (snapped.year + (snapped.month == 12), snapped.month % 12 + 1)
        snapped = date(y, m, min(int(day), calendar.monthrange(y, m)[1]))
    return snapped


def add_months(base, months):
    """Calendar months: 31 Jan + 1 month = 28/29 Feb, 15 Mar + 1 month = 15 Apr (day is clamped to the month's length)."""
    import calendar
    total = base.year * 12 + base.month - 1 + months
    y, m = divmod(total, 12)
    return date(y, m + 1, min(base.day, calendar.monthrange(y, m + 1)[1]))


def plan_expiry(plan, base, days, monthly=False):
    """New expiry for a renewal. When the days are the package's own length, months and years are real calendar
    months and years (not 30 or 365 days); a custom number of days is added as plain days.
    monthly (the customer's reseller has Monthly renew): a 30 / 60 / 90 ... day package renewed for its own length
    becomes 1 / 2 / 3 calendar months (5 Jan -> 5 Feb, 31 Jan -> 28 Feb); the price stays the package's."""
    full = int((plan or {}).get("validity_days") or 0)
    if plan and plan.get("duration_type") in ("month", "year") and plan.get("duration") and days == full:
        n = int(plan["duration"]) * (12 if plan["duration_type"] == "year" else 1)
        return add_months(base, n)
    if monthly and full and days == full and full % 30 == 0:
        return add_months(base, full // 30)
    return base + timedelta(days=days)


MONTHLY_KEY = "sub.monthly_renew"     # Users > Roles > (Reseller ...) > Subscriber > Monthly Renew


def role_monthly(cur, role):
    """Is Monthly Renew ticked for this reseller / sub-reseller / retailer role? (off unless ticked)"""
    if role not in core.SELLER_ROLES:
        return False
    cur.execute("SELECT allowed FROM role_funcs WHERE role = %s AND fkey = %s", (role, MONTHLY_KEY))
    r = cur.fetchone()
    return bool(r and r["allowed"])


def monthly_for(sub):
    """Does this customer's reseller / sub-reseller / retailer renew by calendar month (Monthly Renew on their role)?"""
    who = (sub or {}).get("created_by")
    if not who:
        return False
    r = q("SELECT role FROM panel_admins WHERE username = %s", (who,), one=True)
    if not r:
        return False
    with get_db().cursor() as cur:
        return role_monthly(cur, r["role"])


def renew_until(sub, days, exact=False):
    """The new expiry date a renewal of `days` gives `sub` (on sub["plan_id"]): counted from today, or from the current
    expiry when that is later. do_renew saves it; the Activation window shows it before anything is saved.
    exact=True: a date the person typed, as plain days (no whole-month or fixed-day rounding)."""
    base = max(sub["expiry_date"] or date.today(), date.today())
    if exact:
        return base + timedelta(days=days)
    plan = _plan(sub["plan_id"])
    new_expiry = plan_expiry(plan, base, days, monthly=monthly_for(sub))
    # the fixed day is for whole periods, which are paid as whole periods: a few days are paid as a few days, so they give
    # just those days (review 2026-12-26: 1 day's cost used to give up to a month)
    if plan and plan.get("fixed_expire_day") and days % int(plan["validity_days"] or 30) == 0:
        new_expiry = fixed_expiry(new_expiry, base, plan["fixed_expire_day"])
    return new_expiry


_KEEP = object()
TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def _clock(hhmm):
    """'15:30' -> '3:30 PM' (how times are shown in the panel)."""
    h, m = (int(v) for v in hhmm.split(":")[:2])
    return "%d:%02d %s" % (h % 12 or 12, m, "AM" if h < 12 else "PM")


def time_hidden():
    """Custom Expiry - Disable Time ticked: this person picks the date only (never the administrator)."""
    return g.me["role"] != "admin" and core.can_fn("sub.custom_expiry_nt")


def end_moment(sub, plan):
    """When the account ends now: the expiry date at the subscriber's time, else the package's, else 23:59:59."""
    if not sub.get("expiry_date"):
        return None
    at = sub.get("expiry_time") or (plan or {}).get("fixed_expire_time") or "23:59"
    h, m = (int(v) for v in at.split(":")[:2])
    return datetime.combine(sub["expiry_date"], datetime.min.time()).replace(hour=h, minute=m, second=59 if at == "23:59" else 0)


def new_end_time(sub, plan, custom=False, custom_time=""):
    """The time of day the new expiry ends at ("HH:MM", or None = the package's fixed time / end of the day): the time
    typed with a custom date; otherwise the moment of activation, unless the account is still running (then its time
    is kept) or the package has its own fixed time. sub is the customer as they are now (their current package)."""
    if custom:
        return custom_time or datetime.now().strftime("%H:%M")
    if plan.get("fixed_expire_time"):
        return None
    running = end_moment(sub, _plan(sub["plan_id"]))
    return sub.get("expiry_time") if running and running > datetime.now() else datetime.now().strftime("%H:%M")


def do_renew(sub, days, amount, method="cash", note="", notify=True, exact=False, expiry_time=_KEEP, from_balance=0.0,
             prev_plan_id=_KEEP, swap=0, keep_status=False):
    """Add days (from today, or from the current expiry if it is later), activate and record the payment.
    exact=True uses a date the person typed as it is (no whole-month or fixed-day rounding).
    expiry_time: "HH:MM" (or None for the package's time / end of day) to store with the new expiry; left out, the
    subscriber's stored time is kept.
    swap: only the package changes, `amount` is for these days left (plan_switch): the expiry stays as it is.
    keep_status: a suspended customer stays suspended (change_package); otherwise the account becomes active."""
    # the expiry as it is in the database now, locked until the commit: an auto renew (or a second payment) that ran
    # since this customer was read is counted from, never overwritten
    fresh = q("SELECT expiry_date, expiry_time, status FROM subscribers WHERE id = %s FOR UPDATE", (sub["id"],), one=True)
    if fresh:
        sub = dict(sub, **fresh)
    base = max(sub["expiry_date"] or date.today(), date.today())
    plan = _plan(sub["plan_id"])
    new_expiry = sub["expiry_date"] if swap else renew_until(sub, days, exact)
    status = "suspended" if keep_status and sub["status"] == "suspended" else "active"
    x("UPDATE subscribers SET expiry_date = %s, status = %s WHERE id = %s", (new_expiry, status, sub["id"]))
    if expiry_time is not _KEEP:
        x("UPDATE subscribers SET expiry_time = %s WHERE id = %s", (expiry_time, sub["id"]))
    # what a reseller / sub-reseller / retailer paid for this package (set by charge_me just before), kept for the profit report
    charged = g.pop("charged", None) or (None, None, (), 1)
    # prev_*: what this renewal changed, so Revert Last Invoice can put it back; from_balance: what it took from (or,
    # negative, added to) the customer's balance
    pay_id = insert("INSERT INTO payments (subscriber_id, username, amount, days_added, method, note, period_to, "
                    "received_by, payer_id, cost, prev_expiry, prev_expiry_time, prev_status, from_balance, prev_plan_id, cost_paid, swap_days, seller_id) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, " + db.PAY_SELLER + ")",
                    (sub["id"], sub["username"], amount, 0 if swap else (new_expiry - base).days, method[:32], note[:255], new_expiry,
                     g.me["username"], charged[0], charged[1], sub.get("expiry_date"), sub.get("expiry_time"),
                     sub.get("status"), round(float(from_balance or 0), 2),
                     sub.get("plan_id") if prev_plan_id is _KEEP else prev_plan_id, charged[3], swap or None, sub["id"]))
    g.last_payment = pay_id
    if charged[2]:
        with get_db().cursor() as cur:
            save_credits(cur, pay_id, charged[2])
    with get_db().cursor() as cur:
        # renewed out of the expired / disabled policy: sync_subscriber queues the reconnect (radius.py)
        radius.sync_subscriber(cur, sub["username"], plan, status, new_expiry, sub["static_ip"])
    if notify:
        core.notify("payment", sub["id"], {"amount": core.fmt_money(amount)}, key=pay_id)
    import appnotify             # in the customer's app, always (the SMS / email switch above is separate)
    if (amount or not swap) and status == "active":      # it says until when the internet runs
        with get_db().cursor() as cur:
            appnotify.payment(cur, sub["id"], amount, new_expiry, core.cfg().get("currency"), pay_id, g.me["username"])
    return new_expiry


def _price_of(cur, user_id, plan_id):
    """What this person pays for the package (Users > Assign Packages), or None when no price is set."""
    cur.execute("SELECT price FROM user_plans WHERE user_id = %s AND plan_id = %s", (user_id, plan_id))
    r = cur.fetchone()
    try:
        return round(float(r["price"]), 2) if r and r["price"] is not None else None
    except (TypeError, ValueError):
        return None


def seller_cost(cur, seller_id, plan_id, days=None, old=None):
    """What the seller pays for one activation: their price for the package (Users > the seller > Packages), or the
    package's own price when none is set for them (never free by mistake; an explicit 0 stays free). A renewal for
    more or fewer days than the package's own length costs that share of it (60 days of a 30-day package = 2x).
    None when there is no package.
    old: the package the customer leaves while it still runs: only the difference for the `days` left, never below 0 (plan_switch)."""
    if not plan_id:
        return None
    if old:
        return _difference(*[(seller_cost(cur, seller_id, p) or 0, _full_days(cur, p)) for p in (plan_id, old)], days=days)
    cost = _price_of(cur, seller_id, plan_id)
    cur.execute("SELECT price, validity_days FROM plans WHERE id = %s", (plan_id,))
    plan = cur.fetchone()
    if not plan:
        return cost
    if cost is None:
        cost = round(float(plan["price"] or 0), 2)
    full = int(plan["validity_days"] or 0)
    if days and full and int(days) != full:
        cost = round(cost * int(days) / full, 2)
    return cost


def _full_days(cur, plan_id):
    cur.execute("SELECT validity_days FROM plans WHERE id = %s", (plan_id,))
    return int((cur.fetchone() or {}).get("validity_days") or 30)


def _difference(new, old, days):
    """new / old: (price, days it is for). What `days` cost more on the new package, never below 0."""
    return round(max(new[0] / new[1] - old[0] / old[1], 0.0) * days, 2)


def plan_switch(sub, plan):
    """The days left when this activation changes the package of an account that still runs, else 0 (Mid-Period Package Change,
    owner's rule 2026-12-26): the customer and the seller pay only the difference between the two packages for these days, the
    expiry stays, and nothing is returned for a cheaper package. A suspended account with days left counts too. The last day is
    one day."""
    if not sub.get("plan_id") or not sub.get("expiry_date") or plan["id"] == sub["plan_id"]:
        return 0
    end = end_moment(sub, _plan(sub["plan_id"]))
    return max((sub["expiry_date"] - date.today()).days, 1) if end > datetime.now() else 0


def switch_price(sub, plan, days):
    """What the customer pays for plan_switch()."""
    old = _plan(sub["plan_id"])
    return _difference(*[(customer_price(sub, p), int(p["validity_days"] or 30)) if p else (0, 30) for p in (plan, old)], days=days)


def switch_refused(sub, custom=False):
    """Why this person cannot change a running package here, or ''."""
    until = sub["expiry_date"].strftime("%d %b %Y")
    if not core.can_fn("sub.mid_change"):
        return ("%s's package is still running until %s. Changing the package before then needs the Mid-Period Package Change permission."
                % (sub["username"], until))
    if custom:
        return ("%s's package is still running until %s: change the package without Custom Expiry first (the date stays), then renew."
                % (sub["username"], until))
    return ""


_VOID_NOTES = ("Void of renewal #", "Reverted renewal #")       # voidlib; the second: lines from before voids


def money_parts(cur, sid):
    """What a customer's balance is made of, from their ledger. One rule for every renewal, by hand or automatic (owner's
    rule, 2026-12-25): the money in the customer's account pays the renewal, the company keeps the package cost and the
    rest is the seller's profit. Returns
      part:   how much of the balance pays the seller's package cost: top-ups by the seller or the office (old ones too),
              extra cash the seller was debited for, bKash paid to the company, a balance older than the ledger. Left out is
              only money the seller already holds, because counting it would give it to them twice: extra cash from before
              sellers were debited for it, and a bKash SMS from before this rule (it was credited to the seller);
      direct: of `part`, what the customer sent straight to the company (bKash SMS, a voided online payment). It never goes
              into a seller's balance;
      used:   {ledger line id: how much of `part` the line used}.
    A renewal uses `direct` first, then the rest of `part`, then the other money. Call it with the customer's row locked."""
    cur.execute("SELECT id, amount, balance_after, kind, note, sms_id, collection_id, seller_part, direct_part FROM sub_ledger "
                "WHERE subscriber_id = %s ORDER BY id", (sid,))
    rows = cur.fetchall()
    if rows:                                         # a balance that was there before the first line
        part = float(rows[0]["balance_after"] or 0) - float(rows[0]["amount"] or 0)
    else:                                            # ...or that has no line at all
        cur.execute("SELECT balance FROM subscribers WHERE id = %s", (sid,))
        part = float((cur.fetchone() or {}).get("balance") or 0)
    part, direct = round(max(part, 0.0), 2), 0.0
    used, by_amount = {}, {}
    for r in rows:
        amount, note = round(float(r["amount"] or 0), 2), r["note"] or ""
        held = r["sms_id"] or r["collection_id"] or note.startswith(("Extra from activation payment", "Collected by ")) or (
            note.startswith("bKash ") and "(SMS)" in note)
        if r["seller_part"] is not None:             # the line says it itself
            part += float(r["seller_part"])
            direct += float(r["direct_part"] or 0)
        elif note.startswith(_VOID_NOTES):           # gives back what the renewal used; or takes back its extra cash
            back = by_amount.get(amount, (0, 0)) if amount > 0 else (0, 0)
            part, direct = part + back[0], direct + back[1]
        elif r["kind"] == "reversal" and not r["sms_id"]:
            part += amount
        elif amount < 0:
            take = round(min(part, -amount), 2)
            first = round(min(direct, take), 2)
            used[r["id"]], by_amount[-amount] = take, (take, first)
            part, direct = part - take, direct - first
        elif not held:
            part += amount
        part = round(min(max(part, 0.0), max(float(r["balance_after"] or 0), 0.0)), 2)
        direct = round(min(max(direct, 0.0), part), 2)
    return {"part": part, "direct": direct, "used": used}


def seller_money(cur, sid):
    """(how much of the customer's balance pays the seller's package cost, {ledger line id: how much of it the line used})."""
    m = money_parts(cur, sid)
    return m["part"], m["used"]


def deposit_extra(sub, amount, label):
    """Cash received beyond the price goes into the customer's balance. The seller who holds that cash pays it in from their
    own balance, as with Add Balance (owner's rule, 2026-12-25: before, a seller could write cash that never came and take
    it off the balance as their own money). Returns (seller id or 0, None), or (0, why) when their balance is too low."""
    payer = core.balance_payer(sub)
    if not payer:
        return 0, None
    ok, have = core.seller_pays(amount, "Extra cash of %s: %s" % (sub["username"], label), uid=payer["id"])
    if ok:
        return payer["id"], None
    return 0, ("%s balance (%.2f) is lower than the extra %.2f that goes into the customer's balance. Add balance first, or take "
               "only what is needed" % ("your" if payer["id"] == g.me["id"] else payer["username"] + "'s", have, amount))


def add_due(sub, who, short):
    """Customer Baki: the seller put in `short` for the renewal just booked (g.last_payment); the customer owes it to them."""
    if short and who and g.get("last_payment"):
        x("INSERT INTO seller_dues (seller_id, subscriber_id, username, payment_id, amount, created_by) VALUES (%s, %s, %s, %s, %s, %s)",
          (who["id"], sub["id"], sub["username"], g.last_payment, short, g.me["username"]))


def cover_ok(short):
    """Has the person confirmed that this much leaves the seller's balance? The page asks and sends the amount it showed."""
    try:
        return round(float(request.form.get("cover_ok") or 0), 2) + 0.005 >= short
    except ValueError:
        return False


def charge_seller(cur, seller_id, plan_id, label, by, days=None, credits=None, paid=0.0, short=0.0, old=None):
    """Take the seller's package price (seller_cost) from their balance for one activation or renewal and write it in
    their ledger, then give each seller above them their margin (credit_upline). Returns None when done (or when the
    price is 0), or a short reason when their balance is too low. credits: a list that gets (user_id, amount) for each
    margin given, so the payment can keep them (save_credits) and Revert Last Invoice can take them back.
    paid: the part of this renewal that the money in the customer's account pays (seller_money). It pays the cost first
    and what is left is the seller's profit; only when it is less than the cost does the seller pay the difference.
    short: what the customer's balance lacks for a renewal paid from it. The seller puts it in (a line of its own in their
    ledger), so it counts as paid too. (Owner's rule, 2026-12-25.)"""
    cost = seller_cost(cur, seller_id, plan_id, days, old)
    if paid > 0 or short > 0:
        gain = round(paid + short - (cost or 0), 2)
        net = round(gain - short, 2)
        cur.execute("UPDATE panel_admins SET balance = balance + %s WHERE id = %s AND (%s >= 0 OR balance + %s >= 0)",
                    (net, seller_id, net, net))
        low = net and cur.rowcount != 1
        cur.execute("SELECT balance FROM panel_admins WHERE id = %s", (seller_id,))
        after = float((cur.fetchone() or {}).get("balance") or 0)
        if low:
            return "balance (%.2f) is lower than the rest of the package cost (%.2f)" % (after, -net)
        got = []
        # two lines when the seller also covers what is missing: the profit first, so no line goes below zero
        for part, bal, why in ((gain, after + short, "profit" if gain > 0 else "rest of the package cost"),
                               (-short, after, "%.2f missing in the customer's balance" % short)):
            if part:
                cur.execute("INSERT INTO user_ledger (user_id, amount, balance_after, method, note, created_by) VALUES (%s, %s, %s, %s, %s, %s)",
                            (seller_id, part, round(bal, 2), "profit" if part > 0 else "activation", ("%s: %s" % (label, why))[:255], by))
                got.append((seller_id, part))
        if cost:
            got += credit_upline(cur, seller_id, plan_id, cost, label, by, days, old)
        if credits is not None:
            credits.extend(got)
        return None
    if not cost:
        return None
    cur.execute("UPDATE panel_admins SET balance = balance - %s WHERE id = %s AND balance >= %s", (cost, seller_id, cost))
    if cur.rowcount != 1:
        cur.execute("SELECT balance FROM panel_admins WHERE id = %s", (seller_id,))
        r = cur.fetchone()
        return "balance (%.2f) is lower than the package cost (%.2f)" % (float(r["balance"] or 0) if r else 0.0, cost)
    cur.execute("SELECT balance FROM panel_admins WHERE id = %s", (seller_id,))
    after = cur.fetchone()
    cur.execute("INSERT INTO user_ledger (user_id, amount, balance_after, method, note, created_by) "
                "VALUES (%s, %s, %s, 'activation', %s, %s)",
                (seller_id, -cost, list(after.values())[0] if after else 0, label[:255], by))
    got = credit_upline(cur, seller_id, plan_id, cost, label, by, days, old)
    if credits is not None:
        credits.extend(got)
    return None


def credit_upline(cur, seller_id, plan_id, cost, label, by, days=None, old=None):
    """A sub-reseller's / retailer's balance came from the seller above them, so each seller above gets their margin
    back when the one below pays for a package: what the one below paid minus their own price for it (a reseller at 400
    whose sub-reseller pays 450 gets 50; up the whole chain). Returns [(user_id, amount)]."""
    out, child, child_cost = [], seller_id, cost
    for _ in range(6):                        # reseller > sub-reseller > retailer; a guard against a parent loop
        cur.execute("SELECT p.id, p.role FROM panel_admins c JOIN panel_admins p ON p.id = c.parent_id WHERE c.id = %s", (child,))
        up = cur.fetchone()
        if not up or up["role"] not in core.SELLER_ROLES:
            break
        up_cost = seller_cost(cur, up["id"], plan_id, days, old) or 0
        margin = round(child_cost - up_cost, 2)
        if margin > 0:
            cur.execute("UPDATE panel_admins SET balance = balance + %s WHERE id = %s", (margin, up["id"]))
            cur.execute("SELECT balance FROM panel_admins WHERE id = %s", (up["id"],))
            cur.execute("INSERT INTO user_ledger (user_id, amount, balance_after, method, note, created_by) "
                        "VALUES (%s, %s, %s, 'profit', %s, %s)",
                        (up["id"], margin, float(cur.fetchone()["balance"]), ("Profit: " + label)[:255], by))
            out.append((up["id"], margin))
        child, child_cost = up["id"], up_cost
    return out


def save_credits(cur, payment_id, credits):
    """Keep the margins a payment gave the sellers above (credit_upline), for the profit report and for revert."""
    for uid, amount in credits or ():
        cur.execute("INSERT INTO payment_credits (payment_id, user_id, amount) VALUES (%s, %s, %s)", (payment_id, uid, amount))


def payer_for(sub):
    """Who pays the package price when this customer is activated: the seller who owns the customer (when the office,
    or a seller above the owner, does it), or the seller doing it for a customer of their own. None when nobody is
    charged. A seller above the owner then gets their margin (credit_upline)."""
    owner = q("SELECT id, username, role FROM panel_admins WHERE username = %s", (sub.get("created_by"),), one=True)
    if g.me["role"] in core.SELLER_ROLES:
        names = core.my_downline() or ()
        if owner and owner["id"] != g.me["id"] and owner["role"] in core.SELLER_ROLES and owner["username"] in names:
            return {"id": owner["id"], "username": owner["username"], "mine": False}
        return {"id": g.me["id"], "username": g.me["username"], "mine": True}
    if owner and owner["role"] in core.SELLER_ROLES:
        return {"id": owner["id"], "username": owner["username"], "mine": False}
    return None


def charge_me(sub, label, days=None, used=0.0, short=0.0, held=0.0, old=None):
    """Take the package price from whoever pays for this activation (see payer_for). Returns None when done or when
    nobody is charged, or a sentence saying whose balance is too low. used: what this renewal takes from the customer's
    balance; what counts of it pays the price (seller_money; charge_seller, paid).
    short: what that balance lacks, put in by the seller (charge_seller, short).
    held: money for this renewal that came straight to the company (a bKash SMS): it counts as paid too.
    old: the package left while it still ran (seller_cost)."""
    g.pop("charged", None)
    payer = payer_for(sub)
    if not payer:
        return None
    if not payer["mine"]:
        label = "%s (by %s)" % (label, g.me["username"])
    credits = []
    with get_db().cursor() as cur:
        paid = min(seller_money(cur, sub["id"])[0], round(float(used), 2)) if used > 0 else 0.0
        paid = round(paid + held, 2)
        why = charge_seller(cur, payer["id"], sub["plan_id"], label, g.me["username"], days, credits, paid, short, old)
    if why:
        return ("your " if payer["mine"] else "%s's " % payer["username"]) + why
    with get_db().cursor() as cur:
        cost = seller_cost(cur, payer["id"], sub["plan_id"], days, old) if sub.get("plan_id") else None
    if cost or paid or short:      # cost_paid = 0: the seller's line is in the credits, so a void does not refund the cost as well
        g.charged = (payer["id"] if cost else None, cost or None, credits, 0 if paid or short else 1)
    return None


def charge_info(sub, days=None, old=None):
    """What the activation window shows: {'cost', 'who', 'mine', 'balance', 'low', 'given'} or None. given: how much of the
    customer's balance pays the package cost (seller_money, charge_seller)."""
    payer = payer_for(sub)
    if not payer or not sub.get("plan_id"):
        return None
    with get_db().cursor() as cur:
        cost = seller_cost(cur, payer["id"], sub["plan_id"], days, old)
        cur.execute("SELECT balance FROM panel_admins WHERE id = %s", (payer["id"],))
        r = cur.fetchone()
        given = seller_money(cur, sub["id"])[0]
    if not cost:
        return None
    bal = float(r["balance"] or 0) if r else 0.0
    return {"cost": cost, "who": payer["username"], "mine": payer["mine"], "balance": bal, "low": bal < cost, "given": given}


def _own(sub):
    """Sellers may only touch their own downline's customers."""
    names = core.my_downline()
    if names is not None and sub["created_by"] not in names:
        abort(403)


# ===================================================================== activation window
def _state(sub):
    if sub["status"] == "suspended":
        return "suspended"
    if sub["expiry_date"]:
        try:
            end = end_moment(sub, {"fixed_expire_time": sub.get("plan_time")})
        except (TypeError, ValueError):
            end = None
        if (end and end < datetime.now()) or (not end and sub["expiry_date"] < date.today()):
            return "expired"
    return "active"


def _visible_subs(where, args):
    """Subscribers the signed-in person may activate (a seller only sees their own downline's customers)."""
    names = core.my_downline()
    if names is not None:
        where += " AND created_by IN (" + ",".join(["%s"] * len(names)) + ")"
        args = list(args) + list(names)
    return q("SELECT id, username, full_name, phone, status, plan_id, expiry_date, expiry_time, created_by, balance, "
             "(SELECT p.fixed_expire_time FROM plans p WHERE p.id = subscribers.plan_id) AS plan_time FROM subscribers WHERE " + where +
             " ORDER BY username LIMIT 15", args)


def _ends_text(r):
    """'17 Jan 2027 11:59 PM': the date and the time the package ends (the customer's own time, else the package's,
    else the end of the day), as the subscriber list shows it."""
    if not r.get("expiry_date"):
        return ""
    try:
        end = end_moment(r, {"fixed_expire_time": r.get("plan_time")})
    except (TypeError, ValueError):
        return r["expiry_date"].strftime("%d %b %Y")
    return end.strftime("%d %b %Y") + " " + _clock(end.strftime("%H:%M"))


def _sub_json(r):
    return {"id": r["id"], "code": core.sub_code(r["id"]), "username": r["username"], "name": r["full_name"] or "", "phone": r.get("phone") or "", "state": _state(r),
            "plan_id": r["plan_id"],
            "expiry": _ends_text(r),
            "expiry_iso": r["expiry_date"].isoformat() if r["expiry_date"] else "",
            # the time the account ends at now: the Custom Expiry boxes start on this date and time (time only = free)
            "expiry_time": (r.get("expiry_time") or r.get("plan_time") or "23:59")[:5] if r["expiry_date"] else "",
            "time_only_ok": bool(r["expiry_date"] and r["expiry_date"] >= date.today())}


def _time_only(sub, expiry_text):
    """Custom Expiry on the customer's current expiry date (not yet past): only the time of day changes, and nothing is
    charged (the owner's rule, Dec 2026). A later date is a renewal, charged pro rata as before."""
    return bool(sub.get("expiry_date") and sub["expiry_date"] >= date.today() and (expiry_text or "").strip() == sub["expiry_date"].isoformat())


def _time_only_change(sub, plan, custom_time):
    """Move only the end time of a running account, on the same date. (ok, message); commits on success."""
    if time_hidden():
        return False, "You may only pick a date: pick one after %s." % sub["expiry_date"].strftime("%d %b %Y")
    if plan["id"] != sub["plan_id"]:
        return False, "On the same date only the time can change: keep the current package, or pick a later date to change it."
    if not TIME_RE.match(custom_time or ""):
        return False, "Enter the new expiry time as HH:MM."
    old = (sub.get("expiry_time") or plan.get("fixed_expire_time") or "23:59")[:5]
    h, m = (int(v) for v in custom_time.split(":"))
    if datetime.combine(sub["expiry_date"], datetime.min.time()).replace(hour=h, minute=m) <= datetime.now():
        return False, "%s %s has already passed: pick a later time, or a later date." % (sub["expiry_date"].strftime("%d %b %Y"), _clock(custom_time))
    if custom_time == old:
        return False, "Nothing changed: %s already ends at %s on %s." % (sub["username"], _clock(old), sub["expiry_date"].strftime("%d %b %Y"))
    x("UPDATE subscribers SET expiry_time = %s WHERE id = %s", (custom_time, sub["id"]))   # before the sync, which reads it
    with get_db().cursor() as cur:
        radius.sync_subscriber(cur, sub["username"], plan, sub["status"], sub["expiry_date"], sub["static_ip"])
    audit("expiry_time_changed", sub["username"], "%s %s -> %s, same date, nothing charged"
          % (sub["expiry_date"].isoformat(), old, custom_time))
    commit()
    return True, ("Only the time changed: %s is active until %s %s. Nothing was charged."
                  % (sub["username"], sub["expiry_date"].strftime("%d %b %Y"), _clock(custom_time)))


@route("/subscribers/activation", module="subscribers", need="edit")
def subscriber_activation():
    plans = core.filter_plans(q("SELECT * FROM plans ORDER BY download_mbps, label"))
    pre = None
    if request.args.get("username"):
        rows = _visible_subs("username = %s", (request.args["username"].strip(),))
        pre = _sub_json(rows[0]) if rows else None
    return render_template("subscriber_activation.html", plans=plans, pre=pre, today=date.today(),
                           back=core.safe_next(request.args.get("next")))


@route("/subscribers/lookup", module="subscribers", need="edit")
def subscriber_lookup():
    """Typing in the Subscriber box: matching customers, plus what the seller pays when a package is chosen."""
    term = request.args.get("q", "").strip()[:64]
    if len(term) < 2:
        return jsonify({"items": []})
    like = "%" + term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    rows = _visible_subs("(username LIKE %s OR full_name LIKE %s OR phone LIKE %s)", (like, like, like))
    return jsonify({"items": [_sub_json(r) for r in rows]})


PAY_METHODS = ("cash", "bKash", "Nagad", "bank", "other", "balance")


def discounted(base, sub):
    """The package price after this customer's own discount (Subscriber > Discount): a fixed amount off, or a percentage
    off; never below 0. Taxes / fees are then worked out on this price. db.CUSTOMER_PRICE does the same in SQL.
    What the seller pays the company does not change: the discount comes out of the seller's profit."""
    disc, kind = sub.get("discount"), sub.get("disc_type")
    if disc is None and sub.get("id"):
        row = q("SELECT discount, disc_type FROM subscribers WHERE id = %s", (sub["id"],), one=True) or {}
        disc, kind = row.get("discount"), row.get("disc_type")
    disc = float(disc or 0)
    if disc <= 0:
        return float(base)
    off = float(base) * min(disc, 100) / 100 if kind == "percent" else disc
    return max(float(base) - off, 0.0)


def customer_price(sub, plan, days=None):
    """What the customer pays for this package: their seller's price (with the subscriber profit) for a seller's
    customer, otherwise the package price; less the customer's own discount; plus the package's taxes / fees. Other
    than the package's own number of days (custom expiry) is charged pro rata."""
    import mod_policy
    base = mod_policy.seller_price(dict(sub, plan_id=plan["id"])) or float(plan["price"] or 0)
    price = mod_policy.fee_total(discounted(base, sub), plan["id"])
    full = int(plan["validity_days"] or 30)
    if days and days != full:
        price = price * days / full
    return round(price, 2)


def _custom_days(sub, expiry_text):
    base = max(sub["expiry_date"] or date.today(), date.today())
    try:
        days = (date.fromisoformat(expiry_text or "") - base).days
    except ValueError:
        return None
    return days if 1 <= days <= 3650 else None


@route("/subscribers/charge-info", module="subscribers", need="edit")
def subscriber_charge_info():
    """For the Activation window: what the seller pays, what the customer pays, and the customer's balance."""
    rows = _visible_subs("username = %s", (request.args.get("u", "").strip(),))
    plan_id = request.args.get("plan", type=int)
    plan = _plan(plan_id) if plan_id else None
    if not rows or not plan or not core.plan_allowed(plan_id, rows[0]["plan_id"]):
        return jsonify({"charge": None, "price": None})
    sub = rows[0]
    if request.args.get("mig"):                    # the Migration window
        t = migration_terms(sub, plan, request.args.get("exp"), request.args.get("t"))
        if t.get("error"):
            return jsonify({"charge": None, "price": None, "error": t["error"]})
        to = dict(sub, plan_id=plan_id)
        costs = [c for c in (charge_info(to, t["left"], sub["plan_id"]) if t["left"] else None, charge_info(to, t["extra"]) if t["extra"] else None) if c]
        old, card = _plan(sub["plan_id"]), lambda p: {"name": p["label"] or p["name"], "price": customer_price(sub, p), "days": int(p["validity_days"] or 30)}
        return jsonify({"new": card(plan), "old": card(old) if old else None, "diff": switch_price(sub, plan, t["left"]) if t["left"] else 0.0,
                        "charge": dict(costs[0], cost=round(sum(c["cost"] for c in costs), 2)) if costs else None, "price": t["price"],
                        "balance": round(float(sub["balance"] or 0), 2), "ends": t["ends"], "switch": t["left"], "extra": t["extra"],
                        "cover": (payer_for(sub) or {}).get("username")})
    custom = bool(request.args.get("exp"))
    if custom and _time_only(sub, request.args.get("exp")):
        # the current expiry date kept: only the time changes, nothing is charged (subscriber_activate)
        t = (request.args.get("t") or "").strip()
        out = {"charge": None, "price": 0.0, "balance": round(float(sub["balance"] or 0), 2), "days": 0, "time_only": True,
               "ends": sub["expiry_date"].strftime("%d %b %Y") + " " + _clock(t if TIME_RE.match(t) else (sub.get("expiry_time") or sub.get("plan_time") or "23:59")[:5])}
        if plan_id != sub["plan_id"]:
            out["error"] = "On the same date only the time can change: keep the current package, or pick a later date."
        return jsonify(out)
    left = plan_switch(sub, plan)
    if left:                       # the package changes while it runs: the difference for the days left, same expiry
        why = switch_refused(sub, custom)
        if why:
            return jsonify({"charge": None, "price": None, "error": why})
        return jsonify({"charge": charge_info(dict(sub, plan_id=plan_id), left, sub["plan_id"]), "price": switch_price(sub, plan, left),
                        "balance": round(float(sub["balance"] or 0), 2), "ends": _ends_text(sub), "days": 0, "switch": left,
                        "cover": (payer_for(sub) or {}).get("username"), "extra": (core.balance_payer(sub) or {}).get("username")})
    days = _custom_days(sub, request.args.get("exp")) if custom else None
    out = {"charge": charge_info(dict(sub, plan_id=plan_id), days), "price": customer_price(sub, plan, days),
           "balance": round(float(sub["balance"] or 0), 2), "ends": None, "days": None,
           "cover": (payer_for(sub) or {}).get("username"),       # who puts in what the balance lacks (activate_one, cover)
           "extra": (core.balance_payer(sub) or {}).get("username")}       # who pays in the cash beyond the price (deposit_extra)
    if not custom or days:
        # when the account will end after this activation, worked out as subscriber_activate does it
        base = max(sub["expiry_date"] or date.today(), date.today())
        new_date = renew_until(dict(sub, plan_id=plan_id), days or int(plan["validity_days"] or 30), exact=custom)
        t = (request.args.get("t") or "").strip()
        t = "" if time_hidden() or not TIME_RE.match(t) else t
        shown = new_end_time(sub, plan, custom, t) or plan.get("fixed_expire_time") or "23:59"
        out["ends"] = new_date.strftime("%d %b %Y") + " " + _clock(shown)
        out["days"] = (new_date - base).days
    return jsonify(out)


def activate_one(sub, plan, days, from_balance, method, received, custom=False, custom_time="", user_note="",
                 notify=True, label="Activation", free=False, cover=False, held=False, keep_status=False):
    """Activate / renew one customer for `days` on `plan` (the rules of the Activation window, also used by Mass
    Activation). Nothing is committed here: the caller commits, or rolls back on failure.

    from_balance: the whole price comes out of the customer's balance; otherwise `received` (money taken by `method`)
    pays it, extra goes into the balance and a shortfall is taken from it. A seller also pays their own package cost
    (charge_me), less what they already paid as the customer's balance. Returns {"ok": True, "expiry", "time", "price", "method", "change"} or {"ok": False, "error", "seller"}
    where seller=True means the seller's own balance ran out (no point trying further customers).
    free: the administrator's custom expiry with Payment off - only the date moves; the customer pays nothing and their
    balance is not touched (the seller who owns the customer still pays their own cost, as for any activation).
    cover: paid from the balance and it is too low: the seller the customer belongs to puts in the rest (a company customer
    has none: refused as before). Then also "short" and "who" are returned.
    held: `received` came to the company itself (a bKash SMS, core.company_bkash), not to a seller: it pays the seller's package cost, the rest
    is their profit (charge_me, held).
    Another package while the present one still runs: only the difference for the days left is paid and the expiry stays (plan_switch);
    `days` is not used then. "switch" returns those days. keep_status: as in do_renew."""
    plan_id = plan["id"]
    q("SELECT id FROM subscribers WHERE id = %s FOR UPDATE", (sub["id"],), one=True)   # customer before any seller (audit B6)
    left = plan_switch(sub, plan)
    if left:
        why = switch_refused(sub, custom)
        if why:
            return {"ok": False, "seller": False, "switch": left, "error": "Not activated: %s Nothing was changed." % why}
        days, free = left, False
    price = 0.0 if free else switch_price(sub, plan, left) if left else customer_price(sub, plan, days)
    if free:
        from_balance, received = False, 0.0
    have = round(float(sub["balance"] or 0), 2)
    # what the customer's balance changes by: the whole price when paid from the balance; otherwise money received
    # beyond the price is added to it, and a shortfall is taken from it
    change = -price if from_balance else round(received - price, 2)
    short, who = 0.0, payer_for(sub) if from_balance and cover else None
    if who and have < price:
        short = round(price - max(have, 0.0), 2)
        change = round(short - price, 2)
        if not cover_ok(short):
            return {"ok": False, "seller": False, "error":
                    "Not activated: %s's balance (%.2f) is %.2f short of the price. Confirm that the rest is taken from %s balance, or add "
                    "balance to the customer. Nothing was changed." % (sub["username"], have, short, "your" if who["mine"] else who["username"] + "'s")}
    if change < 0 and have + change < -0.001:      # never with short
        return {"ok": False, "seller": False, "error":
                "Not activated: %s's balance (%.2f) is lower than the %.2f needed%s. Add balance to the customer, or take "
                "the payment in cash. Nothing was changed." % (sub["username"], have, -change,
                                                             "" if from_balance else " besides the %.2f received" % received)}
    what = "%s: package change, %d day%s left" % (label, left, "" if left == 1 else "s") if left else "%s +%d days" % (label, days)
    sub2 = dict(sub, plan_id=plan_id)
    why = charge_me(sub2, "%s, %s" % (sub["username"], what) if left else "%s %s +%d days" % (label, sub["username"], days), days, used=max(-change, 0.0), short=short,
                    held=min(received, price) if held else 0.0, old=sub["plan_id"] if left else None)
    if why:
        return {"ok": False, "seller": True, "error": "Not activated: %s. Add balance first. Nothing was changed." % why}
    extra_by = extra_line = 0
    if change > 0 and not held:
        extra_by, why = deposit_extra(sub, change, "received %.2f, package %.2f" % (received, price))
        if why:
            get_db().rollback()
            return {"ok": False, "seller": True, "error": "Not activated: %s. Nothing was changed." % why}
        extra_line = g.seller_line if extra_by else 0
    if plan_id != sub["plan_id"]:
        x("UPDATE subscribers SET plan_id = %s WHERE id = %s", (plan_id, sub["id"]))
    if change:
        with get_db().cursor() as cur:
            # locked, conditional update: two activations at once can never take the balance below zero
            cur.execute("UPDATE subscribers SET balance = balance + %s WHERE id = %s AND balance + %s >= 0",
                        (change, sub["id"], change))
            if cur.rowcount != 1:
                get_db().rollback()
                return {"ok": False, "seller": False,
                        "error": "Not activated: the customer's balance changed meanwhile. Try again. Nothing was changed."}
            cur.execute("SELECT balance FROM subscribers WHERE id = %s", (sub["id"],))
            after = float(cur.fetchone()["balance"])
            if from_balance:
                text = "%s (%s)" % (what, plan["label"] or plan["name"])
            elif change > 0:
                text = "Extra from activation payment (received %.2f, package %.2f)" % (received, price)
            else:
                text = "Rest of activation from balance (received %.2f, package %.2f)" % (received, price)
            cur.execute("INSERT INTO sub_ledger (subscriber_id, amount, balance_after, note, created_by, seller_part, direct_part, seller_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                        (sub["id"], change, after, text[:255], g.me["username"], change if change > 0 and (held or extra_by) else None,
                         change if held and change > 0 else None, extra_by or None))
    if free:
        pay_method, auto = "free", "Custom expiry by the administrator, no charge to the customer"
    elif from_balance:
        pay_method, auto = "balance", "Paid from the customer's balance"
        if short:
            auto = "%.2f paid from the customer's balance, %.2f from %s's balance" % (-change, short, who["username"])
    elif change > 0:
        pay_method, auto = method, "Received %.2f, %.2f added to the balance" % (received, change)
    elif change < 0:
        pay_method, auto = method + "+balance", "Received %.2f, %.2f taken from the balance" % (received, -change)
    else:
        pay_method, auto = method, ""
    if left:
        old = _plan(sub["plan_id"])
        auto = "; ".join(t for t in ("Package change %s to %s, %d days left" % ((old["label"] or old["name"]) if old else "-", plan["label"] or plan["name"], left), auto) if t)
    note = "; ".join(t for t in (user_note, auto) if t)
    # the payment row is the package price (revenue); extra money waits in the balance until it is used
    new_time = new_end_time(sub, plan, custom, custom_time)
    if left:                                       # the account ends at the very moment it did
        new_time = end_moment(sub, _plan(sub["plan_id"])).strftime("%H:%M")
        x("UPDATE subscribers SET quota_hit = '' WHERE id = %s", (sub["id"],))      # as Migration does
    new_expiry = do_renew(sub2, days, price, pay_method[:32], note, notify=notify and price > 0, exact=custom,
                          expiry_time=new_time, from_balance=-change, prev_plan_id=sub["plan_id"], swap=left, keep_status=keep_status)
    if extra_line:
        x("UPDATE user_ledger SET payment_id = %s WHERE id = %s", (g.last_payment, extra_line))     # a void gives exactly this back
    add_due(sub, who, short)
    audit("activated", sub["username"], "%s, %s, %.2f via %s%s" % (plan["label"] or plan["name"], what if left else "+%d days" % days, price, pay_method,
                                                                     (", balance %+.2f" % change) if change else ""))
    return {"ok": True, "expiry": new_expiry, "time": new_time, "price": price, "method": pay_method, "change": change,
            "short": short, "who": who, "switch": left}


def migration_terms(sub, plan, expiry="", at=""):
    """What Migration to `plan` costs and where it ends (owner's rule, 2026-12-30): the difference between the packages for the
    days left, and the new package's own price for every day after the present expiry, up to the date picked. The date can only be
    kept or moved later; another time on the same date is free, as in Activation. Without a date an ended account stays ended and
    nothing is charged. Returns {"left", "extra", "price", "at" ("" = keep the time), "ends"} or {"error"}."""
    left = plan_switch(sub, plan)
    expiry, at = (expiry or "").strip(), "" if time_hidden() else (at or "").strip()[:5]
    now_date = sub["expiry_date"].isoformat() if sub.get("expiry_date") else ""
    end = end_moment(sub, _plan(sub["plan_id"]))
    runs = bool(end and end > datetime.now())          # also true with no package yet, where nothing is left to charge for
    extra = 0
    if expiry and not (runs and expiry == now_date):
        extra = _custom_days(sub, expiry)
        if extra is None:
            return {"error": "Pick a date after %s (within 10 years). The expiry can only be kept or moved later."
                             % max(sub["expiry_date"] or date.today(), date.today()).strftime("%d %b %Y")}
    if at and not TIME_RE.match(at):
        return {"error": "Enter the expiry time as HH:MM."}
    was = end.strftime("%H:%M") if runs else ""
    if at == was or not (runs or extra):               # the same time, or the account stays ended: a time alone means nothing
        at = ""
    if at and not extra:
        end = end.replace(hour=int(at[:2]), minute=int(at[3:]))
        if end <= datetime.now():
            return {"error": "%s %s has already passed: pick a later time, or a later date." % (end.strftime("%d %b %Y"), _clock(at))}
    if extra:
        end = datetime.combine(renew_until(sub, extra, exact=True), datetime.min.time())
        at = at or was                 # a running account keeps its time; else the moment of the change (new_end_time)
    price = (switch_price(sub, plan, left) if left else 0.0) + (customer_price(sub, plan, extra) if extra else 0.0)
    return {"left": left, "extra": extra, "price": round(price, 2), "at": at,
            "ends": end.strftime("%d %b %Y") + " " + _clock(at or was or datetime.now().strftime("%H:%M")) if runs or extra else ""}


def change_package(sub, plan, from_balance=True, label="Migration", cover=False, extra=0, at=""):
    """Migration and the bulk "Change plan" (owner's rule, 2026-12-30): while the present package still runs, the difference for
    the days left is always charged, by the same sums as Activation (plan_switch, activate_one). With no days left nothing is
    charged and only the package changes; the next activation costs its full price. The expiry and a suspension stay.
    extra, at: from migration_terms: that many days more on the new package, a renewal of its own (a payment that can be voided
    first), and the time the account ends.
    `sub` is the locked row; nothing is committed here: the caller rolls back when it is not ok. Returns what activate_one returns."""
    left = plan_switch(sub, plan)
    if (left or extra) and g.me["role"] not in ("admin",) + core.SELLER_ROLES:       # money is booked: core.require_seller_payment_entry
        return {"ok": False, "seller": False, "error": "This change of %s's package books a payment. Only the Administrator may do that. "
                                                       "Nothing was changed." % sub["username"]}
    res = {"ok": True, "price": 0.0, "switch": left, "short": 0.0, "who": None}
    if left:
        res = activate_one(sub, plan, left, from_balance, "cash", 0.0 if from_balance else switch_price(sub, plan, left), label=label,
                           cover=cover, keep_status=True)
        if not res["ok"]:
            return res
    else:
        x("UPDATE subscribers SET plan_id = %s, quota_hit = '' WHERE id = %s", (plan["id"], sub["id"]))
    if not extra:
        if at:
            x("UPDATE subscribers SET expiry_time = %s WHERE id = %s", (at, sub["id"]))      # before the sync, which reads it
        if at or not left:
            with get_db().cursor() as cur:
                radius.sync_subscriber(cur, sub["username"], plan, sub["status"], sub["expiry_date"], sub["static_ip"])
        return res
    now = q("SELECT * FROM subscribers WHERE id = %s", (sub["id"],), one=True)
    more = activate_one(now, plan, extra, from_balance, "cash", 0.0 if from_balance else customer_price(now, plan, extra), custom=True,
                        custom_time=at, label=label, cover=cover, keep_status=True)
    if more["ok"]:
        more = dict(more, price=round(res["price"] + more["price"], 2), short=round(res["short"] + more["short"], 2),
                    who=more["who"] or res["who"], switch=left)
    return more


def short_text(short, who):
    """What the message after a renewal adds when the seller put in what the customer's balance lacked."""
    return "" if not short else " The balance was %.2f short: that came from %s balance and is now in Customer Baki." % (short, "your" if who["mine"] else who["username"] + "'s")


MASS_METHODS = (("balance", "Subscriber Balance"), ("cash", "Cash received"), ("smart", "Smart Payment"))
MASS_LIMIT = 1000


def _mass_subs(back):
    """The ticked customers this person may touch (a seller: only their downline's), or None after a flash."""
    ids = [int(i) for i in request.form.getlist("ids") if i.isdigit()][:MASS_LIMIT]
    if not ids:
        flash("Tick the customers in the list first.", "warn")
        return None
    subs = q("SELECT * FROM subscribers WHERE id IN (%s) ORDER BY username" % ",".join(["%s"] * len(ids)), ids)
    names = core.my_downline()
    if names is not None:
        subs = [s for s in subs if s["created_by"] in names]
    if not subs:
        flash("None of the ticked customers can be changed by you.", "warn")
        return None
    return subs


def _names(rows, limit=8):
    shown = ", ".join(rows[:limit])
    return shown + (" and %d more" % (len(rows) - limit) if len(rows) > limit else "")


@route("/subscribers/mass-activate", module="subscribers", methods=["POST"])
@core.seller_enters_payments
def subscribers_mass_activate():
    """Mass Activation: renew every ticked customer on their current package or a chosen one.
      balance: only customers whose balance covers the price are activated (paid from the balance), others skipped
      cash:    everyone is activated, the price is recorded as cash received
      smart:   the customer's balance when it covers the price, otherwise cash received
    A seller's own package cost is taken from their balance for each customer, as in the Activation window (less what
    they already paid as that customer's balance)."""
    f = request.form
    back = core.safe_next(f.get("next")) or url_for("subscribers")
    subs = _mass_subs(back)
    if subs is None:
        return redirect(back)
    mode = f.get("method") if f.get("method") in dict(MASS_METHODS) else ""
    if not mode:
        flash("Choose a payment method.", "error")
        return redirect(back)
    chosen = None
    if f.get("plan_id", "") not in ("", "current"):
        chosen = _plan(int(f["plan_id"])) if f["plan_id"].isdigit() else None
        if not chosen:
            flash("Choose a package.", "error")
            return redirect(back)
    custom = f.get("custom") == "on"
    custom_time = "" if time_hidden() else (f.get("expiry_time") or "").strip()
    if custom and not core.can_fn("sub.custom_expiry"):
        flash("You do not have permission to set a custom expiry date. Ask the administrator to allow Custom Expiry.", "error")
        return redirect(back)
    if custom and custom_time and not TIME_RE.match(custom_time):
        flash("Enter the expiry time as HH:MM.", "error")
        return redirect(back)
    notify = f.get("notify") == "on"
    done, low, no_plan, not_allowed, bad_date, other, running, changed = [], [], [], [], [], [], [], []
    stopped = ""
    core.op_check()                    # the form's request key must be valid before anything is booked
    already = []
    for sub in subs:
        try:                           # one key row per customer: a re-sent form skips the customers already done (audit E13)
            core.set_op("mass_activate", sub["id"], sub["id"])
            fresh = core.lock_customer(sub["id"])          # as he is NOW: package, balance and expiry may have changed since the list was read
        except core.OpReplay:
            already.append(sub["username"])
            continue
        names = core.my_downline()
        if not fresh or (names is not None and fresh["created_by"] not in names):      # deleted or moved to someone else meanwhile
            other.append(sub["username"])
            continue
        sub = fresh
        plan = chosen or _plan(sub["plan_id"])
        if not plan:
            no_plan.append(sub["username"])
            get_db().rollback()
            continue
        if not core.plan_allowed(plan["id"], sub["plan_id"]):
            not_allowed.append(sub["username"])
            continue
        if custom:
            days = _custom_days(sub, f.get("expiry"))
            if days is None:
                bad_date.append(sub["username"])
                continue
        else:
            days = int(plan["validity_days"] or 30)
        left = plan_switch(sub, plan)          # still running on another package: only the difference (Mid-Period Package Change)
        if left and switch_refused(sub, custom):
            running.append(sub["username"])
            continue
        price = switch_price(sub, plan, left) if left else customer_price(sub, plan, days)
        enough = round(float(sub["balance"] or 0), 2) + 0.001 >= price
        if mode == "balance" and not enough:
            low.append(sub["username"])
            continue
        from_balance = mode == "balance" or (mode == "smart" and enough)
        res = activate_one(sub, plan, days, from_balance, "cash", 0.0 if from_balance else price, custom,
                           custom_time if custom else "", "Mass activation", notify=notify, label="Mass activation")
        if res["ok"]:
            commit()
            done.append(sub["username"])
            if res["switch"]:
                changed.append(sub["username"])
        else:
            get_db().rollback()
            if res.get("seller"):
                stopped = res["error"]
                break
            other.append(sub["username"])
    get_db().rollback()                # a customer that was skipped has no booking: his key row must not be saved
    audit("mass_activation", "%d subscribers" % len(done), "%s, %s" % (dict(MASS_METHODS)[mode],
                                                                         (chosen["label"] or chosen["name"]) if chosen else "current package"))
    import mod_bulkjobs
    mod_bulkjobs.record("mass_activation", len(subs), len(done), len(subs) - len(done), note=("Stopped: %s" % stopped)[:500]
                        if stopped else ", ".join("%d %s" % (len(r), w) for r, w in ((low, "low balance"), (no_plan, "no package"),
                                                                                   (not_allowed, "package not allowed"),
                                                                                   (bad_date, "bad date"), (running, "package still running"), (other, "changed meanwhile"))
                                                  if r))
    commit()
    if done:
        flash("%d subscriber(s) activated." % len(done) + (" %d of them had time left: their package was changed for the difference in price, the expiry stays." % len(changed) if changed else ""), "success")
    for rows, why in ((low, "balance lower than the package price"), (no_plan, "no package"),
                      (not_allowed, "package not allowed for you"), (bad_date, "custom date is not after their expiry"),
                      (running, "the present package still runs: a change needs the Mid-Period Package Change permission and no custom date"),
                      (other, "balance changed meanwhile, try again")):
        if rows:
            flash("Skipped %d (%s): %s." % (len(rows), why, _names(rows)), "warn")
    if already:
        flash("Skipped %d (already saved by this form): %s." % (len(already), _names(already)), "warn")
    if stopped:
        flash("Stopped after %d: %s" % (len(done), stopped), "error")
    if not done and not stopped and not already and not any((low, no_plan, not_allowed, bad_date, running, other)):
        flash("Nobody was activated.", "warn")
    return redirect(back)


MASS_PAY_METHODS = ("cash", "Nagad", "bank", "other")        # bKash is not here: one TrxID cannot pay many customers (S5b, policy D14)


@route("/subscribers/mass-payment", module="subscribers", methods=["POST"])
@core.seller_enters_payments
def subscribers_mass_payment():
    """Mass Payment: add the same amount to the balance of every ticked customer (Ledger: Balance Topup). It is taken from
    a seller's balance, as with Add Balance on one customer (core.balance_payer). Activation can then take it from the balance."""
    f = request.form
    back = core.safe_next(f.get("next")) or url_for("subscribers")
    subs = _mass_subs(back)
    if subs is None:
        return redirect(back)
    method = f.get("method") if f.get("method") in MASS_PAY_METHODS else ""
    try:
        amount = round(float(f.get("amount") or 0), 2)
        assert 0 < amount < 10 ** 7
    except (ValueError, AssertionError):
        amount = 0
    if not method or not amount:
        flash("Choose a method and enter an amount above zero.", "error")
        return redirect(back)
    seller = g.me["role"] in core.SELLER_ROLES
    done, stopped, already, short = [], "", [], {}
    core.op_check()
    for sub in subs:
        try:                           # one key row per customer (audit E13)
            core.set_op("mass_payment", sub["id"], sub["id"])
            fresh = core.lock_customer(sub["id"])
        except core.OpReplay:
            already.append(sub["username"])
            continue
        payer = core.balance_payer(fresh or sub)
        if payer:
            ok, have = core.seller_pays(amount, "Mass payment to %s" % sub["username"], uid=payer["id"])
            if not ok:
                get_db().rollback()
                if not seller:      # another customer's reseller may still have the money
                    short.setdefault(payer["username"], []).append(sub["username"])
                    continue
                stopped = "your balance (%.2f) is lower than %.2f" % (have, amount)
                break
        with get_db().cursor() as cur:
            cur.execute("UPDATE subscribers SET balance = balance + %s WHERE id = %s", (amount, sub["id"]))
            cur.execute("SELECT balance FROM subscribers WHERE id = %s", (sub["id"],))
            after = float(cur.fetchone()["balance"])
            cur.execute("INSERT INTO sub_ledger (subscriber_id, amount, balance_after, note, created_by, kind, seller_id) "
                        "VALUES (%s, %s, %s, %s, %s, 'topup', %s)",
                        (sub["id"], amount, after, ("Mass payment (%s)" % method)[:255], g.me["username"], payer["id"] if payer else 0))
        audit("balance_changed", sub["username"], "%+.2f -> %.2f (mass payment, %s)" % (amount, after, method))
        import appnotify
        with get_db().cursor() as cur:
            cur.execute("SELECT MAX(id) AS m FROM sub_ledger WHERE subscriber_id = %s", (sub["id"],))
            appnotify.balance(cur, sub["id"], amount, after, core.cfg().get("currency"),
                              "%s:%s" % (sub["id"], cur.fetchone()["m"]), g.me["username"])
        commit()
        done.append(sub["username"])
    if done:
        flash("%.2f added to the balance of %d subscriber(s)." % (amount, len(done)), "success")
    if already:
        flash("Skipped %d (already saved by this form): %s." % (len(already), _names(already)), "warn")
    if stopped:
        flash("Stopped after %d: %s. Add balance to yourself first." % (len(done), stopped), "error")
    for owner, names in short.items():
        flash("Not added for %d: %s's balance is too low (%s). Add balance to %s first."
              % (len(names), owner, _names(names), owner), "error")
    return redirect(back)


@route("/subscribers/activate", module="subscribers", methods=["POST"])
@core.seller_enters_payments
@core.money_retry
@core.idempotent("activate")
def subscriber_activate():
    f = request.form
    back = core.safe_next(f.get("next")) or url_for("subscriber_activation")
    found = q("SELECT id FROM subscribers WHERE username = %s", (f.get("username", "").strip(),), one=True)
    sub = core.lock_customer(found["id"]) if found else None      # lock first, then read him as he is now (audit B6, E4)
    if not sub:
        flash("Choose a subscriber from the list.", "error")
        return redirect(back)
    _own(sub)
    seen = f.get("seen_expiry")
    now_exp = sub["expiry_date"].isoformat() if sub.get("expiry_date") else ""
    if seen is not None and seen != now_exp:
        # the page showed another expiry: a collection, another activation or a renewal changed it while the page was open (audit D2)
        get_db().rollback()
        flash("%s was renewed or changed while this page was open (expiry now %s, the page showed %s). Nothing was saved: open the customer again, check, then activate if it is still needed."
              % (sub["username"], now_exp or "none", seen or "none"), "error")
        return redirect(back)
    if f.get("seen_plan") is not None and f["seen_plan"] != str(sub["plan_id"] or ""):
        # the package was changed while the page was open: what was the price of a change would now book a whole renewal
        get_db().rollback()
        flash("The package of %s was changed while this page was open. Nothing was saved: open the customer again, check, then activate if it is still needed." % sub["username"], "error")
        return redirect(back)
    try:
        plan_id = int(f.get("plan_id") or sub["plan_id"] or 0)
    except ValueError:
        plan_id = 0
    plan = _plan(plan_id)
    if not plan:
        flash("Choose a package.", "error")
        return redirect(back)
    if not core.plan_allowed(plan_id, sub["plan_id"]):
        abort(403)
    paying = f.get("payment") == "on"
    base = max(sub["expiry_date"] or date.today(), date.today())
    custom = f.get("custom") == "on"
    if custom and not core.can_fn("sub.custom_expiry"):
        flash("You do not have permission to set a custom expiry date. Ask the administrator to allow Custom Expiry.", "error")
        return redirect(back)
    if custom and _time_only(sub, f.get("expiry")):
        # the current expiry date kept: only the time of day moves; no payment, no charge, whatever the Payment boxes say
        ok, msg = _time_only_change(sub, plan, (f.get("expiry_time") or "").strip())
        flash(msg, "success" if ok else "error")
        return redirect(back)
    method = f.get("method") if f.get("method") in PAY_METHODS else "cash"
    from_balance = not paying or method == "balance"      # Payment off = the package is paid from the customer's balance
    try:
        if custom:
            days = _custom_days(sub, f.get("expiry"))
            if days is None:
                raise ValueError
            custom_time = "" if time_hidden() else (f.get("expiry_time") or "").strip()
            if custom_time and not TIME_RE.match(custom_time):
                raise ValueError
        else:
            days = int(plan["validity_days"] or 30)
        received = 0.0 if from_balance else round(float(f.get("amount") or 0), 2)
        assert 0 <= received < 10 ** 8
    except (ValueError, AssertionError):
        flash("Pick an expiry date after %s (within 10 years) and enter a valid amount." % base.strftime("%d %b %Y"), "error")
        return redirect(back)
    # the administrator's custom expiry with Payment off: only the date moves, nothing is taken from the customer
    free = custom and not paying and g.me["role"] == "admin"
    note = f.get("note", "").strip()
    trx = None
    if not from_balance and not free:
        try:                           # S5b: bKash money needs its TrxID, claimed after the customer lock and before the seller is charged
            trx = core.bkash_pre_claim(method, "payment")
        except core.TrxRefused as e:
            get_db().rollback()
            flash("%s Nothing was changed." % e, "error")
            return redirect(back)
        if trx:
            note = ("bKash TrxID %s. %s" % (trx, note)).strip()
    held = bool(core.company_bkash(sub, trx))
    res = activate_one(sub, plan, days, from_balance, method, received, custom,
                       custom_time if custom else "", note, free=free, cover=True, held=held)
    if not res["ok"]:
        flash(res["error"], "error")
        return redirect(back)
    core.hold_payment(g.get("last_payment"), received if held else 0)
    try:
        core.bkash_bind(trx, "payment", g.get("last_payment") or 0, received)
    except core.TrxRefused as e:
        get_db().rollback()
        flash("%s Nothing was changed." % e, "error")
        return redirect(back)
    commit()
    new_expiry, new_time = res["expiry"], res["time"]
    shown_time = new_time or plan.get("fixed_expire_time") or "23:59"
    said = "Package changed, %.2f for the %d days left. " % (res["price"], res["switch"]) if res["switch"] else ""
    flash(said + "%s is active until %s %s." % (sub["username"], new_expiry.strftime("%d %b %Y"), _clock(shown_time)) + short_text(res["short"], res["who"]), "success")
    if f.get("print") and g.get("last_payment"):
        return redirect(url_for("receipt", pid=g.last_payment, print=1))   # Activate & Print: open the receipt and print it
    return redirect(back)


# ===================================================================== grace period and MAC binding
@route("/subscribers/<int:sid>/grace", module="subscribers", methods=["POST"])
def subscriber_grace(sid):
    sub = q("SELECT * FROM subscribers WHERE id = %s", (sid,), one=True) or abort(404)
    try:
        days = int(request.form.get("days", "0"))
        assert 0 <= days <= 90
    except (ValueError, AssertionError):
        flash("Grace days must be between 0 and 90 (0 removes the grace period).", "error")
        return redirect(url_for("subscriber_view", sid=sid))
    until = (date.today() + timedelta(days=days)) if days else None
    x("UPDATE subscribers SET grace_until = %s WHERE id = %s", (until, sid))
    with get_db().cursor() as cur:
        radius.sync_subscriber(cur, sub["username"], _plan(sub["plan_id"]), sub["status"], sub["expiry_date"],
                               sub["static_ip"])
    audit("grace_set" if days else "grace_removed", sub["username"], "%d days" % days)
    commit()
    flash("Grace period until %s." % until.strftime("%d %b %Y") if until else "Grace period removed.", "success")
    return redirect(url_for("subscriber_view", sid=sid))


@route("/subscribers/<int:sid>/mac", module="subscribers", methods=["POST"])
def subscriber_mac(sid):
    sub = q("SELECT * FROM subscribers WHERE id = %s", (sid,), one=True) or abort(404)
    try:
        mac = norm_mac(request.form.get("mac"))
    except ValueError as exc:
        flash(str(exc), "error")
        return redirect(url_for("subscriber_view", sid=sid))
    x("UPDATE subscribers SET mac_bind = %s WHERE id = %s", (mac, sid))
    with get_db().cursor() as cur:
        radius.sync_subscriber(cur, sub["username"], _plan(sub["plan_id"]), sub["status"], sub["expiry_date"],
                               sub["static_ip"])
    audit("mac_bound" if mac else "mac_unbound", sub["username"], mac)
    commit()
    flash("Login is locked to %s." % mac if mac else "MAC binding removed.", "success")
    return redirect(url_for("subscriber_view", sid=sid))


# ===================================================================== extra service charges
@route("/subscribers/charges", module="subscribers")
def charges():
    where, params = ["1=1"], []
    names = core.my_downline()
    if names is not None:
        where.append("s.created_by IN (%s)" % ",".join(["%s"] * len(names)))
        params += names
    text = request.args.get("q", "").strip()
    if text:
        where.append("(s.username LIKE %s OR c.name LIKE %s)")
        params += ["%" + text + "%"] * 2
    if request.args.get("paid") in ("0", "1"):
        where.append("c.paid = %s")
        params.append(int(request.args["paid"]))
    cond = " WHERE " + " AND ".join(where)
    join = " FROM sub_charges c JOIN subscribers s ON s.id = c.subscriber_id"
    tot = q("SELECT COUNT(*) AS c, COALESCE(SUM(CASE WHEN c.paid = 0 THEN c.amount ELSE 0 END), 0) AS due" +
            join + cond, params, one=True)
    pg = pager(tot["c"])
    rows = q("SELECT c.*, s.username, s.full_name" + join + cond + " ORDER BY c.id DESC LIMIT %s OFFSET %s",
             params + [pg["per"], pg["offset"]])
    keep = {k: v for k, v in request.args.items() if k != "page"}
    fees = q("SELECT id, name, kind, mode, value FROM fees WHERE active = 1 ORDER BY name")
    return render_template("charges.html", rows=rows, tot=tot, pg=pg, keep=keep, fees=fees)


@route("/subscribers/charges/save", module="subscribers", methods=["POST"])
def charge_save():
    f = request.form
    sub = q("SELECT * FROM subscribers WHERE username = %s", (f.get("username", "").strip(),), one=True)
    if not sub:
        flash("No subscriber has that username.", "error")
        return redirect(url_for("charges"))
    _own(sub)
    try:
        name = f.get("name", "").strip()
        amount = round(float(f.get("amount", "0")), 2)
        assert 1 <= len(name) <= 64 and 0 < amount < 10 ** 7
    except (ValueError, AssertionError):
        flash("Enter a charge name and an amount above zero.", "error")
        return redirect(url_for("charges"))
    insert("INSERT INTO sub_charges (subscriber_id, name, amount, note, created_by) VALUES (%s, %s, %s, %s, %s)",
           (sub["id"], name, amount, f.get("note", "").strip()[:255], g.me["username"]))
    audit("charge_added", sub["username"], "%s %s" % (name, amount))
    commit()
    flash("Charge added to %s." % sub["username"], "success")
    return redirect(url_for("charges"))


def _charge(cid):
    row = q("SELECT c.*, s.created_by AS owner FROM sub_charges c JOIN subscribers s ON s.id = c.subscriber_id "
            "WHERE c.id = %s", (cid,), one=True) or abort(404)
    names = core.my_downline()
    if names is not None and row["owner"] not in names:
        abort(403)
    return row


@route("/subscribers/charges/<int:cid>/paid", module="subscribers", methods=["POST"])
@core.seller_enters_payments
@core.money_retry
@core.idempotent("charge_paid", target=lambda k: k["cid"])
def charge_paid(cid):
    core.lock_customer(_charge(cid)["subscriber_id"])      # the customer first (audit U-07)
    row = _charge(cid)
    with get_db().cursor() as cur:
        # only the request that turns it from unpaid to paid records the payment (a double click / second tab adds none)
        cur.execute("UPDATE sub_charges SET paid = 1, paid_at = NOW() WHERE id = %s AND paid = 0", (cid,))
        first = cur.rowcount == 1
    if first:
        insert("INSERT INTO payments (subscriber_id, username, amount, days_added, method, note, received_by, charge_id, seller_id) "
               "SELECT s.id, s.username, %s, 0, 'cash', %s, %s, %s, " + db.PAY_SELLER + " FROM subscribers s WHERE s.id = %s",
               (row["amount"], "Extra fee: " + row["name"], g.me["username"], cid, row["subscriber_id"], row["subscriber_id"]))
        audit("charge_paid", "#%d" % cid, row["name"])
        commit()
    flash("Marked as paid and recorded as a payment.", "success")
    return redirect(url_for("charges"))


@route("/subscribers/charges/<int:cid>/delete", module="subscribers", methods=["POST"])
@core.money_retry
def charge_delete(cid):
    core.lock_customer(_charge(cid)["subscriber_id"])      # the customer first (audit U-07)
    row = _charge(cid)
    if row["paid"]:
        # a paid charge has a payment and perhaps a receipt: deleting it leaves them without their charge (audit U-04)
        flash("This charge is already paid, so it cannot be deleted. Void the receipt or revert the payment instead.", "error")
        return redirect(url_for("charges"))
    x("DELETE FROM sub_charges WHERE id = %s", (cid,))
    audit("charge_deleted", "#%d" % cid)
    commit()
    flash("Charge deleted.", "success")
    return redirect(url_for("charges"))
