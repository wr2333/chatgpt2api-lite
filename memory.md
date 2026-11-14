# 项目记忆 — chatgpt2api-lite

最后更新：2026-11-14 · **文档基线 v1.20**：`IMPLEMENTATION_PLAN.md` 升 v1.20（文档措辞精确化），`COMPLIANCE_BOUNDARIES.md` 升 **v2.2**（单一“无法实现功能清单（框架基线）”，F1–F16，编号 + 功能名称/原因/当前占位三项，表格 4 列，原因列带类别前缀）。本次**只改三份文档**，业务代码未变。

代码基线：Phase 0–4A / API Key 已在 `b7851c3 feat: add API key security foundation` 提交并推送（HEAD = `origin/main`）；当前仅本次三份文档改动未提交；**无业务 HTTP 路由、无网络适配器、无上游请求**。

## 目标（Master，2026-11-14 起）

- 最终目的是搭建**安全、可审查、可扩展、空缺明确的框架**，不是交付可运行的全功能产品。
- 当前只有框架基础有效；**不提供可用的图片生成/编辑服务**：`/v1`、媒体签名读取、管理面 HTTP 路由均未实现。
- 所有真正依赖受限上游、真实凭据或自动化验证的能力保持**未实现/占位**；不提供任何绕开边界的实现方式，也不声称未来一定实现。
- 无法实现功能清单是安全/合规边界的**唯一基线**：只写“编号 + 功能名称/无法实现的原因/当前占位状态”三项内容（表格 4 列）；不写其他实现路径、路线或评估前提。
- 修改清单须同步本文件与实施计划，并经 Master 确认。

## 决定（v1.4 冻结 + v1.5/v1.6 加固 + v1.7–v1.17 阶段实现 + v1.18 框架基线 + v1.19 文档修正）

- 栈：Python 3.12（`python:3.12-slim-bookworm`）+ FastAPI/Uvicorn **单 worker**；Jinja2 服务端模板 + 原生 JS/CSS，无 Node/React。
- DB：标准库 `sqlite3`，WAL、`foreign_keys=ON`、`busy_timeout=5000`；forward-only SQL 迁移（`app/migrations/NNNN_name.sql` + `schema_migrations`，每个迁移单事务并记录版本）；只读连接 URI 由 `Path.as_uri()` 生成并加 `?mode=ro`。
- 加密：AES-256-GCM，12 字节随机 nonce，带 `key_version`，AAD 绑定 field/record_type/record_id/key_version；密钥 32 字节，`field-encryption.key` / `media-signing.key` 仅不存在时生成；`EncryptedField` 强制 nonce/ciphertext 为 bytes；`key_version` 只接受真正 `int`。**仅单 `key_version=1`，无 keyring/轮换**。
- `FieldCipher.sealed_digest(value, label)`：先用 AES 主密钥按独立域标签派生 HMAC-SHA256 子密钥，再做域隔离 HMAC（64 hex，确定性）；不直接以主密钥作最终摘要 key。`app/security/aead.py` 延迟导入 `cryptography`，bootstrap 在密钥校验后、打开 DB 前用无副作用探测 fail-fast。
- 密钥权限：POSIX 生产只接受 **`0400` + 属主 = app 运行 UID**；`0440`/组读/`0644` 一律拒绝。`allow_non_posix=True` 仅供本机 fake-data 单测，`app/main.py` 绝不传。entrypoint 只把密钥目录既有文件元数据归一化为 app UID + `0400`，**绝不改内容**。
- 部署：Caddy 2.8.4-alpine 只做 TLS/反代；app 不发布宿主端口；app 接入 `internal` + **`egress`（非 internal，仅出站、只连 app、无入口、无代理）**；Caddy 只接 `edge`+`internal`。Dockerfile 保留单 worker + `--proxy-headers`，不设 `--forwarded-allow-ips "*"`。
- 资源上限：`MAX_BODY_BYTES`（Caddy/app 一致）+ `RESULT_MAX_BYTES`（默认 8388608）。
- 就绪检查：容器内 exec `python -m app.readiness`，不监听 HTTP、不生成密钥、不写业务记录/表；只读 WAL 打开可能产生自身 `-wal`/`-shm`。
- 对外仍不提供 `/healthz`、`/docs`、`/redoc`、`/openapi.json`；**Phase 0–4A 均未注册任何业务 HTTP 路由**（无路由装饰器、无 `APIRouter`/`include_router`）。
- 基础设施边界：不引入 Redis/Celery/RabbitMQ 等 broker、外部队列或持久化任务队列，固定单 worker；**内存 FIFO 本身也未实现**；绝不执行 `down -v`/`volume prune`/`system prune --volumes`。
- 去重顺序固定 account ID → JWT `sub`（仅从 access_token 本地无验签解析）→ 规范化 email HMAC；**access token 永不作主键/持久/去重键**。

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
- `python -m unittest discover -s tests -t .`：**430 tests OK，31 skipped**（0 failures/errors）。
  - `python -m unittest discover -s tests -t . -p "test_api_keys_*.py"`：**56 tests OK**（0 skip）。
  - Phase 4A/4A-加固 fake-only 测试覆盖迁移链、创建/验证/吊销、节流、固定错误码、repr/异常/审计不泄密、嵌套 SAVEPOINT、锁竞争 fail-closed、旧只读快照 fail-closed、条件写未命中 fail-closed；无 sleep/线程/时序依赖。
  - Phase 1–3 测试覆盖迁移、账户加密边界（假密码器）、导入解析/预览/确认/暂存、OAuth 配置/解析/一次性消费/purge；包边界测试确认无 HTTP/网络/路由/日志/动态导入。
  - skip 构成：本机缺 `cryptography`（真实 AEAD 相关）、缺 `fastapi`/`httpx` 的 TestClient、POSIX-only 权限/目录/符号链接。
