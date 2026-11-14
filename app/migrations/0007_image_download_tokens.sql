-- 0007_image_download_tokens.sql — Phase 5C：管理面一次性下载令牌。
-- forward-only：不修改 0001–0006 的任何对象，不扩展 audit_log.action，
-- 不建其它业务表。
-- 安全边界：
--   * **只保存令牌的密钥化摘要**（64 位小写十六进制），绝不保存明文令牌；
--     明文只在一次 ``303 Location`` 查询中出现，不写 DB/HTML/日志；
--   * ``image_id`` 绑定 ``images.id``，图片记录删除时 `ON DELETE CASCADE`
--     一并删除其下载令牌（不做软删除的替代路径）；
--   * ``purpose`` 固定为 ``download``，杜绝其它用途的令牌复用；
--   * ``created_at``/``expires_at`` 为非空 UTC ISO-8601 文本（``Z`` 结尾），
--     ``expires_at`` 必须晚于 ``created_at``；``consumed_at`` 可空，写入后
--     令牌即不可再用，且绝不早于 ``created_at``；
--   * 索引覆盖过期清理、已消费清理与按图片查询。

CREATE TABLE IF NOT EXISTS image_download_tokens (
    -- 本地安全令牌记录 ID：32 位小写十六进制（不可枚举）。
    id          TEXT PRIMARY KEY NOT NULL,
    -- 绑定的图片记录；图片硬删除时级联删除令牌。
    image_id    TEXT NOT NULL,
    -- 明文令牌的域隔离密钥化摘要（64 位小写十六进制），唯一。
    token_hash  TEXT NOT NULL UNIQUE,
    -- 用途固定为 download。
    purpose     TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    expires_at  TEXT NOT NULL,
    -- NULL = 未消费；写入时间后令牌不可再用。
    consumed_at TEXT,

    CHECK (
        typeof(id) = 'text'
        AND length(id) = 32
        AND id NOT GLOB '*[^0-9a-f]*'
    ),
    CHECK (
        typeof(image_id) = 'text'
        AND length(image_id) = 32
        AND image_id NOT GLOB '*[^0-9a-f]*'
    ),
    CHECK (
        typeof(token_hash) = 'text'
        AND length(token_hash) = 64
        AND token_hash NOT GLOB '*[^0-9a-f]*'
    ),
    CHECK (typeof(purpose) = 'text' AND purpose = 'download'),
    CHECK (
        typeof(created_at) = 'text'
        AND length(created_at) BETWEEN 1 AND 64
        AND created_at GLOB '*Z'
    ),
    CHECK (
        typeof(expires_at) = 'text'
        AND length(expires_at) BETWEEN 1 AND 64
        AND expires_at GLOB '*Z'
        AND expires_at > created_at
    ),
    CHECK (
        consumed_at IS NULL
        OR (
            typeof(consumed_at) = 'text'
            AND length(consumed_at) BETWEEN 1 AND 64
            AND consumed_at GLOB '*Z'
            AND consumed_at >= created_at
        )
    ),

    FOREIGN KEY (image_id) REFERENCES images(id) ON DELETE CASCADE
);

-- 过期令牌清理路径。
CREATE INDEX IF NOT EXISTS idx_image_download_tokens_expires_at
    ON image_download_tokens(expires_at);

-- 已消费令牌清理路径。
CREATE INDEX IF NOT EXISTS idx_image_download_tokens_consumed_at
    ON image_download_tokens(consumed_at);

-- 按图片查询路径。
CREATE INDEX IF NOT EXISTS idx_image_download_tokens_image_id
    ON image_download_tokens(image_id);
