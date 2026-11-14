# 项目记忆 — chatgpt2api-lite

最后更新：2026-11-14 · **文档基线 v1.25**：`IMPLEMENTATION_PLAN.md` 升 v1.25（最终文档口径校正：全量测试统一为 `Ran 648 tests, OK (skipped=31)`，617 个未跳过测试通过；历史条目标注为历史快照），`COMPLIANCE_BOUNDARIES.md` 升 **v2.7**（按自身“不含 endpoint/header 细节”承诺抽象化 F9/F11/F13 的 endpoint 前缀、公开探测名与模板文件名，F 条目数量与原因/占位事实不变）。v1.24/v2.6 降为历史快照（当前以 v1.25/v2.7 为准）。

代码基线：Phase 0–4A 已在 `b7851c3 feat: add API key security foundation` 提交并推送；Phase 4B 纯内部框架模块（`app/api`、`app/images`、新增测试、`pyproject.toml` 两包）**待本次统一提交**。**无业务 HTTP 路由、无网络适配器、无上游请求、无迁移**；`app/main.py` 与 `scripts/verify-phase0.sh` 未改。

## 目标（Master，2026-11-14 起）

- 最终目的是搭建**安全、可审查、可扩展、空缺明确的框架**，不是交付可运行的全功能产品。
- 当前只有框架基础有效；**不提供可用的图片生成/编辑服务**：`/v1`、媒体签名读取、管理面 HTTP 路由均未实现。
- 所有真正依赖受限上游、真实凭据或自动化验证的能力保持**未实现/占位**；不提供任何绕开边界的实现方式，也不声称未来一定实现。
- 无法实现功能清单是安全/合规边界的**唯一基线**：只写“编号 + 功能名称/无法实现的原因/当前占位状态”三项内容（表格 4 列）；不写其他实现路径、路线或评估前提。
- 修改清单须同步本文件与实施计划，并经 Master 确认。

## 决定（v1.4 冻结 + v1.5/v1.6 加固 + v1.7–v1.17 阶段实现 + v1.18 框架基线 + v1.19 文档修正 + v1.21 Phase 4B 批准 + v1.22 Phase 4B 内部框架层回填 + v1.23 最终事实同步 + v1.24 文档精确化 + v1.25 文档口径校正）

- 栈：Python 3.12（`python:3.12-slim-bookworm`）+ FastAPI/Uvicorn **单 worker**；Jinja2 服务端模板 + 原生 JS/CSS，无 Node/React。
- DB：标准库 `sqlite3`，WAL、`foreign_keys=ON`、`busy_timeout=5000`；forward-only SQL 迁移（`app/migrations/NNNN_name.sql` + `schema_migrations`，每个迁移单事务并记录版本）；只读连接 URI 由 `Path.as_uri()` 生成并加 `?mode=ro`。
- 加密：AES-256-GCM，12 字节随机 nonce，带 `key_version`，AAD 绑定 field/record_type/record_id/key_version；密钥 32 字节，`field-encryption.key` / `media-signing.key` 仅不存在时生成；`EncryptedField` 强制 nonce/ciphertext 为 bytes；`key_version` 只接受真正 `int`。**仅单 `key_version=1`，无 keyring/轮换**。
- `FieldCipher.sealed_digest(value, label)`：先用 AES 主密钥按独立域标签派生 HMAC-SHA256 子密钥，再做域隔离 HMAC（64 hex，确定性）；不直接以主密钥作最终摘要 key。`app/security/aead.py` 延迟导入 `cryptography`，bootstrap 在密钥校验后、打开 DB 前用无副作用探测 fail-fast。
- 密钥权限：POSIX 生产只接受 **`0400` + 属主 = app 运行 UID**；`0440`/组读/`0644` 一律拒绝。`allow_non_posix=True` 仅供本机 fake-data 单测，`app/main.py` 绝不传。entrypoint 只把密钥目录既有文件元数据归一化为 app UID + `0400`，**绝不改内容**。
- 部署：Caddy 2.8.4-alpine 只做 TLS/反代；app 不发布宿主端口；app 接入 `internal` + **`egress`（非 internal，仅出站、只连 app、无入口、无代理）**；Caddy 只接 `edge`+`internal`。Dockerfile 保留单 worker + `--proxy-headers`，不设 `--forwarded-allow-ips "*"`。
- 资源上限：`MAX_BODY_BYTES`（Caddy/app 一致）+ `RESULT_MAX_BYTES`（默认 8388608）。
- 就绪检查：容器内 exec `python -m app.readiness`，不监听 HTTP、不生成密钥、不写业务记录/表；只读 WAL 打开可能产生自身 `-wal`/`-shm`。
- 对外仍不提供 `/healthz`、`/docs`、`/redoc`、`/openapi.json`；**Phase 0–4B 均未注册任何业务 HTTP 路由**（Phase 4B 只有纯错误规格/头解析契约，无路由装饰器、无 `APIRouter`/`include_router`）。
- 基础设施边界：不引入 Redis/Celery/RabbitMQ 等 broker、外部队列或持久化任务队列，固定单 worker；内存 FIFO 已实现为**纯内存同步 placeholder**（无 worker/线程/async/broker/持久化，见 Phase 4B）；绝不执行 `down -v`/`volume prune`/`system prune --volumes`。
- 去重顺序固定 account ID → JWT `sub`（仅从 access_token 本地无验签解析）→ 规范化 email HMAC；**access token 永不作主键/持久/去重键**。

