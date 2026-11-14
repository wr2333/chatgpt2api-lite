# 项目记忆 — chatgpt2api-lite

最后更新：2026-11-14 · **文档基线 v1.38 / 边界 v2.20（Phase 4E 管理账号页（仅已有账号）已实施：4 条管理路由、管理白名单 13、只读安全列表/掩码/双步删除；v1.37 复审局部一致性修复（畸形本地 ID 与空白/符号/非 ASCII/超长页码固定 400）；v1.38 为提交前准确性措辞小修（无行为改变）：`app/admin/routes.py` 文档字符串不再笼统称“不渲染任何 token/secret”；列表 GET/删除第一步的写入边界精确为 `accounts`/`account_secrets`/`audit_log` 零写入、零审计（认证成功的 `admin_sessions` 滑动属正常会话维护，不计为账号写）；定向验证，工作树未提交；Phase 4D 仍以 `14ea269 feat: add authenticated image API shell` 为已提交基线）**：`IMPLEMENTATION_PLAN.md` v1.38 记录该措辞小修与既有定向证据（**Ran 105 tests, OK (skipped=19)**，未跑全量；v1.37/v2.19 为提交前复审快照）；`COMPLIANCE_BOUNDARIES.md` **v2.20** 记录同一批次（F13 扩展仍为“已实施”，见其变更记录；账号列表/筛选/启用/禁用/删除），F11 为“已实施 partial placeholder：3 routes/鉴权/固定校验/models 空列表/合法生成与编辑固定 503（随 `14ea269` 提交；仍无真实 adapter/媒体交付）”，F13 为“部分实现 placeholder：单管理员认证、会话/CSRF、API Key 列表/创建/吊销与已有账号列表/筛选/启用/禁用/删除（4 条管理路由、管理白名单 13；v1.36 实施、v1.37 复审局部一致性修复、定向验证）；无导入/凭据编辑/读取/刷新/额度网络；图片/其余设置仍空”，F12 对外媒体服务仍空，F1–F8/F14–F16 不变。**v1.34/v2.16 为提交前文档事实校正快照，v1.31/v2.13 为 Phase 4D 批准快照，v1.32/v2.14 与 v1.33/v2.15 为历史实施/收尾快照，v1.30/v2.12 为提交后基线快照，v1.29/v2.11 为提交前准确性快照，v1.28/v2.10 为历史最终验证快照，v1.27/v2.9 为历史实施/收口快照，v1.26/v2.8 为历史批准快照**，v1.25/v2.7 为更早历史快照。

代码基线：`14ea269 feat: add authenticated image API shell`（HEAD 与 `origin/main` 一致）包含 Phase 0–4B、Phase 4C 管理面（`0005` 迁移 + HTTP/UI 接线 + 测试）与 Phase 4D 图片 API transport shell（`app/api/routes.py` 只注册 3 条对外端点（`GET /v1/models`、`POST /v1/images/generations`、`POST /v1/images/edits`），`app/api/multipart.py` 受限内存解析，`app/api/errors.py` 固定 413 `payload_too_large`；`app/main.py` 只 include `admin_router` + `api_router` 并只 mount `/static`；`scripts/verify-phase0.sh` 精确 admin 9 + API 3 白名单；合法请求固定 503，**不构成可用图片服务**）。此前 `c2ac253` 仅为 Phase 4C 的提交、是 4D 之前的基线。仍无 `/media`、账号导入、OAuth 回调、health/chat/SSE，无网络适配器/真实上游请求/账号凭据读取。**Phase 4E 已实施（工作树未提交）**：`app/admin/routes.py` 精确新增 4 条（`GET /admin/accounts`、`POST .../enable`、`.../disable`、`.../delete`），管理面装饰器 13 条，对外 API 仍 3 条、`/static` 不变；`app/accounts` 新增只读安全列表（掩码本地 ID、`status`/`source` 筛选、固定 25/页、`created_at DESC, id DESC`、非法页/筛选固定 400、零解密/零凭据表访问），启用/禁用复用既有状态机与审计，删除同一 POST 路径双步确认；**v1.37 复审局部一致性修复**：`_parse_page` 只接受 ASCII 十进制数字（缺省空串→1，纯空白/带空白/符号/非 ASCII/超长一律 400，不再静默首页），删除首步对畸形本地 ID 固定 400（合法但不存在 404，首步仍绝不删除）；仍无导入/凭据编辑/读取/刷新/额度网络。Phase 4D 定向证据（v1.33 实测，v1.34/v1.35 未重跑）：`python -m compileall -q app/api tests/test_api_routes.py` OK；`python -m unittest tests.test_api_routes tests.test_api_errors tests.test_api_auth tests.test_api_package tests.test_app tests.test_admin_routes` = **Ran 134 tests, OK (skipped=24)**（本机缺 fastapi/httpx，TestClient 流程如实 skip；v1.32 的 114/22 为历史修复前快照）；`bash scripts/verify-phase0.sh` = `PHASE0-STATIC-CHECKS: PASS`；`git diff --check` 无输出（仅 CRLF warning）；**未运行全量**。历史 Phase 4C 最终验证（本切片未重跑）：`python -m compileall -q app tests` OK；全量 `python -m unittest discover -s tests -t .` = **Ran 750 tests, OK (skipped=40)**（**710 个未跳过测试通过**，非 750 全部通过）；`bash scripts/verify-phase0.sh` PASS。

## 目标（Master，2026-11-14 起）

- 最终目的是搭建**安全、可审查、可扩展、空缺明确的框架**，不是交付可运行的全功能产品。
- 当前只有框架基础、单管理员管理面与 Phase 4D 图片 API transport shell（三条对外端点）有效；**不提供可用的图片生成/编辑服务**：`/v1` 的合法请求固定 503，媒体签名读取仍未实现。Phase 4E 的账号页已有账号子集已实施（列表/筛选/启用/禁用/删除，v1.36，工作树未提交）。
- 所有真正依赖受限上游、真实凭据或自动化验证的能力保持**未实现/占位**；不提供任何绕开边界的实现方式，也不声称未来一定实现。
- 无法实现功能清单是安全/合规边界的**唯一基线**：只写“编号 + 功能名称/无法实现的原因/当前占位状态”三项内容（表格 4 列）；不写其他实现路径、路线或评估前提。
- 修改清单须同步本文件与实施计划，并经 Master 确认。

## 决定（v1.4 冻结 + v1.5/v1.6 加固 + v1.7–v1.17 阶段实现 + v1.18 框架基线 + v1.19 文档修正 + v1.21 Phase 4B 批准 + v1.22 Phase 4B 内部框架层回填 + v1.23 最终事实同步 + v1.24 文档精确化 + v1.25 文档口径校正 + v1.26 Phase 4C 批准与实施回填 + v1.27 实施事实同步 + v1.28 最终验证事实同步 + v1.29 提交前准确性小修 + v1.30 提交后基线校正 + v1.31 Phase 4D/4E 批准 + v1.32 Phase 4D transport shell 实施 + v1.33 Phase 4D 收尾修复 + v1.34 Phase 4D 文档事实校正 + v1.35 Phase 4D 提交后基线与 Phase 4E 精确定格 + v1.36 Phase 4E 实施 + v1.37 Phase 4E 复审局部一致性修复与安全措辞校正 + v1.38 Phase 4E 提交前准确性措辞小修）

