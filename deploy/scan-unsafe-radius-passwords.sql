-- READ-ONLY scan: stored RADIUS values that FreeRADIUS would evaluate or reshape (audit finding N-01 / N-16).
--
-- Why: FreeRADIUS treats a stored value that starts and ends with a back quote as an expression and evaluates it when the
-- user is authorised, and it strips one pair of single or double quotes around a stored value (so the customer's real
-- password then fails). The panel now refuses such passwords (radius.password_hazard), but rows written before that fix
-- may still exist.
--
-- How to use (the owner decides when and where; this was NOT run against production by the audit or by S0):
--   mariadb radius < deploy/scan-unsafe-radius-passwords.sql
--
-- What it does: one SELECT, no write. It lists table, row id, username or group and the reason. It never prints the value
-- itself, so the output is safe to read and to save. An empty result means nothing was found.
-- Passwords: any radcheck / radreply / radgroupcheck / radgroupreply row whose value is wrapped in a quote pair, plus
-- Cleartext-Password rows that contain the expression marker or a control character.
SELECT 'radcheck' AS source_table, rc.id AS row_id, rc.username AS username, rc.attribute AS attribute,
       CASE WHEN CHAR_LENGTH(rc.value) >= 2 AND LEFT(rc.value, 1) IN ('''', '"', '`') AND RIGHT(rc.value, 1) = LEFT(rc.value, 1)
                 THEN 'wrapped in a quote pair'
            WHEN LOCATE('%{', rc.value) > 0 THEN 'contains the expression marker'
            ELSE 'contains a control character' END AS reason
  FROM radcheck rc
 WHERE (CHAR_LENGTH(rc.value) >= 2 AND LEFT(rc.value, 1) IN ('''', '"', '`') AND RIGHT(rc.value, 1) = LEFT(rc.value, 1))
    OR (rc.attribute = 'Cleartext-Password' AND (LOCATE('%{', rc.value) > 0 OR rc.value REGEXP '[[:cntrl:]]'))
UNION ALL
SELECT 'radreply', rr.id, rr.username, rr.attribute, 'wrapped in a quote pair'
  FROM radreply rr
 WHERE CHAR_LENGTH(rr.value) >= 2 AND LEFT(rr.value, 1) IN ('''', '"', '`') AND RIGHT(rr.value, 1) = LEFT(rr.value, 1)
UNION ALL
SELECT 'radgroupcheck', gc.id, gc.groupname, gc.attribute, 'wrapped in a quote pair'
  FROM radgroupcheck gc
 WHERE CHAR_LENGTH(gc.value) >= 2 AND LEFT(gc.value, 1) IN ('''', '"', '`') AND RIGHT(gc.value, 1) = LEFT(gc.value, 1)
UNION ALL
SELECT 'radgroupreply', gr.id, gr.groupname, gr.attribute, 'wrapped in a quote pair'
  FROM radgroupreply gr
 WHERE CHAR_LENGTH(gr.value) >= 2 AND LEFT(gr.value, 1) IN ('''', '"', '`') AND RIGHT(gr.value, 1) = LEFT(gr.value, 1)
 ORDER BY 1, 3, 2;
