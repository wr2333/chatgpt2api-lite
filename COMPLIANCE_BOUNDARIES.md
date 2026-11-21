# 实现状态与边界（真实上游图片服务）

最后更新：2026-11-21

- **版本：** v3.12（删除未接入的 queue.capacity、OAuthSettings/OAuthService 假接口、Settings.app_uid/gid 死字段与 UPSTREAM_MODEL；移除 API/task 的 token usage；真实账号验证表明 web conversation 不接受 quality/size/response_format/stream 硬参数，暂保留 prompt/本地语义；全量测试 1142。）历史：v3.9（真实 TOTP 验证：邮箱+密码+TOTP 登录成功并取得 user info；自动重登服务路径已用临时库真实登录验证；后台巡检触发时序未单独实测；全量测试 1197。）历史：v3.8（demo 目标 schema：迁移链固定 0001–0011（不含 0012），`accounts.proxy` 不存在，旧 data 不兼容；账号巡检默认 30 分钟；密码登录/导入支持 TOTP，手动/后台自动重登；全量测试 1197。）历史：v3.7（移除每账号代理，当时迁移至 0012；更新图片状态、账号保活口径与管理面展示；全量测试 1152。）v3.6（本轮在 v3.5 真实上游基础上补齐：quality/mask 语义、账号凭据替换与掩码邮箱、每账号代理/统计/批量操作、后台账号刷新与媒体清理、JSON/URL 图片输入、CORS、重试/看门狗、稳定媒体 URL、图片库缩略图/标签/日期筛选/ZIP/统计/压缩/腾空间、异步任务 API、图片 SSE、动态模型目录、调用日志、密码登录/重登、CPA/Sub2API 远端拉号；v3.2 补齐 OAuth 授权码登录页面、浏览器/文本导入页、CPA/Sub2API 持久化来源管理（加密密钥/拉取列表/后台导入）；v3.3 做简洁化：删除一次性下载令牌/旧签名 URL/自动腾空间/孤儿清理/登录失败锁定/任务续轮询/上游会话恢复/urllib 兜底等多余防御与兜底，保留真实链路必需的重试、凭据加密和固定错误；v3.4 清理下载令牌表；v3.5 改为“用户名 + 密码”登录并重做管理面 UI；v3.6 初始用户名/密码均为 `admin`（首次登录强制改密）、改密页可同时改用户名和密码、浏览器/文本导入与 OAuth/密码登录合并到导入页、账号/图片筛选改主按钮、设置 API 密钥表单同行。）
- **管理面登录：** 用户名 + 密码（初始用户名/密码均为 `admin`，首次登录强制改密）；**管理面路由：** 48 条；**对外 API：** `/v1` 3 条 + `/api/image-tasks` 4 条 + 公开媒体 1 条；`/static` 唯一静态挂载。
- **真实上游验证：** 生成/编辑/mask/quality、异步任务、SSE、稳定媒体 URL、额度刷新与扣减、图片库缩略图/ZIP/统计/压缩均已实测；refresh token 轮换已实测；邮箱+密码+TOTP 登录已实测成功并取得 user info（plan free、quota 5）；自动重登服务路径已用临时库真实登录验证，后台巡检触发时序未单独实测。
- **维护人：** Master（最终确认）· **执行人：** worker / reviewer

## 当前摘要

