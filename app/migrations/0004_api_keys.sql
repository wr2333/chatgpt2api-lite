-- 0004_api_keys.sql — Phase 4A 首个切片：API Key 安全持久化。
-- forward-only：不修改 0001/0002/0003 的历史文件，只新增对象；不写入业务数据。
-- 安全边界：
--   * **绝不保存任何明文 API Key**，只保存域隔离 sealed_digest（64 hex）；
--   * `prefix` 只是固定长度的安全展示前缀，永远不足以用于鉴权；
--   * 名称只用于管理面展示，不进入审计/日志/异常；
--   * 时间戳统一为 UTC ISO-8601（由应用写入，SQLite 只做长度/顺序兜底）。
-- 审计：本迁移同时以“建新表 → 复制旧行 → 删旧表 → 重命名 → 重建索引”
-- 的方式安全扩展 `audit_log.action` 白名单（SQLite 不支持修改 CHECK），
-- 旧行、AUTOINCREMENT 序列与索引均保留；旧动作仍全部合法。

CREATE TABLE IF NOT EXISTS api_keys (
    -- 本地安全 ID：32 位小写十六进制 UUID（uuid4().hex）。
    id           TEXT PRIMARY KEY NOT NULL,
    -- API Key 的域隔离 HMAC-SHA256（64 hex）；明文永不入库。
    key_hash     TEXT NOT NULL,
    -- 固定长度展示前缀（`sk-lite-` + 4 位随机；不能用于鉴权）。
    prefix       TEXT NOT NULL,
    -- 管理面名称：1..64 UTF-8 字节，禁止控制字符（含 NUL）。
    name         TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    -- NULL = 从未成功验证；有效验证按固定间隔节流更新。
    last_used_at TEXT,
    -- NULL = 未吊销；非 NULL 后不再接受验证。
    revoked_at   TEXT,

    CHECK (
        typeof(id) = 'text'
        AND length(id) = 32
        AND id NOT GLOB '*[^0-9a-f]*'
    ),
    CHECK (
        typeof(key_hash) = 'text'
        AND length(key_hash) = 64
        AND key_hash NOT GLOB '*[^0-9a-f]*'
    ),
    CHECK (
        typeof(prefix) = 'text'
        AND length(prefix) = 12
        AND prefix GLOB 'sk-lite-[A-Za-z0-9_-][A-Za-z0-9_-][A-Za-z0-9_-][A-Za-z0-9_-]'
    ),
    CHECK (
        typeof(name) = 'text'
        AND length(CAST(name AS BLOB)) BETWEEN 1 AND 64
        AND instr(CAST(name AS BLOB), x'00') = 0
        AND name NOT GLOB ('*[' || char(1) || '-' || char(31) || char(127) || ']*')
    ),
    CHECK (
        typeof(created_at) = 'text'
        AND length(created_at) BETWEEN 1 AND 64
    ),
    CHECK (
        last_used_at IS NULL
        OR (
            typeof(last_used_at) = 'text'
            AND length(last_used_at) BETWEEN 1 AND 64
            AND last_used_at >= created_at
        )
    ),
    CHECK (
        revoked_at IS NULL
        OR (
            typeof(revoked_at) = 'text'
            AND length(revoked_at) BETWEEN 1 AND 64
            AND revoked_at >= created_at
        )
    )
);

-- 等值查表（hash 唯一）；同一密钥不可能重复登记。
CREATE UNIQUE INDEX IF NOT EXISTS idx_api_keys_key_hash_unique
    ON api_keys(key_hash);

-- 管理面按创建时间倒序列出。
CREATE INDEX IF NOT EXISTS idx_api_keys_created_at
    ON api_keys(created_at);

-- 吊销状态筛选。
CREATE INDEX IF NOT EXISTS idx_api_keys_revoked_at
    ON api_keys(revoked_at);

-- ---------------------------------------------------------------------------
-- 安全扩展 audit_log.action CHECK（forward-only 表重建，保留旧数据与索引）。
-- ---------------------------------------------------------------------------
CREATE TABLE audit_log_new (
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
            'account.delete',
            'api_key.create',
            'api_key.revoke'
        )
    ),
    -- 仅本地 UUID；不记录 name / token / hash / prefix / cipher / 请求体 / 错误原因
    CHECK (
        target_ref IS NULL
        OR (length(target_ref) = 32 AND target_ref NOT GLOB '*[^0-9a-f]*')
    ),
    CHECK (ip IS NULL OR length(ip) BETWEEN 1 AND 45)
);

-- 复制全部历史审计行（含 id，保持 AUTOINCREMENT 序列与留痕不变）。
INSERT INTO audit_log_new (id, actor, action, target_ref, ip, created_at)
SELECT id, actor, action, target_ref, ip, created_at FROM audit_log;

-- 即使历史最大 id 已被删除，也保留原序列（AUTOINCREMENT 不复用旧 id）。
-- 新表尚无 sqlite_sequence 行时先补建，再取两表序列的较大值。
INSERT INTO sqlite_sequence (name, seq)
SELECT 'audit_log_new', seq
FROM sqlite_sequence
WHERE name = 'audit_log'
  AND NOT EXISTS (
      SELECT 1 FROM sqlite_sequence WHERE name = 'audit_log_new'
  );
UPDATE sqlite_sequence
SET seq = MAX(
    seq,
    COALESCE((SELECT seq FROM sqlite_sequence WHERE name = 'audit_log'), seq)
)
WHERE name = 'audit_log_new';

DROP TABLE audit_log;
ALTER TABLE audit_log_new RENAME TO audit_log;

CREATE INDEX idx_audit_log_created_at
    ON audit_log(created_at);
CREATE INDEX idx_audit_log_target_ref
    ON audit_log(target_ref, created_at);
