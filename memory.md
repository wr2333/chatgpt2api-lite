# 项目记忆 — chatgpt2api-lite

最后更新：2026-11-11 · **文档基线 v1.17**：`COMPLIANCE_BOUNDARIES.md` 升 **v1.4**（修复审查 L2/L3 + 精确回填 `verify` 嵌套事实）；计划升 v1.17、同步本文件。本次为 API Key 验证语义加固：`verify` 的授权结论改为线性化在事务/Savepoint 内一条**无值变更条件写**之后（外层旧只读快照 fail-closed），并新增 fake-only 回归测试；**业务范围不变，不新增运行时路由/上游能力/依赖/迁移，真实 AEAD 仍未测**。
代码基线（未提交）：Phase 4A **首个可提交切片**（v1.13）`0004_api_keys` API Key 安全持久化 + `audit_log` 表重建扩展；无 HTTP 路由/网络适配器/上游请求；Master 已批准“参考上游实现正常网页图片协议核心”方向，但**仍不读取 `accountFile/`、不实现验证/风控/浏览器绕过**。

## 决定（v1.4 冻结 + v1.5/v1.6 修订 + v1.7 Phase 1 + v1.8 审查修正 + v1.9 Phase 2 子阶段 + v1.10 审查修复 + v1.11 Phase 3 OAuth 骨架 + v1.12 审查修正 + v1.13 Phase 4A API Key + v1.14 合规边界清单基线 + v1.15 A9 基础设施边界文档加固 + v1.16 Phase 4A 提交前记录补全 + v1.17 API Key 验证语义加固）

- 栈：Python 3.12（`python:3.12-slim-bookworm`）+ FastAPI/Uvicorn **单 worker**；Jinja2 服务端模板 + 原生 JS/CSS，无 Node/React。
- DB：标准库 `sqlite3`，WAL、`foreign_keys=ON`、`busy_timeout=5000`；forward-only SQL 迁移（`app/migrations/NNNN_name.sql` + `schema_migrations`，每个迁移单事务并记录版本）；只读连接 URI 由 `Path.as_uri()` 生成并加 `?mode=ro`。
- 加密：AES-256-GCM，12 字节随机 nonce，带 `key_version`，AAD 绑定 field/record_type/record_id/key_version；密钥 32 字节，`field-encryption.key` / `media-signing.key` 仅不存在时生成；`EncryptedField` 强制 nonce/ciphertext 为 bytes；`key_version` 只接受真正 `int`。
- Phase 1 新增 `FieldCipher.sealed_digest(value, label)`：先由 AES 主密钥用独立域标签 `chatgpt2api-lite/sealed-digest-key/v1` 派生 HMAC-SHA256 子密钥，再用子密钥做域隔离 HMAC（64 hex，确定性），用于 email 辅助去重；**不直接以主密钥作最终摘要 HMAC key**，不暴露 key。**当前只支持单一 `key_version=1`**：没有多版本 keyring/轮换，不能用旧/其他版本密钥解密历史密文；完整轮换与 email 去重键迁移不是 Phase 1 能力。`app/security/aead.py` 仍延迟导入 cryptography，但新增 `has_aead_backend()` / `require_aead_backend()` 无副作用探测；bootstrap 在密钥校验后、打开 DB 前 fail-fast，缺失即 `BootstrapError`。
- 密钥权限（v1.5 收紧，v1.6 fail-fast）：POSIX 生产只接受 **`0400` + 属主 = app 运行 UID**；`0440`/组读/`0644` 一律拒绝。bootstrap 在 ensure 后必须校验两把密钥的**长度和权限**，既有坏长度/不合规权限立即阻止启动（先于打开 DB）；`allow_non_posix=True` 仅供本机 fake-data 单测，`app/main.py` 绝不传。
- entrypoint 元数据语义：把密钥目录内**所有既有文件**的属主/模式**归一化**为 app UID + `0400`，**只改元数据、绝不修改内容**。
- 部署：Caddy 2.8.4-alpine 只做 TLS/反代；app 不发布宿主端口；app 接入 `internal` + **`egress`（非 internal，仅出站、只连 app、无入口、无代理）**；Caddy 只接 `edge`+`internal`。Dockerfile 保留单 worker + `--proxy-headers`，**不设 `--forwarded-allow-ips "*"`**；Phase 4 再收紧可信代理。
- 资源上限：`MAX_BODY_BYTES`（Caddy/app 一致）+ `RESULT_MAX_BYTES`（compose 显式传 `${RESULT_MAX_BYTES:-8388608}`，`.env.example` 非敏感默认 8388608，`app/config.py` 读取）。
- 就绪检查：容器内 exec `python -m app.readiness`，不监听 HTTP、不生成密钥、不写业务记录/表；迁移状态走显式 `read_only=True`。精确文案：**本服务不建表、不写 probe 或业务数据；SQLite 只读 WAL 打开可能产生自身 `-wal`/`-shm` 辅助文件**。
- 对外仍不提供 `/healthz`、`/docs`、`/redoc`、`/openapi.json`；**Phase 0–4A 所有已实现阶段均未注册任何业务 HTTP 路由**（无路由装饰器、无 `APIRouter`/`include_router`）；`app/main.py` 至今只有 lifespan + bootstrap，`/v1/*`、`/admin/*`、`/media/*` 全部未实现。
- 基础设施边界（A9）：不引入 Redis/Celery/RabbitMQ 等 broker、外部队列或持久化任务队列，固定单 worker；**内存 FIFO 尚未实现**（属 Phase 4 后续普通功能）；绝不执行 `down -v`/`volume prune`/`system prune --volumes` 等删除命名卷的操作。
- 去重顺序固定 account ID → JWT `sub`（仅从 access_token 本地无验签解析）→ 规范化 email HMAC；**access token 永不作主键/持久/去重键**。