- **数据兼容：** 当前为 demo 目标 schema，迁移链为 **0001–0011**，没有 0012；`accounts.proxy` 不存在。只支持全新 `data/`，旧 data（包括曾应用 0012 的库）不能直接升级，部署前必须备份后清空/重建 `data/`。
- **服务可用**：导入/密码登录账号后，可通过同步或异步方式生成/编辑图片；支持 `url`（稳定地址）与 `b64_json`、`n` 1..4、`quality`、`mask`、JSON 图片 URL/base64、SSE。
- **账号运维**：密码+TOTP 登录来源显示为 TOTP；登录、重登和成功生成后都会尽力刷新额度，账号页无需手动刷新；设置页可选择路由策略“轮询”（默认，按最久未刷新轮转）或“填充”（优先固定同一个 active 账号，额度耗尽后切下一个）。后台额度/账号巡检默认每 30 分钟；设置页「账号巡检间隔（分钟）」可在 0..1440 调整（0 禁用），保存后动态生效；未保存时回退 `REFRESH_ACCOUNT_INTERVAL_MINUTES`；保活候选按 `account_secrets.refresh_token.updated_at` 超过 3 天判断；生成请求仍会惰性刷新 token。支持单账号/批量刷新、启停、导出、凭据编辑、掩码邮箱、成功/失败统计。账号页已无“代理”和“上次刷新”列，显示“刷新剩余”（如 `1d12h30m`），时间格式 `2026-11-19 13:32:37`。
- **密码登录/导入**：导入页“密码登录”为邮箱 + 密码 + TOTP（Base32 secret，可空；账号启用 2FA 时必填）；保留 OAuth callback 登录。账号编辑页可补/替换 TOTP secret，留空不修改、不回显。OAuth callback 导入不含密码/TOTP，需在账号编辑页补录后才能自动重登。
- **TOTP 自动重登**：已实现手动“重登”与后台自动重登。自动触发仅针对明确的 auth/token 失效（refresh token/401），不因额度耗尽、内容策略或普通网络错误触发。失败后冷却 30 分钟；24 小时内自动尝试最多 3 次；成功清零并恢复 active。手动按钮绕过冷却，但同样记录状态。必须保存邮箱+密码；TOTP 只有存在时才能通过 2FA；没有 TOTP 的 MFA 账号仍无法自动重登，邮箱 OTP、短信、passkey 不自动处理。自动重登由后台巡检处理，最迟约一个巡检周期（默认 30 分钟）后尝试，不是请求内立即重登。
- **媒体运维**：稳定 URL（随机 ID 即能力凭据）、缩略图、日期/状态/格式筛选、ZIP、统计、PNG 压缩、定时清理。
- **明确未实现**：浏览器自动化、第三方验证码/Arkose 服务、邮箱/短信/passkey 验证自动输入、代理池/自动轮换、文本对话/流式文本、外部 broker/多 worker、外部数据目录删除。
- **外部验证**：独立程序已在 Debian 12 实测运行；Caddy/HTTPS 反代与 GitHub Actions 首次真实构建仍待验证。

## 能力清单

| 编号 | 能力 | 状态 | 说明 |
|---|---|---|---|
| **F1** | 真实凭据读取/加密 | 已实现 | 导入/密码登录/OAuth 凭据（含密码、TOTP）只写入 `account_secrets` AEAD 密文；生成时按单账号临时解密；输出/日志不含 token |
| **F2** | 真实凭据端到端 | 已实现（本机实测） | `scripts/smoke_upstream.py`、`scripts/smoke_features.py` |
| **F3** | 人机挑战/PoW | 部分实现 | sentinel PoW 与 turnstile 本地求解；不接第三方验证码服务，Arkose 固定失败 |
| **F4** | MFA/邮箱取码 | 部分实现 | 密码登录支持 Base32 TOTP secret（有 2FA 时必填）；邮箱 OTP、短信、passkey 未实现，遇 `email_otp_verification` 等仍返回固定 `need_verification_code` |
| **F5** | 浏览器自动化/伪装 | 未实现 | 无浏览器依赖；仅 HTTP + 浏览器 TLS 指纹 |
| **F6** | 出口网络 | 部分实现 | 仅全局 `UPSTREAM_PROXY`（`settings.upstream_proxy`，默认留空）；无每账号代理/代理池 |
| **F7** | OAuth 令牌兑换 | 已实现（授权码页面） | refresh_token 兑换、邮箱+密码+TOTP 登录、OAuth 授权码页面（PKCE/state/回调粘贴/兑换）；邮箱 OTP/短信/passkey 不自动处理 |
| **F8** | 真实上游图片 adapter | 已实现 | bootstrap → sentinel → conduit → 上传 → SSE/轮询 → 下载 |
| **F9** | 文本对话/公共探测 | 未实现 | 无 chat/responses/anthropic/health；图片 SSE 已实现 |
| **F10** | Token 导出/明文展示 | 未实现 | 仅管理面显式导出（附件下载）；页面不展示 token |
| **F11** | 图片 API | 已实现 | 生成/编辑/模型；`n`、`quality`、`mask`、`url`/`b64_json`、SSE、异步任务 |
| **F12** | 媒体存储/交付/运维 | 已实现 | 稳定 URL、缩略图、日期筛选、ZIP、压缩；图片状态仅“活跃/已删除”，过期图在启动、定时清理、打开图片页时软删除；统计仅显示活跃数量/占用空间和已删除数量，字节显示如 `264.4KB` |
| **F13** | 管理面 | 已实现 | 账号/上传与浏览器导入/OAuth/密码登录（TOTP）/批量/导出/远端来源/图片库/日志/设置（48 条路由；设置页含路由策略） |
| **F14** | 刷新、额度与重新认证 | 已实现 | 登录/重登/成功生成后即时刷新额度；定期巡检默认 30 分钟（设置页可调，0 禁用）、401 强制刷新；保活候选按 `account_secrets.refresh_token.updated_at` 是否超过 3 天判断（不按 `last_refresh_at`）；手动/后台自动重登使用已保存邮箱+密码+TOTP，自动仅针对 auth/token 失效，冷却 30 分钟、24 小时最多 3 次；真实 TOTP 登录已实测，后台巡检触发时序未单独实测；邮箱 OTP/短信/passkey 不自动处理 |
| **F15** | 异步任务与并发 | 部分实现 | 进程内线程任务 + 账号巡检（含自动重登）/媒体清理/远端导入线程；无 broker/多 worker；重启未完成任务标记失败；无续轮询 |
| **F16** | 外部数据目录删除 | 未实现 | 不提供数据目录删除能力 |

