# RUNBOOK（部署运维）

本文件只记录**仓库当前已实现**的运维能力。所有命令均**未在真实 Docker / Debian / HTTPS
环境实测**；下文以 Debian 12 + Docker Compose 为前提，不作为已验证的运行承诺。

## 0. 前提与硬边界

- 两个服务：`app`（只 `expose 8080`，不发布宿主端口）与 `caddy`（80/443、自动 HTTPS）。
- `app` 数据卷固定为 `/data/{db,media,config,secrets,backup}`，与 `app/config.py` 的 `Paths` 一致。
- `app` 容器先以 root 初始化卷目录，随后 `setpriv` 降权到 app UID（10001）运行。
- **禁止**：`docker compose down -v`、`docker volume prune`、`docker system prune --volumes`、
  删除或重建任何具名卷。仓库不提供卷删除能力。
- 维护命令一律在容器内以 app 用户执行；宿主侧只经由
  `docker compose run --rm --no-deps app ...`（不启动 caddy、不发布端口）或
  `scripts/ops.sh` 固定包装。
- `app` 需要**出站**访问 `chatgpt.com` 与 `auth.openai.com`（账号额度/令牌刷新）；
  若目标网络阻断上游，必须在 `.env` 配置 `UPSTREAM_PROXY`（见 §2）。

## 1. 启动与就绪

```sh
cp .env.example .env            # 只填 DOMAIN / PUBLIC_BASE_URL 等非敏感值
# 在 .env 里固定 APP_IMAGE_TAG（示例 0.1.0）：Compose 实际读取这里，build 与 up 都以它为目标
docker compose build app        # 产物 tag = chatgpt2api-lite-app:<APP_IMAGE_TAG>
docker compose up -d --no-build        # 首次部署同时起 app 与 caddy，仍然不做隐式 build
docker compose ps
sh scripts/ops.sh readiness
```

`APP_IMAGE_TAG` 只从 `.env` 读取（对应 `compose.yaml` 的
`image: chatgpt2api-lite-app:${APP_IMAGE_TAG:-0.1.0}`）。**禁止**在有改动的镜像上
执行不带 `--no-build` 的 `docker compose up -d`：那会隐式 build，把当前代码打进当时
生效的 tag（可能是旧 tag），破坏回滚基线。

`readiness` = `python -m app.readiness`：只读检查目录可写、密钥文件存在与权限、
SQLite `integrity_check`、迁移版本；只有输出 `readiness: ok` 才算就绪。
它不监听端口、不生成密钥、不迁移、不写业务数据。

## 2. 维护命令与退出码

只通过固定包装调用（`scripts/ops.sh` 只接受下列形态，不做动态求值、不拼接用户输入）：

| 子命令 | 容器内等价命令 |
|---|---|
| `sh scripts/ops.sh readiness` | `python -m app.readiness` |
| `sh scripts/ops.sh backup-create` | `python -m app.backup create` |
| `sh scripts/ops.sh backup-verify <snapshot>` | `python -m app.backup verify <snapshot>` |
| `sh scripts/ops.sh backup-restore <snapshot> --confirm` | `python -m app.backup restore <snapshot> --confirm` |

`<snapshot>` 只能是单段名 `snapshot-YYYYMMDDTHHMMSSZ-<8hex>` 或 `rollback-...`；
包装脚本先做形态校验，不合法直接返回 `2`，不会调用 Docker。

退出码（直接透传 app 命令）：`0` 成功、`1` 执行失败、`2` 用法错误或缺少 `--confirm`。
错误输出只有固定 `error: <code>`，不含数据库内容、媒体原文、路径或凭据。

**维护态前置（硬要求）**：`backup-restore` 只能在 app 停机时执行。

```sh
docker compose stop app
sh scripts/ops.sh backup-verify <snapshot>       # 先只读校验
sh scripts/ops.sh backup-restore <snapshot> --confirm
sh scripts/ops.sh readiness
docker compose start app
```

包装脚本**不会**替你停止或启动 app（避免恢复失败后自动暴露服务），也不声称
restore 在线安全。`backup-create` 同样建议在静止点（`docker compose stop app` 之后）执行。
`OPS_DRY_RUN=1` 只打印将要执行的固定命令，不调用 Docker，用于本地校验包装逻辑。

