# 项目记忆 — chatgpt2api-lite

最后更新：Phase 0 最后加固修订完成（计划文档 v1.6）

## 决定（v1.4 冻结 + v1.5/v1.6 修订，见 IMPLEMENTATION_PLAN §3.4 / 变更记录）

- 栈：Python 3.12（`python:3.12-slim-bookworm`）+ FastAPI/Uvicorn **单 worker**；Jinja2 服务端模板 + 原生 JS/CSS，无 Node/React。
- DB：标准库 `sqlite3`，WAL、`foreign_keys=ON`、`busy_timeout=5000`；forward-only SQL 迁移（`app/migrations/NNNN_name.sql` + `schema_migrations`，每个迁移单事务并记录版本）；只读连接 URI 由 `Path.as_uri()` 生成并加 `?mode=ro`，空格/`?`/`#` 均正确百分号编码。
- 加密：AES-256-GCM，12 字节随机 nonce，带 `key_version`，AAD 绑定 field/record_type/record_id/key_version；密钥 32 字节，`field-encryption.key` / `media-signing.key` 仅不存在时生成；`EncryptedField` 强制 nonce/ciphertext 为 bytes/bytearray 并规范为 bytes；`key_version` 只接受真正 `int`（拒绝 bool/str/float，禁止 `int()` 截断）。
- 密钥权限（v1.5 收紧，v1.6 fail-fast）：POSIX 生产只接受 **`0400` + 属主 = app 运行 UID**；`0440`/组读/`0644` 一律拒绝。bootstrap 在 ensure 后必须校验两把密钥的**长度和权限**，既有坏长度/不合规权限也立即阻止启动（先于打开 DB）；`allow_non_posix=True` 仅供本机 fake-data 单测，`app/main.py` 绝不传。
- entrypoint 元数据语义（v1.6 文档修正）：把密钥目录内**所有既有文件**的属主/模式**归一化**为 app UID + `0400`，**只改元数据、绝不修改内容**；不再使用“仅权限校验/不重写”的矛盾表述。
- 部署：Caddy 2.8.4-alpine 只做 TLS/反代；app 不发布宿主端口；app 接入 `internal`（Caddy↔app）+ **`egress`（非 internal，仅出站、只连 app、无入口、无代理）**；Caddy 只接 `edge`+`internal`。Dockerfile 保留单 worker + `--proxy-headers`，**不设 `--forwarded-allow-ips "*"`**；Phase 4 再按 Caddy 固定网络收紧可信代理。
- 资源上限：`MAX_BODY_BYTES`（Caddy/app 一致）+ `RESULT_MAX_BYTES`（compose 显式传 `${RESULT_MAX_BYTES:-8388608}`，`.env.example` 非敏感默认 8388608，`app/config.py` 读取）。
- 就绪检查：容器内 exec `python -m app.readiness`，不监听 HTTP、不生成密钥、不写业务记录、迁移状态走显式 `read_only=True`（不执行 `CREATE TABLE IF NOT EXISTS`；缺 `schema_migrations` 报明确错误）、目录可写检查不创建/删除 probe 文件。精确文案：**本服务不建表、不写 probe 或业务数据；SQLite 只读 WAL 打开可能产生自身 `-wal`/`-shm` 辅助文件**，不声称绝对零文件影响。
- 对外不提供 `/healthz`、`/docs`、`/redoc`、`/openapi.json`；Phase 0 应用**不注册任何路由**（无路由装饰器/APIRouter）。

## Phase 0 已建骨架

