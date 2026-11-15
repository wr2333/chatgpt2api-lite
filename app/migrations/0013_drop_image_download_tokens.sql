-- 0013_drop_image_download_tokens.sql — forward-only：删除已停用的一次性下载令牌表。
-- 新库不会创建该表；旧库在此迁移中删除。迁移版本 0007 已退役，由 migrate.py 识别。

DROP TABLE IF EXISTS image_download_tokens;