## 3. 快照内容与限制

包含：SQLite backup API 一致性副本（`db/app.sqlite3`）、`media/`（排除 `media/tmp`）、
固定字段 `manifest.json`（格式版本、schema 版本、创建时间、相对路径、大小、SHA-256）。

**不包含**：`/data/secrets`（主密钥、初始密码文件）、环境变量、`.env`、
任何凭据样本目录。因此**仅凭快照无法在新机器还原可用实例**，密钥卷必须由部署组织单独保护（§5）。

## 4. 升级 / 回滚 / 数据恢复

### 4.1 升级（先备份，先记旧 tag，再换新固定 tag）

镜像 tag 必须固定为显式版本，禁止 `latest`。Compose 的 `build` 与 `up` 都从 `.env` 的
`APP_IMAGE_TAG` 取目标 tag，所以顺序必须是：**记录旧 tag → 备份 → 把目标 tag 写入 `.env`
→ 用该目标 tag build → `--no-build` 启动**。先 build 再改 tag 会给旧 tag 打进新代码，
回滚基线随即失效。

```sh
# 1) 记录当前固定 tag = 回滚基线，并确认镜像在本地
grep '^APP_IMAGE_TAG=' .env                  # 记下这个值，回滚要用
docker image ls chatgpt2api-lite-app         # 应能看到该 tag

# 2) 静止点备份
sh scripts/ops.sh readiness                  # 升级前基线
docker compose stop app
sh scripts/ops.sh backup-create              # 记下输出里的 snapshot 名

# 3) 先把目标固定 tag 写入 .env（Compose 实际读取的位置），再 build
docker compose config | grep 'image:'        # 确认目标固定 tag 已生效
docker compose build app                     # 产物 = chatgpt2api-lite-app:<目标固定 tag>

# 4) 显式 build 之后才启动，禁止隐式 build
docker compose up -d --no-build app
sh scripts/ops.sh readiness
```

回滚依赖旧 tag 仍在本地（`docker image ls` 可见），否则无法回到旧版本。

### 4.2 代码回滚 ≠ 数据恢复

- **代码回滚**（只换镜像，绝不重新构建）：先停 app，把 `.env` 里的 `APP_IMAGE_TAG` 改回
  第 1 步记录的旧固定 tag，再用 `--no-build` 启动本地已有的旧镜像。

  ```sh
  docker compose stop app
  docker compose config | grep 'image:'      # 确认已指回旧固定 tag
  docker compose up -d --no-build app        # 用本地旧镜像启动，不 build、不 pull
  sh scripts/ops.sh readiness
  ```

  **禁止**在回滚路径执行 `docker compose build` 或 `docker compose pull`：两者都会替换或
  重写旧固定 tag，把回滚基线破坏掉。
- **数据恢复**：`backup-restore`（覆盖数据库与媒体文件），按 §2 维护态流程执行。
- 两者不能互相替代：换回旧镜像不会撤销已写入的数据；恢复数据也不会撤销已运行的代码逻辑。

### 4.3 失败回滚

1. `readiness` 未通过或行为异常 → 先 `docker compose stop app`，避免带病服务继续接收请求。
2. 代码问题 → 按 §4.2 把 `.env` 的 `APP_IMAGE_TAG` 改回旧固定 tag，
   `docker compose up -d --no-build app` 启动，再跑 `readiness`。
3. 数据问题（需要回到快照时刻）→ 按 §2 维护态流程执行 `backup-restore`；
   restore 会在覆盖前自动创建 `rollback-*` 快照，输出会打印其名字，请保留。
4. 仍失败 → 停止操作并保留现场（`app` 保持停机），不要删除卷。

### 4.4 恢复与快照的真实限制

- restore 只支持**当前 schema / 当前布局**：清单 schema 版本或快照内 `schema_migrations`
  与仓库迁移文件不一致时 fail-closed（如 `schema_mismatch`），不做跨版本升级或降级。
