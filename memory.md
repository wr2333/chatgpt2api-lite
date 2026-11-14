# memory

## 当前基线
- 项目为 Debian 12 / Docker Compose 下的安全、可审查框架。
- 已完成：单管理员后台、API Key、已有账号管理、运行参数、媒体存储/签名读取、图片库/一次性下载令牌/软删除。
- `/v1` 图片生成与编辑在无真实 adapter 时诚实返回 503，不伪造图片。
- 本切片新增离线维护命令：`python -m app.backup create`、`verify <snapshot>`、`restore <snapshot> --confirm`。

## 已定决策
- 备份只含：SQLite backup API 一致性副本、media（排除 `media/tmp`）、固定 manifest。
- 备份不含 secrets、初始密码、环境变量、`accountFile/`、任何凭据样本。
- 恢复仅在停机维护态执行：先校验和暂存，覆盖前创建 rollback 快照，失败尽力回滚。
- 数据库与媒体替换不声称跨资源崩溃原子。
- 不新增 HTTP 路由、迁移、第三方依赖。
- 禁止真实上游、浏览器自动化、验证码、MFA、代理规避、真实凭据读取；`accountFile/` 保持禁止访问边界。

## 当前阻塞 / 未验证
- 真实图片 adapter 与真实生图仍未实现。
- 本机 Windows 未验证：POSIX 权限、真实符号链接 / `O_NOFOLLOW`、Docker / Caddy / HTTPS、真实 AES / FastAPI HTTP 流程。
- 备份恢复未做真实容器停机演练。
- Windows 定向备份测试有 5 个平台 skip（4 个符号链接、1 个 POSIX 权限）。

## 下一切片与最新验证
- 当前备份切片收口后等待 Master 指定下一切片，不自动扩展。
- 最新备份定向验证：
  - `python -m compileall -q app/backup tests/test_backup_*.py` 通过。
  - `python -m unittest tests.test_backup_manifest tests.test_backup_service tests.test_backup_cli tests.test_backup_package` → `Ran 67 tests, OK (skipped=5)`。
  - `bash scripts/verify-phase0.sh` PASS。
  - `git diff --check` PASS。
- 最近一次全量属于前一切片，不将其当作本切片验证。
