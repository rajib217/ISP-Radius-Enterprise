-- READ-ONLY report for the TrxID registry (S5): what the backfill did with the bookings old code left, and what it could not.
-- Three SELECTs, no write. Run it by hand on a copy or on the server:   mariadb radius < deploy/scan-trx-backfill.sql
-- It prints no password and changes no row. An empty result means nothing to report.
--
-- 1. COLLISIONS: one TrxID booked more than once (several rows in one table or rows in several tables). The oldest booking owns the
--    claim; the others stay as they are, and every one of them is listed here with its table, id and time, oldest first.
SELECT b.trx_norm, COUNT(*) AS booked_rows, GROUP_CONCAT(DISTINCT b.src ORDER BY b.src) AS tables,
       GROUP_CONCAT(CONCAT(b.src, '#', b.id, ' ', b.created_at) ORDER BY b.created_at, b.src, b.id SEPARATOR ' | ') AS records
  FROM (
    SELECT CONVERT(UPPER(REGEXP_REPLACE(trx_id, '^[[:space:]]+|[[:space:]]+$', '')) USING utf8mb4) COLLATE utf8mb4_bin AS trx_norm, 'collections' AS src, id, created_at
      FROM collections WHERE status = 'posted' AND trx_id IS NOT NULL
    UNION ALL
    SELECT CONVERT(UPPER(REGEXP_REPLACE(trx_id, '^[[:space:]]+|[[:space:]]+$', '')) USING utf8mb4) COLLATE utf8mb4_bin, 'topups', id, created_at
      FROM topups WHERE status = 'completed' AND trx_id IS NOT NULL
    UNION ALL
    SELECT CONVERT(UPPER(REGEXP_REPLACE(trx_id, '^[[:space:]]+|[[:space:]]+$', '')) USING utf8mb4) COLLATE utf8mb4_bin, 'portal_payments', id, created_at
      FROM portal_payments WHERE status = 'completed' AND trx_id IS NOT NULL
    UNION ALL
    SELECT CONVERT(UPPER(REGEXP_REPLACE(trx_id, '^[[:space:]]+|[[:space:]]+$', '')) USING utf8mb4) COLLATE utf8mb4_bin, 'sms_payments', id, created_at
      FROM sms_payments WHERE status IN ('renewed', 'balance') AND trx_id IS NOT NULL
  ) b
 WHERE b.trx_norm REGEXP '^[A-Z0-9]{6,32}$'
 GROUP BY b.trx_norm HAVING COUNT(*) > 1
 ORDER BY b.trx_norm;

-- 2. CLAIM OWNERS: which booking owns each claim now.
SELECT c.trx_norm, c.source, c.source_id, c.state, c.actor, c.created_at FROM trx_claims c ORDER BY c.created_at, c.trx_norm;

-- 3. MALFORMED OR EMPTY TrxIDs on booked bKash money: no claim can be made for these (they are not in canonical form). Nothing is changed.
SELECT m.src AS source, m.id AS source_id, m.trx_raw, m.reason, m.created_at
  FROM (
    SELECT 'collections' AS src, id, CONVERT(trx_id USING utf8mb4) COLLATE utf8mb4_bin AS trx_raw, created_at, IF(trx_id IS NULL OR TRIM(trx_id) = '', 'empty', 'not 6-32 letters and digits') AS reason
      FROM collections WHERE status = 'posted' AND method = 'bkash'
        AND (trx_id IS NULL OR UPPER(REGEXP_REPLACE(trx_id, '^[[:space:]]+|[[:space:]]+$', '')) NOT REGEXP '^[A-Z0-9]{6,32}$')
    UNION ALL
    SELECT 'topups', id, CONVERT(trx_id USING utf8mb4) COLLATE utf8mb4_bin, created_at, IF(trx_id IS NULL OR TRIM(trx_id) = '', 'empty', 'not 6-32 letters and digits')
      FROM topups WHERE status = 'completed'
        AND (trx_id IS NULL OR UPPER(REGEXP_REPLACE(trx_id, '^[[:space:]]+|[[:space:]]+$', '')) NOT REGEXP '^[A-Z0-9]{6,32}$')
    UNION ALL
    SELECT 'portal_payments', id, CONVERT(trx_id USING utf8mb4) COLLATE utf8mb4_bin, created_at, IF(trx_id IS NULL OR TRIM(trx_id) = '', 'empty', 'not 6-32 letters and digits')
      FROM portal_payments WHERE status = 'completed'
        AND (trx_id IS NULL OR UPPER(REGEXP_REPLACE(trx_id, '^[[:space:]]+|[[:space:]]+$', '')) NOT REGEXP '^[A-Z0-9]{6,32}$')
    UNION ALL
    SELECT 'sms_payments', id, CONVERT(trx_id USING utf8mb4) COLLATE utf8mb4_bin, created_at, IF(TRIM(trx_id) = '', 'empty', 'not 6-32 letters and digits')
      FROM sms_payments WHERE status IN ('renewed', 'balance')
        AND UPPER(REGEXP_REPLACE(trx_id, '^[[:space:]]+|[[:space:]]+$', '')) NOT REGEXP '^[A-Z0-9]{6,32}$'
  ) m
 ORDER BY m.created_at, m.src, m.id;
