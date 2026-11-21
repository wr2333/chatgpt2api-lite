# Debian 12 独立程序部署运维

本指南面向 Debian 12 amd64，使用 GitHub Actions 构建的 Linux 单文件程序，并以 `screen` 运行。**不使用 Docker。**部署及 HTTPS 示例尚未在真实 Debian 服务器或公网环境实测。

> **当前为 demo 目标 schema，不兼容旧数据。** 必须使用全新的 `data/` 目录；旧 `data/`（包括曾经应用过 0012 的库）不要直接升级。先备份，再清空/重建 `data/`。

## 前提与下载

在 GitHub 仓库打开 **Actions → Build standalone**，选择成功的运行记录并下载 `chatgpt2api-lite-linux-amd64` artifact。解压下载的 zip；其中包含 tar.gz，再解压 tar.gz，得到 `chatgpt2api-lite` 和 `config.json`。构建目标为 Linux amd64；Debian 服务器应为 Debian 12 amd64。

在本机将文件上传到服务器（可按实际用户名、主机名和目录调整）：

```sh
scp chatgpt2api-lite config.json user@server:/opt/chatgpt2api-lite/
ssh user@server
cd /opt/chatgpt2api-lite
chmod +x chatgpt2api-lite
```

安装并使用 `screen`：

```sh
sudo apt update
sudo apt install -y screen
```

## 配置

编辑部署目录中的 `config.json`：

- `public_base_url`：对外 HTTPS 地址，例如 `https://img.example.com`。
- `host`：监听地址，默认 `127.0.0.1`；仅在明确需要时修改。
- `port`：监听端口，默认 `8080`。
- `data_dir`：数据目录，默认 `data`，相对于 `config.json` 所在目录。
- `upstream_proxy`：可选的全局上游 HTTP/SOCKS 代理地址；账号级代理已移除，导入账号中的 `proxy` 字段会被丢弃；不需要代理时留空。
- `log_level`：日志级别，默认 `info`；可选 `critical`/`error`/`warning`/`info`/`debug`/`trace`（大小写不敏感），其中 `trace` 最详细。
- `log_file_max_mb`：`data/app.log` 单个文件的上限（整数 MB），默认 `10`，允许范围 1..1024。
- `log_file_count`：日志文件总个数（含当前文件），默认 `5`，允许范围 1..50。日志按大小轮转写入 `app.log`、`app.log.1` … `app.log.<count-1>`，日志总占用约为 `log_file_max_mb * log_file_count`；`log_file_count=1` 时只有一个文件，达到上限后截断重写。

后台账号巡检默认每 30 分钟一次；可在管理页「设置 → 账号巡检间隔（分钟）」修改，保存后动态生效（0 关闭，范围 0..1440）。未保存该项时回退环境变量 `REFRESH_ACCOUNT_INTERVAL_MINUTES`（0 关闭，范围 0..1440）；该项不是 `config.json` 字段。
管理页 OAuth 导入仍使用 `app/upstream/oauth_login.py`；未接入的通用 `OAUTH_*` 配置/`OAuthService` 已移除。`quality`/`size` 目前在 ChatGPT web 链路只能作为提示词提示，`response_format`/`stream` 是本服务的响应行为，不是上游结构化参数。

首次启动的管理员用户名和密码均为 `admin`。首次登录后立即修改密码。请不要将部署配置、密钥或数据备份提交到仓库。

## 启动、查看与停止

在部署目录启动：

```sh
cd /opt/chatgpt2api-lite
mkdir -p data
screen -dmS chatgpt2api ./chatgpt2api-lite 2> data/startup.log
```

直接执行 `./chatgpt2api-lite` 即会读取同目录的 `config.json` 并把日志写入 `data/app.log`（目录不存在时自动创建），不依赖 shell 的 `>>`。应用日志由程序自己写入 `data/app.log`，按 `log_file_max_mb` 与 `log_file_count` 轮转；`data/startup.log` 每次启动覆盖，只保留启动前/启动失败时的 stderr 错误（例如配置无效导致无法启动）；正常运行时查看 `app.log` 即可。

查看运行会话：

```sh
screen -r chatgpt2api
```

从会话脱离但保持程序运行：按 `Ctrl-A`，再按 `D`。查看日志：

