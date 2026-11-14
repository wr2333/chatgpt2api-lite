# memory

## 当前基线
- 项目为 Debian 12 / Docker Compose 下的安全、可审查框架（Python 3.12、标准库 unittest）。
- 已实现：单管理员后台、API Key、已有账号管理、运行参数、媒体存储/签名读取、图片库/一次性下载令牌/软删除、离线维护命令 `python -m app.backup`。
- `/v1` 图片生成与编辑在无真实 adapter 时诚实返回 503，不伪造图片。
- 本切片（CI 与发布基础 S1–S3）：新增唯一 workflow `.github/workflows/ci.yml`、`tests/test_build_pins.py`、`verify-phase0.sh` 的 CI/构建静态段、`RUNBOOK.md` §7。

## 已定决策
- 备份只含 SQLite 一致性副本、media（排除 `media/tmp`）、固定 manifest；不含 secrets/初始密码/环境变量/凭据样本。
- 恢复仅在停机维护态执行；代码回滚与数据恢复不能互相替代。
- CI 只做门禁（静态检查 + compileall + unittest）与 `push: false` 的 multiarch 构建验证，**不等于真实发布**：无 registry 登录、无 `docker push`、无发布 secret；权限 `contents: read`，不用 `pull_request_target`。
- 全量 unittest 只在 CI 中运行，本机只跑受影响模块的定向测试，不伪造本机结果。
- 构建 tag 固定：Dockerfile 基础镜像 `python:3.12-slim-bookworm`、compose app 默认 `0.1.0`、Caddy `2.8.4-alpine`、CI 用 commit SHA；不使用 `latest`。
- 不写未确定的 registry 地址或镜像 digest；不改 Dockerfile 运行逻辑、Compose 拓扑、entrypoint、ops.sh、迁移。
- 禁止真实上游/浏览器自动化/验证码/MFA/代理规避/真实凭据读取；凭据样本目录保持禁止访问边界。

## 当前阻塞 / 未验证
- 真实图片 adapter 与实际生图仍未实现。
- 本机无 Docker/registry：未实测 Docker 构建、registry 登录/推送、真实 arm64 运行（CI 中 arm64 仅 QEMU 模拟编译）。
- CI 尚未在 GitHub 上实际运行；本机未验证 workflow 的远端执行结果。
- 本机 Windows 未验证：POSIX 权限、真实符号链接 / `O_NOFOLLOW`、Docker / Caddy / HTTPS、真实 AES / FastAPI HTTP 流程。

## 下一切片与最新验证
- 本批次（CI 与发布基础 S1–S3）已完成，等待 Master 收口；不自动扩展、不提交不推送。
- 最新定向验证：`python -m unittest tests.test_build_pins tests.test_deploy_docs` = `Ran 64 tests, OK`；`python -m compileall -q tests/test_build_pins.py` OK；`bash scripts/verify-phase0.sh` = `PHASE0-STATIC-CHECKS: PASS`；`git diff --check` 仅 CRLF warning。
- 最近一次全量属于前一切片，不将其当作本切片验证。
