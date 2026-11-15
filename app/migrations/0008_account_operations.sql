-- 0008_account_operations.sql — forward-only：账号运维字段（掩码邮箱/代理/统计）。
-- 只对 accounts 增加列，不改旧列、不改旧迁移、不新增表、不写业务数据。
-- 说明：SQLite 的 ALTER TABLE 不能追加表级 CHECK，取值范围与格式由应用层校验。

-- 掩码后的邮箱（如 a***@example.com）；明文邮箱仍只在 account_secrets 密文中。
ALTER TABLE accounts ADD COLUMN email_hint TEXT;

-- 每账号出口代理（空 = 使用全局 UPSTREAM_PROXY）。
ALTER TABLE accounts ADD COLUMN proxy TEXT;

-- 生成成功/失败累计与最近使用时间、最近固定错误码。
ALTER TABLE accounts ADD COLUMN success_count INTEGER NOT NULL DEFAULT 0;
ALTER TABLE accounts ADD COLUMN fail_count INTEGER NOT NULL DEFAULT 0;
ALTER TABLE accounts ADD COLUMN last_used_at TEXT;
ALTER TABLE accounts ADD COLUMN last_error TEXT;

CREATE INDEX IF NOT EXISTS idx_accounts_last_used_at
    ON accounts(last_used_at);
