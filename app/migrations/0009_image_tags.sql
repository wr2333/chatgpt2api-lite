-- 0009_image_tags.sql — forward-only：图片标签（JSON 数组文本）。
-- 只对 images 增加一列；不改旧列/旧迁移、不新增表、不写业务数据。
-- 取值与数量由应用层校验（SQLite 无法为 ALTER 追加表级 CHECK）。

ALTER TABLE images ADD COLUMN tags TEXT;
