# 项目记忆 — chatgpt2api-lite

最后更新：Phase 1 独立审查修正完成（计划文档 v1.8）

## 决定（v1.4 冻结 + v1.5/v1.6 修订 + v1.7 Phase 1 + v1.8 审查修正）

- 栈：Python 3.12（`python:3.12-slim-bookworm`）+ FastAPI/Uvicorn **单 worker**；Jinja2 服务端模板 + 原生 JS/CSS，无 Node/React。
- DB：标准库 `sqlite3`，WAL、`foreign_keys=ON`、`busy_timeout=5000`；forward-only SQL 迁移（`app/migrations/NNNN_name.sql` + `schema_migrations`，每个迁移单事务并记录版本）；只读连接 URI 由 `Path.as_uri()` 生成并加 `?mode=ro`。
- 加密：AES-256-GCM，12 字节随机 nonce，带 `key_version`，AAD 绑定 field/record_type/record_id/key_version；密钥 32 字节，`field-encryption.key` / `media-signing.key` 仅不存在时生成；`EncryptedField` 强制 nonce/ciphertext 为 bytes；`key_version` 只接受真正 `int`。
- Phase 1 新增 `FieldCipher.sealed_digest(value, label)`：先由 AES 主密钥用独立域标签 `chatgpt2api-lite/sealed-digest-key/v1` 派生 HMAC-SHA256 子密钥，再用子密钥做域隔离 HMAC（64 hex，确定性），用于 email 辅助去重；**不直接以主密钥作最终摘要 HMAC key**，不暴露 key。**当前只支持单一 `key_version=1`**：没有多版本 keyring/轮换，不能用旧/其他版本密钥解密历史密文；完整轮换与 email 去重键迁移不是 Phase 1 能力。`app/security/aead.py` 仍延迟导入 cryptography，但新增 `has_aead_backend()` / `require_aead_backend()` 无副作用探测；bootstrap 在密钥校验后、打开 DB 前 fail-fast，缺失即 `BootstrapError`。
- 密钥权限（v1.5 收紧，v1.6 fail-fast）：POSIX 生产只接受 **`0400` + 属主 = app 运行 UID**；`0440`/组读/`0644` 一律拒绝。bootstrap 在 ensure 后必须校验两把密钥的**长度和权限**，既有坏长度/不合规权限立即阻止启动（先于打开 DB）；`allow_non_posix=True` 仅供本机 fake-data 单测，`app/main.py` 绝不传。
- entrypoint 元数据语义：把密钥目录内**所有既有文件**的属主/模式**归一化**为 app UID + `0400`，**只改元数据、绝不修改内容**。
- 部署：Caddy 2.8.4-alpine 只做 TLS/反代；app 不发布宿主端口；app 接入 `internal` + **`egress`（非 internal，仅出站、只连 app、无入口、无代理）**；Caddy 只接 `edge`+`internal`。Dockerfile 保留单 worker + `--proxy-headers`，**不设 `--forwarded-allow-ips "*"`**；Phase 4 再收紧可信代理。
- 资源上限：`MAX_BODY_BYTES`（Caddy/app 一致）+ `RESULT_MAX_BYTES`（compose 显式传 `${RESULT_MAX_BYTES:-8388608}`，`.env.example` 非敏感默认 8388608，`app/config.py` 读取）。
- 就绪检查：容器内 exec `python -m app.readiness`，不监听 HTTP、不生成密钥、不写业务记录/表；迁移状态走显式 `read_only=True`。精确文案：**本服务不建表、不写 probe 或业务数据；SQLite 只读 WAL 打开可能产生自身 `-wal`/`-shm` 辅助文件**。
- 对外仍不提供 `/healthz`、`/docs`、`/redoc`、`/openapi.json`；Phase 1 **未注册任何路由**（无路由装饰器/APIRouter），`app/main.py` 未改。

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
- `pyproject.toml`：`packages` 增加 `app.accounts`。
- `quota_snapshot` DB 层用 `json_valid`/`json_type='object'` + 2–4096 字节 CHECK 兜底；`key_version` 随密文写入，但**多版本 keyring 未实现**，跨 `key_version` 解密按设计拒绝（轮换留待后续阶段）。
- 导入契约（Phase 2 依据）：识别 CPA/Sub2API 扩展字段用于显式适配/预览，但 **V1 只映射 credentials、外部 account_id、email、plan_type、disabled**；`expired`/`last_refresh`/`high_quota`/`type`、`chatgpt_user_id`、`organization_id`、`expires_at`/`expires_in`、`proxies`/`concurrency`/`priority`/`name`/`platform` 显式丢弃，只统计字段丢弃数量、不记录值；不接受任意 `status` 文本。Phase 2 预览的重复项至少显示按固定优先级首次命中的依据，不承诺全部依据。
- Phase 1 不包含：上传/导入器、OAuth、上游网络调用、图片、队列、API/admin 路由；Phase 2 的 CPA/Sub2API **扁平 + 嵌套**兼容仍待实施。

