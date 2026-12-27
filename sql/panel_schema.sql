-- ISP RADIUS Panel: extra tables and indexes.
-- Run AFTER the stock FreeRADIUS schema (radacct, radcheck, nas ...) exists.
-- Safe to run more than once.

CREATE TABLE IF NOT EXISTS panel_admins (
  id            INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  username      VARCHAR(64)  NOT NULL UNIQUE,
  full_name     VARCHAR(128) NOT NULL DEFAULT '',
  password_hash VARCHAR(255) NOT NULL,
  role          ENUM('admin','support') NOT NULL DEFAULT 'support',
  is_active     TINYINT(1)   NOT NULL DEFAULT 1,
  last_login    DATETIME NULL,
  created_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- A plan is also the RADIUS group (plans.name = radusergroup.groupname)
CREATE TABLE IF NOT EXISTS plans (
  id               INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  name             VARCHAR(64)  NOT NULL UNIQUE,
  label            VARCHAR(128) NOT NULL DEFAULT '',
  download_mbps    INT UNSIGNED NOT NULL DEFAULT 10,
  upload_mbps      INT UNSIGNED NOT NULL DEFAULT 10,
  rate_custom      VARCHAR(255) NULL,
  price            DECIMAL(10,2) NOT NULL DEFAULT 0,
  validity_days    INT UNSIGNED NOT NULL DEFAULT 30,
  pool_name        VARCHAR(64)  NULL,
  simultaneous_use TINYINT UNSIGNED NOT NULL DEFAULT 1,
  created_at       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS subscribers (
  id          INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  username    VARCHAR(64)  NOT NULL UNIQUE,
  full_name   VARCHAR(128) NOT NULL DEFAULT '',
  phone       VARCHAR(32)  NOT NULL DEFAULT '',
  email       VARCHAR(128) NOT NULL DEFAULT '',
  address     VARCHAR(255) NOT NULL DEFAULT '',
  area        VARCHAR(64)  NOT NULL DEFAULT '',
  plan_id     INT UNSIGNED NULL,
  status      ENUM('active','suspended') NOT NULL DEFAULT 'active',
  expiry_date DATE NULL,
  static_ip   VARCHAR(45)  NULL,
  notes       TEXT NULL,
  created_by  VARCHAR(64)  NOT NULL DEFAULT '',
  created_at  DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at  DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  KEY idx_plan (plan_id),
  KEY idx_status_exp (status, expiry_date),
  KEY idx_area (area),
  KEY idx_phone (phone),
  KEY idx_created (created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS payments (
  id            INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  subscriber_id INT UNSIGNED NULL,
  username      VARCHAR(64) NOT NULL,
  amount        DECIMAL(10,2) NOT NULL DEFAULT 0,
  days_added    INT UNSIGNED NOT NULL DEFAULT 0,
  method        VARCHAR(32) NOT NULL DEFAULT 'cash',
  note          VARCHAR(255) NOT NULL DEFAULT '',
  period_to     DATE NULL,
  received_by   VARCHAR(64) NOT NULL DEFAULT '',
  paid_at       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_sub (subscriber_id),
  KEY idx_user (username),
  KEY idx_paid (paid_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS audit_log (
  id         BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  admin      VARCHAR(64)  NOT NULL DEFAULT '',
  action     VARCHAR(64)  NOT NULL,
  target     VARCHAR(128) NOT NULL DEFAULT '',
  detail     VARCHAR(500) NOT NULL DEFAULT '',
  ip         VARCHAR(45)  NOT NULL DEFAULT '',
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_created (created_at),
  KEY idx_ip_action (ip, action, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS stats_snapshots (
  ts     DATETIME NOT NULL PRIMARY KEY,
  online INT UNSIGNED NOT NULL DEFAULT 0
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS server_stats (
  ts            DATETIME NOT NULL PRIMARY KEY,
  cpu_pct       DECIMAL(5,2) NOT NULL DEFAULT 0,
  load1         DECIMAL(6,2) NOT NULL DEFAULT 0,
  mem_used_mb   INT UNSIGNED NOT NULL DEFAULT 0,
  mem_total_mb  INT UNSIGNED NOT NULL DEFAULT 0,
  disk_used_gb  DECIMAL(10,2) NOT NULL DEFAULT 0,
  disk_total_gb DECIMAL(10,2) NOT NULL DEFAULT 0,
  db_mb         INT UNSIGNED NOT NULL DEFAULT 0
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS settings (
  skey   VARCHAR(64) NOT NULL PRIMARY KEY,
  svalue TEXT NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

INSERT IGNORE INTO settings (skey, svalue) VALUES
  ('isp_name', 'My ISP'),
  ('currency', 'BDT'),
  ('interim_interval', '600'),
  ('stale_minutes', '45'),
  ('authlog_days', '30'),
  ('archive_months', '12'),
  ('coa_port', '3799');

-- Indexes that matter at 20,000+ clients (MariaDB syntax)
ALTER TABLE radacct     ADD INDEX IF NOT EXISTS idx_user_stop (username, acctstoptime);
ALTER TABLE radacct     ADD INDEX IF NOT EXISTS idx_stop_nas (acctstoptime, nasipaddress);
ALTER TABLE radpostauth ADD INDEX IF NOT EXISTS idx_authdate (authdate);

-- Cold storage for old accounting rows (same structure as radacct)
CREATE TABLE IF NOT EXISTS radacct_archive LIKE radacct;


-- ====================================================================
--  Version 2: users and roles, accounting, inventory, network, tickets,
--  email / SMS, notes, documents
-- ====================================================================
-- VARCHAR (not ENUM) so that custom roles can be stored
ALTER TABLE panel_admins MODIFY role VARCHAR(32) NOT NULL DEFAULT 'support';

-- Roles the administrator creates (office-staff type); permissions live in role_perms / role_funcs under the same key
CREATE TABLE IF NOT EXISTS custom_roles (
  role_key   VARCHAR(32) NOT NULL PRIMARY KEY,
  name       VARCHAR(64) NOT NULL,
  created_by VARCHAR(64) NOT NULL DEFAULT '',
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
ALTER TABLE panel_admins ADD COLUMN IF NOT EXISTS phone         VARCHAR(32)  NOT NULL DEFAULT '';
ALTER TABLE panel_admins ADD COLUMN IF NOT EXISTS email         VARCHAR(128) NOT NULL DEFAULT '';
ALTER TABLE panel_admins ADD COLUMN IF NOT EXISTS department_id INT UNSIGNED NULL;
ALTER TABLE panel_admins ADD COLUMN IF NOT EXISTS zone_id       INT UNSIGNED NULL;
ALTER TABLE panel_admins ADD COLUMN IF NOT EXISTS parent_id     INT UNSIGNED NULL;
-- Optional TOTP two-factor auth (migration 0001; also added here so test/demo databases have the columns)
ALTER TABLE panel_admins ADD COLUMN IF NOT EXISTS totp_secret       VARCHAR(255) NOT NULL DEFAULT '';
ALTER TABLE panel_admins ADD COLUMN IF NOT EXISTS totp_enabled      TINYINT(1)   NOT NULL DEFAULT 0;
ALTER TABLE panel_admins ADD COLUMN IF NOT EXISTS totp_backup_codes TEXT         NULL;
ALTER TABLE panel_admins ADD COLUMN IF NOT EXISTS totp_last_step    BIGINT       NOT NULL DEFAULT 0;

-- Changes to the built-in permissions of a role (module x none/view/edit)
CREATE TABLE IF NOT EXISTS role_funcs (
  role    VARCHAR(32) NOT NULL,
  fkey    VARCHAR(48) NOT NULL,
  allowed TINYINT(1)  NOT NULL DEFAULT 0,
  PRIMARY KEY (role, fkey)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS role_perms (
  role   VARCHAR(32) NOT NULL,
  module VARCHAR(32) NOT NULL,
  level  ENUM('none','view','edit') NOT NULL DEFAULT 'none',
  PRIMARY KEY (role, module)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- A staff member with rows here may only use these plans (no rows = all plans)
CREATE TABLE IF NOT EXISTS user_plans (
  user_id INT UNSIGNED NOT NULL,
  plan_id INT UNSIGNED NOT NULL,
  PRIMARY KEY (user_id, plan_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS departments (
  id          INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  name        VARCHAR(64)  NOT NULL UNIQUE,
  description VARCHAR(255) NOT NULL DEFAULT ''
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS zones (
  id          INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  name        VARCHAR(64)  NOT NULL UNIQUE,
  description VARCHAR(255) NOT NULL DEFAULT ''
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS areas (
  id      INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  name    VARCHAR(64)  NOT NULL UNIQUE,
  note    VARCHAR(255) NOT NULL DEFAULT '',
  zone_id INT UNSIGNED NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
-- areas already typed into customer records become area entries
INSERT IGNORE INTO areas (name) SELECT DISTINCT area FROM subscribers WHERE area <> '';

CREATE TABLE IF NOT EXISTS expenses (
  id         INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  spent_on   DATE NOT NULL,
  category   VARCHAR(64)  NOT NULL DEFAULT 'Other',
  amount     DECIMAL(12,2) NOT NULL DEFAULT 0,
  paid_to    VARCHAR(128) NOT NULL DEFAULT '',
  method     VARCHAR(32)  NOT NULL DEFAULT 'cash',
  note       VARCHAR(255) NOT NULL DEFAULT '',
  created_by VARCHAR(64)  NOT NULL DEFAULT '',
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_spent (spent_on)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS inventory_items (
  id        INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  name      VARCHAR(128) NOT NULL,
  category  VARCHAR(64)  NOT NULL DEFAULT 'Other',
  sku       VARCHAR(64)  NOT NULL DEFAULT '',
  unit      VARCHAR(16)  NOT NULL DEFAULT 'pcs',
  qty       INT NOT NULL DEFAULT 0,
  min_qty   INT NOT NULL DEFAULT 0,
  unit_cost DECIMAL(12,2) NOT NULL DEFAULT 0,
  location  VARCHAR(128) NOT NULL DEFAULT '',
  note      VARCHAR(255) NOT NULL DEFAULT '',
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_cat (category)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS inventory_moves (
  id            BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  item_id       INT UNSIGNED NOT NULL,
  kind          ENUM('in','out','assign','return','adjust') NOT NULL,
  qty           INT NOT NULL,
  subscriber_id INT UNSIGNED NULL,
  username      VARCHAR(64)  NOT NULL DEFAULT '',
  serial        VARCHAR(128) NOT NULL DEFAULT '',
  note          VARCHAR(255) NOT NULL DEFAULT '',
  by_user       VARCHAR(64)  NOT NULL DEFAULT '',
  created_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_item (item_id, created_at),
  KEY idx_sub (subscriber_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS net_devices (
  id           INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  name         VARCHAR(128) NOT NULL,
  kind         VARCHAR(32)  NOT NULL DEFAULT 'olt',
  ip           VARCHAR(45)  NOT NULL DEFAULT '',
  location     VARCHAR(128) NOT NULL DEFAULT '',
  zone_id      INT UNSIGNED NULL,
  notes        VARCHAR(255) NOT NULL DEFAULT '',
  last_status  VARCHAR(8)   NOT NULL DEFAULT '',
  last_checked DATETIME NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS ip_pools (
  id      INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  name    VARCHAR(64)  NOT NULL UNIQUE,
  ranges  TEXT NOT NULL,
  gateway VARCHAR(45)  NOT NULL DEFAULT '',
  nas_id  INT NULL,
  note    VARCHAR(255) NOT NULL DEFAULT ''
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS tickets (
  id            INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  subscriber_id INT UNSIGNED NULL,
  username      VARCHAR(64)  NOT NULL DEFAULT '',
  subject       VARCHAR(200) NOT NULL,
  category      VARCHAR(32)  NOT NULL DEFAULT 'other',
  priority      VARCHAR(16)  NOT NULL DEFAULT 'normal',
  status        VARCHAR(16)  NOT NULL DEFAULT 'open',
  department_id INT UNSIGNED NULL,
  assigned_to   INT UNSIGNED NULL,
  created_by    VARCHAR(64)  NOT NULL DEFAULT '',
  created_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  closed_at     DATETIME NULL,
  KEY idx_status (status, updated_at),
  KEY idx_sub (subscriber_id),
  KEY idx_assigned (assigned_to)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS ticket_replies (
  id         INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  ticket_id  INT UNSIGNED NOT NULL,
  author     VARCHAR(64) NOT NULL DEFAULT '',
  body       TEXT NOT NULL,
  internal   TINYINT(1) NOT NULL DEFAULT 0,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_ticket (ticket_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Waiting / sent / failed SMS and emails. The isp-panel-sender service delivers them.
CREATE TABLE IF NOT EXISTS outbox (
  id            BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  channel       ENUM('sms','email') NOT NULL,
  to_addr       VARCHAR(160) NOT NULL,
  subject       VARCHAR(200) NOT NULL DEFAULT '',
  body          TEXT NOT NULL,
  subscriber_id INT UNSIGNED NULL,
  dedupe        VARCHAR(100) NULL,
  batch         VARCHAR(16) NULL,
  status        ENUM('pending','sent','failed') NOT NULL DEFAULT 'pending',
  tries         TINYINT UNSIGNED NOT NULL DEFAULT 0,
  error         VARCHAR(255) NOT NULL DEFAULT '',
  created_by    VARCHAR(64) NOT NULL DEFAULT '',
  created_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  sent_at       DATETIME NULL,
  UNIQUE KEY uq_dedupe (dedupe),
  KEY idx_queue (channel, status, id),
  KEY idx_batch (batch),
  KEY idx_sub (subscriber_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS message_templates (
  id      INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  kind    ENUM('sms','email') NOT NULL,
  name    VARCHAR(64) NOT NULL,
  subject VARCHAR(200) NOT NULL DEFAULT '',
  body    TEXT NOT NULL,
  UNIQUE KEY uq_kind_name (kind, name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS notes (
  id            INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  user_id       INT UNSIGNED NOT NULL,
  author        VARCHAR(64) NOT NULL DEFAULT '',
  title         VARCHAR(120) NOT NULL DEFAULT '',
  body          TEXT NOT NULL,
  color         VARCHAR(16) NOT NULL DEFAULT 'yellow',
  shared        TINYINT(1) NOT NULL DEFAULT 0,
  pinned        TINYINT(1) NOT NULL DEFAULT 0,
  subscriber_id INT UNSIGNED NULL,
  created_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  KEY idx_user (user_id),
  KEY idx_sub (subscriber_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS documents (
  id            INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  title         VARCHAR(200) NOT NULL,
  category      VARCHAR(64)  NOT NULL DEFAULT 'Other',
  subscriber_id INT UNSIGNED NULL,
  filename      VARCHAR(255) NOT NULL,
  stored        VARCHAR(80)  NOT NULL,
  size          BIGINT UNSIGNED NOT NULL DEFAULT 0,
  uploaded_by   VARCHAR(64)  NOT NULL DEFAULT '',
  created_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_sub (subscriber_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS fees (
  id     INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  name   VARCHAR(64) NOT NULL,
  kind   ENUM('tax','fee') NOT NULL DEFAULT 'fee',
  mode   ENUM('percent','fixed') NOT NULL DEFAULT 'fixed',
  value  DECIMAL(10,2) NOT NULL DEFAULT 0,
  active TINYINT(1) NOT NULL DEFAULT 1,
  note   VARCHAR(255) NOT NULL DEFAULT ''
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS mac_bind    VARCHAR(17) NOT NULL DEFAULT '';
ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS grace_until DATE NULL;

CREATE TABLE IF NOT EXISTS sub_charges (
  id            INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  subscriber_id INT UNSIGNED NOT NULL,
  name          VARCHAR(64) NOT NULL,
  amount        DECIMAL(10,2) NOT NULL DEFAULT 0,
  paid          TINYINT(1) NOT NULL DEFAULT 0,
  note          VARCHAR(255) NOT NULL DEFAULT '',
  created_by    VARCHAR(64) NOT NULL DEFAULT '',
  created_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  paid_at       DATETIME NULL,
  KEY idx_sub (subscriber_id, paid)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

ALTER TABLE plans ADD COLUMN IF NOT EXISTS description VARCHAR(255) NOT NULL DEFAULT '';
ALTER TABLE plans ADD COLUMN IF NOT EXISTS invoice_desc VARCHAR(255) NOT NULL DEFAULT '';
ALTER TABLE plans ADD COLUMN IF NOT EXISTS billing_type VARCHAR(10) NOT NULL DEFAULT 'prepaid';
ALTER TABLE plans ADD COLUMN IF NOT EXISTS service_type VARCHAR(16) NOT NULL DEFAULT 'Internet';
ALTER TABLE plans ADD COLUMN IF NOT EXISTS duration INT UNSIGNED NOT NULL DEFAULT 30;
ALTER TABLE plans ADD COLUMN IF NOT EXISTS duration_type VARCHAR(8) NOT NULL DEFAULT 'day';
ALTER TABLE plans ADD COLUMN IF NOT EXISTS auto_renew TINYINT(1) NOT NULL DEFAULT 0;
ALTER TABLE plans ADD COLUMN IF NOT EXISTS require_balance TINYINT(1) NOT NULL DEFAULT 0;
ALTER TABLE plans ADD COLUMN IF NOT EXISTS auto_invoice TINYINT(1) NOT NULL DEFAULT 0;
ALTER TABLE plans ADD COLUMN IF NOT EXISTS invoice_day TINYINT UNSIGNED NULL;
ALTER TABLE plans ADD COLUMN IF NOT EXISTS fixed_expire_day TINYINT UNSIGNED NULL;
ALTER TABLE plans ADD COLUMN IF NOT EXISTS fixed_expire_acct TINYINT(1) NOT NULL DEFAULT 0;
ALTER TABLE plans ADD COLUMN IF NOT EXISTS fixed_expire_acct_mode VARCHAR(8) NOT NULL DEFAULT 'daily';
ALTER TABLE plans ADD COLUMN IF NOT EXISTS fixed_expire_time VARCHAR(5) NULL;
ALTER TABLE plans ADD COLUMN IF NOT EXISTS bandwidth_value DECIMAL(12,2) NULL;
ALTER TABLE plans ADD COLUMN IF NOT EXISTS bandwidth_type  VARCHAR(8) NOT NULL DEFAULT '';
ALTER TABLE plans ADD COLUMN IF NOT EXISTS speed_from_policy TINYINT(1) NOT NULL DEFAULT 0;
ALTER TABLE plans ADD COLUMN IF NOT EXISTS policy_group VARCHAR(64) NOT NULL DEFAULT '';
ALTER TABLE plans ADD COLUMN IF NOT EXISTS expired_policy VARCHAR(64) NOT NULL DEFAULT '';
ALTER TABLE plans ADD COLUMN IF NOT EXISTS disabled_policy VARCHAR(64) NOT NULL DEFAULT '';
ALTER TABLE plans ADD COLUMN IF NOT EXISTS quota_total_gb DECIMAL(10,2) NULL;
ALTER TABLE plans ADD COLUMN IF NOT EXISTS quota_total_action VARCHAR(12) NOT NULL DEFAULT 'disconnect';
ALTER TABLE plans ADD COLUMN IF NOT EXISTS quota_total_policy VARCHAR(64) NOT NULL DEFAULT '';
ALTER TABLE plans ADD COLUMN IF NOT EXISTS quota_daily_gb DECIMAL(10,2) NULL;
ALTER TABLE plans ADD COLUMN IF NOT EXISTS quota_daily_action VARCHAR(12) NOT NULL DEFAULT 'disconnect';
ALTER TABLE plans ADD COLUMN IF NOT EXISTS quota_daily_policy VARCHAR(64) NOT NULL DEFAULT '';
ALTER TABLE plans ADD COLUMN IF NOT EXISTS quota_weekly_gb DECIMAL(10,2) NULL;
ALTER TABLE plans ADD COLUMN IF NOT EXISTS quota_weekly_action VARCHAR(12) NOT NULL DEFAULT 'disconnect';
ALTER TABLE plans ADD COLUMN IF NOT EXISTS quota_weekly_policy VARCHAR(64) NOT NULL DEFAULT '';
ALTER TABLE plans ADD COLUMN IF NOT EXISTS quota_weekly_reset TINYINT UNSIGNED NOT NULL DEFAULT 0;
ALTER TABLE plans ADD COLUMN IF NOT EXISTS quota_session_min INT UNSIGNED NULL;
ALTER TABLE plans ADD COLUMN IF NOT EXISTS quota_session_action VARCHAR(12) NOT NULL DEFAULT 'disconnect';
ALTER TABLE plans ADD COLUMN IF NOT EXISTS quota_session_policy VARCHAR(64) NOT NULL DEFAULT '';
ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS quota_hit VARCHAR(8) NOT NULL DEFAULT '';
ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS balance      DECIMAL(10,2) NOT NULL DEFAULT 0;
ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS net_disabled TINYINT(1) NOT NULL DEFAULT 0;
ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS sms_on       TINYINT(1) NOT NULL DEFAULT 1;
ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS email_on     TINYINT(1) NOT NULL DEFAULT 1;
ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS auto_mac     TINYINT(1) NOT NULL DEFAULT 0;
ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS auto_renew   TINYINT(1) NOT NULL DEFAULT 0;
ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS photo        VARCHAR(8) NOT NULL DEFAULT '';
ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS identity     VARCHAR(32) NOT NULL DEFAULT '';
ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS serial       VARCHAR(32) NOT NULL DEFAULT '';
ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS nas_ip       VARCHAR(45) NOT NULL DEFAULT '';
ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS conn_type     VARCHAR(16) NOT NULL DEFAULT '';
ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS vol_total_gb  DECIMAL(10,2) NULL;
ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS vol_used_gb   DECIMAL(10,2) NULL;
ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS sess_total_min INT UNSIGNED NULL;
ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS sess_used_min  INT UNSIGNED NULL;
ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS disc_type     VARCHAR(8) NOT NULL DEFAULT '';
ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS discount      DECIMAL(10,2) NOT NULL DEFAULT 0;
ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS box_pop_no    VARCHAR(64)  NOT NULL DEFAULT '';
ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS box_pop_addr  VARCHAR(128) NOT NULL DEFAULT '';
ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS mc_board      VARCHAR(64)  NOT NULL DEFAULT '';
ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS electricity   VARCHAR(64)  NOT NULL DEFAULT '';
ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS cable_type    VARCHAR(64)  NOT NULL DEFAULT '';
ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS uplink_port   VARCHAR(64)  NOT NULL DEFAULT '';
ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS fiber_code    VARCHAR(64)  NOT NULL DEFAULT '';
ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS fiber_color   VARCHAR(64)  NOT NULL DEFAULT '';
CREATE TABLE IF NOT EXISTS coa_log (
  id         BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  username   VARCHAR(64) NOT NULL,
  nas_ip     VARCHAR(45) NOT NULL DEFAULT '',
  ok         TINYINT(1) NOT NULL DEFAULT 0,
  message    VARCHAR(255) NOT NULL DEFAULT '',
  created_by VARCHAR(64) NOT NULL DEFAULT '',
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_user (username, id),
  KEY idx_created (created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
-- In-app notifications for customers (portal / its app): payment, balance, expiring, expired, custom (appnotify.py)
CREATE TABLE IF NOT EXISTS sub_notifications (
  id            INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  subscriber_id INT UNSIGNED NOT NULL,
  kind          VARCHAR(16)  NOT NULL DEFAULT 'custom',
  title         VARCHAR(120) NOT NULL DEFAULT '',
  body          VARCHAR(600) NOT NULL DEFAULT '',
  link          VARCHAR(255) NOT NULL DEFAULT '',
  dedupe        VARCHAR(120) NULL,
  created_by    VARCHAR(64)  NOT NULL DEFAULT '',
  created_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  read_at       DATETIME NULL,
  UNIQUE KEY uq_dedupe (subscriber_id, dedupe),
  KEY idx_sub (subscriber_id, id),
  KEY idx_created (created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

ALTER TABLE sub_notifications ADD COLUMN IF NOT EXISTS pushed_at DATETIME NULL;
ALTER TABLE sub_notifications ADD INDEX IF NOT EXISTS idx_push (pushed_at, id);

-- Web Push subscriptions of the customers' browsers / installed apps (webpush.py, sent by isp-panel-sender)
CREATE TABLE IF NOT EXISTS push_subscriptions (
  id            INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  subscriber_id INT UNSIGNED NOT NULL,
  endpoint_hash CHAR(40)      NOT NULL,
  endpoint      VARCHAR(1000) NOT NULL,
  p256dh        VARCHAR(255)  NOT NULL,
  auth          VARCHAR(64)   NOT NULL,
  user_agent    VARCHAR(255)  NOT NULL DEFAULT '',
  created_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  last_ok       DATETIME NULL,
  fails         INT UNSIGNED NOT NULL DEFAULT 0,
  UNIQUE KEY uq_endpoint (endpoint_hash),
  KEY idx_sub (subscriber_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS sub_ledger (
  id            INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  subscriber_id INT UNSIGNED NOT NULL,
  amount        DECIMAL(10,2) NOT NULL,
  balance_after DECIMAL(10,2) NOT NULL DEFAULT 0,
  note          VARCHAR(255) NOT NULL DEFAULT '',
  created_by    VARCHAR(64) NOT NULL DEFAULT '',
  created_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_sub (subscriber_id, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS plan_fees (
  plan_id INT UNSIGNED NOT NULL,
  fee_id  INT UNSIGNED NOT NULL,
  PRIMARY KEY (plan_id, fee_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

ALTER TABLE nas ADD COLUMN IF NOT EXISTS group_id     INT UNSIGNED NULL;
ALTER TABLE nas ADD COLUMN IF NOT EXISTS coa_enabled  TINYINT(1) NOT NULL DEFAULT 1;
ALTER TABLE nas ADD COLUMN IF NOT EXISTS last_status  VARCHAR(8) NOT NULL DEFAULT '';
ALTER TABLE nas ADD COLUMN IF NOT EXISTS last_checked DATETIME NULL;
ALTER TABLE net_devices ADD COLUMN IF NOT EXISTS nas_id INT UNSIGNED NULL;
ALTER TABLE net_devices ADD COLUMN IF NOT EXISTS created_by VARCHAR(64) NOT NULL DEFAULT '';

CREATE TABLE IF NOT EXISTS nas_groups (
  id   INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  name VARCHAR(64) NOT NULL UNIQUE,
  note VARCHAR(255) NOT NULL DEFAULT ''
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS mac_vendors (
  prefix VARCHAR(9) NOT NULL PRIMARY KEY,
  vendor VARCHAR(128) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
-- IEEE block: MA-L (6 hex digits), MA-M (7), MA-S (9); private = the owner asked IEEE to hide its name
ALTER TABLE mac_vendors ADD COLUMN IF NOT EXISTS block_type VARCHAR(8) NOT NULL DEFAULT 'MA-L';
ALTER TABLE mac_vendors ADD COLUMN IF NOT EXISTS private TINYINT(1) NOT NULL DEFAULT 0;
ALTER TABLE mac_vendors ADD COLUMN IF NOT EXISTS updated DATE NULL;

CREATE TABLE IF NOT EXISTS onus (
  id       INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  olt_id   INT UNSIGNED NULL,
  name     VARCHAR(64) NOT NULL DEFAULT '',
  serial   VARCHAR(64) NOT NULL DEFAULT '',
  mac      VARCHAR(17) NOT NULL DEFAULT '',
  username VARCHAR(64) NOT NULL DEFAULT '',
  pon_port VARCHAR(32) NOT NULL DEFAULT '',
  rx_dbm   DECIMAL(5,2) NULL,
  status   VARCHAR(12) NOT NULL DEFAULT 'online',
  note     VARCHAR(255) NOT NULL DEFAULT '',
  KEY idx_olt (olt_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS olt_snmp (
  device_id   INT UNSIGNED NOT NULL PRIMARY KEY,
  vendor      VARCHAR(16) NOT NULL DEFAULT 'other',
  model       VARCHAR(64) NOT NULL DEFAULT '',
  pon_type    VARCHAR(10) NOT NULL DEFAULT 'EPON',
  version     VARCHAR(4)  NOT NULL DEFAULT 'v2c',
  community   VARCHAR(64) NOT NULL DEFAULT 'public',
  port        INT UNSIGNED NOT NULL DEFAULT 161,
  timeout     TINYINT UNSIGNED NOT NULL DEFAULT 5,
  retries     TINYINT UNSIGNED NOT NULL DEFAULT 3,
  auto_poll   TINYINT(1) NOT NULL DEFAULT 1,
  if_regex    VARCHAR(128) NOT NULL DEFAULT '',
  oid_status  VARCHAR(128) NOT NULL DEFAULT '',
  oid_name    VARCHAR(128) NOT NULL DEFAULT '',
  oid_serial  VARCHAR(128) NOT NULL DEFAULT '',
  oid_rx      VARCHAR(128) NOT NULL DEFAULT '',
  oid_mac     VARCHAR(128) NOT NULL DEFAULT '',
  status_map  VARCHAR(128) NOT NULL DEFAULT '',
  rx_div      INT UNSIGNED NOT NULL DEFAULT 1,
  last_poll   DATETIME NULL,
  last_ok     TINYINT(1) NOT NULL DEFAULT 0,
  last_msg    VARCHAR(255) NOT NULL DEFAULT ''
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

ALTER TABLE onus ADD COLUMN IF NOT EXISTS onu_key   VARCHAR(64) NOT NULL DEFAULT '';
ALTER TABLE onus ADD COLUMN IF NOT EXISTS last_seen DATETIME NULL;
ALTER TABLE onus ADD COLUMN IF NOT EXISTS source    VARCHAR(8) NOT NULL DEFAULT 'manual';
ALTER TABLE onus ADD COLUMN IF NOT EXISTS tx_dbm    DECIMAL(5,2) NULL;
ALTER TABLE onus ADD COLUMN IF NOT EXISTS temp_c    DECIMAL(4,1) NULL;
ALTER TABLE onus ADD COLUMN IF NOT EXISTS volt_v    DECIMAL(6,2) NULL;
ALTER TABLE onus ADD COLUMN IF NOT EXISTS curr_ma   DECIMAL(7,2) NULL;
ALTER TABLE onus ADD COLUMN IF NOT EXISTS dist_m    INT NULL;
ALTER TABLE olt_snmp ADD COLUMN IF NOT EXISTS oid_volt VARCHAR(128) NOT NULL DEFAULT '';
ALTER TABLE olt_snmp ADD COLUMN IF NOT EXISTS oid_curr VARCHAR(128) NOT NULL DEFAULT '';
ALTER TABLE olt_snmp ADD COLUMN IF NOT EXISTS oid_dist VARCHAR(128) NOT NULL DEFAULT '';
ALTER TABLE olt_snmp ADD COLUMN IF NOT EXISTS volt_div INT UNSIGNED NOT NULL DEFAULT 1;
ALTER TABLE olt_snmp ADD COLUMN IF NOT EXISTS curr_div INT UNSIGNED NOT NULL DEFAULT 1;
CREATE TABLE IF NOT EXISTS onu_metrics (
  onu_id  INT UNSIGNED NOT NULL,
  ts      DATETIME NOT NULL,
  rx_dbm  DECIMAL(5,2) NULL,
  tx_dbm  DECIMAL(5,2) NULL,
  temp_c  DECIMAL(4,1) NULL,
  KEY idx_onu_ts (onu_id, ts),
  KEY idx_ts (ts)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
ALTER TABLE olt_snmp ADD COLUMN IF NOT EXISTS oid_tx   VARCHAR(128) NOT NULL DEFAULT '';
ALTER TABLE olt_snmp ADD COLUMN IF NOT EXISTS oid_temp VARCHAR(128) NOT NULL DEFAULT '';
ALTER TABLE olt_snmp ADD COLUMN IF NOT EXISTS temp_div INT UNSIGNED NOT NULL DEFAULT 1;
-- SNMPv3 (user-based security). The two keys are stored encrypted with PANEL_SETTINGS_KEY (db.encrypt_value).
ALTER TABLE olt_snmp ADD COLUMN IF NOT EXISTS v3_user     VARCHAR(32)  NOT NULL DEFAULT '';
ALTER TABLE olt_snmp ADD COLUMN IF NOT EXISTS v3_level    VARCHAR(12)  NOT NULL DEFAULT 'authPriv';
ALTER TABLE olt_snmp ADD COLUMN IF NOT EXISTS v3_auth     VARCHAR(8)   NOT NULL DEFAULT 'SHA';
ALTER TABLE olt_snmp ADD COLUMN IF NOT EXISTS v3_auth_key VARCHAR(255) NOT NULL DEFAULT '';
ALTER TABLE olt_snmp ADD COLUMN IF NOT EXISTS v3_priv     VARCHAR(8)   NOT NULL DEFAULT 'AES';
ALTER TABLE olt_snmp ADD COLUMN IF NOT EXISTS v3_priv_key VARCHAR(255) NOT NULL DEFAULT '';
-- OLT collector (oltcollect.py): system info, health, reachability. The community is stored encrypted too, so it
-- needs room for the Fernet text.
ALTER TABLE olt_snmp MODIFY COLUMN community VARCHAR(255) NOT NULL DEFAULT 'public';
ALTER TABLE olt_snmp ADD COLUMN IF NOT EXISTS oid_cpu      VARCHAR(128) NOT NULL DEFAULT '';
ALTER TABLE olt_snmp ADD COLUMN IF NOT EXISTS oid_mem      VARCHAR(128) NOT NULL DEFAULT '';
ALTER TABLE olt_snmp ADD COLUMN IF NOT EXISTS oid_olt_temp VARCHAR(128) NOT NULL DEFAULT '';
ALTER TABLE olt_snmp ADD COLUMN IF NOT EXISTS sys_name     VARCHAR(128) NOT NULL DEFAULT '';
ALTER TABLE olt_snmp ADD COLUMN IF NOT EXISTS sys_descr    VARCHAR(255) NOT NULL DEFAULT '';
ALTER TABLE olt_snmp ADD COLUMN IF NOT EXISTS sys_object   VARCHAR(64)  NOT NULL DEFAULT '';
ALTER TABLE olt_snmp ADD COLUMN IF NOT EXISTS sys_location VARCHAR(128) NOT NULL DEFAULT '';
ALTER TABLE olt_snmp ADD COLUMN IF NOT EXISTS uptime_s     BIGINT UNSIGNED NULL;
ALTER TABLE olt_snmp ADD COLUMN IF NOT EXISTS cpu_pct      DECIMAL(5,1) NULL;
ALTER TABLE olt_snmp ADD COLUMN IF NOT EXISTS mem_pct      DECIMAL(5,1) NULL;
ALTER TABLE olt_snmp ADD COLUMN IF NOT EXISTS olt_temp_c   DECIMAL(5,1) NULL;
ALTER TABLE olt_snmp ADD COLUMN IF NOT EXISTS health_at    DATETIME NULL;
ALTER TABLE olt_snmp ADD COLUMN IF NOT EXISTS checked_at   DATETIME NULL;
ALTER TABLE olt_snmp ADD COLUMN IF NOT EXISTS health_msg   VARCHAR(255) NOT NULL DEFAULT '';
ALTER TABLE olt_snmp ADD COLUMN IF NOT EXISTS fail_count   INT UNSIGNED NOT NULL DEFAULT 0;
ALTER TABLE olt_snmp ADD COLUMN IF NOT EXISTS fail_since   DATETIME NULL;
ALTER TABLE olt_snmp ADD COLUMN IF NOT EXISTS down_since   DATETIME NULL;
CREATE TABLE IF NOT EXISTS olt_pon_ports (
  id         INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  olt_id     INT UNSIGNED NOT NULL,
  pon_key    VARCHAR(32)  NOT NULL,
  if_index   BIGINT UNSIGNED NULL,
  name       VARCHAR(64)  NOT NULL DEFAULT '',
  status     VARCHAR(8)   NOT NULL DEFAULT 'unknown',
  onu_total  INT NULL,
  onu_online INT NULL,
  tx_dbm     DECIMAL(5,2) NULL,
  temp_c     DECIMAL(5,1) NULL,
  last_seen  DATETIME NULL,
  UNIQUE KEY uq_olt_pon (olt_id, pon_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
-- ONU monitoring: why it went down (los / dying_gasp / the vendor's other reasons), when it was last up / down
-- (the OLT's own times where its MIB has them, else when the poll noticed), where it sits, and its up/down history
ALTER TABLE onus ADD COLUMN IF NOT EXISTS down_cause   VARCHAR(32) NOT NULL DEFAULT '';
ALTER TABLE onus ADD COLUMN IF NOT EXISTS last_up_at   DATETIME NULL;
ALTER TABLE onus ADD COLUMN IF NOT EXISTS last_down_at DATETIME NULL;
ALTER TABLE onus ADD COLUMN IF NOT EXISTS slot_no      VARCHAR(16) NOT NULL DEFAULT '';
ALTER TABLE onus ADD COLUMN IF NOT EXISTS pon_no       VARCHAR(16) NOT NULL DEFAULT '';
ALTER TABLE onus ADD COLUMN IF NOT EXISTS onu_no       INT NULL;
ALTER TABLE onus ADD INDEX IF NOT EXISTS idx_olt_pon (olt_id, pon_port);
-- who linked the ONU to its customer (onulink.py): '' = not decided (a customer saved before this counts as by hand),
-- auto = found by the panel, manual = chosen by a person ('' as username then means "no customer") and never changed
ALTER TABLE onus ADD COLUMN IF NOT EXISTS link_src VARCHAR(8)  NOT NULL DEFAULT '';
ALTER TABLE onus ADD COLUMN IF NOT EXISTS link_how VARCHAR(16) NOT NULL DEFAULT '';
ALTER TABLE onus ADD COLUMN IF NOT EXISTS link_at  DATETIME NULL;
ALTER TABLE onus ADD INDEX IF NOT EXISTS idx_onu_user (username);
ALTER TABLE olt_snmp ADD COLUMN IF NOT EXISTS macs_at DATETIME NULL;
CREATE TABLE IF NOT EXISTS onu_events (
  id      INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  onu_id  INT UNSIGNED NOT NULL,
  olt_id  INT UNSIGNED NULL,
  ts      DATETIME NOT NULL,
  kind    VARCHAR(4) NOT NULL,
  cause   VARCHAR(32) NOT NULL DEFAULT '',
  KEY idx_onu_ts (onu_id, ts),
  KEY idx_ts (ts)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
-- PON traffic (pontraffic.py): last counter reading per port (c_*), current rates / utilization, busy-port alarm
ALTER TABLE olt_pon_ports ADD COLUMN IF NOT EXISTS c_in         DECIMAL(20,0) NULL;
ALTER TABLE olt_pon_ports ADD COLUMN IF NOT EXISTS c_out        DECIMAL(20,0) NULL;
ALTER TABLE olt_pon_ports ADD COLUMN IF NOT EXISTS c_ts         DOUBLE NULL;
ALTER TABLE olt_pon_ports ADD COLUMN IF NOT EXISTS c_up         BIGINT UNSIGNED NULL;
ALTER TABLE olt_pon_ports ADD COLUMN IF NOT EXISTS c_disc       BIGINT UNSIGNED NULL;
ALTER TABLE olt_pon_ports ADD COLUMN IF NOT EXISTS c_bits       TINYINT UNSIGNED NULL;
ALTER TABLE olt_pon_ports ADD COLUMN IF NOT EXISTS speed_bps    BIGINT UNSIGNED NULL;
ALTER TABLE olt_pon_ports ADD COLUMN IF NOT EXISTS cap_down     BIGINT UNSIGNED NULL;
ALTER TABLE olt_pon_ports ADD COLUMN IF NOT EXISTS cap_up       BIGINT UNSIGNED NULL;
ALTER TABLE olt_pon_ports ADD COLUMN IF NOT EXISTS in_bps       BIGINT UNSIGNED NULL;
ALTER TABLE olt_pon_ports ADD COLUMN IF NOT EXISTS out_bps      BIGINT UNSIGNED NULL;
ALTER TABLE olt_pon_ports ADD COLUMN IF NOT EXISTS util_in      DECIMAL(5,1) NULL;
ALTER TABLE olt_pon_ports ADD COLUMN IF NOT EXISTS util_out     DECIMAL(5,1) NULL;
ALTER TABLE olt_pon_ports ADD COLUMN IF NOT EXISTS traffic_at   DATETIME NULL;
ALTER TABLE olt_pon_ports ADD COLUMN IF NOT EXISTS traffic_msg  VARCHAR(64) NOT NULL DEFAULT '';
ALTER TABLE olt_pon_ports ADD COLUMN IF NOT EXISTS busy_since   DATETIME NULL;
ALTER TABLE olt_pon_ports ADD COLUMN IF NOT EXISTS busy_alerted TINYINT(1) NOT NULL DEFAULT 0;
-- samples every 30 s kept 3 days; 5-minute averages / peaks 35 days; hourly 400 days
CREATE TABLE IF NOT EXISTS pon_traffic (
  pon_id  INT UNSIGNED NOT NULL,
  ts      DATETIME NOT NULL,
  in_bps  BIGINT UNSIGNED NOT NULL,
  out_bps BIGINT UNSIGNED NOT NULL,
  PRIMARY KEY (pon_id, ts),
  KEY idx_ts (ts)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
CREATE TABLE IF NOT EXISTS pon_traffic_5m (
  pon_id  INT UNSIGNED NOT NULL,
  ts      DATETIME NOT NULL,
  in_avg  BIGINT UNSIGNED NOT NULL,
  out_avg BIGINT UNSIGNED NOT NULL,
  in_max  BIGINT UNSIGNED NOT NULL,
  out_max BIGINT UNSIGNED NOT NULL,
  PRIMARY KEY (pon_id, ts),
  KEY idx_ts (ts)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
CREATE TABLE IF NOT EXISTS pon_traffic_1h (
  pon_id  INT UNSIGNED NOT NULL,
  ts      DATETIME NOT NULL,
  in_avg  BIGINT UNSIGNED NOT NULL,
  out_avg BIGINT UNSIGNED NOT NULL,
  in_max  BIGINT UNSIGNED NOT NULL,
  out_max BIGINT UNSIGNED NOT NULL,
  PRIMARY KEY (pon_id, ts),
  KEY idx_ts (ts)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
-- OLT alarms (oltalarms.py): open_key is the alarm key while the alarm is open and NULL once it cleared, so the
-- UNIQUE index allows one open alarm per key and any number in the history
CREATE TABLE IF NOT EXISTS olt_alarms (
  id          INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  open_key    VARCHAR(120) NULL,
  akey        VARCHAR(120) NOT NULL,
  rule        VARCHAR(16)  NOT NULL,
  severity    VARCHAR(8)   NOT NULL,
  olt_id      INT UNSIGNED NULL,
  pon_id      INT UNSIGNED NULL,
  onu_id      INT UNSIGNED NULL,
  pon         VARCHAR(64)  NOT NULL DEFAULT '',
  message     VARCHAR(255) NOT NULL DEFAULT '',
  value       VARCHAR(32)  NOT NULL DEFAULT '',
  raised_at   DATETIME NOT NULL,
  last_seen   DATETIME NOT NULL,
  cleared_at  DATETIME NULL,
  ack_by      VARCHAR(64)  NOT NULL DEFAULT '',
  ack_at      DATETIME NULL,
  ack_note    VARCHAR(255) NOT NULL DEFAULT '',
  notified_at DATETIME NULL,
  UNIQUE KEY uq_open (open_key),
  KEY idx_akey (akey, notified_at),
  KEY idx_raised (raised_at),
  KEY idx_cleared (cleared_at),
  KEY idx_olt (olt_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
CREATE TABLE IF NOT EXISTS olt_events (
  id      INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  olt_id  INT UNSIGNED NOT NULL,
  ts      DATETIME NOT NULL,
  kind    VARCHAR(8) NOT NULL,
  msg     VARCHAR(255) NOT NULL DEFAULT '',
  KEY idx_olt_ts (olt_id, ts)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS notices (
  id         INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  title      VARCHAR(160) NOT NULL DEFAULT '',
  body       TEXT NOT NULL,
  kind       VARCHAR(8) NOT NULL DEFAULT 'info',
  active     TINYINT(1) NOT NULL DEFAULT 1,
  starts     DATE NULL,
  ends       DATE NULL,
  created_by VARCHAR(64) NOT NULL DEFAULT '',
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Partner / staff wallet balance and who created each user
ALTER TABLE panel_admins ADD COLUMN IF NOT EXISTS balance    DECIMAL(12,2) NOT NULL DEFAULT 0;
ALTER TABLE panel_admins ADD COLUMN IF NOT EXISTS created_by VARCHAR(64) NOT NULL DEFAULT '';
CREATE TABLE IF NOT EXISTS user_ledger (
  id            INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  user_id       INT UNSIGNED NOT NULL,
  amount        DECIMAL(12,2) NOT NULL,
  balance_after DECIMAL(12,2) NOT NULL DEFAULT 0,
  method        VARCHAR(32) NOT NULL DEFAULT '',
  note          VARCHAR(255) NOT NULL DEFAULT '',
  created_by    VARCHAR(64) NOT NULL DEFAULT '',
  created_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_user (user_id, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
ALTER TABLE user_ledger ADD COLUMN IF NOT EXISTS method VARCHAR(32) NOT NULL DEFAULT '';

-- Extra user details
ALTER TABLE panel_admins ADD COLUMN IF NOT EXISTS sms_on    TINYINT(1)   NOT NULL DEFAULT 1;
ALTER TABLE panel_admins ADD COLUMN IF NOT EXISTS email_on  TINYINT(1)   NOT NULL DEFAULT 1;
ALTER TABLE panel_admins ADD COLUMN IF NOT EXISTS identity  VARCHAR(64)  NOT NULL DEFAULT '';
ALTER TABLE panel_admins ADD COLUMN IF NOT EXISTS country   VARCHAR(64)  NOT NULL DEFAULT '';
ALTER TABLE panel_admins ADD COLUMN IF NOT EXISTS province  VARCHAR(64)  NOT NULL DEFAULT '';
ALTER TABLE panel_admins ADD COLUMN IF NOT EXISTS city      VARCHAR(64)  NOT NULL DEFAULT '';
ALTER TABLE panel_admins ADD COLUMN IF NOT EXISTS address   VARCHAR(255) NOT NULL DEFAULT '';
ALTER TABLE panel_admins ADD COLUMN IF NOT EXISTS photo     VARCHAR(8)   NOT NULL DEFAULT '';
ALTER TABLE panel_admins ADD COLUMN IF NOT EXISTS inv_name    VARCHAR(100) NOT NULL DEFAULT '';
ALTER TABLE panel_admins ADD COLUMN IF NOT EXISTS inv_address VARCHAR(255) NOT NULL DEFAULT '';
ALTER TABLE panel_admins ADD COLUMN IF NOT EXISTS inv_phone   VARCHAR(40)  NOT NULL DEFAULT '';
ALTER TABLE panel_admins ADD COLUMN IF NOT EXISTS inv_footer  VARCHAR(255) NOT NULL DEFAULT '';

-- Per-user package pricing (what the partner pays, and the profit added on top)
ALTER TABLE panel_admins ADD COLUMN IF NOT EXISTS max_children INT NULL;
ALTER TABLE user_plans ADD COLUMN IF NOT EXISTS price             DECIMAL(10,2) NULL;
ALTER TABLE user_plans ADD COLUMN IF NOT EXISTS sub_profit        DECIMAL(10,2) NOT NULL DEFAULT 0;
ALTER TABLE user_plans ADD COLUMN IF NOT EXISTS subreseller_profit DECIMAL(10,2) NOT NULL DEFAULT 0;

-- Profit report: who paid the package price for a payment, and how much (NULL = not a seller sale)
ALTER TABLE payments ADD COLUMN IF NOT EXISTS payer_id INT UNSIGNED NULL;
-- dashboards, profiles and the profit report filter by who received / paid (audit N-12); additive, drop the keys to roll back
ALTER TABLE payments ADD KEY IF NOT EXISTS idx_received (received_by, paid_at);
ALTER TABLE payments ADD KEY IF NOT EXISTS idx_payer (payer_id, paid_at);
-- links by id (plan step 3, audit C5/E22): which charge and which collection receipt a payment belongs to. NULL for payments made
-- before this column existed (they keep the note-text search); additive, drop the columns and keys to roll back
ALTER TABLE payments ADD COLUMN IF NOT EXISTS charge_id INT UNSIGNED NULL;
ALTER TABLE payments ADD COLUMN IF NOT EXISTS collection_id INT UNSIGNED NULL;
ALTER TABLE payments ADD KEY IF NOT EXISTS idx_charge (charge_id);
ALTER TABLE payments ADD KEY IF NOT EXISTS idx_collection (collection_id);

-- S4: one row per submitted money form (per customer in a mass action). A form carries a signed key; the key row is written in the
-- SAME transaction as the money, so a saved key always means the money was saved. A second submit finds the row and books nothing.
-- Rows older than 30 days are deleted by maintenance (a form is valid for 12 hours). Additive; old code ignores the table.
CREATE TABLE IF NOT EXISTS op_requests (
  op_key       CHAR(32)      NOT NULL,
  item         INT UNSIGNED  NOT NULL DEFAULT 0,
  action       VARCHAR(32)   NOT NULL,
  actor_id     INT UNSIGNED  NOT NULL,
  target_id    INT UNSIGNED  NOT NULL DEFAULT 0,
  amount       DECIMAL(12,2) NULL,
  payload_ver  SMALLINT UNSIGNED NOT NULL DEFAULT 1,
  payload_hash CHAR(64)      NOT NULL,
  nonce        CHAR(16)      NOT NULL,
  state        VARCHAR(12)   NOT NULL DEFAULT 'done',
  result_kind  VARCHAR(16)   NOT NULL DEFAULT '',
  result_id    INT UNSIGNED  NULL,
  created_at   DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP,
  completed_at DATETIME      NULL,
  PRIMARY KEY (op_key, item),
  KEY idx_created (created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
ALTER TABLE payments ADD COLUMN IF NOT EXISTS cost DECIMAL(10,2) NULL;

-- Online balance top-ups (bKash)
CREATE TABLE IF NOT EXISTS topups (
  id          INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  user_id     INT UNSIGNED NOT NULL,
  amount      DECIMAL(12,2) NOT NULL,
  fee         DECIMAL(12,2) NOT NULL DEFAULT 0,
  method      VARCHAR(16)  NOT NULL DEFAULT 'bkash',
  note        VARCHAR(255) NOT NULL DEFAULT '',
  token       VARCHAR(40)  NOT NULL,
  payment_id  VARCHAR(64)  NOT NULL DEFAULT '',
  trx_id      VARCHAR(64)  NULL,
  status      ENUM('pending','completed','failed','cancelled','pending_reconciliation','voided') NOT NULL DEFAULT 'pending',
  message     VARCHAR(255) NOT NULL DEFAULT '',
  created_at  DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at  DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  KEY idx_user (user_id, id),
  UNIQUE KEY uq_trx (trx_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;


-- Customer portal: bKash payments started by customers themselves
CREATE TABLE IF NOT EXISTS portal_payments (
  id            INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  subscriber_id INT UNSIGNED NOT NULL,
  amount        DECIMAL(12,2) NOT NULL,
  fee           DECIMAL(12,2) NOT NULL DEFAULT 0,
  days          INT UNSIGNED NOT NULL DEFAULT 30,
  token         VARCHAR(40)  NOT NULL,
  payment_id    VARCHAR(64)  NOT NULL DEFAULT '',
  trx_id        VARCHAR(64)  NULL,
  status        ENUM('pending','completed','failed','cancelled','pending_reconciliation','voided') NOT NULL DEFAULT 'pending',
  message       VARCHAR(255) NOT NULL DEFAULT '',
  created_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_sub (subscriber_id, id),
  UNIQUE KEY uq_trx (trx_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Bandwidth throughput (v3 dashboard). maintenance.py fills these every 5 minutes from radacct counters.
-- traffic_last keeps the previous counter of each open session, so the next run can work out its rate.
CREATE TABLE IF NOT EXISTS traffic_snapshots (
  ts        DATETIME NOT NULL PRIMARY KEY,
  down_bps  BIGINT UNSIGNED NOT NULL DEFAULT 0,
  up_bps    BIGINT UNSIGNED NOT NULL DEFAULT 0,
  sessions  INT UNSIGNED NOT NULL DEFAULT 0
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS traffic_last (
  radacctid BIGINT UNSIGNED NOT NULL PRIMARY KEY,
  username  VARCHAR(64) NOT NULL DEFAULT '',
  in_oct    BIGINT UNSIGNED NOT NULL DEFAULT 0,
  out_oct   BIGINT UNSIGNED NOT NULL DEFAULT 0,
  upd       DATETIME NULL,
  down_bps  BIGINT UNSIGNED NOT NULL DEFAULT 0,
  up_bps    BIGINT UNSIGNED NOT NULL DEFAULT 0,
  KEY idx_user (username)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- NOC (Logs & System Health page). Filled by the isp-panel-noc service every 30 seconds.
-- Why a login was refused, the router it came from and the device MAC (FreeRADIUS post-auth query, see install.sh).
ALTER TABLE radpostauth ADD COLUMN IF NOT EXISTS reason VARCHAR(255) NOT NULL DEFAULT '';
ALTER TABLE radpostauth ADD COLUMN IF NOT EXISTS nas_ip VARCHAR(45)  NOT NULL DEFAULT '';
ALTER TABLE radpostauth ADD COLUMN IF NOT EXISTS mac    VARCHAR(64)  NOT NULL DEFAULT '';
-- SNMP read-only community per router (empty = use Settings default; both empty = ping only)
ALTER TABLE nas ADD COLUMN IF NOT EXISTS snmp_community VARCHAR(64) NOT NULL DEFAULT '';
ALTER TABLE nas ADD COLUMN IF NOT EXISTS snmp_port      SMALLINT UNSIGNED NOT NULL DEFAULT 161;

CREATE TABLE IF NOT EXISTS nas_health (
  nas_id        INT UNSIGNED NOT NULL PRIMARY KEY,
  checked_at    DATETIME NULL,
  reachable     TINYINT(1) NOT NULL DEFAULT 0,
  rtt_ms        DECIMAL(8,1) NULL,
  snmp_ok       TINYINT(1) NOT NULL DEFAULT 0,
  cpu_pct       DECIMAL(5,1) NULL,
  ram_pct       DECIMAL(5,1) NULL,
  uptime_s      BIGINT UNSIGNED NULL,
  board         VARCHAR(160) NOT NULL DEFAULT '',
  pppoe         INT UNSIGNED NOT NULL DEFAULT 0,
  error         VARCHAR(255) NOT NULL DEFAULT '',
  fails         INT UNSIGNED NOT NULL DEFAULT 0,
  hot           INT UNSIGNED NOT NULL DEFAULT 0,
  down_alerted  TINYINT(1) NOT NULL DEFAULT 0,
  cpu_alerted   TINYINT(1) NOT NULL DEFAULT 0
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
-- When the router last started (now - SNMP uptime), kept while it does not answer: a later start means it rebooted,
-- and the sessions it had before are closed at once (otherwise Simultaneous-Use refuses those customers until stale).
ALTER TABLE nas_health ADD COLUMN IF NOT EXISTS boot_at DATETIME NULL;
ALTER TABLE nas_health ADD COLUMN IF NOT EXISTS reboot_closed INT UNSIGNED NOT NULL DEFAULT 0;
ALTER TABLE nas_health ADD COLUMN IF NOT EXISTS rebooted_at DATETIME NULL;

-- Disconnect requests the panel asks for (for example after renewing an expired customer, so the
-- customer reconnects with the full package). The isp-panel-noc service sends them within 30 seconds.
CREATE TABLE IF NOT EXISTS coa_queue (
  id         INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  username   VARCHAR(64) NOT NULL,
  reason     VARCHAR(32) NOT NULL DEFAULT '',
  created_by VARCHAR(64) NOT NULL DEFAULT '',
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_user (username)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- N-15: sessions whose disconnect failed lately (the back-off of isp-panel-noc, kept so a restart does not forget it)
CREATE TABLE IF NOT EXISTS coa_failed (
  radacctid BIGINT NOT NULL PRIMARY KEY,
  failed_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Data quotas: a session's byte counter on the first maintenance run of each day it is open (started before that day).
-- What a long PPPoE session used inside a daily / weekly / package quota period = its counter now minus the mark at
-- the period's start. Kept only as long as the longest quota period needs.
CREATE TABLE IF NOT EXISTS quota_marks (
  radacctid BIGINT UNSIGNED NOT NULL,
  mark_date DATE NOT NULL,
  octets    BIGINT NOT NULL DEFAULT 0,
  PRIMARY KEY (radacctid, mark_date),
  KEY idx_date (mark_date)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
ALTER TABLE quota_marks ADD COLUMN IF NOT EXISTS in_oct  BIGINT NULL;
ALTER TABLE quota_marks ADD COLUMN IF NOT EXISTS out_oct BIGINT NULL;

-- Per-day usage of each customer (maintenance.record_usage): in = upload (Acct-Input), out = download (Acct-Output).
-- Feeds the daily and monthly usage charts in the customer portal; kept 400 days.
CREATE TABLE IF NOT EXISTS usage_daily (
  username VARCHAR(64) NOT NULL,
  day      DATE NOT NULL,
  in_oct   BIGINT UNSIGNED NOT NULL DEFAULT 0,
  out_oct  BIGINT UNSIGNED NOT NULL DEFAULT 0,
  PRIMARY KEY (username, day),
  KEY idx_day (day)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Every maintenance run (admin dashboard card): when it ran and which steps failed. Kept 14 days.
CREATE TABLE IF NOT EXISTS maintenance_runs (
  id          INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  started_at  DATETIME NOT NULL,
  finished_at DATETIME NULL,
  failed      TEXT NULL,
  fatal       VARCHAR(500) NOT NULL DEFAULT '',
  KEY idx_started (started_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Bulk actions on customers (Logs > Bulk jobs): who ran what on how many, what worked and what did not.
CREATE TABLE IF NOT EXISTS bulk_jobs (
  id         INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  admin      VARCHAR(64) NOT NULL DEFAULT '',
  action     VARCHAR(32) NOT NULL DEFAULT '',
  total      INT UNSIGNED NOT NULL DEFAULT 0,
  ok         INT UNSIGNED NOT NULL DEFAULT 0,
  failed     INT UNSIGNED NOT NULL DEFAULT 0,
  kicked     INT UNSIGNED NOT NULL DEFAULT 0,
  kick_failed TEXT NULL,
  note       VARCHAR(500) NOT NULL DEFAULT '',
  KEY idx_admin (admin, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- bKash: every request and answer to the payment gateway (secrets and tokens removed), for audits and disputes.
CREATE TABLE IF NOT EXISTS gateway_logs (
  id           BIGINT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  created_at   DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  gateway      VARCHAR(16)  NOT NULL DEFAULT 'bkash',
  flow         VARCHAR(16)  NOT NULL DEFAULT '',
  ref_id       INT UNSIGNED NOT NULL DEFAULT 0,
  payment_id   VARCHAR(64)  NOT NULL DEFAULT '',
  step         VARCHAR(32)  NOT NULL DEFAULT '',
  http_status  SMALLINT UNSIGNED NULL,
  ms           INT UNSIGNED NOT NULL DEFAULT 0,
  ok           TINYINT(1)   NOT NULL DEFAULT 0,
  request      TEXT NULL,
  response     TEXT NULL,
  error        VARCHAR(255) NOT NULL DEFAULT '',
  KEY idx_created (created_at),
  KEY idx_payment (payment_id),
  KEY idx_ref (flow, ref_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- bKash: when a pending payment was last confirmed with bKash, and the payment (receipt) a portal renewal made
ALTER TABLE portal_payments ADD COLUMN IF NOT EXISTS checked_at DATETIME NULL;
ALTER TABLE portal_payments ADD COLUMN IF NOT EXISTS payment_ref INT UNSIGNED NULL;
ALTER TABLE topups ADD COLUMN IF NOT EXISTS checked_at DATETIME NULL;
ALTER TABLE portal_payments ADD KEY IF NOT EXISTS idx_pending (status, created_at);
ALTER TABLE topups ADD KEY IF NOT EXISTS idx_pending (status, created_at);

-- Expiry time per subscriber ("HH:MM", NULL = the package's fixed time, else the end of the day). Activation sets it to
-- the time of activation, so a 30-day package bought at 15:30 ends at 15:30.
ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS expiry_time VARCHAR(5) NULL;

-- Ledger Reports read these by date
ALTER TABLE user_ledger ADD KEY IF NOT EXISTS idx_created (created_at);
ALTER TABLE sub_ledger ADD KEY IF NOT EXISTS idx_created (created_at);

-- bKash Payments report reads these by date
ALTER TABLE topups ADD KEY IF NOT EXISTS idx_created (created_at);
ALTER TABLE portal_payments ADD KEY IF NOT EXISTS idx_created (created_at);

-- bulk app notifications (Notifications > Send): one batch id per send, for the history and "take back"
ALTER TABLE sub_notifications ADD COLUMN IF NOT EXISTS batch VARCHAR(12) NULL;
ALTER TABLE sub_notifications ADD KEY IF NOT EXISTS idx_batch (batch);

-- New PPPoE requests (Network > CoA Request Log): FreeRADIUS writes the attempted password (PAP only); keep it only
-- when the login was refused for a username that is not a customer. Accepted logins and existing customers' wrong
-- passwords are never stored (every customer has radcheck rows; radcheck and radpostauth share FreeRADIUS's
-- collation, the panel tables may not yet on a fresh install). maintenance.py wipes the kept ones after 3 days.
-- A session the maintenance job closed as 'Stale-Session' (no router update for a while, e.g. while FreeRADIUS or
-- the link was down) that is still connected: its next Interim-Update only moves acctupdatetime forward, so the row
-- stayed closed and the customer looked offline. Reopen it then. A real Stop sets acctstoptime and is not touched.
-- (acctterminatecause is set first: both conditions read the original acctstoptime.)
DROP TRIGGER IF EXISTS radacct_stale_back;
CREATE TRIGGER radacct_stale_back BEFORE UPDATE ON radacct FOR EACH ROW SET NEW.acctterminatecause = IF(OLD.acctterminatecause = 'Stale-Session' AND NEW.acctstoptime <=> OLD.acctstoptime AND NEW.acctupdatetime > OLD.acctupdatetime, '', NEW.acctterminatecause), NEW.acctstoptime = IF(OLD.acctterminatecause = 'Stale-Session' AND NEW.acctstoptime <=> OLD.acctstoptime AND NEW.acctupdatetime > OLD.acctupdatetime, NULL, NEW.acctstoptime);

DROP TRIGGER IF EXISTS radpostauth_pass;
CREATE TRIGGER radpostauth_pass BEFORE INSERT ON radpostauth FOR EACH ROW SET NEW.pass = IF(NEW.reply = 'Access-Reject' AND NEW.username <> '' AND NOT EXISTS (SELECT 1 FROM radcheck WHERE username = NEW.username), LEFT(NEW.pass, 64), '');
UPDATE radpostauth p SET p.pass = '' WHERE p.pass <> '' AND (p.reply <> 'Access-Reject' OR EXISTS (SELECT 1 FROM radcheck rc WHERE rc.username = p.username));

-- the reseller a router belongs to (NAS > Edit > Reseller): they and their downline see its New PPPoE requests
ALTER TABLE nas ADD COLUMN IF NOT EXISTS seller VARCHAR(64) NOT NULL DEFAULT '';

-- bKash SMS auto-renew (Settings > bKash SMS): the "You have received ..." SMS an Android phone forwards to /sms-in;
-- each TrxID is used once
CREATE TABLE IF NOT EXISTS sms_payments (
  id            INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  trx_id        VARCHAR(32)  NOT NULL,
  amount        DECIMAL(10,2) NOT NULL,
  payer         VARCHAR(32)  NOT NULL DEFAULT '',
  ref           VARCHAR(64)  NOT NULL DEFAULT '',
  sms_text      VARCHAR(500) NOT NULL DEFAULT '',
  paid_at       DATETIME NULL,
  subscriber_id INT UNSIGNED NULL,
  username      VARCHAR(64)  NOT NULL DEFAULT '',
  status        VARCHAR(16)  NOT NULL DEFAULT 'unmatched',
  message       VARCHAR(255) NOT NULL DEFAULT '',
  payment_id    INT UNSIGNED NULL,
  done_by       VARCHAR(64)  NOT NULL DEFAULT '',
  created_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uq_trx (trx_id),
  KEY idx_status (status, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
-- where the SMS came from: the phone's forwarder app, or the USB GSM modem on the server (isp-panel-gsm)
ALTER TABLE sms_payments ADD COLUMN IF NOT EXISTS source VARCHAR(8) NOT NULL DEFAULT 'phone';

-- every SMS the USB GSM modem receives (bKash OTPs too), for the admin in Settings > bKash SMS; kept 7 days
CREATE TABLE IF NOT EXISTS gsm_inbox (
  id          INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  sender      VARCHAR(64)  NOT NULL DEFAULT '',
  text        TEXT NOT NULL,
  sms_time    DATETIME NULL,
  result      VARCHAR(64)  NOT NULL DEFAULT '',
  received_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_received (received_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Accounting > Cashflow: the company's own income and expenses in one book. The expenses table holds both (kind says
-- which; rows from before Cashflow are expenses). profile = the panel user an entry is about (optional).
ALTER TABLE expenses ADD COLUMN IF NOT EXISTS kind ENUM('income','expense') NOT NULL DEFAULT 'expense';
ALTER TABLE expenses ADD COLUMN IF NOT EXISTS profile VARCHAR(64) NOT NULL DEFAULT '';
CREATE TABLE IF NOT EXISTS cashflow_categories (
  id         INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  kind       ENUM('income','expense') NOT NULL DEFAULT 'expense',
  name       VARCHAR(64)  NOT NULL,
  note       VARCHAR(255) NOT NULL DEFAULT '',
  created_by VARCHAR(64)  NOT NULL DEFAULT '',
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uq_kind_name (kind, name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
-- the starting list, once (a category deleted later does not come back on the next update)
INSERT INTO cashflow_categories (kind, name)
  SELECT d.kind, d.name FROM (
    SELECT 'income' AS kind, 'User Payment' AS name UNION ALL SELECT 'income', 'Installation fee'
    UNION ALL SELECT 'income', 'Device sale' UNION ALL SELECT 'income', 'Other income'
    UNION ALL SELECT 'expense', 'Bandwidth / upstream' UNION ALL SELECT 'expense', 'Salary'
    UNION ALL SELECT 'expense', 'Electricity' UNION ALL SELECT 'expense', 'Rent' UNION ALL SELECT 'expense', 'Equipment'
    UNION ALL SELECT 'expense', 'Maintenance' UNION ALL SELECT 'expense', 'Transport' UNION ALL SELECT 'expense', 'Marketing'
    UNION ALL SELECT 'expense', 'Tax / license' UNION ALL SELECT 'expense', 'Other') d
  WHERE NOT EXISTS (SELECT 1 FROM cashflow_categories);
-- categories already used by entries are on the list
INSERT IGNORE INTO cashflow_categories (kind, name) SELECT DISTINCT kind, category FROM expenses WHERE category <> '';

-- Cashflow > fix a wrong recharge: a Correction line (method 'correction') points at the recharge it corrects
ALTER TABLE user_ledger ADD COLUMN IF NOT EXISTS ref_id INT UNSIGNED NULL;
ALTER TABLE user_ledger ADD INDEX IF NOT EXISTS idx_ref (ref_id);

-- Call log: what was said to a customer, and when to call again (subscriber page > Call Log, Subscribers > Follow-ups)
CREATE TABLE IF NOT EXISTS sub_calls (
  id            INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  subscriber_id INT UNSIGNED NOT NULL,
  outcome       VARCHAR(16)  NOT NULL DEFAULT 'called',
  note          VARCHAR(500) NOT NULL DEFAULT '',
  follow_up     DATE NULL,
  done          TINYINT(1)   NOT NULL DEFAULT 0,
  created_by    VARCHAR(64)  NOT NULL DEFAULT '',
  created_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_sub (subscriber_id, id),
  KEY idx_follow (done, follow_up)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Customer map: where the connection is (set on the subscriber page, shown on Subscribers > Map)
ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS lat DECIMAL(9,6) NULL;
ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS lng DECIMAL(9,6) NULL;

-- Technician jobs: a photo of the finished work on the ticket reply that closed it
ALTER TABLE ticket_replies ADD COLUMN IF NOT EXISTS photo VARCHAR(64) NOT NULL DEFAULT '';

-- Tickets v2: time limit (SLA) and alerts, who owns it (office / reseller), the technician's visit (arrived,
-- materials, the customer's code), the customer's rating, ready replies, area technicians and area outages
ALTER TABLE tickets ADD COLUMN IF NOT EXISTS due_at DATETIME NULL;
ALTER TABLE tickets ADD COLUMN IF NOT EXISTS first_reply_at DATETIME NULL;
ALTER TABLE tickets ADD COLUMN IF NOT EXISTS alerted TINYINT UNSIGNED NOT NULL DEFAULT 0;
ALTER TABLE tickets ADD COLUMN IF NOT EXISTS source VARCHAR(16) NOT NULL DEFAULT 'office';
ALTER TABLE tickets ADD COLUMN IF NOT EXISTS kind VARCHAR(16) NOT NULL DEFAULT 'customer';
ALTER TABLE tickets ADD COLUMN IF NOT EXISTS seller VARCHAR(64) NOT NULL DEFAULT '';
ALTER TABLE tickets ADD COLUMN IF NOT EXISTS to_office TINYINT NOT NULL DEFAULT 1;
ALTER TABLE tickets ADD COLUMN IF NOT EXISTS arrived_at DATETIME NULL;
ALTER TABLE tickets ADD COLUMN IF NOT EXISTS arrived_lat DECIMAL(9,6) NULL;
ALTER TABLE tickets ADD COLUMN IF NOT EXISTS arrived_lng DECIMAL(9,6) NULL;
ALTER TABLE tickets ADD COLUMN IF NOT EXISTS otp_hash VARCHAR(96) NOT NULL DEFAULT '';
ALTER TABLE tickets ADD COLUMN IF NOT EXISTS otp_sent_at DATETIME NULL;
ALTER TABLE tickets ADD COLUMN IF NOT EXISTS otp_tries TINYINT UNSIGNED NOT NULL DEFAULT 0;
ALTER TABLE tickets ADD COLUMN IF NOT EXISTS otp_ok TINYINT NOT NULL DEFAULT 0;
ALTER TABLE tickets ADD COLUMN IF NOT EXISTS rating TINYINT NULL;
ALTER TABLE tickets ADD COLUMN IF NOT EXISTS rating_note VARCHAR(500) NOT NULL DEFAULT '';
ALTER TABLE tickets ADD COLUMN IF NOT EXISTS rated_at DATETIME NULL;
ALTER TABLE tickets ADD INDEX IF NOT EXISTS idx_due (status, due_at);
ALTER TABLE tickets ADD INDEX IF NOT EXISTS idx_seller (seller, status);

CREATE TABLE IF NOT EXISTS ticket_canned (
  id         INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  title      VARCHAR(80)  NOT NULL,
  body       TEXT         NOT NULL,
  created_by VARCHAR(64)  NOT NULL DEFAULT '',
  created_at DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS ticket_area_techs (
  area     VARCHAR(64)  NOT NULL,
  admin_id INT UNSIGNED NOT NULL,
  PRIMARY KEY (area, admin_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS ticket_materials (
  id         INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  ticket_id  INT UNSIGNED NOT NULL,
  item_id    INT UNSIGNED NOT NULL,
  qty        INT NOT NULL,
  by_user    VARCHAR(64) NOT NULL DEFAULT '',
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_ticket (ticket_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS outages (
  id         INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  area       VARCHAR(64)  NOT NULL DEFAULT '',
  message    VARCHAR(500) NOT NULL,
  ends_at    DATETIME NULL,
  active     TINYINT NOT NULL DEFAULT 1,
  sms_sent   INT NOT NULL DEFAULT 0,
  created_by VARCHAR(64) NOT NULL DEFAULT '',
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  closed_at  DATETIME NULL,
  KEY idx_active (active, area)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
-- which reseller each existing ticket belongs to (idempotent: only rows still empty)
UPDATE tickets t JOIN subscribers s ON s.id = t.subscriber_id JOIN panel_admins a ON a.username = s.created_by
   AND a.role IN ('reseller', 'subreseller', 'retailer') SET t.seller = s.created_by WHERE t.seller = '';
UPDATE tickets t JOIN panel_admins a ON a.username = t.created_by AND a.role IN ('reseller', 'subreseller', 'retailer')
   SET t.seller = t.created_by WHERE t.seller = '' AND t.subscriber_id IS NULL;

-- Staff app notifications (Web Push): a technician's phone rings when a job is given to them
CREATE TABLE IF NOT EXISTS staff_push_subs (
  id            INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  admin_id      INT UNSIGNED NOT NULL,
  endpoint_hash CHAR(40)      NOT NULL,
  endpoint      VARCHAR(1000) NOT NULL,
  p256dh        VARCHAR(255)  NOT NULL,
  auth          VARCHAR(64)   NOT NULL,
  user_agent    VARCHAR(255)  NOT NULL DEFAULT '',
  created_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  last_ok       DATETIME NULL,
  fails         INT UNSIGNED NOT NULL DEFAULT 0,
  UNIQUE KEY uq_endpoint (endpoint_hash),
  KEY idx_admin (admin_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS staff_notifications (
  id         INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  admin_id   INT UNSIGNED NOT NULL,
  title      VARCHAR(120) NOT NULL,
  body       VARCHAR(600) NOT NULL DEFAULT '',
  link       VARCHAR(255) NOT NULL DEFAULT '',
  dedupe     VARCHAR(120) NULL,
  urgent     TINYINT NOT NULL DEFAULT 0,
  pushed_at  DATETIME NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uq_dedupe (dedupe),
  KEY idx_push (pushed_at, created_at),
  KEY idx_admin (admin_id, id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Closed tickets are removed on the 1st of each month (Tickets > Settings); before that their numbers are added here,
-- one row per month (the month the ticket was closed) and per total / person / area / category
CREATE TABLE IF NOT EXISTS ticket_month_stats (
  month      CHAR(7)      NOT NULL,
  kind       VARCHAR(8)   NOT NULL,
  ref        VARCHAR(64)  NOT NULL DEFAULT '',
  name       VARCHAR(128) NOT NULL DEFAULT '',
  n          INT NOT NULL DEFAULT 0,
  fix_sum    BIGINT NOT NULL DEFAULT 0,
  fix_n      INT NOT NULL DEFAULT 0,
  reply_sum  BIGINT NOT NULL DEFAULT 0,
  reply_n    INT NOT NULL DEFAULT 0,
  met        INT NOT NULL DEFAULT 0,
  timed      INT NOT NULL DEFAULT 0,
  rating_sum INT NOT NULL DEFAULT 0,
  rating_n   INT NOT NULL DEFAULT 0,
  portal     INT NOT NULL DEFAULT 0,
  visits     INT NOT NULL DEFAULT 0,
  PRIMARY KEY (month, kind, ref)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Revert Last Invoice: what a renewal changed, so it can be put back
ALTER TABLE payments ADD COLUMN IF NOT EXISTS prev_expiry DATE NULL;
ALTER TABLE payments ADD COLUMN IF NOT EXISTS prev_expiry_time VARCHAR(5) NULL;
ALTER TABLE payments ADD COLUMN IF NOT EXISTS prev_status VARCHAR(16) NULL;
ALTER TABLE payments ADD COLUMN IF NOT EXISTS from_balance DECIMAL(10,2) NOT NULL DEFAULT 0;
ALTER TABLE payments ADD COLUMN IF NOT EXISTS prev_plan_id INT UNSIGNED NULL;

-- Login Link: a one-time sign-in link to the customer portal (only its SHA-256 is kept)
CREATE TABLE IF NOT EXISTS portal_login_links (
  id            INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  subscriber_id INT UNSIGNED NOT NULL,
  token_hash    CHAR(64)    NOT NULL,
  expires_at    DATETIME    NOT NULL,
  used_at       DATETIME    NULL,
  created_by    VARCHAR(64) NOT NULL DEFAULT '',
  created_at    DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uq_token (token_hash),
  KEY idx_sub (subscriber_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Subscriber Limitation: the most customers a reseller / sub-reseller / retailer may have (NULL = no limit)
ALTER TABLE panel_admins ADD COLUMN IF NOT EXISTS max_subs INT UNSIGNED NULL;

-- Technician live location: the newest position each technician's phone sent (only while the panel app is open)
CREATE TABLE IF NOT EXISTS staff_locations (
  admin_id   INT UNSIGNED NOT NULL PRIMARY KEY,
  lat        DECIMAL(9,6) NOT NULL,
  lng        DECIMAL(9,6) NOT NULL,
  accuracy   INT UNSIGNED NULL,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Staff work records: a technician's finished / given job, copied here before its ticket is deleted (by hand or the
-- monthly clean-up), so ratings and completed work stay. Later also bill collectors (kind).
CREATE TABLE IF NOT EXISTS staff_work_log (
  ticket_id     INT UNSIGNED NOT NULL,
  admin_id      INT UNSIGNED NOT NULL,
  kind          VARCHAR(16)  NOT NULL DEFAULT 'job',
  subscriber_id INT UNSIGNED NULL,
  username      VARCHAR(64)  NOT NULL DEFAULT '',
  customer      VARCHAR(128) NOT NULL DEFAULT '',
  subject       VARCHAR(200) NOT NULL DEFAULT '',
  category      VARCHAR(32)  NOT NULL DEFAULT '',
  status        VARCHAR(16)  NOT NULL DEFAULT '',
  created_at    DATETIME NULL,
  closed_at     DATETIME NULL,
  due_at        DATETIME NULL,
  arrived_at    DATETIME NULL,
  rating        TINYINT UNSIGNED NULL,
  rating_note   VARCHAR(500) NULL,
  saved_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (ticket_id, admin_id),
  KEY idx_admin (admin_id, closed_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
-- ...every removed ticket is kept there (admin_id 0 = nobody had it), with what the Ticket report needs
ALTER TABLE staff_work_log ADD COLUMN IF NOT EXISTS area VARCHAR(64) NOT NULL DEFAULT '';
ALTER TABLE staff_work_log ADD COLUMN IF NOT EXISTS first_reply_at DATETIME NULL;
ALTER TABLE staff_work_log ADD COLUMN IF NOT EXISTS source VARCHAR(16) NOT NULL DEFAULT 'office';
ALTER TABLE staff_work_log ADD COLUMN IF NOT EXISTS to_office TINYINT NOT NULL DEFAULT 1;
ALTER TABLE staff_work_log ADD COLUMN IF NOT EXISTS raw_due_at DATETIME NULL;
ALTER TABLE staff_work_log ADD INDEX IF NOT EXISTS idx_created (created_at);

-- Bill Collector (sql/migrations/0002_collector.sql has the same statements)
CREATE TABLE IF NOT EXISTS collections (
  id            INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  receipt_no    VARCHAR(32)  NOT NULL,
  subscriber_id INT UNSIGNED NOT NULL,
  username      VARCHAR(64)  NOT NULL DEFAULT '',
  collector_id  INT UNSIGNED NOT NULL,
  parent_id     INT UNSIGNED NULL,
  amount        DECIMAL(10,2) NOT NULL,
  method        ENUM('cash','pos','bkash') NOT NULL DEFAULT 'cash',
  pos_ref       VARCHAR(64)  NULL,
  trx_id        VARCHAR(32)  NULL,
  form_token    VARCHAR(48)  NULL,
  result        VARCHAR(255) NOT NULL DEFAULT '',
  status        ENUM('posted','void') NOT NULL DEFAULT 'posted',
  void_by       VARCHAR(64)  NULL,
  void_reason   VARCHAR(255) NULL,
  void_at       DATETIME NULL,
  created_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uq_receipt (receipt_no),
  UNIQUE KEY uq_trx (trx_id),
  UNIQUE KEY uq_token (form_token),
  KEY idx_collector (collector_id, created_at),
  KEY idx_parent (parent_id, created_at),
  KEY idx_sub (subscriber_id, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS collection_deposits (
  id            INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  collector_id  INT UNSIGNED NOT NULL,
  parent_id     INT UNSIGNED NULL,
  amount        DECIMAL(10,2) NOT NULL,
  note          VARCHAR(255) NOT NULL DEFAULT '',
  status        ENUM('pending','confirmed','rejected') NOT NULL DEFAULT 'pending',
  confirmed_by  VARCHAR(64)  NULL,
  confirmed_at  DATETIME NULL,
  created_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_collector (collector_id, status),
  KEY idx_parent (parent_id, status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Changing the password signs the account out on every other device (sql/migrations/0003_session_version.sql)
ALTER TABLE panel_admins ADD COLUMN IF NOT EXISTS session_ver INT UNSIGNED NOT NULL DEFAULT 0;

-- Ledger > Reverse (administrator only): kind marks a balance top-up made by hand ('topup') and the line that undid
-- one ('reversal'); reversed_at closes a top-up so it is undone once (sql/migrations/0005_ledger_reverse.sql)
ALTER TABLE sub_ledger ADD COLUMN IF NOT EXISTS kind VARCHAR(16) NOT NULL DEFAULT '';
ALTER TABLE sub_ledger ADD COLUMN IF NOT EXISTS reversed_at DATETIME NULL;

-- A sub-reseller's / retailer's balance comes from the seller above them, so when the one below pays for a package each
-- seller above gets their margin (mod_subs.credit_upline); kept per payment for the profit report and Revert Last Invoice
CREATE TABLE IF NOT EXISTS payment_credits (
  id          INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  payment_id  INT UNSIGNED NOT NULL,
  user_id     INT UNSIGNED NOT NULL,
  amount      DECIMAL(10,2) NOT NULL,
  created_at  DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_payment (payment_id),
  KEY idx_user (user_id, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- The price of a package for a sub-reseller / retailer is now fixed: their parent's price + the parent's "Sub-reseller
-- profit" / "Retailer profit" (mod_people.sync_downline). Where that profit is still 0 but every seller directly below
-- already pays one same higher price, that price difference becomes the profit, so nobody's price changes. Runs once in
-- effect: after it, the prices below equal price + profit, so nothing matches again.
UPDATE user_plans up JOIN panel_admins pa ON pa.id = up.user_id
  JOIN (SELECT c.parent_id, cp.plan_id, MIN(cp.price) AS lo, MAX(cp.price) AS hi FROM user_plans cp
          JOIN panel_admins c ON c.id = cp.user_id WHERE c.role IN ('subreseller', 'retailer') AND cp.price IS NOT NULL
         GROUP BY c.parent_id, cp.plan_id) k ON k.parent_id = up.user_id AND k.plan_id = up.plan_id
   SET up.subreseller_profit = k.lo - up.price
 WHERE pa.role IN ('reseller', 'subreseller') AND up.price IS NOT NULL AND up.subreseller_profit = 0
   AND k.lo = k.hi AND k.lo > up.price;

-- Auto renew takes only the customer's balance: the reseller's package price is not charged then (cost_paid = 0), so
-- Revert Last Invoice does not refund it; their profit and the margins above are in payment_credits
ALTER TABLE payments ADD COLUMN IF NOT EXISTS cost_paid TINYINT(1) NOT NULL DEFAULT 1;


-- ============================================================================================================================
-- S5: one registry for every bKash TrxID (docs/S5_TRXID_REGISTRY_PLAN.md). A claim exists only for money that was actually
-- booked. The primary key is the one database-wide uniqueness rule; the code (core.claim_trx) writes a claim in the money
-- transaction, and the backfill below gives the same claims to what old code booked before this table existed.
-- Additive: no existing table or column changes. Rollback: revert the code; this table and its rows are harmless.
CREATE TABLE IF NOT EXISTS trx_claims (
  trx_norm   VARCHAR(64)  CHARACTER SET ascii COLLATE ascii_bin NOT NULL,   -- canonical: stripped, upper case, 6-32 letters and digits
  source     VARCHAR(16)  NOT NULL,                                          -- collection / topup / portal / sms
  source_id  INT UNSIGNED NOT NULL,                                          -- id in that source table
  amount     DECIMAL(12,2) NULL,
  state      VARCHAR(12)  NOT NULL DEFAULT 'booked',                         -- 'booked'; 'released' arrives with the void model
  actor      VARCHAR(64)  NOT NULL DEFAULT '',
  created_at DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (trx_norm),
  KEY idx_source (source, source_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- S5: a gateway payment whose TrxID is missing or unusable is kept (status pending_reconciliation) with bKash's own answer, until an
-- Administrator reconciles it. Additive: the new status is appended to the ENUM (existing rows and values are unchanged).
ALTER TABLE topups MODIFY COLUMN status ENUM('pending','completed','failed','cancelled','pending_reconciliation','voided') NOT NULL DEFAULT 'pending';
ALTER TABLE portal_payments MODIFY COLUMN status ENUM('pending','completed','failed','cancelled','pending_reconciliation','voided') NOT NULL DEFAULT 'pending';
ALTER TABLE topups ADD COLUMN IF NOT EXISTS gateway_response TEXT NULL;
ALTER TABLE topups ADD COLUMN IF NOT EXISTS reconciled_by VARCHAR(64) NULL;
ALTER TABLE topups ADD COLUMN IF NOT EXISTS reconciled_at DATETIME NULL;
ALTER TABLE portal_payments ADD COLUMN IF NOT EXISTS gateway_response TEXT NULL;
ALTER TABLE portal_payments ADD COLUMN IF NOT EXISTS reconciled_by VARCHAR(64) NULL;
ALTER TABLE portal_payments ADD COLUMN IF NOT EXISTS reconciled_at DATETIME NULL;

-- Backfill: incremental and idempotent. Per source table the highest id already looked at is kept in settings
-- (trx_backfill_<table>); a run looks only at rows above it (up to the highest id read at the start of the run, so no row can fall
-- between two runs). The oldest booking of a TrxID owns the claim (INSERT IGNORE in date order); a later booking of the same TrxID
-- is NOT changed or dropped: deploy/scan-trx-backfill.sql lists every collision. Rows that are not booked money (pending, failed,
-- ignored, unmatched, voided) and TrxIDs that are not in canonical form get no claim (the same file lists the malformed ones).
-- An empty registry with marks above zero (a lost or recreated table) is rebuilt from scratch. No financial row is ever touched.
SET @mk_c := IF((SELECT COUNT(*) FROM trx_claims) = 0, 0, COALESCE((SELECT CAST(svalue AS UNSIGNED) FROM settings WHERE skey = 'trx_backfill_collections'), 0));
SET @mk_t := IF((SELECT COUNT(*) FROM trx_claims) = 0, 0, COALESCE((SELECT CAST(svalue AS UNSIGNED) FROM settings WHERE skey = 'trx_backfill_topups'), 0));
SET @mk_p := IF((SELECT COUNT(*) FROM trx_claims) = 0, 0, COALESCE((SELECT CAST(svalue AS UNSIGNED) FROM settings WHERE skey = 'trx_backfill_portal_payments'), 0));
SET @mk_s := IF((SELECT COUNT(*) FROM trx_claims) = 0, 0, COALESCE((SELECT CAST(svalue AS UNSIGNED) FROM settings WHERE skey = 'trx_backfill_sms_payments'), 0));
SET @mx_c := (SELECT COALESCE(MAX(id), 0) FROM collections);
SET @mx_t := (SELECT COALESCE(MAX(id), 0) FROM topups);
SET @mx_p := (SELECT COALESCE(MAX(id), 0) FROM portal_payments);
SET @mx_s := (SELECT COALESCE(MAX(id), 0) FROM sms_payments);

INSERT IGNORE INTO trx_claims (trx_norm, source, source_id, amount, state, actor, created_at)
SELECT u.trx_norm, u.source, u.source_id, u.amount, 'booked', 'backfill', u.created_at FROM (
  SELECT CONVERT(UPPER(REGEXP_REPLACE(trx_id, '^[[:space:]]+|[[:space:]]+$', '')) USING utf8mb4) COLLATE utf8mb4_bin AS trx_norm,
         'collection' AS source, id AS source_id, amount, created_at
    FROM collections WHERE id > @mk_c AND id <= @mx_c AND status = 'posted' AND trx_id IS NOT NULL
  UNION ALL
  SELECT CONVERT(UPPER(REGEXP_REPLACE(trx_id, '^[[:space:]]+|[[:space:]]+$', '')) USING utf8mb4) COLLATE utf8mb4_bin,
         'topup', id, amount, created_at
    FROM topups WHERE id > @mk_t AND id <= @mx_t AND status = 'completed' AND trx_id IS NOT NULL
  UNION ALL
  SELECT CONVERT(UPPER(REGEXP_REPLACE(trx_id, '^[[:space:]]+|[[:space:]]+$', '')) USING utf8mb4) COLLATE utf8mb4_bin,
         'portal', id, amount, created_at
    FROM portal_payments WHERE id > @mk_p AND id <= @mx_p AND status = 'completed' AND trx_id IS NOT NULL
  UNION ALL
  SELECT CONVERT(UPPER(REGEXP_REPLACE(trx_id, '^[[:space:]]+|[[:space:]]+$', '')) USING utf8mb4) COLLATE utf8mb4_bin,
         'sms', id, amount, created_at
    FROM sms_payments WHERE id > @mk_s AND id <= @mx_s AND status IN ('renewed', 'balance') AND trx_id IS NOT NULL
) u WHERE u.trx_norm REGEXP '^[A-Z0-9]{6,32}$'
ORDER BY u.created_at, u.source, u.source_id;

INSERT INTO settings (skey, svalue) VALUES ('trx_backfill_collections', @mx_c) ON DUPLICATE KEY UPDATE svalue = GREATEST(CAST(svalue AS UNSIGNED), VALUES(svalue));
INSERT INTO settings (skey, svalue) VALUES ('trx_backfill_topups', @mx_t) ON DUPLICATE KEY UPDATE svalue = GREATEST(CAST(svalue AS UNSIGNED), VALUES(svalue));
INSERT INTO settings (skey, svalue) VALUES ('trx_backfill_portal_payments', @mx_p) ON DUPLICATE KEY UPDATE svalue = GREATEST(CAST(svalue AS UNSIGNED), VALUES(svalue));
INSERT INTO settings (skey, svalue) VALUES ('trx_backfill_sms_payments', @mx_s) ON DUPLICATE KEY UPDATE svalue = GREATEST(CAST(svalue AS UNSIGNED), VALUES(svalue));


-- ============================================================================================================================
-- E5 (owner rule A): one POS slip, one booking. A claim key is the approval code with the card's last 4 digits (as stored in
-- collections.pos_ref, upper case), the amount and the calendar day. core.claim_pos writes it in the collection's transaction.
-- Backfill: incremental like trx_claims (settings key pos_backfill_collections = highest collection id looked at); the oldest booking of
-- a key owns the claim; nothing is changed or deleted. Additive and idempotent.
CREATE TABLE IF NOT EXISTS pos_claims (
  pos_key    VARCHAR(96)  CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
  source_id  INT UNSIGNED NOT NULL,                                          -- collections.id
  created_at DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (pos_key),
  KEY idx_source (source_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

SET @mk_pos := IF((SELECT COUNT(*) FROM pos_claims) = 0, 0, COALESCE((SELECT CAST(svalue AS UNSIGNED) FROM settings WHERE skey = 'pos_backfill_collections'), 0));
SET @mx_pos := (SELECT COALESCE(MAX(id), 0) FROM collections);

INSERT IGNORE INTO pos_claims (pos_key, source_id, created_at)
SELECT CONVERT(CONCAT(UPPER(TRIM(pos_ref)), '|', CAST(amount AS CHAR), '|', DATE(created_at)) USING ascii), id, created_at
  FROM collections
 WHERE id > @mk_pos AND id <= @mx_pos AND status = 'posted' AND method = 'pos' AND pos_ref IS NOT NULL AND TRIM(pos_ref) <> ''
 ORDER BY created_at, id;

INSERT INTO settings (skey, svalue) VALUES ('pos_backfill_collections', @mx_pos) ON DUPLICATE KEY UPDATE svalue = GREATEST(CAST(svalue AS UNSIGNED), VALUES(svalue));


-- ============================================================================================================================
-- S6 parts 1-2 (docs/S6_VOID_MODEL_PLAN.md): the void record. Append-only: a void is written once and never changed or deleted; the
-- money row it voided is MARKED (payments.voided_at / void_id), not removed. The unique key allows one void per source row, whatever the
-- code does. void_lines name every row the void wrote or changed (a ledger line, a refund, a reopened charge), by id.
-- Additive and idempotent; the old code ignores all of it. The view payments_live and the readers come in part 5.
CREATE TABLE IF NOT EXISTS payment_voids (
  id            INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  source_table  VARCHAR(32)  NOT NULL,                        -- 'payments' (later: collections, topups, portal_payments, ...)
  source_id     INT UNSIGNED NOT NULL,
  kind          VARCHAR(16)  NOT NULL DEFAULT 'payment',      -- 'renewal' or 'payment'
  customer_id   INT UNSIGNED NULL,
  reason        VARCHAR(255) NOT NULL,
  voided_by     VARCHAR(64)  NOT NULL,
  refund_due    DECIMAL(12,2) NOT NULL DEFAULT 0,             -- money the office still owes outside the panel (D-S6-2)
  trx_released  VARCHAR(64)  NULL,                            -- the bKash TrxID this void released (D-S6-1)
  voided_at     DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uq_source (source_table, source_id),
  KEY idx_customer (customer_id, voided_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS void_lines (
  id         INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  void_id    INT UNSIGNED NOT NULL,
  table_name VARCHAR(32)  NOT NULL,
  row_id     INT UNSIGNED NOT NULL DEFAULT 0,
  amount     DECIMAL(12,2) NOT NULL DEFAULT 0,
  effect     VARCHAR(64)  NOT NULL,
  KEY idx_void (void_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

ALTER TABLE payments ADD COLUMN IF NOT EXISTS voided_at DATETIME NULL;
ALTER TABLE payments ADD COLUMN IF NOT EXISTS void_id INT UNSIGNED NULL;
ALTER TABLE payment_credits ADD COLUMN IF NOT EXISTS voided_at DATETIME NULL;
-- 'transfer': the profit of the running period that moved with a customer to another seller (mod_extras.running_profit; two rows, - and +).
-- A void of the renewal takes both back, as any other profit row. It must stay above the views below, which copy the table's columns.
ALTER TABLE payment_credits ADD COLUMN IF NOT EXISTS kind VARCHAR(16) NOT NULL DEFAULT '';

-- S6 part 3: exact links written from now on. A collection receipt names its balance lines (sub_ledger.collection_id) and its renewal
-- (payments.collection_id, already used for charge payments); collections.links_exact = 1 marks a receipt made with these links, so its
-- void uses ids only. A receipt made before has links_exact = 0 and is voided by its unique receipt number (owner decision 2026-12-23).
-- A seller's credit for a customer's bKash renewal names that renewal (user_ledger.payment_id), so a revert can take exactly it back.
ALTER TABLE sub_ledger ADD COLUMN IF NOT EXISTS collection_id INT UNSIGNED NULL;
ALTER TABLE sub_ledger ADD KEY IF NOT EXISTS idx_collection (collection_id);
ALTER TABLE collections ADD COLUMN IF NOT EXISTS links_exact TINYINT(1) NOT NULL DEFAULT 0;
ALTER TABLE user_ledger ADD COLUMN IF NOT EXISTS payment_id INT UNSIGNED NULL;
ALTER TABLE user_ledger ADD KEY IF NOT EXISTS idx_payment (payment_id);

-- whose customer it was when the money came (panel_admins.id; 0 = the office's own), so moving or deleting the customer later never changes
-- past company income (db.OWN_PAYMENT). held_at / held_amount: bKash of a seller's customer that came to the company's own number and
-- was booked by hand: the seller gets only the profit, the company counts it as income (db.PAY_INCOME, core.company_bkash). A
-- collection receipt says the same for its whole amount. The backfill touches only rows without a value (safe to repeat).
ALTER TABLE payments ADD COLUMN IF NOT EXISTS seller_id INT UNSIGNED NULL;
ALTER TABLE payments ADD COLUMN IF NOT EXISTS held_at DATETIME NULL;
ALTER TABLE payments ADD COLUMN IF NOT EXISTS held_amount DECIMAL(10,2) NOT NULL DEFAULT 0;
ALTER TABLE payments ADD KEY IF NOT EXISTS idx_held (held_at);
-- the days left that a package change was paid for (mod_subs.plan_switch); days_added is 0 then, the expiry did not move
ALTER TABLE payments ADD COLUMN IF NOT EXISTS swap_days INT UNSIGNED NULL;
ALTER TABLE collections ADD COLUMN IF NOT EXISTS seller_id INT UNSIGNED NULL;
ALTER TABLE collections ADD COLUMN IF NOT EXISTS held_at DATETIME NULL;
ALTER TABLE collections ADD KEY IF NOT EXISTS idx_held (held_at);
UPDATE payments p LEFT JOIN subscribers s ON s.id = p.subscriber_id
  LEFT JOIN panel_admins a ON a.username = s.created_by AND a.role IN ('reseller', 'subreseller', 'retailer')
  SET p.seller_id = COALESCE(p.payer_id, a.id, 0) WHERE p.seller_id IS NULL;

-- S6: the live rows. Totals, lists and reports read these views, so a voided payment (marked, never deleted) is not counted. INVOKER: no
-- definer account is needed after a restore on another server. Re-created on every apply, so they always match the table's columns.
CREATE OR REPLACE SQL SECURITY INVOKER VIEW payments_live AS SELECT * FROM payments WHERE voided_at IS NULL;
CREATE OR REPLACE SQL SECURITY INVOKER VIEW payment_credits_live AS SELECT * FROM payment_credits WHERE voided_at IS NULL;

-- S6 part 4: a voided gateway or top-up row says so (status 'voided', appended to the ENUM; every reader that sums status 'completed' skips it
-- without a change). Exact links for the new voids: the top-up row names its ledger line, an SMS balance booking names its lines.
ALTER TABLE topups ADD COLUMN IF NOT EXISTS ledger_id INT UNSIGNED NULL;
ALTER TABLE sub_ledger ADD COLUMN IF NOT EXISTS sms_id INT UNSIGNED NULL;
-- the seller whose balance paid this balance line (panel_admins.id; 0 = nobody), so Reverse gives it back to the right one.
-- NULL = a line written before this column.
ALTER TABLE sub_ledger ADD COLUMN IF NOT EXISTS seller_id INT UNSIGNED NULL;
-- what this line changes in the part of the balance that pays the seller's package cost (mod_subs.seller_money), written where the
-- line itself does not tell it (a bKash SMS, voids); NULL = worked out from the line.
ALTER TABLE sub_ledger ADD COLUMN IF NOT EXISTS seller_part DECIMAL(10,2) NULL;
-- a booked bKash SMS goes to the customer's account only, never into a seller's balance (owner's rule, 2026-12-25). held_at: when it was
-- booked that way (NULL: not booked, or booked before, when the seller was credited); seller_id: the seller whose customer paid it, so
-- the company's income reports still count the money (db.SMS_INCOME_FROM).
ALTER TABLE sms_payments ADD COLUMN IF NOT EXISTS held_at DATETIME NULL;
ALTER TABLE sms_payments ADD COLUMN IF NOT EXISTS seller_id INT UNSIGNED NULL;
ALTER TABLE sms_payments ADD KEY IF NOT EXISTS idx_held (held_at);
-- the same for a customer's online bKash payment in the portal: the seller gets only the profit
ALTER TABLE portal_payments ADD COLUMN IF NOT EXISTS held_at DATETIME NULL;
ALTER TABLE portal_payments ADD COLUMN IF NOT EXISTS seller_id INT UNSIGNED NULL;
ALTER TABLE portal_payments ADD KEY IF NOT EXISTS idx_held (held_at);
-- of seller_part: the money the customer sent straight to the company (bKash SMS / online). Only the Administrator may take it
-- off a balance, and it never goes into a seller's balance (mod_subs.money_parts).
ALTER TABLE sub_ledger ADD COLUMN IF NOT EXISTS direct_part DECIMAL(10,2) NULL;
-- Customer Baki: what a customer owes the seller who put in the money their balance lacked for a renewal (mod_baki.py)
CREATE TABLE IF NOT EXISTS seller_dues (
  id            INT UNSIGNED  NOT NULL AUTO_INCREMENT PRIMARY KEY,
  seller_id     INT UNSIGNED  NOT NULL,                 -- panel_admins.id: who put the money in
  subscriber_id INT UNSIGNED  NOT NULL,
  username      VARCHAR(64)   NOT NULL DEFAULT '',
  payment_id    INT UNSIGNED  NOT NULL,                 -- the renewal
  amount        DECIMAL(12,2) NOT NULL,
  received      DECIMAL(12,2) NOT NULL DEFAULT 0,       -- what the seller has got back from the customer by hand
  closed_at     DATETIME      NULL,                     -- when received reached the amount
  closed_by     VARCHAR(64)   NOT NULL DEFAULT '',
  voided_at     DATETIME      NULL,                     -- the renewal was voided: nothing is owed
  created_at    DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP,
  created_by    VARCHAR(64)   NOT NULL DEFAULT '',
  UNIQUE KEY uq_payment (payment_id),
  KEY idx_seller (seller_id, closed_at),
  KEY idx_sub (subscriber_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
ALTER TABLE user_ledger ADD COLUMN IF NOT EXISTS sms_id INT UNSIGNED NULL;

-- ============================================================================================================================
-- S7 (docs/S7_RECONCILIATION_PLAN.md): the reconciliation job's records. Append-only: a run and its findings are written once.
CREATE TABLE IF NOT EXISTS reconcile_runs (
  id          INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  started_at  DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  finished_at DATETIME     NULL,
  run_by      VARCHAR(64)  NOT NULL DEFAULT 'job',
  errors      INT UNSIGNED NOT NULL DEFAULT 0,       -- findings of severity 'error'
  notes       INT UNSIGNED NOT NULL DEFAULT 0,       -- findings of severity 'info' (open items, not mismatches)
  totals      TEXT         NULL,                     -- JSON: this and last month's sums, to compare two runs
  KEY idx_started (started_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS reconcile_findings (
  id        INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  run_id    INT UNSIGNED NOT NULL,
  check_name VARCHAR(40) NOT NULL,
  severity  VARCHAR(8)   NOT NULL DEFAULT 'error',
  ref       VARCHAR(120) NOT NULL DEFAULT '',
  expected  VARCHAR(80)  NOT NULL DEFAULT '',
  found     VARCHAR(80)  NOT NULL DEFAULT '',
  KEY idx_run (run_id, check_name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- E12 (plan 11.3): one permanent line per restore, written by the restore job after it finishes. Never purged. A restore of an older backup
-- puts the lines it removed back (backuplib.HISTORY_TABLES).
CREATE TABLE IF NOT EXISTS restore_runs (
  id          INT UNSIGNED NOT NULL AUTO_INCREMENT PRIMARY KEY,
  backup_name VARCHAR(160) NOT NULL,
  safety_copy VARCHAR(160) NOT NULL DEFAULT '',      -- the copy of the data made just before the restore (kept 5 years)
  safety_sha  CHAR(64)     NOT NULL DEFAULT '',      -- its SHA-256, so a changed copy shows
  lost_file   VARCHAR(160) NOT NULL DEFAULT '',      -- the list of money rows the restore removed (lost-bookings-*.txt), if any
  lost_rows   INT UNSIGNED NOT NULL DEFAULT 0,
  audit_back  INT UNSIGNED NOT NULL DEFAULT 0,       -- audit lines put back
  state       VARCHAR(8)   NOT NULL DEFAULT 'ok',
  started_at  DATETIME     NOT NULL,
  finished_at DATETIME     NULL,
  KEY idx_started (started_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- S7 (decision D-S7-2): the void tables are append-only in the database itself. payment_voids may only get its two late facts
-- (refund_due, trx_released) written once the void exists; nothing else changes and nothing is deleted. void_lines never changes.
DELIMITER //
CREATE TRIGGER IF NOT EXISTS trg_payment_voids_no_delete BEFORE DELETE ON payment_voids FOR EACH ROW
BEGIN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'payment_voids is append-only: a void is never deleted';
END//
CREATE TRIGGER IF NOT EXISTS trg_payment_voids_no_change BEFORE UPDATE ON payment_voids FOR EACH ROW
BEGIN
  IF NOT (NEW.id <=> OLD.id AND NEW.source_table <=> OLD.source_table AND NEW.source_id <=> OLD.source_id AND NEW.kind <=> OLD.kind
          AND NEW.customer_id <=> OLD.customer_id AND NEW.reason <=> OLD.reason AND NEW.voided_by <=> OLD.voided_by
          AND NEW.voided_at <=> OLD.voided_at) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'payment_voids is append-only: a void is never changed (only refund_due and trx_released may be added)';
  END IF;
END//
CREATE TRIGGER IF NOT EXISTS trg_void_lines_no_delete BEFORE DELETE ON void_lines FOR EACH ROW
BEGIN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'void_lines is append-only: a void line is never deleted';
END//
CREATE TRIGGER IF NOT EXISTS trg_void_lines_no_change BEFORE UPDATE ON void_lines FOR EACH ROW
BEGIN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'void_lines is append-only: a void line is never changed';
END//
DELIMITER ;
