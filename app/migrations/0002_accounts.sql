-- 0002_accounts.sql — Phase 1：账号模型、字段级密文、审计。
-- forward-only：不修改 0001 已建的 app_meta / settings。
-- 本迁移只建表/索引与约束，不含任何明文凭据列、不写入业务数据。
-- 时间戳统一为 UTC（SQLite 'now' 即 UTC）。

CREATE TABLE IF NOT EXISTS accounts (
    -- 本地主键：32 位小写十六进制 UUID（uuid4().hex），绝不使用 access token。
    -- 显式 NOT NULL：SQLite 对非 INTEGER PRIMARY KEY 的历史怪癖允许 NULL，必须禁止。
    id                     TEXT PRIMARY KEY NOT NULL,
    -- 可选外部账号 ID（CPA account_id / Sub2API chatgpt_account_id）
    account_id             TEXT,
    -- JWT payload 的 sub（本地无验签解析所得；不保存 token 或其它 claims）
    jwt_sub                TEXT,
    -- 规范化 email 的密钥化摘要（HMAC-SHA256 hex），用于等值去重
    email_hash             TEXT,
    source_type            TEXT NOT NULL,
    status                 TEXT NOT NULL DEFAULT 'active',
    -- disabled 为状态镜像列：仅 status='disabled' 时为 1（CHECK 双向保证）
    disabled               INTEGER NOT NULL DEFAULT 0,
    plan_type              TEXT,
    -- 最大 4 KiB 的 JSON object 原文；NULL = 未知。Phase 1 不解释额度语义。
    quota_snapshot         TEXT,
    -- NULL = 恢复时间未知
    quota_reset_at         TEXT,
    last_refresh_at        TEXT,
    consecutive_failures   INTEGER NOT NULL DEFAULT 0,
    created_at             TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at             TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),

    CHECK (length(id) = 32 AND id NOT GLOB '*[^0-9a-f]*'),
    CHECK (
        source_type IN (
            'cpa', 'sub2api', 'generic_json', 'txt', 'session', 'codex', 'oauth', 'totp'
        )
    ),
    CHECK (
        status IN (
            'active', 'quota_exhausted', 'pending_manual_oauth', 'error', 'disabled'
        )
    ),
    CHECK (disabled IN (0, 1)),
    CHECK (
        (status = 'disabled' AND disabled = 1)
        OR (status <> 'disabled' AND disabled = 0)
    ),
    CHECK (account_id IS NULL OR length(account_id) BETWEEN 1 AND 255),
    CHECK (jwt_sub IS NULL OR length(jwt_sub) BETWEEN 1 AND 512),
    CHECK (
        email_hash IS NULL
        OR (length(email_hash) = 64 AND email_hash NOT GLOB '*[^0-9a-f]*')
    ),
    CHECK (plan_type IS NULL OR length(plan_type) BETWEEN 1 AND 255),
    CHECK (
        quota_snapshot IS NULL
        OR (
            length(CAST(quota_snapshot AS BLOB)) BETWEEN 2 AND 4096
            AND json_valid(quota_snapshot)
            AND json_type(quota_snapshot) = 'object'
        )
    ),
    CHECK (quota_reset_at IS NULL OR length(quota_reset_at) BETWEEN 1 AND 64),
    CHECK (last_refresh_at IS NULL OR length(last_refresh_at) BETWEEN 1 AND 64),
    CHECK (consecutive_failures >= 0)
);

-- 去重：外部 account_id / jwt_sub / email_hash 各自唯一，仅对非 NULL 生效。
CREATE UNIQUE INDEX IF NOT EXISTS idx_accounts_account_id_unique
    ON accounts(account_id) WHERE account_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS idx_accounts_jwt_sub_unique
    ON accounts(jwt_sub) WHERE jwt_sub IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS idx_accounts_email_hash_unique
    ON accounts(email_hash) WHERE email_hash IS NOT NULL;

-- 调度/筛选：状态 + 额度恢复时间
CREATE INDEX IF NOT EXISTS idx_accounts_status_quota_reset
    ON accounts(status, quota_reset_at);

-- 每个账号每个敏感字段一行；只允许白名单字段，且绝无明文列。
CREATE TABLE IF NOT EXISTS account_secrets (
    account_id   TEXT NOT NULL,
    field        TEXT NOT NULL,
    key_version  INTEGER NOT NULL,
    nonce        BLOB NOT NULL,
    ciphertext   BLOB NOT NULL,
    updated_at   TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),

    PRIMARY KEY (account_id, field),
    FOREIGN KEY (account_id) REFERENCES accounts(id) ON DELETE CASCADE,

    CHECK (
        field IN (
            'access_token', 'refresh_token', 'id_token', 'email', 'password',
            'totp_secret'
        )
    ),
    CHECK (key_version >= 1),
    CHECK (typeof(nonce) = 'blob' AND length(nonce) = 12),
    CHECK (typeof(ciphertext) = 'blob' AND length(ciphertext) >= 16)
);

-- 审计：无外键，删除账号后 target_ref 仍留痕；只保留必要字段，无自由文本。
CREATE TABLE IF NOT EXISTS audit_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    actor       TEXT NOT NULL,
    action      TEXT NOT NULL,
    target_ref  TEXT,
    ip          TEXT,
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),

    CHECK (actor IN ('admin', 'system')),
    CHECK (
        action IN (
            'account.create',
            'account.credentials.update',
            'account.status.change',
            'account.refresh.apply',
            'account.refresh.request',
            'account.delete'
        )
    ),
    -- 仅本地 UUID；不记录 email / token / hash / cipher / nonce / 请求体 / 错误原因
    CHECK (
        target_ref IS NULL
        OR (length(target_ref) = 32 AND target_ref NOT GLOB '*[^0-9a-f]*')
    ),
    CHECK (ip IS NULL OR length(ip) BETWEEN 1 AND 45)
);

CREATE INDEX IF NOT EXISTS idx_audit_log_created_at
    ON audit_log(created_at);
CREATE INDEX IF NOT EXISTS idx_audit_log_target_ref
    ON audit_log(target_ref, created_at);
