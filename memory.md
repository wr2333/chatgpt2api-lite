# memory

## 当前基线
- 项目为 Debian 12 / Docker Compose 下的安全、可审查框架。
- 已完成：单管理员后台、API Key、已有账号管理、运行参数、媒体存储/签名读取、图片库/一次性下载令牌/软删除、离线维护命令 `python -m app.backup`。
- `/v1` 图片生成与编辑在无真实 adapter 时诚实返回 503，不伪造图片。
- 本切片新增运维收口：`RUNBOOK.md`、`scripts/ops.sh`、`verify-phase0.sh` 部署一致性断言、`tests/test_deploy_docs.py`。

## 已定决策
- 备份只含：SQLite backup API 一致性副本、media（排除 `media/tmp`）、固定 manifest；不含 secrets/初始密码/环境变量/凭据样本。
- 恢复仅在停机维护态执行：先校验和暂存，覆盖前创建 rollback 快照，失败尽力回滚；数据库与媒体不声称跨资源崩溃原子；快照之后的写入会丢失。
- 维护命令只经 `docker compose run --rm --no-deps app ...` 或 `scripts/ops.sh` 固定子命令；快照名严格单段校验，退出码 0/1/2 透传。
- `scripts/ops.sh` 不自动启停 app、不删除卷、不做动态求值；`OPS_DRY_RUN=1` 只打印固定命令。
- 不新增 HTTP 路由、迁移、第三方依赖、maintenance service。
- 禁止真实上游/浏览器自动化/验证码/MFA/代理规避/真实凭据读取；凭据样本目录保持禁止访问边界。

## 当前阻塞 / 未验证
- 真实图片 adapter 与真实生图仍未实现。
- 本机 Windows 未验证：POSIX 权限、真实符号链接 / `O_NOFOLLOW`、Docker / Caddy / HTTPS、真实 AES / FastAPI HTTP 流程。
- 未做真实容器停机恢复演练；`docker compose run` 退出码透传与 ops.sh 非 dry-run 路径未实测（本机无 Docker）。
- Windows 定向测试有 2 个平台 skip（POSIX 权限位/符号链接相关），不记作通过。

## 下一切片与最新验证
- 本批次（部署运维收口 S1–S3）已完成，等待 Master 收口；不自动扩展。
- 最新定向验证：
  - `python -m unittest tests.test_deploy_docs tests.test_backup_cli tests.test_readiness` → `Ran 51 tests, OK (skipped=2)`。
  - `python -m compileall -q tests/test_deploy_docs.py` 通过。
  - `bash scripts/verify-phase0.sh` PASS；`git diff --check` PASS（仅 CRLF warning）。
- 最近一次全量属于前一切片，不将其当作本切片验证。