- 栈：Python 3.12（`python:3.12-slim-bookworm`）+ FastAPI/Uvicorn **单 worker**；Jinja2 服务端模板 + 原生 JS/CSS，无 Node/React。
- DB：标准库 `sqlite3`，WAL、`foreign_keys=ON`、`busy_timeout=5000`；forward-only SQL 迁移（`app/migrations/NNNN_name.sql` + `schema_migrations`，每个迁移单事务并记录版本）；只读连接 URI 由 `Path.as_uri()` 生成并加 `?mode=ro`。
- 加密：AES-256-GCM，12 字节随机 nonce，带 `key_version`，AAD 绑定 field/record_type/record_id/key_version；密钥 32 字节，`field-encryption.key` / `media-signing.key` 仅不存在时生成；`EncryptedField` 强制 nonce/ciphertext 为 bytes；`key_version` 只接受真正 `int`。**仅单 `key_version=1`，无 keyring/轮换**。
- `FieldCipher.sealed_digest(value, label)`：先用 AES 主密钥按独立域标签派生 HMAC-SHA256 子密钥，再做域隔离 HMAC（64 hex，确定性）；不直接以主密钥作最终摘要 key。`app/security/aead.py` 延迟导入 `cryptography`，bootstrap 在密钥校验后、打开 DB 前用无副作用探测 fail-fast。
- 密钥权限：POSIX 生产只接受 **`0400` + 属主 = app 运行 UID**；`0440`/组读/`0644` 一律拒绝。`allow_non_posix=True` 仅供本机 fake-data 单测，`app/main.py` 绝不传。entrypoint 只把密钥目录既有文件元数据归一化为 app UID + `0400`，**绝不改内容**。
- 部署：Caddy 2.8.4-alpine 只做 TLS/反代；app 不发布宿主端口；app 接入 `internal` + **`egress`（非 internal，仅出站、只连 app、无入口、无代理）**；Caddy 只接 `edge`+`internal`。Dockerfile 保留单 worker + `--proxy-headers`，不设 `--forwarded-allow-ips "*"`。
- 资源上限：`MAX_BODY_BYTES`（Caddy/app 一致）+ `RESULT_MAX_BYTES`（默认 8388608）。
- 就绪检查：容器内 exec `python -m app.readiness`，不监听 HTTP、不生成密钥、不写业务记录/表；只读 WAL 打开可能产生自身 `-wal`/`-shm`。
- 对外仍不提供 `/healthz`、`/docs`、`/redoc`、`/openapi.json`；仅 Phase 4C 管理白名单路由 + `/static` 已注册（根跳转、登录/登出/改密/设置页、API Key 创建/吊销）。Phase 4B 仍是纯内部契约（无自有路由），`/v1`、图片/媒体、账号导入、OAuth 回调、health/chat/SSE 均无路由。
- 基础设施边界：不引入 Redis/Celery/RabbitMQ 等 broker、外部队列或持久化任务队列，固定单 worker；内存 FIFO 已实现为**纯内存同步 placeholder**（无 worker/线程/async/broker/持久化，见 Phase 4B）；绝不执行 `down -v`/`volume prune`/`system prune --volumes`。
- 去重顺序固定 account ID → JWT `sub`（仅从 access_token 本地无验签解析）→ 规范化 email HMAC；**access token 永不作主键/持久/去重键**。

## Phase 4B 已实施（v1.23 回填 / v1.24 精确化 / v1.25 口径校正：纯内部框架，无 HTTP 路由）

以下只记录当前源树**实际存在**的模块与语义；无路由、无网络、无 DB、无凭据读取、无迁移：

- `app/api/errors.py`：固定错误规格表（status/type/message/param 全常量，未知/非法 code 安全回退 `internal_error`，仅 `queue_full` 带固定 `retry_after`（缺省 1 秒，可安全配置 1..3600），`repr` 不含消息/参数）；`app/api/auth.py`：`Authorization: Bearer` / `x-api-key` 头解析（大小写无关、重复头一致才接受、双头不一致拒绝、可见 ASCII ≤512B；接受直接值对象，恶意 `Iterable` fail-closed）与 `authenticate` 服务认证桥（鸭子类型调用 `service.verify`，异常折叠为固定 `authentication_failed`，不记录 token）；无 FastAPI 路由/DI/HTTP 响应对象，**不是 HTTP middleware**。
- `app/images/models.py` + `catalog.py`：validated 生成/编辑 DTO 与固定错误码（prompt ≤4000、`n`≤4、编辑图 ≤16、单图 ≤8 MiB、拒绝 `stream=true`）；`EMPTY_CATALOG` 为默认空目录且**无默认模型**，模型条目必须显式声明尺寸/默认响应格式；不含真实模型名/上游请求/凭据读取/图片生成。
- `app/images/adapter.py`：`UpstreamImageAdapter` Protocol + 唯一生产占位 `UnconfiguredImageAdapter`（固定抛 `UpstreamNotConfigured`/`upstream_not_configured`）；无网络 import、无凭据读取；fake 仅限 test 文件，生产包不输出假图。
- `app/images/signing.py`：严格 HMAC-SHA256 签名/验签纯函数（32B key、版本标签、32hex 图片 ID、`/media/images/` 路径约束、`exp` 上限与解析同源、恒时比较、先验签再判到期；含硬编码 known-answer 测试）；无 `/media` 路由、无文件/网络 I/O、无 DB、无媒体记录，**不是媒体服务**。
- `app/images/queue.py`：纯标准库**同步**内存有界 FIFO（容量 1–10000、全局并发 1–4、账号并发固定 1、`queued/running/cancel_requested/…` 状态、取消/过期/`queue_full` 回压、到期与槽位释放语义、可注入 clock、payload 不进快照/错误/`repr`）；无后台线程/async/任务循环/定时器/broker/持久化/HTTP/DB/凭据读取，**不是 worker**。

明确不变（Phase 4B 切片当时已核对）：当时无 `/v1`、`/media`、`/admin` 路由；`app/main.py` 与 `scripts/verify-phase0.sh` 当时未改（Phase 4C 才接入管理路由与白名单检查）；不引入真实上游 adapter/网络/真实凭据读取/验证自动化；无迁移、不建 `images`/`import_sessions` 表；`pyproject.toml` 仅新增 `app.api`/`app.images` 两包；无 Redis/Celery/broker/multiworker，无 worker 线程/async；不实现 runtime fake 结果。

已执行验收：新增包边界测试禁止 `httpx`/`requests`/`socket`/`urllib`/`fastapi`/`APIRouter`/`accountFile`/浏览器/代理关键词；fake-only 单测覆盖固定错误/头解析（含直接值对象与恶意 `Iterable` fail-closed）、DTO 边界、FIFO 顺序/容量/账号锁/取消/过期/回压、`Unconfigured` 固定错误、签名往返/篡改/过期/路径穿越与硬编码 known-answer；全量 `python -m unittest discover -s tests -t .` = **Ran 648 tests, OK (skipped=31)**（Phase 4B 当时；617 个未跳过测试通过）；新增模块 glob 口径（禁止相加）：`test_api_*.py` = **111 OK** = Phase 4B `app/api` 专属 **55 OK**（auth 28 + errors 21 + package 6）+ `test_api_keys_*.py` **56 OK**（同批用例被两个 glob 同时匹配，存在重叠）；`test_images_*.py` = **163 OK**（均 **0 skip**）。

边界清单（v2.19）：F8 = Protocol + `Unconfigured` placeholder；F12 = HMAC 签名验签纯函数 placeholder（对外媒体服务仍空）；F15 = 有界 FIFO 纯内存 placeholder；F11 = 已实施的 partial placeholder（三条对外端点/API Key 鉴权/固定 400・413 校验/`EMPTY_CATALOG` 空 models/合法生成与编辑固定 503；已随 `14ea269` 提交；仍无真实 adapter/媒体交付/假图）；F13 = 部分实现 placeholder（单管理员认证、会话/CSRF、API Key 列表/创建/吊销与已有账号列表/筛选/启用/禁用/删除；4 条管理路由 / 管理白名单 13，v1.36 实施、定向验证；无导入/凭据编辑/读取/刷新/额度网络；图片/其余设置仍空），不写替代方案/人工流程/重新评估。

## Phase 4C 已实施（v1.26 批准定格，v1.27 实施事实回填，v1.28 最终验证，v1.29 准确性小修，v1.30 提交后基线校正）

Master 明确优先实现真正功能，并明确搁置/撤销低价值“设置注册表/运行时蓝图”方向（不进入本切片、不留待办）。以下定格已落地：