- 覆盖顺序 = 校验暂存 → 创建 `rollback-*` → SQLite backup API 覆盖数据库 → 原子替换
  媒体文件 → 复核 schema。数据库与媒体是**两个独立资源**，**不是跨资源崩溃原子**：
  进程在两者之间被杀可能留下“新库 + 旧媒体”或相反的组合；恢复后必须再次 `readiness`，
  异常时用 `rollback-*` 回到覆盖前状态。
- **快照之后产生的数据在恢复后会丢失**（回到快照时刻），快照也不会自动包含创建之后的写入。
  恢复前先对当前状态再 `backup-create` 一次更稳。
- 快照不含密钥：在新卷/新机器恢复后仍需单独恢复密钥卷，否则既有数据无法解密。

## 5. 密钥卷单独保护（本项目不自动化）

`/data/secrets` 不在快照内。本项目提供的 `backup-create` / `backup-restore` 命令
**不包含任何 secrets**，也不覆盖密钥卷。

安全前置（硬要求）：

- 密钥卷必须由部署组织使用其自身批准的、**仓库外**的加密密钥管理与备份流程单独保护。
- **禁止**把密钥卷的明文归档、密钥值或任何敏感备份写入仓库、工作树、`backup` 卷、
  工单或日志。
- **本项目不自动化**密钥卷的备份与恢复，也不提供替代命令或秘密处理路线。
- 密钥卷内含主密钥与初始密码文件，属最高敏感等级：不要用 `cat`/`ls` 打印卷内容，
  也不要通过环境变量传递密钥。
- 需要恢复密钥卷时同样是停机操作（先 `docker compose stop app`），恢复后 `readiness`
  必须通过。

## 6. 部署一致性静态检查

```sh
bash scripts/verify-phase0.sh          # 期望 PHASE0-STATIC-CHECKS: PASS
python -m unittest tests.test_deploy_docs
python -m unittest tests.test_build_pins
```

检查只读仓库文本与结构：`/data` 卷布局与 `Paths` 一致、固定镜像 tag（禁 `latest`）、
`no-new-privileges`、日志轮转、`app` 不发布宿主端口、`backup` 卷存在、Caddy/app 网络边界、
本文件与 `scripts/ops.sh` 的安全关键字、固定 shebang 与可执行位。不联网、不执行 Docker、
不读 `.env`、不读凭据样本目录。

## 7. CI 与镜像发布（GitHub Actions）

仓库有两个 workflow，都在 `.github/workflows/` 下：

1. **`ci.yml` —— 门禁 + amd64 构建检查（非发布）**：`pull_request` 与 `push` 到 `main`
   触发，权限只有 `contents: read`，不读 secrets，不使用 `pull_request_target`。
   - `verify`：Python 3.12 + `pip install -e ".[dev]"` → `bash scripts/verify-phase0.sh` →
     `python -m compileall -q app tests` → `python -m unittest discover -s tests -t .`。
     任一步失败即 CI 失败，没有 `continue-on-error`，也不吞错误。
   - `build`：buildx 构建 `platforms: linux/amd64` 的 `Dockerfile`，`push: false`，tag 为
     `chatgpt2api-lite-app:sha-<commit>`。**没有** QEMU、**没有** registry 登录、不推镜像，
     所以它只证明 amd64 能编出来，不产出可分发的镜像。
2. **`publish-image.yml` —— 构建并推送预构建镜像到 GHCR**：`push` 到 `main`、打 `v*`
   tag、或手动 `workflow_dispatch` 触发；权限 `contents: read` + `packages: write`；
   用 `GITHUB_TOKEN` 登录 `ghcr.io`；buildx 构建 `platforms: linux/amd64` 并 `push: true`，
   镜像为 `ghcr.io/<owner>/<repo>`；tag 由 metadata 生成（分支 / `v*` tag / commit SHA，
   默认分支额外打一个 `latest`）。仓库只做 amd64：服务器若是 arm64，需自行改
   `platforms` 或改用本地构建。

### 7.1 服务器直接用 GHCR 预构建镜像（无需源码构建工具）

公开包可直接 pull；私有包先 `docker login ghcr.io`（用户名 = GitHub 账号，
密码 = 具备 `read:packages` 权限的 PAT）：