## Phase 4B 已实施（v1.23 回填 / v1.24 精确化 / v1.25 口径校正：纯内部框架，无 HTTP 路由）

以下只记录当前源树**实际存在**的模块与语义；无路由、无网络、无 DB、无凭据读取、无迁移：

- `app/api/errors.py`：固定错误规格表（status/type/message/param 全常量，未知/非法 code 安全回退 `internal_error`，仅 `queue_full` 带固定 `retry_after`（缺省 1 秒，可安全配置 1..3600），`repr` 不含消息/参数）；`app/api/auth.py`：`Authorization: Bearer` / `x-api-key` 头解析（大小写无关、重复头一致才接受、双头不一致拒绝、可见 ASCII ≤512B；接受直接值对象，恶意 `Iterable` fail-closed）与 `authenticate` 服务认证桥（鸭子类型调用 `service.verify`，异常折叠为固定 `authentication_failed`，不记录 token）；无 FastAPI 路由/DI/HTTP 响应对象，**不是 HTTP middleware**。
- `app/images/models.py` + `catalog.py`：validated 生成/编辑 DTO 与固定错误码（prompt ≤4000、`n`≤4、编辑图 ≤16、单图 ≤8 MiB、拒绝 `stream=true`）；`EMPTY_CATALOG` 为默认空目录且**无默认模型**，模型条目必须显式声明尺寸/默认响应格式；不含真实模型名/上游请求/凭据读取/图片生成。
- `app/images/adapter.py`：`UpstreamImageAdapter` Protocol + 唯一生产占位 `UnconfiguredImageAdapter`（固定抛 `UpstreamNotConfigured`/`upstream_not_configured`）；无网络 import、无凭据读取；fake 仅限 test 文件，生产包不输出假图。
- `app/images/signing.py`：严格 HMAC-SHA256 签名/验签纯函数（32B key、版本标签、32hex 图片 ID、`/media/images/` 路径约束、`exp` 上限与解析同源、恒时比较、先验签再判到期；含硬编码 known-answer 测试）；无 `/media` 路由、无文件/网络 I/O、无 DB、无媒体记录，**不是媒体服务**。
- `app/images/queue.py`：纯标准库**同步**内存有界 FIFO（容量 1–10000、全局并发 1–4、账号并发固定 1、`queued/running/cancel_requested/…` 状态、取消/过期/`queue_full` 回压、到期与槽位释放语义、可注入 clock、payload 不进快照/错误/`repr`）；无后台线程/async/任务循环/定时器/broker/持久化/HTTP/DB/凭据读取，**不是 worker**。

明确不变（已核对）：无 `/v1`、`/media`、`/admin` 路由；`app/main.py` 与 `scripts/verify-phase0.sh` 未改；不引入真实上游 adapter/网络/真实凭据读取/验证自动化；无迁移、不建 `images`/`import_sessions` 表；`pyproject.toml` 仅新增 `app.api`/`app.images` 两包；无 Redis/Celery/broker/multiworker，无 worker 线程/async；不实现 runtime fake 结果。