## Phase 0 已建骨架（仍有效）

- `app/config.py`、`app/db.py`、`app/migrate.py`、`app/migrations/0001_init.sql`（仅 app_meta/settings）、`app/security/keys.py`、`app/security/aead.py`、`app/logging.py`、`app/bootstrap.py`、`app/readiness.py`、`app/main.py`（无业务路由、文档端点全关）。
- `scripts/entrypoint.sh`、`compose.yaml`、`deploy/Caddyfile`、`Dockerfile`、`scripts/verify-phase0.sh`；`.gitignore`/`.dockerignore` 已含 `accountFile/`，Dockerfile 不 COPY。

## Phase 1 已实施（计划 v1.8 审查修正）

- 迁移 `app/migrations/0002_accounts.sql`（forward-only，保留 `app_meta`/`settings`）：
  - `accounts`：本地 `id TEXT PRIMARY KEY NOT NULL` + 32 位小写 hex CHECK（纯 SQLite 测试证明 NULL 被拒）；可选 `account_id`/`jwt_sub`/`email_hash`；`source_type` 白名单 cpa/sub2api/generic_json/txt/session/codex/oauth；`status` 白名单 active/quota_exhausted/pending_manual_oauth/error/disabled；`disabled` 镜像列双向 CHECK（仅 status=disabled 为 1）；`plan_type`、`quota_snapshot`（≤4 KiB JSON object 或 NULL）、`quota_reset_at`（NULL/空=未知，DB 拒绝空串）、`last_refresh_at`、`consecutive_failures`、UTC created/updated。
  - partial unique index：非空 `account_id`、`jwt_sub`、`email_hash`；另建 `(status, quota_reset_at)` 索引。
  - `account_secrets`：`(account_id, field)` 主键，field 仅 access_token/refresh_token/id_token/email/password；`key_version`、`nonce` BLOB 长度 12、`ciphertext` BLOB ≥16；FK `ON DELETE CASCADE`；无明文列。
  - `audit_log`：仅 id/actor/action/target_ref/ip/created_at；actor 白名单 admin/system；action 白名单 account.create / credentials.update / status.change / refresh.apply / refresh.request / delete；target_ref 仅 32 hex；ip ≤45；无外键、无 detail/自由文本，删除账号后仍留痕。
- 新包 `app/accounts/`（无 FastAPI/HTTP/socket/请求库 import，已静态测试）：
  - `models.py`：SourceType/AccountStatus 枚举、`AccountCandidate`（敏感字段 repr=False；**无可写 `jwt_sub`**；`disabled` 仅接受真正 bool，默认 False）、`AccountView`（无凭据）、`RefreshMetadata`（未提供字段保持原值）、`ManualRefreshResult`、异常；quota ≤4 KiB JSON object、凭据明文逐字段 ≤8 KiB、UTC 时间戳校验；email trim+lower。
  - `jwt.py`：≤8192、本地无验签解析，只取非空 `sub`；缺 sub/畸形/超长/非字符串返回 None；不记录任何 token/claims。JWT sub 是本地 best-effort 去重提示，**不接受导入候选声称字段**。
  - `repository.py`：纯 sqlite SQL；只处理元数据与 `EncryptedField`；不持密钥、不 decrypt、不开启事务；`insert_account` 按 `disabled` 直接写 `status`/`disabled`；查重/插入/secret upsert-read/status/metadata/delete/audit。
  - `service.py`：`AccountService(conn, cipher)` 构造断言 `PRAGMA foreign_keys=ON`，否则 `AccountError`；外层写用 `BEGIN IMMEDIATE`，已有事务时用进程内唯一 `SAVEPOINT`（嵌套/重入安全）；创建时去重顺序固定外部 account_id →（仅从 access_token 解析的）JWT sub → email HMAC；按白名单加密字段；`read_temporary_credentials` 仅供未来上游适配层；受控 `update_credentials`；`set_status`/`enable`/`disable`；`apply_refresh_metadata`；`request_manual_refresh` 仅追加审计并返回 `not_implemented`，零网络；`delete`。
  - IntegrityError 映射：仅 `accounts.account_id`/`accounts.jwt_sub`/`accounts.email_hash` 的 UNIQUE 冲突映射为对应 reason 的 `DuplicateAccount`；其他 CHECK/FK/NOT NULL/其它 UNIQUE 统一 `AccountError`（固定安全文案，不含值，不伪装重复）；create 与 update_credentials 均已覆盖。
  - 状态机冻结：active→quota_exhausted/pending_manual_oauth/disabled/error；quota_exhausted→active/pending_manual_oauth/disabled/error；pending_manual_oauth→active/disabled/error；error→active/quota_exhausted/pending_manual_oauth/disabled；disabled→active。同态 no-op（无写入/无审计），非法不写、不审计；不存在“任意→disabled/error”。
- `pyproject.toml`：`packages` 增加 `app.accounts`、`app.imports`。
- `quota_snapshot` DB 层用 `json_valid`/`json_type='object'` + 2–4096 字节 CHECK 兜底；`key_version` 随密文写入，但**多版本 keyring 未实现**，跨 `key_version` 解密按设计拒绝（轮换留待后续阶段）。
- 导入契约：识别 CPA/Sub2API 扩展字段用于显式适配/预览，但 **V1 只映射 credentials、外部 account_id、email、plan_type、disabled**；`expired`/`last_refresh`/`high_quota`/`type`、`chatgpt_user_id`、`organization_id`、`expires_at`/`expires_in`、`proxies`/`concurrency`/`priority`/`name`/`platform` 显式丢弃，只统计字段丢弃数量、不记录值；不接受任意 `status` 文本。预览的重复项只显示按固定优先级首次命中的依据，不承诺全部依据。

