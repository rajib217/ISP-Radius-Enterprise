"""Logs > Bulk jobs: every bulk action on customers (Subscribers > bulk actions, Mass Activation) with who ran it, on how
many, how many worked, and the live sessions it could not disconnect (those can be queued again for the NOC service)."""
from flask import abort, flash, g, redirect, render_template, request, url_for

import core
from core import audit, commit, pager, q, route, x

ACTIONS = {"suspend": "Suspend", "activate": "Activate", "plan": "Change package", "extend": "Extend", "delete": "Delete",
           "renew": "Mass payment", "grace": "Grace period", "unbind": "Unbind MAC", "settings": "Mass settings",
           "transfer": "Transfer", "mass_activation": "Mass activation"}


def record(action, total, ok, failed=0, kicked=0, kick_failed=(), note=""):
    """Save one bulk job (the caller commits). Never raises: the bulk action itself already happened."""
    try:
        names = list(dict.fromkeys(kick_failed))
        x("INSERT INTO bulk_jobs (admin, action, total, ok, failed, kicked, kick_failed, note) "
          "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
          (g.me["username"], action[:32], int(total), int(ok), int(failed), int(kicked),
           "\n".join(names)[:60000] or None, (note or "")[:500]))
    except Exception as exc:          # the table appears after update.sh has applied the schema
        core.swallowed("bulk job record", exc)


def _scope():
    """Admin: every job. Anyone else: their own."""
    return ("", []) if g.me["role"] == "admin" else (" WHERE admin = %s", [g.me["username"]])


@route("/bulk-jobs", module="logs")
def bulk_jobs():
    where, args = _scope()
    total = q("SELECT COUNT(*) AS c FROM bulk_jobs" + where, args, one=True)["c"]
    pg = pager(total, 50)
    rows = q("SELECT * FROM bulk_jobs" + where + " ORDER BY id DESC LIMIT %s OFFSET %s", args + [pg["per"], pg["offset"]])
    for r in rows:
        r["names"] = [n for n in (r["kick_failed"] or "").split("\n") if n]
        r["label"] = ACTIONS.get(r["action"], r["action"])
    return render_template("bulk_jobs.html", rows=rows, pg=pg, can_retry=core.can("subscribers", "edit"))


@route("/bulk-jobs/<int:jid>/retry", module="subscribers", methods=["POST"])
def bulk_job_retry(jid):
    where, args = _scope()
    job = q("SELECT * FROM bulk_jobs WHERE id = %s" + where.replace(" WHERE ", " AND "), [jid] + args, one=True) or abort(404)
    names = [n for n in (job["kick_failed"] or "").split("\n") if n]
    if not names:
        flash("Nothing to retry: every session of this job was disconnected.", "warn")
        return redirect(url_for("bulk_jobs"))
    with core.get_db().cursor() as cur:
        cur.executemany("INSERT INTO coa_queue (username, reason, created_by) VALUES (%s, %s, %s)",
                        [(n, "retry bulk job", g.me["username"]) for n in names])
    audit("bulk_job_retry", "job %d" % jid, "%d session(s) queued again" % len(names))
    commit()
    flash("%d customer(s) queued again: the NOC service disconnects them within a minute." % len(names), "success")
    return redirect(url_for("bulk_jobs"))