- `pyproject.toml`：`packages = ["app", "app.security"]`，package-data 含 templates/static/migrations；dev extra 仅 pytest+httpx（Dockerfile 只装 `project.dependencies`）。
- `app/config.py`（环境校验，PUBLIC_BASE_URL 强制 https/无 query/fragment，数值正整数）、`app/db.py`（WAL/外键/busy_timeout、`read_only_uri()`）、`app/migrate.py`（`applied_versions(..., read_only=True)` / `state(..., read_only=True)` / `schema_table_exists`）、`app/migrations/0001_init.sql`（仅 `app_meta`/`settings`）。
- `app/security/keys.py`（严格 0400+UID）、`app/security/aead.py`（bytes 强制、严格 int key_version）、`app/logging.py`（redact_text / redaction_processor / RedactingFormatter）。
- `app/bootstrap.py`（目录 → 两把密钥生成+生产规则校验 → 迁移；校验失败 fail-fast）、`app/readiness.py`（只读检查）、`app/main.py`（lifespan 仅 bootstrap，docs/redoc/openapi 全关，不传 `allow_non_posix`）。
- `scripts/entrypoint.sh`：`umask 077`；`$DATA_DIR` 根与一级目录均 chown app UID:GID + 0750；不对 media 等大卷递归 `chown -R`；secrets 目录 0700，其中一级既有文件归一化为 0400+app 属主（不改内容）。
- `compose.yaml`：app 无 ports，仅 expose 8080；网络 internal+egress；Caddy edge+internal；`RESULT_MAX_BYTES` 显式传入。
- `scripts/verify-phase0.sh`：新增 Dockerfile 无 `forwarded-allow-ips`、main 无路由装饰器/`APIRouter`、docs/redoc/openapi 全关、main 不传 `allow_non_posix`、readiness/migrate/db 只读路径最小静态约束、bootstrap 密钥校验存在性检查。
- `app/templates/base.html`、`login.html`、`app/static/app.css`、`app.js`：仅占位。
- `tests/`：config、migrate、keys、aead、logging、readiness、app、bootstrap、db 九组；新增既有坏长度密钥阻止启动、非 POSIX 默认拒绝、错误消息不含密钥、main 不传放宽参数、只读 URI 编码、`from_dict` 拒绝 bool/str/float 等用例。

## Git / ignore 状态

- `.gitignore` / `.dockerignore` 已含 `accountFile/`（本任务未改动），Dockerfile 不 COPY 该目录；`scripts/verify-phase0.sh` 覆盖并 PASS。
- 仓库提交状态由主会话管理；本任务禁止 add/commit/push，未执行。

## 验证状态（真实结果）

- `python -m compileall -q app tests`：OK。
- `python -m unittest discover -s tests -t .`：91 tests OK，25 skipped。
  - skip 原因：本机未安装 `cryptography`（AEAD 组 16 个）、`fastapi`/`httpx`（TestClient 组 4 个）、POSIX-only 权限/目录用例 5 个。
- `bash scripts/verify-phase0.sh`：`PHASE0-STATIC-CHECKS: PASS`（含新增 forwarded-allow-ips、main 路由/文档端点、只读路径与 bootstrap 校验检查）。
- 未验证：Docker 构建/运行（当前机器 Docker 不可用）、Caddy 配置实跑、AEAD 加解密与 FastAPI TestClient 实测（缺依赖，禁止联网安装）、POSIX 权限实测（Windows 主机）。
- 备注：readiness 以只读 URI 打开 WAL 库时，SQLite 自身会生成 0 字节 `-wal` 与 `-shm`（非本模块临时文件）；单测已排除该两项断言，并断言无 probe 文件、无新增其他文件。

## 阻塞与待办

- 本机缺 fastapi/uvicorn/jinja2/cryptography/pytest/httpx，且**禁止联网安装**；Docker 在当前机器不可用，镜像**尚未构建**。
- 待授权后：安装 dev 依赖跑全量测试（含 AEAD/TestClient/POSIX 权限）。
- 仍待定格：app 镜像仓库名/tag/digest、请求体与结果字节上限最终值、各模型默认 `response_format`、导入 extractor 最大深度/候选数、上游协议细节。
- Phase 4 待办：按 Caddy 固定网络显式配置 `--forwarded-allow-ips` 可信代理，不信任任意来源。
- 下一步：Phase 1 —— accounts / account_secrets / settings schema 与迁移、状态机、字段级加密入库、审计日志。
