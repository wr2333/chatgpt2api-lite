-- 0007_account_operations.sql — forward-only：账号运维字段（掩码邮箱/统计/重登状态）。
-- 只对 accounts 增加列并新增重登状态表，不改旧列、不改旧迁移、不写业务数据。
-- 说明：SQLite 的 ALTER TABLE 不能追加表级 CHECK，取值范围与格式由应用层校验。

-- 掩码后的邮箱（如 a***@example.com）；明文邮箱仍只在 account_secrets 密文中。
ALTER TABLE accounts ADD COLUMN email_hint TEXT;

-- 生成成功/失败累计与最近使用时间、最近固定错误码。
ALTER TABLE accounts ADD COLUMN success_count INTEGER NOT NULL DEFAULT 0;
ALTER TABLE accounts ADD COLUMN fail_count INTEGER NOT NULL DEFAULT 0;
ALTER TABLE accounts ADD COLUMN last_used_at TEXT;
ALTER TABLE accounts ADD COLUMN last_error TEXT;

CREATE INDEX IF NOT EXISTS idx_accounts_last_used_at
    ON accounts(last_used_at);

-- 自动重登冷却/每日尝试次数：只记录时间与计数，绝不保存任何凭据。
CREATE TABLE IF NOT EXISTS account_relogin_state (
    account_id        TEXT PRIMARY KEY NOT NULL,
    attempts          INTEGER NOT NULL DEFAULT 0,
    window_started_at TEXT,
    last_attempt_at   TEXT,

    FOREIGN KEY (account_id) REFERENCES accounts(id) ON DELETE CASCADE,

    CHECK (attempts >= 0),
    CHECK (window_started_at IS NULL OR length(window_started_at) BETWEEN 1 AND 64),
    CHECK (last_attempt_at IS NULL OR length(last_attempt_at) BETWEEN 1 AND 64)
);