## Phase 2 已实施（计划 v1.9 + v1.10 审查修复）

- 上限定格（Master）：单文件 ≤8 MiB、封套 ≤4 层、候选 ≤1000；**v1.10 新增 imports 暂存目录总容量硬上限 32 MiB**（`MAX_STAGING_TOTAL_BYTES`，均只允许调小）；超限为硬错误（不截断、不静默丢弃）。`ImportLimits` 只允许调小。
- `app/imports/staging.py`（v1.10）：
  - `stage` 前先 `purge()` 过期普通文件、再用 `_regular_file_bytes()`（只 scandir imports 目录、lstat/no symlink/不跟随）统计当前普通文件总大小；bytes 预检 `现有+本次`，流式写入每块都校验，超总上限返回 `staging_full` 并删半成品。
  - `stage` 对 `BaseException` 一律先删半成品：`KeyboardInterrupt`/`SystemExit`/`asyncio.CancelledError` 原样传播，`OSError`/其它异常固定 `staged_io_error`（不含原始文本）。
  - `read` 遇 `mtime <= now - ttl` 的文件先删除再返回 `staged_not_found`（删除自身失败才 `staged_io_error`）。
  - 清理时机 = **bootstrap 启动一次 + 每次 `stage` 前**；**本阶段无定时后台任务**，不得声称已实现定时调度。
- `app/bootstrap.py`（v1.10）：迁移完成后接入一次 `LocalImportStaging(paths.media_tmp_dir).purge()`；失败即 `BootstrapError`（fail-fast，不静默启动）。
- `app/imports/models.py`（v1.10）：新增固定码 `staging_full` / `staged_delete_failed` / `preview_failed` / `commit_contract_error`（`commit_contract_error` 文案明确“入库已完成”，不得误称未写入）。
- `app/imports/service.py`（v1.10）：
  - `confirm` / `confirm_staged` / `cancel_staged` **必须显式传入 `confirmation_token=`**（keyword-only）；用 `hmac.compare_digest` 比较调用者 token、`PreparedImport.token` 与由私有绑定重算的 token；非字符串/空 token → `prepared_invalid`，字符串不符 → `preview_expired`；验证不通过**不删文件、不入库**。
  - 已验证的暂存确认：**验证通过后立即删除暂存明文**（在 DB 写入之前），因此成功/选择非法/DB 失败/异常均不留明文；`remove` 抛异常 → `staged_delete_failed` 且不写库（`remove` 返回 False = 文件已不存在，可继续）。
  - `cancel_staged` 先 `_verify` 再 `remove`；删除 IO 失败 → `staged_delete_failed`（不再安静吞掉），返回 False 仅表示文件已不存在/非普通文件。
  - `prepare_staged`：kind/mode 解析、读取、解析、`_build` 全部在删除保护内，任何异常先删暂存再传播。
  - 预览失败固定化：账户层 `preview_duplicate_bases` 异常/basis 契约不符、密码器 `sealed_digest` 异常/摘要格式异常均 → `preview_failed`（confirm 阶段重算失败 → `preview_expired`）。
  - 批量返回形状：账户层返回非 tuple 或长度不符时 → `commit_contract_error`（已提交，不误称未写入）；正常结果的计数用 `len(chosen)`，不依赖上游返回值。
  - `PreparedImport` 构造格式检查**不等于**安全性；真正安全性来自 HMAC，不声称无状态对象可防恶意 Python 调用。确认令牌 Phase 2 只存在进程内准备对象 + 未来 HTTP 会话层使用，**当前无外部端点**。
- `app/imports/adapters.py`（v1.10 小修）：非 mapping 的 `credentials`/`extra` 计 1 条丢弃（类别 `credentials`/`extra`），同容器内被覆盖 alias 计入丢弃（类别 `duplicate_alias`）；仍不保留值、不扩白名单。TXT 规则写明“忽略空行（计 skipped）、行首尾 trim、内部空白令 token 无效”。
- `app/imports/extractor.py`：**同一对象既是候选又含已知封套时，候选保留且继续仅遍历 `accounts`/`items`/`data`**（支持同文件混合）；未知键仍绝不扫描；候选对象仍受深度上限约束（深度 4 的候选带封套 → 子层 `depth_exceeded`）。
- `app/imports/models.py`：预览三态 `valid`/`duplicate`/`invalid`；`DUPLICATE_REASONS = {account_id, jwt_sub, email, batch}`；`ImportCommitFailure`、`ImportPreview`、`PreparedEntry`、`PreparedImport`、`ImportCommitResult`；`confirmation_token`/`binding` 在 repr 中隐藏。
- `app/accounts/service.py` 最小安全扩展（本阶段未改）：
  - `find_duplicate_basis(candidate)` / `preview_duplicate_bases(candidates)`：**只读**，固定优先级 account_id → 从 access_token 本地无验签解析的 jwt_sub → email HMAC；**只回固定 basis 或 None**；批内按首次出现判定。
  - `create_accounts(candidates, actor, ip)`：**整批原子**——外层 `BEGIN IMMEDIATE`（已在事务内退化为唯一 `SAVEPOINT`），同一事务内先预检 DB 重复 + 批内重复，再写元数据/密文/审计；任一重复/约束/加密失败全部 rollback。返回内部构造的稳定 tuple（本地 ID，不对外暴露）。
