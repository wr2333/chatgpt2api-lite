# chatgpt2api-lite 实施计划（冻结框架规范）

> 当前说明：Docker 部署已移除，当前仅 GitHub Actions 单文件程序 + Debian screen；以下历史记录保留历史口径。

> 状态：**v1.65（当前版本；v1.62 = 简洁化删除多余防御/兜底：下载令牌、签名 URL、自动腾空间、孤儿清理、登录锁定、任务续轮询、prompt 恢复、urllib 兜底、远端硬上限等；初始 admin/admin、改密可改用户名、导入页合并文本/OAuth/密码登录；全量 `Ran 1191 tests, OK (skipped=16)`）**
> v1.57 变更（**当前基线；账号导入后台入口 S1–S4 已实施，定向验证、未跑全量；2026-11-14**）：①管理面精确新增 4 条路由（`GET /admin/accounts/import`、`POST /admin/accounts/import`、`POST /admin/accounts/import/confirm`、`POST /admin/accounts/import/cancel`），白名单 19→23；**不新增** GET 预览路由、迁移、表、依赖、后台任务、`import_sessions`、公开 API、下载/导出；不改 `app/main.py` router 结构与 `app/imports` 核心行为。②S1 上传：`kind`/`mode`/`upload`/`csrf` 均为可选默认参数（缺字段由路由固定 400，不交给框架 422 回显输入），kind/mode 只接受既有 `ImportKind`/`ParseMode` 白名单（不按文件名猜格式、不新增 alias），文件流**只**交给现有 `LocalImportStaging(paths.media_tmp_dir)`（8 MiB 单文件 / 32 MiB 总量 / TTL 1 小时），路由自身不 `read`/不打印 bytes/不落盘到项目目录；暂存读写/解析/预览失败统一固定 400「请求无效」。③S2 预览：上传 POST 直接渲染 `no-store` 预览页（不持久化会话），只显示格式/模式/合计/可导入/重复/无效计数与固定中文原因标签；`confirmation_token` 与 opaque `staged_id` 只作为受控表单 hidden input，不进入 query/日志/普通文本；`preview.valid == 0` 时只保留取消、不显示确认提交。④S3 确认：非 GET CSRF → `must_change` 门禁 → 严格校验 staged_id（32 位小写十六进制）与令牌（64 位小写十六进制）及 kind/mode → 重新 `prepare_staged` → `confirm_staged(prepared, confirmation_token=token)`，**不传** `selected`（整批导入全部 valid，无逐项勾选）；令牌/绑定/过期/新重复/暂存删除/写入失败按现有固定安全错误映射为固定 400；成功只显示安全计数（created/跳过重复/跳过无效），不显示新账号 ID。⑤S4 取消：重新 `prepare_staged` 后 `cancel_staged(prepared, confirmation_token=token)`，只有绑定令牌通过才删除暂存；成功 303 回固定 `/admin/accounts`，失败固定 400；TTL 与 bootstrap purge 仍为兜底。⑥沿用 `_services`/`_paths`/`_open_cipher`/`_html`/`_fixed`/`_redirect`/`_slide_session` 与既有认证/CSRF/安全头/滑动语义，构造 `ImportService(AccountService, FieldCipher, DEFAULT_LIMITS, LocalImportStaging(...))`，连接、cipher、staging、token 均**不进** `app.state`；新增模板 `app/templates/admin_import.html`（上传/预览/完成共用，无 `|safe`、无内联 JS、无网络/凭据/样本目录字样），`admin_accounts.html` 仅增加唯一导入入口。⑦`scripts/verify-phase0.sh` 同步 23 条白名单与导入静态断言（含模板骨架文件）；`tests/test_admin_routes.py`、`tests/test_admin_package.py`、`tests/test_app.py` 仅同步精确路由白名单/计数；新增 `tests/test_admin_import_routes.py`（源码静态契约、模板渲染、无 FastAPI 的服务层暂存→预览→确认/取消流程、HTTP 流程）。本机缺 fastapi/httpx 时 HTTP 用例如实 skip，不记作通过。⑧定向验证（**未跑全量**）：`python -m compileall -q` 相关文件 OK；`python -m unittest tests.test_imports_service tests.test_imports_staging tests.test_imports_adapters tests.test_admin_import_routes tests.test_admin_routes tests.test_admin_package tests.test_app` = **Ran 226 tests, OK (skipped=36)**（36 skip：本机缺 fastapi/httpx 的 HTTP 流程等，不记作通过）；`bash scripts/verify-phase0.sh` = `PHASE0-STATIC-CHECKS: PASS`；`git diff --check` 无输出（仅 CRLF warning）。⑨仍未实现：真实 OAuth、真实上游/网络刷新、凭据编辑/读取/解密、导入历史/重算、导入下载导出；未访问或列出凭据样本目录，无网络/Docker/依赖安装。
> v1.56 变更（**当前基线；CI 与发布基础 S1–S3 已实施，定向验证、未跑全量、未提交、未做真实发布；2026-11-14**）：①S1 新增**唯一** workflow `.github/workflows/ci.yml`：触发 `pull_request` 与 `push` 到 `main`，Python 3.12，按 `pyproject.toml` 的 `dev` extra 安装（`pip install -e ".[dev]"`），依次运行 `bash scripts/verify-phase0.sh`、`python -m compileall -q app tests`、`python -m unittest discover -s tests -t .`；`permissions: contents: read`；不使用 `pull_request_target`、不读取 secrets、无 `continue-on-error`（失败即失败）。②S2 固定版本构建契约：新增 `tests/test_build_pins.py` 静态断言 —— Dockerfile 基础镜像必须为明确 version tag（实际 `python:3.12-slim-bookworm`）且非 `latest`/非浮动；compose app 默认 tag `0.1.0` 与 Caddy `2.8.4-alpine` 非 `latest`；`.env.example` 固定 `APP_IMAGE_TAG=0.1.0`；workflow 构建 tag 为 commit SHA 形式；`.dockerignore` 继续排除 `accountFile/`/`.env`/`.env.*`/`tests/`/`.github/`/`.git/`/`data/`。③S3 multiarch：workflow 使用官方 `docker/setup-qemu-action@v3` + `docker/setup-buildx-action@v3` + `docker/build-push-action@v6`，`platforms: linux/amd64,linux/arm64`，`push: false`（仅构建验证），tag `chatgpt2api-lite-app:sha-${{ github.sha }}`；**无** registry 登录、`docker push`、发布 secret 或自动发布步骤。④`scripts/verify-phase0.sh` 新增“CI 与构建静态约束”段（唯一 workflow、触发分支、Python 版本、dev extra、三条门禁命令、最小权限、无 secrets/`pull_request_target`、QEMU/buildx/构建 action、平台矩阵、`push: false`、无 login/push/发布、Dockerfile/compose/`.dockerignore` 固定 tag、RUNBOOK 说明），**未新增第二套静态脚本**。⑤`RUNBOOK.md` 新增 §7：CI 只做门禁与**非发布** multiarch 构建验证、不等于真实发布；本机与仓库未实测 Docker 构建/registry/真实 arm64；本机不跑全量、全量只在 CI；并说明在 GitHub Actions 查看 `verify`/`multiarch` 两个 job。⑥未改 `Dockerfile` 运行逻辑、`compose.yaml` 拓扑、entrypoint、`scripts/ops.sh`、迁移、`pyproject.toml` 依赖与任何生产凭据；**未写入任何 registry 地址或镜像 digest**；未执行 Docker/网络/依赖安装，未访问 `accountFile/`。⑦定向验证（**未运行全量**；全量只在 CI 配置，不在本机执行）：`python -m unittest tests.test_build_pins tests.test_deploy_docs` = **Ran 64 tests, OK**；`python -m compileall -q tests/test_build_pins.py` OK；`bash scripts/verify-phase0.sh` = `PHASE0-STATIC-CHECKS: PASS`（446 项 ok）；`git diff --check` 仅 CRLF warning。⑧F1–F16 事实不变（未新增/删减条目，不写替代或发布路线）；三份文档同步：计划 v1.56 / 边界 v2.38 / memory 同步。
> v1.55 变更（**上一版本基线；部署运维收口 S1–S3 已实施，定向验证、未跑全量、未提交；2026-11-14**）：①S1 新增 `RUNBOOK.md`（中文、可执行）与 `scripts/ops.sh`（POSIX `/bin/sh` 薄包装；固定子命令 `readiness` / `backup-create` / `backup-verify <snapshot>` / `backup-restore <snapshot> --confirm`；快照名单段形态校验、`--confirm` 门禁、退出码 0/1/2 透传、无动态求值/无 `eval`/无卷删除/不自动启停 app；`OPS_DRY_RUN=1` 只打印固定命令）——**不新增 HTTP 路由、迁移、依赖或 maintenance service**。②S2 RUNBOOK 串联启动/就绪、停机静止点快照、固定 tag 升级、启动后 `readiness`、失败回滚；明确代码回滚≠数据恢复、restore 只支持当前 schema、DB 与媒体非跨资源崩溃原子、快照之后的写入会在恢复后丢失、密钥卷必须单独安全备份；声明 Docker/Debian/HTTPS 未实测。③S3 只扩展现有 `scripts/verify-phase0.sh`（不新增第二个静态入口）：`/data` 卷布局与 `Paths` 一致、固定镜像 tag（禁 latest）、`no-new-privileges`、日志轮转、app 不发布宿主端口、backup 卷、Caddy/app 网络边界、RUNBOOK/ops 安全关键字与 shebang/可执行位；新增 `tests/test_deploy_docs.py` 静态+行为契约（只在 `OPS_DRY_RUN=1` 或非法参数路径验证，不触 Docker）。④定向验证（未跑全量）：`python -m unittest tests.test_deploy_docs tests.test_backup_cli tests.test_readiness` = `Ran 51 tests, OK (skipped=2)`；`python -m compileall -q tests/test_deploy_docs.py` OK；`bash scripts/verify-phase0.sh` = `PHASE0-STATIC-CHECKS: PASS`；`git diff --check` 无输出。⑤未验证：真实容器停机恢复演练、真实 Docker/Linux/HTTPS、`docker compose run` 退出码透传（本机无 Docker）、ops.sh 非 dry-run 路径。⑥F1–F16 事实不变（F16 仍不提供具名卷删除；RUNBOOK/ops 也不提供）。
> v1.54 变更（**上一版本基线；离线备份/恢复维护命令切片已实施，定向验证、未跑全量；2026-11-14**）：①新增维护包 `app/backup`（`models`/`layout`/`service`/`cli`/`__main__`）与 `python -m app.backup {create | verify <snapshot> | restore <snapshot> --confirm}`；**无新增 HTTP 路由、迁移或第三方依赖**。②快照只含：SQLite **一致性副本**（标准库 `sqlite3` backup API，不复制 WAL 主文件）、`media/**`（**排除 `media/tmp`**）与 `manifest.json`（固定字段：格式版本、当前 schema 版本、创建时间、数据库/媒体相对路径、大小、SHA-256；未知字段/重复键/错误类型 fail-closed）。**不含** secrets、初始密码文件、环境变量与任何凭据样本；只支持当前 schema/当前布局，不做跨版本迁移/云备份/定时任务/保留策略。③`restore` 只面向停机维护态：命令输出固定维护前置说明并强制 `--confirm`；在 `Paths.backup_dir` 内暂存并再次校验 manifest/路径/类型/大小/SHA-256，覆盖前创建 `rollback-*` 回滚快照，失败尽力回滚；数据库与媒体是两个资源，不声称跨资源崩溃原子。④快照/暂存路径全部限制在 `Paths.backup_dir` 下（严格单段名 + lstat 拒绝绝对路径/`..`/符号链接/非普通文件），目录 0700、文件 0600、媒体目标 0750。⑤`pyproject.toml` 仅新增 `app.backup` 包声明；`scripts/verify-phase0.sh` 增加备份包静态断言。⑥定向验证（未跑全量）：`python -m compileall -q app/backup tests/test_backup_*.py` OK；`python -m unittest tests.test_backup_manifest tests.test_backup_service tests.test_backup_cli tests.test_backup_package` = `Ran 67 tests, OK (skipped=5)`（5 skip = 本机 Windows 无符号链接创建权限 4 项 + POSIX 权限位 1 项；符号链接拒绝分支另用合成 stat 覆盖）；`bash scripts/verify-phase0.sh` = `PHASE0-STATIC-CHECKS: PASS`。⑦未验证：真实容器内停机恢复流程、POSIX 真实权限位与真实符号链接拒绝、跨资源崩溃原子性（明确不承诺）。v1.53 起降为上一版本条目。
> v1.53 变更（**当前基线；Phase 5C 提交后文档基线校正（只改三份文档；无代码/测试/配置改变）；2026-11-14**）：①**基线校正**：Phase 5C 已提交推送 `eb3a814 feat: add secure image library management`，HEAD 与 `origin/main` 一致（只读核对 `git rev-parse HEAD` 与 `git rev-parse origin/main` 同为 `eb3a814a4d8e0122b8289eb7c0f14f63205c16b1`）；代码基线由 `c83427f`+`76efaca` 更新为 `eb3a814`，前序 Phase 5B 为 `c83427f feat: add secure media storage and delivery` + `76efaca test: update media router package assertions`、Phase 5A 为 `d6c67a8 feat: add persistent runtime settings`；v1.52/v2.34 由此降为**提交前最终验证快照**（其唯一最终全量与其余事实全部沿用）。②**移除过时状态**：不再保留“Phase 5C 待统一提交/工作树未提交”的当前表述；本文不记录工作树改动计数。③**功能/边界/证据不变**：`Ran 1088 tests, OK (skipped=80)`（1008 个未跳过测试通过，80 skip 不记作通过、不得表述为 1088 全数通过）、`compileall` OK、`verify-phase0.sh` PASS、`git diff --check` clean（仅 CRLF warning）；F12 = 5B + 5C 均已实现（真实 adapter/真实生成仍无）、F13 图片库扩展已实现、F11 不变、F1–F16 其余不变；未验证项保持：HTTP TestClient、POSIX/`O_NOFOLLOW`、真实 HTTPS/浏览器、Docker/Caddy、AES 运行时。④**无代码/测试/配置改变**：只改 `IMPLEMENTATION_PLAN.md`、`COMPLIANCE_BOUNDARIES.md`、`memory.md`；不追加新功能/待办/替代路线；未访问 `accountFile/`，无网络/Docker/git 写操作、未运行测试。⑤三份文档同步：计划 v1.53 / 边界 v2.35 / memory 同步。⑥历史条目中的“当前事实/当前基线”类标注均为其记录时点口径，一律以计划 v1.53 / 边界 v2.35 为准。
> v1.52 变更（**历史快照（提交前最终验证快照，v1.53 起被取代）；Phase 5C 唯一最终全量已通过（最终复验）；2026-11-14**）：①**最终全量事实（已授权、唯一一次）**：`python -m compileall -q app tests` OK；`python -m unittest discover -s tests -t .` = **`Ran 1088 tests, OK (skipped=80)`**（**1008 个未跳过测试通过**，failures/errors=0；80 skip = 本机缺 `fastapi`/`httpx` 的 TestClient 流程与 POSIX/`O_NOFOLLOW` 等，不记作通过，不得表述为 1088 全数通过）；`bash scripts/verify-phase0.sh` = `PHASE0-STATIC-CHECKS: PASS`；`git diff --check` clean（仅 CRLF warning）。②**首次失败如实记录**：首次全量 `Ran 1088 tests, FAILED (failures=4)`，失败**仅为** 4 个迁移版本期望遗漏；仅改 `tests/test_api_keys_migration.py` 与 `tests/test_readiness.py`，定向 `Ran 55 tests, OK (skipped=2)`（53 个未跳过通过），未改应用代码/迁移/脚本，随后完成同一切片复验。③**唯一性**：该全量是 Phase 5C 切片的唯一最终全量，后续局部修复只跑定向；v1.51/v2.33 为最终验证前快照（记录实施/收口、首次失败后的迁移期望修复与复验），v1.47–v1.50 的定向数字不与本次相加。④**功能边界不变**：F12 = Phase 5B + Phase 5C 均已实现（真实 adapter 与真实生成仍无）、F13 图片库扩展已实现、F11 不变；图片生成/编辑仍固定 `503 upstream_not_configured`；未验证项保持：HTTP TestClient、POSIX/`O_NOFOLLOW`、真实 HTTPS、Docker/Caddy、AES 运行时等。⑤**状态（提交前时点口径）**：记录时 Phase 5C 改动尚未提交，故当时停下供 Master 压缩上下文；现已随 `eb3a814` 提交推送，本句不代表当前状态；不追加新待办/功能/替代路线。⑥三份文档同步：计划 v1.52 / 边界 v2.34 / memory 同步；只改三份文档，未访问 `accountFile/`，无网络/Docker/git 写操作。⑦历史条目中的“当前事实/当前基线”类标注均为其记录时点口径，一律以计划 v1.53 / 边界 v2.35 为准。
> v1.51 变更（**历史快照（最终验证前快照，v1.52 起被取代）；Phase 5C 最终全量复验记录（含首次失败与迁移期望修复）；2026-11-14**）：①**唯一最终全量（已授权）**：Phase 5C 跨 `0007_image_download_tokens.sql` 迁移、bootstrap 令牌清理、logging 脱敏、admin routes、templates 与 static 白名单。首次跑完全量 `python -m unittest discover -s tests -t .` = **Ran 1088 tests, FAILED (failures=4)**，失败**仅为** 4 个迁移版本期望遗漏。②**仅修测试**：只改 `tests/test_api_keys_migration.py` 与 `tests/test_readiness.py` 的迁移版本期望，未改应用代码/迁移/脚本；定向 `python -m unittest tests.test_api_keys_migration tests.test_readiness` = `Ran 55 tests, OK (skipped=2)`（53 个未跳过通过）。③**同一切片完成复验**：`python -m compileall -q app tests` OK；`python -m unittest discover -s tests -t .` = **Ran 1088 tests, OK (skipped=80)**（**1008 个未跳过测试通过**，不得表述为 1088 全数通过；80 skip = 本机缺 `fastapi`/`httpx` 的 TestClient 流程与 POSIX/`O_NOFOLLOW` 等，不记作通过）；`bash scripts/verify-phase0.sh` = `PHASE0-STATIC-CHECKS: PASS`；`git diff --check` clean（仅 CRLF warning）。④该全量是 Phase 5C 的**唯一**最终全量，后续局部修复只跑定向；v1.50/v2.32 为最终全量前收口快照，v1.47–v1.49 的定向数字不与本次相加。⑤**功能边界不变**：F12 = Phase 5B 媒体存储/签名读取 + Phase 5C 图片库/一次性下载令牌/单删与批量软删除均已实现（真实 adapter 与真实生图仍无）；F13 图片库扩展已实现；F11 不变；图片生成/编辑仍固定 `503 upstream_not_configured`；未验证项保持（HTTP TestClient、POSIX/`O_NOFOLLOW`、真实 HTTPS、Docker/Caddy、AES 运行时等）。⑥**状态（记录时点口径）**：当时 Phase 5C 尚未提交；现已被 v1.52/v1.53 取代，Phase 5C 已随 `eb3a814` 提交推送；当时下步为停下供 Master 压缩上下文；无替代/人工/重评路线。⑦三份文档同步：计划 v1.51 / 边界 v2.33 / memory 同步；§6.2 `/admin/images` 页面规范按实际校正（只实现 `state`/`format`/`page`，默认只 `active`；时间范围筛选与保留状态筛选明确标注仍未实现，版本不变、非新增功能）；未访问 `accountFile/`，无网络/Docker/git 写操作。
> v1.50 变更（**历史收口快照（v1.51 起被取代）；Phase 5C 最终全量前局部质量/文档收口；2026-11-14**）：①**错误分流**：`images_page` 不再把 `(MediaStorageError, ValidationError)` 合并为固定 400——`ValidationError`（非法页码）仍固定 400；`MediaStorageError` 交给既有的 `_media_error_response(exc)`，`invalid_input`→400、`not_found`→404、其它（含 `db_failed`）→500，响应体只含固定文案，不回显 `code`/SQL/路径/输入。②**渲染上下文**：`_render_images` 新增安全布尔 `has_selectable_images`，仅当列表项状态为 `active`/`expired` 时为真；`admin_images.html` 仅在其为真时渲染「批量删除」submit 按钮。deleted-only 页面无可见提交按钮，但 batch 表单（固定 `action` + `csrf`）与勾选框 `form` 归属保持不变。③**测试**：`tests/test_admin_routes.py` 新增静态断言（错误分流与按钮门控）、Jinja2 真渲染用例（active/expired/active+expired 有提交按钮；仅 deleted 无）与 fastapi 可用时执行的分流 HTTP 用例（400/404/500，且响应不含内部细节；本机缺 `fastapi`/`httpx` 时如实 skip）。④**文档事实校正**：三份文档当前记录把旧错误迁移名（漏写 `image_` 的 0007 文件名）统一为实际的 `0007_image_download_tokens.sql`，令牌表索引统一记为 expires/consumed/image 三项（含标为历史快照的记录）。⑤**未变**：F 条目事实与既有测试证据不变；无迁移/公开媒体路由/`main.py`/`pyproject.toml`/`scripts`/`bootstrap` 改动；无替代/人工/重评路线。⑥定向验证（未跑全量）：`python -m compileall -q app/admin tests/test_admin_routes.py` OK；`python -m unittest tests.test_logging tests.test_media_service tests.test_admin_routes tests.test_admin_package tests.test_media_package` = `Ran 172 tests, OK (skipped=22)`（22 skip = 本机缺 `fastapi`/`httpx` 的 TestClient 流程，不记作通过）；`bash scripts/verify-phase0.sh` = `PHASE0-STATIC-CHECKS: PASS`；`git diff --check` 无输出（仅 CRLF warning）。未提交、无网络/Docker/git 写操作、未访问 `accountFile/`；边界升 v2.32、memory 同步。
> v1.49 变更（**历史收口快照（v1.50 起被取代）；Phase 5C 收口文档/UI 一致性修复；2026-11-14**）：①**模板**：`app/templates/admin_images.html` 的批量勾选框只对 `active`/`expired` 渲染，`deleted` 行不渲染 checkbox，也没有预览/下载/删除按钮；批量表单（固定 `action="/admin/images/batch-delete"` + `csrf` + `form="batch-delete-form"` 归属）保持合法，active/expired 可勾选并按既有双步逻辑处理。②**测试**：`tests/test_admin_routes.py` 更新状态门控静态断言（勾选框条件块）并新增 Jinja2 渲染用例（active/expired/deleted 三行，deleted 行无 checkbox、无按钮、无链接），未改任何路由/令牌/服务行为。③**文档事实校正**：三份文档的当前状态/Phase 5/待办不再写 Phase 5C“已批准未实施”——图片库列表、一次性下载令牌、单删与批量软删除均按 v1.47 已实施；历史记录（v1.46/v2.28 及更早）标注为历史快照。④**5C 剩余未实施项（仅此）**：重算历史、删除/批量删除后的恢复、真实生图与真实 adapter（无运行时图片产物）。⑤定向验证（未跑全量）：`python -m compileall -q app/logging.py app/media app/admin tests/test_logging.py tests/test_media_service.py tests/test_admin_routes.py tests/test_admin_package.py tests/test_media_package.py` OK；`python -m unittest tests.test_logging tests.test_media_service tests.test_admin_routes tests.test_admin_package tests.test_media_package` = `Ran 168 tests, OK (skipped=21)`（21 skip = 本机缺 `fastapi`/`httpx` 的 TestClient 流程，不记作通过）；`bash scripts/verify-phase0.sh` = `PHASE0-STATIC-CHECKS: PASS`；`git diff --check` 无输出（仅 CRLF warning）。⑥无迁移/公开媒体路由/`main.py`/`pyproject.toml`/`scripts`/`bootstrap` 改动，未提交、无网络/Docker/git 写操作、未访问 `accountFile/`；边界升 v2.31、memory 同步。
> v1.48 变更（**历史收口快照（v1.49 起被取代）；Phase 5C 复审安全/事实/UX 修复；2026-11-14**）：①**日志脱敏**：一次性下载令牌查询键 `download` 纳入 `_QUERY_KEYS`，`?download=<raw>` 经 `redact_text` 与 `RedactingFormatter` 后不含 raw（query 字符串与日志行两类用例）；普通键 `format`/`page`/`status`/`model`/`size`/`filename` 不被误伤，`state` 仍按既有 OAuth/CSRF 敏感键掩码（本次不改）。②**图片库文档事实校正**：管理列表只实现 `state` + `format` + `page` 三项筛选，**默认只 `active`**；删除全部“时间筛选”“默认只 active+expired”类当前表述。③**UI 状态门控**：仅 `active` 显示预览与下载；`expired` 仍可删除但不再显示必然 404 的预览/下载；`deleted` 无任何操作；模板静态测试覆盖。④**清理**：删除未使用且非事务的 `repository.mark_deleted_many`（同时从 `__all__` 移除）；批量删除仍由 service 在**单事务**内逐条 `mark_deleted`，行为不变。⑤**content 404 表述校正**：预览/令牌等失败统一空体 404，但**已认证且 `must_change`** 的会话预览分支返回 `303 /admin/password`，不再声称“所有情况空体 404”。⑥定向验证（未跑全量）：`python -m compileall -q app/logging.py app/media app/admin tests/test_logging.py tests/test_media_service.py tests/test_admin_routes.py tests/test_admin_package.py tests/test_media_package.py` OK；`python -m unittest tests.test_logging tests.test_media_service tests.test_admin_routes tests.test_admin_package tests.test_media_package` = `Ran 166 tests, OK (skipped=21)`（21 skip = 本机缺 `fastapi`/`httpx` 的 TestClient 流程，不记作通过）；`bash scripts/verify-phase0.sh` = `PHASE0-STATIC-CHECKS: PASS`；`git diff --check` 无输出（仅 CRLF warning）。F 条目事实不变；无迁移/公开媒体路由/`main.py`/`pyproject.toml`/`scripts`/`bootstrap` 改动，未提交、无网络/Docker/git 写操作、未访问 `accountFile/`。
> v1.47 变更（**历史快照（v1.48 起被取代）；Phase 5C 管理面图片库/一次性下载令牌/软删除与批量删除已实施；定向验证、未跑全量；2026-11-14**）：①forward-only `0007_image_download_tokens.sql` 只新增 `image_download_tokens` 表（`id` 32hex PK、`image_id` 非空 FK `images(id)` `ON DELETE CASCADE`、`token_hash` 严格 64hex 唯一、`purpose` 仅 `download`、`created_at`/`expires_at` 非空 UTC 文本且 `expires_at > created_at`、`consumed_at` 可空且 `>= created_at`，索引 expires/consumed/image；不改 `0001`–`0006`、不扩 `audit_log.action`）。②`app/media` 新增 `downloads.py`（一次性下载令牌：明文 URL-safe 随机 ≥32 字节、DB 只存调用方密码器的域隔离密钥化摘要 64hex、固定 300 秒、签发仅限活跃未过期未删除图片、原子条件 `UPDATE` 消费一次、碰撞固定次数重试、SQLite 错误固定 code）、`admin.py`（管理面安全视图：掩码 32hex ID、派生 active/expired/deleted、格式白名单、固定 25/页、批量 1..100 严格唯一）；`repository.py`/`service.py` 增加固定 SQL 的只读列表、单项安全摘要、批量预校验与批量软删除（全部预校验后才碰文件，标记在单事务内；文件失败→回滚标记且如实声明无全局原子性）。③管理面精确新增 5 条路由（白名单 14→19，对外 API 仍 3 条、`/static` 不变）：`GET /admin/images`（默认只 active，可筛 expired/deleted 与 png/jpeg/webp，固定 25/页）、`GET /admin/images/{id}/content`（空 query=会话预览；恰好一个 `download` query=一次性令牌分支，两分支互不代偿，非法 query/无效令牌/缺失会话等失败一律空体 404（唯一例外：已认证且 `must_change` 的会话预览分支返回 `303 /admin/password`）；响应固定 MIME + `no-store`/`nosniff`/`Referrer-Policy: no-referrer`，下载为 attachment + opaque `id.ext` 文件名）、`POST .../download`（会话+CSRF+活跃图片→签发令牌后一次 `303 Location`，明文不进模板/DB/日志）、`POST .../delete`（同路径双步 confirm，复用 `MediaService.delete_result` 软删除，永久/过期图可被管理员显式删除，不写审计）、`POST /admin/images/batch-delete`（第一步只读安全列表；第二步重新校验全部 ID，任一畸形 400、缺失/已删除 404，且不写任何 `deleted_at`；无恢复）。④bootstrap 在迁移后、媒体清理前清理一次已过期/已消费下载令牌，失败固定 `BootstrapError`（不恢复/不跳过）。⑤模板新增 `admin_images.html`/`admin_image_delete.html`/`admin_image_batch_delete.html`（中文最小、只展示掩码 ID/格式/字节/时间/状态，隐藏 csrf/confirm/selected；无 `|safe`/内联 JS），设置页导航新增图片入口。⑥`scripts/verify-phase0.sh` 精确扩项（admin 19 条白名单、0007 表约束/索引、下载令牌摘要与清理、图片模板安全字段）；`pyproject.toml` 不新增依赖（`app.media` 已声明）。⑦真实 adapter/上游/账号凭据读取/解密仍无，不生成任何图片；下载令牌明文不写 DB/HTML/日志；批量软删除不提供恢复。⑧定向验证（未跑全量）：`python -m compileall -q app/media app/admin app/bootstrap.py tests/test_media_*.py tests/test_admin_routes.py tests/test_app.py` OK；`python -m unittest tests.test_media_migration tests.test_media_models tests.test_media_service tests.test_media_routes tests.test_media_package tests.test_admin_routes tests.test_admin_package tests.test_bootstrap tests.test_migrate tests.test_app` = **Ran 251 tests, OK (skipped=35)**（skip = 本机缺 `fastapi`/`httpx` 的 TestClient 流程与 `cryptography` 相关用例，不记作通过）；`bash scripts/verify-phase0.sh` = `PHASE0-STATIC-CHECKS: PASS`；`git diff --check` 见记忆记录。该切片跨迁移/bootstrap/管理路由/模板/共享白名单，收口时由主会话授权**唯一一次**最终全量。⑨无替代方案/人工流程/重评路线；未运行全量、无 git 操作、无网络/Docker/依赖安装、未访问 `accountFile/`；边界升 v2.29、memory 同步。
> v1.46 变更（**历史批准快照（v1.47 起被取代）；Phase 5B 提交后基线校正 + Phase 5C 精确范围定格（只改三份文档，无代码/测试/脚本/迁移/部署改动；5C 范围已被 v1.47 实施取代）；2026-11-14**）：①**基线校正**：Phase 5B 已提交推送 `c83427f feat: add secure media storage and delivery`，随后 `76efaca test: update media router package assertions` 同步媒体路由包断言；HEAD 与 `origin/main` 一致，代码基线由 `d6c67a8` 更新为 `c83427f`+`76efaca`；v1.45/v2.27 明确为**历史最终验证快照**（其最终全量与定向事实全部沿用），v1.45 中“Phase 5B 改动仍在工作树、待统一提交”不再代表当前状态。②**Phase 5C 精确范围（已批准、未实施）**：见 §13 Phase 5C——forward-only `0007_image_download_tokens.sql` 只新增下载令牌表（不改 `audit_log.action`）、管理面精确新增 5 条路由（图片库列表/会话预览/一次性下载令牌/双步软删除/批量软删除）、列表只展示掩码 id/format/bytes/created/expires/status、令牌明文只出现在一次 `303 Location` query、软删除立即删文件并写 `deleted_at`、永久/未到期图仍受自动清理保护、批量不恢复。③**F12** 更新为“Phase 5B 媒体存储/签名读取已实现 + Phase 5C 图片库/下载令牌/批量删除已批准未实施”；**F13** 注明图片库扩展已批准未实施；**F11 不变**（仍为 transport shell 固定 `503`，无真实 adapter/媒体交付）。④测试规则：开发默认只跑定向；Phase 5C 跨迁移 + bootstrap 清理令牌 + 公开/管理路由，收口时由主会话授权**唯一一次**最终全量。⑤无替代方案、人工流程或重新评估路线；本次未运行测试（证据沿用 v1.45 最终全量）、无网络/Docker/git 操作、未访问 `accountFile/`；边界升 v2.28、memory 同步。
> v1.45 变更（**历史最终验证快照（当前基线 v1.46）；v1.45 = Phase 5B 最终全量验证事实同步（只改三份文档，无代码/测试/脚本/迁移/部署改动）；2026-11-14**）：①本切片（Phase 5B 跨迁移/bootstrap/shared settings/public media route/whitelist）**唯一一次最终全量**（已授权）实际结果：`python -m compileall -q app tests` OK；`python -m unittest discover -s tests -t .` = **Ran 1014 tests, OK (skipped=72)**，即 **942 个未跳过测试通过**（**不得**写成 1014 全部通过）；`bash scripts/verify-phase0.sh` PASS；`git diff --check` clean（仅 CRLF warning）。②该全量只属于 Phase 5B 切片的唯一最终例外，后续局部修复只跑定向；此前 Phase 5B 定向 v1.44 六模块 `Ran 139 tests, OK (skipped=10)` 为最新定向、v1.43 十二模块 `Ran 252 tests, OK (skipped=43)`，以及 Phase 5A 85/20、Phase 4E 105/19、Phase 4D 134/24 与 114/22、Phase 4C 750/40 等均标为历史定向/历史全量，**不与本次 1014/72 相加**。③功能边界不变：媒体存储/签名读取已实现；**真实 adapter 仍无**，图片生成/编辑仍固定 `503 upstream_not_configured`；图片库管理、下载令牌、批量删除仍属 Phase 5C（已批准未实施）；F12 仍 partial placeholder，F11/F13/F1/F8 事实不变。④代码基线仍为已提交推送的 `d6c67a8 feat: add persistent runtime settings`（HEAD 与 `origin/main` 一致）；Phase 5B 改动仍在工作树、**待统一提交**；本记录不做 git 操作。⑤未验证项保持：FastAPI/httpx 的媒体 HTTP TestClient 流程、POSIX/`O_NOFOLLOW` 符号链接用例、真实 HTTPS/浏览器/Docker/Caddy/AES、真实 adapter/上游、真实 multipart 客户端上传；skip 不记作通过。⑥无替代方案、人工流程或重新评估路线；只改 `IMPLEMENTATION_PLAN.md`、`COMPLIANCE_BOUNDARIES.md`、`memory.md`，未运行测试、无网络/Docker/git 操作、未访问 `accountFile/`。
> v1.44 变更（**历史快照（当时基线 v1.45；当前 v1.46/v2.28）；v1.44 = Phase 5B 存储安全收口 + 文档事实校正（无代码）；2026-11-14**）：①**文档事实校正（无代码）**——顶部状态不再把 v1.43 写成当前版本，v1.43 降为历史快照；②当前源树事实统一为：`/v1` 三端点（`GET /v1/models`、`POST /v1/images/generations`、`POST /v1/images/edits`）与唯一公开签名媒体读取路由 `GET /media/images/{image_id}` 均已注册；媒体结果存储/读取已实现，图片生成/编辑仍固定 `503 upstream_not_configured`（无真实 adapter、无运行时图片产物）；③`app/main.py` include `admin_router` + `api_router` + `media_router` **三个** router，`/static` 为唯一静态挂载（此前“源树无媒体路由”“main 只有 admin+api 两个 router”的旧表述已改正；历史切片段落按当时事实保留并标注）；④账号导入、OAuth 回调、health/chat/SSE 仍无路由；F12 仍为 partial placeholder（图片库/下载令牌/批量删除属 Phase 5C 已批准未实施），F11/F13/F1/F8 事实不变；⑤版本号不变（计划 v1.44 / 边界 v2.26），无替代/人工/重评路径；**只改 `IMPLEMENTATION_PLAN.md`、`COMPLIANCE_BOUNDARIES.md`、`memory.md`；无代码/tests/scripts/pyproject/migrations 改动，未运行测试，无网络/Docker/git 操作，未访问 `accountFile/`。**
> v1.43 变更（**历史快照（当时基线 v1.44；当前 v1.46/v2.28）；Phase 5B 媒体结果存储/签名读取已实施（定向验证、未跑全量）；2026-11-14**）：①`0006_images.sql`（forward-only）只新增 `images` 表与有效图片索引：`id` 32hex PK、`account_id` 可空 FK `accounts(id)` `ON DELETE SET NULL`、`format` 仅 `png`/`jpeg`/`webp`、`bytes` 正整数、`sha256` 严格 64hex、`path` 严格 `images/<32hex>.<ext>` 相对形态、`created_at`/`expires_at`（NULL=永久）/`deleted_at`（NULL=未删除）与时间顺序 CHECK；不改 `0001`–`0005`、不扩 `audit_log.action`、不含 `size` 列。②新增 `app/media`：`models`（PNG/JPEG/WebP 魔数 + 声明格式一致 + `RESULT_MAX_BYTES` 上限、32hex 随机 ID、严格相对路径、固定 code 错误且 `repr`/错误不含 bytes/path/hash）、`storage`（媒体根与 `images` 子目录 0750、同目录临时文件 0600 + 内容 `fsync` + `os.replace` + 目录 `fsync` + 任何失败清理、删除、`shutil.disk_usage` 水位判定且不删文件）、`repository`（只对 `images` 固定 SQL）、`service`（`store_result` 仅未来 adapter 调用；`delete_result` 先删文件再写 `deleted_at`；`purge_expired` 只选 active 且 `expires_at <= now`；`build_signed_url` 用 `Settings.base_url` + runtime TTL（≤3600）；`open_active_image` 只返回活跃未过期且路径安全/格式扩展一致的记录）、`routes`（唯一 `GET /media/images/{image_id}`：query 必须恰好 `exp+sig`，先规范验签与到期校验再查库，无效/过期/缺失/已删除/文件缺失/路径不安全/MIME 不符统一 404 + `no-store`/`nosniff`，不校 API Key、不从 `Host` 推导、不记 URL/sig）。③bootstrap 在迁移后 fail-closed 解析 runtime settings 并清理一次过期媒体（无定时后台任务；失败固定 `BootstrapError`，保留既有 OAuth/管理员/导入清理）；写入前先清理再判水位，永久/未到期图不被水位或清理删除；账号删除由 FK 保留图片并置空关联。④`app/main.py` 只新增 media router（admin 14 + API 3 + media 1 + `/static`）；`pyproject.toml` 仅新增 `app.media` 包声明；`scripts/verify-phase0.sh` 精确扩项（media 1 条源码级白名单 + 媒体包静态约束）。⑤测试：新增 `tests/test_media_{migration,models,storage,service,routes,package}.py`，并补 bootstrap 清理/fail-closed 与必要 migration version 断言；真实 adapter 未配置，测试直接构造 bytes 调用 service，不属生产假图输出。⑥定向验证（**未跑全量**）：`python -m compileall -q app/media app/bootstrap.py app/main.py app/migrations tests/test_media_*.py tests/test_bootstrap.py tests/test_app.py tests/test_migrate.py` OK；`python -m unittest tests.test_media_migration tests.test_media_models tests.test_media_storage tests.test_media_service tests.test_media_routes tests.test_media_package tests.test_migrate tests.test_bootstrap tests.test_app tests.test_admin_routes tests.test_api_routes tests.test_runtime_settings` = **Ran 252 tests, OK (skipped=43)**（skip = 本机缺 `fastapi`/`httpx` 的 TestClient 流程 + POSIX 权限用例，**不记作通过**）；`bash scripts/verify-phase0.sh` = `PHASE0-STATIC-CHECKS: PASS`；`git diff --check` 无输出（仅 CRLF warning）。⑦F12 改为 partial placeholder（媒体存储/签名读取已实施；图片库管理/下载令牌/批量删除仍 **Phase 5C 已批准未实施**），F11/F13/F1/F8 不变；无真实 adapter、无网络/凭据读取/假图运行时输出；本次未提交/未推送、未访问 `accountFile/`。
> v1.65 变更（**初始 admin/admin、改密改用户名、导入页合并、UI 细节；2026-11-15**）：①初始管理员用户名和密码均为 `admin`（`DEFAULT_ADMIN_PASSWORD`，首次登录强制改密；新密码仍要求 12..256 字节）；登录/当前密码允许短初始密码，新密码策略不变；②改密页新增用户名输入，`AdminService.change_password(session, current_password, new_username, new_password)` 同时更新用户名/密码并删除全部会话；`SessionAuth.username`；③浏览器/文本导入四格式改为导入页标签切换，OAuth 与密码登录合并到导入页，删除独立浏览器页与账号页“更多导入方式”；④账号/图片筛选按钮改主按钮；设置页 API 密钥输入与创建按钮同一行；⑤全量 `Ran 1191 tests, OK (skipped=16)`、`verify-phase0.sh` PASS。
> v1.64 变更（**管理面用户名+密码与 UI 重做；2026-11-15**）：①`admin_credentials` 新增 `username`（默认 `admin`），`AdminService.login(username,password)`、登录表单单加用户名、错误统一；②`base.html` 统一顶栏：52px 高、品牌 + 账号/图片/设置左侧导航（日志/来源为页内入口）、修改密码/退出登录右侧；账号页不再单独覆盖导航，图片标签在所有页面可见；③重写登录/改密/设置/账号/图片/日志/来源/导入/编辑/确认页布局与 `app.css`，按钮/表单/表格/分页统一，破坏性操作使用 danger 样式；④设置页删除 `media.min_free_bytes`，磁盘最小可用空间固定 1 GiB 常量，运行参数剩 5 项；⑤迁移整理为 0001–0011（无旧版兼容，删除 0007 令牌/0013 DROP/RETIRED）；全量 `Ran 1185 tests, OK (skipped=16)`、`verify-phase0.sh` PASS。
> v1.63 变更（**清理停用表与迁移文件；2026-11-15**）：删除 `app/migrations/0007_image_download_tokens.sql` 与 `image_download_tokens` 运行时依赖；新增 `0013_drop_image_download_tokens.sql`（`DROP TABLE IF EXISTS image_download_tokens`），旧库升级时删表；`app/migrate.py` 增加 `RETIRED_VERSIONS={7: "image_download_tokens"}`，旧库已应用 7 时允许缺文件，fresh DB 迁移序列为 1–6、8–13、`current_version=13`；同步测试/`verify-phase0.sh`；全量 `Ran 1184 tests, OK (skipped=16)`、`verify-phase0.sh` PASS；`media-signing.key` 代码已不再生成/读取，本地无该文件。
> v1.62 变更（**简洁化：删除多余安全/防御/兜底；2026-11-15**）：按 Master 批复 A1–A14、B1–B10 执行：①删除 JSON 图片 URL 的公网 IP/DNS/逐跳重定向校验（保留 http(s)/8MiB/20s）；删除 `HttpSession` urllib 兜底（curl_cffi 硬依赖）；删除 sentinel JSON 解析失败的空 token 兜底；删除按 prompt 扫描最近会话恢复 conversation_id；关闭媒体线程自动删除活跃图腾空间；删除写图前 purge/孤儿扫描；删除调用日志写入前 30 天 DELETE；删除任务 resume-poll、7 天保留与创建时清理；删除同账号 1 秒重试，`UPSTREAM_MAX_ATTEMPTS` 默认 3→2；`UPSTREAM_REMOVE_CONVERSATION` 默认 1→0；删除远端来源 50/200 硬上限、逐文件静默跳过与 CPA 手工拼候选兜底；删除模型目录 300 秒缓存；删除全局轮转并让 `n>1` 整体失败（清理已落盘成功图）；②删除一次性下载令牌（`downloads.py`、模型/仓储 token 函数；管理下载直接返回附件）、旧 `exp+sig` 媒体 URL 与 `images/signing.py`、`media-signing.key`；删除媒体存储 symlink/inode/fsync/孤儿扫描；删除导入暂存总容量/TTL；删除管理员登录失败锁定；删除磁盘最小可用比例，仅保留最小可用字节；SSE 去 watchdog 与轮询 attempt 双上限；密码登录错误码只认精确 code；删除 JSON 数组字符串兼容；刷新/来源导入任务冲突返回 409；ZIP 单次最多 20 张、删除 200MB 总字节上限；③保留真实链路必需的 401 刷新、账号切换、429/5xx 退避、凭据 AEAD、固定错误、API Key/CSRF、sentinel/PoW/turnstile；④验证：全量 `Ran 1193 tests, OK (skipped=16)`、`compileall` OK、`verify-phase0.sh` PASS；未提交。
> v1.61 变更（**OAuth 授权码页面 / 浏览器导入 / 持久化远端来源；2026-11-15**）：新增 `app/upstream/oauth_login.py`（PKCE/state/回调粘贴/兑换，进程内 10 分钟会话）、`app/remote_sources.py` 与迁移 0012（CPA/Sub2API 来源，密钥 AEAD 加密、拉取列表缓存、后台导入进度）、管理面 `/admin/accounts/import/browser`（Token/Session/Codex/账号 JSON）与 `/admin/sources`（添加/删除/拉取/导入/进度）；管理面 50 条路由；浏览器/文本导入与 OAuth 开始页、来源 CRUD 已本机验证；全量 `Ran 1285 tests, OK (skipped=17)`，`verify-phase0.sh` PASS。
> v1.60 变更（**账号/生图功能补齐 + 真实上游回归；2026-11-15**）：①quality 传入生成/编辑提示词；②mask 按 OpenAI 语义只合入第一张参考图（其余参考图原样上传）；③账号凭据编辑/替换、密码新增与重登、掩码邮箱（0008 email_hint）、每账号代理、成功/失败统计、批量刷新/启停、导出；④后台账号刷新/refresh token 保活、媒体定时清理；⑤JSON 编辑与图片 URL/data URL/base64 输入（公网 IP 校验、3 次重定向、8MiB/20s 限制）；⑥CORS；⑦轮询 429/5xx 退避、SSE 看门狗、conversation_id 恢复、任务错误查询、同账号一次重试；⑧稳定媒体 URL（随机 ID）+ 兼容旧签名；⑨图片库缩略图/标签/日期筛选/ZIP/统计/压缩/腾空间；⑩异步任务 API（持久化状态/进度/重启恢复/resume-poll）；⑪图片 SSE；动态 `/v1/models`；调用日志与 `/admin/logs`；CPA/Sub2API 一次性远端拉号。新增迁移 0008–0011（账号运维列/图片标签/调用日志/任务）。真实上游回归：任务/SSE/mask/媒体库通过；密码登录返回 `need_verification_code`（账号 MFA）。全量 `Ran 1284 tests, OK (skipped=17)`，`verify-phase0.sh` PASS。
> v1.59 变更（**真实上游图片服务落地 + 真实账号验证；2026-11-15**）：①新增 `app/upstream/` 全链路包：`http`（curl_cffi 浏览器 TLS 指纹优先、urllib 兜底）、`pow`（sentinel 工作量证明）、`turnstile`（本地求解）、`imageinfo`（PNG/JPEG/WebP 头解析）、`client`（bootstrap → chat-requirements prepare/finalize → `/backend-api/f/conversation/prepare` 取 conduit → `/backend-api/files` 上传引用图 → `/backend-api/f/conversation` SSE → 会话轮询 → 文件/附件下载 → 可选隐藏会话）、`accounts`（按单账号解密凭据、`refresh_token` grant 换 access token、额度读取写 `quota_snapshot`、失败/额度状态机）、`adapter`（生成/编辑，mask 作为额外引用图）、`gateway`（轮转选号、最多 `UPSTREAM_MAX_ATTEMPTS` 次切换、401 强制刷新一次、并发闸门、媒体落盘与签名 URL）、`slots`、`models`（`gpt-image-2`/`gpt-image-1`/`dall-e-3`/计划前缀目录）、`admin`（管理面刷新）。②`/v1/models` 返回图片模型目录；`/v1/images/generations`、`/v1/images/edits` 由固定 503 改为真实生成，`url`/`b64_json` 均支持，`n` 1..4，`stream` 仍固定 400。③`app/api/errors.py` 新增固定错误码 `upstream_error`/`upstream_timeout`/`upstream_bad_request`/`upstream_auth_failed`/`no_available_account`/`no_image_generated`/`content_policy_violation`/`insufficient_quota`/`media_storage_full`/`media_storage_failed`；`insufficient_quota` 与 `queue_full` 带 `Retry-After`。④管理面新增 `POST /admin/accounts/{account_id}/refresh`（白名单 23→24），账号列表展示派生剩余额度（`quota_remaining`，只从 `quota_snapshot.$.quota` 派生，不渲染 JSON）。⑤`Settings` 新增 `UPSTREAM_*`（proxy/model/timeout/poll/attempts/impersonate/remove_conversation/verify_tls/client_version/client_build_number），`.env.example`、`compose.yaml`、`RUNBOOK.md` §8 同步；`pyproject.toml` 新增 `curl-cffi` 依赖与 `app.upstream` 包；`.gitignore` 忽略 `.smoke-data/`。⑥**真实上游验证（本机 Windows + 本地 SOCKS5 代理，使用 `accountFile/` 真实账号）**：`scripts/smoke_upstream.py` 生成 200（31.9s/70.7s，1 张约 1.5 MB PNG）、编辑 200（45.7s）、`n=2` 返回 2 张、`b64_json` 解码为 PNG、额度 5→24→逐次扣减、管理刷新实测成功；全量 `Ran 1271 tests, OK (skipped=17)`，`verify-phase0.sh` PASS。⑦未实现（边界内不交付）：浏览器自动化、第三方验证码/Arkose、代理池/自动轮换、邮件/短信取码、授权码 OAuth、文本/流式对话、broker/多 worker、卷删除；真实 Docker/Linux/Caddy/HTTPS/arm64/CI 未验证。
> v1.42 变更（**历史快照（提交后基线；当时基线 v1.44/v2.26，当前 v1.46/v2.28）；提交后基线校正 + Phase 5B 媒体层文档定格（只改三份文档；Phase 5B 未实施）；2026-11-14**）：①**基线校正**：Phase 5A 设置持久化已提交并推送 `d6c67a8 feat: add persistent runtime settings`，HEAD 与 `origin/main` 一致；代码基线由 `54929ab` 更新为 `d6c67a8`，v1.41/v2.23 明确为**提交前快照**（当时“5A 在工作树实施、基线 `54929ab`”不再代表当前基线）；`54929ab`（Phase 4E 账号页）与 `14ea269`（Phase 4D shell）仍为各自切片提交基线；Phase 5A 的 8 键白名单、无迁移/无新增 audit action、管理白名单 14 条事实不变。②**Phase 5B 精确批准范围（已批准、未实施）**：forward-only `0006_images.sql` 新增 `images` 表——`id`（32hex）、`account_id`（可空 FK `accounts(id)` `ON DELETE SET NULL`）、`format`（仅 `png`/`jpeg`/`webp`）、`bytes`、`sha256`、`path`（相对路径）、`created_at`、`expires_at`（可空=永久）、`deleted_at`（可空=软删除）；建立有效图片索引（过期/账号/删除状态），不改 `0001`–`0005`、不扩 `audit_log.action`。新增 `app/media` 安全存储服务：只接受 PNG/JPEG/WebP 魔数与声明 bytes 匹配、大小受既有 `RESULT_MAX_BYTES` 运行配置限制；随机 opaque 路径、文件 `0600`、原子写 + `fsync`、失败清理；软删除元数据且立即删除文件；新图 `expires_at = created_at + runtime retention_days`（默认 30 天），永久图/未到期图不被水位或清理删除。磁盘准入：写入前清理到期图，并按 runtime settings 阈值（默认 free <10% 或 <1 GiB 拒绝），绝不删除未过期/永久图。bootstrap 迁移后执行一次清理，无定时后台任务。唯一新增公开媒体读取路由 `GET /media/images/{image_id}`：只接受有效签名 `exp/sig`，先验签后查活跃未过期记录与安全路径；任何无效/过期/缺失/已删除统一 404；不校 API Key、不从 `Host` 推导 URL；响应仅固定三种 MIME 并带 `nosniff`/`no-store`。`media_url_ttl`（上限 3600）仅供未来发 URL 方法使用；本切片可提供服务方法生成签名 URL，但**不得**让生成端点假造输出。③真实 adapter 仍未配置，故无实际运行时结果产生；测试直接调用 media service 构造 bytes，不属于生产 fake image。④图片库、下载令牌（300 秒/一次性/绑定 `image_id`+`download`）与批量删除仍为 **Phase 5C 已批准未实施**。⑤F12 保留为“已批准未实施 Phase 5B”；F11/F13 不变；无替代/人工/重评路线。⑥5B 跨迁移 + bootstrap + 公开媒体路由 + 共享 settings，实施收口时由主会话授权**唯一一次**最终全量；在此之前只跑定向。⑦本次只改三份文档：未运行测试、无网络/Docker/git 操作、未访问或列出 `accountFile/`；边界升 v2.24、memory 同步。
> v1.41 变更（**历史快照（提交前快照；当前基线 v1.42/v2.24）：Phase 5A 设置持久化与设置页运行参数已实施（未提交时记录，现已随 `d6c67a8` 提交推送；F12 仍为“已批准未实施”）**）：①新增 `app/runtime_settings/`（`models`/`repository`/`service`/`__init__`），复用既有 `settings` 表，**不新增迁移/表/列/索引，不新增 audit action**；固定白名单 8 键与内置默认（范围）：队列并发 `1`（1..4）、容量 `10`（1..10000）、最大等待 `300` 秒（1..86400）、`Retry-After` `5` 秒（1..3600）、结果保留 `30` 天（1..3650）、媒体 URL TTL `600` 秒（60..3600）、`media_min_free_ratio` `0.10`（0.01..0.99）、`media_min_free_bytes` `1073741824`（1048576..1099511627776）。②严格类型与回退：缺失行用内置默认、未知行忽略；已保存的已知键非法 JSON/错误 JSON 类型（整型键必须是真实 JSON int、`bool` 拒绝；比例必须是有限 JSON number 并以 `Decimal` 解析）/越界/非有限一律固定 `RuntimeSettingsError` fail-closed（不回落、不改写、不回显值）；UI 文本只接受 ASCII 十进制数字（无空白/符号/指数），写入序列化为规范化 JSON 数字。③原子性：`RuntimeSettingsService.update` 先全字段校验，再用单事务/唯一 `SAVEPOINT` 写全部 8 键，非法或 SQL 错误回滚且无部分写入；`resolve`/`snapshot` 只读、不写审计。④管理面精确新增唯一一条 `POST /admin/settings/runtime`（管理白名单 **13→14**，对外 API 仍 3 条、`/static` 不变）：认证 → CSRF → `must_change` → 更新；非法输入固定 400 设置页（不回显任何提交值），成功 303 回固定 `/admin/settings` 并滑动会话 cookie；`GET /admin/settings` 与既有 API Key 创建路径都安全渲染 8 个输入与“默认/已保存”来源；无开放重定向、无新增审计、无 `|safe`/内联 JS。⑤包边界：`app/runtime_settings` 无 FastAPI/网络/账号/管理面/密文/日志/`open`/审计写入；`pyproject.toml` 仅新增包声明。⑥定向验证（只跑受影响模块，未跑全量）：`python -m compileall -q app/runtime_settings app/admin tests/test_runtime_settings.py tests/test_admin_routes.py tests/test_admin_package.py tests/test_app.py` OK；`python -m unittest tests.test_runtime_settings tests.test_admin_routes tests.test_admin_package tests.test_app` = **Ran 85 tests, OK (skipped=20)**（20 skip = 本机缺 `fastapi`/`httpx` 的 14 个管理面 HTTP/设置流程 + 6 个应用骨架用例；不记作通过）；`bash scripts/verify-phase0.sh` = `PHASE0-STATIC-CHECKS: PASS`；`git diff --check` 无输出（仅 CRLF warning）。⑦F1–F16 事实不变（F12 仍为“媒体服务/图片库已批准未实施（Phase 5B）”，F11/F13/F1/F8 不变）；持久化成功不等于已执行：队列/媒体未接入，不声称并发/排队/清理/TTL 已生效。⑧边界升 v2.23、memory 同步。
> v1.40 变更（**历史快照（v1.41 起被取代；当前基线 v1.42/v2.24）；媒体/设置策略定格（只改三份文档；Phase 5A/5B 仍为已批准未实施）；2026-11-14**）：①**Phase 5A 水位可配范围**：`media_min_free_ratio` 有效范围 **0.01..0.99**、`media_min_free_bytes` 有效范围 **1048576..1099511627776**（1 MiB..1 TiB），内置默认 **0.10 / 1073741824**；其余白名单与默认不变。②**Phase 5A 写入与回退**：更新只复用既有 `settings` 表，**不新增迁移、不新增 audit action**；缺失 key 走内置默认；SQLite 已存在的非法已保存值必须 **fail-closed**（固定设置错误，不静默回落、不自动改写）。③**Phase 5B 清理时机**：到期图片清理仅在**启动一次** + **每次新增媒体结果写入前**执行，**无定时后台任务**；清理频率不再是待定格项。④**管理图片下载令牌（策略定格，随 `/admin/images` 实现）**：仅在管理会话授权下签发，绑定 `image_id` + `download` 用途、一次性、有效 **300 秒**；**不得**与对外签名媒体 URL 互相代偿；**不得**写入 token 明文（仅存/比较域隔离摘要）。⑤**Phase 5B 删除与保留**：账号删除**保留**图片（`account_id` 可空 FK `ON DELETE SET NULL`）；新图默认 `expires_at = created_at + 30 天`；**永久图与未到期图不得被水位拒绝或清理自动删除**（唯一例外仍是管理员显式「重算历史」二次确认）。⑥F12 仍为“已批准未实施”、F13/F11 不变；无替代方案、人工路径或重评路线。⑦测试规则：5A 只跑定向；5B 跨迁移/启动/公开媒体路由/共享设置边界，由主会话授权**唯一一次**最终全量。⑧本次只改三份文档，**未实现任何代码**、未运行测试（证据仍为 Phase 4E 定向 `Ran 105 tests, OK (skipped=19)`）、未跑全量、无网络/Docker/git 操作、未访问或列出 `accountFile/`；边界升 v2.22、memory 同步。
> v1.39 变更（**历史快照（当前基线为 v1.40/v2.22）；提交后基线校正 + Phase 5A/5B 定格（只改三份文档，两个切片均未实施）；2026-11-14**）：①**代码基线校正**：Phase 4E 已提交并推送 `54929ab feat: add safe account management page`，HEAD 与 `origin/main` 一致；v1.38/v2.20 的“Phase 4E 工作树未提交”全部标为**提交前快照**。当前已提交事实：F13 的账号页（4 条管理路由 / 管理白名单 13）已实施并提交；F11 的 Phase 4D 三条对外端点已随 `14ea269` 提交；F12 的媒体对外服务仍空（现有签名纯函数事实不变）。`/media`、账号导入、OAuth 回调、health/chat/SSE 仍无路由。②**Phase 5A（已批准、未实施）= 实际设置持久化 + 设置页运行参数**：复用既有 `settings` 表（`key`/`value_json`/`updated_at`），**不新增迁移**；固定白名单与内置默认/有效范围：队列全局并发 `1`（1..4）、队列容量 `10`（1..10000）、最大等待 `300` 秒（1..86400）、`Retry-After` `5` 秒（1..3600）、结果保留 `30` 天（1..3650）、媒体签名 URL TTL `600` 秒（60..3600）、磁盘最小可用比例 `0.10`（0.01..0.99）、磁盘最小可用字节 `1073741824`（1..2^63-1）；SQLite 覆盖内置默认；`GET /admin/settings` 展示、`POST /admin/settings` 更新上述全部值，沿用认证/CSRF/`must_change`；**固定白名单，不接受任意 key、任意 JSON 结构或模型目录编辑**；未接真实队列/媒体时不得声称参数已实际执行。③**Phase 5B（已批准、未实施）= 媒体结果存储 + 签名读取**：新增 forward-only `0006` 建 `images` 表，`account_id` 可空 FK `ON DELETE SET NULL`（账号删除保留图片记录），新图默认 `expires_at = created_at + 30 天`；磁盘拒绝阈值为可用空间低于总量 `10%` **或** 低于 `1 GiB`（取更保守者，按 Phase 5A 白名单值生效），签名 URL TTL 默认 600 秒、上限 3600 秒；安全文件服务（私有媒体卷、随机 ID、路径不可枚举、签名即唯一凭据、过期即拒）、**启动时过期清理**、对外签名读取路由。④**F12 更新为“媒体服务/图片库已批准未实施”**，但 `app/images/signing.py` 的签名纯函数事实（无路由/无 I/O/无 DB，含 known-answer 测试）保持；F1/F8/F11/F13 等条目事实不变；图片库管理（`/admin/images` 预览/下载/单删/批删、重算历史）**另定**，本轮不实施也不得声称已实现。⑤无替代方案、人工流程或重评路线；测试规则：5A 只跑定向；5B 跨越迁移/启动/公开路由/共享配置，由主会话授权**唯一一次**最终全量。⑥本次只改三份文档，未运行测试（证据仍为 v1.37 的 Phase 4E 定向 `Ran 105 tests, OK (skipped=19)`）、未跑全量、无网络/Docker/git 操作、未访问或列出 `accountFile/`。`COMPLIANCE_BOUNDARIES.md` 升 **v2.21**、memory 同步；**v1.38/v2.20 标为提交前快照**。
> v1.38 变更（**历史快照（Phase 4E 提交前准确性小修；当前基线为 v1.40/v2.22）（只改 `app/admin/routes.py` 文档字符串与三份文档，无行为/测试/模板/脚本/迁移改动）；2026-11-14**）：①`app/admin/routes.py` 顶层文档字符串不再笼统声称“不渲染任何 token/secret”：准确写为不渲染账号凭据类 token/secret 与明文密码；CSRF 令牌只作为受控表单隐藏字段渲染，不写日志、不落库（服务端派生、非 DB 列）；会话 token 只经 `__Host-` cookie 传递、不作为页面内容渲染；API Key 明文仍只在创建成功的一次性响应中展示（Phase 4A 既有语义、`no-store`）。②**零写入口径精确化**：`GET /admin/accounts` 与 `POST .../delete` 第一步的“零写入/零审计”只指 `accounts`（账号元数据）/`account_secrets`/`audit_log` 零写入、零审计；认证成功会按 Phase 4C 规则滑动 `admin_sessions`（正常会话维护，不计为账号写，也不产生审计事件），不再据此声称“完全无写入”。③安全语义未变：仍无导入/凭据编辑/读取/解密/刷新/额度网络，仍无新路由/迁移/模板/脚本改动。④F1–F16 事实不变（F13 仍为部分实现 placeholder）；测试证据不变，仍为 Phase 4E 定向 **Ran 105 tests, OK (skipped=19)**、`compileall` OK、`verify-phase0.sh` = `PHASE0-STATIC-CHECKS: PASS`、`git diff --check` 无输出（仅 CRLF warning）；本次未重跑测试、未跑全量。`COMPLIANCE_BOUNDARIES.md` 升 **v2.20**、memory 同步；**v1.37/v2.19 标为提交前复审快照**。
> v1.37 变更（**历史快照（提交前复审快照）；当前基线为 v1.40/v2.22；Phase 4E 复审局部一致性修复 + 文档同步（只改 `app/admin/routes.py`、`tests/test_admin_routes.py` 与三份文档）；2026-11-14**）：①`_parse_page` 只接受 ASCII 十进制数字：缺省空字符串仍为 1；纯空白、带前后空白、正负号/小数点/十六进制等符号、非 ASCII 数字（上标/全角/阿拉伯-印度数字）与超长页码一律 `ValidationError` → 固定 400，不再 `strip` 后静默回落到第 1 页。②`POST /admin/accounts/{account_id}/delete` 的**第一步**（无 `confirm`，只渲染确认页）对畸形本地 ID 的 `ValidationError` 固定 400，与第二步及 `enable`/`disable` 口径一致；格式合法但不存在仍固定 404；第一步仍绝不删除（零写入/零审计；v1.38 精确化为仅 `accounts`/`account_secrets`/`audit_log`，认证成功的会话滑动除外）。③**文档安全措辞校正**：账号只读列表 SQL 允许读取由 `quota_snapshot IS NULL` 派生的布尔 `has_quota_snapshot`，但**不返回、不渲染** quota JSON 内容（此前“不触及 quota 列”的说法不再使用）；完整本地 ID 仅用于已批准的表单 action 路径，页面**可见文本**仍只有掩码本地 ID（不把“不渲染明文 ID”误述为本地 ID 完全不出现在 HTML）。④新增测试：`_parse_page` 的真实源码用例（空串→1、空白/符号/非 ASCII/超长拒绝）、删除第一步固定 400 的静态断言、路由后缀与模板 action 后缀精确集合、未注册 `/admin/accounts/{validid}/unexpected` 为 404（依赖缺失如实 skip），并扩展 `GET /admin/accounts` 的 400 查询矩阵。⑤F11/F12/F13/F1/F8 事实不变（F13 仍为部分实现 placeholder），不改模板/脚本/pyproject/迁移/其他代码，不新增迁移。⑥定向验证（未跑全量）：`python -m compileall -q app/admin tests/test_admin_routes.py` OK；`python -m unittest tests.test_accounts_service tests.test_admin_routes tests.test_admin_package tests.test_app` = **Ran 105 tests, OK (skipped=19)**；`bash scripts/verify-phase0.sh` = `PHASE0-STATIC-CHECKS: PASS`；`git diff --check` 无输出（仅 CRLF warning）。`COMPLIANCE_BOUNDARIES.md` 升 **v2.19**、memory 同步。
> v1.36 变更（**历史快照（当前基线为 v1.40/v2.22）；Phase 4E 管理账号页（仅已有账号）已实施 + 定向验证回填；2026-11-14**）：①**路由（已实施）**：`app/admin/routes.py` 精确新增 **4 条**——`GET /admin/accounts`（分页 + `status`/`source` 筛选）、`POST /admin/accounts/{account_id}/enable`、`.../disable`、`.../delete`；管理面装饰器共 **13 条**，对外 API 仍 **3 条**、`/static` 不变；`scripts/verify-phase0.sh` 的白名单集合与计数同步为 13。②**只读安全列表（已实施）**：`app/accounts/models.py` 新增 `AdminAccountListItem`/`AdminAccountPage`/`mask_local_id`/`ACCOUNT_LIST_PAGE_SIZE=25`；`repository.py` 新增 `count_accounts`/`list_accounts`/`get_account_summary`（只选 `id/source_type/status/plan_type/quota_reset_at/last_refresh_at/created_at` 与 `has_quota_snapshot` 布尔，`ORDER BY created_at DESC, id DESC`，`LIMIT` 固定 25 且拒绝 >25）；`service.py` 新增 `list_accounts`/`get_account_summary`（`page` 必须正整数，超出最大页固定 `ValidationError`；`status`/`source_type` 只接受枚举白名单）。**不解密、不访问凭据密文表、不写入、不审计**；列表项不含 `account_id`/`jwt_sub`/`email_hash`/quota JSON/token/secret，本地 ID 只以固定前/后 6 位掩码展示。③**状态写（已实施）**：启用/禁用复用 `AccountService.enable`/`disable`（`actor=admin`、`ip=None`），合法状态机与审计沿用既有语义（同态为 no-op 零写入）；`AccountNotFound` 固定 404、非法迁移/非法 ID 固定 400，成功 303 回固定常量 `/admin/accounts`（不接受任何外部/回跳目标）。④**删除双步（已实施）**：同一 `POST /admin/accounts/{account_id}/delete` 路径，首个不带 `confirm` 的请求只渲染 `admin_account_delete.html`（读到安全单项视图即停，**绝不删除**）；第二个带固定 `confirm=delete` + 有效 CSRF 才调用 `AccountService.delete`（硬删 + 既有 FK 级联密文 + 删除审计），成功 303 回 `/admin/accounts`；无隐藏单击删除、无批量、无恢复。⑤**认证行为沿用 Phase 4C**：四条路由都要求会话；POST 全部 `authenticate_csrf`（缺/错 CSRF 固定 403）；`must_change` 只允许改密/登出（跳 `/admin/password` 并滑动 cookie）；认证成功且不清 cookie 的成功响应重发 `Max-Age=1800` 会话 cookie；全部响应 `no-store`/`no-referrer`/`DENY`；未认证一律 303 到 `/admin/login`。⑥**UI（已实施）**：新增 `admin_accounts.html`/`admin_account_delete.html`（中文、无 `|safe`、无内联 JS；表单 action 可用本地 ID，页面可见文本只显示掩码；筛选/分页只回显已通过白名单的值），`base.html` 增加空 `nav` 块（login 不受影响），设置页加入账号入口，`app.css` 仅补导航/行内操作/分页/元信息样式。⑦**定向验证（实际结果，未跑全量）**：`python -m compileall -q app/accounts app/admin app/templates tests/test_accounts_service.py tests/test_admin_routes.py tests/test_admin_package.py tests/test_app.py` OK；`python -m unittest tests.test_accounts_service tests.test_admin_routes tests.test_admin_package tests.test_app` = **Ran 98 tests, OK (skipped=17)**（17 skip = 本机缺 `fastapi`/`httpx` 造成的 11 个管理面 TestClient 流程 + 6 个应用骨架用例；不记作通过）；`bash scripts/verify-phase0.sh` = `PHASE0-STATIC-CHECKS: PASS`；`git diff --check` 无输出（仅 CRLF warning）。**未运行全量**（本切片不跨迁移/启动边界）。⑧**F13 回填**为“部分实现 placeholder：单管理员认证、会话/CSRF、API Key 列表/创建/吊销、已有账号列表/筛选/启用/禁用/删除”；F11/F12/F1/F8 等不变；仍未实施导入、凭据编辑/读取/解密、刷新/额度网络、OAuth、批量/恢复/软删除，未新增迁移，未访问 `accountFile/`，无网络/Docker/git 操作。`COMPLIANCE_BOUNDARIES.md` 升 **v2.18**、memory 同步。
> v1.35 变更（**历史快照（Phase 4E 实施后；当前事实以 v1.40/v2.22 为准）：Phase 4D 提交后基线校正 + Phase 4E 精确范围定格（当时只改三份文档，无代码/测试变化）**；2026-11-14）：①**Phase 4D 已提交并推送**：`14ea269 feat: add authenticated image API shell`，HEAD 与 `origin/main` 一致；`c2ac253` 是 Phase 4C 的提交、仍为 4D 之前的基线。v1.32/v1.33/v1.34 中“transport shell 已落地于当前工作树、尚未提交”“代码基线仍为 `c2ac253`”的表述全部是**提交前历史快照**，不再代表当前基线；代码事实未变（三条对外端点、API Key 鉴权、固定 400・413 校验、`EMPTY_CATALOG` 空 models、合法请求固定 `503 upstream_not_configured`；仍无真实 adapter、无 `/media`、无媒体交付、无假图）。②**Phase 4E 精确范围定格（已批准、未实施）**：新增管理路由**共 4 条**——1 条 GET（`GET /admin/accounts`，分页 + 状态/来源筛选）+ 3 条 POST（`POST /admin/accounts/{account_id}/enable`、`.../disable`、`.../delete`）；管理面白名单由 Phase 4C 的 **9 条增至 13 条**，对外 API 仍 **3 条**、`/static` 不变；未实施前不得提前注册。③列表只渲染安全字段：本地 id 掩码、`source`/`status`/`plan_type`/额度重置时间/上次刷新/创建时间；**不得**渲染本地 `account_id` 明文、`jwt_sub`、`email_hash`、quota 快照 JSON、任何 secret/token。④与既有后台一致：未授权跳转/拒绝、CSRF 固定 403、must_change 仅允许改密/登出、会话 cookie 滑动规则（认证成功且不清理 cookie 的响应重发 `Max-Age=1800`）均沿用 Phase 4C；启用/禁用复用 `AccountService` 的 enable/disable，审计 `actor=admin`、`ip=None`。⑤删除固定在**同一** `POST /admin/accounts/{account_id}/delete` 路径做**双步确认**：首个不带 `confirm` 的请求只渲染确认表单、**不删除**；第二个携带固定 `confirm` 值与 CSRF 令牌才删除；复用 `AccountService` 删除审计与既有 FK 级联密文删除；不做批量、不做恢复、不新增迁移。⑥无导入、无凭据编辑/读取、无刷新/额度网络；F13 账号页扩展在代码与测试完成前仍为“已批准、未实施”，F1/F8/F11/F12 等不变。⑦**定向测试（实施时）**：accounts service/repository（`tests/test_accounts_service`，含 repository 语义）+ `tests/test_accounts_package` + admin routes/package（`tests/test_admin_routes`、`tests/test_admin_package`）+ `tests/test_app` + `bash scripts/verify-phase0.sh`，**不跑全量**；本切片不迁移，若实际跨迁移/启动边界由主会话另行授权。⑧本次只改三份文档：未运行测试、未执行 git add/commit/push 等写操作、无网络/Docker 操作，未访问或列出 `accountFile/`。`COMPLIANCE_BOUNDARIES.md` 升 **v2.17**、memory 同步。
> v1.34 变更（**历史快照（提交前文档事实校正；当前事实以 v1.40/v2.22 为准）；Phase 4D 文档事实矛盾修正（只改三份文档，无代码/测试变化）；2026-11-14**）：①现行互链统一为计划 v1.34 / 边界 v2.16，v1.32/v2.14 与 v1.33/v2.15 全部标为历史快照。②明确 transport shell 实际契约：`EMPTY_CATALOG` 无默认模型，当前生成与编辑的 shell 期都要求 `model` 为**非空合法文本**（去空白后 1..128 字符、拒控制字符），缺失/空值/非法类型固定 `400 invalid_model`；shell 不校验别名命中、不虚构默认模型，模型目录/默认模型状态变化后才另行定格。§5.3/§5.4 表格的 model 必填矛盾已改正为“是”。③multipart 表述校正：`app/api/multipart.py` 的**受限内存结构解析已实施**（boundary/总 body/重复 `image`/`mask`），但 MIME 类型白名单、真实图片解码与通用 OpenAI 完全兼容语义**仍未定格、不承诺**；删除“HTTP multipart 真实解码未实现”等过时说法。④`no-store`/`nosniff` 精确限定为 API router **主动生成的成功与固定错误响应**；不声称框架默认 404/405 等未命中响应也带头。⑤当前测试证据为 `python -m unittest tests.test_api_routes tests.test_api_errors tests.test_api_auth tests.test_api_package tests.test_app tests.test_admin_routes` = **Ran 134 tests, OK (skipped=24)**；114/22 为**历史修复前快照**，750/40 仅为 Phase 4C 历史全量；本次不运行全量。⑥F11/F12/F13 事实不变，不新增替代方案/人工路径/重评路线。`COMPLIANCE_BOUNDARIES.md` 升 **v2.16**、memory 同步。**无代码/tests/scripts/pyproject/migrations 改动，无网络/Docker/git 操作，未访问或列出 `accountFile/`。**
> v1.33 变更（**历史快照；当前事实以 v1.40/v2.22 为准；Phase 4D 收尾修复 + 定向复验；2026-11-14**）：①修复最后一个 content-length 解析阻断点——`app/api/routes.py` 的 `_read_body` 原先用 `str.isdigit()` 判定 `Content-Length`，而 `"²"`（`\xb2`）等非 ASCII Unicode 数字也满足 `isdigit()`，随后交给 `int()` 会抛出裸 `ValueError`；现改为**只接受 ASCII 十进制数字**（`isascii()` + `isdigit()` 双判定），任何非 ASCII 数字/上标数字/符号/空白/混合/空串/超长输入一律抛内部哨兵 → 固定 `413 payload_too_large`，既不泄露输入也不泄露异常文本；前导零仍正常接受（先剥零按位数比较，绝不把超长数字交给 `int`）。②`_parse_generation_payload` 的宽 `except Exception` 按审查建议**收窄为 `(UnicodeDecodeError, ValueError, RecursionError)`**：`MemoryError`/`AttributeError` 等程序缺陷不再被折叠吞掉，`KeyboardInterrupt` 等 `BaseException` 继续透传。③测试只补这两个局部点（`tests/test_api_routes.py`）：新增 4 个用例（malformed content-length 18 种输入、超限/恰好等于上限、`ValueError`/`JSONDecodeError` 折叠、`MemoryError`/`AttributeError` 不吞），删除原先依赖 `RuntimeError` 被折叠的旧用例；关键测试数字因此由 114/22 变为 134/24。④定向验证实际结果：`python -m compileall -q app/api tests/test_api_routes.py` OK；`python -m unittest tests.test_api_routes tests.test_api_errors tests.test_api_auth tests.test_api_package tests.test_app tests.test_admin_routes` = **Ran 134 tests, OK (skipped=24)**（本机缺 `fastapi`/`httpx`，TestClient 流程如实 skip）；`bash scripts/verify-phase0.sh` = `PHASE0-STATIC-CHECKS: PASS`；`git diff --check` 无输出（仅 CRLF warning）；**未运行全量**。`COMPLIANCE_BOUNDARIES.md` 升 **v2.15**（F11/F12/F13/F1/F8 占位事实不变，只回填本次修复与定向证据），memory 同步。**无迁移/配置/pyproject/Docker/compose/deploy 改动，无网络/Docker/git add/commit/push/依赖安装，未访问或列出 `accountFile/`。**
> v1.32 变更（**历史快照：测试数字 114/22 已由 v1.33 的 134/24 取代，当前以 v1.40/v2.22 为准；Phase 4D transport shell 实施记录**；2026-11-14）：①新增 `app/api/routes.py`（唯一对外 API 接线，仅 `GET /v1/models`、`POST /v1/images/generations`、`POST /v1/images/edits` 三条）与 `app/api/multipart.py`（受限内存 multipart 解析：整包按 `MAX_BODY_BYTES` 限制、不落盘/不写临时文件、无框架 import）；`app/api/errors.py` 新增唯一 413 固定规格 `payload_too_large`。②三条路由均先经既有 `app.api.auth.authenticate` + 每请求 `connect`/`FieldCipher.from_secrets_dir`/`ApiKeyService` 并在 `finally` 关闭连接；认证失败固定 401；`models` 返回 `{"object":"list","data":[]}`（由 `EMPTY_CATALOG` 派生，不虚构模型）。③生成只接受 JSON object、未知字段忽略，严格按 `Settings.max_body_bytes` 限流（超限固定 413），model 必填无默认；编辑只接受 multipart，保留重复 `image`/`image[]`（合计 1..16）、`mask` 最多 1、不落盘、不支持 URL/file_id/路径；契约错误固定 400；合法请求在 transport shell 固定 `503 upstream_not_configured`，不建 job、不读账号、不调 adapter、不产出 data。④`app/main.py` 只 include `admin_router` + `api_router` 并只 mount `/static`（v1.32 当时；Phase 5B 起为 admin+api+media 三个 router，`/static` 仍唯一挂载）；`scripts/verify-phase0.sh` 精确扩项为 admin 9 条 + API 3 条源码级白名单，仍禁 `/media`、health、chat、responses、anthropic、OAuth 回调、SSE/WebSocket。⑤队列默认 1/10/300 秒/`Retry-After` 5 秒仍**仅**为运行配置边界，未接账号调度，不声称已实际排队/并发。⑥当时定向验证实际结果（114/22 为历史修复前快照）：`python -m compileall -q app/api app/images tests/test_api*.py tests/test_app.py tests/test_admin_routes.py` OK；`python -m unittest tests.test_api_routes tests.test_api_errors tests.test_api_auth tests.test_api_package tests.test_app tests.test_admin_routes` = **Ran 114 tests, OK (skipped=22)**（本机缺 `fastapi`/`httpx`，TestClient 流程如实 skip）；`bash scripts/verify-phase0.sh` PASS；`git diff --check` 无输出（仅 CRLF warning）；**未运行全量**。`COMPLIANCE_BOUNDARIES.md` 升 **v2.14**（F11 为 partial：3 routes/鉴权/校验/models 空列表/合法生成与编辑固定 503；F12 对外媒体服务仍空；F1/F8 不变），memory 同步。**本次无迁移/配置/pyproject/Docker/compose/admin 代码改动，无网络/Docker/git add/commit/push/依赖安装，未访问或列出 `accountFile/`。**
> v1.31 变更（**历史批准快照（记录时尚未实施）；2026-11-14，只改三份文档**）：**批准并定格下一批两个可交付普通功能纵切片（本记录时均未实施）**——①Master 明确“继续完成所有不跨越当前边界的普通功能”，并给出默认：图片 API 开放但真实 adapter 未配置时固定 `503 upstream_not_configured`；队列默认全局并发 1 / 容量 10 / 最大等待 300 秒 / `Retry-After` 5 秒；图片结果默认留存 30 天；账号页只管理已有账号（列表/筛选/启用/禁用/删除），不导入、不编辑凭据；明确不实现低价值“设置注册表/运行时蓝图”单独切片。②**切片 A（Phase 4D，图片 API transport shell，已批准未实施）**：只新增 `GET /v1/models`、`POST /v1/images/generations`、`POST /v1/images/edits`；全部复用现有 API Key 鉴权与固定 OpenAI 错误体；`models` 可为显式空列表但仍必须鉴权；生成/编辑在完成现有 DTO 安全校验（含 `stream=true` 拒绝、编辑 ≤16 图/单图 ≤8 MiB）后，未配置真实 adapter 时**固定** `503 upstream_not_configured`，绝不输出假图、绝不读取账号凭据、绝不触上游；允许 `app/main.py`、`app/api` router 接线与 `scripts/verify-phase0.sh` 白名单精确扩项；**不得**新增 `/media`、health、chat、SSE/流式；队列默认值仅为运行配置边界，未接账号调度前**不得**声称已实际执行并发/排队。multipart 依赖已有生产 `python-multipart`，本机缺依赖时 TestClient 测试如实 skip。③**切片 B（Phase 4E，管理账号页，已批准未实施）**：只管理已有账号——`GET /admin/accounts` 分页 + 状态/来源筛选，`POST /admin/accounts/{account_id}/enable`、`POST /admin/accounts/{account_id}/disable`、`POST /admin/accounts/{account_id}/delete`（删除需二次确认）；安全展示，不渲染 email_hash / JWT sub / token / 任何 secret；**无**导入、无凭据编辑/读取、无刷新/额度网络请求；复用 `AccountService` 既有状态机与审计；首版**不加迁移**（仅在实际性能索引明确必要并经批准时才加）。④F11 由 `空（未实现）` 改为“已批准、未实施的 partial placeholder：transport shell 将固定 503”；F13 注明账号页扩展已批准未实施；F1/F8/F12/F14 等不变；`COMPLIANCE_BOUNDARIES.md` 升 **v2.13**、memory 同步。⑤后续媒体/图片库（签名 URL 有效期、磁盘水位等数值）仍需**单独定格**，本次不自作主张；30 天保留仅为**已批准的结果保留默认值**。⑥路由白名单后续按切片严格更新；测试遵守新规则：每子切片默认定向测试，只有同时跨越迁移/启动/公共路由/共享安全等多个边界时才由主会话明确授权一次最终全量。**本次只改三份文档：无代码/测试/路由/迁移/部署改动，未运行测试，无网络/Docker/git 操作，未访问或列出 `accountFile/`。**
> v1.30 提交后基线校正（**历史提交后基线快照；当前事实以 v1.40/v2.22 为准**；2026-11-14，只改三份文档）：Phase 4C 后台纵切片（单管理员后台 + API Key 生命周期 HTTP/UI 接线）已提交并推送，commit 为 `c2ac253 feat: add secure admin API key management`，HEAD 与 `origin/main` 均为它；当时以本文档 v1.30、`COMPLIANCE_BOUNDARIES.md` v2.12、`memory.md` 为基线。v1.29/v2.11 明确为**提交前准确性快照**，其功能/边界/测试事实（含最终全量 `Ran 750 tests, OK (skipped=40)`、F13 部分实现、F11/F12 仍空）全部沿用不变。本文不记录当前工作树状态，避免下次提交后过时。**无代码/测试/配置变化；本次未运行测试，无网络/Docker 操作，未执行 git add/commit/push，未访问或列出 `accountFile/`。**
> v1.29 准确性小修（**历史提交前准确性快照；当前事实以 v1.40/v2.22 为准**；2026-11-14，提交前；只改文档与 `app/admin/__init__.py` 文档字符串，无行为改变）：①修正包说明：核心服务无 HTTP，`routes.py` 是本包唯一精确白名单管理路由模块，无网络/上游/账号凭据读取仍成立；②删除无精确命令来源的 admin 聚合测试数字，只保留可精确归属的最终全量 `Ran 750 tests, OK (skipped=40)` 与定向 `python -m unittest tests.test_admin_routes tests.test_admin_package tests.test_admin_service tests.test_app` = `Ran 57 tests, OK (skipped=10)`；③记录本机 Windows 严格生产权限下已有 initial password 文件的真实重启路径无法验证且会 fail-closed（生产目标 Debian/POSIX，测试仅 `allow_non_posix`/mock 覆盖，不提供恢复/替代路径）；④F1–F16 事实、原因与占位不变，不新增替代方案/人工路径/重评路线；⑤计划 v1.29、边界 v2.11、memory 同步，v1.28/v2.10 明确为**历史最终验证快照**。**本次纯准确性修正，未运行测试、无网络/Docker/git 操作，未访问或列出 `accountFile/`。**
> v1.28 最终验证事实同步（**历史最终验证快照；当前事实以 v1.40/v2.22 为准**；2026-11-14，只改文档，提交前文档记录）：本切片（Phase 4C 单管理员后台 + API Key 生命周期 HTTP/UI 接线）的最终验证已完成。经管理者授权的本切片唯一一次最终全量：`python -m compileall -q app tests` OK；`python -m unittest discover -s tests -t .` = **Ran 750 tests, OK (skipped=40)**，即 **710 个未跳过测试通过**（不得写成 750 全部通过）；`bash scripts/verify-phase0.sh` PASS；`git diff --check` 无输出（仅 CRLF warning）。该全量是本切片跨迁移/bootstrap/共享安全/main 路由/static 脚本的唯一一次最终例外，后续局部修复应只跑定向测试。此前 `Ran 743 tests, OK (skipped=39)` 为局部收口前的历史基线；定向证据为 `python -m unittest tests.test_admin_routes tests.test_admin_package tests.test_admin_service tests.test_app` = `Ran 57 tests, OK (skipped=10)`。功能与边界不变：仅管理白名单路由 + `/static`；F13 部分实现，F11/F12 仍空；无 `/v1`、图片/媒体、账号导入、OAuth 回调、health/chat/SSE；无真实上游请求或真实凭据读取。**未验证**：FastAPI/httpx 运行时流程（依赖缺失 skip）、真实 HTTPS/浏览器 Cookie/CSRF、Docker/Caddy、真实 AES-256-GCM；POSIX 权限部分用例 skip。下一步不是设置注册表，而是在 Phase 5/6 范围内选择仍未实现的功能。
> v1.27 变更（**历史实施/收口快照：测试数字已被 v1.28 最终验证取代；当前事实以 v1.40/v2.22 为准**；2026-11-14，提交前文档记录）：Phase 4C 单管理员后台 + API Key 生命周期的 HTTP/UI 接线**已落地**——`app/admin/routes.py` 只注册 9 条精确白名单路由（根路径跳转、登录/登出/改密、设置页、API Key 列表/创建与 `{key_id}` 吊销），`app/main.py` 仅 include 该 router 并 mount `/static`，`docs`/`redoc`/`openapi` 仍为 `None`；`0005` 与 §11 一致（`admin_credentials`：`password_verifier`/`must_change`/`failed_attempts`/`locked_until`/`created_at`/`updated_at`；`admin_sessions`：`id`/`token_hash`/`created_at`/`last_seen_at`/`idle_expires_at`/`absolute_expires_at`；CSRF 由服务端派生、不是 DB 列）。登录前独立 `__Host-` 预登录 cookie（600s），登录后 `__Host-` 会话 cookie（Secure/HttpOnly/SameSite=Lax/Path=/、Max-Age=1800）；认证成功且不清理 cookie 的管理响应重发同名 cookie 以实现 30 分钟闲置滑动，绝对 12 小时仍由数据库拒绝；登出/改密成功清除 cookie，认证或 CSRF 失败、未认证请求、登录前 cookie 路径不重发。全非 GET CSRF、强制改密、API Key 一次性展示/幂等吊销、统一 `no-store` 已接入；`scripts/verify-phase0.sh` 对 admin router 源码做 9 条装饰器精确集合 + 禁用公共路由扫描。**测试证据**：`compileall` OK、`verify-phase0.sh` PASS；全量 `Ran 743 tests, OK (skipped=39)` 是**局部收口前的历史基线**；局部收口后当时只有定向证据 `57 tests OK (skipped=10)`（命令见 v1.28/v1.29 记录）；当时最终全量尚待管理者按跨迁移/启动/路由/安全边界例外执行一次最终全量（该次全量已由 v1.28 完成：`Ran 750 tests, OK (skipped=40)`）。真实 HTTPS/浏览器 Cookie/CSRF、Docker 未验证。仍无 `/v1`、图片/媒体、账号导入、OAuth 回调、health/chat/SSE。
> v1.26 变更（**历史批准快照：记录时尚未实施；当前实施事实以 v1.40/v2.22 为准**）：**批准下一个代码纵切片（单管理员后台 + API Key 生命周期），本记录时尚未实施**——①Master 明确优先实现真正功能，并明确搁置/撤销低价值“设置注册表/运行时蓝图”方向（该方向不进入本切片，也不保留为待办）；②本切片只冻结 §13 Phase 4C 列出的管理路径：首启单管理员、`GET/POST` 登录、`POST` 登出、`GET/POST` 改密、`GET` 设置页、`POST` 创建/吊销 API Key、根路径安全跳转；**不新增** `/v1`、图片/媒体、账号导入、OAuth 回调等任何端点；③安全定格：首启生成随机初始密码到密钥卷内固定初始化文件（`0400` + app UID，日志只记路径不记值），DB 只存密码 verifier，首登强制改密并在成功后删除初始化文件；标准库 `PBKDF2-HMAC-SHA256`（600000 迭代、16B 随机 salt、32B derived key、版本化编码）；密码 12..256 UTF-8 bytes、拒控制字符；不存储/显示/记录明文；④会话/CSRF：服务端会话只存 token 的域隔离摘要，cookie 为 `__Host-` + `Secure`/`HttpOnly`/`SameSite=Lax`/`Path=/`，闲置 30 分钟滑动、绝对 12 小时；全部非 GET 校验 CSRF（登录用独立预登录 cookie + 派生表单 token，认证后用会话派生 token）；改密清除全部会话；登录失败 5 次后 60 秒起指数退避、上限 15 分钟、通用失败消息；⑤设置页只展示安全 view（name/prefix/times/status），新建 token 只在同一不缓存 HTML 响应中展示一次；创建/吊销复用既有 `ApiKeyService`（审计 `actor=admin`、`ip=None`），新增只读 list 查询且**不改 `api_keys` schema**；不扩 `audit_log.action`，登录/会话不新增审计事件；⑥数据/路由：新增 forward-only `0005`，仅管理员 credentials/sessions 表及索引，不改旧迁移；允许接入 FastAPI/Jinja2/StaticFiles 与该管理路由，`docs`/`openapi` 仍关闭；`app/main.py` 的禁路由静态检查改为**只允许上述管理路由 + 静态路由**的显式白名单，不放宽为任意路由；⑦`COMPLIANCE_BOUNDARIES.md` 升 **v2.8**（F13 改为 `已批准、未实施`，目标为“部分实现 placeholder：仅单管理员认证与 API Key 管理；账号/图片管理仍空”；F11/F12 仍空；F1–F8/F14–F16 不变），memory 同步；⑧验收预案见 §13 Phase 4C。**本记录只改三份文档：无代码/测试/路由/迁移/部署改动，无网络/Docker，未读取或列出 `accountFile/`。**
> v1.25 变更：**最终文档口径校正（只改文档，无功能改变）**——①全量测试表述统一为命令输出语义 `Ran 648 tests, OK (skipped=31)`（其中 617 个未跳过测试通过），不再把跳过数并列成通过数；`test_api_*.py` **111**、`test_images_*.py` **163**、`test_api_keys_*.py` **56** 均为 0 skip 定向结果，保留；历史版本条目明确标注为历史快照；②`COMPLIANCE_BOUNDARIES.md` 升 **v2.7**：按该文件自身“不含 endpoint/header 细节”承诺，抽象 F9/F11/F13 名称中的 endpoint 前缀、公开探测名与模板文件名，改为“非图片对话/流式/公共探测能力”“图片 API HTTP 服务”“管理 HTTP 服务/会话/CSRF”等抽象功能名；F 条目数量与原因/占位事实不变，不新增替代或路线；③memory 同步。**无代码/路由/依赖/迁移改动。**
> v1.24 变更（历史快照：测试数字表述已由 v1.25 校正，当前以 v1.40/v2.22 为准）：**文档精确化（只改文档，无功能改变）**——①`COMPLIANCE_BOUNDARIES.md` 升 **v2.6**：按其自身“无 endpoint/request header 细节”声明，去掉“已实施切片”与 F12 中的具体媒体路径字符串（改为“受限媒体路径语法”）和请求头字面量（改为“固定凭据头解析 + 鸭子类型服务认证桥，仅调用 `verify`、不 import 具体服务类”），F8/F12/F15 占位事实不削弱；②修正 §12 与内部实现的矛盾：内部 DTO 已定格 prompt ≤4000 字符、单个 bytes 输入 ≤8 MiB、编辑图结构性 ≤16 上限（`app/images/models.py`），但 HTTP multipart/MIME 真实解码与公开请求体语义仍未实现、不构成服务；§5.3 的 prompt 长度上限已直接写为内部 DTO 定格值（不再悬空指向 §12），§5.4 同步；③签名纯函数已实现 HMAC-SHA256/严格 input 校验，但媒体读取路由/DB/storage/对外交付仍空，不宣称 public API 已可用；④测试数字按 glob 重叠口径记录：`test_api_*.py` **111** = Phase 4B `app/api` 专属 **55**（`test_api_auth.py` 28 + `test_api_errors.py` 21 + `test_api_package.py` 6）+ `test_api_keys_*.py` **56**（同批用例被两个 glob 同时匹配，不可相加），`test_images_*.py` **163**，全量 `Ran 648 tests, OK (skipped=31)`；⑤Phase 4A“本切片未实施 queue/签名/目录”明确限定为“Phase 4A 切片当时”，并修复紧贴 blockquote 的 Markdown 空行；memory 同步。**无代码/测试/路由/上游/依赖/迁移/部署改动。**
> v1.23 变更（历史快照：测试数字口径与 §5.3/§12 表述已由 v1.24/v1.25 校正，当前以 v1.40/v2.22 为准）：**同步 Phase 4B 最终文档事实与最终真实测试数字**——①确认 Phase 4B 为**已实施纯内部框架**（无 HTTP 路由）：`app/api` 固定错误规格 + `Authorization: Bearer`/`x-api-key` 头解析 + 服务认证桥（含直接值对象与恶意 `Iterable` fail-closed）、`app/images` validated DTO/空 catalog/无默认模型、Adapter Protocol + `Unconfigured`、严格 HMAC 媒体签名（无路由、无 I/O，含硬编码 known-answer 测试）、纯同步有界 FIFO（无 worker/线程/async/DB/凭据，含到期/槽位语义）；②运行时接口事实：头认证桥**不是 HTTP middleware**，签名纯函数**不是媒体服务**，FIFO **不是 worker**，均不构成可用图片服务；③真实测试数字：全量 `Ran 648 tests, OK (skipped=31)`、`test_api_*.py` **111 OK**、`test_images_*.py` **163 OK**、`test_api_keys_*.py` **56 OK**、`verify-phase0.sh` PASS，本次新模块 unittest 无 skip；真实 AES/Docker/FastAPI TestClient/真实上游/多线程多进程仍未验证；④`Retry-After` 按代码精确：内部 `ErrorSpec` 默认 1 秒、`queue_full` 可安全配置 1..3600，无 HTTP 路由故不构成对外承诺，历史“建议 5–30”标注为历史未生效；⑤`COMPLIANCE_BOUNDARIES.md` 升 **v2.5**（F8/F12/F15 准确 placeholder，F11/F13 保持空且明确无 routes），memory 同步；v1.21/v2.3 保留历史批准快照，v1.22/v2.4 测试数字降为历史快照。**只改文档：无代码/测试/迁移/部署改动，无路由/上游/假图/网络。**
> v1.22 变更（历史快照：其中 625/152/99 等测试数字已被 v1.23 的 648/163/111 取代，当前状态以 v1.40/v2.22 为准）：**回填 Phase 4B 已实施内部框架层（无 HTTP 路由）的文档状态**——①Phase 4B 由“已批准、未实施”改为“已实施内部框架层”，精确记录实际模块与语义：`app/api`（固定错误规格 + `Authorization: Bearer`/`x-api-key` 头解析 + 只调用现有 `ApiKeyService` 的服务认证桥）、`app/images`（生成/编辑 DTO、空 catalog/显式模型条目、错误类型、Adapter Protocol + `Unconfigured`、HMAC 媒体签名纯函数、纯同步内存有界 FIFO）；②明确仍无 HTTP 路由：`app/main.py` 与 `scripts/verify-phase0.sh` 未改，无 `/v1`、`/media`、`/admin`，无网络/DB/凭据读取/真实 adapter/假图 runtime/worker 线程/async/迁移；`pyproject.toml` 仅新增 `app.api`、`app.images` 两包；③`COMPLIANCE_BOUNDARIES.md` 升 **v2.4**（F8/F12/F15 回填准确 placeholder，F11/F13 仍空且明确无路由；代码基线不绑定当时尚未产生的 commit hash）；④memory 升 v1.22 并记录真实测试数；v1.21/v2.3 保留为历史批准快照。**本记录只同步文档与实际已完成代码；真实 AES/Docker/FastAPI/真实上游仍未验证。**
> v1.21 变更（历史批准快照：当时尚未实施，v1.22 已回填）：**批准下一代码切片（内部框架层，无 HTTP 路由）**——①新增 Phase 4B，精确定格五个纯内部框架槽位：`app/api` 纯 Python 契约（OpenAI 风格固定错误对象/映射 + `Authorization: Bearer`/`x-api-key` 头解析与安全认证桥接，桥接只调用现有 `ApiKeyService`，不引入 FastAPI 路由/依赖注入/HTTP 响应对象）、`app/images` 纯 Python 契约（生成/编辑 DTO、空模型目录/显式模型条目类型、输入/输出错误类型，不含真实模型名/上游请求/凭据读取/图片生成）、进程内有界 FIFO 纯内存实现（容量/全局并发 1–4/账号并发固定 1/任务状态/取消/过期/回压，不启动 worker/后台线程/任务循环、不持久化、不接 HTTP、不读账号凭据）、upstream Adapter Protocol + `Unconfigured` placeholder（无网络 import，调用只抛固定 not-configured/not-implemented，fake 仅限 test 文件，生产包不输出假图片）、媒体签名纯函数（HMAC 签名/验签/到期/路径约束/恒时比较，不注册 `/media` 路由、不读写媒体、不生成图片记录）；②明确不变：无 `/v1`、`/media`、`/admin` 路由，不改 `app/main.py` 路由面与 `scripts/verify-phase0.sh` 禁路由检查，不引入真实上游 adapter/网络/真实凭据/验证自动化，无迁移、不建 `images`/`import_sessions` 表，不引入 Redis/Celery/broker/multiworker，不实现 runtime fake 结果；③边界清单预期变化（**后续实现后**才生效，当前仍为 `空（未实现）`）：F8、F12、F15 由空调整为准确 placeholder（Protocol+Unconfigured／签名纯函数／内存 FIFO），F11（无路由）与 F13 保持空，不写替代方案/人工流程/重新评估；④`COMPLIANCE_BOUNDARIES.md` 升 **v2.3**，memory 同步。**无代码改动：本记录只批准下一代码切片，当前仓库仍无 `app/api`、`app/images`、FIFO、Adapter Protocol、签名函数实现，无路由/上游/依赖/迁移。**
> v1.20 变更：文档措辞精确化（业务代码与框架范围不变）——①三处文档的清单结构说明统一为“编号 + 功能名称/原因/当前占位状态（表格 4 列）”，F1–F16 编号列保留；②§11 中 `images`/`api_keys`/`import_sessions` 的占位说明明确限定为“截至 Phase 3”（`api_keys` 已在 Phase 4A 由 `0004` 创建）；③`COMPLIANCE_BOUNDARIES.md` 升 **v2.2**，memory 同步。未新增替代方案、人工路径或评估路线。**无代码改动：无路由/上游/依赖/迁移。**
> v1.19 变更：文档事实/分类精确化（业务代码与框架范围不变）——①`read_temporary_credentials` 的说明改为中性“服务层占位，不构成 adapter/接线承诺”；②账号/OAuth 的替代式状态措辞改为中性“授权状态异常/标记”；③显式阶段路线措辞改为“保持占位”，不承诺路线；④风险表中的上游可用性缓解表述改为框架当前不实现真实 adapter、非生产承诺；⑤`COMPLIANCE_BOUNDARIES.md` 升 **v2.1**（原因列加类别前缀，F11–F13 属框架范围），memory 同步。**只改文档：无代码改动，无路由/上游/依赖/迁移。**
> v1.18 变更：按 Master 目标把本文重述为**框架规范**——①明确本文只定义结构、接口与空缺，不承诺交付可运行的全功能产品；②`/v1`、图片生成/编辑、媒体签名读取与管理面 HTTP 路由**当前均未实现**，不得视为可用服务；③Phase 4 之后的目标改为定义接口/错误/队列/适配器槽位与占位，**不交付真实上游功能**；Phase 5–7 改为框架规范/占位规划，不再表述为生产部署承诺；④OAuth 只保留本地校验骨架，本地凭据导入不再被写成受限功能的可用路径；保留既有已实现解析/校验骨架的事实；⑤`COMPLIANCE_BOUNDARIES.md` 重构为单一“无法实现功能清单（框架基线）”并升 v2.0，memory 同步。**业务代码未变：无新增路由/上游/依赖/迁移。**
> v1.17 变更：API Key 验证语义加固（不改业务范围）——`verify` 的授权结论改为线性化在**事务/Savepoint 内一条无值变更的条件 `UPDATE ... WHERE id=? AND key_hash=? AND revoked_at IS NULL` 之后**：顶层由 `BEGIN IMMEDIATE` 建立写锁事务，外层已有事务时用唯一 `SAVEPOINT` 做同一条件写以强制取得/确认写锁，随后在同一持锁期间权威重读；外层旧只读快照的写锁升级失败（`SQLITE_BUSY_SNAPSHOT` 等）或条件写不命中一律 fail-closed，不因 `last_used_at` 处于 60s 节流而返回过期 active view；条件写不改任何列值、不改变节流语义、不写审计。新增 fake-only 回归测试：`conn1` 建 deferred 只读快照 → `conn2` 吊销并提交 → `conn1` 调 `verify` 必须 fail-closed（无有效视图、不触碰 `last_used_at`、无多余审计），并保留顶层撤销序列化、`BEGIN IMMEDIATE`+`SAVEPOINT` 成功、未知 token 不取写锁用例。`COMPLIANCE_BOUNDARIES.md` 升 **v1.4**（修复 L2/L3：事实表不再写“仅文档维护”、A9 明确全部 7 个具名卷），memory 同步。**不新增运行时路由/上游能力/依赖/迁移；真实 AEAD 仍未实测。**
> v1.16 变更：Phase 4A 提交前记录补全——明确 `verify` 的安全验证语义：①顶层调用以 `BEGIN IMMEDIATE` 写锁事务形成权威吊销判定；②未知/格式错误 token 只走无锁快筛，不进入事务、不抢写锁；③调用方已有外层事务时使用唯一 `SAVEPOINT`，遇 `SQLITE_BUSY_SNAPSHOT` 等不满足写锁的快照/锁冲突必须 fail-closed、不返回有效视图。新增 fake-only 回归测试：另一连接持 `BEGIN IMMEDIATE` 时，未知/垃圾 token 仍立即返回固定错误，且当前连接不进入事务/不试探写锁。`COMPLIANCE_BOUNDARIES.md` 升 **v1.3** 回填 API Key 当前事实，memory 同步。**业务范围不变：不引入真实上游/路由，无新增依赖/迁移；真实 AEAD 仍未实测。**
> v1.15 变更：文档维护——`COMPLIANCE_BOUNDARIES.md` 升 **v1.2**：①标题明确区分“文档基线（本计划 v1.15）”与“代码基线（Phase 4A / API Key 提交前实现，历史快照）”；②修复 A5 失效的“§13 Phase 4 可信代理”交叉链接，改指本计划 §3.1 网络边界、§10.1、§14.1 第 5 条与 v1.6 变更记录；③新增 **A9 安全/运维基础设施边界**（禁 Redis/Celery/外部或持久化队列与多 worker；禁 `down -v`/`volume prune`/`system prune --volumes` 等删除命名卷的运维操作），并同步其 A/B/C/D 映射、当前事实表、普通待办区分与审查检查表。**这只是既有硬不变式（§8.2、§10.2、§14.1 第 10/12 条）的文档映射加固，业务范围不变**；无代码/迁移/部署变更。
> v1.14 变更：文档基线纳入 `COMPLIANCE_BOUNDARIES.md` v1.1——Master 明确要求把“因安全/合规边界未做部分”作为**独立、尽可能详细、长期维护**的清单，与本计划/memory 同步维护；该文件状态改为“已由 Master 确认作为维护基线”，其 §2.1 区分当前代码/验证状态与预期行为（明确 HTTP 路由、上游 adapter、签名媒体路径、`pending_manual_oauth` 自动转入等均未实现）。**实现任何涉及真实凭据、上游、OAuth、验证/反自动化、网络出口、API 暴露面的功能前必须先核对该文件**；三处不一致时停下并按 §15 对齐。**业务 API 范围不变**（仍只有 `GET /v1/models`、两张图片端点、签名媒体读取与管理面）。
> v1.13 变更：Phase 4A 首个可提交切片——**（历史：当时记录过参考上游方向，v1.18 起不再推进）**；始终不实现验证/风控/浏览器绕过（不读取 `accountFile/`、无 captcha/MFA/PoW/Turnstile/UA/TLS 指纹、无浏览器自动化）。本切片只建立 API Key 前置能力：①新增 forward-only `0004_api_keys.sql`，创建 `api_keys`（32hex 本地 id、64hex 域隔离 `sealed_digest` 唯一、固定 12 字符安全展示前缀、1..64 UTF-8 字节且禁控制字符的 name、created/last_used/revoked 时间戳）；并在**同一迁移内**以“建新表 → 复制旧行 → 删旧表 → 重命名 → 重建索引”安全扩展 `audit_log.action` 白名单（新增 `api_key.create` / `api_key.revoke`），旧审计行、索引与 AUTOINCREMENT 序列保留，不修改历史 0001–0003。②新增无 HTTP/网络/路由/日志的 `app/api_keys`（models/repository/service）：`secrets` 生成 `sk-lite-` + ≥32 个 URL-safe 字符，明文只在 `create` 返回一次；repr/异常/审计不含明文、hash、完整 prefix 或用户 name；`verify` 拒绝空/控制/非 ASCII/超过 256B，按 hash 查表并用 `hmac.compare_digest` 恒时比较，未知/吊销/格式错误内部固定安全码且绝不回显输入；有效验证仅以 60s 固定间隔用单条条件 UPDATE 更新 `last_used`；`revoke` 幂等且仅首次写审计。③本切片**不新增任何路由、网络适配器或上游请求**，不实现验证绕过；未改 account 凭据读取、Docker/Caddy/OAuth。④新增 fake-only 迁移/服务/包边界测试，并更新受迁移版本影响的既有测试。
> v1.12 变更：按独立审查修正 OAuth 错误归一化——①`app/oauth/parser.py` 对 `urlsplit` 的 `ValueError`（含畸形 IPv6）统一转固定 `OAuthError(INVALID_CALLBACK)`，覆盖 callback URL 与 configured redirect URI 解析，不回显原始异常/URL；②`app/config.py` OAuth URL 解析同样将 `ValueError` 统一转 `OAuthConfigError`（`enabled_for` 直接调用与 `from_environment` 路径），错误文本只含变量名与固定规则、不回显输入；③新增 fake-only 回归测试覆盖畸形 IPv6 callback、redirect/endpoint（direct `enabled_for` 与 `from_environment`）均无裸 `ValueError`/原始 URL 泄露；④将原先过宽的“disabled 零 DB 写入”修正为精确语义：OAuth `start`/`complete` disabled 时不写 OAuth 会话或账号；bootstrap 仍可独立 purge 已有过期会话。业务范围未变。
> v1.11 变更：Phase 3 **OAuth 安全骨架**（skeleton only）——①新增 `OAuthSettings`（显式 `client_id`/`redirect_uri`/授权端点/token 端点/可选 scope/TTL 600s[60..1800]/max_sessions 8[1..32]）；全部 URL 仅 https、无 fragment/userinfo，redirect URI 不得带 query/fragment；**不推导/不猜测**任何端点；缺配置→`not_configured`、部分/非法→`invalid_config`，均自动禁用且不让 APP 主启动失败；不含/不读取 `client_secret`。②新增 forward-only `0003_oauth_sessions.sql`：只存 32hex session id、state/admin subject/redirect URI 的域隔离 HMAC、PKCE verifier 的 AEAD 密文与时间/消费字段；未消费必须 verifier 完整，消费后 verifier 全部 NULL；state_hash partial unique + expires/consumed 索引。③新增无 HTTP/网络的 `app/oauth` 包：`start` 生成 state + PKCE(S256) 并写入 hash/密文，返回隐藏授权 URL 的 `OAuthStartView`；`complete` 严格解析完整 callback URL（https、scheme/host/port/path 严格一致、拒绝 fragment/重复/未知参数、error 固定码、≤4096 字节）或 raw code（必须绑定当前管理员 session，`state_verified=False`）；消费用条件 UPDATE 保证仅一次成功并清空 verifier，成功码固定 `validated_no_exchange`。④OAuth disabled 时 start/complete 返回固定 `oauth_disabled`，不写 OAuth 会话或账号；bootstrap 仍可独立 purge 已有过期会话（失败 fail-fast，不依赖 OAuth 已配置）。⑤**本阶段无生产 exchanger、无 token 兑换、无账号/凭据写入、无 HTTP/API/admin 路由、无窗口控制、无 MFA/验证码/邮箱自动化、无 OAuth 参数猜测**；`pending_manual_oauth` 仅保留既有状态机，真实 refresh 分类/账号恢复保持未实现。⑥新增 fake-data 测试覆盖 config/schema/start/complete/parser/TTL/一次性/并发 claim/purge/上限/repr/错误/DB 无明文/包边界；Phase 0–2 测试继续通过。业务范围未变。
> v1.10 变更：按独立审查修复 Phase 2 导入核心的安全与生命周期缺口——①Master 定格 imports 暂存目录**总容量硬上限 32 MiB**（单文件仍 8 MiB、TTL 1 小时、深度 4、候选 1000；均只允许调小），`stage` 前清理过期普通文件并保证“现有 + 本次”不超限，超限安全失败且删除半成品；②清理时机固定为“bootstrap 启动一次 + 每次暂存前”，**本阶段无定时后台任务**（不声称已实现定时调度），启动清理失败 fail-fast 阻止启动；③`read` 遇已过 TTL 的文件先删除再返回固定 `staged_not_found`；④`stage` 对 `BaseException`（含取消/中断）一律先删半成品：`KeyboardInterrupt`/`SystemExit`/`asyncio.CancelledError` 原样传播，其余异常映射固定 `staged_io_error`；⑤`confirm`/`confirm_staged`/`cancel_staged` 必须由调用者显式传入 `confirmation_token`，用 `hmac.compare_digest` 恒定时间比较“调用者 token / `PreparedImport` token / 由私有绑定重算的 token”，验证不通过**不删文件、不入库**；⑥已验证的暂存确认在**DB 整批创建之前**删除暂存明文（成功/DB 失败/异常均不留明文），删除失败则不进入 DB 写入并返回固定 `staged_delete_failed`；上游账户返回形状不符契约时返回固定 `commit_contract_error`（**不误称未写入**）；⑦`prepare_staged` 的 kind/mode 解析等全部异常均在删除保护内；预览阶段账户层/密码器异常固定为 `preview_failed`；⑧TXT 规则写明“忽略空行、行首尾空白会 trim、内部空白令 token 无效”；非 mapping `credentials`/同容器别名覆盖的丢弃计数更准确（仍不保留值、不扩白名单）；⑨确认令牌在 Phase 2 只存在于进程内准备对象 + 未来 HTTP 会话层使用，**当前无外部端点**；`PreparedImport` 构造格式检查不等于安全性，真正安全性来自 HMAC。业务范围未变。
> v1.9 变更：Phase 2 完成「受限解析/暂存 → 预览 → 整批原子确认入库」子阶段——①Master 定格上限 **8 MiB / 4 层容器 / 1000 候选**，超限为硬错误（不截断、不静默丢弃）；②extractor 同一对象既是候选又含已知封套时**保留候选并继续仅遍历 `accounts`/`items`/`data`**，未知键仍绝不扫描；③预览三态 `valid`/`duplicate`/`invalid`，重复依据只回固定安全码（account_id/jwt_sub/email/batch），**只显示按固定优先级首次命中**、不承诺列出全部依据；④`AccountService` 新增只读 `find_duplicate_basis`/`preview_duplicate_bases` 与整批原子 `create_accounts`（外层 `BEGIN IMMEDIATE`、内层唯一 `SAVEPOINT`，**同一事务先预检 DB 重复 + 批内重复再创建**，任一重复/约束/加密失败整批回滚）；⑤新增 `app/imports/service.py`（`ImportService`：HMAC 绑定 + 确认令牌、确认时重校验绑定后调用整批原子接口，DB 新重复/绑定不符/写失败统一固定安全错误并提示重新预览）；⑥暂存文件在确认/取消/解析或确认异常时一律删除，纯内存预览不触碰文件；⑦五种导入格式（CPA / Sub2API / 通用 JSON / txt / Session·Codex，对应六种 `source_type`）共用同一白名单 extractor+adapter；核心字段严格白名单、可选元数据只丢弃并计入告警/丢弃计数；⑧**无 HTTP 路由、无 `import_sessions` 持久化、无服务端会话状态、无网络调用**；导入公开对象/异常/日志不含候选、token、email、路径或原始 JSON。业务范围未变。
> v1.8 变更：按独立审查修正 Phase 1 账户层——①`accounts.id` 明确 `TEXT PRIMARY KEY NOT NULL`（32 位小写 hex CHECK 不变）；②JWT `sub` 只从 `access_token` 本地无验签解析，`AccountCandidate` 删除可写 `jwt_sub`，不接受导入候选声称字段；③`AccountService` 外层事务用 `BEGIN IMMEDIATE`，已有事务时用唯一 `SAVEPOINT`，嵌套安全；④只把 accounts 去重列的唯一约束映射为 `DuplicateAccount`，其他 CHECK/FK/NOT NULL/UNIQUE 统一安全 `AccountError`；⑤构造服务时断言 `PRAGMA foreign_keys=ON`；⑥`sealed_digest` 先从 AES 主密钥以独立域标签派生 HMAC 子密钥再计算，且明确 Phase 1 仅单 `key_version=1`、无 keyring/轮换；⑦bootstrap 在密钥校验后、打开 DB 前 fail-fast 检查 AES-GCM 后端；⑧导入契约修正为 V1 只落 credentials/account_id/email/plan_type/disabled，其余字段显式丢弃并只计数；`AccountCandidate.disabled` 仅接受真正 bool；⑨状态图改写为实际冻结状态机，预览只承诺按优先级首次命中的重复依据。
> v1.7 变更：Phase 1 已实施——新增 forward-only `0002_accounts.sql`（`accounts` / `account_secrets` / `audit_log` 及 partial unique/索引/CHECK）；新增无路由的 `app/accounts` 服务边界（models / jwt / repository / service），凭据字段级 AEAD 加密入库、去重顺序固定 account_id → JWT `sub` → 规范化 email HMAC、冻结状态机（同态/非法均零写入）、审计仅固定 actor/action/本地 UUID/IP、手动刷新仅追加审计并返回 `not_implemented`（零网络）；`FieldCipher` 增加域隔离 `sealed_digest` 并延迟 `cryptography` 导入；Phase 2 的 CPA/Sub2API **扁平 + 嵌套**导入器仍为待实施，业务范围未变。本机缺 `cryptography`/Docker，真实 AES-GCM 与容器实测未完成（见 memory）。
> v1.6 变更：Phase 0 最后加固——①bootstrap 在密钥 ensure 后**必须按生产规则校验**（32 字节 + POSIX `0400` + 属主 app UID），既有坏长度/不合规权限同样阻止启动；仅本机 fake-data 单测可显式 `allow_non_posix=True`，main 绝不传；②entrypoint 既有密钥文件明确为**归一化属主/模式至 app UID + 0400，绝不修改内容**；readiness 不再声称绝对零文件影响（SQLite 只读 WAL 打开可能产生自身 `-wal`/`-shm`）；③AEAD `from_dict` 的 `key_version` 仅接受真正 int；④只读 DB URI 用 `Path.as_uri()` 百分号编码；⑤Dockerfile 移除 `--forwarded-allow-ips "*"`，Phase 4 再按 Caddy 网络收紧可信代理；⑥静态校验新增上述约束。业务范围未变。
> v1.5 变更：Phase 0 骨架按独立审查定格——app 增加**仅出站**的 `egress` 网络（上游图片请求未来需直连，app 同时连 `internal`+`egress`，仍无宿主端口）、密钥规则收紧为**唯一 0400 + 属主 app 运行 UID**（不再接受 0440 组读）、readiness **完全无副作用**（只读迁移状态、不建表、不写 probe 文件）、`RESULT_MAX_BYTES` 贯通 compose/.env/config；业务范围未变。
> v1.4 变更：Phase 0 已定格应用栈（Python 3.12 slim + FastAPI/Uvicorn 单 worker + Jinja2/原生 JS + 标准库 `sqlite3` + forward-only SQL 迁移 + AES-256-GCM + Caddy 2.8 + exec 就绪命令），详见 §3.4；业务范围未变。
> 语言与风格：界面文案中文，代码/字段名英文。视觉遵循 `design.md` 的企业简洁风。
> 本文档**不包含任何凭据值、示例文件名或真实账号信息**；只描述字段名、结构与规则。

---

## 1. 文档状态与范围

### 1.1 目标（框架优先）

本项目的目标是搭建**安全、可审查、可扩展、空缺明确的框架**，不是交付可运行的全功能产品。当前代码包含 Phase 0–4B 的服务边界/内部框架，以及 Phase 4C 的**单管理员后台 + API Key 管理 HTTP/UI 接线**（仅白名单管理路由与静态资源）；Phase 4D 的**图片 API transport shell** 已实施并已随 `14ea269` 提交推送（仅三条对外端点、全部 API Key 鉴权、models 空列表、合法生成/编辑固定 `503 upstream_not_configured`，不构成可用图片服务）；Phase 4E 的**管理已有账号**子集已实施并随 `54929ab feat: add safe account management page` 提交推送（`GET /admin/accounts` 分页 + 状态/来源筛选、启用/禁用/删除共 4 条管理路由，管理白名单 13 条，定向验证；无导入/凭据编辑/读取/刷新）；Phase 5A 的**设置持久化运行参数**已实施并随 `d6c67a8 feat: add persistent runtime settings` 提交推送（复用既有 `settings`、固定 8 键、无迁移/无新增 audit action，管理白名单 14 条；持久化不等于已执行）；Phase 5B 的**媒体结果存储/签名读取**已实施并已随 `c83427f feat: add secure media storage and delivery` + `76efaca test: update media router package assertions` 提交推送（切片唯一最终全量 v1.45）：`/v1` 三端点与唯一公开签名媒体读取路由 `GET /media/images/{image_id}` 均已注册，媒体存储/读取已实现，但图片生成/编辑仍固定 `503 upstream_not_configured`（无真实 adapter，无运行时图片产物）；`app/main.py` include `admin_router` + `api_router` + `media_router` 三个 router，`/static` 为唯一静态挂载；v1.57 已实施账号导入后台入口 4 条管理路由（管理员主动上传 `POST /admin/accounts/import`、预览页 `GET /admin/accounts/import`、确认 `POST /admin/accounts/import/confirm`、取消 `POST /admin/accounts/import/cancel`，无独立 GET 预览 API 路由；仍无导入历史/重算/导出，无真实凭据读取/解密），OAuth 回调、health/chat/SSE 仍无路由。依赖受限上游、真实凭据或自动化验证的能力一律保持未实现/占位（见 `COMPLIANCE_BOUNDARIES.md` v2.40）。

- 框架内定义（不承诺实现）OpenAI Images 兼容 API 的接口形状与错误语义；
- 框架内定义（不承诺实现）**轻量单管理员管理面**的页面与鉴权槽位；
- §1.2 的 API/媒体/管理面路由已按当前清单接线，但 `/v1` 仍是无真实 adapter 的 **503 transport shell**，不构成可用生图服务；媒体读取、管理面与账号导入入口仅按已实施范围提供（见 §4.4 与 §11 第 18 条白名单）。

### 1.2 范围内（In Scope，框架槽位）

| 类别 | 内容 |
|---|---|
| API | `GET /v1/models`、`POST /v1/images/generations`、`POST /v1/images/edits`（全部要求 API Key） |
| 媒体交付 | `GET /media/images/{id}?exp=...&sig=...`：短期签名图片读取路径，**不属于 API 操作面**，签名本身是唯一凭据 |
| 管理面 | 单管理员登录、`/admin/accounts`、`/admin/images`、`/admin/settings`；图片下载走管理员会话路径 |
| 账号 | 账号元数据与状态机、本地文件解析/导入槽位；额度、刷新与重新认证仅为槽位 |
| 存储 | SQLite（WAL）、私有媒体目录、具名持久卷 |
| 部署 | Docker Compose 两容器（app + Caddy）、自动 HTTPS、备份与升级回滚流程（部署配置、运维步骤与固定包装命令已交付，见 `RUNBOOK.md` / `scripts/ops.sh`；Docker/Caddy/HTTPS 未实跑，属外部验证，见 §4.4） |

> **当前状态（v1.58；当前能力概览）：** 对外 API 仅注册 Phase 4D 的三条路由：`GET /v1/models`（鉴权后返回 `EMPTY_CATALOG` 派生的空列表）、`POST /v1/images/generations`（JSON）、`POST /v1/images/edits`（multipart）；全部 API Key 鉴权，契约错误固定 400、body 超 `Settings.max_body_bytes` 固定 413，合法请求在 transport shell 固定 `503 upstream_not_configured`。因此 `/v1` 仍**不构成可用图片服务**（图片生成/编辑固定 503，无真实 adapter）；媒体结果存储与唯一公开签名读取路由 `GET /media/images/{image_id}` 已实现（Phase 5B）。Phase 4C 的管理面已注册精确白名单：根路径跳转、登录/登出/改密/设置页与 API Key 创建/吊销 + `/static`，`app/main.py` include `admin_router` + `api_router` + `media_router` 三个 router，`/static` 为唯一静态挂载。Phase 4B 的纯内部契约（固定错误规格、头解析、DTO、空目录、Adapter Protocol + `Unconfigured`、签名纯函数、纯同步有界 FIFO）无业务语义变化：适配器仍为未配置占位，队列未接账号调度，头认证桥不是 middleware、签名纯函数不是媒体服务、FIFO 不是 worker。Phase 4E（管理账号页的已有账号子集）已实施：`GET /admin/accounts`（固定页大小 25、状态/来源筛选、掩码展示）与 `POST .../enable`、`.../disable`、`.../delete`（双步确认），管理面共 23 条路由（Phase 5A 新增 `POST /admin/settings/runtime`，Phase 5C 新增 5 条图片库路由，v1.57 新增 4 条账号导入入口路由）；账号导入入口 4 条已接线（上传/预览/确认/取消），仍无导入历史/重算/导出、无凭据编辑/读取、无刷新/额度网络。Phase 5A（设置持久化运行参数）已实施并随 `d6c67a8` 提交推送（持久化不等于已执行）；Phase 5B（媒体结果存储/签名读取）已实施、已随 `c83427f`+`76efaca` 提交推送并完成本切片唯一最终全量（v1.45：`Ran 1014 tests, OK (skipped=72)`，942 个未跳过测试通过）：`0006_images.sql` + `app/media` 安全存储 + 唯一公开签名读取路由；图片库/一次性下载令牌/软删除与批量删除已按 Phase 5C 实施并随 `eb3a814` 提交推送（v1.47 实施；v1.52 为提交前最终验证快照，记录本切片唯一最终全量已通过，见 §13）；真实 adapter 仍无，不生成图片。

### 1.3 明确不在范围内（Out of Scope，硬性）

- `GET /healthz` 或任何无需鉴权的公开探测端点；
- 任何未鉴权的 `/v1/*` 端点，包括挂在该前缀下的图片文件路径（图片读取只走 §5.5 的媒体交付路径）；
- `POST /v1/chat/completions`、`POST /v1/responses`、Anthropic 兼容层；
- 网络搜索、聊天对话、PPT/PSD 生成、可视化生成工作台；
- 对外 SSE / 流式响应（仅返回最终 JSON）；
- 多用户、RBAC、团队、计费、配额售卖；
- 远程连接已有 Sub2API 实例（只做**本地文件上传**导入）；
- 验证码识别、MFA/2FA 自动化、邮箱取码自动化或任何验证绕过；
- 原始 Token 导出 / 复制 / 展示；
- Redis、Celery、外部队列、持久化任务队列、浏览器自动化（无 headless browser）；
- 宿主侧 Python/Node/Nginx/Postgres/Redis 依赖。

### 1.4 读者

实施者（worker/reviewer）、部署者（Master）。阶段验收以本文第 13 节的分阶段口径为准。

---

## 2. 安全门槛（开发前必须先完成，Phase 0 阻断项）

1. 仓库中 `accountFile/` 目录存放**未脱敏的真实凭据样本**。
2. 开发前**必须**：
   - 将其加入 `.gitignore`；
   - 将其加入 `.dockerignore`；
   - 确认 Dockerfile **绝不 `COPY` 该目录**，镜像构建上下文不包含它；
   - 确认任何脚本/CI 不上传、不打包、不打印该目录内容。
3. 该目录在实际实施中**不得被读取、列出、复制或解析**（包括本地格式确认）；程序、测试与 AI 代理流程都不得把它作为输入源。字段结构只按脱敏文档与构造假数据约定。测试一律使用构造的假数据。
4. 违反以上任一条即视为**阻断**：停止开发，先修门槛。

---

## 3. 架构

### 3.1 拓扑

```
Internet ──► Caddy (80/443, 自动 HTTPS, 仅反代) ──► app (internal 网络, 无宿主端口)
                                                     ├─ HTTP API  (/v1/*，全部要求 API Key)
                                                     ├─ 媒体交付  (/media/images/*，签名校验，非 API 操作面)
                                                     ├─ 管理面    (/admin/*，会话鉴权)
                                                     ├─ 模板 + 原生 JS 静态资源
                                                     ├─ 单 worker 调度器（进程内队列）
                                                     └─ SQLite (WAL) + 私有媒体目录

app ──► egress 网络（非 internal，仅 app 接入）──► 上游直连出站（未来图片请求）
Caddy ──► edge 网络（公网入站/ACME 出站） + internal 网络（访问 app:8080）
```

网络边界（v1.5 定格）：`internal` 为 `internal: true`（无外网出口，Caddy↔app）；`edge` 承载 Caddy 公网入站/ACME；`egress` 为非 internal bridge，**只连接 app**，仅用于出站，不暴露任何入口、无代理。

### 3.2 组件约束

- **app**：单进程单 worker 单体应用，包含 HTTP 服务、服务端模板渲染、静态资源、调度器、SQLite 访问、清理任务。**不使用 React/Next/Node 前端**；页面为服务端模板 + 原生 JavaScript + 少量 CSS。
- **Caddy**：只做 TLS 终止与反向代理，不做业务逻辑、不做鉴权、不落业务数据。
- **app 不映射宿主端口**（compose 中仅 `expose`，由 Caddy 通过内部网络访问）。
- **app 网络**：同时接入 `internal`（与 Caddy 通信）与 `egress`（仅出站，非 internal bridge）；`egress` 只连接 app，不发布端口、不提供入口、不配代理。Caddy 只接入 `edge` + `internal`，**不得**接入 `egress`。
- **SQLite**：WAL 模式、单写者；迁移由应用启动时执行；写操作串行化。
- 运行时与框架**已在 Phase 0 定格**（见 §3.4）：Python 3.12（`python:3.12-slim-bookworm`）+ FastAPI + Uvicorn 单 worker；Jinja2 服务端模板 + 原生 JavaScript/CSS；标准库 `sqlite3` + forward-only SQL 迁移；字段级 AEAD 为 AES-256-GCM；容器内 exec 型就绪检查 `python -m app.readiness`。定格结果同时记入项目 memory。

### 3.3 模块划分（逻辑）

| 模块 | 职责 |
|---|---|
| `api` | `/v1/*` 路由、API Key 鉴权、OpenAI 兼容错误格式、速率/队列回压 |
| `admin` | 登录/会话/CSRF、账号/图片/设置页面与表单处理 |
| `oauth` | 授权会话与本地校验槽位（state/PKCE、一次性消费；不执行真实兑换） |
| `import` | 上传临时区、格式探测与 adapter、预览、确认入库、临时文件清理 |
| `accounts` | 账号状态机、额度、轮换、刷新、重新认证 |
| `crypto` | 字段级 AEAD、主密钥加载（Phase 1 仅单 `key_version=1`；多版本轮换未实现） |
| `images` | 结果私有存储、稳定随机 URL、保留策略、清理与最低可用空间检查 |
| `queue` | 进程内小内存 FIFO、并发控制、超时与取消 |
| `storage` | SQLite schema/迁移、备份、磁盘水位 |
| `logging` | 结构化日志与脱敏 |

### 3.4 定格技术选型（v1.4 / Phase 0 结论）

| 维度 | 定格结果 | 约束 |
|---|---|---|
| 运行时 | Python 3.12，基础镜像 `python:3.12-slim-bookworm`，非 root 运行 | 非 Node；镜像内无浏览器与编译器工具链 |
| Web 框架 | FastAPI + Uvicorn，`--workers 1` | 单进程单 worker；仅 Caddy 反代到 `app:8080` |
| 页面 | Jinja2 服务端模板 + 原生 JS + 少量 CSS | 无 React/Next/Node、无前端构建链 |
| 数据库 | 标准库 `sqlite3`，WAL | `foreign_keys=ON`、`busy_timeout=5000` |
| 迁移 | forward-only SQL 文件 + `schema_migrations` | `app/migrations/NNNN_name.sql`；每个迁移单事务执行并记录版本；启动时执行、可重入 |
| 字段级加密 | AES-256-GCM，12 字节随机 nonce，带 `key_version` | AAD 固定绑定 field/record_type/record_id/key_version |
| 反向代理 | Caddy 2.8（固定版本 tag，非 `latest`） | 只做 TLS 与反代，不做业务健康探测 |
| 就绪检查 | 容器内 exec `python -m app.readiness` | 不监听 HTTP、不生成密钥、不写业务记录；**本服务不建表、不写 probe 或业务数据**；SQLite 只读 WAL 打开可能产生自身 `-wal`/`-shm` 辅助文件 |
| 资源上限 | `MAX_BODY_BYTES` + `RESULT_MAX_BYTES` | compose 显式传入（默认 8388608 = 8 MiB）；`.env.example` 仅为非敏感默认值 |
| 交互式文档 | 关闭 | 不暴露 schema 文档端点 |

> 仍未定格的是**上游协议细节与请求/结果上限的最终取值**（保留在 §12）；正式镜像 digest 与 registry 发布属非必要，未纳入待办。

---

## 4. 功能清单

> **当前状态（v1.58）：** §4.1 的三个对外端点已按 Phase 4D transport shell 接线（API Key 鉴权 + 固定错误体 + 空 models + 合法请求固定 503）并随 `14ea269` 提交推送，但仍不构成可用图片服务；媒体存储/签名读取已实施并随 `c83427f`+`76efaca` 提交推送（Phase 5B 最终全量见 v1.45），图片库管理、下载令牌、单删与批量软删除已按 Phase 5C 实施（v1.47 实施；v1.52 记录本切片唯一最终全量已通过 `Ran 1088 tests, OK (skipped=80)`，1008 个未跳过通过；v1.51 为最终验证前快照；5C 未实施项仅重算历史、恢复与真实生图）；§4.2 账号页的**已有账号子集**已由 Phase 4E 实施并随 `54929ab` 提交推送（列表/筛选/启用/禁用/删除，共 4 条管理路由，管理白名单 9→13，定向验证），设置持久化运行参数（Phase 5A）已实施并随 `d6c67a8` 提交推送，媒体结果存储/签名读取（Phase 5B）已实施并完成本切片唯一最终全量（v1.45：`Ran 1014 tests, OK (skipped=72)`，942 个未跳过测试通过）；账号导入后台入口 4 条管理路由已接线（上传/预览/确认/取消，白名单 19→23）。当前未完成事项只按 §4.4 四类口径记录：导入历史/重算/导出与凭据编辑/读取/解密归“非必要、未纳入待办”，不是待开发功能。

### 4.1 API

- 文生图（JSON）与图片编辑（multipart）；
- 鉴权：`Authorization: Bearer <key>` 或 `x-api-key: <key>`；
- 响应支持 `b64_json` 与短时效签名 URL 两种形式：显式 `b64_json` 返回 base64，显式 `url` 返回签名 URL；未指定时按模型目录声明的默认格式处理（Phase 0 定格，建议默认 `url`）；
- 队列满/过载回压（`429` + `Retry-After`）；当前内部规格仅有 `queue_full` 携带 `retry_after`：缺省固定 1 秒，可安全配置 1..3600（非法值回退 1）；三条 `/v1` 端点已注册但队列未接账号调度，故不构成对外承诺；
- 统一 OpenAI 风格错误体。

### 4.2 管理面

- 单管理员登录（会话 Cookie + CSRF），登出；
- 账号页：指标卡、筛选、分页表、批量操作、导入弹窗（本地文件 + OAuth）、简洁进度；（当前已实现：账号列表/筛选/启用/禁用/删除 + 导入入口独立页面（上传→预览→确认/取消，仅本地文件一种）；OAuth 导入、批量操作、指标卡为未实现槽位，非必要、未纳入待办）
- 图片库：预览、下载、单删/批删、按 `state`/`format` 筛选 + `page` 分页（默认只 `active`；**时间范围筛选与保留状态筛选未实现，属非必要、未纳入待办**）；
- 设置页：并发、队列、保留策略、API Key、模型别名。（当前已实现：固定 8 键运行参数与 API Key 管理；模型别名与其余设置项为未实现槽位，非必要、未纳入待办）

### 4.3 后台任务（低频；当前无定时后台任务）

> 当前不引入调度器/线程/async/broker，清理只在启动与写入/暂存前被动执行；定时调度属非必要，不纳入待办。

- 过期图片/媒体清理：**已实现**为 bootstrap 迁移后一次 + 每次新增媒体结果写入前（无定时调度，且不纳入待办）；
- 账号额度/状态刷新与轮换：依赖真实上游与真实凭据，**边界内不实现**（F8/F14）；
- 导入临时文件 TTL 清理：**已实现**为启动一次 + 每次暂存前（TTL 1 小时）；定时调度同样不纳入待办；
- SQLite 备份：**已实现**为按需维护命令 `python -m app.backup {create|verify|restore}`（配 `scripts/ops.sh` 与 `RUNBOOK.md`）；迁移前快照是 RUNBOOK 手工停机步骤（§10.3 不在 bootstrap 自动备份），定时/自动保留份数不纳入待办。

### 4.4 框架收尾与未完成功能（v1.58 当前清单）

> 当前目标是以“安全、可审查、可部署的框架”为准，不交付全功能产品。以下四类是未完成事项的**唯一**当前口径，不构成新的实施路线。

1. **必要开发：无。** 不存在会阻断启动/readiness、既定用户流程、认证与数据完整性或既定验收的代码缺口。
2. **外部验证（不等于功能未完成）**：GitHub CI 首次远端运行；Docker/Debian/POSIX 实机（权限位、`O_NOFOLLOW`、真实符号链接）与真实 arm64；Caddy/HTTPS 与真实浏览器；FastAPI/httpx 的 HTTP/TestClient 流程（本机缺依赖时用例如实 skip）；`cryptography` 的真实 AES-GCM 运行时流程；停机快照/升级/恢复的真实演练。这些都是在目标环境验证既有实现，不新增功能。
3. **明确边界内不实现（引用 F1–F16）**：真实上游 adapter（F8）、真实凭据读取（F1）、浏览器自动化（F5）、验证码/MFA（F3/F4）、OAuth 真实 token exchange（F7）、网络规避（F6）、命名卷删除（F16）等；条目、原因与占位状态一律以 `COMPLIANCE_BOUNDARIES.md` F1–F16 为准，不写替代方案。当前生成/编辑在无真实 adapter 时固定 `503 upstream_not_configured`，绝不伪造图片。
4. **非必要/未纳入待办（只列类别与原则）**：导入历史/重算/导出；凭据编辑/读取/解密；图片恢复/缩略图/时间范围筛选；定时清理调度、云或远程备份、自动保留份数；registry 发布与镜像 digest 管理；CI 文案或 action SHA 优化。原则：不阻塞启动、既定用户流程或验收，故不做，也不承诺时点。

---

## 5. API 契约

> **当前状态（v1.58）：** 本章为**接口规范 + Phase 4D transport shell（已随 `14ea269` 提交推送）**；`/v1/models` 返回 `EMPTY_CATALOG` 派生的显式空列表（仍需鉴权），图片生成/编辑在完成鉴权与 DTO 安全校验后固定 `503 upstream_not_configured`（无真实 adapter，绝不伪造图片）；媒体签名读取已由 Phase 5B 实施（`GET /media/images/{image_id}`，不属 `/v1` 路径，见 §5.7/§12）。transport shell **不构成可用图片服务**。

所有 `/v1/*` 端点均要求鉴权，未通过返回 `401` + OpenAI 风格错误体。API 操作端点仅三个：`GET /v1/models`、`POST /v1/images/generations`、`POST /v1/images/edits`。

图片读取不属于 `/v1/*`：它走独立的**媒体交付路径** `GET /media/images/{id}?exp=...&sig=...`，签名与过期时间即唯一凭据，不要求 API Key，也不构成 API 操作面。

### 5.1 鉴权

- 请求头二选一：`Authorization: Bearer <api_key>` 或 `x-api-key: <api_key>`。
- 同时提供且不一致 → `401`。
- 服务端只保存 API Key 的**哈希 + 前缀**用于比对与展示，明文仅在创建时展示一次。
- 管理面接口不使用 API Key，使用会话 Cookie + CSRF 令牌。
- **已实现的是纯内部契约**：`app/api/auth.py` 只做头字符串解析（`Authorization: Bearer` / `x-api-key`）与服务层认证桥接（按鸭子类型调用认证服务的 `verify`，不 import 具体服务类）。它**不是 HTTP middleware**，不注册路由、不构造 HTTP 响应；上没有 HTTP 接线时不存在可用鉴权服务。

### 5.2 `GET /v1/models`

返回 OpenAI 兼容列表，内容来自设置页的模型别名表与内置映射：

```json
{
  "object": "list",
  "data": [
    { "id": "<model-alias>", "object": "model", "created": 0, "owned_by": "chatgpt2api-lite" }
  ]
}
```

- 只列出已启用/可路由的模型；
- 不暴露上游内部模型名、账号、额度等敏感信息。
- **Phase 4D transport shell（已实施）**：目录为 `EMPTY_CATALOG` 派生的**显式空列表**，不虚构模型；即使返回空列表也**必须**先通过 API Key 鉴权。

### 5.3 `POST /v1/images/generations`

`Content-Type: application/json`

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `model` | string | 是 | shell 期必须为非空合法文本（去空白后 1..128 字符、拒控制字符）；缺失/空值/非法固定 `400 invalid_model`。当前 `EMPTY_CATALOG` 无默认模型，不校验别名命中、不虚构默认；模型目录状态变化后再定格 |
| `prompt` | string | 是 | 非空；内部 DTO 已定格 ≤4000 字符（`MAX_PROMPT_CHARS`，见 §12）；公开请求体语义（编辑侧的 MIME 白名单/真实图片解码）仍未定格、不构成服务 |
| `n` | int | 否 | 默认 `1`，上限受设置与上游能力约束（默认 1–4） |
| `size` | string | 否 | 透传上游支持的尺寸集合（见 §12） |
| `quality` | string | 否 | 若上游不支持则忽略并记录 |
| `response_format` | string | 否 | 显式 `b64_json` → base64；显式 `url` → 短时效签名 URL；未指定 → 按模型目录声明的默认格式（Phase 0 定格，建议默认 `url` 以减小 API 响应内存）。绝不虚构上游默认 |
| `stream` | bool | 否 | 传 `true` 直接 `400`（不支持流式） |

未知字段：忽略（不报错），但**不得**透传为上游敏感参数。

**Phase 4D transport shell（已实施）**：`model` 必须是**非空合法文本**（当前无默认模型，缺失/空值固定 `400 invalid_model`）；完成上述字段/DTO 校验与 API Key 鉴权后，因未配置真实 adapter，固定返回 `503 upstream_not_configured`；body 超 `Settings.max_body_bytes` 固定 `413 payload_too_large`；不生成假图、不读取账号凭据、不触上游。

### 5.4 `POST /v1/images/edits`

`Content-Type: multipart/form-data`

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `image` | file（可重复） | 是 | 重复字段名 `image`，或使用 `image[]` |
| `mask` | file | 否 | 可选遮罩，尺寸须与首图一致 |
| `prompt` | string | 是 | — |
| `model` | string | 是 | 同文生图：shell 期必须为非空合法文本，缺失/空值固定 `400 invalid_model` |
| `n` | int | 否 | — |
| `size` | string | 否 | — |
| `response_format` | string | 否 | 同文生图：显式 `b64_json` / 显式 `url` / 未指定时按模型目录默认格式 |
| `stream` | bool | 否 | `true` → `400` |

约束：

- 同时支持重复 `image` 与 `image[]` 两种写法；
- **最多 16 张图**，超出 → `400`（结构性上限，已在内部 DTO 定格）；
- 单个输入 bytes 上限已在内部 DTO 定格为 1..8 MiB（`MAX_IMAGE_BYTES`）；**受限内存 multipart 结构解析已实施**（boundary/总 body/重复 `image`/`mask` 的结构性校验，见 §13 Phase 4D），但 **MIME 类型白名单、真实图片解码与通用 OpenAI 完全兼容语义仍未定格、不承诺**（见 §12）；
- 输入图与遮罩写入媒体卷 `tmp` 子目录或等价持久受限目录，任务结束（成功/失败/超时/取消）一律删除；启动时清理陈旧临时文件。

**Phase 4D transport shell（已实施）**：编辑端点只接受 multipart（`app/api/multipart.py` 受限内存结构解析：boundary、总 body、重复 `image`/`mask` 的结构性校验；整包按 `Settings.max_body_bytes` 限制、不落盘/不写临时文件；MIME 类型白名单与真实图片解码不含在内；生产依赖 `python-multipart` 仍保留）；`model` 必须为非空合法文本（缺失/空值固定 `400 invalid_model`）；完成 16 图/单图 8 MiB/`stream=true` 等既有 DTO 校验与鉴权后，因未配置真实 adapter 固定 `503 upstream_not_configured`；不支持 image URL/file_id/任意路径，不写媒体、不读账号凭据、不触上游。

### 5.5 响应

```json
{
  "created": 0,
  "data": [
    { "b64_json": "<base64>" }
  ]
}
```

或

```json
{
  "created": 0,
  "data": [
    { "url": "<signed-url>" }
  ]
}
```

- `url` 为**稳定媒体 URL**：`/media/images/<32hex>`，随机 ID 即能力凭据；不接受 query；绝对路径基于必填的 `public_base_url` 生成。
- **媒体交付路径不是 API 操作面**：它不挂在 `/v1/*` 下，不校验 API Key，随机 ID 即唯一凭据；后台/管理面下载走管理员会话鉴权路径。
- 不存在签名/过期语义；已软删除/过期图片统一 404。
- `public_base_url` 为设置/部署必填项，须与 Caddy 域名及 TLS 一致；**不得**从请求的不可信 `Host`/`X-Forwarded-Host` 头推导。
- 不返回上游原始响应中的任何凭据、账号、请求 ID 等内部信息。
- **Phase 4D 不包含媒体交付**：签名 URL 与 `/media` 读取不在本切片内；结果默认留存 30 天见 §8.3，签名 URL TTL 已定格为默认 600 秒/上限 3600 秒（Phase 5B 已实施，定向验证）。

### 5.6 错误格式

```json
{ "error": { "message": "...", "type": "invalid_request_error", "param": null, "code": null } }
```

| 场景 | HTTP | 备注 |
|---|---|---|
| 缺少/错误凭据 | 401 | `authentication_error` |
| 参数非法（含 >16 图、非法 mask、`stream=true`） | 400 | `invalid_request_error` |
| 模型未映射 | 400 | 指明可用模型别名 |
| 队列满 | 429 | 历史建议（未生效）：带 `Retry-After`。当前内部 `ErrorSpec` 缺省固定 1 秒，`queue_full` 可安全配置 1..3600；队列未接账号调度，不构成对外承诺 |
| 磁盘水位低于阈值 | 429 或 507 | 明确"磁盘空间不足"语义，**不**删除永久图片 |
| 请求体或单任务结果超过上限 | 413 或 400 | 明确错误信息；若客户端允许 `url` 则仅交付签名 URL，不无界缓冲结果 |
| 无可用账号 | 503 | 槽位定义（未生效）：附 `Retry-After`；当前内部规格只有 `queue_full` 携带 `retry_after`，且队列未接账号调度 |
| 上游 adapter 未配置 | 503 | Phase 4D（已实施 transport shell）：鉴权与 DTO 安全校验后固定 `upstream_not_configured`；不触上游、不输出假图 |
| 上游失败 | 502/504 | 不泄露上游凭据与内部堆栈 |

### 5.7 不提供的端点

`/healthz`、`/v1/chat/completions`、`/v1/responses`、任何 Anthropic 形状端点、任何 SSE 端点，以及任何未鉴权的 `/v1/*` 图片读取路径。

就绪检查只用容器内 **exec 型诊断命令**（Phase 0 定格为 `python -m app.readiness`），不监听 HTTP 端口；Docker `restart` 只依赖主进程退出；Caddy **不做**业务健康探测。

---

## 6. 管理面

### 6.1 登录与会话

**当前状态（v1.31）：以下 Phase 4C 定格已按白名单接入 HTTP/UI。** 本切片只有单管理员，无多用户/角色/注册。

- **首启初始化**：无管理员凭据时**幂等**生成随机初始密码，写入密钥卷内**固定初始化文件**（文件名是代码常量，不随环境变化）；文件 `0400` 且属主为 app 运行 UID（组与其他用户不可读）；日志只记录文件路径，**不记录明文**；DB 只保存密码 verifier。
- **密码 verifier**：标准库 `hashlib.pbkdf2_hmac("sha256", ...)`，**600000** 迭代、随机 **16 字节** salt、**32 字节** derived key，版本化编码（算法/版本 + 迭代数 + salt + derived key），比较使用恒定时间函数。密码长度 **12..256 UTF-8 bytes**，拒绝控制字符。不保存/不显示/不记录明文密码。
- **首登强制改密**：仍使用初始化密码时，仅允许访问改密页与登出；改密成功后删除初始化文件。**不提供初始密码恢复/替代路径**（本切片不新增该能力）。
- **会话**：服务端会话只存 token 的域隔离摘要（不存 token 明文）；Cookie 为 `__Host-` 前缀 + `Secure`、`HttpOnly`、`SameSite=Lax`、`Path=/`；**闲置 30 分钟滑动**续期（服务端 `last_seen`/`idle` 与浏览器 cookie `Max-Age=1800` 同步）、**绝对 12 小时**上限（仅由数据库拒绝，路由层不写入/不延长）；登出清除当前会话，**改密清除该管理员全部会话**。会话 cookie 只在认证成功且不清理 cookie 的管理响应上重发同名 `Max-Age=1800` cookie（设置页 GET、强制改密跳转、API Key 创建成功/校验错误、吊销成功）；登出/改密成功清除 cookie，认证或 CSRF 失败、未认证请求、登录前 cookie 路径不重发。未用真实浏览器验证 Cookie 行为。
- **CSRF**：所有非 GET 请求校验令牌；登录使用独立预登录 cookie + 由其派生的表单 token，认证后使用会话派生 token；校验失败固定 `403`。
- **登录失败限速**：连续失败 5 次后从 **60 秒**起指数退避，上限 **15 分钟**；统一使用**通用失败消息**（不区分账号是否存在/密码错误）；不做不可恢复锁定。
- **日志与错误**：不记录密码、token、verifier、salt 或初始化文件内容；错误响应不回显输入。
- 管理面路由集合当前为 **13** 条（Phase 4C 白名单 9 条 + Phase 4E 精确扩项 4 条：1 条 `GET /admin/accounts` + 3 条 POST `.../enable`、`.../disable`、`.../delete`），对外 API 仍 3 条、`/static` 不变；不新增其他管理端点，未获批准的扩项不得注册。

### 6.2 页面与信息架构

**当前状态（v1.58）：** Phase 4C 已实现登录/登出/改密、设置页 API Key 安全 view 与创建/吊销，以及根路径安全跳转；`/admin/images` 已由 Phase 5C 实施（列表/会话预览/一次性下载令牌/单删与批量软删除，v1.47 实施；v1.52 记录本切片唯一最终全量已通过，v1.51 为最终验证前快照）；`/admin/accounts` 的已有账号管理子集已由 v1.31 批准、v1.36 实施、v1.37 复审局部一致性修复，并已随 `54929ab` 提交推送；设置页其余项（模型别名等）仍为未实现槽位（非必要，未纳入待办）；账号导入入口 4 条管理路由已于 v1.57 接线。设置持久化运行参数（Phase 5A）已实施并随 `d6c67a8` 提交推送；媒体结果存储/签名读取（Phase 5B）已实施并随 `c83427f`+`76efaca` 提交推送；Phase 5C 未实施项仅重算历史、恢复与真实生图。视觉遵循 `design.md`（`#1e40af` 主蓝、`#f8fafc` 画布、白卡 + 1px 描边 + 12px 圆角、焦点环带 offset、动效 ≤200ms）。复用上游账号页的**信息架构**，但实现为服务端模板 + 原生 JS，不引入前端框架。界面只保留必要文字，不加解释性段落。

**`/admin/accounts`**

> **Phase 4E 定格（v1.31 批准、v1.35 精确化、v1.36 实施）**：本切片只管理**已有账号**，新增管理路由**共 4 条 = 1 GET + 3 POST**——`GET /admin/accounts`（分页 + 状态/来源筛选）、`POST /admin/accounts/{account_id}/enable`、`.../disable`、`.../delete`（同一路径双步确认）；管理面白名单 **9 → 13** 条，对外 API 仍 3 条、`/static` 不变。**不导入、不编辑或读取凭据、不刷新额度/不触网络**；安全展示只渲染本地 id 掩码/`source`/`status`/`plan_type`/额度重置时间/上次刷新/创建时间（**禁止**本地 `account_id` 明文、`jwt_sub`、`email_hash`、quota JSON、任何 secret/token）；启用/禁用复用 `AccountService`（`actor=admin`、`ip=None`），未授权/CSRF/must_change/cookie 滑动与既有后台一致；删除首请求只渲染确认表单且不删除，第二个带固定 `confirm` + CSRF 才删除；不做批量/恢复，首版不新增迁移。上述 4 条路由与安全列表/掩码/双步删除已在 v1.36 实施（定向验证）：列表零解密、零凭据密文表访问，`page` 非正整数或超出最大页固定 400；下列批量操作、导入弹窗、重新认证、刷新等仍为未实现槽位。

- 指标卡：账号总数、可用、额度受限/耗尽、授权状态异常、异常；
- 筛选：状态、来源类型（CPA / Sub2API / 通用 JSON / txt / Session / Codex / OAuth）、关键词（邮箱掩码或标签）；
- 分页表：账号标识（掩码）、类型、状态、额度、恢复时间、上次刷新、操作；
- 行操作：刷新、启用/禁用、重新认证（OAuth）、删除；
- 批量操作：批量刷新、批量启用/禁用、批量删除（二次确认）；
- 导入弹窗：两个入口——「本地文件导入」「OAuth 授权导入」，附简洁进度（短轮询内部 JSON，不用 SSE）；
- 本地文件导入**必须**提供解析模式选择：「自动识别」/「CPA」/「Sub2API」/「通用账号 JSON」。自动识别**只**决定展示来源与默认映射，实际每条记录仍走 §7.2 的统一白名单规范化；管理员能在导入前看到来源/有效/重复/无效计数，**不显示任何凭据值**；
- 表格中**只显示掩码信息**，无原始 Token 展示/复制/导出。

**`/admin/images`**

- 列表/网格：缩略图预览、尺寸、大小、创建时间、到期时间（仅展示由全局规则派生的到期时间或“永久”）与状态；**已实现列表只展示掩码 `id`/格式/字节/创建时间/到期时间/状态，缩略图与尺寸仍为未实现槽位**；
- 操作：预览、下载（经会话鉴权）、单删、批量删除（二次确认）；
- **内容路由**：预览与下载只走管理面内部路由 `GET /admin/images/{id}/content`（`mode=inline` 预览 / `mode=attachment` 下载，响应带 `Content-Disposition` 与 `X-Content-Type-Options: nosniff`），要求有效管理会话；GET 不靠 CSRF 令牌（§6.1 只校验非 GET），改用**会话绑定的一次性下载令牌**（v1.40 定格：仅在管理会话授权下签发，绑定 `image_id` + `download` 用途、一次性、有效 **300 秒**；只存/比较域隔离摘要，**不写 token 明文**；**不得**与对外签名媒体 URL 互相代偿）防跨站链接盗取内容；该令牌随 `/admin/images` 实现，**已按 Phase 5C 实施（v1.47 实施；v1.52 记录切片唯一最终全量已通过，v1.51 为最终验证前快照）**；该路由与对外签名路径 `GET /media/images/{id}?exp=...&sig=...` **严格区分**：前者需管理会话、不出现在 API 输出，后者不要求会话、签名即唯一凭据；
- 筛选：**当前仅实现 `state` + `format`（+ `page` 分页，默认只 `active`）**；**时间范围筛选与保留状态筛选仍未实现**——`/admin/images` 只接受状态/格式白名单值与页码，传时间范围或保留状态类参数不生效。

**`/admin/settings`**

> **Phase 5A 参数白名单（已按 v1.41 实施并随 `d6c67a8` 提交推送）**：只把下列运行参数落到既有 `settings` 表（**不新增迁移、不改表结构**）：队列全局并发 `1`（1..4）、队列容量 `10`（1..10000）、最大等待 `300` 秒（1..86400）、`Retry-After` `5` 秒（1..3600）、结果保留 `30` 天（1..3650）、磁盘最小可用字节 `1073741824`（1048576..1099511627776，即 1 MiB..1 TiB）。SQLite 值覆盖内置默认；**缺失 key 走内置默认，已存在的非法已保存值必须 fail-closed（固定设置错误，不静默回落、不自动改写）**；`POST /admin/settings` 更新上述全部值，**不新增 audit action、不新增迁移**，认证/CSRF/`must_change` 与既有后台一致；**固定白名单，不接受任意 key、任意 JSON 结构或模型目录编辑**；模型别名、导入上限等其余项仍为槽位。未接真实队列/媒体前，参数仅为持久化配置边界，不得声称已实际执行。

- 全局并发：1–4；
- 队列：容量、最大等待时间；
- 图片保留：**仅一个全局策略**（保留 N 天 / 永久），默认规则只影响新图；不提供单图“设为永久”或每图 override；「重算历史」是**唯一**能把既有永久图重新纳入全局到期规则的显式管理员操作，按钮需**二次确认**并先显示将影响的数量；
- **API Key（Phase 4C 范围）**：列表只显示安全 view（name/prefix/created/last_used/status），不显示 token/hash；创建时 token **只在同一不缓存 HTML 响应中展示一次**（`Cache-Control: no-store`）；吊销幂等；创建/吊销复用既有 `ApiKeyService`（审计 `actor=admin`、`ip=None`），新增只读 list 查询且**不改 `api_keys` schema**；**不扩 `audit_log.action`**，登录/会话不新增审计事件；其余设置项仍为槽位；
- 模型别名：别名 → 上游模型映射，启用/禁用；
- 签名 URL TTL（默认 600 秒、上限 3600 秒）与磁盘水位阈值（v1.40 起可配：比例 0.01..0.99 默认 0.10、字节 1048576..1099511627776 默认 1073741824）已定格为 Phase 5B 范围；必填 `public_base_url`（须与 Caddy 域名/TLS 一致，不从 `Host` 头推导）、导入条数/文件大小上限仍待定格；
- 保存即生效（不需要重启），并写入 `settings` 表。

### 6.3 OAuth 槽位（仅本地骨架，不提供真实授权导入）

**当前状态（v1.25）：只有本地校验骨架。** `app/oauth` 实现 `start`/`complete` 的本地 state/PKCE 校验与一次性消费（成功码 `validated_no_exchange`），未接任何真实端点、无 token 兑换、无账号/凭据写入、无 HTTP 路由与前端。未显式配置官方允许的 `client_id`/`redirect_uri`/端点时固定 `oauth_disabled`。

框架约束（不是实现承诺）：

- 只允许显式配置、官方允许的 OAuth/PKCE 参数；不推导、不猜测任何端点或参数；
- **无独立回调路由**，不在公网暴露 OAuth redirect 端点；
- **不读取、不控制、不注入**外部窗口内容；
- **无**验证码识别、MFA 自动化、邮箱取码、任何绕过；
- `state`/PKCE verifier 短期有效、一次性使用，消费后立即清除；
- 真实 token exchange、账号/凭据写入与刷新失败分类**保持未实现/占位**；本计划不提供其他实现路径，也不承诺后续实现时点。

---

## 7. 导入格式契约（本地上传）

### 7.1 流程（固定顺序）

1. 上传到**媒体卷的 `tmp` 子目录或等价持久受限目录**（随机文件名、权限 `0600`、TTL 到期强制删除；单文件 ≤8 MiB 且 imports 目录**总容量 ≤32 MiB**）。陈旧临时文件的清理时机固定为“**启动（bootstrap）一次 + 每次暂存前**”；本阶段**无定时后台任务**（不声称已实现定时调度）。因队列不恢复，重启可安全清掉未完成任务遗留的临时文件。
2. 解析 → 统一 account candidate extractor（§7.2）→ 来源识别（仅用于展示与默认映射）→ 显式白名单映射。
3. **预览**：分三类展示——可导入 / 重复（含重复依据）/ 无效（含原因）；另显示来源与有效/重复/无效计数，不含凭据。状态只允许 `valid` / `duplicate` / `invalid`，重复依据只回固定码（`account_id` / `jwt_sub` / `email` / `batch`），且**只显示按固定优先级首次命中的依据**。
4. 管理员**勾选确认**（默认不覆盖已有凭据）；未被选中的 `duplicate`/`invalid` 记录不进入有效集。
5. 加密写入 DB：**整批原子**（一个事务内先预检全部重复再创建，任一失败整批回滚，绝不部分入库）；确认时重新校验预览绑定/确认令牌（调用者显式传入，恒定时间比较），预览后 DB 出现新重复或绑定不符必须重新预览。
6. **立即删除**上传文件；取消或失败同样立即删除。已验证的暂存确认在**进入 DB 写入前**先删除暂存明文（删除失败则不写入并返回固定安全错误）；预览/确认异常一律固定安全码，不泄露 SQLite/cipher/原始异常文本。

预览阶段不落库、不记录字段值到日志，且**不产生任何服务端会话状态**（无 `import_sessions` 表/文件；预览与确认之间只靠 HMAC 绑定与确认令牌）。确认令牌在 Phase 2 **仅存在于进程内准备对象 + 未来 HTTP 会话层使用，当前无外部端点**；`PreparedImport` 构造时的格式检查**不等于**安全性，真正安全性来自 HMAC 绑定。数量与大小上限在设置中可配（默认值见 §12；**总容量 32 MiB 为硬上限，只允许调小**）。

### 7.2 统一候选提取与 adapter 清单（v1.3）

**契约（硬性）**

1. **CPA 与 Sub2API 两个本地上传入口都必须同时支持扁平与嵌套 JSON 形态**。不得按文件名、扩展名或固定顶层格式分流（即：不假设 CPA 一定是扁平对象、Sub2API 一定是封套）。
2. 提取统一由一个**受限、可审计**的 account candidate extractor 完成，支持：
   - 单个扁平对象（该对象本身即一个候选账号）；
   - 顶层数组（每个元素为一个候选）；
   - 已知封套数组：`accounts` / `items` / `data`（**仅**这三个显式键，不递归其他任意键）；
   - 账号对象的**根凭据**（凭据字段在对象根）或 `credentials{}` **嵌套凭据**；
   - 以上结构**允许混合出现在同一文件**（例如同一文件既含 `accounts[]`，元素内又含 `credentials{}`）；**同一个对象可以既是候选又含已知封套**——此时该对象本身保留为候选，同时仍**仅**遍历 `accounts`/`items`/`data` 这三个已知封套（不因此放宽未知键限制）；
   - 容器遍历**必须**有最大深度与最大候选数上限（v1.9 定格：单文件 ≤8 MiB、封套 ≤4 层、候选 ≤1000，超限为硬错误）；**禁止**无界递归或任意深度/任意键扫描。
3. **凭据最小接受条件**：记录必须含**非空** `access_token` 或 `accessToken`；不满足者预览标为**无效**。**不得**从任意模糊字段猜 token（不得把 `token`、`auth`、`key`、`session`、cookie 串或 `id_token` 猜成 access token）。
4. 已知字段 alias/映射**必须**是显式白名单（逐字段列出，见 §7.3/§7.4）；未来新格式需新增 adapter 与测试，**不得**放宽为任意键探测。

**adapter 清单**

| adapter | 输入形态（两种形态都要支持） | 说明 |
|---|---|---|
| CPA adapter | 扁平对象；或封套/数组/嵌套 `credentials{}` 形态 | 扁平形态上游通用 parser 可用，本项目仍单独实现以保证白名单与去重；**也必须**接受封套/嵌套形态 |
| Sub2API adapter | 封套（`accounts[]` / `items` / `data`）；或扁平对象 | `credentials{}` / `extra{}` 为已知结构，仍按白名单映射；**也必须**接受无封套的扁平对象 |
| Generic JSON adapter | 顶层单对象 / 数组 / 已知封套数组 / 上述混合 | 原服务通用账号 JSON；与 CPA/Sub2API 共用同一 extractor 与白名单 |
| txt token | 每行一个凭据字符串 | 仅作 access token 导入；通常无 refresh token，**不能保证自动重登**；令牌失效后无自动恢复能力，框架不提供验证/取码自动化（确切行格式见 §12：**忽略空行、行首尾空白会 trim，内部空白令 token 无效**） |
| Session JSON | 单对象 | 按通用字段别名解析（见 §12 待核实） |
| Codex JSON | 单对象/数组 | 按通用字段别名解析（见 §12 待核实） |

#### 7.2.1 解析模式与预览（UI 契约）

- 解析模式：`自动识别` / `CPA` / `Sub2API` / `通用账号 JSON`。
- `自动识别` **仅**决定展示来源与默认映射；实际每条记录仍走统一白名单规范化，去重与丢弃规则完全一致（不因模式不同而改变）。
- 选择具体模式时也**不改变**规范化路径：模式只影响来源标签与默认映射选择，不构成格式白名单之外的新探测。
- 预览必须显示：来源、总数、有效、重复（**至少显示按固定优先级首次命中的依据** account_id / sub / email）、无效（含原因）；**不显示**任何凭据值；不承诺一次列出全部重复依据。

### 7.3 CPA 形态（只写字段名与结构）

扁平对象，可能出现字段（同一记录的同样字段也可能被承载在 `credentials{}` 内，白名单相同）：

- **识别用于显式适配/预览**：`access_token`、`refresh_token`、`id_token`、`account_id`、`email`、`password`、`plan_type`、`disabled`、`expired`、`last_refresh`、`high_quota`、`type`；
- **V1 落点（只有这些）**：
  - `access_token` / `refresh_token` / `id_token` / `email` / `password` → 字段级 AEAD 加密；
  - `account_id` → 内部 `account_id`（去重候选）；
  - `email` → 规范化后同时作为 email HMAC 去重键；
  - `plan_type` → 元数据；
  - `disabled` → 仅接受**明确布尔值**；`AccountCandidate.disabled` 默认 `False`，`True` 时 create 直接写 `status='disabled'` + `disabled=1`；
- **显式丢弃且只统计字段丢弃数量、不记录值**：`expired`、`last_refresh`、`high_quota`、`type`（Phase 1 schema 无安全落点，不扩表）；
- **必须丢弃**：`2fa`、`email_client_id`、`email_refresh_token`（验证/邮件访问相关），以及任何未列出的未知字段。
- **不接受任意状态文本**：导入不能提供 `status` 字符串；`disabled` 只接受布尔语义，无法确定时不猜测（按 `False` 或标为无效），不得把任意文本写为状态。
- **JWT `sub` 不是候选输入字段**：去重用的 `sub` 只从 `access_token` 的 payload 本地无验签解析（best-effort 提示），任何导入字段声称的 `sub`/`jwt_sub` 都被忽略或不接受。

### 7.4 Sub2API 形态（只写字段名与结构）

封套形态：`exported_at`、`proxies`、`accounts[]`（也接受 `items` / `data` 封套键）；扁平形态：直接是单个账号对象，无封套。每个账号：

- `name`、`platform`、`type`、`concurrency`、`priority`、`credentials{}`、`extra{}`；
- `credentials` 可能出现：`access_token`、`refresh_token`、`id_token`、`chatgpt_account_id`、`chatgpt_user_id`、`organization_id`、`email`、`plan_type`、`expires_at`、`expires_in`；
- `extra` 可能出现：`email`、`email_key`、`last_refresh`。

映射与丢弃规则：

| 源字段 | 处置 |
|---|---|
| `credentials.access_token` / `refresh_token` / `id_token` | 保留（字段级加密） |
| `credentials.chatgpt_account_id` | → 内部 `account_id`（去重候选） |
| `credentials.email` 或 `extra.email` | 规范化后加密，并作为 email HMAC 辅助去重键 |
| `credentials.plan_type` | → `plan_type` 元数据 |
| `disabled`（若该形态显式提供明确布尔值） | → `AccountCandidate.disabled`；`True` 时创建为 disabled |
| `credentials.chatgpt_user_id`、`organization_id`、`expires_at`、`expires_in` | **显式丢弃**，只统计丢弃字段数量、不记录值 |
| `extra.last_refresh` | **显式丢弃**（由本系统维护刷新时间），只计数 |
| `extra.email_key` | **必须丢弃**（邮件访问凭据），只计数 |
| `expired`、`high_quota`、`type` | **显式丢弃**（Phase 1 schema 无安全落点，不扩表），只计数 |
| `proxies`、`concurrency`、`priority`、`name`、`platform` | **显式丢弃**，只计数 |
| 其他未列字段 | **丢弃**；只统计字段丢弃数量，不记录值 |

冲突与优先级（固定）：同一条记录中若根字段与 `credentials{}` 承载同一逻辑字段，以 `credentials{}` 为准；两者都缺失该字段则视为未提供。**不得**跨记录或跨容器模糊合并字段。**不承诺**保存 `chatgpt_user_id`/`organization_id`/`expires_at` 或任意额外元数据；Phase 2 如需预览这些识别字段，只展示字段是否出现/计数，不做安全落库。

### 7.5 去重优先级（固定，不得调整顺序）

1. **account ID**（`chatgpt_account_id` / `account_id`）；
2. **JWT `sub`**（仅在本地无验签解码 `access_token` payload 取 `sub`，作为 best-effort 去重提示；不记录、只存该 `sub`、不打印其他 claims；**不接受导入候选声称的 `jwt_sub`/`sub` 字段**）；
3. **规范化 email**（`trim` + 小写；入库为密文，另存不可逆哈希用于比对）。

约束：

- **绝不**以 access token 作为主键、持久化字段或去重依据；**没有可识别身份（account_id / JWT `sub` / 规范化 email）的两条合法 token 不按 token 强行去重**；
- 批内重复与 DB 重复使用同一优先级判定：逐个候选按 account_id → jwt_sub → email 首次命中即判定为 `duplicate`，**只显示该首次命中的依据**；批内重复不落库、不生成账号；
- 默认行为：重复项**跳过**并在预览中标注依据来源（account_id / sub / email）；
- 仅当管理员显式执行「更新已有凭据」并二次确认时，才允许覆盖对应账号的加密凭据字段；其余字段（状态、额度、图片）不被覆盖。

### 7.6 凭据安全（与导入直接相关）

- 敏感字段 `access_token`、`refresh_token`、`id_token`、授权用 `email`/`password` 等一律**字段级 AEAD 加密**后入库；
- 主密钥来自独立具名卷 `chatgpt2api_secrets`（挂载到 app 固定路径），不写入 DB、镜像、git、日志、环境变量明文；Compose **不使用** Swarm/Compose secrets 作为此持久主密钥来源；
- 即使导入文件中出现 2FA 种子、邮件客户端/取码刷新凭据或邮件访问 Key，**也不得保存或使用**：导入即丢弃，仅统计丢弃条数（不记录值）；
- 不提供原始 Token 的导出、复制、明文展示接口或数据库视图。

---

## 8. 账号与调度

### 8.1 账号状态机

冻结状态机（与 `app/accounts/models.py` 的 `ALLOWED_TRANSITIONS` 一致，只有下列边）：

| 当前状态 | 允许迁移到 |
|---|---|
| `active` | `quota_exhausted`、`pending_manual_oauth`、`disabled`、`error` |
| `quota_exhausted` | `active`、`pending_manual_oauth`、`disabled`、`error` |
| `pending_manual_oauth` | `active`、`disabled`、`error` |
| `error` | `active`、`quota_exhausted`、`pending_manual_oauth`、`disabled` |
| `disabled` | `active` |

规则：

- 未列出的边一律拒绝（`InvalidTransition`），且零写入、零审计；不存在“任意状态 → disabled/error”的泛化边；
- 同状态迁移为 no-op（无写入、无审计）；
- `disabled` 列是 `status='disabled'` 的镜像列，由 DB CHECK 双向保证；
- 额度与恢复时间来自上游返回与本地刷新结果，具体语义见 §12；
- 轮换：同账号并发固定 1；选择顺序为可用 → 额度较早恢复 → 最久未使用；
- 刷新：只定义状态与错误槽位；`request_manual_refresh` 仅追加审计并返回 `not_implemented`，无网络请求、无真实凭据或自动化验证路径；
- 状态变更写审计日志（不含敏感值）。

### 8.2 调度与资源

| 项 | 规则 |
|---|---|
| 全局并发 | 1–4，设置页可调，默认值见 §12 |
| 账号并发 | **固定 1**，同一账号不并行 |
| 队列 | 进程内**小内存 FIFO**，容量与最大等待（队列超时）可配 |
| 满载 | 立即 `429` + `Retry-After`（内部规格：`queue_full` 缺省 1 秒、可配置 1..3600；队列未接账号调度，非对外承诺），不无限排队 |
| 请求体/结果上限 | Caddy 与 app 各自强制请求体上限且保持一致；单任务结果/响应字节上限在 Phase 0 定格，超限返回明确错误 |
| 内存 | app 与 Caddy 均设可配置内存限制；base64 会膨胀内存，禁止无界缓冲 |
| 超时 | 单任务超时后取消并释放账号槽位，返回 `504` |
| 重启 | **不恢复**在途任务；启动时把遗留"进行中"标记为中断，绝不重复提交上游 |
| 禁止 | Redis / Celery / 外部或持久化任务队列 / 多 worker |

**Phase 4D 运行配置边界（transport shell 已实施；队列仍未接线）**：默认全局并发 **1**、容量 **10**、最大等待 **300 秒**、`Retry-After` **5 秒**。这些仅作为运行配置默认值与校验边界；未接账号调度前，不得声称已实际执行排队、并发或等待超时。

**Phase 5A 参数白名单（已按 v1.41 实施并随 `d6c67a8` 提交推送）**：上述默认值及容量 `1..10000`、最大等待 `1..86400`、`Retry-After` `1..3600` 为固定白名单与校验范围，连同结果保留 `30` 天（1..3650）、媒体 URL TTL `600` 秒（60..3600）、磁盘最小可用比例 `0.10`（0.01..0.99）、磁盘最小可用字节 `1073741824`（1048576..1099511627776）写入既有 `settings` 表并覆盖内置默认；缺失 key 走内置默认，SQLite 已存在的非法已保存值必须 fail-closed（固定设置错误）；更新不新增 audit action、不新增迁移。持久化成功不等于已执行：队列未接账号调度、媒体未落盘前仍不得声称并发/排队/清理/签名 TTL 已生效。

### 8.3 图片留存

- **临时**：输入图与 mask 位于媒体卷 `tmp` 子目录或等价持久受限目录，任务结束（含失败/超时/取消）删除；启动时清理陈旧临时文件；
- **结果**：私有保存于媒体卷，路径使用随机 ID，不可枚举；只允许两条读取路径——管理面内部路由 `GET /admin/images/{id}/content`（会话 + 一次性下载令牌：绑定 `image_id`/`download`、一次性、300 秒、不写明文；见 §6.2）或对外签名 URL `GET /media/images/{id}?exp=...&sig=...`；
- **保留策略**：V1 仅支持**一个全局保留策略**（保留 N 天或永久），默认规则只影响**新图**；不提供单图“设为永久”或每图 override（如未来需扩展，须经 Master 批准并升版本文档）；
- **展示**：图片库只展示由全局规则派生的过期状态，不提供每图策略编辑；
- **重算历史**：单独按钮 + 二次确认，先展示将删除/保留数量，再执行；这是**唯一**可将既有永久图重新纳入全局到期规则的显式管理员操作（未执行前永久图永不自动删除）；全局策略选择永久时，不参与该批量的自动删除；
- **清理**：定时低频（单 worker，游标分批），只删已过期且非永久记录（“永久”仅由全局策略产生）；
- **磁盘水位**：低于阈值时**拒绝新请求**（429/507）并告警，**绝不**为腾空间删除永久或未过期图片；
- 删除记录与文件的操作可重入（DB 标记 + 文件删除失败重试）。

**Phase 4D 结果保留默认（已批准默认值；保留/清理实现仍空）**：图片结果默认留存 **30 天**；该值只作为新结果的默认保留策略，不改变“永久图/未过期图不被清理”的不变式。

**Phase 5B 实施（v1.43 已实施、定向验证；v1.42 精确化）**：新图 `expires_at = created_at + runtime retention_days`（默认 30 天，取 Phase 5A 白名单）；磁盘水位拒绝阈值为可用空间低于总容量 `10%` **或** 低于 `1 GiB`（两者任一命中即拒绝新请求，取更保守者；阈值按 Phase 5A 白名单值生效）；对外签名 URL 默认 TTL **600 秒**、最大 **3600 秒**。实施范围仅限：`0006_images.sql` 的 `images` 表（`account_id` 可空 `ON DELETE SET NULL`，不改旧迁移/audit action）、私有媒体卷安全文件服务（魔数匹配 PNG/JPEG/WebP + `RESULT_MAX_BYTES` 限制/随机 opaque 路径/`0600`/原子写 + `fsync`/软删除即删文件/签名即唯一凭据/过期即拒）、**到期清理（bootstrap 迁移后一次 + 每次新增媒体结果写入前，无定时后台任务）**、唯一对外签名读取路由；**永久图与未到期图不得被水位拒绝或清理自动删除**；**图片库管理（`/admin/images` 预览/下载/单删/批删）、下载令牌与批量软删除已由 Phase 5C 实施（v1.47 实施；v1.52 记录切片唯一最终全量已通过，v1.51 为最终验证前快照；5C 未实施项仅重算历史、恢复与真实生图）**，不随本切片实施，也不得在 5B 切片中声称已实现。

---

## 9. 凭据安全（全局不变式）

1. 字段级 AEAD：**已定格为 AES-256-GCM**（12 字节随机 nonce，密文带 `key_version`，AAD 绑定字段名 + 记录类型 + 记录 ID + key version）。bootstrap 在密钥校验之后、打开 DB/执行迁移之前，用无副作用探测确认 `cryptography` 的 AES-GCM 后端实际可用；缺失即 `BootstrapError`，不允许启动到首次写密文才暴露。
2. 密文封装：`key_version` + `nonce` + `ciphertext`；AAD 绑定字段名 + 记录类型 + 记录 ID + key version。
3. 主密钥：存放在独立具名卷 `chatgpt2api_secrets` 挂载到 app 的固定路径；文件由首启幂等生成或管理员提供，权限/属主由最小 init/entrypoint 步骤初始化后，app 以非 root 用户**只读**打开，进程内仅内存持有；entrypoint 会把密钥目录内**所有既有文件**的属主/模式**归一化**为 app 运行 UID + `0400`（只改元数据，**绝不修改文件内容**），随后 bootstrap 在 ensure 之后再按同一生产规则**校验一次**，校验失败立即阻止启动；权限规则**唯一且可执行**：文件必须为 `0400` 且**属主为 app 运行 UID**；其他任何权限/属主（含 `0440`、`0644`、`0664`、`o+r`、组可读）以及长度不为 32 字节一律判不合规，组与其他用户均不可读；root 仅在 init 阶段执行 `chown`/`chmod`，之后进程不再以 root 运行；**Phase 1 只支持单一 `key_version=1`**：密文封装保留版本字段，但没有多版本 keyring，也不支持用旧/其他版本密钥解密历史密文；完整轮换与 email 去重键迁移不是 Phase 1 能力，需后续阶段另行设计并迁移。该卷不进入镜像、DB、环境变量、普通日志或备份明文；Compose **不使用** Swarm/Compose secrets 作为此持久主密钥来源。
4. 严禁：密钥/明文凭据进入 DB、镜像层、git、日志、错误响应、崩溃转储、备份之外的通道。
5. 备份：DB 备份**不含**密钥时无法解密，文档与备份脚本必须注明"密钥需单独安全备份"。
6. 日志脱敏：token/password/email/URL 查询串统一掩码；永不记录请求体中的凭据、base64 图片、multipart 原始内容。
7. 无 Token 下行：管理面无导出、无复制按钮、无明文 API；DB 中无明文列。

---

## 10. 部署（Docker Compose）

**当前状态（v1.58）：** 本章为部署框架规范；`compose.yaml`/`Dockerfile`/`Caddyfile`/`RUNBOOK.md`/`scripts/ops.sh`/离线备份命令与 CI 非发布 multiarch 门禁均已交付；本机未构建/运行 Docker，Caddy 未实跑 —— Docker/Debian/HTTPS/真实 arm64 属**外部验证**（§4.4），不是未完成功能。

### 10.1 组成

- `compose.yaml` 两服务：
  - `app`：运行时 + 单 worker + API + 管理面 + SQLite；**不发布宿主端口**，仅内部网络暴露；接入 `internal` + `egress`（`egress` 非 internal，仅出站、只连 app，不暴露入口、无代理）；可配置内存限制与日志轮转；
  - `caddy`：80/443，自动 HTTPS，仅反向代理到 `app`，挂载 `caddy_data` / `caddy_config`；接入 `edge` + `internal`（**不接入 egress**）；可配置内存限制，强制请求体上限并与 app 保持一致；**不做业务健康探测**。
- Docker 日志轮转：两个服务均配置 `max-size` / `max-file`（默认值 Phase 0 定格）。
- 宿主只需 **Docker Engine + Compose Plugin**；可选安装脚本负责检查/安装（安装动作需 Master 明确批准后执行）。

### 10.2 具名持久卷（必须全部为具名卷，不得用匿名卷）

| 卷（建议名） | 挂载点用途 | 内容 |
|---|---|---|
| `chatgpt2api_db` | 数据库目录 | SQLite 主库 + WAL + SHM |
| `chatgpt2api_media` | 媒体目录 | 生成的图片（私有） |
| `chatgpt2api_config` | 运行配置 | 非敏感运行配置（域名外无关项、初始化标记） |
| `chatgpt2api_secrets` | 密钥目录（固定挂载路径） | 主密钥、签名密钥、管理员初始化文件（初始化后按 §9：`0400`+属主 app 运行 UID；组与其他用户不可读） |
| `chatgpt2api_backup` | 备份目录 | 带 manifest 的升级/定期快照（SQLite + 媒体） |
| `caddy_data` | Caddy 数据 | 证书与 ACME 状态 |
| `caddy_config` | Caddy 配置 | 自动生成的运行时配置 |

要求：

- `chatgpt2api_secrets` 为独立具名卷，挂载到 app 的固定路径；由首启幂等步骤或管理员提供密钥文件，init/entrypoint 完成权限与属主初始化后，app 以非 root 用户**只读**访问；entrypoint 对既有文件的处理是**归一化属主/模式至 app UID + 0400，绝不修改内容**，app 启动时再校验一次；
- 该卷内容不进入镜像、DB、环境变量、普通日志或备份明文；Compose **不使用** Swarm/Compose secrets 作为此持久主密钥来源；
- 每次升级/迁移生成的**同一快照**至少包含 SQLite 备份、媒体目录快照和 manifest（版本、时间、文件清单/校验和），不得只备份 SQLite；
- **停止服务 → 拉新镜像 → 启动新版本后，以上数据必须仍然存在**；
- **绝不**执行 `docker compose down -v`、`docker volume prune`、`docker system prune --volumes`；文档与 README 显著标注；
- 卷名与镜像名不在此文档臆造：卷名按此表落地；基础镜像已定格为 `python:3.12-slim-bookworm` 与 `caddy:2.8.4-alpine`，**app 镜像仓库地址与最终 tag/digest 仍待确定**，一律使用**固定 digest 或固定版本 tag**（禁用 `latest` 浮动）；
- CI 构建 **multiarch（linux/amd64 + linux/arm64）**。

### 10.3 首次启动（幂等）

应用启动时按顺序执行，任一步已存在则跳过：

1. 以最小 init/entrypoint 步骤确保目录结构、卷目录创建与属主/权限初始化（`$DATA_DIR` 根与各一级目录 `0750` + app UID:GID；入口脚本 `umask 077`，**不对媒体等大卷做递归 `chown -R`**），并把密钥目录内**所有既有文件**的属主/模式**归一化**为 §9 的唯一规则（`0400`+属主 app 运行 UID；组与其他用户不可读），**只改元数据、绝不修改密钥内容**；随后 app 丢弃权限、以非 root 用户运行；
2. 若密钥文件不存在则幂等生成（主密钥、签名密钥）；无论新建还是既有，bootstrap 都会按 §9 规则**再校验长度与权限**，任一不合规立即阻止启动；
3. 打开/创建 SQLite，设置 WAL；
4. 执行迁移（迁移前备份**不在 bootstrap 内自动执行**：按 `RUNBOOK.md` §2/§4 由操作者在停机静止点手工执行 `sh scripts/ops.sh backup-create`，见 §10.4）；
5. 初始化管理员（不存在时生成并写入初始化文件）；
6. 写入默认设置（仅缺失项）；
7. 启动调度器与清理任务：**不实现定时调度**（媒体/暂存清理在启动一次 + 每次写入/暂存前被动执行，见 §4.3）；

### 10.4 升级流程（顺序固定：先停写 → 再快照 → 后换镜像）

1. **先停止 app**：`compose stop app`（Caddy 可继续运行，但此时无上游可代理）。V1 **选择停止 app** 以获得严格停写维护态，不做在线快照；
2. **同一静止点**（app 已停止、新镜像尚未启动）创建**同一升级快照**：SQLite 文件族一致性副本（主库 + WAL/SHM 按同一时点处理）+ 媒体目录快照 + manifest（版本、时间、文件清单/校验和），存于备份卷；建议手动再触发一次快照作为第二份；
3. 拉取新镜像（固定 digest/tag）；
4. `compose up -d`；
5. 容器内 **exec 型就绪检查**（不监听 HTTP）；
6. 验证：登录管理面、列表可读、一次最小生成/编辑请求成功。

**明确**：该快照是**停机静止点快照**，不是在线备份，也**不是**一份可能在时点上互相不一致的 DB+媒体混合备份——DB 记录与媒体文件必须取自同一时点。若跳过第 1 步、在 app 运行中分别抓取 DB 与媒体，视为违反 §14.1 第 15 条。

### 10.5 回滚流程

1. 出问题时先 `compose stop app`；
2. 恢复上一版本镜像 tag/digest；
3. **若 schema 已变更**：恢复同一升级快照中的 SQLite **与媒体目录**（手动确认覆盖），不得只恢复 DB；该快照是升级前的**静止点时点**，回滚即回到那一刻——快照之后在新版本中产生的图片与其他变更**不会**被合并恢复（会丢失），恢复前必须在管理/运维流程中**显示确认提示**，列出快照时间点与该影响，管理员确认后才执行；
4. **密钥卷绝不随版本回滚/重建**（只增不换，旧 key version 保留以解密历史数据）；
5. 启动并执行 10.4 第 6 步验证；
6. 恢复后执行孤儿媒体/缺失记录校验：文件无记录、记录无文件均需报告并按策略处理；
7. 回滚提示固定包含："回滚到升级前快照会回到该快照时点，快照之后在新版本产生的图片/变更不会被合并恢复"。

---

## 11. 数据模型（最小集）

| 表 | 关键列（不含明文凭据） |
|---|---|
| `accounts` | `id`、`account_id`、`jwt_sub`、`email_hash`、`source_type`、`status`、`plan_type`、`quota_snapshot`、`quota_reset_at`、`last_refresh_at`、`disabled`、`consecutive_failures`、`created_at`、`updated_at` |
| `account_secrets` | `account_id`、`field`、`key_version`、`nonce`、`ciphertext`、`updated_at`（每字段一行） |
| `images` | `id`、`account_id`（可空，删除账号置空）、`format`（png/jpeg/webp）、`bytes`、`sha256`、`path`（相对路径）、`created_at`、`expires_at`（NULL=永久）、`deleted_at`（NULL=未删除） |
| `settings` | `key`、`value_json`、`updated_at` |
| `api_keys` | `id`、`name`、`key_hash`、`prefix`、`created_at`、`last_used_at`、`revoked_at` |
| `oauth_sessions` | `id`、`state_hash`、`admin_subject_hash`、`redirect_uri_hash`、`verifier_key_version`、`verifier_nonce`、`verifier_ciphertext`、`created_at`、`expires_at`、`consumed_at`、`consumed_mode`、`outcome_code` |
| `admin_credentials` | `id`（固定 1）、`password_verifier`（版本化 PBKDF2 编码，无明文）、`must_change`、`failed_attempts`、`locked_until`、`created_at`、`updated_at` |
| `admin_sessions` | `id`、`token_hash`（token 域隔离摘要）、`created_at`、`last_seen_at`、`idle_expires_at`、`absolute_expires_at`（CSRF 由服务端派生，非 DB 列） |
| `import_sessions` | `id`、`kind`、`status`、`counts_json`、`created_at`、`expires_at` |
| `audit_log` | `id`、`actor`、`action`、`target_ref`、`ip`、`created_at`（无敏感值） |

约束：`accounts.account_id`、`email_hash` 建唯一/普通索引用于去重；`images` 的有效图片索引覆盖 `expires_at`/`account_id`/`deleted_at`（清理与查询）。

Phase 1（v1.8）已按此模型落地 `accounts` / `account_secrets` / `audit_log`：`accounts.id` 为 `TEXT PRIMARY KEY NOT NULL` 的 32 位小写十六进制 UUID（NULL 由纯 SQLite 拒绝）；`disabled` 为 `status='disabled'` 的镜像列（双向 CHECK）；`account_id`/`jwt_sub`/`email_hash` 各建 `WHERE ... IS NOT NULL` 的 partial unique index；`account_secrets` 仅允许 `access_token`/`refresh_token`/`id_token`/`email`/`password`，行内含 `key_version` + 12 字节 nonce + ≥16 字节 ciphertext，FK `ON DELETE CASCADE`；`audit_log` 无外键、无 detail/free-text 列，删除账号后仍保留本地 `target_ref`。

Phase 3（v1.11）已落地 `oauth_sessions`（forward-only `0003`）：`id` 为 32 位小写 hex 主键；`state_hash`/`admin_subject_hash`/`redirect_uri_hash` 均为 64 hex；PKCE verifier 只以 `verifier_key_version` + 12 字节 `verifier_nonce` + ≥16 字节 `verifier_ciphertext` 保存；CHECK 保证未消费行 verifier 完整且消费字段全 NULL、已消费行 verifier 全部 NULL 且 `consumed_mode` 仅 callback/raw_code、`outcome_code` 为小写安全码；`state_hash` partial unique，`expires_at`/`consumed_at` 建索引。**表中没有 state/raw code/callback URL/token/client_secret 明文列。** `images` / `api_keys` / `import_sessions` 截至 Phase 3 结束时保持占位（Phase 3 不创建；其中 `api_keys` 已在 Phase 4A 由 `0004` 创建）。

Phase 4A（v1.13）已落地 `api_keys`（forward-only `0004`）：`id` 为 32 位小写 hex 主键；`key_hash` 为 `FieldCipher.sealed_digest(token, "api_key.token")` 的 64 hex 且唯一；`prefix` 固定 12 字符（`sk-lite-` + 4 位 URL-safe）仅作展示，不足以鉴权；`name` 1..64 UTF-8 字节并拒绝控制字符（含 NUL）；`created_at`/`last_used_at`/`revoked_at` 为 UTC 时间戳且后两者不小于创建时间；索引覆盖 `key_hash` 唯一、`created_at`、`revoked_at`。**表中没有明文 token/secret 列。** 同一迁移以表重建方式扩展 `audit_log.action`：保留全部历史行、两个既有索引与 AUTOINCREMENT 序列，新增 `api_key.create`/`api_key.revoke`，旧动作全部仍合法。`images` / `import_sessions` 保持占位（当前未创建）。

Phase 4C（v1.28 最终验证快照，v1.29/v1.30 沿用）新增 forward-only `0005`：`admin_credentials`（单行 `id=1`，`password_verifier` 为版本化 PBKDF2 编码，`must_change` 标记是否仍使用初始化密码，另有 `failed_attempts`/`locked_until`/`created_at`/`updated_at`）与 `admin_sessions`（`id`、`token_hash` token 域隔离摘要、`created_at`/`last_seen_at`/`idle_expires_at`/`absolute_expires_at`；**无 CSRF 列、无 token 明文、无吊销时间列**）；索引为 `token_hash` 唯一、`idle_expires_at`、`absolute_expires_at`。**只建本切片所需表与索引，不修改 0001–0004**，不建 `images`/`import_sessions`；`api_keys` 与 `audit_log` schema 不改。

**Phase 4D 已实施（随 `14ea269` 提交推送）且不新增迁移；Phase 4E 已实施（v1.36 / 随 `54929ab` 提交推送）亦不新增迁移**：Phase 4D 复用现有 API Key/错误/DTO/队列配置，不建 `images` 表；Phase 4E 复用 `accounts`/`audit_log` 既有列与索引，**不得**仅为账号页分页/筛选预建索引，除非实际性能测量明确必要并另行批准。

**Phase 5A（已实施并随 `d6c67a8` 提交推送）不新增迁移、不新增 audit action**：运行参数复用既有 `settings`（`key`/`value_json`/`updated_at`），固定 8 键白名单写入，不新增表/列/索引；缺失 key 走内置默认，已存在的非法已保存值 fail-closed（固定设置错误）；持久化成功不等于已执行。**Phase 5B（v1.43 已实施）新增 forward-only `0006_images.sql`**：建立 `images` 表——`id`（32hex 主键）、`account_id`（**可空**，FK → `accounts.id` `ON DELETE SET NULL`，即账号删除**保留**图片记录并置空关联）、`format`（仅 `png`/`jpeg`/`webp`）、`bytes`、`sha256`、`path`（相对路径）、`created_at`、`expires_at`（NULL=永久，新图默认 `created_at + runtime retention_days`，默认 30 天）、`deleted_at`（NULL=未删除）；有效图片索引覆盖过期/账号/删除状态；**不含 `size` 列**（本切片未批准）；不修改 `0001`–`0005`、不扩 `audit_log.action`，不建 `import_sessions`。

---

## 12. 尚待实现前核实（不构成承诺）

以下项目只用于定义接口/错误/适配器槽位与占位，**不构成实现承诺**，也不为受限能力定义其他实现路径；未核实项保持空缺，不以猜测填充：

1. **上游网页图片协议（只定义槽位）**：adapter 槽位、固定错误映射与模型目录字段；上游为非公开、未受支持接口，**可能随时变动，本文档不承诺其永久稳定**。框架**不实现**真实请求，也不填写具体请求形状、鉴权头或挑战参数。模型目录默认 `response_format` 仅为槽位定义，绝不虚构上游默认。
2. **multipart 兼容语义与结果上限语义（结构解析与两道上限已实施）**：内部 DTO 已定格 prompt ≤4000 字符、单个 bytes 输入 1..8 MiB、编辑图结构性 ≤16（`app/images/models.py`）；`app/api/multipart.py` 已实施**受限内存结构解析**（boundary、总 body、重复 `image`、`mask`），总请求体上限由 `MAX_BODY_BYTES` 强制（超限固定 413），媒体结果字节上限已由 `RESULT_MAX_BYTES` 强制；**未定的是 MIME 类型白名单取值、真实图片解码、`mask` 尺寸/透明度要求、通用 OpenAI 完全兼容语义，以及真实上游单任务结果/响应字节上限**（base64 会膨胀内存），不构成服务。
3. **签名 URL 与媒体交付（v1.43 已实施；服务方法 + 唯一签名读取路由）**：签名纯函数已在 `app/images/signing.py` 实现（HMAC-SHA256、严格输入校验、到期上界、受限媒体路径语法、恒时比较、先验签再判到期）；签名 URL 默认 TTL **600 秒**、上限 **3600 秒**已定格，媒体读取路由、DB 媒体记录、storage/文件读写与对外签名读取已实施；真实 adapter 仍未配置，故无运行时产物；`PUBLIC_BASE_URL` 已由 `app/config.py` 强制校验（必须为显式 HTTPS origin，无 userinfo/query/fragment，不从 `Host` 头推导），其与 Caddy 域名/TLS 的对应关系属部署时外部验收；该节未定的只剩真实图片解码。
4. **队列**：Phase 4D transport shell 已实施；Phase 5A（已实施并随 `d6c67a8` 提交推送）把全局并发 **1**（1..4）、容量 **10**（1..10000）、最大等待 **300 秒**（1..86400）、`Retry-After` **5 秒**（1..3600）作为固定白名单持久化到 `settings`；未接账号调度前不得声称实际执行。内部 `ErrorSpec` 仍保留 `queue_full` 可安全配置 1..3600。
5. **保留策略、备份与水位**：图片结果默认留存 **30 天**（新图 `expires_at = created_at + 30 天`）；磁盘拒绝阈值已定格为可用空间低于总容量 `10%` **或** 低于 `1 GiB`（可配范围 0.01..0.99 / 1048576..1099511627776，默认 0.10 / 1073741824），已按 Phase 5B 实现（水位/清理/保留；无定时后台任务）；到期清理时机已定格为启动一次 + 每次新增媒体结果写入前（**无定时后台任务**）；备份/校验/恢复已由 `python -m app.backup` 实现（快照 = SQLite 一致性副本 + 媒体（排除 `media/tmp`）+ 固定 manifest，`verify` 复核；`restore` 只在停机维护态且强制 `--confirm`），不再列为待核实；**定时/自动保留份数（K）、云或远程备份属非必要，未纳入待办**。
6. **导入**：默认单文件大小、单次条数上限；候选提取器的最大容器遍历深度与最大候选数上限**已于 v1.9 定格（8 MiB / 4 层 / 1000 候选）**，imports 目录总容量**已于 v1.10 定格 32 MiB（只允许调小）**；`txt token` 行的确切格式已定为“每行一个非空凭据字符串：**忽略空行、行首尾空白会 trim，内部空白令 token 无效**”（空行只计入 skipped，不产生候选）；`Session JSON` / `Codex JSON` 的确切 schema、JWT 中 `sub` 缺失时的降级路径仍待核实（当前缺 `sub` 即降级为“无 sub 身份”，不影响导入）。
7. **OAuth（仅槽位）**：只接受官方允许的 OAuth/PKCE `client_id` 与 `redirect_uri`；官方参数不可配置时固定禁用（`oauth_disabled`），不伪造/猜测参数。**v1.11 只落地本地校验骨架（start/complete、0003 表、启动 purge），没有真实端点调用/token 兑换/账号写入；该能力在框架中保持未实现/占位，本文不提供其他实现路径，也不承诺实现时点。**
8. **额度/恢复时间**：字段来源与计算方式、时区与精度。
9. **部署**：域名与 TLS 配置的注入方式（由部署者提供，不入库）；app/Caddy 内存限制（默认 `1g` / `128m`）与 Docker 日志轮转（默认 `max-size=10m` / `max-file=3`）已定档（见 `compose.yaml`）。CI 平台与 multiarch 构建方式已定档（GitHub Actions；`linux/amd64,linux/arm64`；`push: false` 非发布验证，见 `RUNBOOK.md` §7）；`PUBLIC_BASE_URL` 已有显式 HTTPS 配置校验，其与 Caddy 域名/TLS 的对应关系属外部验收（见第 3 项）；**镜像仓库名/digest 与 registry 发布属非必要，未纳入待办**。
10. **管理员初始化**：Phase 4C 已实施（v1.28 事实）“密钥卷内固定初始化文件（`0400` + app UID，日志只记路径）+ 首登强制改密并删除文件、DB 只存 verifier、不提供恢复/替代路径”；仍待核实的只是部署文档中的具体表述。
11. **上游非公开接口的法律/条款合规**：上线前由 Master 确认。
12. **密钥卷运维**：`chatgpt2api_secrets` 的首启生成、管理员提供文件时的权限校验（entrypoint 归一化属主/模式至 0400+app UID 且不改内容，bootstrap 启动时再校验长度/权限），以及 app 容器重建后历史密文仍可解密的验收命令。

> 已定格项（应用栈、模板引擎、AEAD 算法、迁移方案、就绪检查命令）已移入 §3.4，不再列为待核实。

---

## 13. 分阶段实施与验收

每个阶段结束都要：跑该阶段相关核心检查（不做无差别全量测试）、更新项目 memory、报告验证命令与实际结果。

> **测试授权规则（v1.31）**：每个子切片**默认只跑定向测试**；只有改动同时跨越迁移/启动/公共路由/共享安全/部署等多个运行边界时，才由主会话明确授权跑**一次**最终全量。文档、格式与局部小修一律不得跑全量。

### Phase 0 — 门槛与骨架（阻断后续）

- 若尚无 git 仓库：先 `git init` 建立版本控制；最迟在创建 Docker build context **之前**创建 `.gitignore` 与 `.dockerignore`（本项目 `accountFile/` 当前**实际存在敏感凭据**）；完成 §2 安全门槛（Dockerfile 不 COPY）；
- Phase 0 已完成的定格：运行时（Python 3.12 slim）、Web 框架（FastAPI/Uvicorn 单 worker）、页面（Jinja2 + 原生 JS）、AEAD（AES-256-GCM）、迁移（标准库 `sqlite3` + forward-only SQL）、就绪检查（`python -m app.readiness`）、反向代理（Caddy 2.8），详见 §3.4；仍待定格：镜像仓库名/tag/digest、请求体与单任务结果上限最终值、各模型默认 `response_format`（导入提取器的 8 MiB / 4 层 / 1000 候选上限已于 v1.9 定格）；
- Phase 0 已建骨架：`app/config.py`（环境校验，含 `MAX_BODY_BYTES` / `RESULT_MAX_BYTES`）、`app/bootstrap.py`（目录→密钥生成+**生产规则校验**→**AES-GCM 后端探测**→迁移，失败 fail-fast）、`app/db.py`（WAL/外键/busy_timeout/百分号编码只读 URI 连接）、`app/migrate.py` + `app/migrations/0001_init.sql`（仅 `app_meta`/`settings`；迁移状态支持显式 `read_only`，**不发 DDL**）、`app/security/keys.py`（唯缺即建、0400）、`app/security/aead.py`（nonce/ciphertext 强制 bytes，`key_version` 拒绝 bool/str/float）、`app/logging.py`（脱敏）、`app/readiness.py`（只读检查，不建表/不写 probe）、`app/main.py`（无业务路由、文档端点全关、不传 `allow_non_posix`）、模板/静态占位；`scripts/entrypoint.sh`（`umask 077`、只初始化根/一级目录权限、密钥既有文件归一化为 0400 + app UID 且不改内容）；
- 网络与上限：app 接入 `internal` + 仅出站 `egress`（无宿主 ports）；`RESULT_MAX_BYTES` 由 compose 显式传入并贯通 `.env.example` / `app/config.py`；
- 目录骨架、配置加载、密钥生成、SQLite 打开 + WAL、迁移框架、结构化脱敏日志、**容器内 exec 型就绪检查命令**（不监听 HTTP、不建表、不写 probe 文件）；
- **验收**：`accountFile/` 不在构建上下文；空库启动幂等（连续两次启动不重复初始化）；日志无敏感值；`.gitignore` / `.dockerignore` 生效；密钥文件权限**仅为** `0400` + 属主 app 运行 UID（`0440`/组读/其他用户可读一律拒绝），既有坏长度/不合规权限密钥必须导致启动失败，app 以非 root 只读打开；app 无 ports、同时接入 internal/egress，Caddy 仅 edge+internal；`RESULT_MAX_BYTES` 在 compose/.env/配置中一致；就绪命令不建表、不写 probe 或业务数据（SQLite 只读 WAL 打开可能产生自身 `-wal`/`-shm`）且可重复执行。

### Phase 1 — 账号模型与加密（v1.8 修订）

- 已实施：`app/migrations/0002_accounts.sql`（forward-only，保留 Phase 0 `app_meta`/`settings`）+ `app/accounts/` 无路由服务边界；字段级 AEAD + key version；受限状态机；刷新元数据本地应用；审计日志。
- Schema：`accounts` 本地主键 `id TEXT PRIMARY KEY NOT NULL`（32 位小写 hex CHECK；纯 SQLite 测试证明 NULL 被拒）、可选外部 `account_id`/`jwt_sub`/`email_hash`、`source_type` 白名单（cpa/sub2api/generic_json/txt/session/codex/oauth）、`status` 白名单（active/quota_exhausted/pending_manual_oauth/error/disabled）、`disabled` 镜像 CHECK、`plan_type`/`quota_snapshot`（≤4 KiB JSON object 或 NULL）/`quota_reset_at`（NULL=未知）/`last_refresh_at`/`consecutive_failures`/UTC 时间戳；partial unique index 与非空 external ID/sub/email_hash 一一对应；`status, quota_reset_at` 索引；`account_secrets` 每字段一行（`key_version`/`nonce` 12B/`ciphertext` ≥16B，FK cascade，无明文列）；`audit_log` 仅 `id/actor/action/target_ref/ip/created_at`，无外键、无 detail。
- 服务边界：`models.py`（枚举、`AccountCandidate` 敏感字段 `repr=False`、**无可写 `jwt_sub`**、`disabled` 仅接受真正 bool、`AccountView`、`RefreshMetadata`、`ManualRefreshResult`、异常）；`jwt.py`（≤8192 本地无验签解析，只取非空 `sub`，异常/超长/缺 sub 返回 None，不记录 token）；`repository.py`（纯 sqlite SQL，不持密钥、不接触明文，不开启事务）；`service.py`（外层 `BEGIN IMMEDIATE`、已有事务时唯一 `SAVEPOINT`；构造时断言 `PRAGMA foreign_keys=ON`；去重 JWT sub 只来自 access_token 本地解析；按白名单加密 access/refresh/id token、email、password；`read_temporary_credentials` 是服务层占位，不构成 adapter/接线承诺；受控更新凭据；状态迁移；`apply_refresh_metadata`；`request_manual_refresh` 仅审计 + `not_implemented`；删除）。
- 数据库错误映射：只有 `accounts.account_id` / `accounts.jwt_sub` / `accounts.email_hash` 的 UNIQUE 约束映射为带对应 `reason` 的 `DuplicateAccount`；其他 CHECK/FK/NOT NULL/其它 UNIQUE 统一 `AccountError`（固定安全文案，不含字段值），不伪装重复。
- 加密与校验：`FieldCipher.sealed_digest(value,label)` 先从 AES 主密钥用独立域标签派生 HMAC 子密钥，再用子密钥对 value 做域隔离 HMAC-SHA256（不直接以主密钥作最终摘要 HMAC key、不暴露 key、非裸 SHA256）；凭据明文逐字段 ≤8 KiB；`quota_snapshot` 只接受 JSON object 或 None、≤4 KiB（DB 层用 `json_valid`/`json_type` 校验），Phase 1 不解释额度语义、不发起上游刷新。**当前只支持单一 `key_version=1`**；没有多版本 keyring，跨版本/旧密钥解密不支持，完整轮换与 email 去重迁移留待后续阶段。
- 启动 fail-fast：bootstrap 在密钥校验通过后、打开 DB/迁移前，用无副作用的 AES-GCM 后端探测确认 `cryptography` 实际可用；缺失/不可用即 `BootstrapError`，绝不拖到首次写密文才失败。
- 导入契约（Phase 2 实施依据）：本服务识别 CPA/Sub2API 的扩展字段用于显式适配/预览，但 **V1 只映射 credentials、外部 account_id、email、plan_type 及 disabled**；`expired`/`last_refresh`/`high_quota`/`type`、`chatgpt_user_id`、`organization_id`、`expires_at`/`expires_in`、`proxies`/`concurrency`/`priority`/`name`/`platform` 显式丢弃，只统计字段丢弃数量、不记录值；不接受任意 `status` 文本。
- 状态机冻结边：active→quota_exhausted/pending_manual_oauth/disabled/error；quota_exhausted→active/pending_manual_oauth/disabled/error；pending_manual_oauth→active/disabled/error；error→active/quota_exhausted/pending_manual_oauth/disabled；disabled→active；同态 no-op（无写入/无审计），非法迁移不写。
- 审计：actor 仅 `admin/system`，action 仅 `account.create` / `account.credentials.update` / `account.status.change` / `account.refresh.apply` / `account.refresh.request` / `account.delete`，`target_ref` 仅本地 32 hex UUID，`ip` 可选 ≤45；严禁 email/token/hash/cipher/nonce/请求体/自由错误原因入库。
- **验收（本机已执行）**：DB 中无明文凭据（假密码器边界 + 全库文件扫描）、跨账号/跨字段 AAD 失败（假密码器）、禁用/启用与全部合法/非法状态迁移、去重优先级与 email 规范化、JWT sub 不可由候选提供/覆盖、嵌套 SAVEPOINT 回滚不影响外层、IntegrityError 安全映射、`PRAGMA foreign_keys=ON` 断言、`id` NOT NULL、`sealed_digest` 子密钥语义、bootstrap 后端缺失 fail-fast（patch）、手动刷新零网络且仅审计、删除后 secret 级联删除而 audit 保留、审计白名单、`app/accounts` 无 HTTP/网络 import。**真实 AES-256-GCM 往返与跨 AAD/跨 key_version 用例已编写但因本机缺 `cryptography` 跳过**，未声称已实测（见 memory）。
- **未实施（保持占位，不承诺路线）**：显式“更新已有凭据”、OAuth 的 token 兑换/账号写入/HTTP 路由（v1.11 只落地安全骨架）、上游网络调用、图片/队列；本阶段不新增任何 API/admin 路由（Phase 2 解析/暂存/预览/整批确认已在 v1.9 补齐，并在 v1.10 按独立审查修复暂存总容量/清理时机/确认令牌绑定/异常清理；Phase 3 OAuth 安全骨架见下）。导入的 HTTP/admin 路由与上传入口已于 v1.57 实施（4 条管理路由，见 §4.4）。

### Phase 2 — 导入（本地文件）（v1.10：解析/暂存/预览/整批确认已实施；v1.57：后台入口 4 条管理路由已接线）

- **已实施（v1.9 + v1.10 安全/生命周期修复）**：
  - 修正上限定格：单文件 ≤8 MiB、封套 ≤4 层、候选 ≤1000，超限硬错误（不截断）；**v1.10 新增 imports 目录总容量硬上限 32 MiB（只允许调小）**；
  - 统一受限 extractor + CPA / Sub2API / Generic / txt / Session / Codex adapter；同一对象既是候选又含已知封套时两者都保留；未知键绝不扫描；TXT 规则：忽略空行（只计入 skipped）、行首尾空白会 trim、内部空白令 token 无效；
  - CPA 与 Sub2API 入口均覆盖扁平与嵌套形态，不按文件名或固定顶层格式分流；解析模式只影响来源展示与默认映射；
  - 安全预览三态（有效/重复/无效）+ 来源/计数 + 固定原因码；**重复只看首次命中的依据**；批内与 DB 共用同一优先级；不接受 token 作为去重键；
  - 丢弃列表（2FA、邮件凭据、邮件 key、`expired`/`last_refresh`/`high_quota`/`type`、`chatgpt_user_id`/`organization_id`/`expires_at`/`expires_in`、proxies/concurrency/priority/name/platform 等）单测覆盖；只统计数量、不记录值，并汇总为告警/丢弃计数；v1.10 起非 mapping `credentials`/`extra` 与同容器被覆盖 alias 也计入丢弃（仍不保留值、不扩白名单）；
  - `disabled` 只接受明确布尔语义，确认时直接映射为创建后的 disabled 状态；不接受任意 `status` 文本；
  - `app/imports/staging.py`：白名单随机 ID、0600/0700、单文件 ≤8 MiB、**总容量 ≤32 MiB**、TTL 1 小时；清理时机 = **bootstrap 启动一次 + 每次 `stage` 前**（**无定时后台任务**）；`read` 遇过期文件先删后返回 `staged_not_found`；`stage` 遇 `BaseException` 先删半成品（`KeyboardInterrupt`/`SystemExit`/`CancelledError` 原样传播）；
  - `app/bootstrap.py`：迁移完成后接入一次 `LocalImportStaging(paths.media_tmp_dir).purge()`，失败 fail-fast 阻止启动；
  - `app/imports/service.py`：`prepare_bytes` / `prepare_staged` / `confirm` / `confirm_staged` / `cancel_staged`；HMAC 绑定 + 确认令牌；**确认/取消必须显式传入 `confirmation_token`**，恒定时间比较三方 token；已验证的暂存确认**在 DB 写入前**删暂存，删除失败不写库；上游返回形状不符契约时固定 `commit_contract_error` 且**不误称未写入**；预览/确认异常固定为 `preview_failed`/`commit_failed` 等安全码；**无状态、无 import_sessions、无 HTTP 路由、无网络**；
  - 验收（已在本机 fake-data 执行）：解析/预览/确认全链路；DB 重复与批内重复优先级；`selected_indexes` 合法性与全批回滚（竞争重复、第二条写异常、加密异常）；token/binding/候选篡改拒绝；无/错 token 不删文件、正确 token 先删暂存再入库、删失败不写库；暂存总量/TTL read 删除/BaseException 清理/启动 purge；公开 repr/异常/日志/DB 文件无敏感明文；无 HTTP/网络 import；
- **框架槽位（当前未实现，不构成交付承诺）**：设置项里的上限可配、**定时清理调度**（当前仅启动 + 每次暂存前；非必要，不纳入待办）、**显式“更新已有凭据”**（需二次确认）、批次内 `pending_manual_oauth` 等后续状态流转。（上传 UI/管理面/API 路由已于 v1.57 实施，见 §4.4。）

### Phase 3 — OAuth 本地骨架与授权状态异常标记（v1.11：安全骨架已实施）

- **已实施（skeleton only）**：
  - `OAuthSettings`（`app/config.py`）：显式 `client_id`/`redirect_uri`/`authorization_endpoint`/`token_endpoint`/可选 scope/TTL 600s[60..1800]/max_sessions 8[1..32]；URL 仅 https、无 fragment/userinfo，redirect URI 不得带 query/fragment；仅读 `OAUTH_*` 非秘密变量，**无 `client_secret`**；缺配置→`not_configured`、部分/非法→`invalid_config`，均禁用且不让主启动失败；不从 `PUBLIC_BASE_URL` 或任何默认值推导端点。
  - `0003_oauth_sessions.sql`：只存 32hex id、state/admin subject/redirect URI 的域隔离 HMAC、verifier AEAD 封装与时间/消费字段；未消费 verifier 完整，消费后 verifier 全 NULL；state_hash partial unique + expires/consumed 索引。
  - `app/oauth`（models/parser/pkce/repository/service，**无 HTTP/网络/日志**）：`start(admin_subject)` 生成安全随机 state + PKCE(S256)，state/admin/redirect 用 `FieldCipher.sealed_digest` 域隔离 hash，verifier 以 AAD(`oauth_session`,`<session_id>`,`pkce_verifier`) 加密入库；返回隐藏授权 URL 的 `OAuthStartView`；start 前 purge 过期/已消费并严格限制 max_sessions；bootstrap 迁移后调用一次无配置依赖的 purge（失败 fail-fast）。
  - `complete(admin_subject, pasted, session_id=...)`：完整 callback URL 必须 https、scheme/host/port/path 与配置 redirect URI 严格一致、拒绝 fragment/重复/未知参数、`error`→固定码、输入≤4096 字节；state hash 用 constant-time 比较；raw code 必须绑定当前管理员 session 且 `state_verified=False`；admin hash/未消费/未过期校验后以条件 UPDATE 一次性消费并清空 verifier，成功码 `validated_no_exchange`；所有错误为固定安全码。
  - OAuth disabled 时 start/complete 返回固定 `oauth_disabled`，不写 OAuth 会话或账号；无 OAuth 配置时**不构建任何授权 URL**；bootstrap 仍可独立 purge 已有过期会话。
- **未实施（保持占位，不列为待办）**：生产 token 兑换器、账号/凭据写入、真实上游 refresh 分类与 `pending_manual_oauth` 自动转入、HTTP/API/admin 路由、UI 弹窗/窗口控制；本阶段不改账号状态、不写凭据。框架不提供其他实现路径，也不承诺实现时点。
- **验收（本阶段已执行 fake-data）**：TTL 过期/一次性/并发 claim 仅一个成功；错误码固定且不含 state/verifier/code；disabled 时 start/complete 不写 OAuth 会话或账号（bootstrap 的独立 purge 不计入）；无 OAuth 参数猜测；包内不存在验证码/MFA/邮件自动化路径。

### Phase 4 — 接口/队列/适配器槽位（框架规范；v1.13 API Key 服务、v1.17 验证语义加固）

- **已实施（v1.13 首个切片，API Key 边界）**：
  - 本切片只做 API Key 持久化/鉴权服务，不涉及上游协议实现；仍**不读取 `accountFile/`、不实现验证/风控/浏览器绕过**（无 captcha/MFA/PoW/Turnstile/UA/TLS 指纹逻辑，无浏览器自动化）。
  - `0004_api_keys.sql`：`api_keys` 只存域隔离 `sealed_digest`（64 hex，唯一）、固定 12 字符展示前缀、1..64 UTF-8 字节且禁控制字符的 name、UTC created/last_used/revoked；严格 CHECK + `key_hash` 唯一索引 + 列表/吊销索引；无明文 token/secret 列。
  - 同一迁移以表重建安全扩展 `audit_log.action`（新增 `api_key.create` / `api_key.revoke`），保留旧行、索引与 AUTOINCREMENT 序列；`target_ref` 只写本地 key id，metadata 不含机密；actor/ip 复用既有白名单格式。
  - `app/api_keys`（models/repository/service，无 HTTP/网络/路由/日志）：`secrets` 生成 `sk-lite-` + ≥32 URL-safe；明文仅在 `create` 返回一次；repr/异常/审计不含明文、hash、完整 prefix、name；`verify` 边界拒绝 + hash 查表 + `hmac.compare_digest` 恒时比较，未知/吊销/格式错误内部固定安全码；**授权结论线性化在事务/Savepoint 内一条无值变更的条件写之后**（`UPDATE ... WHERE id=? AND key_hash=? AND revoked_at IS NULL`，仅取/确认写锁、不改列值）——顶层由 `BEGIN IMMEDIATE` 建立写锁事务，嵌套用唯一 `SAVEPOINT` 做同一条件写；外层旧只读快照升级失败或条件写不命中一律 fail-closed、不返回过期 active view；未知/格式错误 token 只做无锁快筛、不抢写锁；有效验证仅 60s 节流单条条件 UPDATE `last_used`（节流语义不变）；`revoke` 幂等且仅首次审计；hash 冲突安全重试/失败回滚。
  - **Phase 4A 切片当时未实施**（该限定只针对 Phase 4A：其中 `app/api`、`app/images` 的纯内部契约已由 Phase 4B 实现，但 HTTP 路由/对外交付面仍不存在）：HTTP 路由、凭据头中间件、真实上游适配器/请求、对外队列/并发、签名 URL、模型目录；不包含任何验证绕过。

> Phase 4B（v1.25）已把其中 `app/api`、`app/images`、纯内存 FIFO、Adapter Protocol + `Unconfigured`、媒体签名纯函数实现为**纯内部契约**；路由/HTTP 交付面仍不存在（见下）。

- **框架槽位（只定义结构与占位，不交付真实上游功能）**：
  - 进程内 FIFO + 全局并发 1–4 + 账号并发 1 + 超时/取消 + 满载 429/Retry-After（槽位定义）；
  - `/v1/models`、`/v1/images/generations`、`/v1/images/edits`（重复 `image` 与 `image[]`、≤16、可选 mask）的接口与错误语义（**均未实现**）；
  - Bearer + `x-api-key` 中间件槽位（当前已实现的 `app/api/auth.py` 只是头解析 + 服务认证桥，**不是 HTTP middleware**）；`b64_json` + 签名 URL 的字段语义；未指定 `response_format` 时按模型目录默认；统一错误体；重启不恢复在途；签名 URL 基于 `public_base_url` 生成；
  - **验收口径（仅当槽位实现后适用，当前未实现，不作为交付承诺）**：并发上限与队列回压可观测；16/17 图边界；`stream=true` 返回 400；错误体与状态码符合 §5.6。

### Phase 4B — 内部框架层（v1.25：**已实施纯内部框架层，无 HTTP 路由**）

> 本阶段由 Master 授权、管理者定格为**纯内部框架层、无 HTTP 路由**，已按该定格实施并回归。以下只记录**当前源树实际存在的模块与语义**；对外暴露面未变。
>
> **运行时接口事实（v1.25）**：`app/api/auth.py` 的头认证桥**不是 HTTP middleware**（无路由、无请求/响应对象）；`app/images/signing.py` 的签名/验签**不是媒体服务**（本模块自身无路由、无文件 I/O、无 DB；媒体存储/读取与唯一公开签名路由由 Phase 5B 的 `app/media` 实现）；`app/images/queue.py` 的 FIFO **不是 worker**（无后台线程/async/任务循环/broker）。三者均不构成可用图片生成/编辑服务。

**已实施模块（纯 Python，无路由）**

| 模块 | 已实现语义 | 明确未做 |
|---|---|---|
| `app/api/errors.py` | OpenAI 风格固定错误规格：code → status/type/message 全部常量，未知/非法 code 安全回退 `internal_error`；仅 `queue_full` 携带固定 `retry_after`；`repr` 不含消息/参数 | 无动态 message、无输入回显、无 FastAPI/HTTP 对象 |
| `app/api/auth.py` | `Authorization: Bearer` 与 `x-api-key` 头解析（大小写无关、重复头一致才接受、双头不一致拒绝、可见 ASCII 且 ≤512 字节，接受直接值对象；恶意 `Iterable`/生成器 fail-closed）；`authenticate` 只按鸭子类型调用 `service.verify`，异常折叠为固定 `authentication_failed`、不记录 token | 无 FastAPI 路由/依赖注入/HTTP 响应对象/**不是 HTTP middleware**；不新增凭据存储 |
| `app/images/models.py`、`catalog.py` | validated DTO 与固定错误码（prompt ≤4000 字符、`n`≤4、编辑图 ≤16、单图 ≤8 MiB、`stream=true` 拒绝）；`EMPTY_CATALOG` 为默认空目录（**无默认模型**），模型条目必须显式声明尺寸/默认响应格式 | 不含真实模型名、上游请求、凭据读取、图片生成；空目录不会回退到任何隐式默认模型 |
| `app/images/adapter.py` | `UpstreamImageAdapter` Protocol；唯一生产占位 `UnconfiguredImageAdapter` 调用固定抛 `UpstreamNotConfigured`（`upstream_not_configured`/503） | 无网络 import/请求、无凭据读取；测试 fake 仅限 test 文件，生产包不输出假图片 |
| `app/images/signing.py` | 严格 HMAC-SHA256 签名/验签纯函数（32 字节密钥、版本标签、32hex 图片 ID、`exp` 上限与解析同源、`/media/images/` 路径约束、恒时比较、先验签再判到期）；含硬编码 known-answer 测试（期望值不经被测函数计算） | **不是媒体服务**：本模块不注册 `/media` 路由、无文件读写/网络 I/O、不查 DB、不生成图片记录、不派生 Host（媒体记录/存储与唯一公开读取路由由 Phase 5B 的 `app/media` 实现） |
| `app/images/queue.py` | 纯标准库**同步**有界 FIFO 状态机：容量 1–10000、全局并发 1–4、账号并发固定 1、`queued/running/cancel_requested/completed/failed/cancelled/expired`、取消/过期/`queue_full` 回压（`retry_after` 1..3600，缺省 1）、到期与槽位释放语义、可注入 clock、payload 不进快照/错误/`repr` | **不是 worker**：无后台线程/async/任务循环/定时器/broker、无持久化、不接 HTTP、不读 DB/账号凭据 |

**明确不变（已核对）**

- Phase 4B 切片当时无 `/v1`、`/media`、`/admin` 路由，`app/main.py` 与 `scripts/verify-phase0.sh` 当时未修改（Phase 4C 才接入管理路由与显式白名单检查）；
- 不引入真实上游 adapter、网络请求、真实凭据读取或验证自动化；
- 无迁移、不建 `images` / `import_sessions` 表；`pyproject.toml` 仅新增 `app.api`、`app.images` 两个包；
- 不引入 Redis / Celery / broker / multiworker；
- 不实现任何 runtime fake 结果。

**验收（本切片已执行）**

- 新增包的边界测试断言包内禁止 `httpx` / `requests` / `socket` / `urllib` / `fastapi` / `APIRouter` / `accountFile` / 浏览器 / 代理关键词；
- fake-only 单测覆盖：固定错误规格与头解析（含直接值对象与恶意 `Iterable` fail-closed）、DTO 边界、FIFO 顺序/容量/账号锁/取消/过期/回压、`Unconfigured` 固定错误、签名往返/篡改/过期/路径穿越与硬编码 known-answer；
- Phase 4B 当时全量 `python -m unittest discover -s tests -t .`：**Ran 648 tests, OK (skipped=31)**（617 个未跳过测试通过）；`test_images_*.py`：**163 OK**（0 skip）；`bash scripts/verify-phase0.sh`：`PHASE0-STATIC-CHECKS: PASS`；
- 新增模块的 glob 口径（禁止相加）：`test_api_*.py` **111 OK** = Phase 4B `app/api` 专属 **55 OK**（`test_api_auth.py` 28 + `test_api_errors.py` 21 + `test_api_package.py` 6）+ `test_api_keys_*.py` **56 OK**（`test_api_keys_migration.py` 14 + `test_api_keys_package.py` 8 + `test_api_keys_service.py` 34 + `test_api_keys_support.py` 0）；`test_api_keys_*.py` 同时被 `test_api_*.py` 匹配，111 与 56 重叠，不能相加；
- 本次新增模块（`test_api_*.py`、`test_images_*.py`）的 unittest **无 skip**；skip 均来自既有依赖缺失/仅 POSIX 用例；
- 本机缺 `cryptography` / `fastapi` / `httpx` 等依赖，保留既有 skip，不以 skip 冒充通过。

**边界清单回填（历史：v2.11 提交前记录；v2.13 记录批准；v2.14 记录 Phase 4D transport shell 实施；v2.21/v2.23 为提交后基线快照；**v2.35 为当前版本**）**：F8 = Adapter Protocol + `Unconfigured` placeholder；F12 = 签名纯函数 + **Phase 5B 媒体服务已实施（已随 `c83427f`+`76efaca` 提交推送；partial placeholder：`0006_images.sql` images 表、`app/media` 安全存储/软删除/水位/清理、唯一公开签名读取路由；对外交付仍受真实 adapter 未配置限制）+ Phase 5C 图片库/下载令牌/单删与批量软删除已实施（v1.47 实施；v1.52 记录本切片唯一最终全量已通过 `Ran 1088 tests, OK (skipped=80)`，1008 个未跳过通过，v1.51 为最终验证前快照），5C 未实施项仅重算历史/恢复/真实生图**；F15 = 进程内有界 FIFO 纯内存 placeholder；F11 = **已实施的 partial placeholder**（三条对外端点 + API Key 鉴权 + 固定校验 + models 空列表 + 合法生成/编辑固定 503；已随 `14ea269` 提交推送；仍无真实 adapter/媒体交付）；F13 = **部分实现 placeholder**（单管理员认证、会话/CSRF 与 API Key 列表/创建/吊销；账号页扩展为 4 条管理路由 / 白名单 9→13，v1.36 实施、v1.37 复审局部一致性修复、已随 `54929ab` 提交推送；图片库扩展已按 Phase 5C 实施（v1.47：列表/会话预览/一次性下载令牌/单删与批量软删除，无恢复/重算历史）；导入与设置页其余项仍空）。不写替代方案、人工流程或重新评估。

**未验证**：真实 AES-256-GCM 往返、Docker/Caddy 实跑、FastAPI TestClient、真实上游/网络、真实凭据、多线程/多进程并发；本切片不构成生产能力或可用性承诺。

### Phase 4C — 单管理员后台 + API Key 生命周期（v1.28 最终验证，v1.29/v1.30 沿用：**已实施 HTTP/UI 接线并完成最终验证**）

> Master 已明确优先实现真正功能，并明确搁置/撤销低价值“设置注册表/运行时蓝图”方向；本切片**不包含**设置注册表、运行时蓝图或任何配置注册表抽象。以下为当前实施定格；源树已按此接入管理路由与静态资源（已随 `c2ac253` 提交并推送）。

**范围（唯一允许的管理路由集合 + 静态资源）**

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/` | 根路径安全跳转：已登录 → 设置页；未登录 → 登录页 |
| GET | `/admin/login` | 登录页 |
| POST | `/admin/login` | 登录（CSRF：独立预登录 cookie + 派生表单 token） |
| POST | `/admin/logout` | 登出（清除当前会话） |
| GET | `/admin/password` | 改密页 |
| POST | `/admin/password` | 改密（成功后删除初始化文件并清除全部会话） |
| GET | `/admin/settings` | 设置页（API Key 安全 view） |
| POST | `/admin/settings/api-keys` | 创建 API Key（token 仅响应展示一次） |
| POST | `/admin/settings/api-keys/{key_id}/revoke` | 吊销 API Key |
| GET | `/static/*` | `StaticFiles` 静态资源（`app.css` / `app.js`） |

**明确不做（Phase 4C 范围）**：`/admin/accounts`（账号页已由 Phase 4E 于 v1.36 精确扩项，4 条路由）、`/admin/images`、`/media/*`、`/v1/*`、图片/媒体、账号导入、OAuth 回调、公开 health；无真实上游/网络/凭据读取/假图；不改 `api_keys` schema；不扩 `audit_log.action`（登录/会话不新增审计事件）；不建 `images`/`import_sessions`；不引入 Redis/Celery/broker/multiworker。

**管理安全**（完整定格见 §6.1）

- 首启单管理员 + 随机初始密码写入密钥卷内固定初始化文件（`0400` + app UID，日志仅路径）；DB 只存 verifier；首登强制改密，成功后删初始化文件；**不提供恢复/替代路径**。
- `PBKDF2-HMAC-SHA256`：600000 迭代、随机 16B salt、32B derived key、版本化编码；密码 12..256 UTF-8 bytes、拒控制字符；不存储/显示/记录明文。
- 会话只存 token 域隔离摘要；`__Host-` cookie + `Secure`/`HttpOnly`/`SameSite=Lax`/`Path=/`；闲置 30 分钟滑动（认证成功且不清理 cookie 的管理响应重发同名 cookie，`Max-Age=1800`）、绝对 12 小时仅由数据库拒绝；改密清除全部会话；登出/改密成功清 cookie，认证或 CSRF 失败、未认证请求、登录前 cookie 路径不重发。
- 非 GET 全 CSRF（登录预登录 cookie 派生、认证后会话派生）；连续失败 5 次后 60 秒起指数退避、上限 15 分钟、通用失败消息。

**API Key 设置页**

- 列表只读安全 view（name/prefix/created/last_used/status），不显示 token/hash；新增只读 list 查询，不改 schema。
- 创建：token 只在同一不缓存 HTML 响应（`Cache-Control: no-store`）中展示一次，不写日志/不回显。
- 创建/吊销复用 `ApiKeyService`（`actor=admin`、`ip=None`）；吊销幂等；未知/已吊销 id 返回固定安全结果。

**数据/路由接入**

- forward-only `0005`：仅 `admin_credentials`/`admin_sessions` 及索引；不改 0001–0004。
- 允许新增管理包、接入 FastAPI 路由、Jinja2 模板与 `StaticFiles`；`docs_url`/`redoc_url`/`openapi_url` 仍为 `None`。
- `app/main.py` 禁路由静态检查改为**显式白名单**：只允许上表管理路由 + 静态路由，**不得**放宽容许任意路由/任意前缀。

**验收（已执行：最终全量 + 定向证据）**

- 纯 service/DB fake tests：初始化文件权限/只读/日志无值、PBKDF2 编码与迭代、密码边界（11/12/256/257 bytes、控制字符）、首登强制改密、初始化文件删除失败的安全行为、会话滑动/绝对过期/改密清除全部会话、CSRF 预登录/会话派生 token、退避与通用消息、API Key list/create/revoke 与一次性展示。
- 迁移测试：`0005` 版本、表/索引/CHECK、旧迁移未改。
- 路由/HTTP 测试：FastAPI `TestClient` 覆盖**路由白名单**（不存在额外路由）、CSRF 缺失/错误被拒、`__Host-` 与 cookie 属性、`no-store`、未登录跳转、改密后旧会话失效；**若缺 `fastapi`/`httpx` 依赖则跳过并如实记录，不以 skip 冒充通过**。
- 静态检查：禁路由白名单、`accountFile` 禁读/禁列、互链版本一致、无替代/人工/重评路径扫描。
- 现有全量回归：`python -m unittest discover -s tests -t .`（记录实际命令与输出）。
- 未验证项如实记录（Docker/Caddy、真实 HTTPS Cookie 行为、真实浏览器 CSRF 等）。
- **当前证据（2026-11-14，最终验证）**：`python -m compileall -q app tests` OK；`python -m unittest discover -s tests -t .` = **Ran 750 tests, OK (skipped=40)**（**710 个未跳过测试通过**，非 750 全部通过）；`bash scripts/verify-phase0.sh` PASS；`git diff --check` 无输出（仅 CRLF warning）。该全量是本切片跨迁移/bootstrap/共享安全/main 路由/static 脚本的**唯一一次最终全量例外**，后续局部修复只跑定向：`python -m unittest tests.test_admin_routes tests.test_admin_package tests.test_admin_service tests.test_app` = `Ran 57 tests, OK (skipped=10)`。此前全量 `Ran 743 tests, OK (skipped=39)` 降为**局部收口前的历史基线**。本机缺 `fastapi`/`httpx`，TestClient 流程测试仍 skip；真实 HTTPS/浏览器/Docker/Caddy/AES 未验证，POSIX 权限部分 skip。另：当前本机 Windows 严格生产权限下，已有 initial password 文件的真实重启路径无法验证且会 fail-closed；生产目标为 Debian/POSIX，相关行为仅通过 `allow_non_posix`/mock 测试覆盖，不提供恢复/替代路径。

### Phase 4D — 图片 API transport shell（v1.31 批准；**v1.32 已实施 transport shell；v1.33 收尾修复 content-length 解析与解析异常收窄；v1.34 只校正文档事实；v1.35 记录已随 `14ea269` 提交推送（基线校正，代码与测试不变）**）

> **实施事实（v1.32）**：`app/api/routes.py` 只注册下表三条路由，`app/api/multipart.py` 做受限内存结构解析（`model` 必填无默认；MIME 白名单/真实解码不在内），`app/api/errors.py` 新增固定 413 规格；`app/main.py` 只 include `admin_router` + `api_router` 并只 mount `/static`（v1.32 当时；Phase 5B 起为 `admin_router` + `api_router` + `media_router` 三个 router，`/static` 仍为唯一静态挂载）；`scripts/verify-phase0.sh` 对 admin 9 条与 API 3 条装饰器做源码级精确白名单。合法请求固定 503，**仍不构成可用图片服务**。以下冻结范围与验收要求继续有效。

**唯一新增路由集合（在 Phase 4C 管理白名单之外）**

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/v1/models` | 必须 API Key 鉴权；可返回显式空列表（`{"object":"list","data":[]}`），不虚构模型 |
| POST | `/v1/images/generations` | API Key + JSON；DTO 校验后未配置 adapter 固定 503 |
| POST | `/v1/images/edits` | API Key + multipart（已有生产依赖 `python-multipart`）；DTO 校验后未配置 adapter 固定 503 |

**行为定格**

- 鉴权：复用 `app/api/auth.py` 头解析与 `ApiKeyService.verify` 桥；失败固定 401 + OpenAI 错误体；不绕过、不新增凭据存储。
- `models`：可为 `EMPTY_CATALOG` 派生的**显式空列表**（无默认模型）；空列表仍需鉴权；不暴露账号/上游内部模型/额度。
- 生成/编辑：`model` 为**必填**（非空合法文本，去空白后 1..128 字符；缺失/空值固定 `400 invalid_model`），随后完成既有 DTO 校验（prompt ≤4000、`n`≤4、编辑 ≤16 图、单图 ≤8 MiB、`stream=true` → 400），再由 `UnconfiguredImageAdapter` 固定抛 `upstream_not_configured` → **503**。安全校验失败必须先于 503；**不生成假图、不读取账号凭据、不发起任何上游请求**。
- 队列：默认 1/10/300/5 仅作为运行配置边界；未接账号调度前不得声称已实际排队或执行并发。
- 允许改动：`app/main.py`、`app/api`（transport/router 接线）、`scripts/verify-phase0.sh` 白名单精确扩项、测试；不得改 `pyproject.toml`、migrations、deploy；不得新增模板/静态资源（本切片只是 API 传输层）。
- 禁止：`/media`、health、chat、responses、Anthropic、SSE/WebSocket、任何未鉴权端点、真实 adapter、网络请求、读 `accountFile/` 或账号凭据、假图、后台线程/async worker。

**验收与测试计划（定向）**

- API Key 缺失/错误 → 401；双头不一致 → 401；`stream=true` → 400；编辑 17 图 → 400；单图 >8 MiB → 400；未配置 adapter → 503 `upstream_not_configured`；`/v1/models` 空列表且必须鉴权；不存在 `/media`/health/chat/SSE。
- 路由集合精确等于 Phase 4C 白名单 + 本表三端点 + `/static`；源码/脚本静态扫描禁止上游、凭据、假图关键词。
- 本机缺 `fastapi`/`httpx` 时 TestClient 用例如实 skip；缺 `python-multipart` 时 multipart 用例如实 skip（不得冒充通过）。
- 只有同时跨越迁移/启动/公共路由/共享安全等多个边界时才由主会话明确授权一次最终全量；本切片默认不含全量。
- **实施与验证事实（v1.32 历史快照，114/22 为历史修复前数字，已由 v1.33/v1.34 的 134/24 取代）**：定向验证为 `python -m compileall -q app/api app/images tests/test_api*.py tests/test_app.py tests/test_admin_routes.py` OK；`python -m unittest tests.test_api_routes tests.test_api_errors tests.test_api_auth tests.test_api_package tests.test_app tests.test_admin_routes` = `Ran 114 tests, OK (skipped=22)`；`bash scripts/verify-phase0.sh` PASS；`git diff --check` 无输出（仅 CRLF warning）。本机缺 `fastapi`/`httpx`，新增 TestClient 流程测试如实 skip；**未运行全量**。
- **收尾修复与复验事实（v1.33，134/24 仍为当前测试证据；v1.34 仅校正文档事实，未重跑测试）**：`_read_body` 的 `Content-Length` 只接受 ASCII 十进制数字（`isascii()`+`isdigit()`），`²`/`\xb2`、全角/阿拉伯数字、符号、空白、空串、混合与超长声明一律固定 `413 payload_too_large`，不抛裸异常、不泄露输入；前导零正常接受。`_parse_generation_payload` 只捕获 `(UnicodeDecodeError, ValueError, RecursionError)`，`MemoryError`/`AttributeError` 不再被吞，`KeyboardInterrupt` 透传。定向复验：`python -m compileall -q app/api tests/test_api_routes.py` OK；`python -m unittest tests.test_api_routes tests.test_api_errors tests.test_api_auth tests.test_api_package tests.test_app tests.test_admin_routes` = `Ran 134 tests, OK (skipped=24)`（本机缺 `fastapi`/`httpx`，TestClient 流程如实 skip）；`bash scripts/verify-phase0.sh` = `PHASE0-STATIC-CHECKS: PASS`；`git diff --check` 无输出（仅 CRLF warning）；**未运行全量**。

### Phase 4E — 管理账号页（v1.31 批准、v1.35 精确范围定格、**v1.36 实施（仅已有账号子集，定向验证）、v1.37 复审局部一致性修复；v1.38 提交前准确性措辞小修（无行为改变）；v1.39 记录已随 `54929ab` 提交推送**）

> 只管理已有账号（新增管理路由**共 4 条 = 1 GET + 3 POST**；管理面白名单 9 → 13，对外 API 仍 3 条、`/static` 不变）；导入、凭据编辑/读取、刷新额度、真实上游仍不实现。

**唯一新增路由集合（在 Phase 4C 管理白名单之外，共 4 条 = 1 GET + 3 POST）**

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/admin/accounts` | 分页 + 状态/来源筛选；会话鉴权；安全展示 |
| POST | `/admin/accounts/{account_id}/enable` | CSRF；走 `AccountService` 状态机 |
| POST | `/admin/accounts/{account_id}/disable` | CSRF；走 `AccountService` 状态机 |
| POST | `/admin/accounts/{account_id}/delete` | CSRF + 同一路径双步确认；复用 `AccountService` 删除与审计 |

- `account_id` 只接受本地 32hex UUID；未知/非法 id 固定安全结果，不回显输入。
- 列表只渲染安全字段：本地 id 掩码、`source`、`status`、`plan_type`、额度重置时间、上次刷新、创建时间；**不得**渲染本地 `account_id` 明文、`jwt_sub`、`email_hash`、quota 快照 JSON、access/refresh/id token、密码、任何 secret、API Key 或 hash。
- 未授权/CSRF/must_change/cookie 滑动与既有后台完全一致：未登录按 Phase 4C 跳转/拒绝，CSRF 缺失/错误固定 403，must_change 仅允许改密/登出，`__Host-` 会话 cookie 只在认证成功且不清理 cookie 的响应重发 `Max-Age=1800`。
- 筛选只接受白名单状态与 `source_type`；分页参数有上限；不新增任意 SQL/排序注入面。
- 启用/禁用复用 `AccountService` 的 enable/disable；审计 `actor=admin`、`ip=None`；不新增 audit action；非法/同态迁移零写入（同口径：`accounts`/`account_secrets`/`audit_log` 零写入、零审计，不含会话滑动）。
- 删除固定在**同一** `POST /admin/accounts/{account_id}/delete` 路径做**双步确认**：首个不带 `confirm` 的请求只渲染确认表单、**不执行删除**；第二个携带固定 `confirm` 值与 CSRF 令牌才删除；复用 `AccountService` 删除与审计（`account_secrets` 由既有 FK 级联删除密文）；不新增 audit action；删除失败/不存在均固定安全错误；不做批量删除、不做恢复。
- **写入边界（v1.38 精确化）**：列表 GET 与删除第一步只读，对账号元数据（`accounts`）、`account_secrets` 与 `audit_log` 零写入/零审计；认证成功会按 Phase 4C 规则滑动 `admin_sessions`（正常会话维护，不计为账号写，也不产生审计事件），不据此声称“完全无写入”。
- **不做**：导入、凭据编辑/读取/展示、刷新、额度请求、OAuth、重新认证、批量操作、图片库、其他设置项。
- 迁移：首版不加；不为分页/筛选预建索引，除非实际性能测量明确必要并另行批准。
- 允许改动：`app/admin/routes.py` 精确扩项、模板/静态资源、`app/main.py`（如白名单校验需要）、`scripts/verify-phase0.sh`、测试；不得改 `pyproject.toml`、migrations、deploy。
- **验收（定向）**：未登录请求按 Phase 4C 既有跳转/拒绝语义处理；CSRF 缺失/错误 → 403；筛选只接受白名单值；分页边界；enable/disable/delete 状态机与审计；删除首请求（无 `confirm`）必须不删除且只返回确认表单，第二个带固定 `confirm` 值缺 CSRF → 403；HTML/JS 静态扫描不得出现 `account_id` 明文/`jwt_sub`/`email_hash`/quota JSON/token/secret；路由集合精确等于 Phase 4C 9 条 + 本表 4 条（共 **13** 条）+ 对外 API 3 条 + `/static`；禁止导入/刷新/凭据读取/网络关键词；TestClient 缺依赖如实 skip。
- **定向测试命令（实施时）**：`python -m unittest tests.test_accounts_service tests.test_accounts_package tests.test_admin_routes tests.test_admin_package tests.test_app` + `bash scripts/verify-phase0.sh`；**不跑全量**；本切片不迁移，若实际跨迁移/启动边界由主会话另行授权。

### Phase 5A — 设置持久化与设置页运行参数（v1.39 批准、v1.40 补充定格、**v1.41 已实施（定向验证）、v1.42 记录已随 `d6c67a8` 提交推送**）

> 已实施（v1.41）；持久化成功不等于已执行：队列/媒体尚未接入，不得把参数写成真实并发/排队/清理签名 TTL 已生效。

- 数据：复用既有 `settings`（`key`/`value_json`/`updated_at`），**不新增迁移、不改表结构、不新增 audit action**；SQLite 值覆盖内置默认，缺失 key 走内置默认，已存在的非法已保存值 fail-closed。
- 固定白名单与内置默认（有效范围）：队列全局并发 `1`（1..4）、队列容量 `10`（1..10000）、最大等待 `300` 秒（1..86400）、`Retry-After` `5` 秒（1..3600）、结果保留 `30` 天（1..3650）、磁盘最小可用字节 `1073741824`（1048576..1099511627776，即 1 MiB..1 TiB）。
- 覆盖与回退：SQLite 值覆盖内置默认；**缺失 key 走内置默认；已存在的非法已保存值必须 fail-closed（固定设置错误，不静默回落、不自动改写）**；更新**不新增 audit action、不新增迁移**。
- 页面/路由（已实施）：`GET /admin/settings` 展示全部值（含默认/已保存来源），`POST /admin/settings/runtime` 更新全部值；认证/CSRF/`must_change`/cookie 滑动语义与既有后台一致；管理白名单 14 条 + 静态资源。
- 边界：**固定白名单**，不接受任意 key、任意 JSON 结构或模型目录编辑；不扩其他设置项；未接真实队列/媒体时不声称参数已实际执行；`pyproject.toml` 仅新增 `app.runtime_settings` 包声明，不改迁移/部署。
- 验收（定向）：白名单外 key 固定拒绝；范围外/非法类型固定 400；写入后 `GET` 回显 SQLite 值；缺失 key 走内置默认；已存在的非法已保存值 fail-closed（固定设置错误，不自动改写）；更新不新增 audit action；`media_min_free_ratio`/`media_min_free_bytes` 仅接受 0.01..0.99 / 1048576..1099511627776；CSRF 缺失/错误固定 403；未认证按既有跳转/拒绝；参数不得被描述为真实排队/并发/清理已生效。
- 测试：只跑设置与设置页受影响模块的定向测试 + `bash scripts/verify-phase0.sh`；**不跑全量**（本切片不跨迁移/启动/公共路由/共享安全边界）。

### Phase 5B — 媒体结果存储与签名读取（v1.39 批准、v1.40 补充定格、v1.42 精确批准、**v1.43 已实施（定向验证）、v1.44 存储安全收口、v1.45 切片唯一最终全量验证、v1.46 记录已提交推送 `c83427f`+`76efaca`**）

> 已实施（v1.43；v1.46 记录已随 `c83427f`+`76efaca` 提交推送）：`0006_images.sql` + `app/media`（models/repository/storage/service/routes）+ `GET /media/images/{image_id}` 已落地；真实 adapter 仍未配置，故无实际运行时图片产物，`store_result` 仅由未来 adapter 调用。图片库/下载令牌/单删与批量软删除已按 Phase 5C 实施（v1.47 实施；v1.52 记录切片唯一最终全量已通过，v1.51 为最终验证前快照；5C 未实施项仅重算历史、恢复与真实生图）。
>
> v1.44 收口（纯局部安全加固，不改公开路由/响应方式）：①`cleanup_artifacts` 扫描 `images/` 前先 `lstat` 媒体根本身，根缺失视为无遗留（0），符号链接/非目录/不可访问一律固定 `cleanup_failed` 且**不跟随**进入扫描；`images/` 严格形态、保护集（含永久/未到期/已软删除记录）与“非普通文件不碰”语义不变。②读取路径的边界改述为准确口径：交付前先做 `lstat` + `O_NOFOLLOW` + inode 一致性检查，**框架随后按路径重开（`FileResponse`）的窗口不能由当前实现消除**，不再声称可完全避免该重开 TOCTOU。③bootstrap 清理遇**损坏的已过期路径**（符号链接/非普通目标/不安全形态）时维持 fail-closed：固定 `BootstrapError` 阻止启动，不做恢复、不跳过、不删除非普通目标。
>
> v1.45 最终全量（本切片唯一例外，只记录验证事实，不改代码）：`python -m compileall -q app tests` OK；`python -m unittest discover -s tests -t .` = **Ran 1014 tests, OK (skipped=72)**（**942 个未跳过测试通过**，不得表述为 1014 全部通过）；`bash scripts/verify-phase0.sh` PASS；`git diff --check` clean（仅 CRLF warning）。此前 v1.44 六模块 `Ran 139 tests, OK (skipped=10)` 为最新定向、v1.43 十二模块 `Ran 252 tests, OK (skipped=43)` 为历史定向，均不与 1014/72 相加；媒体 HTTP TestClient、POSIX/`O_NOFOLLOW`、真实 HTTPS/Docker/Caddy/AES/adapter 等**未验证**保持如实记录。

- 迁移（精确）：forward-only `0006_images.sql` 只新增 `images` 表——`id`（32hex 主键）、`account_id`（**可空**，FK → `accounts.id` `ON DELETE SET NULL`，账号删除**保留**图片记录并置空关联）、`format`（仅 `png`/`jpeg`/`webp`）、`bytes`、`sha256`、`path`（相对路径）、`created_at`、`expires_at`（可空=NULL 永久）、`deleted_at`（可空=软删除时间）；建立有效图片索引（过期/账号/删除状态）；**不改** `0001`–`0005`，**不扩** `audit_log.action`；不含 `size` 列。
- 存储服务（`app/media`，精确）：只接受魔数与声明 bytes 匹配的 PNG/JPEG/WebP；大小受既有 `RESULT_MAX_BYTES` 运行配置限制；随机 opaque 路径（不可枚举、不暴露宿主路径）；文件 `0600`；原子写 + `fsync`；任何失败清理半成品；软删除元数据并立即删除文件；新图 `expires_at = created_at + runtime retention_days`（默认 30 天）；**永久图与未到期图不会被水位或清理删除**。
- 磁盘准入（精确）：写入前先清理到期图；使用 runtime settings 阈值（默认可用空间 <10% 或 <1 GiB 时拒绝新写入）；**不得**删除未过期或永久图。
- 清理时机：bootstrap 迁移后执行一次；每次新增媒体结果写入前执行；**无定时后台任务**。
- 公开读取（唯一新增路由）：`GET /media/images/{image_id}` 只接受有效签名 `exp/sig`；先验签，再查活跃未过期记录与安全路径；任何无效/过期/缺失/已删除统一 `404`；不校 API Key；不从 `Host` 推导 URL；响应仅允许固定三种 MIME，并带 `nosniff`/`no-store`。
- 签名 URL 方法：`media_url_ttl` 上限 3600 秒仅供未来发 URL 方法使用；本切片可提供服务方法生成签名 URL，但**不得**让生成端点假造输出。
- 测试边界：真实 adapter 未配置，无生产运行时结果；测试直接调用 media service 构造 bytes，不属生产 fake image。
- 不做：`/admin/images` 图片库管理（预览/下载/单删/批删、重算历史）与下载令牌/批量删除已在 Phase 5C（v1.47）实施；**未做**“重算历史”与批量恢复；无假图、无真实上游 adapter、无账号调度；`public_base_url` 取值仍待定格。
- 验收：仅新增 `0006_images.sql` 且不改旧迁移/`audit_log.action`；`format`/魔数/大小限制拒绝非法输入；账号删除后图片行仍存在且 `account_id` 为 NULL；软删除后立即删文件；过期/未签名/篡改/超 TTL/已删除的读取统一 404，响应 MIME 仅三种且带 `nosniff`/`no-store`；磁盘阈值命中时拒绝新图且不删永久/未过期图；bootstrap 与写入前清理均不触碰永久/未过期图。
- 测试：本切片跨迁移/bootstrap/公开媒体路由/共享设置边界，**唯一一次最终全量已在 v1.45 完成**（见上）；此后 Phase 5B 局部修复只跑定向。Phase 5C 跨迁移 + bootstrap 清理令牌 + 公开/管理路由，其**唯一一次最终全量**已在 v1.52 完成并通过（`Ran 1088 tests, OK (skipped=80)`，1008 个未跳过通过；首次全量仅因 4 个迁移版本期望遗漏失败，已修 `tests/test_api_keys_migration.py`+`tests/test_readiness.py` 并完成复验），此后只跑定向。
- 后续接手：Phase 5B 已随 `c83427f`+`76efaca` 提交推送（HEAD 与 `origin/main` 一致）；图片库管理/下载令牌/单删与批量软删除已按 Phase 5C 实施（v1.47 实施、v1.52 记录本切片唯一最终全量已通过；未实施项仅重算历史、恢复与真实生图，精确范围见下）；Phase 5C 已随 `eb3a814` 提交推送（HEAD=origin/main）；本阶段框架功能已收尾，**必要开发为无**，等待 Master 指定（未完成分类见 §4.4）；真实 adapter 仍无；外部验证项按 §4.4 保留；无替代/人工/重评路线。

### Phase 5 — 图片留存与管理面图片库（框架规范/占位规划；Phase 5B 已实施、随 `c83427f`+`76efaca` 提交并完成切片唯一最终全量（v1.45），Phase 5C 图片库/下载令牌/单删与批量软删除已实施（v1.47 实施、v1.52 记录切片唯一最终全量已通过））

> 本阶段只定义槽位与验收口径，**不构成生产交付承诺**；依赖真实上游/真实凭据的媒体能力保持未实现。
>
> v1.31 已批准**结果默认留存 30 天**（Phase 4D 范围）；v1.39 把签名 URL TTL（默认 600 秒/上限 3600 秒）与磁盘水位阈值（可用空间 <10% 或 <1 GiB）定格到 Phase 5B 范围；v1.40 定格水位可配范围（0.01..0.99 / 1048576..1099511627776）、清理时机（启动一次 + 每次新增媒体结果写入前，**无定时后台任务**）与管理下载令牌策略；`public_base_url` 仍待定格；图片库管理（`/admin/images`）、下载令牌、单删与批量软删除已由 Phase 5C 实施（v1.47 实施；v1.52 记录切片唯一最终全量已通过，v1.51 为最终验证前快照；5C 未实施项仅重算历史、恢复与真实生图）。

- 临时文件生命周期（媒体卷 `tmp` 子目录 + 启动清理）；私有结果存储；签名 URL；单个全局保留策略 + 重算历史（二次确认）；清理时机 = 启动一次 + 每次新增媒体结果前（无定时后台任务）；磁盘水位拒绝新请求；
- `/admin/images` 预览/下载/单删/批删（预览/下载只经 `GET /admin/images/{id}/content` + 会话/一次性下载令牌（会话授权、绑定 `image_id`/`download`、一次性、300 秒、不写明文、不与签名 URL 互相代偿；**Phase 5C 已实施（v1.47）**））；仅展示全局规则派生的过期状态；
- **验收**：过期清理不触碰永久图；水位低于阈值时新请求被拒且数据未删；签名过期后不可访问；启动后陈旧临时文件被清；`/admin/images/{id}/content` 无会话被拒、下载令牌重复使用被拒，且与 `/media` 签名路径互不代偿；未执行“重算历史”时永久图无任何自动删除路径，重算需二次确认。

### Phase 5C — 管理面图片库、一次性下载令牌与软删除（v1.46 批准、v1.47 已实施、**v1.52 记录切片唯一最终全量已通过**，已随 `eb3a814` 提交推送）

> 已实施（v1.47；v1.52 记录本切片唯一最终全量已通过，`Ran 1088 tests, OK (skipped=80)`，1008 个未跳过通过，v1.51 为最终验证前快照；已随 `eb3a814` 提交推送）：路由/迁移/模板/服务均按下方范围落地，实施时管理面白名单 14→19；本节其余条目为已落地范围的精确记录。**未实施项（仅此）**：重算历史（二次确认）、删除/批量删除后的恢复、真实生图与真实 adapter（无运行时图片产物）；本节无替代方案/人工/重评路径，实施后未新增公开媒体路径与凭据互代偿。

- 迁移（精确）：forward-only `0007_image_download_tokens.sql` 只新增下载令牌表——`id`（32hex）、`image_id`（FK → `images.id` **`ON DELETE CASCADE`**）、`token_hash`（严格 64hex、**唯一**）、`expires_at`、`consumed_at`（可空=未消费）、`purpose`（固定 `download`）；索引覆盖 `expires_at`/`consumed_at`/`image_id`；**不改** `0001`–`0006`，**不扩** `audit_log.action`。
- 管理路由（精确 **5 条**，实施时管理面白名单 **14→19**，对外 API 仍 3 条）：`GET /admin/images`（安全分页 + **仅** `state`/`format`/`page` 三项筛选，默认只 `active`；无时间筛选）；`GET /admin/images/{id}/content`（会话授权预览；同一路由另有已发下载令牌的 token 分支）；`POST /admin/images/{id}/download`（会话 + CSRF，生成 raw 一次性令牌后 `303` 到同一 content 带 token）；`POST /admin/images/{id}/delete`（双步 `confirm` 软删除）；`POST /admin/images/batch-delete`（双步 `confirm` 批量软删除）。
- 列表字段（精确）：只展示掩码 `id`/`format`/`bytes`/`created`/`expires`/`status`；**不展示** account id/`path`/hash/token；默认只显示 `active`（`expired`/`deleted` 只能显式筛选）；分页固定 25。
- 下载令牌（精确）：raw token **只允许出现在一次 `303 Location` query** 中，不写 DB/HTML/日志（DB 只存 `token_hash`）；有效期 **300 秒**、**一次性**、绑定 `image_id` + `download`；content 响应 `no-store`/`nosniff`/`referrer-policy: no-referrer`；invalid/expired/used/deleted/missing **统一 404**（例外：已认证且 `must_change` 的会话预览分支 `303 /admin/password`）。
- 互不代偿（不变）：不新建 public media 路径；不拿 download token 代替 session 预览；不拿 session 代替已发下载 token。
- 软删除（精确）：立即删除文件 + 写 `deleted_at`；**永久/未到期图仍受自动清理保护**，管理员显式删除可删；批量删除**不提供恢复**。
- bootstrap：迁移后清理过期/已消费下载令牌（与既有清理语义一致，**无定时后台任务**）。
- 测试：开发默认只跑定向；本切片跨迁移 + bootstrap 清理令牌 + 公开/管理路由，**唯一一次最终全量**已在 v1.52 完成并通过（`Ran 1088 tests, OK (skipped=80)`，1008 个未跳过通过；首次全量仅因 4 个迁移版本期望遗漏失败，仅修 `tests/test_api_keys_migration.py`+`tests/test_readiness.py` 后定向 `Ran 55 tests, OK (skipped=2)` 并完成同一切片复验）；此后局部修复只跑定向。
- 验收：`0007` 只新增令牌表且不改旧迁移/`audit_log.action`；列表无 account id/path/hash/token，默认筛选不泄露 deleted；raw token 不落 DB/HTML/日志且只经一次 `303 Location`；过期/重复使用/已删除/缺失统一 404（例外：已认证且 `must_change` 的会话预览分支 `303 /admin/password`），content 带 `no-store`/`nosniff`/`no-referrer`；无会话预览被拒、下载必须带已发一次性令牌；软删除后文件立即消失且 `deleted_at` 写入；批量最多 100 项、ID 严格 32hex、任一非法整批不删；不新增 public media 路径、三种凭据互不代偿。

### Phase 6 — 管理面其余页面与部署（框架功能已收尾；仅外部验收）

> 本阶段只定义页面/部署槽位与验收口径，**不构成生产部署承诺**；其中登录/会话/CSRF 与设置页 API Key 管理已由 Phase 4C 实施，账号页已由 Phase 4E（列表/筛选/启用/禁用/删除）与 v1.57（导入入口 4 条）实施，图片库已由 Phase 5C 实施，Compose/Caddy/`RUNBOOK.md`/离线备份/CI 非发布 multiarch 已落地。**本阶段框架功能已收尾；无待开发项，仅余外部验收（见 §4.4），不新增实施路线。**

- 登录/会话/CSRF、`/admin/accounts`（指标卡/筛选/分页/批量/导入弹窗/进度）、`/admin/settings`；按 `design.md` 落地样式与焦点/减少动效处理；
- Compose 两服务 + 具名卷 + 固定 tag + multiarch CI（`push: false` 非发布验证）+ 首启幂等 + 停机静止点快照（`RUNBOOK.md` §2/§4 手工步骤，bootstrap 不自动备份）+ 升级/回滚文档；
- **验收**：CSRF 缺失被拒；指标卡与批量操作正确；`docker compose down`（**不带 `-v`**）→ `up -d` 后 DB/媒体/配置/密钥/证书仍在；`stop` → **同一静止点快照** → 换镜像 → `up` 后数据仍在（快照必须发生在 app 停止之后）；重建 app 容器后历史密文仍可解密且密钥文件权限仍为 §9 唯一规则（`0400`+属主 app 运行 UID；同一密钥卷；组与其他用户不可读）；升级快照含 SQLite + 媒体 + manifest 且可读取；Caddy 与 app 请求体上限一致；日志轮转与内存限制生效；`down -v` / `volume prune` 未被文档或脚本使用。

### Phase 7 — 收尾（框架一致性核对：框架功能已收尾；仅外部验收）

- 框架一致性：文档间版本/互链一致，`COMPLIANCE_BOUNDARIES.md` 清单与计划、memory 不冲突；
- 安全不变式逐条自查（§9 / §14.1），确认无新增真实凭据、验证自动化或绕过路径；
- **验收口径**：§9 每条不变式有对应的静态检查记录；占位状态与 `COMPLIANCE_BOUNDARIES.md` v2.40 一致；Phase 4B 模块与其“无路由/无网络/无凭据/无假图”边界已按 v1.24/v1.28 核对。**本阶段无待开发项：框架必要功能已收尾，仅余外部验收（§4.4）；不包含**生产部署、真实上游验证或备份/恢复演练，也不承诺这些能力存在。

---

## 14. 风险与不变式

### 14.1 硬不变式（任何 PR 违反即拒绝）

1. `accountFile/` 不进 git、不进构建上下文、不被程序读取或落库。
2. 敏感凭据只以字段级 AEAD 密文存在于 DB；主密钥只在密钥卷与进程内存中。
3. 无公开 `/healthz`，无 chat/responses/Anthropic/搜索/聊天/PPT/PSD/工作台端点。
4. 对外 API 无 SSE/流式；只返回最终 JSON。
5. app 不发布宿主端口；只有 Caddy 对公网开放 80/443。app 仅接入 `internal` 与仅出站的 `egress`（egress 不提供入口、不配代理、不接 Caddy）。
6. 无原始 Token 导出/复制/展示；日志与错误响应不含凭据。
7. 去重顺序固定为 account ID → JWT `sub` → 规范化 email；access token 永不作主键。JWT `sub` 只从 access_token 本地无验签解析，作为 best-effort 去重提示，不接受导入候选声称的 `jwt_sub`/`sub` 字段。
8. 导入不保存、不使用 2FA 种子、邮件凭据或邮件访问 Key；MFA 不提供任何自动化路径。
9. 无 OAuth 回调路由、无弹窗控制/读取、无验证码/MFA/邮箱取码自动化。
10. 全局并发 ≤4 且账号并发固定 1；无 Redis/Celery/持久队列；重启不重放在途任务。
11. 永久图片与未过期图片**永不**因磁盘水位或清理任务被删除；唯一例外是管理员显式执行“重算历史”（二次确认）将永久图重新纳入全局到期规则。
12. 任何删除卷的操作（`down -v` / `volume prune`）在文档中被明确禁止。
13. `/v1/*` 仅三个操作端点且全部要求 API Key；对外图片读取只经 `/media/images/{id}?exp=...&sig=...` 签名路径，不挂在 `/v1` 下，签名即唯一凭据；管理面预览/下载只走会话鉴权的内部路由 `GET /admin/images/{id}/content`（v1.40 定格：会话授权下签发、绑定 `image_id` + `download` 用途、一次性、300 秒、不写 token 明文），两者不得互相代偿；
14. 主密钥仅在独立具名卷 `chatgpt2api_secrets` 与进程内存；不进入镜像/DB/环境变量/普通日志，Compose 不使用 Swarm/Compose secrets；密钥卷绝不随版本回滚或重建；密钥文件权限**唯一为** `0400` + 属主 app 运行 UID（拒绝 0440/组读）；entrypoint 归一化属主/模式但绝不改内容，bootstrap 启动时再校验长度/权限。
15. 升级/迁移备份必须包含 SQLite + 媒体 + manifest；快照必须先在**停止 app 的静止点**创建（非在线备份，不得在运行中分别抽取 DB 与媒体）；回滚恢复同一快照的 DB 与 media，并向管理员确认“快照之后的变更不合并恢复”。
16. V1 仅支持全局图片保留策略；不提供单图永久或每图 override；“重算历史”是唯一下调既有永久图的显式操作，且必二次确认。
17. 导入格式兼容只能通过**显式、受限、可审计**的 adapter/extractor 扩展（含最大深度与最大候选数上限）；**不得**引入不受限 JSON 深搜、任意键探测或模糊/猜测 token 提取。
18. 管理面 HTTP 路由当前为 **23** 条（Phase 4C 白名单 9 条：登录/登出/改密/设置页/API Key 创建与吊销/根路径跳转；Phase 4E 精确扩项 4 条：`GET /admin/accounts`、`POST .../enable`、`POST .../disable`、`POST .../delete`；Phase 5A 精确扩项 1 条：`POST /admin/settings/runtime`；Phase 5C 精确扩项 5 条图片库路由，v1.47 已实施；v1.57 精确扩项 4 条账号导入入口路由：`GET /admin/accounts/import`、`POST /admin/accounts/import`、`POST /admin/accounts/import/confirm`、`POST /admin/accounts/import/cancel`，无 GET 预览路由；未实施的扩项不得提前注册）+ 静态资源，对外 API 仍 3 条；`/static` 仍为唯一静态挂载。`app/main.py` 禁路由检查必须保持显式白名单，不得放宽为任意路由或任意前缀；未实施的扩项不得提前注册。
19. 管理员密码只以版本化 PBKDF2 verifier 存在于 DB；明文密码、初始密码、会话 token 不进入日志/错误响应/审计；初始化文件只在首登改密成功后删除，不提供恢复/替代路径。
20. 会话只存 token 域隔离摘要，cookie 必须 `__Host-` + `Secure`/`HttpOnly`/`SameSite=Lax`/`Path=/`；全部非 GET 校验 CSRF；改密清除全部会话。
21. `/v1` 只允许 Phase 4D 的三个端点且全部要求 API Key（已实施 transport shell 并随 `14ea269` 提交推送）；`models` 返回 `EMPTY_CATALOG` 派生的显式空列表但**仍须鉴权**；生成/编辑只能在安全校验之后固定 `503 upstream_not_configured`，绝不输出假图、不读账号凭据、不触上游；不得因此新增 `/media`、health、chat、SSE。
22. 账号页只管理已有账号（列表/筛选/启用/禁用/删除，共 4 条管理路由）；导入只经 v1.57 的独立导入入口 4 条路由（上传/预览/确认/取消），不编辑/读取凭据、不刷新额度/不触网络；不得渲染本地 `account_id` 明文、email_hash、JWT sub、quota JSON、token、secret 或 hash；删除必须在同一 POST 路径双步确认（首个无 `confirm` 请求只渲染确认表单且不删除，第二个带固定 `confirm` 值 + CSRF 才删除）并复用 `AccountService` 审计；不做批量/恢复；首版不新增迁移。
23. 测试默认定向：每个子切片只跑受影响模块的定向测试；只有改动同时跨越迁移/启动/公共路由/共享安全/部署等多个运行边界时，才由主会话明确授权一次最终全量。文档、格式与局部小修一律不得跑全量。
24. 设置持久化（Phase 5A）只能写固定白名单参数（并发 1..4、容量 1..10000、最大等待 1..86400 秒、`Retry-After` 1..3600 秒、保留 1..3650 天、URL TTL 60..3600 秒、`media_min_free_ratio` 0.01..0.99 默认 0.10、`media_min_free_bytes` 1048576..1099511627776 默认 1073741824），复用既有 `settings` 表且不新增迁移、不新增 audit action；缺失 key 走内置默认，已存在的非法已保存值必须 fail-closed（固定设置错误）；不得接受任意 key、任意 JSON 结构或模型目录编辑；未接真实队列/媒体前不得声称已执行。
25. 媒体结果（Phase 5B，v1.43 已实施、v1.44 存储安全收口、定向验证）只新增 `0006_images.sql` 的 `images` 表（`id` 32hex、`account_id` 可空 `ON DELETE SET NULL`、`format` 仅 png/jpeg/webp、`bytes`、`sha256`、相对 `path`、`created_at`、`expires_at`、`deleted_at`；有效图片索引覆盖过期/账号/删除；不改旧迁移、不扩 `audit_log.action`）；`app/media` 只接受 PNG/JPEG/WebP 魔数与 bytes 匹配，大小受 `RESULT_MAX_BYTES` 限制，随机 opaque 路径、`0600`、原子写 + `fsync`、失败清理，软删除元数据且立即删文件；新图 `expires_at = created_at + runtime retention_days`（默认 30 天）；账号删除保留图片；清理时机仅 bootstrap 迁移后一次 + 每次新增媒体结果写入前（无定时后台任务）；磁盘准入按 runtime settings 阈值（默认 free <10% 或 <1 GiB 拒绝），绝不删除未过期/永久图；唯一新增公开路由为 `GET /media/images/{image_id}`，只接受有效签名、先验签后查活跃未过期记录与安全路径，任何无效/过期/缺失/删除统一 404，不校 API Key、不从 `Host` 推导 URL，响应仅固定三种 MIME + `nosniff`/`no-store`；`media_url_ttl` 上限 3600 秒仅供未来发 URL 方法，本切片可提供服务方法生成签名 URL，但不得让生成端点假造输出；真实 adapter 未配置，测试直接调用 media service 构造 bytes，不是生产 fake image；图片库/下载令牌（300 秒/一次性/绑定 `image_id`+`download`）/单删与批量软删除已按 Phase 5C 实施（v1.47 实施；v1.52 记录切片唯一最终全量已通过，v1.51 为最终验证前快照；5C 未实施项仅重算历史、恢复与真实生图；见第 26 条）；Phase 5B 已随 `c83427f`+`76efaca` 提交推送。
26. 图片库管理（Phase 5C，v1.46 批准、v1.47 已实施、**v1.52 记录切片唯一最终全量已通过**）已落地：forward-only `0007_image_download_tokens.sql` 新增下载令牌表（`id` 32hex、`image_id` FK → `images.id` `ON DELETE CASCADE`、`token_hash` 严格 64hex 唯一、`expires_at`、`consumed_at` 可空、`purpose` 固定 `download`；索引覆盖 expires/consumed/image），不改旧迁移、不扩 `audit_log.action`；管理面精确新增 **5 条**路由（`GET /admin/images` 安全分页 + **仅** `state`/`format`/`page` 筛选（默认只 `active`，无时间筛选）；`GET /admin/images/{id}/content` 会话预览，同一路由含 token 分支；`POST /admin/images/{id}/download` CSRF 生成一次性 raw 令牌后 `303` 到该 content；`POST /admin/images/{id}/delete` 与 `POST /admin/images/batch-delete` 双步 `confirm` 软删除），实施时白名单 14→19、对外 API 仍 3 条；列表只展示掩码 `id`/`format`/`bytes`/`created`/`expires`/`status`，不展示 account id/`path`/hash/token，默认只 `active`、`expired`/`deleted` 仅显式筛选、分页 25；批量勾选框只对 `active`/`expired` 渲染（`deleted` 行不可选，也无预览/下载/删除），batch 表单保持固定 action + csrf；下载令牌明文只允许出现在**一次** `303 Location` query，不写 DB/HTML/日志，300 秒/一次性/绑定 `image_id`+`download`，content 响应 `no-store`/`nosniff`/`referrer-policy: no-referrer`，invalid/expired/used/deleted/missing 统一 404；软删除立即删文件并写 `deleted_at`，永久/未到期图仍受自动清理保护，批量不恢复；不新建 public media 路径，不拿 download token 代替 session 预览，不拿 session 代替已发下载 token；bootstrap 迁移后清理过期/已消费令牌（无定时后台任务）。

### 14.2 主要风险与缓解

| 风险 | 缓解 |
|---|---|
| 上游非公开接口变更导致生成/编辑失效 | 框架当前不实现真实 adapter 与上游调用，不构成生产能力或可用性承诺；不设真实上游可用性缓解 |
| 真实凭据样本误入 git/镜像 | §2 门槛 + Phase 0 阻断 + 构建上下文检查 |
| 密钥丢失导致历史数据不可解密 | 密钥单独备份说明 + 备份演练（Phase 7） |
| 单 worker 成为瓶颈 | 明确并发上限与 429 回压；不引入队列基础设施 |
| 队列内存占用过高 | 小容量 FIFO + 请求体大小上限 + 快速拒绝 |
| 图片占满磁盘 | 水位拒绝 + 保留策略 + 清理任务；不牺牲永久数据 |
| 管理面会话被盗用 | 单管理员 + `Secure`/`HttpOnly`/`SameSite` + CSRF + 登录限速 |
| OAuth 无真实兑换 | 仅保留本地 start/complete 校验骨架（成功码 `validated_no_exchange`，未配置固定 `oauth_disabled`）；无 token/账号写入/HTTP 路由，不提供其他实现路径，也不承诺实现时点 |
| 只备份 SQLite 导致回滚后媒体缺失 | 同一升级快照含 DB + 媒体 + manifest；恢复后校验孤儿/缺失记录 |
| base64 响应膨胀内存 | 单任务结果/响应字节上限 + Caddy/app 一致请求体上限 + 内存限制；超限明确报错或仅交付 URL |
| 密钥卷被误随镜像重建 | 独立具名卷 + 固定挂载 + 绝不 `down -v`/重建；重建 app 容器后解密验收 |

---

## 15. 冻结与变更流程

- 本文档为**冻结基线**；实施中若发现必须偏离，先停下，向 Master 说明理由与影响，获准后：
  1. 提升文档版本并在"变更记录"补一行；
  2. 再改代码。
- 未获批准的偏离不得进入代码或部署。
- **边界清单联动（v1.53）：** `COMPLIANCE_BOUNDARIES.md` 是与本计划、`memory.md` **同步维护**的“无法实现功能清单（框架基线）”，当前版本为 **v2.40**（v1.58/v2.40 做框架完成度与未完成功能清单收尾：新增 §4.4 当前清单（必要开发=无 / 外部验证 / 边界内不实现 F1–F16 / 非必要未纳入待办）、修正导入入口/运行参数/媒体清理/离线备份/CI 的过时当前表述、Phase 6/7 改为“框架功能已收尾，仅外部验收”、迁移前备份明确为 RUNBOOK 手工停机快照，F 事实不变；v1.57/v2.39 = 账号导入后台入口 S1–S4；v1.56/v2.38 做 CI 与发布基础：唯一 workflow `.github/workflows/ci.yml`（门禁 + 非发布 multiarch 构建验证）、`tests/test_build_pins.py`、`verify-phase0.sh` CI/构建静态段、`RUNBOOK.md` §7，无路由/迁移/依赖改动、无真实发布、F 事实不变；v1.55/v2.37 做部署运维收口：`RUNBOOK.md`/`scripts/ops.sh`/扩展的部署一致性静态断言/`tests/test_deploy_docs.py`，无路由/迁移/依赖/Compose 拓扑改动，F 事实不变；v1.53/v2.35 做 Phase 5C 提交后文档基线校正：代码基线 `eb3a814`（5C）、`c83427f`+`76efaca`（5B）、`d6c67a8`（5A），HEAD=origin/main，v1.52/v2.34 降为提交前最终验证快照，无代码/测试/配置改变、F 事实不变；v1.52/v2.34 记录 Phase 5C 唯一最终全量已通过（唯一一次、后续只定向；记录时为提交前快照）；v1.51/v2.33 为最终验证前快照，记录 Phase 5C（`Ran 1088 tests, OK (skipped=80)`，1008 个未跳过通过；首次全量仅因 4 个迁移版本期望遗漏失败，仅修 `tests/test_api_keys_migration.py`+`tests/test_readiness.py` 后定向 `Ran 55 tests, OK (skipped=2)` 与同一切片复验通过）；F12 = 5B + 5C 均已实现、F13 图片库扩展已实施、F11 不变；v1.50/v2.32 为最终全量前收口快照（错误分流/`has_selectable_images`/迁移名与索引校正；v1.50 的 `Ran 172 tests, OK (skipped=22)` 为定向）；v1.49/v2.31 做 Phase 5C 收口一致性修复：删除行不渲染勾选框、三份文档统一 5C 已实施、5C 未实施项仅重算历史/恢复/真实生图；v1.48/v2.30 为历史收口快照，记录 Phase 5C 复审修复：日志 `download` 脱敏、列表只 `state`/`format`/`page` 筛选且默认只 `active`、UI 状态门控、移除未用 `mark_deleted_many`、content 404 例外口径；F 条目事实不变；v1.46/v2.28 记录 Phase 5B 提交后基线校正（`c83427f`+`76efaca`，HEAD=origin/main）与 Phase 5C 精确范围定格（`0007` 仅下载令牌表、管理面 5 条路由、令牌一次性/300 秒/明文只经一次 `303 Location`、软删除立即删文件、批量不恢复；F12 = 5B 已实现 + 5C 已批准未实施、F13 注明图片库扩展已批准未实施、F11 不变）；v1.45/v2.27 记录 Phase 5B **切片唯一最终全量验证事实**：`python -m unittest discover -s tests -t .` = `Ran 1014 tests, OK (skipped=72)`，**942 个未跳过测试通过**（不表述为 1014 全部通过）；`compileall` OK、`verify-phase0.sh` PASS、`git diff --check` clean（仅 CRLF warning）；该全量只属 Phase 5B 跨迁移/bootstrap/shared settings/public media route/whitelist 的唯一最终例外，后续局部修复只跑定向，139/10、252/43 等定向与 750/40 等历史全量不与本次相加；媒体存储/签名读取已实现、真实 adapter 仍无、图片生成/编辑仍固定 503、图片库/下载令牌/批量删除仍属 Phase 5C 已批准未实施，F12 仍 partial placeholder、F11/F13/F1/F8 不变；v1.44/v2.26 为历史实施/收口快照（Phase 5B 最终全量前的局部存储安全收口与**文档事实校正（无代码）**）；v1.43 记录 Phase 5B 实施与定向验证；v1.42 做提交后基线校正与 Phase 5B 精确批准范围定格；v1.41/v2.23 为提交前快照。v1.40 做媒体/设置策略定格：水位可配范围 0.01..0.99 与 1048576..1099511627776（默认 0.10/1073741824）、清理时机 = 启动一次 + 每次新增媒体结果前且无定时任务、管理下载令牌 = 会话授权 + 绑定 `image_id`/`download` + 一次性 + 300 秒 + 不写明文 + 不与签名 URL 互相代偿、5A 不新增 audit action/迁移且非法已保存值 fail-closed、5B 账号删除 SET NULL 且永久/未到期图受保护；F12 为 partial placeholder（Phase 5B 媒体存储/签名读取已实施；图片库/下载令牌仍属 Phase 5C 已批准未实施），F1/F8/F11/F13 事实不变；F1–F16，只写“编号 + 功能名称/无法实现的原因/当前占位状态”三项内容，表格 4 列，原因列带类别前缀）；以其“最后更新/版本”为准。该清单不是实现路线，也不包含 endpoint/header/凭据/绕过细节。修改清单须同步本计划与 memory 并经 Master 确认；新增/收紧条目按同一顺序先改三处文档。

### 变更记录

> 历史说明：v1.0–v1.17 为既往记录；其中对边界清单 A/B/C/D、§2.1、A9 等旧结构的引用，随 `COMPLIANCE_BOUNDARIES.md` v2.0 重构一并废止，不再作为现行基线。

| 版本 | 变更 |
|---|---|
| v1.53 | **Phase 5C 提交后文档基线校正（只改三份文档；无代码/测试/配置改变）**：①Phase 5C 已提交推送 `eb3a814 feat: add secure image library management`，HEAD 与 `origin/main` 一致；代码基线更新为 `eb3a814`，前序 Phase 5B 为 `c83427f`+`76efaca`、Phase 5A 为 `d6c67a8`；v1.52/v2.34 降为**提交前最终验证快照**，其唯一最终全量与其余事实全部沿用。②移除“Phase 5C 待统一提交/工作树未提交”的当前表述，不记录工作树改动计数。③功能/边界/证据不变：`Ran 1088 tests, OK (skipped=80)`（1008 个未跳过通过）、`compileall` OK、`verify-phase0.sh` PASS、`git diff --check` clean（仅 CRLF warning）；F12 = 5B + 5C 均已实现（真实 adapter/生成仍无）、F13 图片库扩展已实现、F11 不变；HTTP TestClient、POSIX/`O_NOFOLLOW`、真实 HTTPS/Docker/Caddy/AES 仍未验证。④无代码/测试/配置改变，无新功能/待办/替代路线；未访问 `accountFile/`，无网络/Docker/git 写操作、未运行测试。 |
| v1.52 | **历史快照（提交前最终验证快照，v1.53 起被取代）——Phase 5C 唯一最终全量已通过（最终复验；已授权；记录时未提交）**：①`python -m compileall -q app tests` OK；`python -m unittest discover -s tests -t .` = **`Ran 1088 tests, OK (skipped=80)`**（**1008 个未跳过测试通过**，failures/errors=0，不得表述为 1088 全数通过）；`bash scripts/verify-phase0.sh` PASS；`git diff --check` clean（仅 CRLF warning）。②首次全量 `Ran 1088 tests, FAILED (failures=4)`，失败**仅为** 4 个迁移版本期望遗漏；仅修 `tests/test_api_keys_migration.py`+`tests/test_readiness.py`，定向 `Ran 55 tests, OK (skipped=2)`，未改应用代码/迁移/脚本，随后完成同一切片复验。③该全量是 Phase 5C 跨 `0007`/bootstrap/logging/admin routes/templates/static whitelist 的唯一最终全量，后续局部只跑定向；v1.51/v2.33 为最终验证前快照。④F12 = 5B + 5C 均已实现（真实 adapter/生成仍无）、F13 图片库扩展已实现、F11 不变；未验证项保持。⑤记录时为提交前口径（Phase 5C 现已随 `eb3a814` 提交推送）；当时停下供 Master 压缩上下文，不追加新待办/功能/替代路线。 |
| v1.51 | **历史快照（最终验证前快照，v1.52 起被取代）——Phase 5C 最终全量复验记录（含首次失败与迁移期望修复；已授权；未提交）**：①首次全量 `Ran 1088 tests, FAILED (failures=4)`，失败**仅为** 4 个迁移版本期望遗漏；仅改 `tests/test_api_keys_migration.py` 与 `tests/test_readiness.py`，定向 `Ran 55 tests, OK (skipped=2)`。②同一切片复验：`compileall` OK；`python -m unittest discover -s tests -t .` = **Ran 1088 tests, OK (skipped=80)**（**1008 个未跳过测试通过**，不得表述为 1088 全数通过）；`verify-phase0.sh` PASS；`git diff --check` clean（仅 CRLF warning）。③该全量是 Phase 5C 跨 `0007`/bootstrap/logging/admin routes/templates/static whitelist 的唯一最终全量，后续局部只跑定向。④F12 = 5B + 5C 均已实现（真实 adapter/生成仍无）、F13 图片库扩展已实现、F11 不变；未验证项保持。⑤（记录时点口径）当时 Phase 5C 尚未提交；现由 v1.52/v1.53 取代，Phase 5C 已随 `eb3a814` 提交推送；当时停下供 Master 压缩上下文；无替代/人工/重评路线。 |
| v1.50 | **历史收口快照（v1.51 起被取代）——Phase 5C 最终全量前局部质量/文档收口（定向验证、未跑全量、未提交）**：图片库列表 `MediaStorageError` 分流（`invalid_input`→400/`not_found`→404/其它含 `db_failed`→500，`ValidationError` 仍固定 400 且不回显）、`has_selectable_images` 门控「批量删除」按钮、迁移名与令牌索引校正；定向 `Ran 172 tests, OK (skipped=22)`、`verify-phase0.sh` PASS、`git diff --check` 无输出（仅 CRLF warning）；F 条目事实不变。 |
| v1.49 | **Phase 5C 收口文档/UI 一致性修复（定向验证、未跑全量、未提交）**：①`admin_images.html` 批量勾选框只对 `active`/`expired` 渲染，`deleted` 行不渲染 checkbox、也无预览/下载/删除按钮；batch 表单（固定 action + csrf + `form` 归属）保持合法，active/expired 仍可勾选并在双步逻辑下处理。②`tests/test_admin_routes.py` 更新状态门控静态断言并新增 Jinja2 渲染用例（deleted 行无 checkbox/按钮/链接），未改路由/令牌/服务行为。③三份文档纠正当前事实：Phase 5C 图片库/一次性下载令牌/单删与批量软删除已实施，5C 未实施项仅重算历史、恢复与真实生图/真实 adapter；F12 = 5B + 5C 已实现、F13 图片库扩展已实施；v1.48/v2.30 标为历史收口快照。④定向验证：`compileall` OK；五模块 `Ran 168 tests, OK (skipped=21)`；`verify-phase0.sh` PASS；`git diff --check` 无输出（仅 CRLF warning）。⑤未提交、无网络/Docker/git 写操作、未访问 `accountFile/`。 |
| v1.48 | **历史收口快照（v1.49 起被取代）——Phase 5C 复审安全/事实/UX 修复（定向验证、未跑全量、未提交）**：①日志 `_QUERY_KEYS` 纳入一次性下载令牌查询键 `download`，`?download=<raw>` 经 `redact_text`/`RedactingFormatter` 不再含 raw，普通键不误伤（`state` 仍按既有敏感键掩码）；②文档事实校正：列表只实现 `state`+`format`+`page` 筛选、默认只 `active`，删除“时间筛选”“默认 active+expired”表述；③UI 按状态门控（`active`=预览+下载+删除，`expired`=仅删除，`deleted`=无操作）；④移除未用非事务 `repository.mark_deleted_many`（批量仍由 service 单事务逐条 `mark_deleted`）；⑤content 404 表述校正为“统一 404，但已认证且 `must_change` 预览分支 `303 /admin/password`”；⑥定向 `Ran 166 tests, OK (skipped=21)`、`verify-phase0.sh` PASS、`git diff --check` 无输出（仅 CRLF warning），F 条目不变。 |
| v1.47 | **Phase 5C 管理面图片库、一次性下载令牌、单删/批量软删除已实施（定向验证、未跑全量、未提交）**：①`0007_image_download_tokens.sql` 只新增下载令牌表（32hex PK、`image_id` FK `images(id)` `ON DELETE CASCADE`、`token_hash` 64hex 唯一、`purpose='download'`、UTC 时间顺序 CHECK、expires/consumed/image 索引；不改旧迁移/audit action）。②`app/media/downloads.py`（明文 token URL-safe ≥32 字节、DB 只存 `sealed_digest(raw,'admin.image_download')` 64hex、300 秒、仅活跃未过期未删除图片可签发、单条原子条件 UPDATE 消费一次、固定次数碰撞重试、SQLite 错误固定 code）、`app/media/admin.py`（掩码 ID/派生状态/25 页/批量 1..100 严格唯一）、repository/service 的只读列表/安全摘要/批量预校验 + 批量软删除（预校验后文件操作、单事务标记、失败回滚标记并如实说明无全局原子性）。③管理面 14→19 条（`GET /admin/images`、`GET .../content` 会话预览或一次性 token 分支、`POST .../download`、`POST .../delete`、`POST /admin/images/batch-delete`）；content 空 query=会话预览、恰好一个 download query=token 分支、互不代偿，统一 404 + `no-store`/`nosniff`/`no-referrer`；明文 token 只在一次 `303 Location`；双步 confirm；批量任一非法不写 `deleted_at`；无恢复。④bootstrap 迁移后清理过期/已消费令牌，失败固定 `BootstrapError`。⑤新增 3 个模板（只展示掩码/格式/字节/时间/状态、无 `|safe`/内联 JS），`verify-phase0.sh` 扩项 admin 19 + 0007 约束 + 令牌摘要/清理 + 模板安全字段。⑥定向：`compileall` OK；`python -m unittest tests.test_media_migration tests.test_media_models tests.test_media_service tests.test_media_routes tests.test_media_package tests.test_admin_routes tests.test_admin_package tests.test_bootstrap tests.test_migrate tests.test_app` = **Ran 251 tests, OK (skipped=35)**；`verify-phase0.sh` PASS；未跑全量（收口时由主会话授权唯一一次）。⑦真实 adapter/上游/凭据读取/解密仍无，不生成图片；无替代/人工/重评路线；未提交、无 git/网络/Docker/依赖安装。 |
| v1.46 | **Phase 5B 提交后基线校正 + Phase 5C 精确范围定格（只改三份文档，无代码/测试/脚本/迁移/部署改动）**：①Phase 5B 已提交推送 `c83427f feat: add secure media storage and delivery`，随后 `76efaca test: update media router package assertions` 同步媒体路由包断言；HEAD 与 `origin/main` 一致，代码基线由 `d6c67a8` 更新为 `c83427f`+`76efaca`，v1.45/v2.27 降为**历史最终验证快照**（其 `Ran 1014 tests, OK (skipped=72)` 等事实沿用不变），v1.45 中“工作树待提交”不再成立。②**Phase 5C 精确范围（已批准、未实施）**：`0007_image_download_tokens.sql` 只新增下载令牌表（`id` 32hex、`image_id` FK → `images.id` `ON DELETE CASCADE`、`token_hash` 64hex 唯一、`expires_at`、`consumed_at`、`purpose='download'`，索引 expires/consumed/image），不改 `audit_log.action`；管理面 5 条路由（`GET /admin/images` 安全分页 + format/status/时间筛选、`GET /admin/images/{id}/content` 会话预览/ token 分支、`POST .../download` 生成 raw 一次性令牌后 `303`、`POST .../delete` 与 `POST /admin/images/batch-delete` 双步 confirm 软删除）；列表只展示掩码 id/format/bytes/created/expires/status，默认只 active+expired、deleted 仅显式筛选、分页 25；令牌 300 秒/一次性/绑定 image+download、明文只经一次 `303 Location`、不写 DB/HTML/日志，invalid/expired/used/deleted/missing 统一 404；软删除立即删文件 + `deleted_at`，永久/未到期图仍受保护，批量最多 100 项且任一非法不删、不恢复；不新建 public media 路径、三种凭据互不代偿。③F12 更新为“5B 已实现 + 5C 已批准未实施”；F13 注明图片库扩展已批准未实施；F11 不变。④测试规则：开发默认定向，Phase 5C 跨迁移 + bootstrap 清理令牌 + 公开/管理路由，收口时由主会话授权唯一一次最终全量。⑤无替代/人工/重评路线；本次未运行测试、无网络/Docker/git 操作、未访问 `accountFile/`；边界升 v2.28、memory 同步。 |
| v1.45 | **历史快照（当前基线 v1.46）——Phase 5B 切片唯一最终全量验证事实同步（只改三份文档，无代码/测试/脚本/迁移/部署改动）**：①本切片（Phase 5B 跨迁移/bootstrap/shared settings/public media route/whitelist）唯一一次最终全量（已授权）实际结果：`python -m compileall -q app tests` OK；`python -m unittest discover -s tests -t .` = **Ran 1014 tests, OK (skipped=72)**（**942 个未跳过测试通过**，不得写成 1014 全部通过）；`bash scripts/verify-phase0.sh` PASS；`git diff --check` clean（仅 CRLF warning）。②该全量只属 Phase 5B 切片的唯一最终例外，后续局部修复只跑定向；v1.44 六模块 139/10（最新定向）、v1.43 十二模块 252/43、Phase 5A 85/20、Phase 4E 105/19、Phase 4D 134/24 与 114/22、Phase 4C 750/40 均为历史定向/历史全量，不与 1014/72 相加。③功能边界不变：媒体存储/签名读取已实现；真实 adapter 仍无，图片生成/编辑仍固定 `503 upstream_not_configured`；图片库/下载令牌/批量删除仍属 Phase 5C 已批准未实施；F12 仍 partial placeholder，F11/F13/F1/F8 不变。④代码基线仍为已提交推送的 `d6c67a8 feat: add persistent runtime settings`，Phase 5B 改动仍在工作树、**待统一提交**；本记录不做 git 操作。⑤未验证项保持：媒体 HTTP TestClient、POSIX/`O_NOFOLLOW`、真实 HTTPS/Docker/Caddy/AES/adapter、真实 multipart 客户端上传；skip 不记作通过。⑥无替代/人工/重评路线；未运行测试、无网络/Docker/git 操作、未访问 `accountFile/`；边界升 v2.27、memory 同步。 |
| v1.44 | **历史快照（实施/收口；当时基线 v1.45/v2.27，当前 v1.46/v2.28）——Phase 5B 最终全量前的局部存储安全收口（只改 `app/media/storage.py`、`app/media/service.py` 文档/局部校验、两份 media 测试与三份文档；不改 routes/main/migration/bootstrap/scripts/pyproject）**：①`cleanup_artifacts` 在扫描 `images/` 前先 `lstat` 验证媒体根为真实目录且非符号链接，根缺失视为无遗留（返回 0），根不安全（符号链接/非目录/`lstat` 失败）固定 `cleanup_failed` 且不调用 `scandir`；对 `images/` 的严格形态校验、保护集语义（含永久/未到期/已软删除记录）与“非普通文件一律不碰”不变。②`app/media/storage.py` 与 `service.py` 文档改述为准确口径：交付前做 `lstat`/`O_NOFOLLOW`/inode 一致性检查，**框架随后按路径重开（`FileResponse`）的窗口仍不能由当前实现消除**，不再声称可完全避免该 TOCTOU；公开路由与实现方式未变。③bootstrap 遇损坏的已过期路径维持 fail-closed（固定 `BootstrapError`，不恢复/不跳过/不删除非普通目标），文档按此准确标注。④定向验证（**未跑全量**，全量由主会话后续唯一授权）：`python -m compileall -q app/media tests/test_media_storage.py tests/test_media_service.py tests/test_media_routes.py tests/test_media_package.py tests/test_media_migration.py tests/test_bootstrap.py` OK；`python -m unittest tests.test_media_storage tests.test_media_service tests.test_media_routes tests.test_media_package tests.test_media_migration tests.test_bootstrap` = **Ran 139 tests, OK (skipped=10)**；`bash scripts/verify-phase0.sh` = `PHASE0-STATIC-CHECKS: PASS`；`git diff --check` 无输出（仅 CRLF warning）。⑤新增 fake-lstat/根符号链接测试：根符号链接与非目录固定 `cleanup_failed` 且 `scandir` 不被调用、根 `lstat` 失败固定错误、根缺失返回 0；service 侧根不可访问固定 `cleanup_failed`。⑥F12 仍为 partial placeholder，F11/F13/F1/F8 不变；无真实 adapter/网络/Docker/git 操作/`accountFile/` 访问；未提交/未推送。⑦**v1.44 文档事实校正（无代码）**：计划顶部状态改为当前 v1.44、v1.43 降为历史快照；当前状态文案统一为 `/v1` 三端点与唯一公开签名媒体读取路由均已注册、媒体存储/读取已实现、图片生成/编辑仍固定 503（无真实 adapter）、`app/main.py` include admin + api + media 三个 router 且 `/static` 唯一挂载、账号导入/OAuth/health/chat/SSE 仍无路由；F12 仍 partial placeholder、F11/F13/F1/F8 不变；只改三份文档，无代码/测试改动、未运行测试、无网络/Docker/git 操作、未访问 `accountFile/`。 |
| v1.43 | **Phase 5B 媒体结果存储/签名读取已实施（定向验证；未跑全量）**：①新增 forward-only `0006_images.sql` 的 `images` 表（`id` 32hex、`account_id` 可空 FK `ON DELETE SET NULL`、`format` 仅三种、`bytes` 正整数、`sha256` 严格 64hex、严格相对 `path`、`created_at`/`expires_at`/`deleted_at` 与时间 CHECK）+ 过期/账号/删除索引；不改 `0001`–`0005`、不扩 `audit_log.action`、不含 `size`。②新增 `app/media`（models/repository/storage/service/routes）：魔数匹配 + `RESULT_MAX_BYTES` 上限、随机 32hex 路径、`0600` 原子写 + `fsync` + 失败清理、软删除先删文件、`purge_expired` 只删 active 且已过期（永久/未到期图受保护）、`build_signed_url` 用 `Settings.base_url` + runtime TTL ≤3600、写入前清理 + `shutil.disk_usage` 水位（`disk_low` 固定错误，不删任何图）、数据库插入失败删文件；`store_result` 只供未来 adapter。③唯一新增公开路由 `GET /media/images/{image_id}`：query 恰好 `exp+sig`、先验签后查库、统一 404 + `no-store`/`nosniff`、不校 API Key、不从 `Host` 推导、不记 URL/sig；无列表/上传/删除路由。④bootstrap 迁移后 fail-closed 解析 runtime settings 并清理一次过期媒体（无定时任务），失败固定 `BootstrapError`；`main.py` 只新增 media router；`verify-phase0.sh` 精确扩项（media 1 + 媒体包静态约束）。⑤定向验证：compileall OK；12 模块 `Ran 252 tests, OK (skipped=43)`；`verify-phase0.sh` PASS；`git diff --check` 无输出（仅 CRLF warning）。⑥F12 改为 partial placeholder（媒体存储/签名读取已实现；图片库/下载令牌/批量删除仍 Phase 5C 已批准未实施），F11/F13/F1/F8 不变；无真实 adapter/网络/凭据读取/假图运行时输出；未提交/未推送。 |
| v1.42 | **提交后基线校正 + Phase 5B 媒体层文档定格（只改三份文档；Phase 5B 未实施，F12 仍为“已批准未实施”）**：①Phase 5A 已提交并推送 `d6c67a8 feat: add persistent runtime settings`，HEAD 与 `origin/main` 一致；代码基线 `54929ab` → `d6c67a8`，v1.41/v2.23 标为**提交前快照**。②Phase 5B 精确批准（未实施）：`0006_images.sql` 只建 `images`（`id` 32hex、`account_id` 可空 FK `ON DELETE SET NULL`、`format` png/jpeg/webp、`bytes`、`sha256`、相对 `path`、`created_at`、`expires_at` 可空、`deleted_at` 可空）+ 有效图片索引（过期/账号/删除），不改旧迁移/audit action；新增 `app/media` 安全存储服务（魔数匹配 PNG/JPEG/WebP + bytes、`RESULT_MAX_BYTES` 限制、随机 opaque 路径、`0600`、原子写 + `fsync`、失败清理、软删除 + 立即删文件、新图 `expires_at = created_at + runtime retention_days` 默认 30 天，永久/未到期图受保护）；写入前清理到期图 + runtime settings 磁盘准入（默认 free <10% 或 <1 GiB 拒绝）；bootstrap 迁移后一次清理、无定时后台；唯一新增公开路由 `GET /media/images/{image_id}`（只接受有效签名、先验签后查活跃未过期记录/安全路径，统一 404，不校 API Key、不从 `Host` 推导 URL，仅固定三种 MIME + `nosniff`/`no-store`）；`media_url_ttl`（上限 3600）供未来发 URL 方法，可提供服务方法生成签名 URL 但不得让生成端点假造输出。③真实 adapter 未配置，无实际运行时结果；测试直接调用 media service 构造 bytes。④图片库/下载令牌（300 秒/一次性/绑定 image+download）/批量删除属 **Phase 5C 已批准未实施**。⑤F12 保留“已批准未实施 Phase 5B”，F11/F13 不变，无替代/人工/重评路线；5B 跨迁移 + bootstrap + 公开媒体路由 + 共享 settings，收口时由主会话授权唯一一次最终全量，之前只跑定向。⑥本次只改三份文档，未运行测试、无网络/Docker/git 操作、未访问 `accountFile/`；边界升 v2.24、memory 同步。 |
| v1.41 | **历史快照（提交前快照；当前基线 v1.42/v2.24）——Phase 5A 设置持久化 + 设置页运行参数已实施（定向验证；Phase 5B 仍未实施）**：新增 `app/runtime_settings`（models/repository/service）复用既有 `settings` 表，固定 8 键、无迁移、无新增 audit action；缺失行默认、已知键非法 JSON/类型/越界/非有限 fail-closed（固定 `RuntimeSettingsError`，不回落/不改写/不回显值）；UI 只接受 ASCII 十进制文本，写入规范化 JSON 数字；`update` 全字段校验后单事务/SAVEPOINT 原子写 8 键，失败回滚无部分写入；管理面新增唯一 `POST /admin/settings/runtime`（白名单 13→14，API 仍 3、`/static` 不变），非法输入固定 400 设置页且不回显，成功 303 回 `/admin/settings` 并滑动 cookie；包声明入 `pyproject.toml`（无依赖）。定向验证（未跑全量）：`python -m compileall -q app/runtime_settings app/admin tests/test_runtime_settings.py tests/test_admin_routes.py tests/test_admin_package.py tests/test_app.py` OK；`python -m unittest tests.test_runtime_settings tests.test_admin_routes tests.test_admin_package tests.test_app` = **Ran 85 tests, OK (skipped=20)**（缺 `fastapi`/`httpx` 的 14 个流程 + 6 个骨架用例 skip，不记作通过）；`bash scripts/verify-phase0.sh` = `PHASE0-STATIC-CHECKS: PASS`；`git diff --check` 无输出（仅 CRLF warning）。F12 仍“已批准未实施”，F1–F16 其余事实不变；边界升 v2.23、memory 同步。 |
| v1.40 | **媒体/设置策略定格（只改三份文档；Phase 5A/5B 仍为已批准未实施）**：①**水位可配范围**：`media_min_free_ratio` 0.01..0.99、`media_min_free_bytes` 1048576..1099511627776，内置默认 0.10/1073741824；其余白名单不变。②**5A 写入边界**：不新增迁移、不新增 audit action；缺失 key 走内置默认；SQLite 已存在的非法已保存值 fail-closed（固定设置错误，不静默回落/自动改写）。③**5B 清理时机**：仅启动一次 + 每次新增媒体结果写入前，**无定时后台任务**（清理频率不再是待定格项）。④**管理图片下载令牌**：会话授权下签发、绑定 `image_id` + `download` 用途、一次性、有效 300 秒；不写 token 明文；不得与外部签名媒体 URL 互相代偿；随 `/admin/images` 另定实现。⑤**5B 保留规则**：账号删除保留图片（FK `ON DELETE SET NULL`）、新图默认 `expires_at = created_at + 30 天`；永久图/未到期图不得被水位或清理自动删除。⑥F12 仍为“已批准未实施”，F13/F11/F1/F8 不变；无替代/人工/重评路线。⑦测试规则：5A 只跑定向；5B 跨迁移+启动+公开媒体路由+共享设置边界，由主会话授权唯一一次最终全量。⑧本次只改三份文档，未实现代码、未运行测试（证据仍为 Phase 4E 定向 `Ran 105 tests, OK (skipped=19)`）、未跑全量、无网络/Docker/git 操作、未访问或列出 `accountFile/`；边界升 v2.22、memory 同步。 |
| v1.39 | **历史快照（当前基线为 v1.40/v2.22）——提交后基线校正 + Phase 5A/5B 定格（只改三份文档；两个切片均未实施）**：①**基线**：Phase 4E 已提交并推送 `54929ab feat: add safe account management page`，HEAD 与 `origin/main` 一致；v1.38/v2.20 的“未提交”标为**提交前快照**；F13 账号页（4 条管理路由 / 白名单 13）与 F11 的 Phase 4D 三条端点均已提交，F12 媒体对外服务仍空。②**Phase 5A（已批准未实施）**：复用既有 `settings` 表、**不新增迁移**；固定白名单与默认（范围）：并发 `1`（1..4）、容量 `10`（1..10000）、最大等待 `300` 秒（1..86400）、`Retry-After` `5` 秒（1..3600）、保留 `30` 天（1..3650）、URL TTL `600` 秒（60..3600）、磁盘最小可用比例 `0.10`、最小可用字节 `1073741824`；SQLite 覆盖内置默认，`GET/POST /admin/settings` 展示/更新全部值（认证/CSRF/`must_change`）；**固定白名单，无任意 key/JSON/模型目录**；未接真实队列/媒体不声称执行。③**Phase 5B（已批准未实施）**：`0006` `images` 表，`account_id` 可空 FK `ON DELETE SET NULL`（账号删除保留图片）；新图 `expires_at = created_at + 30 天`；磁盘阈值（<10% 或 <1 GiB）与 URL TTL（600/3600 秒）生效；安全文件服务、启动过期清理、对外签名读取路由；**图片库管理另定**，不得谎称已实现。④F12 更新为“媒体服务/图片库已批准未实施”但签名纯函数事实保持不变；F1/F8/F11/F13 不变；无替代/人工/重评路线。⑤测试规则：5A 只跑定向；5B 跨迁移/启动/公开路由/共享配置，由主会话授权唯一一次最终全量。⑥本次只改三份文档，未运行测试（证据仍为 v1.37 Phase 4E 定向 `Ran 105 tests, OK (skipped=19)`）、未跑全量、无网络/Docker/git 操作、未访问 `accountFile/`。边界升 v2.21、memory 同步。 |
| v1.38 | **历史快照（提交前；当前基线为 v1.40/v2.22）——Phase 4E 提交前准确性小修（F 条目事实不变；F13 仍为部分实现）**：①`app/admin/routes.py` 顶层文档字符串不再笼统声称“不渲染任何 token/secret”，改为准确表述：不渲染账号凭据类 token/secret 与明文密码；CSRF 令牌只作为受控表单隐藏字段渲染、不写日志、不落库（服务端派生、非 DB 列）；会话 token 只经 `__Host-` cookie 传递、不作为页面内容渲染；API Key 明文仍只在创建成功的一次性响应中展示（Phase 4A 既有语义、`no-store`）。②所有当前 Phase 4E 文档的“零写入/零审计”改为精确口径：`GET /admin/accounts` 与删除第一步只读，指 `accounts`（账号元数据）/`account_secrets`/`audit_log` 零写入、零审计；认证成功会按 Phase 4C 规则滑动 `admin_sessions`，属正常会话维护，不计为账号写、不产生审计事件。③安全语义与范围不变：仍无导入/凭据编辑/读取/刷新/额度网络，仍无新路由/迁移/模板/脚本/pyproject 改动；本次未运行测试、未跑全量、无网络/Docker/git 操作、未访问 `accountFile/`。④测试证据不变：Phase 4E 定向 `Ran 105 tests, OK (skipped=19)`、`compileall` OK、`verify-phase0.sh` = `PHASE0-STATIC-CHECKS: PASS`、`git diff --check` 无输出（仅 CRLF warning）。边界升 v2.20、memory 同步；v1.37/v2.19 为提交前复审快照。 |
| v1.37 | **历史快照（提交前复审快照；当前事实以 v1.40/v2.22 为准）——Phase 4E 复审局部一致性修复 + 文档安全措辞校正（F 条目事实不变；F13 仍为部分实现）**：①`app/admin/routes.py` 的 `_parse_page` 不再 `strip`：缺省空字符串仍为 1，纯空白/带空白/符号/非 ASCII 数字/超长页码固定 `ValidationError` → 400，不再静默首页；②`POST /admin/accounts/{account_id}/delete` 第一步（无 `confirm`）对畸形本地 ID 固定 400（与第二步及 enable/disable 一致），合法但不存在仍 404，第一步仍绝不删除、零写入/零审计；③文档措辞：只读列表 SQL 允许读取 `quota_snapshot IS NULL` 派生布尔 `has_quota_snapshot`，**不返回/不渲染** quota JSON，不再声称“绝不触及 quota 列”；完整本地 ID 仅用于已批准的表单 action 路径，页面可见文本仍只有掩码 ID，不把它误称为完全不在 HTML；④`tests/test_admin_routes.py` 净增 7 个用例（`_parse_page` 真实源码矩阵 3 个、删除第一步/路由与模板action 后缀静态断言 2 个、畸形 ID 一致性 400 与未注册 `/admin/accounts/{validid}/unexpected` 404 各 1 个 HTTP 用例，后两者在本机缺依赖时 skip）与 6 个新增 400 查询；⑤定向验证（未跑全量）：`compileall` OK；`python -m unittest tests.test_accounts_service tests.test_admin_routes tests.test_admin_package tests.test_app` = **Ran 105 tests, OK (skipped=19)**；`bash scripts/verify-phase0.sh` = `PHASE0-STATIC-CHECKS: PASS`；`git diff --check` 无输出（仅 CRLF warning）；⑥无模板/脚本/pyproject/迁移改动，无网络/Docker/git 操作，未访问 `accountFile/`。边界升 v2.19、memory 同步。 |
| v1.36 | **Phase 4E 管理账号页（仅已有账号）实施 + 定向验证（F 条目：F13 扩展、其余不变）**：①`app/admin/routes.py` 精确新增 4 条（`GET /admin/accounts`、`POST .../enable`、`.../disable`、`.../delete`），管理面装饰器共 **13** 条，对外 API 仍 3 条、`/static` 不变；`scripts/verify-phase0.sh` 白名单与计数同步 13，并新增账号页模板/路由静态断言。②`app/accounts`（models/repository/service）新增只读安全列表：`AdminAccountListItem`/`AdminAccountPage`/`mask_local_id`/`ACCOUNT_LIST_PAGE_SIZE=25`、`count_accounts`/`list_accounts`/`get_account_summary`/`list_accounts`；`ORDER BY created_at DESC, id DESC`、`LIMIT` 固定 25、`page` 非正整数或超最大页固定 `ValidationError`；**零解密、零凭据密文表访问、零写入/零审计（v1.38 精确化为上述三表，会话滑动除外）**。③启用/禁用复用 `AccountService.enable`/`disable`（`actor=admin`、`ip=None`），同态 no-op；`AccountNotFound` 固定 404、非法迁移/非法 ID 固定 400、成功 303 回固定常量 `/admin/accounts`。④删除在同一 POST 路径双步确认：首个无 `confirm` 只渲染 `admin_account_delete.html`（绝不删除），第二个带固定 `confirm=delete` + CSRF 才删除（硬删 + FK 级联密文 + 审计）；无隐藏单击删除/批量/恢复。⑤四条路由沿用 Phase 4C 认证、CSRF 固定 403、`must_change` 限制、成功响应滑动 cookie 与 `no-store`/`no-referrer`/`DENY`。⑥模板中文、无 `|safe`/内联 JS，页面可见文本只显示掩码本地 ID（表单 action 可用本地 ID），设置页加入账号入口、`base.html` 只加空 `nav` 块（login 不受影响）。⑦定向验证：`compileall`（accounts/admin/templates + 四份测试）OK；`python -m unittest tests.test_accounts_service tests.test_admin_routes tests.test_admin_package tests.test_app` = **Ran 98 tests, OK (skipped=17)**（缺 `fastapi`/`httpx` 的 11 个管理面流程 + 6 个骨架用例 skip，不记作通过）；`bash scripts/verify-phase0.sh` = `PHASE0-STATIC-CHECKS: PASS`；`git diff --check` 无输出（仅 CRLF warning）；**未运行全量**。⑧F13 回填为“部分实现 placeholder：单管理员认证/会话/CSRF + API Key 管理 + 已有账号列表/筛选/启用/禁用/删除”；F11/F12/F1/F8 不变；无导入/凭据编辑/读取/刷新/额度网络，无迁移，未访问 `accountFile/`，无网络/Docker/git 操作。边界升 v2.18、memory 同步。 |
| v1.35 | **历史快照（Phase 4E 实施后；当前事实以 v1.40/v2.22 为准）——Phase 4D 提交后基线校正 + Phase 4E 精确范围定格（当时只改三份文档，无代码/测试变化）**：①Phase 4D 已提交并推送 `14ea269 feat: add authenticated image API shell`，HEAD 与 `origin/main` 一致；`c2ac253` 仅为 Phase 4C 的提交、是 4D 之前的基线；v1.32/v1.33/v1.34 的“4D 未提交 / 代码基线仍为 `c2ac253`”全部标为**提交前历史快照**。②Phase 4E 精确范围（已批准未实施）：新增管理路由**共 4 条**（1 条 GET `GET /admin/accounts` + 3 条 POST `.../enable`、`.../disable`、`.../delete`），管理面白名单 **9→13**，对外 API 仍 3 条、`/static` 不变；未实施前不得注册。③列表仅渲染本地 id 掩码、`source`/`status`/`plan_type`/额度重置时间/上次刷新/创建时间；禁止渲染 `account_id` 明文、`jwt_sub`、`email_hash`、quota JSON、任何 secret/token。④启用/禁用复用 `AccountService`（`actor=admin`、`ip=None`）；未授权/CSRF/must_change/cookie 滑动与既有后台一致。⑤删除固定在同一 POST 路径双步确认（首个无 `confirm` 只渲染表单不删除；第二个带固定 `confirm` + CSRF 才删），复用 `AccountService` 删除审计与 FK 密文级联；不做批量/恢复，不新增迁移。⑥无导入/凭据编辑/读取/刷新/额度网络；F13 扩展仍“已批准未实施”，F1/F8/F11/F12 不变。⑦定向测试（实施时）：accounts service/repository + admin routes/package + app + verify script，不跑全量；本切片不迁移。⑧计划升 v1.35、边界升 v2.17、memory 同步；**未运行测试，未执行 git add/commit/push 等写操作，无网络/Docker 操作，未访问或列出 `accountFile/`。** |
| v1.34 | **历史快照（提交前文档事实校正；当前事实以 v1.40/v2.22 为准）——Phase 4D 文档事实矛盾修正（只改文档，无代码/测试变化）**：①现行互链统一为计划 v1.34 / 边界 v2.16，v1.32/v2.14 与 v1.33/v2.15 标为历史快照；②transport shell 实际契约：`EMPTY_CATALOG` 无默认模型，生成与编辑 shell 期均要求 `model` 为**非空合法文本**（去空白后 1..128 字符、拒控制字符），缺失/空值/非法固定 `400 invalid_model`；shell 不校验别名命中、不虚构默认模型，模型目录状态变化后才另定；§5.3/§5.4 表已由“否”改为“是”；③multipart：受限内存**结构解析已实施**（boundary/总 body/重复 `image`/`mask`），MIME 类型白名单、真实图片解码与通用 OpenAI 完全兼容语义仍未定格/不承诺，删除“HTTP multipart 真实解码未实现”类过时文本；④`no-store`/`nosniff` 明确只覆盖 API router **主动生成的成功与固定错误响应**，不声称框架默认 404/405 带头；⑤当前测试证据仍为六模块 **Ran 134 tests, OK (skipped=24)**，114/22 标为历史修复前快照，750/40 仅为 Phase 4C 历史全量；未运行全量；⑥F11/F12/F13 事实不变，无替代/人工/重评路线。边界升 **v2.16**、memory 同步。**无代码/tests/scripts/pyproject/migrations 改动，无网络/Docker/git 操作，未访问或列出 `accountFile/`。** |
| v1.33 | **历史快照（当前事实以 v1.40/v2.22 为准）——Phase 4D 收尾修复（定向复验）**：①`app/api/routes.py` 的 `_read_body` 修正 `Content-Length` 解析——原先 `str.isdigit()` 放行 `²`（`\xb2`）/全角/阿拉伯数字，随后 `int()` 抛裸 `ValueError`；现只接受 ASCII 十进制数字，其余（非 ASCII 数字、符号、空白、空串、混合、超长）固定 `413 payload_too_large`，不泄露输入；前导零仍接受、先剥零按位数比较避免 `int` 位数上限。②`_parse_generation_payload` 的宽 `except Exception` 收窄为 `(UnicodeDecodeError, ValueError, RecursionError)`，`MemoryError`/`AttributeError` 不再被吞，`KeyboardInterrupt` 继续透传。③测试只补这两个局部点，净增 4 个用例；定向实测由 114/22（历史修复前快照）变为 `Ran 134 tests, OK (skipped=24)`（命令：`python -m unittest tests.test_api_routes tests.test_api_errors tests.test_api_auth tests.test_api_package tests.test_app tests.test_admin_routes`），`compileall`/`verify-phase0.sh` PASS/`git diff --check` 无输出；**未运行全量**。④`COMPLIANCE_BOUNDARIES.md` 升 **v2.15**（F 事实不变），memory 同步。**无迁移/配置/pyproject/Docker/compose/deploy 改动，无网络/Docker/git 操作，未访问或列出 `accountFile/`。** |
| v1.32 | **历史快照（当前事实以 v1.40/v2.22 为准）——Phase 4D transport shell 已实施（定向验证）**：新增 `app/api/routes.py`（仅 3 条：`GET /v1/models`、`POST /v1/images/generations`、`POST /v1/images/edits`）与 `app/api/multipart.py`（受限内存解析，不落盘）；新增固定 413 `payload_too_large`。三条路由均 API Key 鉴权（每请求 `connect`/`FieldCipher.from_secrets_dir`/`ApiKeyService`，`finally` 关闭），认证失败固定 401；models 返回 `EMPTY_CATALOG` 空列表；生成 JSON/multipart 编辑均按 `Settings.max_body_bytes` 限流且契约错误固定 400；合法请求固定 503，不建 job/不读账号/不调 adapter/无 data；API router 主动生成的成功与固定错误响应带 `no-store` + `nosniff`（框架默认 404/405 不含）。`app/main.py` 只 include admin+api 两个 router 且只 mount `/static`；`verify-phase0.sh` 精确 admin 9 + API 3 白名单并继续禁 media/health/chat/responses/anthropic/OAuth/SSE/WebSocket。队列默认 1/10/300 秒/5 秒仍仅为配置边界。定向证据：compileall OK、六模块 `Ran 114 tests, OK (skipped=22)`（缺 fastapi/httpx 的 TestClient 流程如实 skip）、verify PASS、`git diff --check` 无输出；**未运行全量**。`COMPLIANCE_BOUNDARIES.md` 升 **v2.14**（F11 partial、F12 仍空、F1/F8 不变），memory 同步。**无迁移/配置/pyproject/Docker/compose/admin 代码改动，无网络/Docker/git add/commit/push/依赖安装，未访问或列出 `accountFile/`。** |
| v1.31 | **批准并定格下一批两个纵切片（记录时均未实施；只改三份文档）**：①Master 明确“继续完成所有不跨越当前边界的普通功能”，默认：未配置真实 adapter 时固定 `503 upstream_not_configured`；队列默认 1/10/300 秒/`Retry-After` 5 秒；结果默认留存 30 天；账号页只管理已有账号；不实现设置注册表/运行时蓝图单独切片。②新增 §13 Phase 4D（图片 API transport shell）：只新增 `/v1/models`、`/v1/images/generations`、`/v1/images/edits`，复用 API Key 鉴权与固定错误体；`models` 可空但仍鉴权；生成/编辑安全校验后固定 503；不得有 media/health/chat/SSE、真实 adapter、凭据读取或假图；允许 `app/main.py`/`app/api`/`verify-phase0.sh` 白名单精确扩项。③新增 §13 Phase 4E（管理账号页）：只允许 `GET /admin/accounts`、`POST .../enable`、`POST .../disable`、`POST .../delete`（二次确认）；安全展示、不导入/不编辑/读取凭据/不刷新；复用 `AccountService` 与审计；首版不加迁移。④§5/§6.2/§8.2/§8.3/§11/§12/§14.1 同步上述定格；新增第 21–23 条不变式（含定向测试规则）。⑤`COMPLIANCE_BOUNDARIES.md` 升 **v2.13**：F11 改为“已批准、未实施的 partial placeholder：transport shell 将固定 503”，F13 注明账号页扩展已批准未实施；F1/F8/F12/F14 等不变；memory 同步。**未运行测试，无代码/路由/迁移/部署改动，无网络/Docker/git 操作，未访问或列出 `accountFile/`。** |
| v1.30 | **提交后基线校正（只改三份文档）**：Phase 4C 后台纵切片已提交并推送（`c2ac253 feat: add secure admin API key management`，HEAD 与 `origin/main` 一致），当时以计划 v1.30 / 边界 v2.12 / memory 为基线，v1.29/v2.11 明确为**提交前准确性快照**。**无代码/测试/配置变化**；功能、边界与测试事实（`Ran 750 tests, OK (skipped=40)`、F13 部分实现等）全部不变。未运行测试，无网络/Docker 操作，未执行 git add/commit/push，未访问或列出 `accountFile/`。 |
| v1.29 | **历史提交前准确性快照（当前事实以 v1.40/v2.22 为准；只改文档与 `app/admin/__init__.py` 文档字符串，无行为改变）**：①修正 `app/admin` 包说明：核心服务无 HTTP，`routes.py` 是唯一精确白名单管理路由模块（9 条 GET/POST，不注册 `/static`），无网络/上游/账号凭据读取仍成立；②删除无精确命令来源的 admin 聚合数字，保留最终全量 `Ran 750 tests, OK (skipped=40)`（命令 `python -m unittest discover -s tests -t .`）与定向 `python -m unittest tests.test_admin_routes tests.test_admin_package tests.test_admin_service tests.test_app` = `Ran 57 tests, OK (skipped=10)`；③记录本机 Windows 严格生产权限下已有 initial password 文件的真实重启路径无法验证且会 fail-closed；生产目标 Debian/POSIX，测试仅 `allow_non_posix`/mock 覆盖，不提供恢复/替代路径；④F1–F16 编号/原因/占位事实不变，不新增替代方案/人工路径/重评路线；⑤计划升 v1.29、边界升 v2.11、memory 同步，v1.28/v2.10 明确为**历史最终验证快照**。**未运行测试、无网络/Docker/git 操作，未访问或列出 `accountFile/`。** |
| v1.28 | **历史最终验证快照（只改三份文档，提交前文档记录）**：①本切片唯一一次最终全量（管理者授权）实际结果：`python -m compileall -q app tests` OK、`python -m unittest discover -s tests -t .` = **Ran 750 tests, OK (skipped=40)**（**710 个未跳过测试通过**，不表述为 750 全部通过）、`bash scripts/verify-phase0.sh` PASS、`git diff --check` 无输出（仅 CRLF warning）；②该全量是本切片跨迁移/bootstrap/共享安全/main 路由/static 脚本的唯一一次最终例外，后续局部修复只跑定向；`Ran 743 tests, OK (skipped=39)` 降为局部收口前历史基线，定向证据仍为 `python -m unittest tests.test_admin_routes tests.test_admin_package tests.test_admin_service tests.test_app` = `Ran 57 tests, OK (skipped=10)`；③功能与边界不变：仅管理白名单路由 + `/static`，F13 部分实现、F11/F12 空，无 `/v1`、图片/媒体、账号导入、OAuth 回调、health/chat/SSE，无真实上游/真实凭据读取；④未验证项保持如实记录（FastAPI/httpx 运行时流程 skip、真实 HTTPS/浏览器/Docker/Caddy/AES、POSIX 权限部分 skip）；⑤`COMPLIANCE_BOUNDARIES.md` 升 **v2.10**（仅版本与测试/未验证事实同步，F1–F16 原因/占位不变），memory 同步；v1.27/v2.9 明确为**历史实施/收口快照**；⑥下一步不是设置注册表，而是在 Phase 5/6 范围内选择仍未实现的功能。**无代码/测试/迁移/部署改动，本次纯文档未运行测试、无网络/Docker/git 操作，未访问或列出 `accountFile/`。** |
| v1.27 | **历史实施/收口快照（测试数字已被 v1.28 最终全量取代；当前事实以 v1.40/v2.22 为准）——Phase 4C 实施事实同步（只改三份文档，提交前文档记录）**：①明确 v1.26/v2.8 仅为**历史批准快照**，当时实施事实只写入 v1.27/v2.9；②§6.1/§11/§13 按源树校正：9 条管理白名单路由 + `/static`、吊销路径 `{key_id}`、`0005` 两表列名与索引（`admin_credentials` 含 `must_change`/`failed_attempts`/`locked_until`，`admin_sessions` 含 `token_hash` 与时间列；CSRF 服务端派生、非 DB 列）；③会话 cookie 仅认证成功且不清理 cookie 的管理响应重发同名 `Max-Age=1800` cookie 实现闲置滑动，绝对 12 小时仍由 DB 拒绝，登出/改密清 cookie、失败/未认证不重发；④测试证据区分历史基线（局部收口前全量 `Ran 743 tests, OK (skipped=39)`）与当前定向（`57 tests OK (skipped=10)`、`verify-phase0.sh` PASS），最终全量当时待管理者执行（已由 v1.28 完成：`Ran 750 tests, OK (skipped=40)`）；⑤`COMPLIANCE_BOUNDARIES.md` 升 **v2.9**（F13 为部分实现 placeholder：单管理员认证、会话/CSRF 与 API Key 列表/创建/吊销；账号/图片/其余设置仍空；F11 仍空、F12 对外媒体服务仍空；F1–F8/F14–F16 不变），memory 同步；⑥版本互链与历史快照标注统一。**无代码/测试/迁移/部署改动，无网络/Docker/git 操作，未访问或列出 `accountFile/`。** |
| v1.26 | **历史批准快照（记录时尚未实施；当前实施事实以 v1.40/v2.22 为准）——批准并定格下一个代码纵切片（单管理员后台 + API Key 生命周期），本记录时尚未实施**：①Master 明确优先实现真正功能，并明确搁置/撤销低价值“设置注册表/运行时蓝图”方向；②§13 新增 Phase 4C，只允许登录/登出/改密/设置页/API Key 创建与吊销/根路径跳转 + 静态资源，**不新增** `/v1`、图片/媒体、账号导入、OAuth 回调；③§6.1 按 Master 要求精确化：首启单管理员 + 密钥卷固定初始化文件（`0400` + app UID、日志仅路径）、DB 只存 verifier、首登强制改密并删文件、PBKDF2-HMAC-SHA256 600000/16B salt/32B dk、密码 12..256 bytes 拒控制字符、不存/不显/不记明文、不写恢复路径；会话只存 token 摘要、`__Host-` cookie、闲置 30 分钟滑动/绝对 12 小时、全非 GET CSRF、改密清全部会话、失败 5 次后 60 秒起指数退避上限 15 分钟；④API Key 设置页只显示安全 view，token 仅一次展示且 `no-store`，复用 `ApiKeyService`（`actor=admin`/`ip=None`），新增只读 list 且不改 `api_keys` schema、不扩 `audit_log.action`；⑤新增 `0005` 仅 `admin_credentials`/`admin_sessions`，允许接入 FastAPI/Jinja2/StaticFiles，`docs`/`openapi` 仍关，`app/main.py` 禁路由检查改为显式白名单；⑥§14.1 新增第 18–20 条硬不变式；⑦`COMPLIANCE_BOUNDARIES.md` 升 **v2.8**（F13 为“已批准、未实施”，目标状态“部分实现 placeholder：仅单管理员认证与 API Key 管理；账号/图片管理仍空”；F11/F12 仍空；F1–F8/F14–F16 不变），memory 同步。**只改三份文档：无代码/测试/路由/迁移/部署改动，无网络/Docker，未读取或列出 `accountFile/`。** |
| v1.25 | **历史快照（当前以 v1.40/v2.22 为准）——最终文档口径校正（只改文档）**：①全量测试表述统一为命令输出语义 `Ran 648 tests, OK (skipped=31)`（617 个未跳过测试通过），不再把跳过数并列成通过数；`test_api_*.py` **111**、`test_images_*.py` **163**、`test_api_keys_*.py` **56** 为 0 skip 定向结果，保留；v1.23/v1.24 相关表述标注为历史快照；②`COMPLIANCE_BOUNDARIES.md` 升 **v2.7**：按该文件自身“不含 endpoint/header 细节”承诺，抽象 F9/F11/F13 名称中的 endpoint 前缀、公开探测名与模板文件名，改为“非图片对话/流式/公共探测能力”“图片 API HTTP 服务”“管理 HTTP 服务/会话/CSRF”等抽象功能名；F 条目数量与原因/占位事实不变，不新增替代或路线；③memory 同步，v1.24/v2.6 保留为历史快照。**无代码/路由/依赖/迁移改动。** |
| v1.24 | **历史快照（测试数字表述已由 v1.25 校正，当前以 v1.40/v2.22 为准）——文档精确化（只改文档，无功能改变）**：①`COMPLIANCE_BOUNDARIES.md` 升 **v2.6**，按其“无 endpoint/request header 细节”声明去掉具体媒体路径字符串与请求头字面量，改为抽象表述（受限媒体路径语法／固定凭据头解析 + 鸭子类型 `verify` 认证桥，不 import 具体服务类），F8/F12/F15 占位事实不削弱；②§12 修正为与内部实现一致：内部 DTO 已定格 prompt ≤4000 字符、单个 bytes 输入 ≤8 MiB、编辑图结构性 ≤16，但 HTTP multipart/MIME 真实解码与公开请求体语义仍未实现、不构成服务；签名纯函数（HMAC-SHA256/严格 input）已实现，但媒体读取路由/DB/storage/对外交付仍空；不宣称 public API 可用；③§5.3 的 prompt 长度上限改为内部 DTO 定格值（不再悬空指向 §12），§5.4 同步；④测试数字按 glob 重叠口径：`test_api_*.py` **111** = `app/api` 专属 **55** + `test_api_keys_*.py` **56**（重叠不可相加）、`test_images_*.py` **163**、全量 `Ran 648 tests, OK (skipped=31)`；⑤Phase 4A“本切片未实施”限定为“Phase 4A 切片当时”，修复紧贴 blockquote 的 Markdown 空行；⑥memory 同步，删除已证伪的“缺 jinja2”表述（本机 `python -c` 只读探测为已安装 3.1.6），保留缺 `cryptography`/`fastapi`/`httpx` 等未验证事实。**无代码/测试/路由/上游/依赖/迁移/部署改动。** |
| v1.23 | **历史快照（测试数字口径与 §5.3/§12 表述已由 v1.24/v1.25 校正，当前状态以 v1.40/v2.22 为准）——同步 Phase 4B 最终文档事实与最终真实测试数字（只改文档）**：①Phase 4B 记为**已实施纯内部框架**：`app/api` 固定错误规格 + Bearer/`x-api-key` 头解析 + 服务认证桥（含直接值对象与恶意 `Iterable` fail-closed）、`app/images` validated DTO/空 catalog/无默认模型、Adapter Protocol + `Unconfigured`、严格 HMAC 媒体签名（无路由/无 I/O，含硬编码 known-answer 测试）、纯同步有界 FIFO（无 worker/线程/async/DB/凭据，含到期/槽位语义）；②运行时接口事实：头认证桥不是 HTTP middleware、签名不是媒体服务、FIFO 不是 worker，不得误写为可用图片服务；③真实测试数字：全量 `Ran 648 tests, OK (skipped=31)`、`test_api_*.py` **111 OK**、`test_images_*.py` **163 OK**、`test_api_keys_*.py` **56 OK**、`verify-phase0.sh` PASS，新增模块 unittest 无 skip；真实 AES/Docker/FastAPI TestClient/真实上游/多线程多进程仍未验证；④`Retry-After` 按代码精确：内部 `ErrorSpec` 默认 1 秒、`queue_full` 可安全配置 1..3600，§5.6/§8.2/§12 的旧“建议 5–30”标为历史未生效，无 HTTP 路由故不构成对外承诺；⑤`COMPLIANCE_BOUNDARIES.md` 升 **v2.5**（F8/F12/F15 准确 placeholder，F11/F13 保持空且明确无 routes），memory 同步；v1.21/v2.3 保留历史批准快照，v1.22/v2.4 测试数字降为历史快照。**无代码/测试/迁移/部署改动，无路由/上游/假图/网络。** |
| v1.22 | **历史快照（测试数字 625/152/99 等已被 v1.23 的 648/163/111 取代，当前状态以 v1.40/v2.22 为准）——回填 Phase 4B 已实施内部框架层（无 HTTP 路由）的文档状态**：①Phase 4B 改为“已实施内部框架层”，记录实际模块与语义——`app/api/errors.py` 固定错误规格、`app/api/auth.py` Bearer/`x-api-key` 头解析 + 只调用现有 `ApiKeyService` 的服务认证桥（异常折叠为固定 `authentication_failed`）、`app/images/models.py`+`catalog.py` DTO/空 catalog/显式模型条目、`app/images/adapter.py` Protocol + `Unconfigured`（固定 `upstream_not_configured`）、`app/images/signing.py` HMAC-SHA256 签名/验签/到期/路径约束/恒时比较纯函数、`app/images/queue.py` 纯同步内存有界 FIFO（容量/全局并发 1–4/账号并发 1/取消/过期/回压）；②明确无 HTTP 路由：`app/main.py` 与 `scripts/verify-phase0.sh` 未改，无 `/v1`、`/media`、`/admin`，无网络/DB/凭据读取/真实 adapter/假图 runtime/worker 线程/async/迁移，`pyproject.toml` 仅新增两包；③`COMPLIANCE_BOUNDARIES.md` 升 **v2.4**（F8/F12/F15 回填准确 placeholder，F11/F13 仍空且无路由；代码基线不绑定当时尚未产生的 commit hash）；④memory 升 v1.22，记录全量 **Ran 625 tests, OK (skipped=31)**、images **152 OK**、verify-phase0 PASS；v1.21/v2.3 保留为历史批准快照。**只同步文档与已完成代码；真实 AES/Docker/FastAPI/真实上游仍未验证。** |
| v1.21 | **历史批准快照（已被 v1.22 回填）：批准下一代码切片（内部框架层，无 HTTP 路由）**：①新增 Phase 4B 定格五个纯内部框架槽位——`app/api` 纯 Python 契约（固定错误对象/映射 + Bearer/`x-api-key` 头解析与安全认证桥接，只调用现有 `ApiKeyService`，无 FastAPI 路由/DI/HTTP 响应对象）、`app/images` 纯 Python 契约（生成/编辑 DTO、空模型目录/显式模型条目类型、输入/输出错误类型，无真实模型名/上游请求/凭据读取/图片生成）、进程内有界 FIFO（纯内存：容量/全局并发 1–4/账号并发固定 1/状态/取消/过期/回压，无 worker/线程/任务循环/持久化/HTTP/凭据读取）、upstream Adapter Protocol + `Unconfigured`（无网络 import，只抛固定 not-configured/not-implemented，fake 仅限 test 文件，生产包不输出假图片）、媒体签名纯函数（HMAC 签名/验签/到期/路径约束/恒时比较，不注册 `/media` 路由、不读写媒体、不生成记录）；②明确不变：无 `/v1`、`/media`、`/admin` 路由，不改 `app/main.py` 路由面与 `scripts/verify-phase0.sh` 禁路由检查，无真实上游 adapter/网络/凭据/验证自动化，无迁移、不建 `images`/`import_sessions`，无 Redis/Celery/broker/multiworker，不实现 runtime fake 结果；③边界清单 F8/F12/F15 在**后续实现后**才由空调整为准确 placeholder，F11/F13 保持空，不写替代方案/人工流程/重新评估；④`COMPLIANCE_BOUNDARIES.md` 升 v2.3，memory 同步。**无代码改动：本记录只批准下一代码切片，当前状态仍尚未实施。** |
| v1.20 | **文档措辞精确化（业务代码与框架范围不变）**：①三处文档的清单结构说明统一为“编号 + 功能名称/原因/当前占位状态（表格 4 列）”，F1–F16 编号列保留；②§11 中 `images`/`api_keys`/`import_sessions` 的占位说明明确限定为“截至 Phase 3”，与 Phase 4A 已创建 `api_keys` 的事实一致；③`COMPLIANCE_BOUNDARIES.md` 升 **v2.2**，memory 同步。未新增替代方案、人工路径或评估路线。**无代码改动：无路由/上游/依赖/迁移。** |
| v1.19 | **文档事实/分类精确化（业务代码与框架范围不变）**：①代码事实统一为 Phase 0–4A / API Key 已在 `b7851c3` 提交并推送，当时仅三份文档待提交；②`read_temporary_credentials` 改为“服务层占位，不构成 adapter/接线承诺”；③替代式授权状态措辞改为中性“授权状态异常/标记”；④显式阶段路线措辞改为“保持占位”；⑤风险表去掉上游可用性缓解表述，改为框架当前不实现真实 adapter、非生产承诺；⑥`COMPLIANCE_BOUNDARIES.md` 升 **v2.1**（原因列加类别前缀，F11–F13 属框架范围，F16 全部 7 具名卷），memory 同步。**无代码改动：无路由/上游/依赖/迁移。** |
| v1.18 | **框架规范重述（业务代码未变）**：①明确本文只定义结构/接口/空缺，**不承诺交付可运行的全功能产品**，当前仅框架基础有效；②`/v1`、图片生成/编辑、媒体签名读取与管理面 HTTP 路由**当前均未实现**，不得视为可用服务；③Phase 4 之后只定义接口/错误/队列/适配器槽位与占位，**不交付真实上游功能**；Phase 5–7 改为框架规范/占位规划，不作为生产部署承诺；④OAuth 只保留本地校验骨架，旧流程叙述已移除；⑤`COMPLIANCE_BOUNDARIES.md` 重构为单一“无法实现功能清单（框架基线）”并升 **v2.0**（F1–F16），memory 同步。**未改代码/测试/迁移/部署，无新增路由/上游/依赖。** |
| v1.17 | API Key 验证语义加固（业务范围不变）：①`verify` 的授权结论线性化在事务/Savepoint 内一条**无值变更条件写**之后——`UPDATE ... WHERE id=? AND key_hash=? AND revoked_at IS NULL`（`revoked_at = revoked_at`）仅用于取得/确认写锁与确认未吊销，不改任何列值、不碰 `last_used_at` 节流、不写审计；顶层事务本为 `BEGIN IMMEDIATE`，嵌套路径由同一条件写在外层事务内确认写锁，随后权威重读；②外层旧只读快照升级失败（`SQLITE_BUSY_SNAPSHOT`/`database is locked`）或条件写未命中一律 fail-closed，不因 60s 节流返回过期 active view；③新增 fake-only 回归测试（`conn1` deferred 只读快照 → `conn2` 吊销提交 → `conn1` `verify` fail-closed，无有效视图/不触碰 `last_used_at`/无多余审计；条件写未命中 fail-closed），保留顶层撤销序列化、`BEGIN IMMEDIATE`+`SAVEPOINT` 成功、未知 token 不取写锁用例；④`COMPLIANCE_BOUNDARIES.md` 升 v1.4（事实表不再写“仅文档维护”、A9 明确全部 7 个具名卷含 `caddy_data`/`caddy_config`），memory 同步。**不新增运行时路由/上游能力/依赖/迁移；真实 AEAD 仍未实测。** |
| v1.16 | Phase 4A 提交前记录补全（不改业务范围）：①精确记录 `verify` 的安全验证语义——顶层 `BEGIN IMMEDIATE` 写锁事务为权威判定；未知/格式错误 token 只走无锁快筛、不抢写锁；外层事务内用 `SAVEPOINT`，遇 `SQLITE_BUSY_SNAPSHOT` 等快照/锁冲突 fail-closed、不返回有效视图；②新增 fake-only 回归测试（另一连接持 `BEGIN IMMEDIATE` 时未知/垃圾 token 立即返回固定错误，当前连接不进入事务、不试探写锁）；③`COMPLIANCE_BOUNDARIES.md` 升 v1.3，回填 API Key 当前事实与“真实 AEAD 未测”；memory 同步。**业务范围不变：不引入真实上游/路由，无新增依赖/迁移；真实 AEAD 仍未实测。** |
| v1.15 | 文档基线同步 `COMPLIANCE_BOUNDARIES.md` v1.2：该文件标题区分“文档基线（本计划 v1.15）/代码基线（Phase 4A API Key 提交前实现，历史快照）”，修复 A5 失效交叉链接，新增 A9 安全/运维基础设施边界（禁 Redis/Celery/外部或持久化队列与多 worker；禁 `down -v`/`volume prune`/`system prune --volumes` 等删除命名卷操作）并同步 A/B/C/D、当前事实与检查表；§15 互链更新为 v1.2 且不硬编码后续小版本。**这是既有硬不变式（§8.2、§10.2、§14.1 第 10/12 条）的文档映射加固，业务范围不变；无代码/迁移/部署变更。** |
| v1.14 | 文档基线纳入 `COMPLIANCE_BOUNDARIES.md` v1.1（Master 已确认作为长期维护基线）：新增 §15 明确互链与“实施前核对”要求；确立三处文档同步维护与不一致时停下的规则；明确该文件 §2.1 只记录当前代码/验证事实（路由、上游 adapter、签名媒体、`pending_manual_oauth` 自动转入等仍未实现），预期行为单独成表。**业务 API 范围不变**；无代码/迁移/部署变更。 |
| v1.13 | Phase 4A 首个可提交切片（**历史：当时记录过参考上游方向，v1.18 起不再推进；始终不读取 `accountFile/`、不实现验证/风控/浏览器绕过**）：新增 forward-only `0004_api_keys.sql`（`api_keys`：32hex id、64hex 域隔离 `sealed_digest` 唯一、固定 12 字符展示前缀、1..64 UTF-8 字节且禁控制字符的 name、UTC created/last_used/revoked、严格 CHECK 与索引、无明文 token/secret 列）；同一迁移以表重建保留旧行/索引/AUTOINCREMENT 并扩展 `audit_log.action`（`api_key.create` / `api_key.revoke`）；新增无 HTTP/网络/路由/日志的 `app/api_keys`（`secrets` 生成、明文仅 create 返回一次、repr/异常/审计不泄密、hash 查表 + 恒时比较、未知/吊销/格式固定码、60s 节流单条条件 UPDATE、幂等吊销、hash 冲突安全处理）；新增 fake-only 迁移/服务/包边界测试并更新迁移版本相关既有测试。**未新增路由、网络适配器或上游请求**；未改历史 0001–0003、account 凭据读取、Docker/Caddy/OAuth。业务范围未变。 |
| v1.12 | 独立审查修正 OAuth 错误归一化：`app/oauth/parser.py` 将 `urlsplit` 的 `ValueError`（畸形 IPv6 等）统一转为固定 `OAuthError(INVALID_CALLBACK)`，覆盖 callback URL 与 configured redirect URI；`app/config.py` 的 OAuth URL 解析统一转 `OAuthConfigError`（`enabled_for` 与 `from_environment`），均不回显原始异常/URL；新增 fake-only 回归测试；文档精确为“disabled 时 start/complete 不写 OAuth 会话或账号，bootstrap 仍可独立 purge 过期会话”。业务范围未变。 |
| v1.11 | Phase 3 **OAuth 安全骨架**（skeleton only）：新增 `OAuthSettings`（显式配置、仅 https、无 fragment/userinfo、redirect 无 query/fragment、TTL 60..1800 默认 600、max_sessions 1..32 默认 8；缺/非法自动 disabled，不读 `client_secret`，不让主启动失败）；新增 forward-only `0003_oauth_sessions.sql`（32hex id、state/admin/redirect 的 64hex 域隔离 HMAC、PKCE verifier AEAD 封装、未消费 verifier 完整/消费后全 NULL、state_hash partial unique、expires/consumed 索引，无 state/raw code/callback/token/secret 列）；新增无 HTTP/网络的 `app/oauth`（start 生成 state+PKCE(S256)、严格 max_sessions、启动 purge；complete 严格解析 callback URL/raw code、constant-time state 比较、条件 UPDATE 一次性消费并清空 verifier、raw code `state_verified=False`、成功码 `validated_no_exchange`；disabled 时 start/complete 不写 OAuth 会话或账号（bootstrap 独立 purge 除外）；固定安全错误码）；bootstrap 迁移后一次 purge（失败 fail-fast）。**无生产 exchanger、无 token 兑换、无账号/凭据写入、无 HTTP/API/admin 路由、无窗口/MFA/验证码/邮箱自动化、无端点猜测**；`pending_manual_oauth` 仅保留状态机，真实 refresh 分类留待未来官方上游阶段。业务范围未变。 |
| v1.0 | 初始冻结：范围、架构、API、管理面、导入、安全、留存、调度、部署、阶段与不变式 |
| v1.1 | 按独立审查修正：媒体交付移至 `/media/images/{id}` 签名路径（非 `/v1` API 操作面）；主密钥统一为独立具名卷 `chatgpt2api_secrets`；健康探测改为容器内 exec；OAuth 增加官方 client_id/redirect_uri 前置与 raw code 限制；备份含 DB+媒体+manifest；`response_format` 未指定按模型目录默认；新增必填 `public_base_url`；补充日志轮转/内存/请求体与结果上限；临时目录与启动清理；全局保留语义；卷权限 init；`down`/快照恢复验收与版本控制门槛；txt token 自动重登说明 |
| v1.2 | 三项非阻塞质量修订：①§10.4 升级顺序改为“先停 app → 同一静止点快照（非在线、非不一致混合备份）→ 换镜像”，§10.5 补充回滚到快照时点后新变更不合并恢复且需确认提示；②密钥文件权限统一为可执行二选一（`0400`+属主 app UID 或 `0440`+属组 app 运行组，其他用户不可读），Phase 0/6 验收同步；③明确管理面图片内容内部路由 `GET /admin/images/{id}/content`（会话 + 一次性下载令牌，与 `/media` 签名路径区分），并明确“重算历史”是唯一可将既有永久图重新纳入全局到期规则的显式操作且需二次确认 |
| v1.3 | 本地导入兼容性契约：**CPA/Sub2API 扁平与嵌套形态统一兼容**（不按文件名或固定顶层格式分流）；新增统一、受限、可审计的 account candidate extractor（扁平对象 / 顶层数组 / `accounts`·`items`·`data` 封套 / 根或 `credentials{}` 凭据 / 同文件混合，带最大深度与最大候选数上限，值 Phase 0 定格）；凭据最小接受条件为非空 `access_token`/`accessToken`，禁止模糊猜 token；字段 alias 必须显式白名单，新格式需新增 adapter + 测试；上传界面增加「自动识别 / CPA / Sub2API / 通用账号 JSON」解析模式（只影响来源展示与默认映射）与不含凭据的计数预览；Phase 2 及验收补充 fake fixture 测试矩阵、深度/候选数上限与无敏感日志检查；§14.1 新增第 17 条（仅经显式受限 adapter 扩展） |
| v1.4 | Phase 0 技术栈定格：Python 3.12 slim + FastAPI/Uvicorn 单 worker + Jinja2/原生 JS（无 Node/React）；标准库 `sqlite3`（WAL）+ forward-only SQL 迁移（`schema_migrations`）；字段级 `AES-256-GCM`（12 字节 nonce、`key_version`、AAD 绑定字段/记录）；Caddy 2.8 固定版本 tag；容器内 exec 就绪检查 `python -m app.readiness`；上述已定项移入 §3.4 并从 §12 待核实项删除（§12 条目重排）；Phase 0 骨架与 `python -m app.readiness` 写入 §13。业务范围未变。 |
| v1.5 | Phase 0 骨架按独立审查定格：①app 新增**仅出站** `egress` 网络（非 internal，只连 app，不暴露入口、无代理），app 同时接入 `internal`+`egress` 且仍无宿主端口；Caddy 保持 `edge`+`internal`；②密钥规则收紧为**唯一 0400 + 属主 app 运行 UID**，同步 §6.1/§9/§10.2/§10.3/§13/§14.1 与代码、测试、entrypoint，删除 0440 组读选项；③readiness 完全无副作用：迁移状态显式只读（不执行 `CREATE TABLE IF NOT EXISTS`，缺 `schema_migrations` 报明确错误）、目录可写检查不写 probe 文件；④`RESULT_MAX_BYTES` 由 compose 显式传入（默认 8388608）并在 `.env.example` / `app/config.py` 贯通；⑤entrypoint `umask 077`、`$DATA_DIR` 根也落 0750+app 属主、不再对媒体卷递归 `chown -R`；⑥AEAD `EncryptedField` 强制 nonce/ciphertext 为 bytes。业务范围未变。 |
| v1.6 | Phase 0 最后加固：①bootstrap 在 ensure 后按生产规则校验两把密钥（32 字节 + `0400` + app UID），既有坏长度/不合规权限同样 fail-fast（先于打开 DB）；`allow_non_posix=True` 仅供本机 fake-data 单测，`app/main.py` 绝不传；②文档修正 entrypoint 会**归一化既有密钥文件属主/模式至 app UID + 0400，但绝不改内容**，删除“仅权限校验/不重写”的矛盾表述；readiness 文案精确为“不建表、不写 probe 或业务数据；SQLite 只读 WAL 打开可能产生自身 -wal/-shm 辅助文件”；③AEAD `from_dict` 的 `key_version` 仅接受真正 int（排除 bool/str/float，避免 `int()` 截断）；④只读 DB URI 用 `Path.as_uri()` 百分号编码（兼容空格、`?`、`#`）；⑤Dockerfile 删除 `--forwarded-allow-ips "*"`，保留单 worker/proxy-headers，Phase 4 按 Caddy 网络收紧可信代理；⑥`scripts/verify-phase0.sh` 新增上述静态约束。业务范围未变。 |
| v1.7 | Phase 1 已实施：新增 forward-only `0002_accounts.sql`（`accounts`/`account_secrets`/`audit_log`，partial unique + status/quota_reset 索引、disabled 镜像/来源/状态/字段/长度 CHECK，无明文列）；新增无路由 `app/accounts` 包（models/jwt/repository/service，`BEGIN IMMEDIATE` 原子写入）；凭据字段级 AEAD + key version，去重固定 account_id → 本地无验签 JWT `sub` → 规范化 email 的域隔离 HMAC（`FieldCipher.sealed_digest`）；状态机冻结 16 条合法边，同态/非法零写入、零审计；审计仅固定 actor/action/本地 UUID/IP；手动刷新仅追加审计并返回 `not_implemented`（零网络）；`quota_snapshot` ≤4 KiB JSON object、凭据明文 ≤8 KiB；`FieldCipher` 延迟导入 `cryptography` 以便无依赖环境测试密文封装/sealed_digest。Phase 2 的 CPA/Sub2API **扁平 + 嵌套**导入兼容仍为待实施；本阶段未新增路由/上游调用/OAuth/导入器/图片/队列。业务范围未变；真实 AES-GCM 与 Docker 未在本机实测（见 memory）。 |
| v1.8 | 独立审查修正 Phase 1 账户层：①`accounts.id` 改为 `TEXT PRIMARY KEY NOT NULL`；②JWT `sub` 只从 access_token 本地无验签解析，`AccountCandidate` 删除可写 `jwt_sub`，不接受导入声称字段；③事务嵌套：外层 `BEGIN IMMEDIATE`、已有事务时用唯一 `SAVEPOINT`；④IntegrityError 只将 accounts 去重列 UNIQUE 映射为 `DuplicateAccount`，其余 CHECK/FK/NOT NULL/UNIQUE 统一安全 `AccountError`；⑤服务构造断言 `PRAGMA foreign_keys=ON`；⑥`sealed_digest` 改为先派生独立 HMAC 子密钥，明确仅单 `key_version=1`、无 keyring/轮换；⑦bootstrap 在密钥校验后、打开 DB 前 fail-fast 检查 AES-GCM 后端；⑧导入契约改为 V1 仅映射 credentials/account_id/email/plan_type/disabled，其余显式丢弃且只计数，`AccountCandidate.disabled` 仅接受 bool；§8.1 状态图改为实际冻结边；⑨预览只承诺按优先级首次命中的重复依据。业务范围未变；真实 AES-GCM 与 Docker 仍未在本机实测。 |
| v1.10 | 独立审查修复 Phase 2 导入核心安全/生命周期：①Master 定格 imports 暂存目录**总容量硬上限 32 MiB**（可调小），`stage` 前清理过期普通文件并保证“现有+本次”不超限、超限删半成品；②清理时机 = bootstrap 启动一次 + 每次暂存前（**无定时后台任务**，不声称已调度），启动清理失败 fail-fast；③`read` 遇过期文件先删后返回 `staged_not_found`；④`stage` 对 `BaseException` 先删半成品，`KeyboardInterrupt`/`SystemExit`/`CancelledError` 原样传播，其余映射 `staged_io_error`；⑤`confirm`/`confirm_staged`/`cancel_staged` 必须显式传入 `confirmation_token`，恒定时间比较三方 token，验证不过不删文件不入库；⑥已验证的暂存确认**在 DB 写入前**删暂存（删失败不写库，固定 `staged_delete_failed`），上游返回形状违约时固定 `commit_contract_error` 且不误称未写入；⑦`prepare_staged` 的 kind/mode 解析等全部异常在删除保护内，预览异常固定 `preview_failed`；⑧TXT 规则写清“忽略空行、行首尾 trim、内部空白无效”；非 mapping `credentials`/同容器 alias 覆盖的丢弃计数更准确（不保留值、不扩白名单）；⑨确认令牌 Phase 2 仅进程内 + 未来 HTTP 会话层使用，当前无外部端点；`PreparedImport` 格式检查不等于安全性。业务范围未变。 |
| v1.9 | Phase 2 子阶段实施（受限解析/暂存 → 预览 → 整批原子确认入库）：①Master 定格 8 MiB / 4 层容器 / 1000 候选，超限硬错误不截断；②extractor 同一对象既是候选又含已知封套时保留候选并继续仅遍历 `accounts`/`items`/`data`，未知键仍绝不扫描；③预览三态 valid/duplicate/invalid，重复依据只回固定码（account_id/jwt_sub/email/batch）且只显示按优先级首次命中；④`AccountService` 新增只读 `find_duplicate_basis`/`preview_duplicate_bases`（只回固定 basis，绝不回 DB ID/email/hash/token）与整批原子 `create_accounts`（外层 `BEGIN IMMEDIATE`、内层唯一 `SAVEPOINT`，同事务先预检 DB+批内重复再创建，任一失败整批回滚）；⑤新增 `app/imports/service.py`：HMAC 绑定+确认令牌、确认时重校验绑定后整批写入，DB 新重复/绑定不符/写失败统一固定安全错误并提示重新预览；⑥暂存在确认/取消/解析或确认异常后一律删除；⑦五种格式共用白名单 extractor/adapter，核心字段严格、可选元数据只丢弃并计入告警/丢弃计数；⑧无状态、无 `import_sessions` 持久化、无 HTTP 路由、无网络调用；公开 repr/异常/日志不含候选/token/email/路径/原始 JSON。业务范围未变。 |
