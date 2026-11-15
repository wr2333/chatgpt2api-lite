-- 0010_call_logs.sql — forward-only：调用日志（不含 prompt/凭据）。
-- 只新增表与索引，不改旧表/旧迁移。

CREATE TABLE IF NOT EXISTS call_logs (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    key_id       TEXT,
    key_name     TEXT,
    endpoint     TEXT NOT NULL,
    model        TEXT,
    status       TEXT NOT NULL,
    error_code   TEXT,
    duration_ms  INTEGER NOT NULL DEFAULT 0,
    image_count  INTEGER NOT NULL DEFAULT 0,
    account_id   TEXT,
    created_at   TEXT NOT NULL,

    CHECK (length(endpoint) BETWEEN 1 AND 64),
    CHECK (status IN ('success', 'error')),
    CHECK (error_code IS NULL OR error_code NOT GLOB '*[^a-z0-9_]*'),
    CHECK (duration_ms >= 0),
    CHECK (image_count >= 0),
    CHECK (account_id IS NULL OR (length(account_id) = 32 AND account_id NOT GLOB '*[^0-9a-f]*'))
);

CREATE INDEX IF NOT EXISTS idx_call_logs_created_at
    ON call_logs(created_at);
CREATE INDEX IF NOT EXISTS idx_call_logs_status
    ON call_logs(status, created_at);
