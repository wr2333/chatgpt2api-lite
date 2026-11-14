# memory

## 当前基线
- 项目为 Debian 12 / Docker Compose 下的安全、可审查框架（Python 3.12、标准库 unittest）。
- 已实现：单管理员后台、API Key、账号管理（列表/启用/禁用/删除）、**账号导入后台入口（上传→受限暂存→无凭据预览→CSRF+一次性令牌整批入库→取消即删暂存）**、运行参数、媒体存储/签名读取、图片库、离线维护命令 `python -m app.backup`。
- 管理面白名单 23 条（19 + 导入 4 条）；`/admin/accounts/import` 只有 GET/POST、`/confirm`、`/cancel`，无 GET 预览路由。
- `/v1` 图片生成与编辑在无真实 adapter 时诚实返回 503，不伪造图片。

## 已定决策
- 导入只用管理员经 HTTP 上传到 `<media_tmp_dir>/imports` 的受限暂存（8 MiB/32 MiB/TTL 1 小时），不读、不列、不解析凭据样本目录；不新增迁移/表/依赖/后台任务/`import_sessions`/公开 API/下载导出。
- 导入只开既有 6 种 ImportKind 与既有 ParseMode 白名单（auto/cpa/sub2api/generic_json），不按文件名猜格式、不新增 alias；预览后整批导入全部 valid，不提供逐项勾选。
- 令牌/`staged_id` 只作为受控表单隐藏字段，不入 URL/日志/普通文本；页面只渲染安全计数与固定中文标签，不显示新账号 ID、凭据、邮箱、原始 JSON、原始文件名或真实暂存路径。
- 备份只含 SQLite 一致性副本、media（排除 `media/tmp`）、固定 manifest；不含 secrets/初始密码/环境变量/凭据样本。
- 恢复仅在停机维护态执行；代码回滚与数据恢复不能互相替代。
- CI 只做门禁与 `push: false` multiarch 构建验证，不等于真实发布；全量 unittest 只在 CI 运行。
- 禁止真实上游/浏览器自动化/验证码/MFA/代理规避/真实凭据读取。

## 当前阻塞 / 未验证
- 真实图片 adapter、真实 OAuth、真实上游/网络刷新、凭据编辑/读取/解密、导入历史/重算/导出仍未实现。
- 本机缺 fastapi/httpx/cryptography：导入与管理面 HTTP 流程 36 个用例 skip，不记作通过。
- 本机无 Docker/registry：未实测 Docker 构建、推送、真实 arm64 运行；CI 尚未在 GitHub 上实际运行。
- 本机 Windows 未验证：POSIX 权限、符号链接/`O_NOFOLLOW`、Docker/Caddy/HTTPS、真实 AES。

## 下一切片与最新验证
- 本批次（账号导入后台入口 S1–S4）已完成，等待 Master 指定下一有限批次；不自动扩展。
- 最新定向验证：`python -m compileall -q` 相关文件 OK；`python -m unittest tests.test_imports_service tests.test_imports_staging tests.test_imports_adapters tests.test_admin_import_routes tests.test_admin_routes tests.test_admin_package tests.test_app` = `Ran 226 tests, OK (skipped=36)`；`bash scripts/verify-phase0.sh` = `PHASE0-STATIC-CHECKS: PASS`；`git diff --check` 仅 CRLF warning。
- 最近一次全量属于前一切片，不将其当作本切片验证。