```sh
tail -f /opt/chatgpt2api-lite/data/app.log
cat /opt/chatgpt2api-lite/data/startup.log
```

停止程序：

```sh
screen -S chatgpt2api -X quit
```

## HTTPS 反向代理

管理 Cookie 使用 `Secure` 属性，管理页面必须通过 HTTPS 访问。可在服务器上使用 Caddy 或 Nginx，或使用 Cloudflare 提供 HTTPS 入口并将流量安全地转发至服务器。反向代理目标为 `127.0.0.1:8080`；保持 `host` 为 `127.0.0.1`，避免将服务端口直接暴露到公网。请正确配置代理的 Host 和转发协议头，使应用识别外部 HTTPS 地址。

## 数据、更新与备份

默认数据目录为 `data/`，其内容包括：

```text
data/
├── app.log
├── startup.log
├── db/
├── media/
├── config/
├── secrets/
└── backup/
```

本次为 demo 目标 schema（迁移链 0001–0011），**必须使用全新的 `data/` 目录**。旧 `data/`（包括曾经应用过 0012 的库）不兼容，不要直接升级；先停机备份，再清空/重建 `data/`，只复用 `config.json`。

备份应在停机后进行，将 `data/` 与 `config.json` 一并打包，并把备份保存在仓库和部署目录之外的安全位置：

```sh
cd /opt/chatgpt2api-lite
screen -S chatgpt2api -X quit
tar -czf /safe/external/path/chatgpt2api-backup.tar.gz data config.json
```

`data/secrets` 含敏感密钥，备份应限制访问并妥善保护；不得将其提交到代码仓库或保存到仓库内。确认备份可用后，将旧数据目录移走并创建空目录（若设置了其他 `data_dir`，以实际路径为准）：

```sh
cd /opt/chatgpt2api-lite
mv data data.old-20261119
mkdir -p data
```

随后替换 `chatgpt2api-lite` 二进制并按启动步骤运行。旧目录保留用于回滚或取证，不要把它直接放回 `data/` 给本版使用。

## 卸载

先停止 screen 会话；确认所需备份已保存到仓库外，然后删除整个部署目录：

```sh
screen -S chatgpt2api -X quit
rm -rf /opt/chatgpt2api-lite
```

## 上游代理、账号与 API 使用

若服务器无法直连所需上游服务，在 `config.json` 的 `upstream_proxy` 设置可用代理地址，并确保该地址仅对受信任人员可见。账号导入和管理在管理页面完成；API 调用使用管理页面创建的 API Key，并按项目 API 文档配置请求地址和认证。妥善保护账号凭据、管理员密码和 API Key，不要写入日志或仓库。

导入页“密码登录”需要邮箱 + 密码 + TOTP Base32 secret（无 2FA 可留空；账号启用 2FA 时必填）。账号编辑页可补/替换 TOTP secret，留空表示不修改且不回显。OAuth callback 导入不含密码/TOTP，需在账号编辑页补录后，自动重登才可能工作。手动“重登”和后台自动重登都使用已保存的邮箱+密码+TOTP；自动重登仅由后台巡检在明确的 auth/token 失效时触发，失败冷却 30 分钟、24 小时内最多 3 次，最迟约一个巡检周期（默认 30 分钟）后尝试。邮箱 OTP、短信和 passkey 不会自动处理。已用真实账号验证邮箱+密码+TOTP 登录；自动重登服务路径已真实验证，后台巡检定时触发时序未单独实测。

## 故障排查

- 无法启动：检查二进制是否为 Linux amd64、是否具有执行权限，以及 `config.json` 是否有效。
- 无法启动或无法访问管理页面：检查 screen 会话、`data/startup.log`（本次启动前的 stderr 错误）和 `data/app.log`，确认代理目标端口、`public_base_url` 与 HTTPS 配置一致。
- 上游请求失败：检查服务器出站网络；需要时检查 `upstream_proxy` 配置及代理可达性。
- 更新后异常：停止程序，恢复先前备份的二进制；`config.json` 可复用，`data/` 必须是全新空目录。
- 遇到数据问题：停止程序后从仓库外备份取回需要的数据文件；不要直接把旧 `data/` 放回给本版使用，旧 schema 不兼容。

本指南中的命令和部署步骤尚未在真实 Debian 12 服务器、HTTPS 反代或公网环境实测，**未实测**项不应视为已验证。
