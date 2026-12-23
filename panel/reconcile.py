"""S7: the reconciliation job (docs/S7_RECONCILIATION_PLAN.md, decisions D-S7-1..4).

run(cur, by) checks the money tables against each other and WRITES NOTHING BUT ITS OWN RECORD (reconcile_runs, reconcile_findings): it
never changes a balance, a ledger line, a payment or a claim; a mismatch is reported with both numbers and the office decides. It is
called once a day by maintenance.py (run_if_due) and by the Administrator's button (Accounting > Reconcile). `cur` is a dict cursor;
the caller commits.

The ledger chain starts at each person's FIRST line: that line sets the opening position (a balance that existed before the ledger did is
not a mismatch); every later line must continue from the one before. Findings have a severity: 'error' is a mismatch between two records that must agree; 'info' is an open item somebody still has to
settle (a bKash payment waiting for a TrxID check, a refund the office still owes). Each check lists at most LIMIT findings and says when
there are more."""
import json

LIMIT = 200

# (name, severity, SQL returning: ref, expected, found). Every statement is a plain SELECT.
CHECKS = [
    ("customer_balance", "error",
     "SELECT CONCAT('customer ', s.username) AS ref, CAST(COALESCE(l.balance_after, 0) AS CHAR) AS expected, CAST(s.balance AS CHAR) AS found "
     "FROM subscribers s LEFT JOIN sub_ledger l ON l.id = (SELECT MAX(x.id) FROM sub_ledger x WHERE x.subscriber_id = s.id) "
     "WHERE ABS(s.balance - COALESCE(l.balance_after, 0)) > 0.005 ORDER BY s.id"),
    ("seller_balance", "error",
     "SELECT CONCAT('user ', a.username) AS ref, CAST(COALESCE(l.balance_after, 0) AS CHAR) AS expected, CAST(a.balance AS CHAR) AS found "
     "FROM panel_admins a LEFT JOIN user_ledger l ON l.id = (SELECT MAX(x.id) FROM user_ledger x WHERE x.user_id = a.id) "
     "WHERE ABS(a.balance - COALESCE(l.balance_after, 0)) > 0.005 ORDER BY a.id"),
    ("customer_ledger_chain", "error",
     "SELECT CONCAT('sub_ledger #', id) AS ref, CAST(ROUND(prev + amount, 2) AS CHAR) AS expected, CAST(balance_after AS CHAR) AS found FROM "
     "(SELECT id, amount, balance_after, LAG(balance_after) OVER (PARTITION BY subscriber_id ORDER BY id) AS prev FROM sub_ledger) t "
     "WHERE prev IS NOT NULL AND ABS(prev + amount - balance_after) > 0.005 ORDER BY id"),
    ("user_ledger_chain", "error",
     "SELECT CONCAT('user_ledger #', id) AS ref, CAST(ROUND(prev + amount, 2) AS CHAR) AS expected, CAST(balance_after AS CHAR) AS found FROM "
     "(SELECT id, amount, balance_after, LAG(balance_after) OVER (PARTITION BY user_id ORDER BY id) AS prev FROM user_ledger) t "
     "WHERE prev IS NOT NULL AND ABS(prev + amount - balance_after) > 0.005 ORDER BY id"),
    ("void_marked_without_record", "error",
     "SELECT CONCAT('payment #', p.id) AS ref, 'a void record' AS expected, 'none' AS found FROM payments p WHERE p.voided_at IS NOT NULL "
     "AND NOT EXISTS (SELECT 1 FROM payment_voids v WHERE v.source_table = 'payments' AND v.source_id = p.id) ORDER BY p.id"),
    ("void_record_without_mark", "error",
     "SELECT CONCAT('void #', v.id, ' of payment #', v.source_id) AS ref, 'payment marked void' AS expected, 'still live' AS found "
     "FROM payment_voids v JOIN payments p ON p.id = v.source_id WHERE v.source_table = 'payments' AND p.voided_at IS NULL AND v.kind <> 'correction' ORDER BY v.id"),
    ("void_without_lines", "error",
     "SELECT CONCAT('void #', v.id) AS ref, 'at least one line' AS expected, 'none' AS found FROM payment_voids v "
     "WHERE NOT EXISTS (SELECT 1 FROM void_lines l WHERE l.void_id = v.id) ORDER BY v.id"),
    ("booked_without_claim", "error",
     "SELECT CONCAT(b.src, ' #', b.id) AS ref, 'a TrxID claim' AS expected, b.trx_norm AS found FROM ("
     "SELECT 'collections' AS src, id, CONVERT(UPPER(REGEXP_REPLACE(trx_id, '^[[:space:]]+|[[:space:]]+$', '')) USING utf8mb4) COLLATE utf8mb4_bin AS trx_norm "
     "FROM collections WHERE status = 'posted' AND trx_id IS NOT NULL "
     "UNION ALL SELECT 'topups', id, CONVERT(UPPER(REGEXP_REPLACE(trx_id, '^[[:space:]]+|[[:space:]]+$', '')) USING utf8mb4) COLLATE utf8mb4_bin "
     "FROM topups WHERE status = 'completed' AND trx_id IS NOT NULL "
     "UNION ALL SELECT 'portal_payments', id, CONVERT(UPPER(REGEXP_REPLACE(trx_id, '^[[:space:]]+|[[:space:]]+$', '')) USING utf8mb4) COLLATE utf8mb4_bin "
     "FROM portal_payments WHERE status = 'completed' AND trx_id IS NOT NULL "
     "UNION ALL SELECT 'sms_payments', id, CONVERT(UPPER(REGEXP_REPLACE(trx_id, '^[[:space:]]+|[[:space:]]+$', '')) USING utf8mb4) COLLATE utf8mb4_bin "
     "FROM sms_payments WHERE status IN ('renewed', 'balance') AND trx_id IS NOT NULL) b "
     "WHERE b.trx_norm REGEXP '^[A-Z0-9]{6,32}$' AND NOT EXISTS (SELECT 1 FROM trx_claims c WHERE c.trx_norm = b.trx_norm) ORDER BY b.src, b.id"),
    ("claim_left_open", "error",
     "SELECT CONCAT('claim ', trx_norm) AS ref, 'a booking id' AS expected, '0' AS found FROM trx_claims WHERE source_id = 0 AND state = 'booked' ORDER BY created_at"),
    ("exact_receipt_without_effects", "error",
     "SELECT CONCAT('receipt ', c.receipt_no) AS ref, 'its payments or balance lines' AS expected, 'none' AS found FROM collections c "
     "WHERE c.status = 'posted' AND c.links_exact = 1 AND NOT EXISTS (SELECT 1 FROM payments p WHERE p.collection_id = c.id) "
     "AND NOT EXISTS (SELECT 1 FROM sub_ledger l WHERE l.collection_id = c.id) ORDER BY c.id"),
    ("waiting_for_reconciliation", "info",
     "SELECT CONCAT(x.src, ' #', x.id) AS ref, 'booked by an Administrator' AS expected, CONCAT('waiting since ', x.created_at) AS found FROM ("
     "SELECT 'portal_payments' AS src, id, created_at FROM portal_payments WHERE status = 'pending_reconciliation' "
     "UNION ALL SELECT 'topups', id, created_at FROM topups WHERE status = 'pending_reconciliation') x ORDER BY x.created_at"),
    ("refund_still_owed", "info",
     "SELECT CONCAT('void #', id, ' (', source_table, ' #', source_id, ')') AS ref, 'refund paid outside the panel' AS expected, CAST(refund_due AS CHAR) AS found "
     "FROM payment_voids WHERE refund_due > 0 ORDER BY id"),
]


