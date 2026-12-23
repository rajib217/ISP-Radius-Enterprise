-- READ-ONLY report for S6 part 1 (docs/S6_VOID_MODEL_PLAN.md): money rows that cannot be voided EXACTLY because they carry no id links.
-- Per decision D-S6-3 such a row is never voided by matching note text; the panel will offer an ordinary correction for it instead.
-- Four SELECTs, no write. Run by hand on a copy or on the server:   mariadb radius < deploy/scan-unlinked-money.sql
--
-- 1. SUMMARY: how many rows of each kind, and the oldest and newest.
SELECT 'renewal without revert data (prev_status is NULL: made before Revert existed)' AS kind, COUNT(*) AS n, MIN(paid_at) AS oldest, MAX(paid_at) AS newest
  FROM payments WHERE days_added > 0 AND prev_status IS NULL
UNION ALL
SELECT 'payment that names a receipt in its note but has no collection_id', COUNT(*), MIN(paid_at), MAX(paid_at)
  FROM payments WHERE collection_id IS NULL AND note LIKE '%receipt CR-%'
UNION ALL
SELECT 'charge payment (note "Extra fee:") with no charge_id', COUNT(*), MIN(paid_at), MAX(paid_at)
  FROM payments WHERE charge_id IS NULL AND note LIKE 'Extra fee:%'
UNION ALL
SELECT 'renewal paid by a seller whose cost line has no payer_id (cost recorded, payer unknown)', COUNT(*), MIN(paid_at), MAX(paid_at)
  FROM payments WHERE days_added > 0 AND payer_id IS NULL AND cost IS NOT NULL AND cost > 0
UNION ALL
SELECT 'balance line of an SMS booking with no kind (E14: cannot be reversed)', COUNT(*), MIN(created_at), MAX(created_at)
  FROM sub_ledger WHERE kind = '' AND note LIKE 'bKash %(SMS)%' AND amount > 0
UNION ALL
SELECT 'gateway or SMS renewal (its payment is linked from a gateway row)', COUNT(*), MIN(p.paid_at), MAX(p.paid_at)
  FROM payments p WHERE EXISTS (SELECT 1 FROM portal_payments pp WHERE pp.payment_ref = p.id) OR EXISTS (SELECT 1 FROM sms_payments sp WHERE sp.payment_id = p.id);

-- 2. The renewals without revert data, newest first (first 200).
SELECT id AS payment_id, subscriber_id, username, amount, days_added, method, paid_at FROM payments
 WHERE days_added > 0 AND prev_status IS NULL ORDER BY id DESC LIMIT 200;

-- 3. Payments that name a receipt or a charge in their note but have no link column (first 200).
SELECT id AS payment_id, subscriber_id, username, amount, LEFT(note, 80) AS note_start, paid_at FROM payments
 WHERE (collection_id IS NULL AND note LIKE '%receipt CR-%') OR (charge_id IS NULL AND note LIKE 'Extra fee:%') ORDER BY id DESC LIMIT 200;

-- 4. SMS balance lines with no kind (first 200).
SELECT id AS ledger_id, subscriber_id, amount, LEFT(note, 80) AS note_start, created_at FROM sub_ledger
 WHERE kind = '' AND note LIKE 'bKash %(SMS)%' AND amount > 0 ORDER BY id DESC LIMIT 200;
