# memory

## 当前基线
- 2026-11-21 清理验证：已移除未接入的 queue.capacity、OAuthSettings/OAuthService 假接口、Settings.app_uid/gid、UPSTREAM_MODEL 与 token usage；真实账号测试表明 web conversation 不接受 quality/size/response_format/stream 硬参数，暂保留 prompt/本地语义；全量 `Ran 1142 tests, OK (skipped=16)`。
- 2026-11-21 收尾验证：账号巡检间隔支持动态配置（默认 30 分钟、0 禁用、最大 1440）；adapter 将 `contract.entry.id` 映射为实际上游模型，generate/edit 均通过 `prepare` 与 `start_image_generation`；新增零间隔不执行 `_cycle` 定向测试。完整测试 `Ran 1216 tests, OK (skipped=16)`，`bash scripts/verify-phase0.sh` PASS。
- 项目当前基线为 Debian 12 / 独立程序 / screen（Python 3.12、标准库 unittest），**真实 ChatGPT 图片服务可用**：同步/异步生成与编辑、`url`（稳定地址）/`b64_json`、`quality`、`mask`（只合入第一张图）、JSON 图片 URL/base64、SSE、动态模型目录。
- 管理面 48 条路由：初始 admin/admin（强制改密，可改用户名+密码）、单管理员/会话/CSRF、API Key、账号列表/启停/删除/批量/刷新/凭据编辑（含 TOTP）/密码登录与自动/手动重登/掩码邮箱/成功失败统计/导出/本地上传与 CPA/Sub2API 持久化来源、浏览器/文本导入、OAuth 授权码登录、图片库（缩略图/日期筛选/ZIP/统计/压缩/单删批量删）、调用日志、运行参数。
- 图片仅“活跃/已删除”状态；过期图在启动、定时清理、打开图片页时软删除。账号页显示“刷新剩余”（如 `1d12h30m`），时间格式 `2026-11-19 13:32:37`，字节格式如 `264.4KB`。
- 对外：`/v1/models`、`/v1/images/generations`、`/v1/images/edits`；`/api/image-tasks` 4 条；公开媒体 `GET /media/images/{id}`（随机 ID 即能力凭据，不接受 query）。
- 当前为 demo 目标 schema：迁移当前 `0011_remote_sources.sql`（0001–0011 连续，无 0012）；`accounts.proxy` 不存在；密码/TOTP 等凭据只存 `account_secrets` 密文（白名单含 `totp_secret`），无明文列。不保留旧库兼容，部署/升级必须使用全新空 `data/`（旧 data 不要直接升级，备份后清空/重建）。
- 后台线程：账号巡检默认 30 分钟，设置页 `账号巡检间隔（分钟）` 动态控制（0 禁用，范围 0..1440，首轮延迟）；未保存时回退 `REFRESH_ACCOUNT_INTERVAL_MINUTES`；保活候选按 `account_secrets.refresh_token.updated_at` 是否超过 3 天判断（不按 `last_refresh_at`）；生成请求仍会惰性刷新 token；媒体清理（默认 30 分钟，首轮延迟）；无 broker/多 worker。账号编辑/密码登录/导入页无代理输入，导入的 `proxy`/`proxy_url`/`proxyUrl` 静默丢弃；上游 HTTP/OAuth/密码登录/远端拉号/图片输入使用全局 `settings.upstream_proxy`（`UPSTREAM_PROXY`，默认留空）。
- 账号来源：密码+TOTP 登录标记为 TOTP（已有账号登录后也会更新）；OAuth callback 仍为 OAuth。登录/重登/成功生成后尽力刷新额度，账号页无需手动刷新。设置页路由策略：`round_robin` 轮询（默认）或 `fill` 填充（固定最早 active 账号，耗尽后切下一个）。
- 自动重登：仅针对明确 auth/token 失效（refresh token/401），由后台巡检触发，不因额度耗尽、内容策略或普通网络错误触发；失败冷却 30 分钟、24 小时最多 3 次，成功清零并恢复 active；手动按钮绕过冷却但同样记录状态。需要已保存邮箱+密码；TOTP 存在时才能过 2FA，邮箱 OTP/短信/passkey 不自动处理。