- `app/imports/service.py` 其余：`prepare_bytes` / `prepare_staged` → `(ImportPreview, PreparedImport)`；绑定 = 对 kind/mode/staged_id + 每条 entry(index/state/reason/source/候选密文摘要) 的域隔离 HMAC（label `import.binding`）；令牌 = HMAC(binding, label `import.confirmation`)；`selected_indexes` 只接受真正 int、去重且必须落在 valid 集；`DuplicateAccount→duplicate_conflict`，其它写异常→`commit_failed`（均已整批回滚）。
- **无 HTTP/API 路由、无网络、无 `import_sessions` 持久化、无服务端会话状态**；导入模块不写日志。
- 五种格式（CPA / Sub2API / 通用 JSON / txt / Session·Codex，对应六种 `source_type`）共用同一白名单 extractor + adapter；核心字段严格白名单，可选/未知元数据只丢弃并计入告警与丢弃计数。
- Phase 3 OAuth 骨架（v1.11）：仅当 `OAUTH_CLIENT_ID`/`OAUTH_REDIRECT_URI`/`OAUTH_AUTHORIZATION_ENDPOINT`/`OAUTH_TOKEN_ENDPOINT` 全部显式提供且合法时启用；URL 仅 https、无 fragment/userinfo、redirect 无 query/fragment；TTL 默认 600s（60..1800）、max_sessions 默认 8（1..32）；缺配置→`not_configured`、部分/非法→`invalid_config`，均自动禁用且不影响 APP 主启动；**不读取/不保存 `client_secret`，不从默认值/`PUBLIC_BASE_URL` 推导端点**。

## Phase 3 已实施（计划 v1.11：安全骨架 only）

- `app/config.py` 新增 `OAuthSettings` / `OAuthAvailability`：显式字段 `client_id`、`redirect_uri`、`authorization_endpoint`、`token_endpoint`、可选 `scope`、`session_ttl_seconds`、`max_sessions`；`enabled_for(...)` 严格校验；`from_environment` 永不抛出，缺全部必填→`not_configured`，部分/非法→`invalid_config`；**无 `client_secret` 字段/环境读取**。`Settings` 未改（OAuth 非法不会让主启动失败）。**v1.12**：OAuth URL 的 `urlsplit` `ValueError`（畸形 IPv6 等）统一转 `OAuthConfigError`（`enabled_for` 直接调用与 `from_environment` 路径），错误文本只含变量名与固定规则、不回显输入。
- 迁移 `app/migrations/0003_oauth_sessions.sql`（forward-only）：`oauth_sessions` 列固定为 `id`(32hex)/`state_hash`/`admin_subject_hash`/`redirect_uri_hash`（后三者 64hex 域隔离 HMAC）、`verifier_key_version`/`verifier_nonce`(12B)/`verifier_ciphertext`(≥16B)、`created_at`/`expires_at`、`consumed_at`/`consumed_mode`(callback|raw_code)/`outcome_code`；CHECK 保证未消费 verifier 完整且消费字段 NULL、已消费 verifier 全 NULL 且模式/结果必填；`state_hash` partial unique + `expires_at`/`consumed_at` 索引；**无 state/raw code/callback/token/client_secret 明文列**。
- 新包 `app/oauth/`（无 HTTP/网络/日志/动态导入）：
  - `models.py`：固定安全错误码/安全文案、`OAuthStartView`（授权 URL `repr` 隐藏，无 state/verifier）、`OAuthCompletionView`（无 code/token/verifier，`state_verified` 明确）、UTC 时间与 subject 校验。
  - `pkce.py`：`secrets` 生成 state/verifier，S256 challenge（base64url 无 padding），verifier 43–128 校验。
  - `parser.py`：输入 ≤4096 字节；完整 callback 必须 https、scheme/host/port/path 与配置 redirect 严格一致、拒绝 fragment/userinfo、query 只允许单个 `code`/`state`、`error`→`provider_error`、重复→`duplicate_parameter`、未知参数→`invalid_callback`；raw code 仅长度/字符集校验；结果 `repr` 隐藏 code/state。**v1.12**：callback URL 与 configured redirect URI 的 `urlsplit` `ValueError`（畸形 IPv6 等）统一转固定 `OAuthError(INVALID_CALLBACK)`，不泄露原始异常/URL。
  - `repository.py`：只处理 hash/密文、不持密钥/不解密；`purge_sessions` 删除过期或已消费；`claim_session` 条件 UPDATE（id + admin hash + 未消费 + 未过期 + verifier 存在）并清空 verifier，`rowcount` 保证仅一个成功。
  - `service.py`：`start` 先 purge、严格 `max_sessions`，用 `sealed_digest` 的 `oauth.state`/`oauth.admin_subject`/`oauth.redirect_uri` 标签；verifier 以 AAD(`oauth_session`, session_id, `pkce_verifier`) AEAD 加密；授权 URL 只由显式端点/字段+生成的 state/challenge 组成；`complete` 完整 callback 用 `hmac.compare_digest` 比较 state hash，raw code 必须绑定当前管理员 session 且 `state_verified=False`；消费成功码固定 `validated_no_exchange`；OAuth disabled 时 start/complete 固定 `oauth_disabled`，不写 OAuth 会话或账号（bootstrap 仍可独立 purge 已有过期会话）；**不兑换 token、不写账号、不发网络请求**。
  - `bootstrap.py`：迁移完成后调用一次 `purge_sessions`（不依赖 OAuth 已配置）；失败转固定 `BootstrapError` fail-fast。