```sh
docker login ghcr.io         # 仅私有包需要；公开包可跳过

# 1) 拉取目标镜像（用 SHA 或 v* 版本，禁止浮动 tag）
docker pull ghcr.io/<owner>/chatgpt2api-lite:sha-<commit>

# 2) 重新打成本地固定镜像名：Compose 只认 chatgpt2api-lite-app:<APP_IMAGE_TAG>
docker tag ghcr.io/<owner>/chatgpt2api-lite:sha-<commit> chatgpt2api-lite-app:<APP_IMAGE_TAG>

# 3) 同一个 tag 写进 .env，再 --no-build 启动（禁止隐式 build）
docker compose config | grep 'image:'      # 确认 .env 的 APP_IMAGE_TAG 与上一行一致
docker compose up -d --no-build app
sh scripts/ops.sh readiness
```

升级与回滚顺序仍是 §4.1 / §4.2：`APP_IMAGE_TAG` 只写在 `.env`，启动一律 `--no-build`；
换镜像前照旧先 `backup-create`。

边界说明（务必如实理解）：

- **Actions 失败不阻塞服务器**：`verify` 变红或 `publish` 推不上去时，可以继续用已发布的
  旧 GHCR 镜像，或在服务器/本机按 §4.1 用 `docker compose build app` 本地构建。
- 本机与仓库**未实测** Docker 构建、GHCR 登录/推送与真实服务器拉取；`build` 也只是
  构建检查，不构成任何运行时或架构验证。
- 查看结果：GitHub 仓库的 **Actions** 页，`CI` workflow 看 `verify` 与 `build` 两个 job，
  `Publish image and standalone` workflow 看 `publish` 与 `standalone`；红色表示失败，点开失败步骤看日志（日志不含 secrets）。

### 7.2 单文件部署（推荐给只有 Windows + Debian 服务器的场景）

服务器上不需要 `git clone`、不需要源码、`.env` 或 Caddy 配置文件，也不需要任何构建工具：
整个部署只有一个 `deploy/docker-compose.yml`，镜像是 CI 预构建好的 GHCR 镜像。

1. **下载文件**（服务器不需要登录 GitHub）：
   - GitHub 网页打开 `deploy/docker-compose.yml` → 右上角 **Download raw file**。私有仓库先用浏览器登录
     再下载即可（登录发生在本机浏览器，不涉及服务器）。
   - 也可以在本机（Windows）下载后用 `scp` 传到服务器：

     ```powershell
     scp .\docker-compose.yml user@server:/opt/chatgpt2api-lite/
     ```

2. **只改一处域名**：把顶部的 `x-public-base-url: &public-base-url https://img.example.com`
   改成真实域名。app 的 `PUBLIC_BASE_URL` 与 Caddy 的 `--from` 都引用这个 anchor，其余不用动。
   镜像 tag 按需改：`x-app-image` 里的 `sha-<commit>`。
3. **准备 GHCR 访问**（二选一）：
   - **推荐**：GitHub 仓库 → **Packages** 把镜像包设为 **Public**，服务器直接部署，无需 `docker login`。
   - 保持 **Private**：在服务器执行一次 `docker login ghcr.io`（用户名 = GitHub 账号，密码 = 具
     `read:packages` 权限的 PAT）。登录凭据会持久化保存，**不是每次部署都要登录**。

   ```sh
   cd /opt/chatgpt2api-lite
   docker compose -f docker-compose.yml up -d
   docker compose -f docker-compose.yml ps
   ```

   首次启动后按 §8 第 2 步登录后台；初始口令在密钥卷 `/data/secrets/admin-initial-password.txt`。
4. **更新**：改 `x-app-image` 的 tag，再执行 `docker compose -f docker-compose.yml up -d`。
   备份与禁止事项不变：换镜像前先 `docker compose run --rm --no-deps app python -m app.backup create`
   （见 §3 / §4.1）；任何情况下禁止 `docker compose down -v`（会连同 7 个具名卷一起删除）。