## 错误与安全语义

- 固定 code：`upstream_error`(502)、`upstream_timeout`(504)、`upstream_auth_failed`(502)、`insufficient_quota`(429)、`content_policy_violation`(400)、`no_image_generated`(502)、`no_available_account`(503)、`queue_full`(429)、`media_storage_full`(507)、`media_storage_failed`(500)、`task_not_found`(404)。
- 密码、token、prompt 不写日志；日志只记录端点/模型/耗时/错误码/图片数/掩码账号。密码、TOTP 等凭据只以 AEAD 密文存于 `account_secrets`（含 `totp_secret` 字段），无明文列。
- 当前为 demo 目标 schema：迁移链 0001–0011，无 0012；`accounts` 无 `proxy` 列。旧 data 不兼容，需备份后清空/重建 `data/`。
- 媒体 URL 使用随机 32hex ID（能力凭据），不接受 `exp+sig` query；管理面下载直接返回附件。
- 上游 HTTP/OAuth/密码登录/远端拉号/图片输入均使用全局 `settings.upstream_proxy`（`UPSTREAM_PROXY`，默认留空）；账号表无代理列，账号编辑/密码登录/导入页无代理输入，导入的 `proxy`/`proxy_url`/`proxyUrl` 已知字段静默丢弃。账号状态迁移仍走既有白名单与审计。

## 维护规则

1. 修改本清单必须同步 `memory.md`，并经 Master 确认。
2. 新增上游能力必须保持：凭据只按单账号临时解密、错误固定 code、结果只经媒体服务落盘。
3. 版本号、最后更新日期与互链保持一致。

## 变更记录