- `bash scripts/verify-phase0.sh`：`PHASE0-STATIC-CHECKS: PASS`。
- **未实测**：真实 AES-256-GCM 往返、Docker/Caddy 实跑、FastAPI TestClient、真实 OAuth/上游、真实多进程并发；测试均使用构造假数据。

## 无法实现功能清单（v2.2，唯一基线）

- 路径：`COMPLIANCE_BOUNDARIES.md`；版本 **v2.2**（2026-11-14），与计划 v1.20、本文件同步。
- 结构：单一清单 F1–F16，只写“编号 + 功能名称/无法实现的原因/当前占位状态”三项内容（表格 4 列）；原因列带类别前缀（安全/凭据/授权边界、项目范围/攻击面边界、框架范围、框架基础设施边界、数据保全运维边界）；无 A/B/C/D、无影响分析、无旧版受控路径、无评估前提、无绕过或实现细节。
- 覆盖：`accountFile/` 与真实凭据读取、真实凭据端到端测试、验证码/人机验证/风控规避、MFA/2FA/邮箱短信取码、浏览器自动化与环境/身份伪装、代理与出口网络规避、OAuth 参数猜测与未授权 token exchange、真实非公开图片上游 adapter/调用、聊天/Responses/Anthropic/SSE/公开 healthz（项目范围/攻击面边界）、Token 导出/明文展示、`/v1` 图片端点、媒体签名读取、管理面路由（后三类属框架范围：当前刻意不交付）、真实账号刷新/额度、外部或持久化队列与多 worker、批量删除命名卷（全部 7 具名卷）。
- 占位状态：无实现的标 `空（未实现）`；已有骨架的精确标注，例如 OAuth 仅本地校验 `validated_no_exchange`、手动刷新仅审计并返回 `not_implemented`、`pending_manual_oauth` 仅有状态机枚举。
- 当前事实：**无业务 HTTP 路由、无上游 adapter/请求、无签名媒体路径、无管理面渲染/会话**；不提供可用图片生成功能。

## Git / ignore 状态

- 本任务**未执行** git add/commit/push；提交由主会话管理。
- 2026-11-14 文档措辞精确化（计划 v1.20 / 清单 v2.2 / memory 同步）：只改 `COMPLIANCE_BOUNDARIES.md`、`IMPLEMENTATION_PLAN.md`、`memory.md`；清单结构说明统一为“编号 + 功能名称/原因/当前占位状态（表格 4 列）”，Phase 3 占位限定为“截至 Phase 3”；**未**改代码/测试/迁移/部署，未读取/列出/访问 `accountFile/`，未运行 Docker。
- 2026-11-14 文档修正（计划 v1.19 / 清单 v2.1 / memory 同步）：只改 `COMPLIANCE_BOUNDARIES.md`、`IMPLEMENTATION_PLAN.md`、`memory.md`；**未**改代码/测试/迁移/部署，未读取/列出/访问 `accountFile/`，未运行 Docker。
- Phase 0–4A / API Key 已在 `b7851c3 feat: add API key security foundation` 提交并推送（HEAD = `origin/main`）；当前仅本次三份文档未提交；均未读取/访问 `accountFile/`。

## 阻塞与待办

- 本机缺 fastapi/uvicorn/jinja2/cryptography/pytest/httpx，且禁止联网安装；真实 AES-GCM、TestClient、POSIX 权限用例仍 skip。
- Docker 在当前机器不可用，镜像未构建/未运行；Caddy 未实跑。
- 后续待办仅限**框架接口/占位/文档一致性**：
  - 在计划 Phase 4–7 内补齐接口/错误/队列/适配器槽位的结构定义（不实现真实上游）；
  - 保持 `COMPLIANCE_BOUNDARIES.md`、`IMPLEMENTATION_PLAN.md`、`memory.md` 版本与互链一致；
  - 静态核对：无新增真实凭据路径、无验证/风控/浏览器自动化、无代理/环境规避、无未鉴权端点；
  - 已有骨架的占位状态变化时同步三份文档并经 Master 确认。
- **不规划**：真实上游 adapter/真实凭据接入、验证码/MFA/取码自动化、浏览器自动化、代理/出口 IP 规避、OAuth 真实 token exchange，以及任何绕开 F1–F16 边界的功能。
