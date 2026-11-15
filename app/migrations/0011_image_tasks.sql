-- 0011_image_tasks.sql — forward-only：异步图片任务（不含 prompt/图片输入）。
-- 只新增表与索引；任务输入只在进程内使用，重启后未完成任务标记失败。

CREATE TABLE IF NOT EXISTS image_tasks (
    id               TEXT PRIMARY KEY NOT NULL,
    key_id           TEXT,
    key_name         TEXT,
    mode             TEXT NOT NULL,
    status           TEXT NOT NULL,
    model            TEXT,
    size             TEXT,
    quality          TEXT,
    response_format  TEXT,
    image_ids        TEXT,
    usage_json       TEXT,
    error_code       TEXT,
    progress         TEXT,
    account_id       TEXT,
    conversation_id  TEXT,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    started_at       TEXT,
    finished_at      TEXT,

    CHECK (length(id) = 32 AND id NOT GLOB '*[^0-9a-f]*'),
    CHECK (mode IN ('generate', 'edit')),
    CHECK (status IN ('queued', 'running', 'success', 'error')),
    CHECK (image_ids IS NULL OR json_valid(image_ids)),
    CHECK (usage_json IS NULL OR json_valid(usage_json)),
    CHECK (account_id IS NULL OR (length(account_id) = 32 AND account_id NOT GLOB '*[^0-9a-f]*')),
    CHECK (error_code IS NULL OR error_code NOT GLOB '*[^a-z0-9_]*')
);

CREATE INDEX IF NOT EXISTS idx_image_tasks_key_created
    ON image_tasks(key_id, created_at);
CREATE INDEX IF NOT EXISTS idx_image_tasks_status
    ON image_tasks(status, created_at);