- **唯一路由白名单（已实施）**：`app/admin/routes.py` 只注册 `GET /`（303 到设置页）、`GET/POST /admin/login`、`POST /admin/logout`、`GET/POST /admin/password`、`GET /admin/settings`、`POST /admin/settings/api-keys`、`POST /admin/settings/api-keys/{key_id}/revoke`；`app/main.py` 只 include 该 router 并 mount `/static`（StaticFiles），docs/redoc/openapi 仍关。**未新增** `/v1`、图片/媒体、账号导入、OAuth 回调、公开 health。
- **首启单管理员**：随机初始密码 → 密钥卷内固定初始化文件（`0400` + app UID，日志仅路径）；DB 只存 verifier；首登强制改密，成功后删初始化文件；**不提供恢复/替代路径**。
- **密码**：标准库 `PBKDF2-HMAC-SHA256`，600000 迭代、16B salt、32B derived key、版本化编码；12..256 UTF-8 bytes、拒控制字符；不存/不显/不记明文。
- **会话/CSRF（已接线）**：服务端只存 token 域隔离摘要；预登录使用独立 `__Host-admin_login` cookie（600s）+ `admin.prelogin_csrf` 域隔离摘要隐藏 token；会话 cookie `__Host-admin_session`（Secure/HttpOnly/SameSite=Lax/Path=/、Max-Age=1800）；服务端闲置 30 分钟/绝对 12 小时（绝对上限仅由数据库拒绝）；认证成功且不清理 cookie 的管理响应重发同名 `Max-Age=1800` cookie（设置页 GET、强制改密跳转、创建成功/校验错误、吊销成功）；登出/改密成功清 cookie，认证或 CSRF 失败、未认证请求、登录前 cookie 路径不重发；全非 GET CSRF（登录先验预登录 token；认证后写操作只走 `authenticate_csrf`）；must_change 仅允许改密/登出；CSRF 固定 403、登录失败固定 400（且不在持有 `_services` 连接时渲染错误登录页）、错误统一 `no-store`/`no-referrer`/`DENY`。**未用真实浏览器验证 Cookie 行为。**
- **API Key 设置页**：只显示安全 view（name/prefix/times/status）；创建 token 仅同一不缓存 HTML 响应展示一次；创建/吊销复用 `ApiKeyService`（`actor=admin`/`ip=None`）；新增只读 list 查询**不改 `api_keys` schema**；不扩 `audit_log.action`（登录/会话不新增审计）。
- **数据/路由接入（已实施）**：forward-only `0005` 与计划 §11 一致——`admin_credentials`（`id=1`、`password_verifier`、`must_change`、`failed_attempts`、`locked_until`、`created_at`、`updated_at`）、`admin_sessions`（`id`、`token_hash`、`created_at`、`last_seen_at`、`idle_expires_at`、`absolute_expires_at`），索引为 `token_hash` 唯一 + 两个过期列；**无 `initial_password`/`csrf_digest`/`token_digest`/`revoked_at` 列，CSRF 由服务端派生**；旧迁移不改；`app/main.py` 只注册 admin router + 静态挂载；`scripts/verify-phase0.sh` 改为精确白名单并拒绝 v1/media/health/chat/SSE。
- **验收（最终全量 + 定向证据）**：新增 `tests/test_admin_routes.py` 精确装饰器白名单、模板/JS 静态扫描、cookie/CSRF 常量与 no-store 检查；`tests/test_app.py` 路由集合与禁止路径；纯核心新增预登录 CSRF 域隔离/确定性/不落库测试；`tests/test_admin_package.py` 核心仍无 HTTP/网络，main 只接 admin router/static。本切片唯一一次最终全量（管理者授权）：`python -m compileall -q app tests` OK、`python -m unittest discover -s tests -t .` = `Ran 750 tests, OK (skipped=40)`（710 个未跳过通过）、`verify-phase0.sh` PASS、`git diff --check` 无输出（仅 CRLF warning）；定向 `python -m unittest tests.test_admin_routes tests.test_admin_package tests.test_admin_service tests.test_app` = `Ran 57 tests, OK (skipped=10)`；FastAPI TestClient 流程测试已写但本机缺依赖 skip，未冒充通过。

## Phase 4D 已实施（v1.32 回填 + v1.33 收尾修复 + v1.34 文档事实校正 + v1.35 记录已随 `14ea269` 提交推送）

- **提交基线（v1.35）**：Phase 4D 改动（`app/api/routes.py`、`app/api/multipart.py`、`app/api/errors.py` 的 413 规格、`app/main.py`、`scripts/verify-phase0.sh` 与相关测试）已随 `14ea269 feat: add authenticated image API shell` 提交并推送，HEAD 与 `origin/main` 一致；`c2ac253` 仅为 Phase 4C 的提交。

- **路由（仅三条）**：`app/api/routes.py` 只注册 `GET /v1/models`、`POST /v1/images/generations`、`POST /v1/images/edits`；`app/main.py` 只 include `admin_router` + `api_router` 并只 mount `/static`（docs/redoc/openapi 仍关）。未新增 `/media`、health、chat、responses、anthropic、OAuth 回调、SSE/WebSocket。
- **鉴权**：三条全部复用 `app.api.auth.authenticate`；每请求 `connect` + `FieldCipher.from_secrets_dir` + `ApiKeyService` 并在 `finally` 关闭连接（连接/密钥/token 不进 `app.state`）；认证失败固定 OpenAI 401，不回显 token/SQLite/异常文本。
- **models**：`EMPTY_CATALOG` 派生 `{"object":"list","data":[]}`，HTTP 200，仍必须鉴权；不虚构模型。
- **生成**：只接受 JSON object，未知字段忽略；body 严格按 `Settings.max_body_bytes`（声明长度 + 流式累计，超限固定 413 `payload_too_large`）；`model` 必填且无默认（非空合法文本，缺失/空值固定 400 `invalid_model`）；契约错误固定 400；合法后固定 503 `upstream_not_configured`，不建 job/不读账号/不调 adapter/无 data。
- **编辑**：只接受 multipart；`app/api/multipart.py` 已实施纯标准库受限内存结构解析（boundary/总 body/重复 `image`/`mask` 的结构性校验；整包按 `MAX_BODY_BYTES` 限制，纯内存、不落盘/不写临时文件；生产依赖 `python-multipart` 仍保留）；MIME 类型白名单与真实图片解码未定格、不承诺；保留重复 `image`/`image[]`（合计 1..16）、`mask` 最多 1、单图 ≤8 MiB；`model` 必填（缺失/空值固定 400 `invalid_model`）；未知字段忽略；不支持 image URL/file_id/任意路径；不打印文件名/内容；错误固定 400/413；合法后固定 503。
- **响应头**：API router 主动生成的成功与固定错误响应（成功 models 与错误）至少 `Cache-Control: no-store` + `X-Content-Type-Options: nosniff`；框架默认 404/405 等未命中响应不包含在内；错误体只来自 `app.api.errors` 的 `error_body`/`error_spec`；503 message/code 固定。
- **`app/api` 包边界**：`routes.py` 可 import FastAPI/Starlette/DB/security；core 文件（`auth`/`errors`/`multipart`/`__init__`）仍无框架/网络/DB/日志；routes 不 import `app.images.adapter`、不调用 adapter。
- **测试（定向，未跑全量）**：`tests/test_api_routes.py` 精确 3 条装饰器白名单 + 源码扫描 + multipart 解析用例 + 依赖可用时的 HTTP 流程（401/200 空 models/400/413/503/404）；`tests/test_api_package.py` 精确文件白名单；`tests/test_app.py` 路由集合（admin 9 + API 3 + `/static`）；`tests/test_api_errors.py` 固定 413 规格；`tests/test_admin_routes.py`/`tests/test_admin_package.py` 的 main 断言改为 admin+api 两个 router、单个 `/static` mount。实际结果见上方代码基线段与验证状态段。**本机缺 fastapi/httpx，新增 TestClient 流程用例如实 skip，未冒充通过。**
- **未实施/未验证**：真实 adapter、账号调度、队列实际执行、媒体交付/`/media`、图片落盘/假图、真实 multipart 客户端上传、Docker/Caddy、真实浏览器；队列默认 1/10/300 秒/`Retry-After` 5 秒仍**仅**为运行配置边界。