已执行验收：新增包边界测试禁止 `httpx`/`requests`/`socket`/`urllib`/`fastapi`/`APIRouter`/`accountFile`/浏览器/代理关键词；fake-only 单测覆盖固定错误/头解析（含直接值对象与恶意 `Iterable` fail-closed）、DTO 边界、FIFO 顺序/容量/账号锁/取消/过期/回压、`Unconfigured` 固定错误、签名往返/篡改/过期/路径穿越与硬编码 known-answer；全量 `python -m unittest discover -s tests -t .` = **Ran 648 tests, OK (skipped=31)**（617 个未跳过测试通过）；新增模块 glob 口径（禁止相加）：`test_api_*.py` = **111 OK** = Phase 4B `app/api` 专属 **55 OK**（auth 28 + errors 21 + package 6）+ `test_api_keys_*.py` **56 OK**（同批用例被两个 glob 同时匹配，存在重叠）；`test_images_*.py` = **163 OK**（均 **0 skip**）。

边界清单（v2.7 已生效）：F8 = Protocol + `Unconfigured` placeholder；F12 = HMAC 签名验签纯函数 placeholder；F15 = 有界 FIFO 纯内存 placeholder；F11/F13 仍 `空（未实现）`且明确无 routes；不写替代方案/人工流程/重新评估。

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

- `python -m compileall -q app tests`：OK。
- `python -m unittest discover -s tests -t .`：**Ran 648 tests, OK (skipped=31)**（0 failures/errors；617 个未跳过测试通过）。
  - `python -m unittest discover -s tests -t . -p "test_images_*.py"`：**163 tests OK**（0 skip）。
  - `python -m unittest discover -s tests -t . -p "test_api_*.py"`：**111 tests OK**（0 skip），= Phase 4B `app/api` 专属 **55** + `test_api_keys_*.py` **56**（glob 重叠，不可相加）。
  - `python -m unittest discover -s tests -t . -p "test_api_keys_*.py"`：**56 tests OK**（0 skip）。
  - Phase 4A/4A-加固 fake-only 测试覆盖迁移链、创建/验证/吊销、节流、固定错误码、repr/异常/审计不泄密、嵌套 SAVEPOINT、锁竞争 fail-closed、旧只读快照 fail-closed、条件写未命中 fail-closed；无 sleep/线程/时序依赖。
  - Phase 1–3 测试覆盖迁移、账户加密边界（假密码器）、导入解析/预览/确认/暂存、OAuth 配置/解析/一次性消费/purge；包边界测试确认无 HTTP/网络/路由/日志/动态导入。
  - skip 构成：本机缺 `cryptography`（真实 AEAD 相关）、缺 `fastapi`/`httpx` 的 TestClient、POSIX-only 权限/目录/符号链接。
- `bash scripts/verify-phase0.sh`：`PHASE0-STATIC-CHECKS: PASS`。
- 上述结果来自 Phase 4B 切片实测（2026-11-14，v1.25 复核）：全量 Ran 648 tests, OK (skipped=31)（617 个未跳过测试通过）、api 111 OK（= app/api 专属 55 + api_keys 56，重叠）、images 163 OK、api_keys 56 OK、`verify-phase0.sh` PASS；本次新模块 unittest 无 skip，skip 均来自既有依赖缺失/仅 POSIX 用例。
- **未实测**：真实 AES-256-GCM 往返、Docker/Caddy 实跑、FastAPI TestClient、真实 OAuth/上游、多线程/多进程并发；测试均使用构造假数据。

## 无法实现功能清单（v2.7，唯一基线）