- `pyproject.toml` 运行期包增加 `app.oauth`。
- 本阶段**未改** `.env.example`（不在允许修改清单）；OAuth 变量说明留待主会话获批后仅以注释方式补充，未填入任何真实值/端点。未新增 HTTP/API/admin 路由、未改 `app/main.py`、未改账号状态机、未使用 `AccountService.set_status`。

## Phase 4A 已实施（计划 v1.13 实施 / v1.17 验证语义加固：API Key 持久化 + 审计）

- 方向：Master 已批准“参考上游实现正常 ChatGPT 网页图片协议核心”；**仍不读取/列出 `accountFile/`、不实现验证/风控/浏览器绕过**（无 captcha/MFA/PoW/Turnstile/UA/TLS 指纹/浏览器自动化）。本切片只做 API Key 真实持久化/鉴权服务，**未加路由或网络适配器**。
- 迁移 `app/migrations/0004_api_keys.sql`（forward-only，不改 0001–0003）：
  - `api_keys`：`id` 32hex 主键；`key_hash` = `FieldCipher.sealed_digest(token, "api_key.token")` 的 64hex 且唯一；`prefix` 固定 12 字符（`sk-lite-` + 4 位 URL-safe）仅展示、不足鉴权；`name` 1..64 UTF-8 字节且禁控制字符（含 NUL）；UTC `created_at`/`last_used_at`/`revoked_at`，后两者不早于创建；CHECK + `key_hash` 唯一索引 + `created_at`/`revoked_at` 索引；无明文 token/secret 列。
  - 同一迁移用“建新表 → 复制旧行 → 删旧表 → 重命名 → 重建索引”扩展 `audit_log.action`：保留旧行/索引/AUTOINCREMENT，旧 6 个动作仍合法，新增 `api_key.create`/`api_key.revoke`。
- 新包 `app/api_keys/`（models/repository/service，无 HTTP/网络/路由/日志/动态导入）：
  - `create`：`secrets.token_urlsafe(32)` 生成 `sk-lite-` + 43 URL-safe，格式正则 `^sk-lite-[A-Za-z0-9_-]{32,}$`；明文只在返回值出现一次（`repr=False`）；库中仅 hash + 12 字符前缀；`name`/`prefix` 在 view repr 中也隐藏。哈希冲突（`api_keys.key_hash` UNIQUE）安全重试 3 次，仍冲突则固定安全错误并回滚；其它 IntegrityError/`sqlite3.Error` 统一安全文案。
  - `verify`：拒绝非字符串/空/非 ASCII/控制字符/超过 256B/格式不符 → 固定 `invalid_format`；按 hash 查表后 `hmac.compare_digest` 恒时比较（未命中亦做一次 dummy 比较）；未知→`unknown_key`、吊销→`revoked_key`；**v1.17 加固**：授权结论线性化在事务/Savepoint 内一条无值变更的条件写之后（`repository.confirm_active_key`：`UPDATE ... SET revoked_at = revoked_at WHERE id=? AND key_hash=? AND revoked_at IS NULL`，仅取/确认写锁、不改列值）——顶层由 `BEGIN IMMEDIATE` 建立写锁事务，外层已有事务时用唯一 `SAVEPOINT` 做同一条件写；外层旧只读快照升级失败（`SQLITE_BUSY_SNAPSHOT`/`database is locked`，映射固定 `ApiKeyError`）或条件写未命中一律 fail-closed，不因 `last_used_at` 处于 60s 节流返回过期 active view；未知/格式错误 token 仍只走无锁快筛、不进事务也不抢写锁；有效验证仅在 `LAST_USED_MIN_INTERVAL_SECONDS=60` 外以**单条条件 UPDATE** 写 `last_used_at`（节流语义不变），不写审计、不记录 token。
  - `revoke`：仅 32hex id；条件 UPDATE 保证幂等，仅首次写 `api_key.revoke` 审计；未知 id → `ApiKeyNotFound`，入参非法 → `ApiKeyValidationError`。
  - 事务/外键：构造断言 `PRAGMA foreign_keys=ON`；外层 `BEGIN IMMEDIATE`，已在事务内时用进程内唯一 `SAVEPOINT`（与账号服务同风格）。审计 actor 仅 admin/system、ip ≤45 且可打印 ASCII、`target_ref` 仅 key id，metadata 不含机密。
- `pyproject.toml` 运行期包新增 `app.api_keys`。
- 未改：account 凭据读取、Docker、Caddy、OAuth、历史迁移；未新增 HTTP/API/admin 路由、未新增网络调用。

## 测试与验证状态（真实结果）