| 日期 | 版本 | 变更 |
|---|---|---|
| 2026-11-21 | v3.12 | 删除 queue.capacity 设置项；移除未接入的 `app/oauth`、`OAuthSettings`、`OAUTH_*` 配置与对应测试（迁移 0003/oauth_sessions 表保留）；移除 Settings.app_uid/app_gid 与 UPSTREAM_MODEL；同步 API/task 不再返回 token usage；真实账号测试 web conversation 硬参数不生效（Codex Images 对 free 账号 403，官方 Images API 401），因此 quality/size/response_format/stream 暂保持 prompt/本地语义；全量 `Ran 1142 tests, OK (skipped=16)`、`verify-phase0.sh` PASS。 |
| 2026-11-21 | v3.11 | 运行参数新增账号巡检间隔（默认 30 分钟、0 禁用、最大 1440）并由 `AccountWatcher` 动态读取；adapter 按目录 entry ID 解析实际上游模型，覆盖 generate/edit 与零间隔不巡检测试；全量 `Ran 1216 tests, OK (skipped=16)`、`verify-phase0.sh` PASS。 |
| 2026-11-19 | v3.10 | 密码+TOTP 登录来源标记为 TOTP（已有账号也会更新来源）；登录/重登/生成成功后尽力刷新额度，账号页即时反映；设置页新增路由策略“轮询/填充”，默认轮询，填充模式优先固定最早创建的 active 账号直至额度耗尽；全量 `Ran 1211 tests, OK (skipped=16)`、`verify-phase0.sh` PASS。 |
| 2026-11-19 | v3.9 | 真实 TOTP 验证：使用真实账号完成邮箱+密码+TOTP 登录，`mfa/issue_challenge` + `mfa/verify` 成功并兑换 token，随后 user info 返回 plan free、quota 5；用临时库真实验证自动重登服务路径可恢复 active。后台巡检定时触发时序仍未单独实测。全量 `Ran 1197 tests, OK (skipped=16)`、`verify-phase0.sh` PASS。 |
| 2026-11-19 | v3.8 | demo 目标 schema：迁移链整理为 0001–0011（无 0012，v3.7 的 0012 不再存在），`accounts.proxy` 不存在，旧 data 需备份后清空/重建；密码/TOTP 凭据只存 `account_secrets` 密文（`totp_secret` 字段）；账号巡检默认 30 分钟（`REFRESH_ACCOUNT_INTERVAL_MINUTES` 0 禁用，0..1440）；导入页密码登录改为邮箱+密码+TOTP，OAuth callback 后需在账号编辑补凭据；手动/后台自动重登仅针对 auth/token 失效，冷却 30 分钟、24 小时最多 3 次，成功恢复 active；真实带 TOTP 账号端到端仍未验证；管理面仍 48 条路由；全量 `Ran 1197 tests, OK (skipped=16)`、`verify-phase0.sh` PASS。 |
| 2026-11-19 | v3.7 | 迁移 0012 `remove_account_proxy`，当前迁移链 0001–0012，删除 `accounts.proxy`，彻底移除每账号代理；账号页刷新剩余/时间格式更新；图片仅活跃/已删除、过期图自动软删除；保活按 refresh token 更新时间判断；管理面仍 48 条路由；全量 `Ran 1152 tests, OK (skipped=16)`、`verify-phase0.sh` PASS。 |
| 2026-11-15 | v3.6 | 初始 `admin/admin`（强制改密）；改密页可改用户名+密码；浏览器/文本导入四格式标签页、OAuth、密码登录合并到导入页；移除账号页“更多导入方式”；账号/图片筛选改主按钮；设置 API 密钥输入与按钮同行；全量 `Ran 1191 tests, OK (skipped=16)`。 |
| 2026-11-15 | v3.5 | 管理面重做：用户名+密码登录、统一顶栏导航（账号/图片/设置，日志与来源为页内入口）、紧凑顶栏与页面/表单/表格布局、登录/改密独立卡片；设置页删除磁盘最小可用字节（固定 1 GiB）；迁移整理为 0001–0011，无旧版兼容；全量 `Ran 1185 tests, OK (skipped=16)`。 |
| 2026-11-15 | v3.4 | 清理已停用 `image_download_tokens`：删除 `0007_image_download_tokens.sql`，新增 `0013_drop_image_download_tokens.sql`（`DROP TABLE IF EXISTS`），`migrate.py` 增加 `RETIRED_VERSIONS={7:...}` 以允许旧库缺文件；fresh DB 迁移序列变为 1–6、8–13；全量 `Ran 1184 tests, OK (skipped=16)`、`verify-phase0.sh` PASS。 |
| 2026-11-15 | v3.3 | 简洁化：删除一次性下载令牌与签名 URL 兼容、自动删除活跃图腾空间、写图前清理/孤儿扫描、日志写入前保留清理、异步任务 resume-poll/7 天保留、同账号重试、按 prompt 恢复会话、urllib 兜底、sentinel 空 token 兜底、远端硬上限/静默跳过、模型目录缓存、登录失败锁定、磁盘比例水位、导入暂存总量/TTL、媒体 symlink/inode/fsync/孤儿检查、ZIP 200MB 上限；管理面 50 条、任务 4 条；全量 `Ran 1193 tests, OK (skipped=16)`。 |
| 2026-11-15 | v3.2 | 补齐 OAuth 授权码登录页面、浏览器/文本导入页、CPA/Sub2API 持久化来源（迁移 0012，加密密钥、拉取列表、后台导入）；管理面 50 条路由；全量 `Ran 1285 tests, OK (skipped=17)`、`verify-phase0.sh` PASS。 |
| 2026-11-15 | v3.1 | 完成用户指定的 11 组功能与 3 项设计调整（历史基线）。 |
| 2026-11-15 | v3.0 | 真实上游图片链路落地并验证（历史基线）。 |