- 路径：`COMPLIANCE_BOUNDARIES.md`；版本 **v2.7**（2026-11-14），与计划 v1.25、本文件同步；v2.3 保留为历史批准快照，v2.4/v2.5/v2.6 为历史快照。
- 结构：单一清单 F1–F16，只写“编号 + 功能名称/无法实现的原因/当前占位状态”三项内容（表格 4 列）；原因列带类别前缀（安全/凭据/授权边界、项目范围/攻击面边界、框架范围、框架基础设施边界、数据保全运维边界）；无 A/B/C/D、无影响分析、无旧版受控路径、无评估前提、无绕过或实现细节。
- 覆盖：`accountFile/` 与真实凭据读取、真实凭据端到端测试、验证码/人机验证/风控规避、MFA/2FA/邮箱短信取码、浏览器自动化与环境/身份伪装、代理与出口网络规避、OAuth 参数猜测与未授权 token exchange、真实非公开图片上游 adapter/调用、聊天/Responses/Anthropic/SSE/公开 healthz（项目范围/攻击面边界）、Token 导出/明文展示、`/v1` 图片端点、媒体签名读取、管理面路由（后三类属框架范围：当前刻意不交付）、真实账号刷新/额度、外部或持久化队列与多 worker、批量删除命名卷（全部 7 具名卷）。
- 占位状态：无实现的标 `空（未实现）`；已有骨架的精确标注，例如 F8 = Protocol + `Unconfigured`、F12 = HMAC 签名验签纯函数（无路由/无 I/O，含 known-answer 测试）、F15 = 有界 FIFO 纯内存（均无网络/凭据/假图/route/DB/media/worker/线程/async/broker/持久化；头认证桥不是 middleware，签名不是媒体服务，FIFO 不是 worker），F4/F7/F14 仅状态机/本地校验/审计占位。
- 当前事实：**无业务 HTTP 路由、无上游 adapter 请求、无签名媒体路由、无管理面渲染/会话**；不提供可用图片生成功能。Phase 4B 已实施 `app/api`、`app/images`、纯内存 FIFO、Adapter Protocol + `Unconfigured`、媒体签名纯函数（纯内部契约），但仍无 HTTP 接入、无网络/DB/凭据读取/真实 adapter。

## Git / ignore 状态

