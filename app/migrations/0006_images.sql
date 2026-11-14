-- 0006_images.sql — Phase 5B：媒体结果**元数据**表。
-- forward-only：不修改 0001–0005 的任何对象，不扩展 audit_log.action，
-- 不建 import_sessions，不含 size 列。
-- 安全边界：
--   * 只保存元数据（格式/字节数/摘要/相对路径/时间），**不保存图片内容**；
--   * ``path`` 必须**精确等于** ``images/<id>.<ext>``（``images/`` + 本行 ``id`` + 由
--     ``format`` 决定的扩展名：png→png、jpeg→jpg、webp→webp，与
--     ``app/media/models.EXTENSIONS`` 一致），杜绝绝对路径、``..`` 穿越、多层目录
--     与多余字符；真实文件由 ``app/media/storage.py`` 原子写入并 fsync；
--   * ``account_id`` 可为 NULL：账号删除时 FK ``ON DELETE SET NULL`` **保留**
--     图片记录并置空关联（图片不因账号删除而丢失）；
--   * ``expires_at`` 为 NULL 表示永久；``deleted_at`` 为 NULL 表示未删除；
--   * 时间戳统一为 UTC ISO-8601（由应用写入，SQLite 只做长度与顺序兜底）。
-- 索引覆盖有效图片的过期/账号/删除三类查询路径。

CREATE TABLE IF NOT EXISTS images (
    -- 本地安全 ID：32 位小写十六进制（uuid/随机 hex），也是文件名主体。
    id          TEXT PRIMARY KEY NOT NULL,
    -- 关联账号；NULL = 无关联（账号删除后由 FK SET NULL 保留图片）。
    account_id  TEXT,
    -- 只允许三种真实格式，与存储层魔数匹配结果一致。
    format      TEXT NOT NULL,
    -- 图片字节数（正整数字节数，不是文本长度）。
    bytes       INTEGER NOT NULL,
    -- 图片内容 SHA-256（64 位小写十六进制）；不保存内容本身。
    sha256      TEXT NOT NULL,
    -- 相对媒体根的路径：严格等于 images/<id>.<ext>，ext 由 format 唯一决定。
    path        TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    -- NULL = 永久；否则必须晚于 created_at。
    expires_at  TEXT,
    -- NULL = 未删除；软删除只写时间，文件已在服务层删除。
    deleted_at  TEXT,

    CHECK (
        typeof(id) = 'text'
        AND length(id) = 32
        AND id NOT GLOB '*[^0-9a-f]*'
    ),
    CHECK (
        account_id IS NULL
        OR (
            typeof(account_id) = 'text'
            AND length(account_id) = 32
            AND account_id NOT GLOB '*[^0-9a-f]*'
        )
    ),
    CHECK (
        typeof(format) = 'text'
        AND format IN ('png', 'jpeg', 'webp')
    ),
    CHECK (typeof(bytes) = 'integer' AND bytes > 0),
    CHECK (
        typeof(sha256) = 'text'
        AND length(sha256) = 64
        AND sha256 NOT GLOB '*[^0-9a-f]*'
    ),
    -- 路径与 id/format 逐字节绑定：拒绝多层目录、额外字符与扩展名失配。
    CHECK (
        typeof(path) = 'text'
        AND path = 'images/' || id ||
            CASE format WHEN 'jpeg' THEN '.jpg' ELSE '.' || format END
    ),
    CHECK (typeof(created_at) = 'text' AND length(created_at) BETWEEN 1 AND 64),
    CHECK (
        expires_at IS NULL
        OR (
            typeof(expires_at) = 'text'
            AND length(expires_at) BETWEEN 1 AND 64
            AND expires_at > created_at
        )
    ),
    CHECK (
        deleted_at IS NULL
        OR (
            typeof(deleted_at) = 'text'
            AND length(deleted_at) BETWEEN 1 AND 64
            AND deleted_at >= created_at
        )
    ),

    FOREIGN KEY (account_id) REFERENCES accounts(id) ON DELETE SET NULL
);

-- 到期清理路径（只看未删除的有效图片）。
CREATE INDEX IF NOT EXISTS idx_images_expires_at
    ON images(expires_at)
    WHERE expires_at IS NOT NULL AND deleted_at IS NULL;

-- 账号维度查询（账号删除保留图片，便于按账号追溯）。
CREATE INDEX IF NOT EXISTS idx_images_account_id
    ON images(account_id);

-- 软删除状态查询（管理面在 Phase 5C，本索引只为有效图片过滤）。
CREATE INDEX IF NOT EXISTS idx_images_deleted_at
    ON images(deleted_at);
