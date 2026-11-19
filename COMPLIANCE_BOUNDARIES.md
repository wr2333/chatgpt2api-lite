# 实现状态与边界（真实上游图片服务）

最后更新：2026-11-19

- **版本：** v3.7（本轮移除每账号代理，迁移至 0012；更新图片状态、账号保活口径与管理面展示；全量测试 1152。）v3.6（本轮在 v3.5 真实上游基础上补齐：quality/mask 语义、账号凭据替换与掩码邮箱、每账号代理/统计/批量操作、后台账号刷新与媒体清理、JSON/URL 图片输入、CORS、重试/看门狗、稳定媒体 URL、图片库缩略图/标签/日期筛选/ZIP/统计/压缩/腾空间、异步任务 API、图片 SSE、动态模型目录、调用日志、密码登录/重登、CPA/Sub2API 远端拉号；v3.2 补齐 OAuth 授权码登录页面、浏览器/文本导入页、CPA/Sub2API 持久化来源管理（加密密钥/拉取列表/后台导入）；v3.3 做简洁化：删除一次性下载令牌/旧签名 URL/自动腾空间/孤儿清理/登录失败锁定/任务续轮询/上游会话恢复/urllib 兜底等多余防御与兜底，保留真实链路必需的重试、凭据加密和固定错误；v3.4 清理下载令牌表；v3.5 改为“用户名 + 密码”登录并重做管理面 UI；v3.6 初始用户名/密码均为 `admin`（首次登录强制改密）、改密页可同时改用户名和密码、浏览器/文本导入与 OAuth/密码登录合并到导入页、账号/图片筛选改主按钮、设置 API 密钥表单同行。）
- **管理面登录：** 用户名 + 密码（初始用户名/密码均为 `admin`，首次登录强制改密）；**管理面路由：** 48 条；**对外 API：** `/v1` 3 条 + `/api/image-tasks` 4 条 + 公开媒体 1 条；`/static` 唯一静态挂载。
- **真实上游验证：** 生成/编辑/mask/quality、异步任务、SSE、稳定媒体 URL、额度刷新与扣减、图片库缩略图/ZIP/统计/压缩均已实测；密码登录在本账号上被上游 MFA 拦截（正确返回“需要人工验证”），需无 MFA 账号验证成功路径。
- **维护人：** Master（最终确认）· **执行人：** worker / reviewer

## 当前摘要

- **服务可用**：导入/密码登录账号后，可通过同步或异步方式生成/编辑图片；支持 `url`（稳定地址）与 `b64_json`、`n` 1..4、`quality`、`mask`、JSON 图片 URL/base64、SSE。
- **账号运维**：后台每 5 分钟刷新额度/临期令牌；保活候选按 `account_secrets.refresh_token.updated_at` 超过 3 天判断；支持单账号/批量刷新、启停、导出、凭据编辑、掩码邮箱、成功/失败统计。账号页已无“代理”和“上次刷新”列，显示“刷新剩余”（如 `1d12h30m`），时间格式 `2026-11-19 13:32:37`。密码新增与重登仅对保存邮箱+密码的账号有效；OAuth/导出账号无密码，refresh token 失效后需重新导入，MFA 仍无法自动处理。
- **媒体运维**：稳定 URL（随机 ID 即能力凭据）、缩略图、日期/状态/格式筛选、ZIP、统计、PNG 压缩、定时清理。
- **明确未实现**：浏览器自动化、第三方验证码/Arkose 服务、邮箱/短信验证码自动输入、代理池/自动轮换、文本对话/流式文本、外部 broker/多 worker、外部数据目录删除。
- **外部验证**：独立程序已在 Debian 12 实测运行；Caddy/HTTPS 反代与 GitHub Actions 首次真实构建仍待验证。

## 能力清单

| 编号 | 能力 | 状态 | 说明 |
|---|---|---|---|
| **F1** | 真实凭据读取/加密 | 已实现 | 导入/密码登录写入 AEAD 密文；生成时按单账号临时解密；输出/日志不含 token |
| **F2** | 真实凭据端到端 | 已实现（本机实测） | `scripts/smoke_upstream.py`、`scripts/smoke_features.py` |
| **F3** | 人机挑战/PoW | 部分实现 | sentinel PoW 与 turnstile 本地求解；不接第三方验证码服务，Arkose 固定失败 |
| **F4** | MFA/邮箱取码 | 未实现 | 密码登录遇 `mfa_challenge`/`email_otp_verification` 返回固定 `need_verification_code` |
| **F5** | 浏览器自动化/伪装 | 未实现 | 无浏览器依赖；仅 HTTP + 浏览器 TLS 指纹 |
| **F6** | 出口网络 | 部分实现 | 仅全局 `UPSTREAM_PROXY`（`settings.upstream_proxy`，默认留空）；无每账号代理/代理池 |
| **F7** | OAuth 令牌兑换 | 已实现（授权码页面） | refresh_token 兑换、密码登录、OAuth 授权码页面（PKCE/state/回调粘贴/兑换）；MFA 仍不自动取码 |
| **F8** | 真实上游图片 adapter | 已实现 | bootstrap → sentinel → conduit → 上传 → SSE/轮询 → 下载 |
| **F9** | 文本对话/公共探测 | 未实现 | 无 chat/responses/anthropic/health；图片 SSE 已实现 |
| **F10** | Token 导出/明文展示 | 未实现 | 仅管理面显式导出（附件下载）；页面不展示 token |
| **F11** | 图片 API | 已实现 | 生成/编辑/模型；`n`、`quality`、`mask`、`url`/`b64_json`、SSE、异步任务 |
| **F12** | 媒体存储/交付/运维 | 已实现 | 稳定 URL、缩略图、日期筛选、ZIP、压缩；图片状态仅“活跃/已删除”，过期图在启动、定时清理、打开图片页时软删除；统计仅显示活跃数量/占用空间和已删除数量，字节显示如 `264.4KB` |
| **F13** | 管理面 | 已实现 | 账号/上传与浏览器导入/OAuth/密码登录/批量/导出/远端来源/图片库/日志/设置（48 条路由） |
| **F14** | 刷新、额度与重新认证 | 已实现 | 定期刷新、401 强制刷新；保活候选按 `account_secrets.refresh_token.updated_at` 是否超过 3 天判断（不按 `last_refresh_at`）；密码重登仅限保存邮箱+密码的账号，MFA 明确失败；OAuth/导出账号 refresh token 失效仍需重新导入 |
| **F15** | 异步任务与并发 | 部分实现 | 进程内线程任务 + 账号刷新/媒体清理/远端导入线程；无 broker/多 worker；重启未完成任务标记失败；无续轮询 |
| **F16** | 外部数据目录删除 | 未实现 | 不提供数据目录删除能力 |

