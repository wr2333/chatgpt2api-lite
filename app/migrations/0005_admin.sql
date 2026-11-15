-- 0005_admin.sql — Phase 4C 安全核心：单管理员凭据与会话。
-- forward-only：不修改 0001–0004 的任何对象，不扩展 audit_log.action。
-- 安全边界：
--   * 密码只保存版本化 PBKDF2 verifier，**绝无明文密码列**；
--   * 会话只保存 token 的域隔离 64 hex 摘要，**不保存原 token、不保存 CSRF 值**；
--   * CSRF 由服务端密钥派生，仅在内存返回/比对；
--   * 管理员/会话事件不写 audit_log（登录/会话不是审计动作）；
--   * 本迁移不建 images/import_sessions，不改 api_keys schema。
-- 时间戳统一为 UTC ISO-8601（由应用写入，SQLite 只做长度与顺序兜底）。

CREATE TABLE IF NOT EXISTS admin_credentials (
    -- 单行表：唯一管理员，主键固定为 1。
    id                  INTEGER PRIMARY KEY NOT NULL,
    -- 登录用户名：1..64 位 ASCII 字母/数字/点/下划线/连字符。
    username            TEXT NOT NULL,
    -- 版本化自描述编码：pbkdf2_sha256$v1$<iterations>$<salt hex>$<derived key hex>
    password_verifier   TEXT NOT NULL,
    -- 1 = 仍在使用初始密码，必须改密；0 = 已由管理员设置新密码。
    must_change         INTEGER NOT NULL DEFAULT 1,
    -- 全局登录失败计数与退避锁（UTC）；成功后清零。
    failed_attempts     INTEGER NOT NULL DEFAULT 0,
    locked_until        TEXT,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL,

    CHECK (typeof(id) = 'integer' AND id = 1),
    CHECK (
        typeof(username) = 'text'
        AND length(username) BETWEEN 1 AND 64
        AND username NOT GLOB '*[^A-Za-z0-9._-]*'
    ),
    CHECK (typeof(must_change) = 'integer' AND must_change IN (0, 1)),
    CHECK (
        typeof(failed_attempts) = 'integer'
        AND failed_attempts BETWEEN 0 AND 1000000
    ),
    CHECK (
        typeof(password_verifier) = 'text'
        AND length(password_verifier) BETWEEN 64 AND 256
        AND password_verifier GLOB 'pbkdf2_sha256$v1$*$*$*'
    ),
    CHECK (typeof(created_at) = 'text' AND length(created_at) BETWEEN 1 AND 64),
    CHECK (typeof(updated_at) = 'text' AND length(updated_at) BETWEEN 1 AND 64),
    CHECK (updated_at >= created_at),
    CHECK (
        locked_until IS NULL
        OR (typeof(locked_until) = 'text' AND length(locked_until) BETWEEN 1 AND 64)
    )
);

CREATE TABLE IF NOT EXISTS admin_sessions (
    -- 本地安全会话 ID：32 位小写十六进制 UUID。
    id                    TEXT PRIMARY KEY NOT NULL,
    -- token 的域隔离 HMAC（64 hex）；明文 token / CSRF 均不入库。
    token_hash            TEXT NOT NULL,
    created_at            TEXT NOT NULL,
    last_seen_at          TEXT NOT NULL,
    idle_expires_at       TEXT NOT NULL,
    absolute_expires_at   TEXT NOT NULL,

    CHECK (
        typeof(id) = 'text'
        AND length(id) = 32
        AND id NOT GLOB '*[^0-9a-f]*'
    ),
    CHECK (
        typeof(token_hash) = 'text'
        AND length(token_hash) = 64
        AND token_hash NOT GLOB '*[^0-9a-f]*'
    ),
    CHECK (typeof(created_at) = 'text' AND length(created_at) BETWEEN 1 AND 64),
    CHECK (typeof(last_seen_at) = 'text' AND length(last_seen_at) BETWEEN 1 AND 64),
    CHECK (
        typeof(idle_expires_at) = 'text'
        AND length(idle_expires_at) BETWEEN 1 AND 64
    ),
    CHECK (
        typeof(absolute_expires_at) = 'text'
        AND length(absolute_expires_at) BETWEEN 1 AND 64
    ),
    CHECK (last_seen_at >= created_at),
    CHECK (idle_expires_at > last_seen_at),
    CHECK (idle_expires_at <= absolute_expires_at),
    CHECK (absolute_expires_at > created_at)
);

-- 等值查表；同一 token 摘要不可能重复登记。
CREATE UNIQUE INDEX IF NOT EXISTS idx_admin_sessions_token_hash_unique
    ON admin_sessions(token_hash);

-- 闲置过期清理路径。
CREATE INDEX IF NOT EXISTS idx_admin_sessions_idle_expires_at
    ON admin_sessions(idle_expires_at);

-- 绝对过期清理路径。
CREATE INDEX IF NOT EXISTS idx_admin_sessions_absolute_expires_at
    ON admin_sessions(absolute_expires_at);
