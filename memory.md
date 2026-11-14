# memory

## 当前基线
- 项目为 Debian 12 / Docker Compose 下的安全、可审查、可部署框架（Python 3.12、标准库 unittest）；框架必要功能已收尾。
- 已实现：启动/readiness、单管理员/会话/CSRF/API Key、已有账号管理、管理员主动上传的受限账号导入、运行参数、媒体存储/签名读取/图片库、离线备份恢复 `python -m app.backup`、Compose/Caddy/`RUNBOOK.md`、CI 非发布 multiarch 门禁。
- 管理面 23 条路由（含导入 4 条：`GET/POST /admin/accounts/import`、`/confirm`、`/cancel`，无 GET 预览路由）；对外 `/v1` 3 条；公网媒体读取仅 `GET /media/images/{image_id}`。
- `/v1` 生成/编辑在无真实 adapter 时固定 `503 upstream_not_configured`，绝不伪造图片。

## 已定决策
- 导入只接受管理员经 HTTP 上传到受限暂存（8 MiB/32 MiB/TTL 1 小时）；不读、不列、不解析凭据样本目录；不新增迁移/依赖/后台任务/公开 API/下载导出。
- 备份 = SQLite 一致性副本 + media（排除 `media/tmp`）+ manifest，不含 secrets/初始密码/环境变量；恢复仅在停机维护态、强制 `--confirm`、覆盖前建回滚快照。迁移前快照是 RUNBOOK 手工停机步骤，bootstrap 不自动备份。
- 不引入定时后台任务：媒体/暂存清理只在启动一次 + 每次写入/暂存前被动执行。
- CI 只做门禁与 `push: false` multiarch 构建验证，不等于真实发布；全量 unittest 只在 CI 运行。
- 禁止真实上游/浏览器自动化/验证码/MFA/OAuth token exchange/代理规避/真实凭据读取（F1–F16 不变）。

## 外部验证（不是待开发功能）
- GitHub CI 首次远端运行；真实 arm64；Docker/Debian/POSIX 权限与 `O_NOFOLLOW`；Caddy/HTTPS 与真实浏览器；本机缺 fastapi/httpx/cryptography，HTTP 流程与真实 AES-GCM 未实测。

## 边界内不实现 / 非必要
- 边界内不实现：F1–F16（真实 adapter、真实凭据读取、浏览器自动化、验证码/MFA、token exchange、网络规避、命名卷删除等），不写替代方案。
- 非必要、未纳入待办：导入历史/重算/导出、凭据编辑/读取/解密、图片恢复/缩略图/时间筛选、定时清理/云备份/自动保留、registry 发布、CI 文案或 action SHA 优化。

## 下一切片
- 必要开发 = 无；等待 Master 指定。

## 最新定向验证
- 账号导入切片：`python -m unittest tests.test_imports_service tests.test_imports_staging tests.test_imports_adapters tests.test_admin_import_routes tests.test_admin_routes tests.test_admin_package tests.test_app` = `Ran 226 tests, OK (skipped=36)`；`bash scripts/verify-phase0.sh` = `PHASE0-STATIC-CHECKS: PASS`；`git diff --check` 仅 CRLF warning。
- 本次为纯文档切片，未运行测试；上述定向结果沿用，skip 不记作通过。
