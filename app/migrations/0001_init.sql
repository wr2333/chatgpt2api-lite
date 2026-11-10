-- 0001_init.sql — Phase 0 骨架迁移。
-- 只创建 Phase 0 允许的最小表：app_meta、settings。
-- 明确不创建 accounts / account_secrets / images / api_keys / oauth_sessions /
-- import_sessions / audit_log 等业务表（留给后续阶段各自的迁移）。

CREATE TABLE IF NOT EXISTS app_meta (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS settings (
    key        TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);
