-- 0003_oauth_sessions.sql — Phase 3 安全骨架：人工 OAuth 会话。
-- forward-only：不修改 0001/0002 已建对象，不写入任何业务数据。
-- 安全边界：
--   * 只保存域隔离 hash（32/64 hex）与 PKCE verifier 的 AEAD 密文；
--   * **绝不**保存 state、raw code、完整 callback URL、token 或 client_secret；
--   * 未消费时必须具备完整 verifier 密文；消费时必须把 verifier 字段全部清空；
--   * 本表只服务“人工粘贴回调校验”，不包含任何网络兑换/账号写入字段。
-- 时间戳统一为 UTC ISO-8601（由应用写入，SQLite 只做长度与顺序兜底）。

CREATE TABLE IF NOT EXISTS oauth_sessions (
    -- 本地安全 session id：32 位小写十六进制 UUID（uuid4().hex）。
    id                    TEXT PRIMARY KEY NOT NULL,
    -- state 的域隔离 HMAC（64 hex）；明文 state 不入库。
    state_hash            TEXT NOT NULL,
    -- 已认证管理员 subject 的域隔离 HMAC（64 hex）；不含明文身份。
    admin_subject_hash    TEXT NOT NULL,
    -- 配置 redirect_uri 的域隔离 HMAC（64 hex）；不含完整回调 URL。
    redirect_uri_hash     TEXT NOT NULL,
    -- PKCE verifier 的 AEAD 封装：key_version + 12 字节 nonce + ≥16 字节密文。
    verifier_key_version  INTEGER,
    verifier_nonce        BLOB,
    verifier_ciphertext   BLOB,
    created_at            TEXT NOT NULL,
    expires_at            TEXT NOT NULL,
    -- 以下三列仅在消费后写入；未消费时必须为 NULL。
    consumed_at           TEXT,
    consumed_mode         TEXT,
    outcome_code          TEXT,

    CHECK (typeof(id) = 'text' AND length(id) = 32 AND id NOT GLOB '*[^0-9a-f]*'),
    CHECK (
        typeof(state_hash) = 'text'
        AND length(state_hash) = 64
        AND state_hash NOT GLOB '*[^0-9a-f]*'
    ),
    CHECK (
        typeof(admin_subject_hash) = 'text'
        AND length(admin_subject_hash) = 64
        AND admin_subject_hash NOT GLOB '*[^0-9a-f]*'
    ),
    CHECK (
        typeof(redirect_uri_hash) = 'text'
        AND length(redirect_uri_hash) = 64
        AND redirect_uri_hash NOT GLOB '*[^0-9a-f]*'
    ),
    CHECK (typeof(created_at) = 'text' AND length(created_at) BETWEEN 1 AND 64),
    CHECK (typeof(expires_at) = 'text' AND length(expires_at) BETWEEN 1 AND 64),
    CHECK (expires_at > created_at),
    -- 未消费：verifier 完整，消费字段全 NULL。
    -- 已消费：verifier 全部清空，consumed_mode/outcome_code 必须写入。
    CHECK (
        (
            consumed_at IS NULL
            AND consumed_mode IS NULL
            AND outcome_code IS NULL
            AND typeof(verifier_key_version) = 'integer'
            AND verifier_key_version >= 1
            AND typeof(verifier_nonce) = 'blob'
            AND length(verifier_nonce) = 12
            AND typeof(verifier_ciphertext) = 'blob'
            AND length(verifier_ciphertext) >= 16
        )
        OR (
            consumed_at IS NOT NULL
            AND typeof(consumed_at) = 'text'
            AND length(consumed_at) BETWEEN 1 AND 64
            AND consumed_mode IS NOT NULL
            AND consumed_mode IN ('callback', 'raw_code')
            AND outcome_code IS NOT NULL
            AND length(outcome_code) BETWEEN 1 AND 64
            AND outcome_code NOT GLOB '*[^a-z0-9_]*'
            AND verifier_key_version IS NULL
            AND verifier_nonce IS NULL
            AND verifier_ciphertext IS NULL
        )
    ),
    CHECK (
        verifier_key_version IS NULL
        OR (typeof(verifier_key_version) = 'integer' AND verifier_key_version >= 1)
    )
);

-- state hash 唯一（partial 写法与现有 0002 风格一致）；明文 state 不入库。
CREATE UNIQUE INDEX IF NOT EXISTS idx_oauth_sessions_state_hash_unique
    ON oauth_sessions(state_hash) WHERE state_hash IS NOT NULL;

-- 过期/启动清理路径索引。
CREATE INDEX IF NOT EXISTS idx_oauth_sessions_expires_at
    ON oauth_sessions(expires_at);

-- 已消费清理路径索引（purge 同时删除已消费行）。
CREATE INDEX IF NOT EXISTS idx_oauth_sessions_consumed_at
    ON oauth_sessions(consumed_at);
