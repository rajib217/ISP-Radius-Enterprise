# FreeRADIUS database grants: least-privilege review (S0, audit finding N-02)

**Status: review only.** Nothing in this document was applied to any real database. The grants below were tried only on a
throw-away MariaDB 10.11.10 on the developer's machine (`tests/check_freeradius_grants.sh`). Changing grants or credentials on the
production server is a normal server task for whoever runs the server (no owner sign-off form); follow section 5 and keep the rollback line ready.

## 1. What is true today

`install.sh:394-395` gives the FreeRADIUS database user `SELECT, INSERT, UPDATE, DELETE` on **every table** of the `radius`
database, and the panel keeps its own tables (payments, balances, staff, settings, audit log) in that same database.
Tried on the isolated database with exactly those grants (`GRANTS=current bash tests/check_freeradius_grants.sh race_grants`), the
FreeRADIUS account **could**: read `payments`, change `payments`, read staff password hashes (`panel_admins.password_hash`), change
staff and customer balances, write the ledgers, read `settings` (where the bKash, SMS and backup secrets live, encrypted when the settings
key is present), delete audit rows, and rewrite or delete every customer's login rows. It could not change the schema.

This is what makes a weakness inside FreeRADIUS, in a FreeRADIUS query, or in a stored value that FreeRADIUS evaluates (audit
finding N-01, now closed in the panel by S0) reach the money. The grants are the second wall.

## 2. What FreeRADIUS really needs

From the stock FreeRADIUS 3.2 `mods-config/sql/main/mysql/queries.conf` plus the panel's own edits (`install.sh`, the post-auth
query with `reason`, `nas_ip`, `mac`):

| Table | Why | Rights |
|---|---|---|
| `radcheck`, `radreply` | authorise: check and reply items of the user | SELECT |
| `radusergroup`, `radgroupcheck`, `radgroupreply` | group membership and group items (the plan, expired policy) | SELECT |
| `nas` | `read_clients = yes`: routers and their secrets | SELECT |
| `radacct` | accounting start, interim update, stop, Accounting-On/Off; Simultaneous-Use count | SELECT, INSERT, UPDATE |
| `radpostauth` | the login log (the panel's trigger `radpostauth_pass` runs with the trigger owner's rights, not FreeRADIUS's) | INSERT |

FreeRADIUS does **not** need DELETE on any table, nor any right on the panel's other tables. The panel itself writes `radcheck`,
`radreply`, `radusergroup`, `radgroup*` and `nas` with its own account.

## 3. Proposed grants (not applied anywhere)

```sql
-- run as a database administrator, on the server, only after the owner approves; replace radius_fr by the FreeRADIUS user
REVOKE ALL PRIVILEGES, GRANT OPTION FROM 'radius_fr'@'localhost';
REVOKE ALL PRIVILEGES, GRANT OPTION FROM 'radius_fr'@'127.0.0.1';
GRANT SELECT ON radius.radcheck      TO 'radius_fr'@'localhost', 'radius_fr'@'127.0.0.1';
GRANT SELECT ON radius.radreply      TO 'radius_fr'@'localhost', 'radius_fr'@'127.0.0.1';
GRANT SELECT ON radius.radusergroup  TO 'radius_fr'@'localhost', 'radius_fr'@'127.0.0.1';
GRANT SELECT ON radius.radgroupcheck TO 'radius_fr'@'localhost', 'radius_fr'@'127.0.0.1';
GRANT SELECT ON radius.radgroupreply TO 'radius_fr'@'localhost', 'radius_fr'@'127.0.0.1';
GRANT SELECT ON radius.nas           TO 'radius_fr'@'localhost', 'radius_fr'@'127.0.0.1';
GRANT SELECT, INSERT, UPDATE ON radius.radacct   TO 'radius_fr'@'localhost', 'radius_fr'@'127.0.0.1';
GRANT INSERT ON radius.radpostauth   TO 'radius_fr'@'localhost', 'radius_fr'@'127.0.0.1';
FLUSH PRIVILEGES;
```

Rollback (puts today's grants back):
`GRANT SELECT, INSERT, UPDATE, DELETE ON radius.* TO 'radius_fr'@'localhost', 'radius_fr'@'127.0.0.1'; FLUSH PRIVILEGES;`

## 4. Evidence from the isolated database

`bash tests/race_db_up.sh race_grants` then `bash tests/check_freeradius_grants.sh race_grants` (2026-12-20/21, MariaDB 10.11.10):

* With the **proposed** grants: all 9 statements shaped like FreeRADIUS's own (authorise check and reply, groups, nas, accounting start,
  interim/stop, simultaneous-use, post-auth with the extra columns and the trigger) **succeed**, and all 11 forbidden statements (read or
  write payments, read staff hashes, write balances and ledgers, read settings, delete audit rows, change or delete login rows, create a
  table) are **refused**.
* With **today's** grants the same script: the 9 allowed statements succeed and 10 of the 11 forbidden ones also succeed (only the schema change is refused).

The statements are written from the shape of the stock queries, **not** captured from a running FreeRADIUS with the MySQL driver (that driver is not
installed on the test machine). That is why section 5 exists.

## 5. Before applying anywhere real

1. On the server, list the tables FreeRADIUS's own configuration touches and compare with section 2, for example:
   `grep -hoiE "(from|into|update|join|delete from)[ ]+[\$\{\}._a-z0-9]+" /etc/freeradius/3.0/mods-config/sql/main/mysql/queries.conf | sort | uniq -c`
   and look at `mods-enabled/` for any other SQL module (`sqlcounter`, `sqlippool`) that the stock list does not cover. Any extra table or right found goes into the grants first.
2. Rehearse on a **restored copy** of production with a real FreeRADIUS: grants applied, then login, accounting start/interim/stop, a refused login (post-auth), a router added (read_clients) and a reload, with `freeradius -X` open to see any `Access denied`.
3. Apply on production in a quiet hour with the rollback line ready; watch `journalctl -u freeradius` for `Access denied` for five minutes.
4. Anything else that connects with the FreeRADIUS account (monitoring scripts, other tools) must be found first. The panel itself uses its own account (`DB_USER` in `panel.env`).
5. The installer (`install.sh:394-395`) and `update.sh` must be changed in the same step so a re-install does not widen the grants again. That change is **not** part of S0 and has not been made.

## 6. What is not covered

* The panel's own database account keeps wide rights on purpose (Backup > Restore needs CREATE, DROP, ALTER). Splitting the panel into its own database is the stronger fix and is a design choice for later (not blocking).
* A separate database for the panel would also remove the shared-table risk entirely. It needs a migration plan and is outside S0.
* Production grants were **not** read or changed by this work.