5. **边界**：这是预构建镜像，服务器**不构建**、不拉源码、不需要 `.env` 或 Caddy 配置文件；
   Caddy 用 `caddy reverse-proxy --from <域名> --to app:8080` 自动申请/续期证书，
   所以改域名或 tag 后必须重新 `up -d` 让配置生效。本方案同样**未在真实服务器实测**。

### 7.3 GitHub Actions 编译 Linux 单文件程序（screen 运行，无 Docker）

在 GitHub 仓库 **Actions → Publish image and standalone** 中打开运行记录，等待 `standalone` job 成功后下载 artifact `chatgpt2api-lite-linux-amd64`（zip）。解压 zip 后得到 `chatgpt2api-lite-linux-amd64.tar.gz`，再 `tar -xzf` 即可得到 `chatgpt2api-lite` 和 `config.json`。将两者传到 Debian 12：

```sh
scp chatgpt2api-lite config.json user@server:/opt/chatgpt2api/
ssh user@server
cd /opt/chatgpt2api
chmod +x chatgpt2api-lite
```

编辑 `config.json` 中的 `public_base_url` 为真实 HTTPS 地址。`host` 默认 `127.0.0.1`；若使用 Caddy、Nginx 或 Cloudflare 反向代理，请保持该默认值。服务必须位于 HTTPS 后面，因为管理 Cookie 使用 Secure 属性。Caddy 单机示例（不需要 Docker）：

```caddyfile
img.example.com {
    reverse_proxy 127.0.0.1:8080
}
```

```sh
apt install -y screen
mkdir -p data
screen -dmS chatgpt2api sh -c 'cd /opt/chatgpt2api && ./chatgpt2api-lite >> data/app.log 2>&1'
screen -r chatgpt2api
```

脱离会话按 `Ctrl-A` 后按 `D`；停止服务：

```sh
screen -S chatgpt2api -X quit
```

数据全部保存在 `data/`（db、media、config、secrets、backup），程序不会写入系统其他目录。更新时先停止 screen，再只替换 `chatgpt2api-lite` 二进制（`config.json` 和 `data/` 不动），然后按上述命令重新启动；数据库迁移会自动执行。卸载时停止 screen，并确认已备份后执行：

```sh
rm -rf /opt/chatgpt2api # 禁止在未确认备份时执行
```

构建运行于 Ubuntu 22.04，以保证与 Debian 12 的 glibc 兼容；仅支持 amd64。本方案未在真实服务器实测。GitHub artifact 有保留期限，长期保存请下载留存。此方案不使用 Docker；§7.1/§7.2 Docker 方案仍保留。

## 8. 上游图片链路（账号、代理与冒烟）

真实图片服务依赖“已导入的真实账号 + 可出站的上游网络”：

1. **配置代理（可选但常见）**：上游被网络阻断时在 `.env` 设置
   `UPSTREAM_PROXY=socks5h://host:port`（或 `http://` / `https://`）；单文件部署时直接取消
   `deploy/docker-compose.yml` 中 `UPSTREAM_PROXY` 那一行的注释；独立程序则修改
   `config.json` 的 `upstream_proxy`。然后重启 app（Docker 用
   `docker compose up -d --no-build --force-recreate app`，独立程序按 §7.3 重启 screen）。
   仓库**不**内置代理池、自动轮换或风控规避。
2. **登录后台**：初始用户名/密码均为 `admin`，首次登录强制修改用户名和密码；初始密码文件位于数据目录的 `secrets/admin-initial-password.txt`（Docker 为 `/data/secrets/`，独立程序为 `data/secrets/`）。
3. **导入账号**：登录后台 → 「账号」→「导入」，上传 CPA / Sub2API / generic JSON / txt /
   session / codex 格式文件；页面只显示计数与固定原因标签，不显示凭据、邮箱或新账号 ID。
4. **验证账号**：账号列表点「刷新」，会真实刷新 access token 并读取生图额度；
   「额度快照」列显示「剩余 N」/「未知」/「无」。刷新成功即说明 token 与上游网络可用。
5. **调用 API**：