## Phase 4E 已实施（计划 v1.38 / 边界 v2.20；仅已有账号子集）

> Phase 4D 已于 v1.32 实施、并已随 `14ea269` 提交推送（见上节）；Phase 4E 已于 v1.36 实施、v1.37 复审局部一致性修复、v1.38 仅做提交前准确性措辞小修（**工作树未提交**）。以下为其实际落地范围与仍未实施的部分。

**Phase 4E — 管理账号页（v1.35 定格、v1.36 实施、v1.37 复审局部一致性修复、v1.38 提交前措辞小修）**

- 路由（**已实施**）：新增**共 4 条**管理路由（1 GET + 3 POST）——`GET /admin/accounts`（分页 + 状态/来源筛选）、`POST /admin/accounts/{account_id}/enable`、`.../disable`、`.../delete`；管理面白名单 **9→13**，对外 API 仍 3 条、`/static` 不变。CSRF/认证/must_change/cookie 滑动沿用 Phase 4C。
- 列表只渲染安全字段：本地 id 掩码（固定前/后 6 位）、`source`/`status`/`plan_type`/额度重置时间/上次刷新/创建时间/`has_quota_snapshot` 布尔；**不**返回、**不**渲染 quota 快照 JSON 内容（只读 SQL 允许读取 `quota_snapshot IS NULL` 派生的布尔，不声称“绝不触及 quota 列”）、外部 `account_id`、`jwt_sub`、`email_hash`、任何 secret/token；**完整本地 ID 仅用于已批准的表单 action 路径**（页面可见文本仍只有掩码 ID，不把它误称为“完全不在 HTML”）；列表零解密、零凭据密文表访问；列表 GET 对 `accounts`（账号元数据）与 `account_secrets`、`audit_log` 零写入、零审计（认证成功的 `admin_sessions` 滑动属正常会话维护，不计为账号写，见下条）。
- 状态（**已实施**）：启用/禁用复用 `AccountService`，审计 `actor=admin`、`ip=None`；同态为 no-op（`accounts`/`account_secrets`/`audit_log` 零写入、零审计，无 `updated_at` 变更），不存在固定 404、非法迁移/非法 ID 固定 400（v1.37 起删除首步与第二步口径一致）、成功 303 回固定常量 `/admin/accounts`；未授权/CSRF（固定 403）/must_change（仅改密/登出）/会话 cookie 滑动与既有后台一致。
- 删除（**已实施**）：固定在**同一** `POST /admin/accounts/{account_id}/delete` 路径双步确认——首个无 `confirm` 请求只渲染确认表单、**不删除**；第二个带固定 `confirm=delete` + 有效 CSRF 才删除；复用 `AccountService` 删除审计与既有 FK 级联密文删除；无隐藏单击删除、不批量、不恢复、不新增迁移。首个无 `confirm` 请求对 `accounts`/`account_secrets`/`audit_log` 零写入、零审计（认证成功的会话滑动除外）。
- 无导入、无凭据编辑/读取、无刷新/额度网络；非法/同态迁移零写入（同口径：`accounts`/`account_secrets`/`audit_log`，不含会话滑动）；首版不加迁移，不为分页/筛选预建索引（除非实际性能测量明确必要并另行批准）。
- 定向测试（**已执行**）：`python -m unittest tests.test_accounts_service tests.test_admin_routes tests.test_admin_package tests.test_app` = **Ran 105 tests, OK (skipped=19)**（v1.37 复审复验；v1.36 首轮为 98/17；v1.38 未重跑，证据沿用） + `bash scripts/verify-phase0.sh` = PASS + `git diff --check` 无输出（仅 CRLF warning）；**未跑全量**；本切片未迁移。

**已批准默认值**：未配置 adapter 固定 503；队列全局并发 1 / 容量 10 / 最大等待 300 秒 / `Retry-After` 5 秒；结果默认留存 30 天。

**仍需单独定格**：媒体/图片库的签名 URL 有效期/上限、磁盘水位阈值、清理频率；本次不自行推导。

**测试规则（v1.31 起）**：每子切片默认定向测试；只有同时跨越迁移/启动/公共路由/共享安全/部署等多个边界时，才由主会话明确授权一次最终全量；文档、格式与局部小修不跑全量。

## Phase 0 已建骨架（仍有效）

- `app/config.py`、`app/db.py`、`app/migrate.py`、`app/migrations/0001_init.sql`（仅 app_meta/settings）、`app/security/keys.py`、`app/security/aead.py`、`app/logging.py`、`app/bootstrap.py`、`app/readiness.py`、`app/main.py`（无业务路由、文档端点全关）。
- `scripts/entrypoint.sh`、`compose.yaml`、`deploy/Caddyfile`、`Dockerfile`、`scripts/verify-phase0.sh`；`.gitignore`/`.dockerignore` 已含 `accountFile/`，Dockerfile 不 COPY。

## Phase 1 已实施（计划 v1.8 审查修正）

- `0002_accounts.sql`：`accounts`（32hex 本地 id、可选 account_id/jwt_sub/email_hash、来源/状态白名单、disabled 镜像 CHECK、quota_snapshot ≤4 KiB、UTC 时间戳）、partial unique index、`account_secrets`（每字段 AEAD 密文，无明文列，FK cascade）、`audit_log`（仅固定 actor/action/target_ref/ip/时间，无 detail）。
- `app/accounts/`（无 FastAPI/HTTP/socket/请求库 import）：models/jwt/repository/service；外层 `BEGIN IMMEDIATE`、嵌套唯一 `SAVEPOINT`；构造断言 `PRAGMA foreign_keys=ON`；去重 JWT sub 只来自 access_token 本地解析；`request_manual_refresh` 仅审计并返回 `not_implemented`（零网络）；状态机冻结，同态/非法零写入。
- 只把 accounts 去重列 UNIQUE 映射为 `DuplicateAccount`，其他约束统一安全 `AccountError`；导入 V1 只映射 credentials/account_id/email/plan_type/disabled，其余字段显式丢弃且只计数。

## Phase 2 已实施（计划 v1.9 + v1.10 审查修复）

- 上限：单文件 ≤8 MiB、封套 ≤4 层、候选 ≤1000、imports 目录总容量 ≤32 MiB（均只允许调小）；超限硬错误。
- `app/imports/`：受限 extractor + CPA/Sub2API/Generic/txt/Session/Codex adapter；预览三态 `valid`/`duplicate`/`invalid`，重复只回固定 basis；`create_accounts` 整批原子、HMAC 绑定 + 确认令牌；暂存 TTL 1 小时，清理时机 = bootstrap 启动一次 + 每次 `stage` 前；确认前先删暂存明文；无 HTTP/路由/import_sessions/网络。
- 2FA、邮件凭据/访问 key 等字段一律丢弃，只计数不记录值。

## Phase 3 已实施（计划 v1.11：OAuth 本地骨架 only）

- `OAuthSettings`：仅显式 `OAUTH_*` 非秘密变量，URL 仅 https、无 fragment/userinfo；缺配置 `not_configured`、部分/非法 `invalid_config`，均禁用且不影响主启动；**无 `client_secret`**。
- `0003_oauth_sessions.sql`：只存域隔离 HMAC 与 verifier AEAD 密文，无 state/raw code/callback/token 明文列。
- `app/oauth`（无 HTTP/网络/日志）：`start` 生成 state + PKCE(S256) 并入库；`complete` 严格校验 callback URL 或绑定管理员会话的 raw code，一次性消费并清空 verifier，成功码固定 `validated_no_exchange`；**不兑换 token、不写账号/凭据、无路由**。

## Phase 4A 已实施（计划 v1.13 / v1.17：API Key 持久化 + 审计）