## 错误与安全语义

- 固定 code：`upstream_error`(502)、`upstream_timeout`(504)、`upstream_auth_failed`(502)、`insufficient_quota`(429)、`content_policy_violation`(400)、`no_image_generated`(502)、`no_available_account`(503)、`queue_full`(429)、`media_storage_full`(507)、`media_storage_failed`(500)、`task_not_found`(404)。
- 密码、token、prompt 不写日志；日志只记录端点/模型/耗时/错误码/图片数/掩码账号。
- 媒体 URL 使用随机 32hex ID（能力凭据），不接受 `exp+sig` query；管理面下载直接返回附件。
- 上游 HTTP/OAuth/密码登录/远端拉号/图片输入均使用全局 `settings.upstream_proxy`（`UPSTREAM_PROXY`，默认留空）；账号表无代理列，账号编辑/密码登录/导入页无代理输入，导入的 `proxy`/`proxy_url`/`proxyUrl` 已知字段静默丢弃。账号状态迁移仍走既有白名单与审计。

## 维护规则

1. 修改本清单必须同步 `memory.md`，并经 Master 确认。
2. 新增上游能力必须保持：凭据只按单账号临时解密、错误固定 code、结果只经媒体服务落盘。
3. 版本号、最后更新日期与互链保持一致。

## 变更记录

| 日期 | 版本 | 变更 |
|---|---|---|
| 2026-11-19 | v3.7 | 迁移 0012 `remove_account_proxy`，当前迁移链 0001–0012，删除 `accounts.proxy`，彻底移除每账号代理；账号页刷新剩余/时间格式更新；图片仅活跃/已删除、过期图自动软删除；保活按 refresh token 更新时间判断；管理面仍 48 条路由；全量 `Ran 1152 tests, OK (skipped=16)`、`verify-phase0.sh` PASS。 |
| 2026-11-15 | v3.6 | 初始 `admin/admin`（强制改密）；改密页可改用户名+密码；浏览器/文本导入四格式标签页、OAuth、密码登录合并到导入页；移除账号页“更多导入方式”；账号/图片筛选改主按钮；设置 API 密钥输入与按钮同行；全量 `Ran 1191 tests, OK (skipped=16)`。 |
| 2026-11-15 | v3.5 | 管理面重做：用户名+密码登录、统一顶栏导航（账号/图片/设置，日志与来源为页内入口）、紧凑顶栏与页面/表单/表格布局、登录/改密独立卡片；设置页删除磁盘最小可用字节（固定 1 GiB）；迁移整理为 0001–0011，无旧版兼容；全量 `Ran 1185 tests, OK (skipped=16)`。 |
| 2026-11-15 | v3.4 | 清理已停用 `image_download_tokens`：删除 `0007_image_download_tokens.sql`，新增 `0013_drop_image_download_tokens.sql`（`DROP TABLE IF EXISTS`），`migrate.py` 增加 `RETIRED_VERSIONS={7:...}` 以允许旧库缺文件；fresh DB 迁移序列变为 1–6、8–13；全量 `Ran 1184 tests, OK (skipped=16)`、`verify-phase0.sh` PASS。 |
| 2026-11-15 | v3.3 | 简洁化：删除一次性下载令牌与签名 URL 兼容、自动删除活跃图腾空间、写图前清理/孤儿扫描、日志写入前保留清理、异步任务 resume-poll/7 天保留、同账号重试、按 prompt 恢复会话、urllib 兜底、sentinel 空 token 兜底、远端硬上限/静默跳过、模型目录缓存、登录失败锁定、磁盘比例水位、导入暂存总量/TTL、媒体 symlink/inode/fsync/孤儿检查、ZIP 200MB 上限；管理面 50 条、任务 4 条；全量 `Ran 1193 tests, OK (skipped=16)`。 |
| 2026-11-15 | v3.2 | 补齐 OAuth 授权码登录页面、浏览器/文本导入页、CPA/Sub2API 持久化来源（迁移 0012，加密密钥、拉取列表、后台导入）；管理面 50 条路由；全量 `Ran 1285 tests, OK (skipped=17)`、`verify-phase0.sh` PASS。 |
| 2026-11-15 | v3.1 | 完成用户指定的 11 组功能与 3 项设计调整（历史基线）。 |
| 2026-11-15 | v3.0 | 真实上游图片链路落地并验证（历史基线）。 |