## Phase 0 已建骨架（仍有效）

- `app/config.py`、`app/db.py`、`app/migrate.py`、`app/migrations/0001_init.sql`（仅 app_meta/settings）、`app/security/keys.py`、`app/security/aead.py`、`app/logging.py`、`app/bootstrap.py`、`app/readiness.py`、`app/main.py`（无业务路由、文档端点全关）。
- `scripts/entrypoint.sh`、`compose.yaml`、`deploy/Caddyfile`、`Dockerfile`、`scripts/verify-phase0.sh`；`.gitignore`/`.dockerignore` 已含 `accountFile/`，Dockerfile 不 COPY。

## 测试与验证状态（真实结果）

- `python -m compileall -q app tests`：OK。
- `python -m unittest discover -s tests -t .`：**168 tests OK，29 skipped**（0 failures/errors）。
  - 新增 Phase 1 测试模块：`test_accounts_migration.py`、`test_accounts_service.py`、`test_accounts_crypto.py`、`test_accounts_package.py`、`test_jwt.py`，另有 `test_accounts_support.py`（假密码器/临时库辅助 + 自检）。
  - skip 构成：本机缺 `cryptography` 20 个（既有 `test_aead` 16 + 真实 AES-GCM 账号集成 3 + bootstrap 真实后端 1）、缺 `fastapi`/`httpx` 4 个 TestClient、POSIX-only 权限/目录 5 个。
  - 本机 service 测试使用 `FakeFieldCipher`（真实 AAD 语义 + 可逆 XOR）验证边界与“全库无明文”；**真实 AES-256-GCM 往返、跨 account/field 解密失败、key_version 轮换行为未在本机实测**（用例已写好并 skip）。
  - bootstrap 成功路径用例通过 `tests/support.bootstrap_for_tests` 显式 patch AES 后端探测（本机缺 cryptography）；这不是真实后端验证，真实后端用例 `test_real_aead_backend_allows_bootstrap` 已编写并 skip。
  - `sealed_digest` 稳定性/域隔离/非裸 SHA256/与直接 HMAC(master,value) 不同等用例已真实执行并通过。
- `bash scripts/verify-phase0.sh`：`PHASE0-STATIC-CHECKS: PASS`。
- 0002 迁移幂等、(表/列/索引/CHECK/唯一/外键) 与 Phase0-only 迁移目录无业务表均已验证；`id` NULL 拒绝已用纯 SQLite 验证；
- 状态机全部合法边、非法边、同态 no-op 与审计计数均已验证；手动刷新在 `socket.socket`/`create_connection` 被 patch 为抛错时仍成功，只写 audit；
- 本轮新增已验证：JWT sub 不可由候选提供/覆盖、嵌套 SAVEPOINT 回滚不破坏外层、IntegrityError 按 accounts 去重列/其他约束分流、`PRAGMA foreign_keys=ON` 断言、`disabled` bool 映射与非法类型拒绝、bootstrap 后端缺失 fail-fast（patch 路径）。

## Git / ignore 状态

- 本任务**未执行** git add/commit/push；提交由主会话管理。
- 未修改 Dockerfile、compose.yaml、.env.example、Caddy、entrypoint、ignore 文件、design.md；未读取/列出/访问 `accountFile/`。

## 阻塞与待办

- 本机缺 fastapi/uvicorn/jinja2/cryptography/pytest/httpx，且**禁止联网安装**；真实 AES-GCM 与 FastAPI TestClient 未实测。
- Docker 在当前机器不可用，镜像**尚未构建/运行**；Caddy 未实跑。
- 待授权安装 dev 依赖后补跑真实 AES-GCM/POSIX 权限/TestClient 用例。
- 仍待定格：app 镜像仓库名/tag/digest、请求体与结果字节上限最终值、各模型默认 `response_format`、导入 extractor 最大深度/候选数、上游协议细节。
- Phase 2：临时上传区 + TTL；统一 extractor + CPA/Sub2API/Generic/txt/Session/Codex adapter；CPA/Sub2API **扁平与嵌套**必须同时支持；预览/去重/确认入库/显式更新凭据；丢弃 2FA/邮件凭据/email_key/expired/last_refresh/high_quota/type/chatgpt_user_id/organization_id/expires_at/expires_in/proxies/concurrency/priority/name/platform 等（只统计数量、不记录值）；`disabled` 仅接受明确布尔语义。
- Phase 4 待办：按 Caddy 固定网络显式配置 `--forwarded-allow-ips` 可信代理，不信任任意来源。
