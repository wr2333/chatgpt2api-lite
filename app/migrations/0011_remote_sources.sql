-- 0011_remote_sources.sql — forward-only：CPA/Sub2API 持久化来源。
-- 密钥只以 AEAD 密文保存；不保存任何远端账号凭据。

CREATE TABLE IF NOT EXISTS remote_sources (
    id                  TEXT PRIMARY KEY NOT NULL,
    kind                TEXT NOT NULL,
    name                TEXT NOT NULL,
    base_url            TEXT NOT NULL,
    group_id            TEXT,
    secret_key_version  INTEGER NOT NULL,
    secret_nonce        BLOB NOT NULL,
    secret_ciphertext   BLOB NOT NULL,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL,
    last_fetch_at       TEXT,
    last_import_at      TEXT,
    last_status         TEXT,
    last_error          TEXT,

    CHECK (length(id) = 32 AND id NOT GLOB '*[^0-9a-f]*'),
    CHECK (kind IN ('cpa', 'sub2api')),
    CHECK (length(name) BETWEEN 1 AND 64),
    CHECK (length(base_url) BETWEEN 1 AND 512),
    CHECK (group_id IS NULL OR length(group_id) BETWEEN 1 AND 64),
    CHECK (secret_key_version >= 1),
    CHECK (typeof(secret_nonce) = 'blob' AND length(secret_nonce) = 12),
    CHECK (typeof(secret_ciphertext) = 'blob' AND length(secret_ciphertext) >= 16),
    CHECK (last_status IS NULL OR last_status IN ('success', 'error', 'running'))
);

CREATE INDEX IF NOT EXISTS idx_remote_sources_kind
    ON remote_sources(kind, created_at);