- `0004_api_keys.sql`：`api_keys` 只存域隔离 64hex `sealed_digest` + 12 字符展示前缀 + 受限 name + UTC 时间戳，无明文 token；同一迁移重建 `audit_log` 扩展 `api_key.create`/`api_key.revoke`，保留历史行/索引/AUTOINCREMENT。
- `app/api_keys/`（无 HTTP/网络/路由/日志）：`create` 明文只返回一次；`verify` 边界拒绝 + 恒时比较，授权结论线性化在事务/Savepoint 内一条无值变更条件写之后（`UPDATE ... WHERE id=? AND key_hash=? AND revoked_at IS NULL`），旧只读快照或条件写不命中一律 fail-closed；有效验证仅 60s 节流更新 `last_used_at`；`revoke` 幂等且首次写审计。
- 本切片不含 HTTP 路由/Bearer 中间件/上游适配器/队列/签名 URL/模型目录。**Phase 3 段落中的 `images`/`api_keys`/`import_sessions` 占位仅指截至 Phase 3；`api_keys` 已由 `0004` 在 Phase 4A 创建。**

## 测试与验证状态（真实结果）

> **v1.37 只运行 Phase 4E 定向测试，未运行全量；v1.38 未重跑（证据仍为 105/19）**；下方 750/40 与 743/39 均为 Phase 4C 历史记录，134/24 为 Phase 4D 历史定向，98/17 为 v1.36 首轮 Phase 4E 记录。

- **Phase 4E 定向结果（v1.37 复审实测；v1.36 首轮为 98/17）**：`python -m compileall -q app/admin tests/test_admin_routes.py` OK；`python -m unittest tests.test_accounts_service tests.test_admin_routes tests.test_admin_package tests.test_app` = **Ran 105 tests, OK (skipped=19)**（19 skip = 本机缺 `fastapi`/`httpx` 的 13 个管理面 TestClient 流程 + 6 个应用骨架用例；**不记作通过**）；`bash scripts/verify-phase0.sh` = `PHASE0-STATIC-CHECKS: PASS`；`git diff --check` 无输出（仅 CRLF warning）。新增覆盖：只读安全列表（排序/分页 25/超页与非法页固定错误/状态与来源筛选/掩码非全 ID/`has_quota_snapshot`）、`sqlite3` trace 证明列表 SQL 不触凭据密文表、cipher 不可访问 + `read_secret`/`secret_fields` 被 mock 抛错仍可通过、列表零审计/零 `updated_at` 变更、`AdminAccountPage` 形状校验、accounts 包无 admin/HTTP/网络 import；管理面精确 13 条装饰器白名单、删除双步与固定 `confirm`、固定重定向常量、模板无敏感字段/`|safe`/内联 JS、`jinja2` 渲染断言（不依赖 FastAPI）。v1.37 新增覆盖：`_parse_page` 真实源码矩阵（空串→1；空白/带空白/正负号/小数点/十六进制/上标/全角/阿拉伯-印度数字/超长/非 str 一律拒绝）、删除首步固定 400 的静态断言、路由与模板 action 后缀精确集合（`enable`/`disable`/`delete`）、畸形 ID 在 enable/disable/delete 与删除两步之间口径一致（400）且合法不存在仍 404、未注册 `/admin/accounts/{validid}/unexpected` 为 404，并扩展 `GET /admin/accounts` 的 6 个新增 400 查询。**HTTP TestClient 流程（认证/CSRF/滑动 cookie/双步删除/未注册 404）已写但本机缺依赖 skip，未执行、不冒充通过。**

- **Phase 4D 定向结果（v1.33 实测、v1.34/v1.35 未重跑；v1.32 的 114/22 为历史修复前快照）**：`python -m compileall -q app/api tests/test_api_routes.py` OK；`python -m unittest tests.test_api_routes tests.test_api_errors tests.test_api_auth tests.test_api_package tests.test_app tests.test_admin_routes` = **Ran 134 tests, OK (skipped=24)**（本机缺 `fastapi`/`httpx`，TestClient 流程如实 skip）；`bash scripts/verify-phase0.sh` = `PHASE0-STATIC-CHECKS: PASS`；`git diff --check` 无输出（仅 CRLF warning）。v1.32 当时另跑的 `tests.test_admin_package tests.test_admin_service tests.test_images_package tests.test_images_models` = **Ran 73 tests, OK**（0 skip）本次未重跑。
- **v1.33 收尾修复（代码事实）**：`app/api/routes.py` 的 `_read_body` 改为 `isascii()`+`isdigit()` 只接受 ASCII 十进制数字，`²`/`\xb2`、全角/阿拉伯数字、符号、空白、空串、混合与超长声明一律固定 `413 payload_too_large`（不泄露输入、不冒裸 `ValueError`），前导零仍接受；`_parse_generation_payload` 的宽捕获收窄为 `(UnicodeDecodeError, ValueError, RecursionError)`，`MemoryError`/`AttributeError` 不再被吞，`KeyboardInterrupt` 透传。`tests/test_api_routes.py` 净增 4 个用例（18 种畸形 content-length、超限/恰好等于上限、`ValueError`/`JSONDecodeError` 折叠、`MemoryError`/`AttributeError` 不吞）。
- **Phase 4D 新增覆盖**：精确 3 条 API 装饰器白名单（源码 + 脚本双重校验）；main 只 include admin+api 两个 router 且只 mount `/static`；禁止 media/health/chat/responses/anthropic/OAuth/SSE/WebSocket、不 import adapter/调用 adapter、无网络客户端/落盘/日志；`Cache-Control: no-store` + `X-Content-Type-Options: nosniff` 与固定 `error_spec`/`error_body`；固定 413 `payload_too_large` 规格；multipart 受限解析（重复 `image`/`image[]`、空 filename 归一化、无闭合 delimiter/LF-only/折行/重复头/超限 part 拒绝）；固定 `HEAD`/method 405 与未注册路径 404。
- **skip 构成（Phase 4D 新增部分）**：本机缺 `fastapi`/`httpx`，`tests.test_api_routes.ApiHttpTests` 全部 skip；新增 HTTP 流程（401/200 空 models/400/413/503/404）**未执行**，不得记作通过。
- `python -m compileall -q app tests`：OK（Phase 4C 历史）。
- `python -m unittest discover -s tests -t .`：**Ran 750 tests, OK (skipped=40)** —— Phase 4C 切片唯一一次最终全量（管理者授权），**710 个未跳过测试通过**（不得写成 750 全部通过）；该全量跨越迁移/bootstrap/共享安全/main 路由/static 脚本，是该切片的唯一最终全量例外，后续局部修复只跑定向。此前 **Ran 743 tests, OK (skipped=39)**（704 个未跳过）为 Phase 4C 局部收口前的历史基线，不代表当前基线。
  - 局部收口后定向：`python -m unittest tests.test_admin_routes tests.test_admin_package tests.test_admin_service tests.test_app` = **Ran 57 tests, OK (skipped=10)**。
  - 历史定向结果保留（Phase 4B 口径，不与本次全量相加）：`test_images_*.py` 163 OK、`test_api_*.py` 111 OK（= `app/api` 专属 55 + `test_api_keys_*.py` 56，glob 重叠）、`test_api_keys_*.py` 56 OK。
  - Phase 4C 新增覆盖：预登录 CSRF 域隔离/恒时/不落库；路由装饰器精确集合（源码与脚本双重校验）；禁止 `/v1`/media/health/chat/SSE/accountFile/网络 import（**Phase 4D 起 `/v1` 三端点已白名单，旧断言已同步改为精确集合**）；cookie `__Host-`/Secure/HttpOnly/SameSite=Lax/Path=/、session Max-Age=1800、预登录 600；滑动 cookie 只在认证成功路径重发（设置 GET、强制改密跳转、创建成功/校验错误、吊销成功），登出/改密/失败/未认证不重发，且 token 不进 HTML；登录失败不在 `_services` 上下文内开第二连接；`no-store`/`no-referrer`/`DENY` 集中设置；`main` 只 include admin router + mount `/static`（**Phase 4D 后为 admin+api 两个 router**）；模板 csrf/无 username/不显示 hash/token（新建 token 仅条件展示）。
  - skip 构成：本机缺 `cryptography`（真实 AEAD 相关）、缺 `fastapi`/`httpx` 的 TestClient 流程、POSIX-only 权限/目录/符号链接。