- `python -m compileall -q app tests`：OK。
- `python -m unittest discover -s tests -t .`：**430 tests OK，31 skipped**（0 failures/errors）。
  - `python -m unittest discover -s tests -t . -p "test_api_keys_*.py"`：**56 tests OK**（0 skip）。
  - Phase 4A v1.13 新增 fake-only 测试：`test_api_keys_migration.py`（迁移链/列/CHECK/索引、name/prefix/timestamp 边界、hash 唯一、0003→0004 旧 audit 行/索引/AUTOINCREMENT 保留、旧动作仍合法）；`test_api_keys_service.py`（创建/验证/吊销/幂等、名称与输入边界、last_used 60s 节流、未知/吊销/格式固定码、repr/异常/DB/审计不泄露、独立 digest label、嵌套 SAVEPOINT/回滚、hash 冲突重试、foreign_keys 断言）；`test_api_keys_package.py`（无 HTTP/网络/路由/日志/动态导入/样本/验证绕过）；`test_api_keys_support.py`（假数据辅助）。既有迁移/启动/就绪用例版本号更新为 `(1,2,3,4)`/`4`。
  - v1.16 提交前补全 fake-only 回归测试：`test_junk_tokens_fail_fast_without_contending_for_write_lock`——第二连接持 `BEGIN IMMEDIATE` 且双方 `busy_timeout=0`，未知/垃圾 token 仍立即返回固定 `unknown_key`/`invalid_format`，并断言当前连接 `in_transaction` 始终为 False（不进入事务、不试探写锁）；无 sleep/线程/时序依赖。
  - v1.17 验证语义加固 fake-only 回归测试（无 sleep/线程/时序依赖）：`test_nested_verify_with_stale_read_snapshot_fails_closed`（`conn1` `BEGIN` 后读一次固定只读快照 → `conn2` 吊销并提交 → `conn1` 在 Savepoint 内 `verify` 必须 fail-closed：抛 `ApiKeyError` 且不含 token、无有效视图、外层事务仍可用、快照内仍看不到吊销；`ROLLBACK` 后 `last_used_at` 与节流值一致、审计仍只有 `api_key.create`；事务外再 `verify` 固定 `revoked_key`）；`test_lock_confirmation_miss_without_revocation_fails_closed`（条件写未命中但持锁重读为 active 的矛盾状态也 fail-closed，不改 `last_used_at`/`revoked_at`、不写审计）。`test_stale_snapshot_before_decision_never_yields_valid_view` 改为只让无锁快筛拿到旧快照，持锁重读必须是真实行（固定 `revoked_key`）；`test_verify_inside_outer_transaction_uses_savepoint` 增加“条件写不改变 `revoked_at`”断言。
  - v1.16 交错证据（fake-only）：`test_revoke_cannot_commit_between_decision_and_return`（写锁事务内另一连接 revoke 立即 `database is locked`，事务结束后才能提交）；`test_stale_snapshot_before_decision_never_yields_valid_view`（旧快照不返回有效视图，最终固定 `revoked_key`）；`test_verify_inside_outer_transaction_uses_savepoint`（嵌套回滚不泄漏 last_used）。**未用真实线程/多进程或真实并发负载复现嵌套 fail-closed。**
  - v1.12 审查修正新增 fake-only 测试：`test_oauth_service.py` 覆盖畸形 IPv6 callback 与畸形 IPv6 configured redirect URI（固定 `invalid_callback`、无原始 URL）；`test_oauth_config.py` 覆盖畸形 IPv6 redirect/authorization/token 的 direct `enabled_for`（`OAuthConfigError`、不回显）与 `from_environment`（降级 `invalid_config`、不抛出）。
  - Phase 3 v1.11 新增/更新测试：`test_oauth_config.py`（缺/部分/非法/边界、https/fragment/userinfo/query、无 secret 字段、主 Settings 不受非法 OAuth 影响）、`test_oauth_migration.py`（列/CHECK/partial unique/索引、未消费 verifier 完整、消费后清空）、`test_oauth_service.py`（start URL/密文 AAD/DB 无明文、callback 正确/错 state/redirect 不符/fragment/error/重复/未知/超长、raw code 绑定与 `state_verified=False`、admin mismatch/TTL/一次性/并发 claim、purge/max_sessions、repr/错误无值）、`test_oauth_package.py`（无 HTTP/网络/路由/日志/动态导入/真实样本）、`test_oauth_bootstrap.py`（启动 purge 与失败 fail-fast）；既有迁移/启动/就绪用例的版本号在 v1.11 曾更新为 `(1,2,3)`/`3`，v1.13 起统一为 `(1,2,3,4)`/`4`。
  - Phase 2 v1.10 新增/更新测试：`tests/test_imports_staging.py` 新增总容量（默认 32 MiB、调小后超限 `staging_full`、流式超限删半成品、过期先清再写、不可调大、TTL read 先删后 `staged_not_found`）与 `BaseException` 清理（KeyboardInterrupt/SystemExit/CancelledError 原样传播后无残余、普通异常固定 `staged_io_error`）；`tests/test_imports_service.py` 新增 `ConfirmTokenBindingTests`（缺 token → TypeError；空/非字符串 token → `prepared_invalid`；错 token 不删文件不入库；正确 token 先删暂存再入库（spy 断言）；删失败 `staged_delete_failed` 不写库；cancel 删失败固定错误；prepare_staged 非法 kind/mode 删文件）、`PreviewFailureTests`（DB/cipher/basis 契约异常 → `preview_failed`，无敏感文本）、`BatchContractTests`（返回形状异常 → `commit_contract_error`，文案含“入库已完成”且不含“未写入”）；`tests/test_bootstrap.py` 新增启动清理过期暂存与清理失败 fail-fast；`tests/test_imports_adapters.py` 新增非 mapping `credentials`/同容器 alias 覆盖丢弃计数。
  - 既有测试仅按新契约调整：`staged confirm/cancel` 需显式 `confirmation_token`；原“篡改 token 仍删文件”改为“篡改 token 拒绝且**保留**文件”。
  - Phase 2 测试文件：`test_imports_service.py`（56 例）、`test_imports_staging.py`（29 例）、`test_imports_extractor.py`、`test_imports_adapters.py`（31 例）。
  - Phase 1 测试模块：`test_accounts_migration.py`、`test_accounts_service.py`、`test_accounts_crypto.py`、`test_accounts_package.py`、`test_jwt.py`，另有 `test_accounts_support.py`（假密码器/临时库辅助 + 自检）。
  - skip 构成：本机缺 `cryptography`（`test_aead` 16 + 真实 AES-GCM 账号集成 3 + bootstrap 真实后端 1 等）、缺 `fastapi`/`httpx` 的 TestClient 4 个、POSIX-only 权限/目录/符号链接 6 个。
  - 本机 service/import 测试使用 `FakeFieldCipher`（真实 AAD 语义 + 可逆 XOR）验证边界与“全库无明文”；**真实 AES-256-GCM 往返、跨 account/field 解密失败、key_version 轮换行为未在本机实测**（用例已写好并 skip）。
  - bootstrap 成功路径用例通过 `tests/support.bootstrap_for_tests` 显式 patch AES 后端探测（本机缺 cryptography）；这不是真实后端验证，真实后端用例 `test_real_aead_backend_allows_bootstrap` 已编写并 skip。
  - `sealed_digest` 稳定性/域隔离/非裸 SHA256/与直接 HMAC(master,value) 不同等用例已真实执行并通过。