```sh
# 后台「设置」页创建 API Key（明文只显示一次）
curl -sS https://$DOMAIN/v1/models   -H "Authorization: Bearer $API_KEY"
curl -sS https://$DOMAIN/v1/images/generations   -H "Authorization: Bearer $API_KEY" -H 'Content-Type: application/json'   -d '{"prompt":"画一只戴墨镜的橘猫","model":"gpt-image-2","n":1,"size":"1024x1024","response_format":"url"}'
```

返回的 `data[].url` 是稳定媒体地址（随机 32hex ID 即能力凭据，
默认 600 秒，上限 3600 秒）；需要字节时用 `"response_format":"b64_json"`。

6. **令牌过期与刷新**：账号 access token 临近过期时自动用 refresh token 兑换；
   若账号状态变为「异常」且生成返回 `upstream_auth_failed`，通常表示 refresh token
   已被消费/失效（第三方导出工具常见），请重新导出并导入账号，或重新登录获取新 token。
7. **上游失败语义**：无可用账号 → `503 no_available_account`；额度用尽 →
   `429 insufficient_quota`（带 `Retry-After`）；上游拒绝内容 → `400 content_policy_violation`；
   超时 → `504 upstream_timeout`；并发闸门等待超时 → `429 queue_full`。响应体不含上游原文。
8. **后台维护与账号恢复**：
   - `REFRESH_ACCOUNT_INTERVAL_MINUTES`（默认 5，0=关闭）定期刷新额度/临期令牌并做 refresh token 保活；
   - `MEDIA_CLEANUP_INTERVAL_MINUTES`（默认 30，0=关闭）清理到期/遗留媒体，空间低于运行时阈值时删除最旧的非永久图片；
   - 账号页支持批量刷新/启停、导出（含凭据附件）、凭据编辑、每账号代理；
   - 密码新增/重登使用 Auth0 + sentinel；遇到 MFA/邮箱验证码会明确失败（不自动取码），需人工处理后再导入。
9. **远端拉号**：账号页「远端来源」可一次性从 CPA（Bearer secret）或 Sub2API（x-api-key）拉取并导入，不保存服务器地址/密钥，重复账号跳过。
10. **异步任务与流式**：`POST /api/image-tasks/generations|edits` 返回 202，`GET /api/image-tasks[/{id}]` 查询进度/结果；超时任务不提供续轮询；同步端点支持 `stream: true` 的 SSE（`image.generation.chunk`/`result`/`[DONE]`）。
11. **浏览器/文本导入与 OAuth**：账号页「导入」→「浏览器/文本导入」，支持 Token 行、Session JSON、Codex auth.json、账号 JSON；OAuth 页生成授权链接，浏览器登录后把回调 URL 或 code 粘回兑换。无 MFA 账号可直接成功；MFA 账号会提示人工处理。
12. **远端来源**：账号页「远端来源」可持久化添加 CPA/Sub2API 服务器（密钥加密保存），拉取文件/账号列表后勾选导入，后台任务带进度；重复账号自动跳过。
13. **媒体地址**：生成结果返回 `https://$DOMAIN/media/images/<32hex>` 稳定地址（ID 即能力凭据），不接受任何 query；管理面下载直接返回附件。
14. **手工冒烟（可选，需要真实账号文件）**：在仓库根目录、已安装 `fastapi`/`httpx`/`curl-cffi`
   的环境里运行：

```sh
PUBLIC_BASE_URL=https://api.example.test UPSTREAM_PROXY=socks5h://127.0.0.1:10808 python scripts/smoke_upstream.py --account-file /path/to/account.json --data-dir .smoke-data --keep
```

成功输出 `SMOKE-OK`，并打印媒体字节数、MIME 与账号额度；脚本不打印 token/密码。
`.smoke-data/` 已在 `.gitignore` 中，验证后可自行删除。

> 已在本机（Windows + 本地 SOCKS5 代理）用真实账号验证生成、编辑、`n=2`、`b64_json`、
> 额度刷新与稳定媒体 URL；**未**在真实 Docker/Debian/Caddy/HTTPS 与 arm64 实机验证。
> `curl-cffi` 的 manylinux wheel 由 `pyproject.toml` 安装，镜像内不需额外 apt 依赖，
> 但该结论同样未在真实镜像构建中实测。