- `bash scripts/verify-phase0.sh`：`PHASE0-STATIC-CHECKS: PASS`（含 main 只接 admin+api 两个 router 与单个 `/static` mount、admin router 9 条与 API router 3 条装饰器精确集合、禁止 v1（仅 admin 侧）/media/health/chat/responses/anthropic/OAuth/SSE/WebSocket、API 路由不 import adapter/不落盘、docs 全关）；Phase 4C 时已用篡改副本验证新增/改方法/公开路径三种破坏都会被拒。Phase 4D 最终 `git diff --check` 无输出（仅 CRLF warning）。
- **未验证**：真实 AES-256-GCM 往返、Docker/Caddy 实跑、真实 HTTPS/浏览器 Cookie/CSRF 行为、Phase 4D 的 FastAPI/httpx 运行时 HTTP 流程（含 401/200 空 models/400/413/503/404，依赖缺失 skip）、真实 multipart 客户端上传、真实 OAuth/上游、多线程/多进程并发；POSIX 权限部分用例 skip；测试均使用构造假数据。**另：当前本机 Windows 严格生产权限下，已有 initial password 文件的真实重启路径无法验证且会 fail-closed；生产目标为 Debian/POSIX，相关行为仅通过 `allow_non_posix`/mock 测试覆盖，不提供恢复/替代路径。**

## 无法实现功能清单（v2.19，唯一基线）

- 路径：`COMPLIANCE_BOUNDARIES.md`；版本 **v2.19**（2026-11-14），与计划 v1.37、本文件同步；v2.18 把 F13 账号页扩展回填为“已实施”，v2.19 记录复审局部一致性修复与安全措辞校正（F11/F12/F13/F1/F8 事实不变）；**v2.16/v1.34 为提交前文档事实校正快照，v1.31/v2.13 为 Phase 4D 批准快照，v1.32/v2.14 与 v1.33/v2.15 为历史实施/收尾快照，v1.30/v2.12 为提交后基线快照，v1.29/v2.11 为提交前准确性快照，v1.28/v2.10 为历史最终验证快照，v1.27/v2.9 为历史实施/收口快照，v1.26/v2.8 为历史批准快照**；v2.3 保留为更早历史批准快照，v2.4–v2.7 为历史快照。
- 结构：单一清单 F1–F16，只写“编号 + 功能名称/无法实现的原因/当前占位状态”三项内容（表格 4 列）；原因列带类别前缀（安全/凭据/授权边界、项目范围/攻击面边界、框架范围、框架基础设施边界、数据保全运维边界）；无 A/B/C/D、无影响分析、无旧版受控路径、无评估前提、无绕过或实现细节。
- 覆盖：`accountFile/` 与真实凭据读取、真实凭据端到端测试、验证码/人机验证/风控规避、MFA/2FA/邮箱短信取码、浏览器自动化与环境/身份伪装、代理与出口网络规避、OAuth 参数猜测与未授权 token exchange、真实非公开图片上游 adapter/调用、聊天/Responses/Anthropic/SSE/公开 healthz（项目范围/攻击面边界）、Token 导出/明文展示、`/v1` 图片端点、媒体签名读取、管理面路由（后三类属框架范围：当前刻意不交付）、真实账号刷新/额度、外部或持久化队列与多 worker、批量删除命名卷（全部 7 具名卷）。
- 占位状态：无实现的标 `空（未实现）`；已有骨架的精确标注，例如 F8 = Protocol + `Unconfigured`、F12 = HMAC 签名验签纯函数（无路由/无 I/O，含 known-answer 测试；对外媒体 HTTP 服务仍空）、F15 = 有界 FIFO 纯内存（以上均无网络/凭据/假图/媒体/worker/线程/async/broker/持久化；头认证桥不是 middleware，签名不是媒体服务，FIFO 不是 worker），F4/F7/F14 仅状态机/本地校验/审计占位；F11 = 已实施的 partial placeholder（三条对外端点/API Key 鉴权/固定 400・413 校验/`EMPTY_CATALOG` 空 models/合法生成与编辑固定 503；已随 `14ea269` 提交；仍无真实 adapter/媒体交付/假图）；F13 = 部分实现 placeholder（单管理员认证、会话/CSRF、API Key 列表/创建/吊销与已有账号列表/筛选/启用/禁用/删除；4 条管理路由 / 白名单 13；图片/其余设置仍空；无导入/凭据编辑/读取/刷新/额度网络）。
- 当前事实：**管理面白名单路由 + 静态资源 + Phase 4D 三条对外端点（transport shell）已实现并已随 `14ea269` 提交推送**（单管理员登录/登出/改密、会话/CSRF、设置页 API Key 列表/创建一次性展示/幂等吊销、根路径安全跳转；`GET /v1/models` 空列表、生成/编辑鉴权与固定校验后固定 503）；**仍无真实上游 adapter 请求、无签名媒体路由、无图片管理页面，设置页其余项仍空**（账号页仅有账号列表/筛选/启用/禁用/删除）；不提供可用图片生成功能，无 `/media`、无图片落盘/假图。Phase 4B 的 FIFO、Adapter Protocol + `Unconfigured`、媒体签名纯函数仍无对应图片业务接入（API 路由不调用 adapter/队列）。Phase 4E（仅已有账号子集）已实施（v1.36，v1.37 复审局部一致性修复；工作树未提交；定向验证）。

## Git / ignore 状态