## 已定决策
- 网络只在 `app/upstream`；`app/api` 只做鉴权/契约/线程池/固定错误/日志。
- 凭据按单账号临时解密；密码登录的密码只内存使用并加密入库；日志不含 prompt/token。
- 图片模型白名单静态（`gpt-image-2` 系），`/v1/models` 每次查上游模型目录（无缓存）；adapter 使用 contract entry ID 解析上游实际模型（例如 `plus-gpt-image-2` → `gpt-image-2`，`gpt-image-2.6-flare` 保持原值）。
- 媒体 URL 稳定（随机 ID），不再依赖 TTL/签名；运行参数为队列三项、结果保留、账号巡检间隔与路由策略（queue.capacity 已移除）；磁盘最小可用空间固定 1 GiB。
- 账号/媒体后台任务首轮延迟一个周期，避免启动与测试写盘/上游竞争。
- 异步任务输入只驻内存；结果保存媒体 ID；重启未完成任务标记 `error/service_restarted`；不提供续轮询。
- 密码登录：Auth0 + sentinel；支持邮箱+密码+TOTP（Base32 secret，账号有 2FA 时必填）；邮箱 OTP、短信、passkey 固定返回 `need_verification_code`（不自动取码）。密码重登仅对保存邮箱+密码的账号有效，TOTP 存在时才能通过 2FA；OAuth/导入账号没有密码/TOTP，需在账号编辑页补录，refresh token 失效时仍需重新导入。

## 真实上游验证（本机 Windows + 本地 SOCKS5 代理）
- 生成/编辑：200（约 30–70s），`n=2`、`b64_json`、mask（真实图片输入）、quality=high 均通过；额度刷新/扣减正常。
- 异步任务：202 → running（bootstrapping/generating/receiving_image）→ success，图片 1.06MB/1254x1254，稳定 URL 200。
- 新模型：`gpt-image-2.5-flare/sunburst`、`gpt-image-2.5`、`gpt-image-2.6-flare/sunburst`、`gpt-image-2.6` 均实际出图；2.5-sunburst 首次因提示词触发 content_policy，换提示词成功。
- SSE：`image.generation.chunk` + `image.generation.result` + `[DONE]`。
- 图片库：缩略图 97KB、ZIP ~1MB、压缩、统计正常。
- 密码登录：真实邮箱+密码+TOTP 已实测成功（`mfa_challenge` → issue_challenge → TOTP verify → token 兑换），随后 user info 返回 plan free、quota 5。
- refresh token 轮换已实测；自动重登服务路径已用临时库真实登录验证并恢复 active，后台巡检定时触发时序未单独实测。
- 浏览器/文本导入页 200；OAuth 开始页生成 authorize URL；Token 文本导入生成预览；远端来源添加/列表 303/200。
- 全量 `python -m unittest discover -s tests -t .` = `Ran 1211 tests, OK (skipped=16)`；`bash scripts/verify-phase0.sh` = PASS。

## 外部验证（不是待开发功能）
- 独立程序已在 Debian 12 实测运行；Caddy/HTTPS 反代与 GitHub Actions 首次真实构建仍待验证。
- 无 MFA 账号的密码登录成功路径、自动重登后台巡检定时触发时序、OAuth 回调兑换成功路径、CPA/Sub2API 远端服务器真实拉取/导入。

## 明确未实现
- 浏览器自动化、第三方验证码/Arkose 服务、邮箱/短信取码、代理池/轮换、文本对话/流式文本、broker/多 worker、外部数据目录删除。

## 下一切片
- 必要开发 = 无；等待 Master 指定（候选：文本对话、Codex 图片模型、真实远端服务器导入验证）。

## 最新定向验证
- `python -m compileall -q app tests scripts` OK；全量 unittest `Ran 1211 tests, OK (skipped=16)`；`bash scripts/verify-phase0.sh` PASS；`scripts/smoke_features.py` 真实验证任务/SSE/mask/媒体库；`.smoke-data/` 已忽略。
