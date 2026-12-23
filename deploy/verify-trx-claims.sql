-- READ-ONLY gate for the TrxID registry (S5): booked money whose TrxID has NO claim. The result must be EMPTY before the registry is
-- called complete (update.sh runs it after the final backfill pass and stops loudly when a row comes back). One SELECT, no write.
-- A TrxID booked twice is not listed here: its oldest booking owns the claim and deploy/scan-trx-backfill.sql reports the rest.
SELECT b.src AS source, b.id AS source_id, b.trx_norm, b.created_at
  FROM (
    SELECT 'collections' AS src, id, CONVERT(UPPER(REGEXP_REPLACE(trx_id, '^[[:space:]]+|[[:space:]]+$', '')) USING utf8mb4) COLLATE utf8mb4_bin AS trx_norm, created_at
      FROM collections WHERE status = 'posted' AND trx_id IS NOT NULL
    UNION ALL
    SELECT 'topups', id, CONVERT(UPPER(REGEXP_REPLACE(trx_id, '^[[:space:]]+|[[:space:]]+$', '')) USING utf8mb4) COLLATE utf8mb4_bin, created_at
      FROM topups WHERE status = 'completed' AND trx_id IS NOT NULL
    UNION ALL
    SELECT 'portal_payments', id, CONVERT(UPPER(REGEXP_REPLACE(trx_id, '^[[:space:]]+|[[:space:]]+$', '')) USING utf8mb4) COLLATE utf8mb4_bin, created_at
      FROM portal_payments WHERE status = 'completed' AND trx_id IS NOT NULL
    UNION ALL
    SELECT 'sms_payments', id, CONVERT(UPPER(REGEXP_REPLACE(trx_id, '^[[:space:]]+|[[:space:]]+$', '')) USING utf8mb4) COLLATE utf8mb4_bin, created_at
      FROM sms_payments WHERE status IN ('renewed', 'balance') AND trx_id IS NOT NULL
  ) b
 WHERE b.trx_norm REGEXP '^[A-Z0-9]{6,32}$'
   AND NOT EXISTS (SELECT 1 FROM trx_claims c WHERE c.trx_norm = b.trx_norm)
 ORDER BY b.created_at, b.src, b.id;
