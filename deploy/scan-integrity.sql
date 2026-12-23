-- READ-ONLY report for S7 (docs/S7_RECONCILIATION_PLAN.md): the rows that stop a database constraint from being added.
-- deploy/guarded-constraints.sh adds each constraint only when its count here is 0. Two SELECTs, no write.
--   mariadb radius < deploy/scan-integrity.sql
--
-- 1. How many rows break each proposed constraint (0 = the constraint can be added).
SELECT 'chk_collections_amount' AS constraint_name, 'collections' AS tbl, COUNT(*) AS breaking_rows FROM collections WHERE amount <= 0
UNION ALL SELECT 'chk_topups_amount', 'topups', COUNT(*) FROM topups WHERE amount <= 0
UNION ALL SELECT 'chk_portal_amount', 'portal_payments', COUNT(*) FROM portal_payments WHERE amount <= 0
UNION ALL SELECT 'chk_sms_amount', 'sms_payments', COUNT(*) FROM sms_payments WHERE amount <= 0
UNION ALL SELECT 'chk_payments_amount', 'payments', COUNT(*) FROM payments WHERE amount < 0
UNION ALL SELECT 'fk_void_lines_void', 'void_lines', COUNT(*) FROM void_lines l LEFT JOIN payment_voids v ON v.id = l.void_id WHERE v.id IS NULL
UNION ALL SELECT 'fk_credits_payment', 'payment_credits', COUNT(*) FROM payment_credits c LEFT JOIN payments p ON p.id = c.payment_id WHERE p.id IS NULL;

-- 2. The rows themselves (first 100 of each kind).
(SELECT 'collections' AS tbl, id, amount AS value, 'amount is zero or negative' AS why FROM collections WHERE amount <= 0 ORDER BY id LIMIT 100)
UNION ALL (SELECT 'topups', id, amount, 'amount is zero or negative' FROM topups WHERE amount <= 0 ORDER BY id LIMIT 100)
UNION ALL (SELECT 'portal_payments', id, amount, 'amount is zero or negative' FROM portal_payments WHERE amount <= 0 ORDER BY id LIMIT 100)
UNION ALL (SELECT 'sms_payments', id, amount, 'amount is zero or negative' FROM sms_payments WHERE amount <= 0 ORDER BY id LIMIT 100)
UNION ALL (SELECT 'payments', id, amount, 'amount is negative' FROM payments WHERE amount < 0 ORDER BY id LIMIT 100)
UNION ALL (SELECT 'void_lines', l.id, l.void_id, 'its void record does not exist' FROM void_lines l LEFT JOIN payment_voids v ON v.id = l.void_id WHERE v.id IS NULL ORDER BY l.id LIMIT 100)
UNION ALL (SELECT 'payment_credits', c.id, c.payment_id, 'its payment does not exist' FROM payment_credits c LEFT JOIN payments p ON p.id = c.payment_id WHERE p.id IS NULL ORDER BY c.id LIMIT 100);