- 本任务**未执行** git add/commit/push；提交由主会话管理。
- 2026-11-14 Phase 4E 提交前准确性措辞小修（v1.38/v2.20）：只改 `app/admin/routes.py` 顶层文档字符串与三份文档（无行为/测试/模板/脚本/迁移改动）；文档字符串不再笼统称“不渲染任何 token/secret”，改为不渲染账号凭据类 token/secret 与明文密码、CSRF 仅作受控表单隐藏字段且不记录不落库；所有当前 Phase 4E 的“零写入/零审计”精确为 `accounts`/`account_secrets`/`audit_log` 零写入、零审计，认证成功的 `admin_sessions` 滑动不计为账号写；**未运行测试、无网络/Docker/git 操作，未访问 `accountFile/`**。
- 2026-11-14 Phase 4E 复审局部一致性修复（v1.37/v2.19，**现为提交前复审快照**）：只改 `app/admin/routes.py`（`_parse_page` 不再 `strip`、删除首步畸形本地 ID 固定 400）、`tests/test_admin_routes.py`（净增 7 例 + 6 个新增 400 查询）与三份文档；未改模板/脚本/pyproject/迁移/其他代码；未跑全量；未执行 git add/commit/push，无网络/Docker 操作，未访问或列出 `accountFile/`。
- 2026-11-14 Phase 4E 管理账号页（仅已有账号）实施（v1.36/v2.18）：改 `app/accounts/models.py`、`repository.py`、`service.py`（只读安全列表/分页/筛选）、`app/admin/routes.py`（+4 条路由、`_services` 增 `AccountService`）、`app/templates/base.html`（新增空 `nav` 块）、`app/templates/admin_settings.html`（账号入口）、`app/static/app.css`（导航/行内操作/分页/元信息），新增 `app/templates/admin_accounts.html`、`app/templates/admin_account_delete.html`；`scripts/verify-phase0.sh`（白名单 9→13 + 账号页静态断言）；`tests/test_accounts_service.py`、`tests/test_admin_routes.py`、`tests/test_admin_package.py`、`tests/test_app.py`；三份文档回填。未新增迁移，未改 pyproject/config/main/API/image/media/Docker；无账号导入、无凭据编辑/读取/解密、无刷新/额度网络/OAuth/批量/恢复/软删除；未访问 `accountFile/`；无网络/Docker/git 操作与依赖安装。
- 2026-11-14 Phase 4D 提交后基线与 Phase 4E 精确定格（v1.35/v2.17，历史记录）：只改三份文档；代码基线改为已提交推送的 `14ea269 feat: add authenticated image API shell`（HEAD 与 `origin/main` 一致），`c2ac253` 降为 Phase 4C/4D 之前的历史基线；v1.34/v2.16 的“4D 未提交”标为提交前历史快照；Phase 4E 精确为 4 条管理路由（1 GET + 3 POST）、管理白名单 9→13、安全字段白名单、双步删除确认、定向测试且不跑全量；未重跑测试，未执行 git add/commit/push 等写操作，无网络/Docker，未访问/列出 `accountFile/`。
- 2026-11-14 Phase 4D 文档事实矛盾修正（v1.34/v2.16，**现为提交前历史快照**）：只改 `IMPLEMENTATION_PLAN.md`、`COMPLIANCE_BOUNDARIES.md`、`memory.md`；校正 transport shell 的 `model` 必填（缺失/空值固定 `400 invalid_model`）、multipart 仅结构解析（MIME 白名单/真实解码不承诺）、`no-store`/`nosniff` 仅限 API router 主动生成的成功与固定错误响应；未重跑测试（沿用 134/24）；F11/F12/F13 事实不变。
- 2026-11-14 Phase 4D 收尾修复（v1.33）：仅改 `app/api/routes.py`（`Content-Length` 只接受 ASCII 十进制数字并固定 413；解析异常收窄为 `UnicodeDecodeError`/`ValueError`/`RecursionError`）、`tests/test_api_routes.py`（净增 4 例）与三份文档；未提交。
- 2026-11-14 Phase 4D 图片 API transport shell 实施（v1.32 回填）：新增 `app/api/routes.py`（仅 3 条端点）、`app/api/multipart.py`（受限内存解析）、`tests/test_api_routes.py`；小改 `app/api/errors.py`（新增固定 413 `payload_too_large`）、`app/api/__init__.py`、`app/main.py`（include api router）、`scripts/verify-phase0.sh`（admin 9 + API 3 精确白名单）、`tests/test_api_package.py`/`tests/test_api_errors.py`/`tests/test_app.py`/`tests/test_admin_routes.py`/`tests/test_admin_package.py`；回填三份文档。实际验证：compileall OK、六模块 **Ran 114 tests, OK (skipped=22)**、`verify-phase0.sh` PASS、`git diff --check` 无输出（仅 CRLF warning）；**未运行全量**，未安装依赖，未执行 Docker/网络/git add/commit/push。**未访问或列出 `accountFile/`；无迁移/config/pyproject/Docker/compose/admin 账号代码改动；无真实 adapter/网络/凭据读取/图片落盘/假图。**
- 2026-11-14 v1.31/v2.13 批准下一批两个纵切片（只改 `IMPLEMENTATION_PLAN.md`、`COMPLIANCE_BOUNDARIES.md`、`memory.md`）：Phase 4D 图片 API transport shell（三个端点、API Key 鉴权、未配置 adapter 固定 503、无 media/health/chat/SSE、无真实上游/凭据读取/假图）与 Phase 4E 管理账号页（仅已有账号列表/筛选/启用/禁用/删除、安全展示、无导入/凭据编辑/刷新、首版无迁移）；已批准默认值：队列 1/10/300 秒/5 秒、结果默认留存 30 天；F11 改为已批准未实施 partial placeholder，F13 注明账号页扩展已批准未实施，F1/F8/F12/F14 不变。**记录时均未实施；未运行测试，无代码/路由/迁移/部署改动，无网络/Docker/git 操作，未访问或列出 `accountFile/`。**
- 2026-11-14 v1.30/v2.12 提交后基线校正（只改 `IMPLEMENTATION_PLAN.md`、`COMPLIANCE_BOUNDARIES.md`、`memory.md`）：Phase 4C 后台纵切片已提交并推送（`c2ac253 feat: add secure admin API key management`，HEAD 与 `origin/main` 一致），三份文档以此为当前基线；v1.29/v2.11 明确为**提交前准确性快照**；F1–F16、管理白名单路由、`Ran 750 tests, OK (skipped=40)` 等事实不变。**无代码/测试/配置变化；未运行测试，无网络/Docker 操作，未执行 git add/commit/push，未访问或列出 `accountFile/`。**
- 2026-11-14 v1.29/v2.11 提交前准确性小修（**历史提交前快照；当时基线为 v1.30/v2.12**；只改 `app/admin/__init__.py` 文档字符串与 `IMPLEMENTATION_PLAN.md`、`COMPLIANCE_BOUNDARIES.md`、`memory.md`）：①包说明修正为核心服务无 HTTP、`routes.py` 是唯一精确白名单管理路由模块，无网络/上游/账号凭据读取仍成立；②删除无精确命令来源的 admin 聚合测试数字，只保留最终全量 `Ran 750 tests, OK (skipped=40)` 与定向 `python -m unittest tests.test_admin_routes tests.test_admin_package tests.test_admin_service tests.test_app` = `Ran 57 tests, OK (skipped=10)`；③记录本机 Windows 严格生产权限下已有 initial password 文件的真实重启路径无法验证且会 fail-closed（生产目标 Debian/POSIX，测试仅 `allow_non_posix`/mock 覆盖，不提供恢复/替代路径）；④F1–F16 事实不变，不新增替代方案/人工路径/重评路线；v1.28/v2.10 降为历史最终验证快照。**本次未运行测试、无网络/Docker/git 操作，未访问或列出 `accountFile/`。**
- 2026-11-14 v1.28/v2.10 最终文档事实同步（**历史最终验证快照**；只改 `IMPLEMENTATION_PLAN.md`、`COMPLIANCE_BOUNDARIES.md`、`memory.md`）：记录本切片唯一一次最终全量 `Ran 750 tests, OK (skipped=40)`（710 个未跳过通过）、compileall OK、`verify-phase0.sh` PASS、`git diff --check` 无输出（仅 CRLF warning）；743/39 降为局部收口前历史基线；**本次纯文档未运行测试，无代码/测试/迁移/部署改动，无网络/Docker/git 操作，未访问或列出 `accountFile/`。**
- 2026-11-14 Phase 4C 局部收口（会话滑动 + 连接卫生 + 脚本源码级白名单；只改 `app/admin/routes.py`、`scripts/verify-phase0.sh`、`tests/test_admin_routes.py`、`tests/test_admin_package.py` 与三份文档中相关文案）：①会话 cookie 只在 `AdminService` 认证成功且不清 cookie 的响应上重发（同一 `__Host-admin_session`、Max-Age=1800），绝对 12 小时仍由 DB 拒绝；②登录失败改为离开第一层 `_services` 后才渲染 400 错误登录页，不再持连接开第二连接；③`verify-phase0.sh` 新增 admin router 源码级禁用公共路由扫描 + 9 条装饰器路径/方法精确集合（`/static` 明确是 main mount）。实际验证：`compileall` OK、`python -m unittest tests.test_admin_routes tests.test_admin_package tests.test_admin_service tests.test_app` = **Ran 57 tests, OK (skipped=10)**、`verify-phase0.sh` PASS、`git diff --check` 无输出；本机缺 fastapi/httpx，新增的 TestClient 滑动/400 断言仍未执行。**未访问/列出 `accountFile/`，未安装依赖，未执行 Docker/网络/git 操作。**
- 2026-11-14 Phase 4C HTTP/UI 接线实施（计划 v1.26 回填 / 清单 v2.8 回填；**历史记录，当前事实以 v1.38/v2.20 为准**）：新增 `app/admin/routes.py` 与 4 个模板、必要 CSS；`app/main.py` 只接 admin router + `/static`；`verify-phase0.sh` 精确白名单；新增/更新管理路由与包边界测试。实际验证：compileall OK、全量 **Ran 743 tests, OK (skipped=39)**、verify-phase0 PASS；缺 fastapi/httpx 的 3 个 TestClient 流程测试 skip，真实 HTTPS/浏览器/Docker 未验证。**未访问/列出 `accountFile/`，未安装依赖，未执行 Docker/网络。**
- 2026-11-14 Phase 4C 批准定格（计划 v1.26 / 清单 v2.8 / memory 同步；**历史批准快照，当前事实以 v1.38/v2.20 为准**）：§6.1 精确化单管理员/密码/会话/CSRF/退避；§13 新增 Phase 4C 路由白名单与验收预案；§11 新增 `0005` 两表；§14.1 新增第 18–20 条；F13 改 `已批准、未实施`（目标：仅单管理员认证与 API Key 管理）。**未改代码/测试/路由/迁移/部署，未访问/列出 `accountFile/`，未运行 Docker/网络/测试。**
- 2026-11-14 最终文档口径校正（计划 v1.25 / 清单 v2.7 / memory 同步；只改三份文档）：①当前状态全量测试统一为命令输出语义 `Ran 648 tests, OK (skipped=31)`（617 个未跳过测试通过），api 111 / images 163 / api_keys 56 为 0 skip 定向结果保留；②清单 F9/F11/F13 抽象化为功能名与状态，删除 endpoint 前缀、公开探测名与模板文件名，F 条目数量与原因/占位事实不变；③v1.24/v2.6 保留为历史快照；**无**代码/路由/依赖/迁移改动，未访问 `accountFile/`，未运行网络/Docker。
- 2026-11-14 文档精确化（计划 v1.24 / 清单 v2.6 / memory 同步；只改三份文档）：①按清单自身“无 endpoint/request header 细节”声明抽象化（具体媒体路径→“受限媒体路径语法”；请求头字面量→“固定凭据头解析 + 鸭子类型 `verify` 认证桥，不 import 具体服务类”），F8/F12/F15 占位事实不削弱；②§12/§5.3/§5.4 与内部 DTO 对齐（prompt ≤4000、单个 bytes 输入 ≤8 MiB、结构性 ≤16；HTTP multipart/MIME 解码与公开请求体语义仍未实现），签名纯函数已实现但媒体路由/DB/storage/对外交付仍空，不宣称 public API 可用；③数字按 glob 重叠口径（api 111 = app/api 55 + api_keys 56）；④Phase 4A 限定“切片当时”，修复 blockquote 空行；⑤只读探测确认 `jinja2` 已安装 3.1.6，删去“缺 jinja2”表述；**未**改 Python/SQL/测试/部署，未访问 `accountFile/`，未运行网络/Docker。
- 2026-11-14 Phase 4B 最终文档事实同步（计划 v1.23 / 清单 v2.5 / memory 同步；历史快照，数字口径已被 v1.24/v1.25 校正）：只改三份文档，确认 Phase 4B 为已实施纯内部框架（头认证桥不是 middleware、签名不是媒体服务、FIFO 不是 worker）；记录最终真实数字全量 **Ran 648 tests, OK (skipped=31)**、api **111 OK**、images **163 OK**、api_keys **56 OK**、verify-phase0 PASS，新模块 unittest 无 skip；`Retry-After` 按代码精确（内部 ErrorSpec 默认 1 秒、`queue_full` 可 1..3600，无 HTTP 路由不作对外承诺）；v1.22/v2.4 测试数字降为历史快照；**未**改 Python/SQL/测试/部署，未访问 `accountFile/`，未运行网络/Docker。
- 2026-11-14 Phase 4B 文档回填（计划 v1.22 / 清单 v2.4 / memory 同步；旧测试数字 625/152/99 已为历史快照）：只改三份文档，回填已实际完成的 `app/api`（固定错误规格 + 头解析 + 服务认证桥）与 `app/images`（DTO/空 catalog、Adapter Protocol + `Unconfigured`、HMAC 签名纯函数、纯同步内存 FIFO）；记录全量 **Ran 625 tests, OK (skipped=31)**、images **152 OK**、verify-phase0 PASS；明确无 HTTP 路由、`app/main.py` 与 `verify-phase0.sh` 未改、`pyproject.toml` 仅新增两包；**未**改 Python/SQL/部署，未访问 `accountFile/`，未运行网络/Docker。
- 2026-11-14 文档基线升级（计划 v1.21 / 清单 v2.3 / memory 同步；历史批准快照，当时尚未实施，已由 v1.22/v1.23 回填，当前以 v1.38/v2.20 为准）：批准 Phase 4B 纯内部框架层（无 HTTP 路由），只改三份文档；明确当时代码尚未实施、F8/F12/F15 待实施后才改为准确 placeholder；**未**改 Python/SQL/测试/部署，未读取/列出/访问 `accountFile/`，未运行网络/Docker，未运行新测试。
- 2026-11-14 文档措辞精确化（计划 v1.20 / 清单 v2.2 / memory 同步）：只改 `COMPLIANCE_BOUNDARIES.md`、`IMPLEMENTATION_PLAN.md`、`memory.md`；清单结构说明统一为“编号 + 功能名称/原因/当前占位状态（表格 4 列）”，Phase 3 占位限定为“截至 Phase 3”；**未**改代码/测试/迁移/部署，未读取/列出/访问 `accountFile/`，未运行 Docker。
- 2026-11-14 文档修正（计划 v1.19 / 清单 v2.1 / memory 同步）：只改 `COMPLIANCE_BOUNDARIES.md`、`IMPLEMENTATION_PLAN.md`、`memory.md`；**未**改代码/测试/迁移/部署，未读取/列出/访问 `accountFile/`，未运行 Docker。
- Phase 0–4A 已在 `b7851c3 feat: add API key security foundation` 提交并推送；Phase 4B 已在 `3f99a46 feat: add internal image framework contracts` 提交（含 `app/api`、`app/images`、新增测试、`pyproject.toml` 两包）；Phase 4C 核心与 HTTP/UI 接线已实施，并随 `c2ac253` 提交并推送。均未读取/访问 `accountFile/`。