- `bash scripts/verify-phase0.sh`：`PHASE0-STATIC-CHECKS: PASS`。
- 0002 迁移幂等、(表/列/索引/CHECK/唯一/外键) 与 Phase0-only 迁移目录无业务表均已验证；`id` NULL 拒绝已用纯 SQLite 验证；
- 状态机全部合法边、非法边、同态 no-op 与审计计数均已验证；手动刷新在 `socket.socket`/`create_connection` 被 patch 为抛错时仍成功，只写 audit；
- Phase 1 已验证：JWT sub 不可由候选提供/覆盖、嵌套 SAVEPOINT 回滚不破坏外层、IntegrityError 按 accounts 去重列/其他约束分流、`PRAGMA foreign_keys=ON` 断言、`disabled` bool 映射与非法类型拒绝、bootstrap 后端缺失 fail-fast（patch 路径）。
- Phase 2 子阶段已验证：解析上限（8 MiB/4 层/1000）、五种格式与 mixed 记录、丢弃只计数、预览三态与首次 basis、`create_accounts` 嵌套 SAVEPOINT（手动 BEGIN 后 rollback 成 0 行）、整批回滚、暂存删除、公开 repr/异常/日志/DB 文件无明文、`app/imports` 与 `app/accounts` 无 HTTP/网络 import。
- Phase 3 v1.12 已验证（fake data）：畸形 IPv6 callback / configured redirect URI 在 parser 中统一为固定 `invalid_callback`，无裸 `ValueError`、无原始 URL；OAuth URL 配置在 direct `enabled_for` 下统一 `OAuthConfigError`、在 `from_environment` 下降级 `invalid_config`，均不回显输入；文档已精确为“disabled 时 start/complete 不写 OAuth 会话或账号，bootstrap 仍可独立 purge 过期会话”。
- Phase 3 v1.11 已验证（fake data）：config availability/边界/无 secret；0003 全约束与幂等；start 只含显式配置+PKCE(S256)、DB/行 repr 无 state/verifier 明文；callback 严格同源路径、错 state、redirect 不符、fragment/error/重复/未知/超长、raw code 无 state 校验；admin mismatch、TTL、一次性消费、条件 claim 仅一个成功、消费清空 verifier、purge/max_sessions；bootstrap purge 与失败 fail-fast；包内无 HTTP/网络/路由/日志。**未实测真实 OAuth 兑换/官方端点/浏览器/MFA**（本阶段不实现）。
- Phase 2 v1.10 已验证：暂存总量硬上限与半成品清理、启动 purge（含失败 fail-fast）、TTL read 删除、BaseException 清理与中断原样传播、确认/取消三方 token 恒定时间校验、错 token 不删文件、正确 token 先删暂存后入库、删失败不入库、prepare_staged 非法 kind/mode 删除、预览 DB/cipher 异常固定化、批量契约错误不误称未写入。

## 合规边界清单（计划 v1.14 起长期维护；当前计划 v1.17 / 边界 v1.4）

- 路径：`COMPLIANCE_BOUNDARIES.md`（**v1.4**，2026-11-11；v1.1 已由 Master 确认作为**长期维护基线**，v1.0 为初稿）。标题分开标注“文档基线：计划 v1.17”与“代码基线：Phase 4A / API Key 未提交实现”，不把文档版本当代码阶段。与 `IMPLEMENTATION_PLAN.md` v1.17、本文件同步维护，不随阶段结束归档。
- Master 要求：把“因安全/合规边界而未做部分”**单独成文、尽可能详细、长期维护**；普通未完成功能不得混入禁项；实施前先核对。
- 当前覆盖范围：§1 A1–A9（真实凭据/`accountFile/`、密钥传递、验证与人机挑战、浏览器自动化/指纹、代理与反反爬、OAuth 参数与兑换、非公开上游协议、对外端点范围、**A9 安全/运维基础设施**）；§2.1 当前事实表 + §2.2 预期行为表；§3 允许的人工/受控替代；§4 重新评估前提；§5 不得误列为禁项的普通功能；§6 实施/CI/上线检查点；§7 维护规则与变更记录。
- A9 边界（2026-11-11 新增，既有硬不变式 §8.2/§10.2/§14.1 第 10/12 条的文档映射）：禁 Redis/Celery/外部或持久化队列与多 worker；禁 `down -v`/`volume prune`/`system prune --volumes` 等删除命名卷操作。**不禁止**实现进程内 FIFO、备份/恢复脚本、普通队列功能或清理任务（不得误列为合规禁项）。当前事实：`pyproject.toml` 无相关依赖、`app/` 无 queue/worker 模块；内存 FIFO 未实现；仓库无删除卷脚本；**Docker 未在本机运行，仅静态核对**。
- 文档已精确化的事实边界（勿回退）：当前**无业务 HTTP 路由、无上游 adapter/真实请求、无签名媒体路径（仅签名密钥工具）、无管理面路由**；`pending_manual_oauth` 仅状态机枚举合法值、**无自动转入**；OAuth 只有本地 `start`/`complete` 校验（`validated_no_exchange`），无 token 兑换/账号写入；真实 AES-GCM、Docker/Caddy、真实 OAuth/上游均**未验证**。
- 未来提交前审查规则：涉及真实凭据、上游、OAuth、验证/反自动化、网络出口、API 暴露面的改动，先核对对应 A 条，并在审查记录/提交说明写明“已对照 `COMPLIANCE_BOUNDARIES.md` vX.Y”；新增/放宽/收紧边界须先改三处文档并有 Master 明确批准；边界与普通待办冲突时不得用“合规”阻止普通功能。