- 本任务**未执行** git add/commit/push；提交由主会话管理。
- 2026-11-14 最终文档口径校正（计划 v1.25 / 清单 v2.7 / memory 同步；只改三份文档）：①当前状态全量测试统一为命令输出语义 `Ran 648 tests, OK (skipped=31)`（617 个未跳过测试通过），api 111 / images 163 / api_keys 56 为 0 skip 定向结果保留；②清单 F9/F11/F13 抽象化为功能名与状态，删除 endpoint 前缀、公开探测名与模板文件名，F 条目数量与原因/占位事实不变；③v1.24/v2.6 保留为历史快照；**无**代码/路由/依赖/迁移改动，未访问 `accountFile/`，未运行网络/Docker。
- 2026-11-14 文档精确化（计划 v1.24 / 清单 v2.6 / memory 同步；只改三份文档）：①按清单自身“无 endpoint/request header 细节”声明抽象化（具体媒体路径→“受限媒体路径语法”；请求头字面量→“固定凭据头解析 + 鸭子类型 `verify` 认证桥，不 import 具体服务类”），F8/F12/F15 占位事实不削弱；②§12/§5.3/§5.4 与内部 DTO 对齐（prompt ≤4000、单个 bytes 输入 ≤8 MiB、结构性 ≤16；HTTP multipart/MIME 解码与公开请求体语义仍未实现），签名纯函数已实现但媒体路由/DB/storage/对外交付仍空，不宣称 public API 可用；③数字按 glob 重叠口径（api 111 = app/api 55 + api_keys 56）；④Phase 4A 限定“切片当时”，修复 blockquote 空行；⑤只读探测确认 `jinja2` 已安装 3.1.6，删去“缺 jinja2”表述；**未**改 Python/SQL/测试/部署，未访问 `accountFile/`，未运行网络/Docker。
- 2026-11-14 Phase 4B 最终文档事实同步（计划 v1.23 / 清单 v2.5 / memory 同步；历史快照，数字口径已被 v1.24/v1.25 校正）：只改三份文档，确认 Phase 4B 为已实施纯内部框架（头认证桥不是 middleware、签名不是媒体服务、FIFO 不是 worker）；记录最终真实数字全量 **Ran 648 tests, OK (skipped=31)**、api **111 OK**、images **163 OK**、api_keys **56 OK**、verify-phase0 PASS，新模块 unittest 无 skip；`Retry-After` 按代码精确（内部 ErrorSpec 默认 1 秒、`queue_full` 可 1..3600，无 HTTP 路由不作对外承诺）；v1.22/v2.4 测试数字降为历史快照；**未**改 Python/SQL/测试/部署，未访问 `accountFile/`，未运行网络/Docker。
- 2026-11-14 Phase 4B 文档回填（计划 v1.22 / 清单 v2.4 / memory 同步；旧测试数字 625/152/99 已为历史快照）：只改三份文档，回填已实际完成的 `app/api`（固定错误规格 + 头解析 + 服务认证桥）与 `app/images`（DTO/空 catalog、Adapter Protocol + `Unconfigured`、HMAC 签名纯函数、纯同步内存 FIFO）；记录全量 **Ran 625 tests, OK (skipped=31)**、images **152 OK**、verify-phase0 PASS；明确无 HTTP 路由、`app/main.py` 与 `verify-phase0.sh` 未改、`pyproject.toml` 仅新增两包；**未**改 Python/SQL/部署，未访问 `accountFile/`，未运行网络/Docker。
- 2026-11-14 文档基线升级（计划 v1.21 / 清单 v2.3 / memory 同步；历史批准快照，当时尚未实施，已由 v1.22/v1.23 回填，当前以 v1.25/v2.7 为准）：批准 Phase 4B 纯内部框架层（无 HTTP 路由），只改三份文档；明确当时代码尚未实施、F8/F12/F15 待实施后才改为准确 placeholder；**未**改 Python/SQL/测试/部署，未读取/列出/访问 `accountFile/`，未运行网络/Docker，未运行新测试。
- 2026-11-14 文档措辞精确化（计划 v1.20 / 清单 v2.2 / memory 同步）：只改 `COMPLIANCE_BOUNDARIES.md`、`IMPLEMENTATION_PLAN.md`、`memory.md`；清单结构说明统一为“编号 + 功能名称/原因/当前占位状态（表格 4 列）”，Phase 3 占位限定为“截至 Phase 3”；**未**改代码/测试/迁移/部署，未读取/列出/访问 `accountFile/`，未运行 Docker。
- 2026-11-14 文档修正（计划 v1.19 / 清单 v2.1 / memory 同步）：只改 `COMPLIANCE_BOUNDARIES.md`、`IMPLEMENTATION_PLAN.md`、`memory.md`；**未**改代码/测试/迁移/部署，未读取/列出/访问 `accountFile/`，未运行 Docker。
- Phase 0–4A 已在 `b7851c3 feat: add API key security foundation` 提交并推送；Phase 4B（`app/api`、`app/images`、新增测试、`pyproject.toml` 两包）**待本次统一提交**；均未读取/访问 `accountFile/`。

## 阻塞与待办

- 本机 `python -c` 只读探测（2026-11-14）：`jinja2` **已安装 3.1.6**（此前“缺 jinja2”表述已删除）；仍缺 fastapi/uvicorn/cryptography/httpx/pytest，且禁止联网安装；真实 AES-GCM、TestClient、POSIX 权限用例仍 skip。
- Docker 在当前机器不可用，镜像未构建/未运行；Caddy 未实跑。
- 后续待办仅限**其他纯框架槽位与文档一致性**：
  - 在计划 Phase 4–7 内补齐仍为空的其他接口/错误/队列/适配器槽位定义（仅结构/占位，不实现真实上游）；
  - 保持 `COMPLIANCE_BOUNDARIES.md`、`IMPLEMENTATION_PLAN.md`、`memory.md` 版本与互链一致；
  - 静态核对：无新增真实凭据路径、无验证/风控/浏览器自动化、无代理/环境规避、无未鉴权端点；
  - 已有骨架的占位状态变化时同步三份文档并经 Master 确认。
- **不规划**：真实上游 adapter/真实凭据接入、真实 token exchange、验证码/MFA/取码自动化、浏览器自动化、代理/出口 IP 规避、验证自动化，以及任何绕开 F1–F16 边界的功能。