## 阻塞与待办

- 本机 `python -c` 只读探测（2026-11-14）：`jinja2` **已安装 3.1.6**；仍缺 fastapi/uvicorn/cryptography/httpx/pytest，且禁止联网安装；真实 AES-GCM、管理面 TestClient 完整流程、POSIX 权限用例仍 skip。
- Docker 在当前机器不可用，镜像未构建/未运行；Caddy 未实跑。
- 后续待办（v1.35 起：先完成已批准普通功能，再做框架槽位与文档一致性）：
  - **Phase 4D 已实施并已随 `14ea269` 提交推送（v1.33 定向复验，v1.34/v1.35 未重跑）**：未运行全量；该切片的最终全量未获授权也不必要（未跨迁移/启动边界）。后续局部修复继续只跑定向测试；
  - **Phase 4E 已实施（v1.36，v1.37 复审局部一致性修复，工作树未提交；定向验证现值 105/19，首轮 98/17）**：4 条管理路由、白名单 13、只读安全列表（掩码/筛选/固定 25 页）、启用/禁用复用 `AccountService`、删除同一 POST 路径双步确认；无导入/凭据编辑/读取/刷新/额度网络，不批量/不恢复，无迁移；**未跑全量**。后续局部修复继续只跑定向测试；该切片的提交由主会话决定。媒体/图片库的签名 URL 有效期、磁盘水位、清理频率仍需后续**单独定格**；不写替代方案、人工路径或重评路线；
  - 在计划 Phase 4–7 内补齐仍为空的其他接口/错误/队列/适配器槽位定义（仅结构/占位，不实现真实上游）；
  - 保持 `COMPLIANCE_BOUNDARIES.md`、`IMPLEMENTATION_PLAN.md`、`memory.md` 版本与互链一致；
  - 静态核对：无新增真实凭据路径、无验证/风控/浏览器自动化、无代理/环境规避、无未鉴权端点；
  - 已有骨架的占位状态变化时同步三份文档并经 Master 确认。
- **不规划**：真实上游 adapter/真实凭据接入、真实 token exchange、验证码/MFA/取码自动化、浏览器自动化、代理/出口 IP 规避、验证自动化，以及任何绕开 F1–F16 边界的功能。