## Git / ignore 状态

- 本任务**未执行** git add/commit/push；提交由主会话管理。
- 未修改 Dockerfile、compose.yaml、.env.example、Caddy、entrypoint、ignore 文件、design.md；未读取/列出/访问 `accountFile/`。
- Phase 3 也未读取/访问任何真实 OAuth 端点/账号；所有 URL/state/code 均为测试构造假值。
- Phase 4A 未读取/访问 `accountFile/`、未添加路由/网络调用、未提交；所有 API Key 均为测试中随机生成或构造假值。
- 2026-11-11 文档维护（计划 v1.14 / 边界清单 v1.1）：只改 `COMPLIANCE_BOUNDARIES.md`、`IMPLEMENTATION_PLAN.md`、`memory.md`；**未**改代码/测试/迁移/部署，未 git add/commit/push，未读取/列出 `accountFile/`。
- 2026-11-11 文档维护（计划 v1.15 / 边界清单 v1.2）：新增 A9、修复 A5 链接、区分文档/代码基线；只改上述三份文档；**未**改代码/测试/迁移/部署，未 git add/commit/push，未读取/列出 `accountFile/`；未运行 Docker。
- 2026-11-11 Phase 4A 提交前记录补全（计划 v1.16 / 边界清单 v1.3）：只精确化 `app/api_keys/service.py` 的 docstring/注释（无逻辑变更），在 `tests/test_api_keys_service.py` 新增 fake-only 锁竞争回归测试，并同步三份文档；**未**改迁移/其他代码，未新增依赖/网络/路由，未 git add/commit/push，未读取/列出 `accountFile/`。
- 2026-11-11 API Key 验证语义加固（计划 v1.17 / 边界清单 v1.4）：改动 `app/api_keys/service.py`（`verify` 改为“无值变更条件写 → 持锁权威重读”，并更新 docstring）、`app/api_keys/repository.py`（新增 `confirm_active_key`，无值变更、不改节流、不写审计）、`tests/test_api_keys_service.py`（新增/调整 fake-only 用例），并同步三份文档；**未**改迁移/其他代码，未新增依赖/网络/路由，未 git add/commit/push，未读取/列出/访问 `accountFile/`，未运行 Docker。

## 阻塞与待办

- 本机缺 fastapi/uvicorn/jinja2/cryptography/pytest/httpx，且**禁止联网安装**；真实 AES-GCM 与 FastAPI TestClient 未实测（OAuth 测试使用 `FakeFieldCipher`，真实 AEAD 往返未在本机执行）。
- Docker 在当前机器不可用，镜像**尚未构建/运行**；Caddy 未实跑。
- 待授权安装 dev 依赖后补跑真实 AES-GCM/POSIX 权限/TestClient 用例。
- 仍待定格：app 镜像仓库名/tag/digest、请求体与结果字节上限最终值、各模型默认 `response_format`、`Session JSON`/`Codex JSON` 的确切 schema、上游协议细节。
- Phase 2 剩余（后续阶段）：上传 UI + 管理面/API 路由、设置项里的上限可配、**定时清理调度**（当前仅启动 + 每次暂存前）、**显式“更新已有凭据”**（需二次确认）、导入批次后续状态流转。
- Phase 3 剩余（未来阶段，需官方允许的 client_id/redirect URI/端点）：生产 token 兑换器、账号/凭据写入、真实 refresh 失败分类与 `pending_manual_oauth` 自动转人工、HTTP/API/admin 路由、UI 弹窗/窗口控制。
- Phase 4 待办：按 Caddy 固定网络显式配置 `--forwarded-allow-ips` 可信代理，不信任任意来源。
- Phase 4A 已实施但未验证项：真实 `FieldCipher.sealed_digest`（本机缺 cryptography 时用 `FakeFieldCipher`，真实 AEAD 路径用例仍 skip）；外层 deferred 只读快照的 fail-closed 只用**同进程两条连接**的 fake-only 用例验证（无 sleep/线程），**未做真实多进程/多客户端并发与压力验证**；HTTP 路由/Bearer/`x-api-key` 中间件、上游图片协议适配器、队列/并发、签名 URL、模型目录均未实施。
- 待后续获批：参考上游正常网页图片协议核心的真实适配器与路由（**仍不得读取 `accountFile/`、不得实现验证/风控/浏览器绕过**）。
- 后续每次涉及凭据/上游/OAuth/验证/网络出口/API 暴露面的提交前，按 `COMPLIANCE_BOUNDARIES.md` §7 第 8/9 条回填 §2.1 状态并核对边界版本；边界有变化须同时更新三处文档。