def _totals(cur):
    """This and last month's sums, so two runs can be compared (the figures a period close would use)."""
    out = {}
    for key, sql in (
            ("payments", "SELECT COALESCE(SUM(amount), 0) AS t, COUNT(*) AS n FROM payments_live WHERE paid_at >= %s AND paid_at < %s"),
            ("collections", "SELECT COALESCE(SUM(amount), 0) AS t, COUNT(*) AS n FROM collections WHERE status = 'posted' AND created_at >= %s AND created_at < %s"),
            ("recharges", "SELECT COALESCE(SUM(amount), 0) AS t, COUNT(*) AS n FROM topups WHERE status = 'completed' AND created_at >= %s AND created_at < %s"),
            ("voids", "SELECT COUNT(*) AS n, 0 AS t FROM payment_voids WHERE voided_at >= %s AND voided_at < %s")):
        for label, a, b in (("this_month", "DATE_FORMAT(NOW(), '%Y-%m-01')", "DATE_FORMAT(NOW() + INTERVAL 1 MONTH, '%Y-%m-01')"),
                            ("last_month", "DATE_FORMAT(NOW() - INTERVAL 1 MONTH, '%Y-%m-01')", "DATE_FORMAT(NOW(), '%Y-%m-01')")):
            cur.execute("SELECT " + a + " AS a, " + b + " AS b")
            r = cur.fetchone()
            cur.execute(sql, (r["a"], r["b"]))
            v = cur.fetchone()
            out.setdefault(label, {})[key] = {"amount": float(v["t"] or 0), "count": int(v["n"] or 0)}
    return out


def run(cur, by="job"):
    """One reconciliation run. Returns {'id', 'errors', 'notes', 'by_check': {name: n}}. Writes only reconcile_runs / reconcile_findings."""
    cur.execute("INSERT INTO reconcile_runs (run_by) VALUES (%s)", (str(by)[:64],))
    rid = cur.lastrowid
    errors = notes = 0
    by_check = {}
    for name, sev, sql in CHECKS:
        cur.execute(sql + " LIMIT %d" % (LIMIT + 1))
        rows = cur.fetchall()
        more = len(rows) > LIMIT
        rows = rows[:LIMIT]
        for r in rows:
            cur.execute("INSERT INTO reconcile_findings (run_id, check_name, severity, ref, expected, found) VALUES (%s, %s, %s, %s, %s, %s)",
                        (rid, name, sev, str(r["ref"])[:120], str(r["expected"])[:80], str(r["found"])[:80]))
        if more:
            cur.execute("INSERT INTO reconcile_findings (run_id, check_name, severity, ref, expected, found) VALUES (%s, %s, %s, %s, %s, %s)",
                        (rid, name, sev, "more than %d: only the first %d are listed" % (LIMIT, LIMIT), "", ""))
        n = len(rows) + (1 if more else 0)
        by_check[name] = n
        if sev == "error":
            errors += len(rows) + (1 if more else 0)
        else:
            notes += len(rows)
    cur.execute("UPDATE reconcile_runs SET finished_at = NOW(), errors = %s, notes = %s, totals = %s WHERE id = %s",
                (errors, notes, json.dumps(_totals(cur)), rid))
    return {"id": rid, "errors": errors, "notes": notes, "by_check": by_check}


def run_if_due(conn, cur, hours=20):
    """The daily call from maintenance.py: runs when no run has happened for `hours`. Returns the result, or None."""
    cur.execute("SELECT COUNT(*) AS c FROM reconcile_runs WHERE started_at > NOW() - INTERVAL %d HOUR" % int(hours))
    if cur.fetchone()["c"]:
        return None
    res = run(cur, "job")
    conn.commit()
    return res
