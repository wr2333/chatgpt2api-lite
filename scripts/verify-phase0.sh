#!/usr/bin/env bash
# Phase 0 只读静态检查（不构建镜像、不联网、不执行 docker/pip）。
# 范围严格限定：只检查本阶段显式列出的安全文件与骨架文件。
# 禁止：递归扫描仓库根目录、读取/列出任何凭据样本目录（accountFile/）。
set -uo pipefail

cd "$(dirname "$0")/.." || exit 1

fail=0
pass() { printf 'ok    %s\n' "$*"; }
bad() { printf 'FAIL  %s\n' "$*"; fail=$((fail + 1)); }

has() { # pattern file desc
    if grep -Eq -- "$1" "$2"; then pass "$3"; else bad "$3"; fi
}
hasnt() { # pattern file desc
    if grep -Eqi -- "$1" "$2"; then bad "$3"; else pass "$3"; fi
}
exists() {
    if [ -f "$1" ]; then pass "文件存在：$1"; else bad "缺少文件：$1"; fi
}

SKELETON_FILES=(
    pyproject.toml
    Dockerfile
    compose.yaml
    .env.example
    RUNBOOK.md
    scripts/ops.sh
    deploy/Caddyfile
    scripts/entrypoint.sh
    scripts/verify-phase0.sh
    app/main.py
    app/standalone.py
    deploy/standalone/config.example.json
    app/admin/routes.py
    app/api/routes.py
    app/api/multipart.py
    app/templates/base.html
    app/templates/login.html
    app/templates/admin_password.html
    app/templates/admin_settings.html
    app/templates/admin_accounts.html
    app/templates/admin_account_delete.html
    app/templates/admin_account_edit.html
    app/templates/admin_logs.html
    app/templates/admin_import.html
    app/templates/admin_sources.html
    app/templates/admin_images.html
    app/templates/admin_image_delete.html
    app/templates/admin_image_batch_delete.html
    app/migrations/0007_account_operations.sql
    app/migrations/0008_image_tags.sql
    app/migrations/0009_call_logs.sql
    app/migrations/0010_image_tasks.sql
    app/migrations/0011_remote_sources.sql
    app/media/admin.py
    app/static/app.css
    app/static/app.js
    app/bootstrap.py
    app/db.py
    app/migrate.py
    app/readiness.py
)

printf '== 文件存在性 ==\n'
for f in "${SKELETON_FILES[@]}"; do exists "$f"; done

printf '\n== 迁移链（0001–0011，无旧版兼容）==\n'
migration_files="$(cd app/migrations 2>/dev/null && ls -1 *.sql 2>/dev/null | sort)"
migration_count="$(printf '%s\n' "$migration_files" | grep -c .)"
expected_migrations="$(printf '%s\n' \
    0001_init.sql 0002_accounts.sql 0003_oauth_sessions.sql 0004_api_keys.sql \
    0005_admin.sql 0006_images.sql 0007_account_operations.sql 0008_image_tags.sql \
    0009_call_logs.sql 0010_image_tasks.sql 0011_remote_sources.sql | sort)"
if [ "$migration_count" -eq 11 ] && [ "$migration_files" = "$expected_migrations" ]; then
    pass "迁移文件恰为 0001–0011 共 11 个"
else
    bad "迁移文件不是 0001–0011 共 11 个（实际 $migration_count）"
fi
hasnt 'RETIRED_VERSIONS|drop_image_download_tokens|image_download_tokens' app/migrate.py \
    "migrate 不再保留退役版本兼容表"
if [ -e app/migrations/0013_drop_image_download_tokens.sql ]; then
    bad "0013 DROP 迁移仍存在（迁移应只有 0001–0011）"
else
    pass "0013 DROP 迁移已删除"
fi

if [ "$fail" -ne 0 ]; then
    printf '\n骨架文件缺失，后续检查跳过。\n'
    exit 1
fi

printf '\n== 安全门槛（只读，不进入 accountFile/）==\n'
has '^accountFile/$' .gitignore ".gitignore 首段忽略 accountFile/"
has '^accountFile/$' .dockerignore ".dockerignore 首段排除 accountFile/"
hasnt 'COPY[[:space:]]+[^[:space:]]*accountFile' Dockerfile "Dockerfile 不 COPY accountFile"
hasnt 'accountFile' compose.yaml "compose.yaml 不引用 accountFile"
# 整目录 COPY 检测：任何源为 `.` / `./` / `..` / 通配的 COPY 都拒绝（含 `COPY . .` / `COPY ./ ./`）
whole_dir_copy=0
while IFS= read -r line; do
    # shellcheck disable=SC2206
    toks=($line)
    kw="$(printf '%s' "${toks[0]:-}" | tr '[:lower:]' '[:upper:]')"
    [ "$kw" = "COPY" ] || continue
    i=1
    while [ "$i" -lt "${#toks[@]}" ]; do
        case "${toks[$i]}" in --*) i=$((i + 1)) ;; *) break ;; esac
    done
    last=$(( ${#toks[@]} - 1 ))
    if [ "$i" -ge "$last" ]; then whole_dir_copy=1; break; fi
    while [ "$i" -lt "$last" ]; do
        src="${toks[$i]%/}"
        src="${src%/.}"
        case "$src" in
            '' | '.' | '..' | *'*' | *'?' | *'[') whole_dir_copy=1; break 2 ;;
        esac
        i=$((i + 1))
    done
done < Dockerfile
if [ "$whole_dir_copy" -eq 0 ]; then
    pass "Dockerfile 无 COPY 整目录（. / ./ / 通配）"
else
    bad "Dockerfile 含 COPY 整目录（如 COPY . . / COPY ./ ./）"
fi

printf '\n== Dockerfile ==\n'
has '^FROM python:3\.12-slim-bookworm' Dockerfile "基础镜像 python:3.12-slim-bookworm"
has 'useradd --uid "\$\{APP_UID\}"' Dockerfile "创建固定 UID 用户（10001）"
has 'ARG APP_UID=10001' Dockerfile "默认 app UID 10001"
has 'util-linux' Dockerfile "安装 setpriv 所在的最小包 util-linux"
has '^EXPOSE 8080$' Dockerfile "仅 EXPOSE 8080"
has 'setpriv' scripts/entrypoint.sh "入口脚本使用 setpriv 降权"
hasnt 'npm|yarn|nodejs|from[[:space:]]+node' Dockerfile "Dockerfile 不引入 Node"
hasnt 'chromium|chrome|playwright|puppeteer|selenium' Dockerfile "Dockerfile 不引入浏览器"
has 'apt-get install -y --no-install-recommends util-linux' Dockerfile "仅安装 util-linux（无其他包）"
has '--workers", "1"' Dockerfile "uvicorn 单 worker"
has '--proxy-headers' Dockerfile "保留 proxy headers（不信任任意来源）"
hasnt 'forwarded-allow-ips' Dockerfile "Dockerfile 不含 forwarded-allow-ips *（不信任任意转发来源）"

printf '\n== 启动密钥 fail-fast ==\n'
has 'load_key' app/bootstrap.py "bootstrap 在 ensure 后校验密钥"
has '密钥校验失败' app/bootstrap.py "校验失败转为 BootstrapError（消息不含密钥）"
has 'allow_non_posix' app/bootstrap.py "bootstrap 提供显式测试放宽参数"
hasnt 'allow_non_posix' app/main.py "main 绝不传 allow_non_posix"

printf '\n== app/main.py 路由白名单 ==\n'
has 'docs_url=None' app/main.py "docs_url 关闭"
has 'redoc_url=None' app/main.py "redoc_url 关闭"
has 'openapi_url=None' app/main.py "openapi_url 关闭"
has '^from app\.admin\.routes import router as admin_router$' app/main.py "main 只导入 admin router"
has '^from app\.api\.routes import router as api_router$' app/main.py "main 只导入 api router"
has '^from app\.api\.tasks import router as tasks_router$' app/main.py "main 导入异步任务 router"
has '^from app\.media\.routes import router as media_router$' app/main.py "main 只导入 media router（媒体读取）"
has '^[[:space:]]*application\.include_router\(admin_router\)[[:space:]]*$' app/main.py "main include admin_router"
has '^[[:space:]]*application\.include_router\(api_router\)[[:space:]]*$' app/main.py "main include api_router"
has '^[[:space:]]*application\.include_router\(tasks_router\)[[:space:]]*$' app/main.py "main include tasks_router"
has '^[[:space:]]*application\.include_router\(media_router\)[[:space:]]*$' app/main.py "main include media_router"
has '^[[:space:]]*application\.mount\("/static", StaticFiles\(directory=str\(STATIC_DIR\)\), name="static"\)[[:space:]]*$' app/main.py "main 只挂载 /static 静态资源"
include_lines="$(grep -E 'include_router\(' app/main.py)"
if [ "$(printf '%s\n' "$include_lines" | grep -c .)" -eq 4 ] \
    && printf '%s\n' "$include_lines" | grep -Eq '^[[:space:]]*application\.include_router\(admin_router\)[[:space:]]*$' \
    && printf '%s\n' "$include_lines" | grep -Eq '^[[:space:]]*application\.include_router\(api_router\)[[:space:]]*$' \
    && printf '%s\n' "$include_lines" | grep -Eq '^[[:space:]]*application\.include_router\(media_router\)[[:space:]]*$'; then
    pass "include_router 仅 admin + api + tasks + media（无其他 router）"
else
    bad "include_router 不是精确的 admin + api + tasks + media"
fi
mount_lines="$(grep -E '\.mount\(' app/main.py)"
if [ "$(printf '%s\n' "$mount_lines" | grep -c .)" -eq 1 ] \
    && printf '%s\n' "$mount_lines" | grep -Eq '^[[:space:]]*application\.mount\("/static", StaticFiles'; then
    pass "mount 仅 /static（无其他挂载）"
else
    bad "mount 不是唯一 /static"
fi
hasnt '@[A-Za-z_][A-Za-z0-9_]*\.(get|post|put|patch|delete|head|options)\(' app/main.py "main 不含路由装饰器"
hasnt 'add_api_route|add_route|APIRouter\(' app/main.py "main 不直接建路由/APIRouter"
hasnt '/v1|/media|/healthz|/health|/chat|/responses|/anthropic|text/event-stream|EventSource|SSE' app/main.py "main 不含 v1/media/health/chat/SSE 路由字面量"

printf '\n== admin router 源级精确白名单（app/admin/routes.py）==\n'
# 直接扫描路由源码，不依赖测试文件是否存在或测试名称是否含 EXPECTED_ROUTES。
hasnt '/v1|/media|/healthz|/health|/chat|/responses|/anthropic|text/event-stream' app/admin/routes.py \
    "admin router 源码不含 v1/media/health/chat/responses/anthropic 等公共路由字面量"
if grep -qE 'EventSource|SSE' app/admin/routes.py; then
    bad "admin router 源码含 SSE/EventSource 流式响应"
else
    pass "admin router 源码不含 SSE/EventSource（大小写敏感）"
fi
hasnt 'WebSocket|websocket|StreamingResponse|EventSourceResponse' app/admin/routes.py \
    "admin router 源码不含 SSE/WebSocket 流式响应"
# /static 是 main 的 StaticFiles mount，不是 router 装饰器：router 源码不得出现 /static 路径字面量。
hasnt '"/static|=/static' app/admin/routes.py "admin router 不注册 /static（仅 main 挂载）"
hasnt '@router\.(put|patch|delete|head|options)\(' app/admin/routes.py \
    "admin router 只有 GET/POST 装饰器"
hasnt 'include_router|add_api_route|add_route|APIRouter\(prefix' app/admin/routes.py \
    "admin router 无追加/前缀路由注册手段"

ADMIN_EXPECTED_ROUTES=(
    'get /'
    'get /admin/login'
    'post /admin/login'
    'post /admin/logout'
    'get /admin/password'
    'post /admin/password'
    'get /admin/settings'
    'post /admin/settings/api-keys'
    'post /admin/settings/api-keys/{key_id}/revoke'
    'post /admin/settings/runtime'
    'get /admin/accounts'
    'get /admin/accounts/import'
    'post /admin/accounts/import'
    'post /admin/accounts/import/confirm'
    'post /admin/accounts/import/cancel'
    'post /admin/accounts/{account_id}/enable'
    'post /admin/accounts/{account_id}/disable'
    'post /admin/accounts/{account_id}/refresh'
    'get /admin/accounts/{account_id}/credentials'
    'post /admin/accounts/{account_id}/credentials'
    'post /admin/accounts/batch-enable'
    'post /admin/accounts/batch-disable'
    'post /admin/accounts/refresh'
    'get /admin/accounts/refresh/progress'
    'post /admin/accounts/export'
    'post /admin/accounts/{account_id}/delete'
    'get /admin/images'
    'get /admin/images/{image_id}/content'
    'post /admin/images/{image_id}/download'
    'post /admin/images/{image_id}/delete'
    'post /admin/images/batch-delete'
    'get /admin/images/{image_id}/thumbnail'
    'post /admin/images/zip'
    'post /admin/images/compress'
    'post /admin/images/delete-to-target'
    'post /admin/images/{image_id}/tags'
    'get /admin/logs'
    'post /admin/accounts/password-login'
    'post /admin/accounts/{account_id}/password-login'
    'post /admin/accounts/import/remote'
    'get /admin/accounts/import/browser'
    'post /admin/accounts/import/browser'
    'post /admin/accounts/import/oauth/start'
    'post /admin/accounts/import/oauth/finish'
    'get /admin/sources'
    'post /admin/sources'
    'post /admin/sources/{source_id}/delete'
    'post /admin/sources/{source_id}/fetch'
    'post /admin/sources/{source_id}/import'
    'get /admin/sources/progress'
)
admin_decorators="$(grep -E '@router\.[a-z]+\(' app/admin/routes.py)"
# 每条装饰器必须是单行 @router.<method>("<path>")，带额外参数/多行都会被计数与集合比对拒绝。
admin_routes_normalized="$(printf '%s\n' "$admin_decorators" \
    | sed -nE 's/^@router\.(get|post)\("([^"]*)"\)$/\1 \2/p')"
admin_actual_count="$(printf '%s\n' "$admin_decorators" | grep -c .)"
admin_normalized_count="$(printf '%s\n' "$admin_routes_normalized" | grep -c .)"
if [ "$admin_actual_count" -eq "${#ADMIN_EXPECTED_ROUTES[@]}" ] \
    && [ "$admin_normalized_count" -eq "$admin_actual_count" ]; then
    pass "admin router 装饰器共 ${#ADMIN_EXPECTED_ROUTES[@]} 条且格式严格"
else
    bad "admin router 装饰器数量/格式不符（实际 $admin_actual_count，可归一 $admin_normalized_count，应为 ${#ADMIN_EXPECTED_ROUTES[@]}）"
fi
admin_expected_sorted="$(printf '%s\n' "${ADMIN_EXPECTED_ROUTES[@]}" | sort)"
admin_actual_sorted="$(printf '%s\n' "$admin_routes_normalized" | grep . | sort)"
if [ "$admin_actual_sorted" = "$admin_expected_sorted" ]; then
    pass "admin router 路径/方法集合精确等于 50 条白名单（无缺漏/无额外）"
else
    bad "admin router 路径/方法集合与 50 条白名单不一致"
    printf '%s\n' "$admin_actual_sorted" | sed 's/^/      actual: /'
fi
for route in "${ADMIN_EXPECTED_ROUTES[@]}"; do
    if printf '%s\n' "$admin_routes_normalized" | grep -Fqx "$route"; then
        pass "admin 白名单存在：$route"
    else
        bad "admin 白名单缺失：$route"
    fi
done
# 测试侧的精确集合是补充证据，不能替代上面的源码扫描。
if [ -f tests/test_admin_routes.py ] && grep -q 'EXPECTED_ROUTES' tests/test_admin_routes.py; then
    pass "路由测试含精确白名单集合（补充证据）"
else
    bad "缺少精确路由白名单测试"
fi

printf '\n== 运行参数设置（Phase 5A）静态约束 ==\n'
for f in app/runtime_settings/__init__.py app/runtime_settings/models.py \
         app/runtime_settings/repository.py app/runtime_settings/service.py; do
    exists "$f"
done
has 'RUNTIME_SETTING_SPECS' app/runtime_settings/models.py "运行参数包使用固定白名单定义"
has 'SELECT key, value_json FROM settings' app/runtime_settings/repository.py \
    "repository 只对既有 settings 表做固定 SELECT"
has 'ON CONFLICT\(key\) DO UPDATE' app/runtime_settings/repository.py \
    "repository 只做固定 UPSERT"
has 'BEGIN IMMEDIATE' app/runtime_settings/service.py "service 写路径使用显式事务"
has 'SAVEPOINT' app/runtime_settings/service.py "service 支持嵌套 SAVEPOINT"
has 'RuntimeSettingsService' app/admin/routes.py "admin router 构造运行参数服务"
has 'runtime\.update\(payload\)' app/admin/routes.py "运行参数 POST 走固定全字段更新"
has 'RuntimeSettingsError' app/admin/routes.py "非法输入映射固定设置错误"
has 'name="csrf"' app/templates/admin_settings.html "设置页表单含 CSRF"
for field in queue_max_concurrency queue_capacity queue_max_wait_seconds \
             queue_retry_after_seconds media_retention_days; do
    has "name=\"$field\"" app/templates/admin_settings.html "设置页含运行参数字段：$field"
done
runtime_field_count="$(grep -oE 'name="(queue|media)[a-z_.]*"' app/templates/admin_settings.html | sort | uniq | grep -c .)"
if [ "$runtime_field_count" -eq 5 ]; then
    pass "设置页运行参数字段恰为 5 项"
else
    bad "设置页运行参数字段数量为 $runtime_field_count（应为 5）"
fi
hasnt 'media_min_free_bytes|磁盘最小可用字节' app/templates/admin_settings.html \
    "设置页不再有磁盘最小可用字节字段"
hasnt 'media\.min_free_bytes' app/runtime_settings/models.py \
    "运行参数白名单不含 media.min_free_bytes"
has 'MEDIA_MIN_FREE_BYTES' app/media/models.py \
    "最小可用字节改为媒体模块固定常量"
has '/admin/settings/runtime' app/templates/admin_settings.html "设置页提交到固定运行参数路由"
hasnt '\|safe|onclick=|javascript:|<script' app/templates/admin_settings.html \
    "设置页模板无 |safe / 内联 JS"
for f in app/runtime_settings/__init__.py app/runtime_settings/models.py \
         app/runtime_settings/repository.py app/runtime_settings/service.py; do
    hasnt 'fastapi|httpx|requests|urllib|socket|aiohttp' "$f" "$f 无网络/HTTP 依赖"
    hasnt 'logging|print\(|open\(' "$f" "$f 不记日志/不打印/不 open"
    hasnt 'accountFile|FieldCipher|app\.admin|app\.accounts|app\.api' "$f" \
        "$f 不 import 管理面/账号/密文/API 包"
done
hasnt 'INSERT INTO audit_log|UPDATE audit_log|DELETE FROM audit_log' app/runtime_settings/models.py \
    "models 不写审计"
hasnt 'INSERT INTO audit_log|UPDATE audit_log|DELETE FROM audit_log' app/runtime_settings/repository.py \
    "repository 不写审计"
hasnt 'INSERT INTO audit_log|UPDATE audit_log|DELETE FROM audit_log' app/runtime_settings/service.py \
    "service 不写审计"

printf '\n== 账号页（Phase 4E）静态约束 ==\n'
# 账号路由只用 AccountService 的既有状态机/审计；不读凭据、不碰密文表。
has 'AccountService\(' app/admin/routes.py "admin router 构造 AccountService"
has 'DELETE_CONFIRM_VALUE' app/admin/routes.py "admin router 含固定删除确认值"
has 'get_account_summary' app/admin/routes.py "删除确认页只读安全单项视图"
hasnt 'accountFile' app/admin/routes.py "admin router 不引用凭据样本目录"
has 'Content-Disposition' app/admin/routes.py "导出账号只作为附件下载"
has 'read_temporary_credentials' app/admin/routes.py "导出按单账号临时解密（不落日志/不回显）"
hasnt 'account_secrets|decrypt_text' app/admin/routes.py "admin router 不访问密文表/不解密"
hasnt 'account\.quota_snapshot|quota_snapshot_json' app/templates/admin_accounts.html "账号列表模板不渲染 quota JSON"
hasnt 'jwt_sub|email_hash|account_id|access_token|refresh_token|id_token' \
    app/templates/admin_accounts.html "账号列表模板不含 account_id/jwt_sub/email_hash/token"
hasnt 'name="access_token" value=|name="refresh_token" value=|name="id_token" value=' \
    app/templates/admin_accounts.html "账号列表模板不预填任何 token"
hasnt 'type="password"' app/templates/admin_accounts.html \
    "账号页不再有密码输入框（密码登录已移到导入页）"
has 'masked_id' app/templates/admin_accounts.html "账号列表只展示 masked_id"
has 'name="csrf"' app/templates/admin_accounts.html "账号列表表单含 CSRF"
hasnt '\|safe|onclick=|javascript:|<script' app/templates/admin_accounts.html \
    "账号列表模板无 |safe / 内联 JS"
hasnt 'jwt_sub|email_hash|account_id|quota_snapshot|access_token|refresh_token|id_token|password' \
    app/templates/admin_account_delete.html "删除确认模板不含外部 ID/hash/quota/token/secret"
has 'name="csrf"' app/templates/admin_account_delete.html "删除确认页含 CSRF"
has 'name="confirm"' app/templates/admin_account_delete.html "删除确认页回传固定 confirm"
has 'masked_id' app/templates/admin_account_delete.html "删除确认页只展示 masked_id"
hasnt '\|safe|onclick=|javascript:|<script' app/templates/admin_account_delete.html \
    "删除确认模板无 |safe / 内联 JS"
hasnt '<nav' app/templates/admin_accounts.html "账号页不再自带导航"
hasnt 'href="/admin/settings"' app/templates/admin_accounts.html \
    "账号页不再重复设置入口"
for nav in "/admin/accounts:账号" "/admin/images:图片" "/admin/settings:设置"; do
    nav_href="${nav%%:*}"
    nav_label="${nav##*:}"
    has "href=\"$nav_href\"" app/templates/base.html "base 统一导航含入口：$nav_href"
    has ">$nav_label</a>" app/templates/base.html "base 统一导航含文案：$nav_label"
done
has 'href="/admin/logs"' app/templates/admin_settings.html "设置页含日志入口"
has 'href="/admin/sources"' app/templates/admin_accounts.html "账号页含来源入口"
has 'class="form form--inline" method="post" action="/admin/settings/api-keys"' \
    app/templates/admin_settings.html "设置页 API 密钥创建表单在 panel head 同行"
has 'class="button" type="submit">筛选' app/templates/admin_accounts.html \
    "账号筛选按钮为主按钮"
has 'class="button" type="submit">筛选' app/templates/admin_images.html \
    "图片筛选按钮为主按钮"
hasnt 'button--secondary" type="submit">筛选' app/templates/admin_accounts.html \
    "账号筛选按钮不再用 secondary"
hasnt 'button--secondary" type="submit">筛选' app/templates/admin_images.html \
    "图片筛选按钮不再用 secondary"

printf '\n== 管理员登录（用户名 + 密码）==\n'
has 'name="username"' app/templates/login.html "登录页含 username 输入"
has 'name="password"' app/templates/login.html "登录页含 password 输入"
has 'name="new_username"' app/templates/admin_password.html "改密页含 new_username 输入"
has 'name="current_password"' app/templates/admin_password.html "改密页含 current_password 输入"
has 'name="new_password"' app/templates/admin_password.html "改密页含 new_password 输入"
hasnt 'name="password" value=' app/templates/login.html "登录页不回显密码"
has 'username: str = Form\(""\)' app/admin/routes.py "登录路由接收 username 表单字段"
has 'new_username: str = Form\(""\)' app/admin/routes.py "改密路由接收 new_username 表单字段"
has 'admin\.login\(username, password\)' app/admin/routes.py "登录走用户名 + 密码"
has 'token, current_password, new_username, new_password' app/admin/routes.py \
    "change_password 同时改用户名与密码（4 参数）"
has 'username=username' app/admin/routes.py "登录失败仅回填 username"
has 'DEFAULT_ADMIN_USERNAME = "admin"' app/admin/models.py "默认用户名为 admin"
has 'DEFAULT_ADMIN_PASSWORD = "admin"' app/admin/models.py "初始密码固定为 admin"
has 'return DEFAULT_ADMIN_PASSWORD' app/admin/initial.py "generate_initial_password 返回 admin"
has 'hash_initial' app/admin/passwords.py "初始密码走 hash_initial（允许短密码）"
has '_existing_password_text' app/admin/passwords.py "登录/当前密码只校验形态（允许短密码）"
has 'username' app/migrations/0005_admin.sql "admin_credentials 含 username 列"

printf '\n== 账号导入后台入口（S1–S4）静态约束 ==\n'
# 只处理管理员 HTTP 上传到受限暂存的内容：不读凭据样本目录、不新增预览路由。
has 'LocalImportStaging\(' app/admin/routes.py "导入入口使用受限本地暂存"
has 'ImportService\(' app/admin/routes.py "导入入口使用无状态 ImportService"
has 'prepare_staged' app/admin/routes.py "预览/确认/取消都重新准备暂存"
has 'confirm_staged' app/admin/routes.py "确认走整批原子 confirm_staged"
has 'cancel_staged' app/admin/routes.py "取消走绑定令牌 cancel_staged"
has 'UploadFile' app/admin/routes.py "上传接收 multipart 文件"
hasnt '/preview|/import/\{' app/admin/routes.py "导入入口无额外预览/参数化路由"
has 'multipart/form-data' app/templates/admin_import.html "上传页为 multipart 表单"
has 'name="staged_id"' app/templates/admin_import.html "预览页隐藏暂存 ID"
has 'name="confirmation_token"' app/templates/admin_import.html "预览页隐藏确认令牌"
has 'name="csrf"' app/templates/admin_import.html "导入页表单含 CSRF"
hasnt '\|safe|onclick=|javascript:|<script' app/templates/admin_import.html \
    "导入模板无 |safe / 内联 JS"
# 浏览器/文本导入、OAuth 与密码登录已合并在同一导入页；字段名只能作为输入框名/JSON 示例。
hasnt 'jwt_sub|email_hash|accountFile|account_file|id_token|http://' \
    app/templates/admin_import.html "导入模板不含 jwt_sub/email_hash/样本目录/明文 http"
has 'access_token' app/templates/admin_import.html "导入模板允许合法字段名：access_token"
has 'refresh_token' app/templates/admin_import.html "导入模板允许合法字段名：refresh_token"
has 'name="password"' app/templates/admin_import.html "导入模板允许密码登录输入框"
has 'name="email"' app/templates/admin_import.html "导入模板允许邮箱输入框"
has 'https://platform\.openai\.com' app/templates/admin_import.html \
    "导入模板只用上游固定 https 占位符"
import_hosts="$(grep -oE 'https://[A-Za-z0-9.-]+' app/templates/admin_import.html | uniq)"
if [ "$import_hosts" = "https://platform.openai.com" ]; then
    pass "导入模板 https 主机恰为 platform.openai.com（无其它外部端点）"
else
    bad "导入模板含非预期 https 主机：$import_hosts"
fi
if grep -Eq 'action="(https?:)?//' app/templates/admin_import.html; then
    bad "导入模板存在外部/协议相对 action"
else
    pass "导入模板所有 action 都是本地固定路由"
fi
has 'data-tabs' app/templates/admin_import.html "导入页用标签切换合并四种文本导入"
for tab in token session codex account; do
    has "data-tab-target=\"$tab\"" app/templates/admin_import.html "导入页含文本导入标签：$tab"
done
has 'action="/admin/accounts/import/browser"' app/templates/admin_import.html \
    "文本导入表单提交到固定 browser 路由"
has 'action="/admin/accounts/import/oauth/start"' app/templates/admin_import.html \
    "OAuth 开始在导入页内"
has 'action="/admin/accounts/import/oauth/finish"' app/templates/admin_import.html \
    "OAuth 完成在导入页内"
has 'action="/admin/accounts/password-login"' app/templates/admin_import.html \
    "密码登录表单已移到导入页"
has 'href="/admin/accounts/import"' app/templates/admin_accounts.html "账号页含导入入口"
hasnt '<details' app/templates/admin_accounts.html "账号页不再有 details 折叠区"
hasnt '更多导入方式|/admin/accounts/password-login|/admin/accounts/import/remote' \
    app/templates/admin_accounts.html "账号页不再有密码登录/远端导入表单"

printf '\n== api router 源级精确白名单（app/api/routes.py）==\n'
# 直接扫描对外 API 路由源码：不依赖测试文件名/测试名。
hasnt '/media|/healthz|/health|/chat|/responses|/anthropic|/oauth|EventSource' app/api/routes.py \
    "api router 源码不含 media/health/chat/responses/anthropic/oauth 等路径字面量"
has 'text/event-stream' app/api/routes.py "api 支持图片 SSE 流式响应"
hasnt 'WebSocket|websocket|EventSourceResponse' app/api/routes.py \
    "api router 源码不含 WebSocket/EventSource 响应"
hasnt 'app\.images\.adapter|UnconfiguredImageAdapter|UpstreamImageAdapter' app/api/routes.py \
    "api router 不 import/调用上游 adapter（只返回固定 503）"
hasnt 'accountFile|AccountService|read_temporary_credentials' app/api/routes.py \
    "api router 不读账号凭据/账号服务"
hasnt 'httpx|requests|urllib|socket|aiohttp|subprocess' app/api/routes.py \
    "api router 无网络/子进程客户端"
hasnt 'media_dir|media_tmp_dir|write_bytes|write_text|open\(' app/api/routes.py \
    "api router 不落盘/不写媒体目录"
hasnt 'print\(|logging' app/api/routes.py "api router 不打印/不记日志"
hasnt '@router\.(put|patch|delete|head|options)\(' app/api/routes.py \
    "api router 只有 GET/POST 装饰器"
hasnt 'include_router|add_api_route|add_route|APIRouter\(prefix' app/api/routes.py \
    "api router 无追加/前缀路由注册手段"

API_EXPECTED_ROUTES=(
    'get /v1/models'
    'post /v1/images/generations'
    'post /v1/images/edits'
)
api_decorators="$(grep -E '@router\.[a-z]+\(' app/api/routes.py)"
api_routes_normalized="$(printf '%s\n' "$api_decorators" \
    | sed -nE 's/^@router\.(get|post)\("([^"]*)"\)$/\1 \2/p')"
api_actual_count="$(printf '%s\n' "$api_decorators" | grep -c .)"
api_normalized_count="$(printf '%s\n' "$api_routes_normalized" | grep -c .)"
if [ "$api_actual_count" -eq "${#API_EXPECTED_ROUTES[@]}" ] \
    && [ "$api_normalized_count" -eq "$api_actual_count" ]; then
    pass "api router 装饰器共 ${#API_EXPECTED_ROUTES[@]} 条且格式严格"
else
    bad "api router 装饰器数量/格式不符（实际 $api_actual_count，可归一 $api_normalized_count，应为 ${#API_EXPECTED_ROUTES[@]}）"
fi
api_expected_sorted="$(printf '%s\n' "${API_EXPECTED_ROUTES[@]}" | sort)"
api_actual_sorted="$(printf '%s\n' "$api_routes_normalized" | grep . | sort)"
if [ "$api_actual_sorted" = "$api_expected_sorted" ]; then
    pass "api router 路径/方法集合精确等于 3 条白名单（无缺漏/无额外）"
else
    bad "api router 路径/方法集合与 3 条白名单不一致"
    printf '%s\n' "$api_actual_sorted" | sed 's/^/      actual: /'
fi
for route in "${API_EXPECTED_ROUTES[@]}"; do
    if printf '%s\n' "$api_routes_normalized" | grep -Fqx "$route"; then
        pass "api 白名单存在：$route"
    else
        bad "api 白名单缺失：$route"
    fi
done
# 补充证据：测试侧集合与固定错误/头契约。
if [ -f tests/test_api_routes.py ] && grep -q 'EXPECTED_ROUTES' tests/test_api_routes.py; then
    pass "api 路由测试含精确白名单集合（补充证据）"
else
    bad "缺少 api 路由精确白名单测试"
fi
has 'Cache-Control' app/api/routes.py "api 成功/错误响应含 Cache-Control 常量"
has 'X-Content-Type-Options' app/api/routes.py "api 响应含 X-Content-Type-Options 常量"
has 'error_spec\(|error_body\(' app/api/routes.py "api 错误体只来自固定错误规格"
has 'run_in_threadpool\(' app/api/routes.py "api 合法请求在线程池执行（不阻塞事件循环）"
has 'ImageGateway\(' app/api/routes.py "api 把生成交给上游编排层"
has 'IMAGE_CATALOG.resolve_generation\(' app/api/routes.py "生成请求按目录解析模型能力"
has 'IMAGE_CATALOG.resolve_edit\(' app/api/routes.py "编辑请求按目录解析模型能力"
has '_gateway_error\(' app/api/routes.py "上游/媒体异常折叠固定错误体"
has 'MediaStorageError' app/api/routes.py "媒体落盘失败映射固定错误"

printf '
== 上游图片链路（真实 adapter）静态约束 ==
'
for f in app/upstream/__init__.py app/upstream/errors.py app/upstream/http.py          app/upstream/pow.py app/upstream/turnstile.py app/upstream/imageinfo.py          app/upstream/client.py app/upstream/accounts.py app/upstream/adapter.py          app/upstream/gateway.py app/upstream/models.py app/upstream/slots.py          app/upstream/admin.py; do
    exists "$f"
done
has 'curl-cffi' pyproject.toml "pyproject 声明 curl-cffi（浏览器 TLS 指纹）"
has 'app.upstream' pyproject.toml "pyproject 声明 app.upstream 包"
has 'from curl_cffi import requests' app/upstream/http.py "http 层硬依赖 curl_cffi"
has 'chat-requirements/prepare' app/upstream/client.py "client 走 sentinel prepare"
has 'chat-requirements/finalize' app/upstream/client.py "client 走 sentinel finalize"
has 'proofofwork' app/upstream/client.py "client 处理 proof-of-work 挑战"
has '/backend-api/f/conversation' app/upstream/client.py "client 使用图片会话端点"
has '/backend-api/files' app/upstream/client.py "client 上传引用图"
has 'poll_image_results' app/upstream/client.py "client 轮询会话文档取图片"
has 'oauth/token' app/upstream/accounts.py "账号层用 refresh token 换 access token"
has 'read_temporary_credentials' app/upstream/accounts.py "账号层按单账号解密凭据"
has 'record_generation_failure' app/upstream/accounts.py "生成失败记录到账号状态机"
has 'media.store_result' app/upstream/gateway.py "结果只经媒体服务落盘"
has 'build_public_url' app/upstream/gateway.py "对外只发稳定媒体 URL"
has 'GATE.acquire' app/upstream/gateway.py "生成受并发闸门约束"
has 'queue_max_concurrency' app/upstream/gateway.py "并发上限来自运行参数"
has 'content_policy_violation' app/upstream/errors.py "上游内容策略拒绝固定分类"
for f in app/upstream/client.py app/upstream/accounts.py app/upstream/adapter.py          app/upstream/http.py app/upstream/gateway.py app/upstream/turnstile.py          app/upstream/pow.py app/upstream/slots.py app/upstream/imageinfo.py          app/upstream/errors.py app/upstream/models.py app/upstream/admin.py; do
    hasnt 'print\(|import logging|logger\.' "$f" "$f 不打印/不写日志（避免 token 泄漏）"
    hasnt 'accountFile' "$f" "$f 不引用凭据样本目录"
done
hasnt 'print\(' app/upstream/client.py "client 不打印任何内容"
has 'access_token=\*\*\*' app/upstream/client.py "client repr 不泄漏 token"
has 'class UpstreamError' app/upstream/errors.py "错误分类为固定 code"
has 'json_valid' app/accounts/repository.py "列表额度派生列不解析任意 JSON"
has 'has_quota_snapshot' app/templates/admin_accounts.html "账号列表只渲染派生额度"
has 'quota_remaining' app/templates/admin_accounts.html "账号列表展示剩余额度"
has '/refresh' app/templates/admin_accounts.html "账号列表提供真实刷新入口"

printf '\n== 媒体包（Phase 5B）静态约束 ==\n'
for f in app/migrations/0006_images.sql app/media/__init__.py app/media/models.py \
         app/media/repository.py app/media/storage.py app/media/service.py \
         app/media/admin.py app/media/routes.py; do
    exists "$f"
done
has 'ON DELETE SET NULL' app/migrations/0006_images.sql "images.account_id FK ON DELETE SET NULL"
has "format IN \('png', 'jpeg', 'webp'\)" app/migrations/0006_images.sql "images.format 仅三种"
has 'idx_images_expires_at' app/migrations/0006_images.sql "images 过期索引"
has 'idx_images_account_id' app/migrations/0006_images.sql "images 账号索引"
has 'idx_images_deleted_at' app/migrations/0006_images.sql "images 删除状态索引"
hasnt 'INSERT INTO audit_log|UPDATE audit_log|DELETE FROM audit_log|ALTER TABLE' app/migrations/0006_images.sql \
    "0006 不写审计/不回改旧对象（无 ALTER TABLE）"
for f in app/migrations/0006_images.sql app/media/models.py app/media/repository.py \
         app/media/storage.py app/media/service.py app/media/admin.py ; do
    hasnt 'httpx|requests|urllib|socket|aiohttp|subprocess' "$f" "$f 无网络/子进程"
    hasnt 'accountFile|read_temporary_credentials|decrypt_text|FieldCipher' "$f" \
        "$f 不读凭据/不解密"
done
has 'shutil\.disk_usage' app/media/storage.py "storage 使用 shutil.disk_usage 判定水位"
has 'os\.replace' app/media/storage.py "storage 原子替换写入"
has 'os\.replace' app/media/storage.py "storage 原子替换写入"
has '0o600' app/media/storage.py "storage 临时文件 0600"
has '0o750' app/media/storage.py "媒体目录 0750"
has 'DISK_LOW' app/media/service.py "service 映射固定 disk_low"
has 'RuntimeSettingsService' app/media/service.py "service 读取 runtime settings"
has 'retention_days' app/media/service.py "新图到期按 runtime retention_days"
has 'request\.url\.query' app/media/routes.py "公开路由拒绝任何 query"
has 'require_image_id' app/media/routes.py "公开路由只接受随机 32hex ID"
hasnt 'store_result' app/media/routes.py "路由绝不调用 store_result（不造图）"
has 'Cache-Control' app/media/routes.py "媒体响应含 Cache-Control no-store"
has 'X-Content-Type-Options' app/media/routes.py "媒体响应含 nosniff"
for f in app/media/models.py app/media/repository.py app/media/storage.py \
         app/media/service.py app/media/admin.py; do
    hasnt 'Thread|BackgroundTasks|asyncio|schedule|sleep\(' "$f" "$f 无定时/后台任务"
    hasnt 'print\(|logging|"""logger|logger' "$f" "$f 不打印/不记日志"
done
hasnt 'app\.api|ApiKeyService|Authorization|x-api-key|api_keys' app/media/routes.py \
    "media 路由不校 API Key/不 import 对外 API 包"
hasnt 'request\.headers' app/media/routes.py "media 路由不读请求头（不从 Host 推导）"
hasnt 'print\(|logging' app/media/routes.py "media 路由不打印/不记日志（不记 URL/sig）"
hasnt '@router\.(put|patch|delete|head|options)\(' app/media/routes.py \
    "media router 只有 GET"
hasnt 'include_router|add_api_route|add_route|APIRouter\(prefix' app/media/routes.py \
    "media router 无追加/前缀路由注册手段"
MEDIA_EXPECTED_ROUTES=(
    'get /media/images/{image_id}'
)
media_decorators="$(grep -E '@router\.[a-z]+\(' app/media/routes.py)"
media_routes_normalized="$(printf '%s\n' "$media_decorators" \
    | sed -nE 's/^@router\.(get|post)\("([^"]*)"\)$/\1 \2/p')"
media_actual_count="$(printf '%s\n' "$media_decorators" | grep -c .)"
media_normalized_count="$(printf '%s\n' "$media_routes_normalized" | grep -c .)"
if [ "$media_actual_count" -eq 1 ] \
    && [ "$media_normalized_count" -eq "$media_actual_count" ]; then
    pass "media router 装饰器共 1 条且格式严格"
else
    bad "media router 装饰器数量/格式不符（实际 $media_actual_count，可归一 $media_normalized_count，应为 1）"
fi
if [ "$(printf '%s\n' "$media_routes_normalized" | grep .)" = "${MEDIA_EXPECTED_ROUTES[0]}" ]; then
    pass "media router 路径/方法集合精确等于 1 条白名单"
else
    bad "media router 路径/方法集合与 1 条白名单不一致"
    printf '%s\n' "$media_routes_normalized" | sed 's/^/      actual: /'
fi
if [ -f tests/test_media_routes.py ] && grep -q 'EXPECTED_ROUTES' tests/test_media_routes.py; then
    pass "媒体路由测试含精确白名单集合（补充证据）"
else
    bad "缺少媒体路由精确白名单测试"
fi

printf '
== 图片库（Phase 5C）静态约束 ==
'
for f in app/media/admin.py          app/templates/admin_images.html          app/templates/admin_image_delete.html          app/templates/admin_image_batch_delete.html; do
    exists "$f"
done
hasnt 'RETIRED_VERSIONS|drop_image_download_tokens' app/migrate.py \
    "migrate 不再保留退役版本兼容表"
hasnt 'image_download_tokens' app/migrations/0006_images.sql \
    "0006 不引用已退役的下载令牌表"
has 'MediaService\(' app/admin/routes.py "图片库复用 MediaService 软删除"
hasnt 'DownloadTokenService|download_content_url' app/admin/routes.py     "管理面不再使用一次性下载令牌"
has 'FileResponse' app/admin/routes.py "图片内容用 FileResponse 固定 MIME"
has 'Referrer-Policy' app/admin/routes.py "图片内容响应 no-referrer"
has 'query_params' app/admin/routes.py "content 拒绝任何 query"
has 'require_batch_ids' app/admin/routes.py "批量选择固定上限/唯一校验"
has 'DELETE_CONFIRM_VALUE' app/admin/routes.py "图片删除双步确认值"
hasnt 'sealed_digest|purge_download_tokens' app/bootstrap.py     "bootstrap 不再清理下载令牌"
for t in app/templates/admin_images.html app/templates/admin_image_delete.html          app/templates/admin_image_batch_delete.html; do
    has 'masked_id' "$t" "$t 只展示掩码图片 ID"
    has 'name="csrf"' "$t" "$t 含 CSRF"
    hasnt '\|safe|onclick=|javascript:|<script' "$t" "$t 无 |safe / 内联 JS"
    hasnt 'token_hash|sha256|account_id|source_type|accountFile' "$t"         "$t 不渲染 digest/账号/凭据"
done
hasnt 'download=' app/templates/admin_images.html "列表模板不渲染下载令牌"
hasnt 'download=' app/templates/admin_image_delete.html "删除确认页不渲染下载令牌"
hasnt 'download=' app/templates/admin_image_batch_delete.html "批量确认页不渲染下载令牌"
has 'href="/admin/images"' app/templates/base.html "base 统一导航含图片入口"
hasnt '/admin/images/{image_id}/{action}' app/admin/routes.py "图片路由无通配 action"

printf '\n== 备份/恢复维护命令静态约束 ==\n'
for f in app/backup/__init__.py app/backup/__main__.py app/backup/models.py \
         app/backup/layout.py app/backup/service.py app/backup/cli.py; do
    exists "$f"
done
has 'app.backup' pyproject.toml "pyproject 声明 app.backup 包"
for f in app/backup/models.py app/backup/layout.py app/backup/service.py app/backup/cli.py; do
    hasnt 'httpx|requests|urllib|socket|aiohttp|subprocess' "$f" "$f 无网络/子进程"
    hasnt 'accountFile|read_temporary_credentials|decrypt_text|FieldCipher' "$f" \
        "$f 不读凭据/不解密"
done
has 'backup_dir' app/backup/layout.py "快照目录固定来自 Paths.backup_dir"
has 'MEDIA_TMP_NAME' app/backup/layout.py "媒体扫描显式排除 media/tmp"
has '\.backup\(' app/backup/service.py "SQLite 一致性副本/覆盖使用 backup API"
has 'confirmation_required' app/backup/service.py "restore 缺少确认固定拒绝"
has 'confirmation_required' app/backup/cli.py "CLI restore 缺少 --confirm 固定拒绝"
has 'maintenance' app/backup/cli.py "restore 输出停机/维护前置说明"
has 'invalid_snapshot_name' app/backup/models.py "快照名严格单段校验"
has 'rollback' app/backup/service.py "恢复前创建回滚快照"
for f in app/backup/service.py app/backup/cli.py app/backup/layout.py; do
    hasnt '@router|APIRouter|FastAPI|include_router|mount\(' "$f" "$f 无 HTTP 路由面"
done
hasnt 'rmtree\(|rm -rf|volume prune|down -v' app/backup/service.py "service 不做危险删除"

printf '\n== 只读路径最小静态约束 ==\n'
has 'read_only=True' app/readiness.py "readiness 显式走只读路径"
has 'read_only: bool = False' app/migrate.py "migrate 提供 read_only 开关"
has 'schema_table_exists' app/migrate.py "migrate 只读判断 schema_migrations（不建表）"
has 'def read_only_uri' app/db.py "db 提供百分号编码的只读 URI"
has 'mode=ro' app/db.py "只读连接使用 mode=ro"
hasnt 'f"file:\{path\.as_posix\(\)\}\?mode=ro"' app/db.py "不直接拼接未编码的只读 URI"

printf '\n== compose.yaml ==\n'
app_block="$(awk '/^  app:/{f=1;next} f&&/^  [A-Za-z0-9_-]+:/{f=0} f' compose.yaml)"
caddy_block="$(awk '/^  caddy:/{f=1;next} f&&/^  [A-Za-z0-9_-]+:/{f=0} f' compose.yaml)"

if printf '%s\n' "$app_block" | grep -Eq '^    ports:'; then
    bad "app 不得发布宿主端口（禁止 ports:）"
else
    pass "app 无 ports:"
fi
if printf '%s\n' "$app_block" | grep -Eq '^      - "8080"'; then
    pass "app 仅 expose 8080"
else
    bad "app 缺少 expose 8080"
fi
if printf '%s\n' "$caddy_block" | grep -Eq '"80:80"'; then pass "caddy 公布 80"; else bad "caddy 未公布 80"; fi
if printf '%s\n' "$caddy_block" | grep -Eq '"443:443"'; then pass "caddy 公布 443"; else bad "caddy 未公布 443"; fi
has 'restart: unless-stopped' compose.yaml "restart: unless-stopped"
has 'mem_limit:' compose.yaml "配置内存限制"
has 'driver: json-file' compose.yaml "json-file 日志驱动"
has 'max-size:' compose.yaml "日志轮转 max-size"
has 'max-file:' compose.yaml "日志轮转 max-file"
net_of() { # block
    printf '%s\n' "$1" | awk '/^    networks:/{f=1;next} f&&/^    [A-Za-z]/{f=0} f'
}
app_nets="$(net_of "$app_block")"
caddy_nets="$(net_of "$caddy_block")"
egress_block="$(awk '/^  egress:/{f=1;next} f&&/^  [A-Za-z0-9_-]+:/{f=0} f' compose.yaml)"

if printf '%s\n' "$app_nets" | grep -Eq '^[[:space:]]*-[[:space:]]*internal$'; then
    pass "app 接入 internal 网络"
else
    bad "app 未接入 internal 网络"
fi
if printf '%s\n' "$app_nets" | grep -Eq '^[[:space:]]*-[[:space:]]*egress$'; then
    pass "app 接入 egress 网络（仅出站）"
else
    bad "app 未接入 egress 网络"
fi
if printf '%s\n' "$caddy_nets" | grep -Eq '^[[:space:]]*-[[:space:]]*edge$' \
    && printf '%s\n' "$caddy_nets" | grep -Eq '^[[:space:]]*-[[:space:]]*internal$'; then
    pass "caddy 仅接入 edge + internal"
else
    bad "caddy 网络应为 edge + internal"
fi
if printf '%s\n' "$caddy_nets" | grep -Eq '^[[:space:]]*-[[:space:]]*egress$'; then
    bad "caddy 不得接入 egress"
else
    pass "caddy 不接入 egress"
fi
if printf '%s\n' "$egress_block" | grep -Eq 'internal:[[:space:]]*true'; then
    bad "egress 网络不得为 internal（需上游直连出站）"
else
    pass "egress 为非 internal 出站网络"
fi
if printf '%s\n' "$app_block" | grep -Eq 'RESULT_MAX_BYTES:[[:space:]]*\$\{RESULT_MAX_BYTES:-8388608\}'; then
    pass "app 显式传入 RESULT_MAX_BYTES（默认 8388608）"
else
    bad "app 缺少 RESULT_MAX_BYTES 环境变量"
fi

has '^  internal:' compose.yaml "internal 网络"
has '^  edge:' compose.yaml "edge 网络"
has '^  egress:' compose.yaml "egress 网络"
hasnt '^secrets:' compose.yaml "无 Compose secrets 段"
hasnt 'image:.*latest' compose.yaml "镜像 tag 不含 latest"

volume_names="$(awk '/^volumes:/{f=1;next} f&&/^[^[:space:]]/{f=0} f&&/^  [A-Za-z0-9_-]+:/{gsub(":","",$1); print $1}' compose.yaml)"
for v in chatgpt2api_db chatgpt2api_media chatgpt2api_config \
         chatgpt2api_secrets chatgpt2api_backup caddy_data caddy_config; do
    if printf '%s\n' "$volume_names" | grep -qx "$v"; then pass "具名卷存在：$v"; else bad "缺少具名卷：$v"; fi
done
vol_count="$(printf '%s\n' "$volume_names" | grep -c .)"
if [ "$vol_count" -eq 7 ]; then pass "具名卷共 7 个"; else bad "具名卷数量为 $vol_count（应为 7）"; fi

printf '\n== Caddyfile ==\n'
has 'reverse_proxy app:8080' deploy/Caddyfile "反代唯一上游 app:8080"
has 'MAX_BODY_BYTES' deploy/Caddyfile "请求体上限使用 MAX_BODY_BYTES"
has 'request_body' deploy/Caddyfile "启用 request_body 上限"
has '\{\$DOMAIN\}' deploy/Caddyfile "域名使用环境占位"
hasnt '^[[:space:]]*log[[:space:]]*\{' deploy/Caddyfile "无 access log 段"
hasnt 'healthz|health' deploy/Caddyfile "无 healthz/健康探测特例"
hasnt 'admin[[:space:]]+:[0-9]' deploy/Caddyfile "未开放 admin API 端口"

printf '\n== 单文件部署（deploy/docker-compose.yml） ==\n'
if [ -f deploy/docker-compose.yml ]; then
    pass "文件存在：deploy/docker-compose.yml"
    has '^name: chatgpt2api-lite$' deploy/docker-compose.yml "单文件工程名 chatgpt2api-lite"
    has '^x-public-base-url: &public-base-url https://' deploy/docker-compose.yml \
        "域名 anchor x-public-base-url 为唯一域名变量"
    has '^x-app-image: &app-image ghcr.io/wr2333/chatgpt2api-lite:sha-[0-9a-f][0-9a-f]*$' \
        deploy/docker-compose.yml "app 镜像为 GHCR 预构建 sha tag"
    has '^[[:space:]]*image: [*]app-image$' deploy/docker-compose.yml "app image 引用 x-app-image"
    hasnt '^[[:space:]]*build:' deploy/docker-compose.yml "单文件不构建（无 build:）"
    hasnt 'Caddyfile' deploy/docker-compose.yml "单文件不挂载 Caddy 配置文件"
    hasnt '^[[:space:]]*image:[[:space:]]*[^[:space:]]*:latest' deploy/docker-compose.yml \
        "单文件镜像 tag 不含 latest"
    has 'PUBLIC_BASE_URL: [*]public-base-url' deploy/docker-compose.yml \
        "app 的 PUBLIC_BASE_URL 引用域名 anchor"
    single_app_block="$(awk '/^  app:/{f=1;next} f&&/^  [A-Za-z0-9_-]+:/{f=0} f' deploy/docker-compose.yml)"
    single_caddy_block="$(awk '/^  caddy:/{f=1;next} f&&/^  [A-Za-z0-9_-]+:/{f=0} f' deploy/docker-compose.yml)"
    if printf '%s\n' "$single_app_block" | grep -Eq '^    ports:'; then
        bad "单文件 app 不得发布宿主端口（禁止 ports:）"
    else
        pass "单文件 app 无 ports:"
    fi
    if printf '%s\n' "$single_app_block" | grep -Eq '^      - "8080"'; then
        pass "单文件 app 仅 expose 8080"
    else
        bad "单文件 app 缺少 expose 8080"
    fi
    if printf '%s\n' "$single_caddy_block" | grep -Fq '"80:80"' \
        && printf '%s\n' "$single_caddy_block" | grep -Fq '"443:443"'; then
        pass "单文件 caddy 公布 80/443"
    else
        bad "单文件 caddy 未公布 80/443"
    fi
    if printf '%s\n' "$single_caddy_block" | grep -Fq 'reverse-proxy' \
        && printf '%s\n' "$single_caddy_block" | grep -Fq 'app:8080'; then
        pass "单文件 caddy 用 reverse-proxy 反代 app:8080"
    else
        bad "单文件 caddy 缺少 reverse-proxy app:8080"
    fi
    for net in internal edge egress; do
        if grep -Eq "^  ${net}:$" deploy/docker-compose.yml; then
            pass "单文件 ${net} 网络"
        else
            bad "单文件缺少 ${net} 网络"
        fi
    done
    if [ "$(awk '/^  internal:$/{f=1;next} f&&/^  [A-Za-z]/{f=0} f' deploy/docker-compose.yml \
        | grep -Ec '^    internal: true$')" -eq 1 ]; then
        pass "单文件 internal 网络为 internal: true"
    else
        bad "单文件 internal 网络不是 internal: true"
    fi
    single_volumes="$(awk '/^volumes:/{f=1;next} f&&/^[^[:space:]]/{f=0} f&&/^  [A-Za-z0-9_-]+:/{gsub(":","",$1); print $1}' deploy/docker-compose.yml)"
    for v in chatgpt2api_db chatgpt2api_media chatgpt2api_config \
             chatgpt2api_secrets chatgpt2api_backup caddy_data caddy_config; do
        if printf '%s\n' "$single_volumes" | grep -qx "$v"; then
            pass "单文件具名卷存在：$v"
        else
            bad "单文件缺少具名卷：$v"
        fi
    done
    single_vol_count="$(printf '%s\n' "$single_volumes" | grep -c .)"
    if [ "$single_vol_count" -eq 7 ]; then
        pass "单文件具名卷共 7 个"
    else
        bad "单文件具名卷数量为 $single_vol_count（应为 7）"
    fi
    if [ "$(grep -c 'no-new-privileges:true' deploy/docker-compose.yml)" -eq 2 ] \
        && [ "$(grep -c '^    logging: [*]default-logging$' deploy/docker-compose.yml)" -eq 2 ] \
        && grep -Eq '^    mem_limit: ' deploy/docker-compose.yml \
        && grep -Eq '^    restart: unless-stopped$' deploy/docker-compose.yml; then
        pass "单文件保留降权/日志轮转/mem_limit/restart"
    else
        bad "单文件缺少 no-new-privileges/logging/mem_limit/restart"
    fi
else
    bad "缺少文件：deploy/docker-compose.yml"
fi

printf '\n== .env.example ==\n'
hasnt '(sk-|ghp_|BEGIN [A-Z ]*PRIVATE KEY|password[[:space:]]*=[[:space:]]*[^[:space:]]+)' .env.example ".env.example 不含密钥/口令类值"
has 'MAX_BODY_BYTES=' .env.example "含非敏感占位 MAX_BODY_BYTES"
has '^RESULT_MAX_BYTES=8388608$' .env.example "含非敏感默认 RESULT_MAX_BYTES=8388608"

printf '\n== RESULT_MAX_BYTES 贯通（compose → app 配置）==\n'
exists app/config.py
has 'DEFAULT_RESULT_MAX_BYTES[[:space:]]*=[[:space:]]*8_388_608' app/config.py "config 默认值 8388608"
has 'RESULT_MAX_BYTES' app/config.py "config 读取 RESULT_MAX_BYTES"

printf '\n== entrypoint 脱敏 ==\n'
has '^umask 077$' scripts/entrypoint.sh "入口脚本 umask 077"
hasnt '^[[:space:]]*(cat|ls|tree|find[[:space:]].*-print)[[:space:]]' scripts/entrypoint.sh "入口脚本不打印文件内容/列表"
hasnt 'printenv|env[[:space:]]*$' scripts/entrypoint.sh "入口脚本不 dump 环境变量"
hasnt 'chown[[:space:]]+-R' scripts/entrypoint.sh "入口脚本不对大媒体卷递归 chown"
hasnt 'chmod[[:space:]]+0?440' scripts/entrypoint.sh "入口脚本不设 0440 组读模式"

printf '\n== 部署一致性：数据布局 / 镜像 tag / 权限与日志 ==\n'
# 数据根与卷布局：compose 的 /data 子目录必须与 app/config.py 的 Paths 派生一致。
has 'APP_DATA_DIR: /data' compose.yaml "app 数据根固定 /data"
has 'APP_DATA_DIR=/data' Dockerfile "镜像默认 APP_DATA_DIR=/data"
has 'DEFAULT_DATA_DIR = "/data"' app/config.py "config 默认数据根 /data"
layout_ok=1
for pair in \
    'db_dir = root / DB_DIRNAME' \
    'media_dir = root / MEDIA_DIRNAME' \
    'config_dir=root / CONFIG_DIRNAME' \
    'secrets_dir=root / SECRETS_DIRNAME' \
    'backup_dir=root / BACKUP_DIRNAME'; do
    grep -Fq -- "$pair" app/config.py || layout_ok=0
done
if [ "$layout_ok" -eq 1 ]; then
    pass "Paths 由 /data 根派生 db/media/config/secrets/backup"
else
    bad "Paths 未按 /data 根派生全部五个子目录"
fi
for d in db media config secrets backup; do
    if printf '%s\n' "$app_block" | grep -Fxq "      - chatgpt2api_${d}:/data/${d}"; then
        pass "app 挂载 chatgpt2api_${d} → /data/${d}"
    else
        bad "app 缺少挂载 chatgpt2api_${d}:/data/${d}"
    fi
done
has 'return \(self\.db_dir, self\.media_dir, self\.media_tmp_dir, self\.backup_dir\)' app/config.py \
    "就绪检查写目录含 db/media(tmp)/backup（不含 config/secrets）"

# 固定镜像 tag（禁止 latest / 浮动 tag）。
has 'image: chatgpt2api-lite-app:\$\{APP_IMAGE_TAG:-0\.1\.0\}' compose.yaml \
    "app 镜像 tag 固定为 APP_IMAGE_TAG（默认 0.1.0）"
has '^    image: caddy:2\.8\.4-alpine$' compose.yaml "caddy 镜像固定 2.8.4-alpine"
has '^APP_IMAGE_TAG=0\.1\.0$' .env.example ".env.example 固定 APP_IMAGE_TAG=0.1.0"
hasnt 'APP_IMAGE_TAG=latest|APP_IMAGE_TAG=main' .env.example ".env.example 不使用浮动 tag"

# 两个服务都必须降权与日志轮转。
if [ "$(grep -c 'no-new-privileges:true' compose.yaml)" -eq 2 ]; then
    pass "app/caddy 均设置 no-new-privileges"
else
    bad "no-new-privileges 不是恰好 2 处（app/caddy）"
fi
if [ "$(grep -c '^    logging: \*default-logging$' compose.yaml)" -eq 2 ]; then
    pass "app/caddy 均使用统一日志轮转"
else
    bad "app/caddy 未同时使用 logging: *default-logging"
fi
has '^x-logging: &default-logging$' compose.yaml "x-logging 锚点为唯一轮转定义"

printf '\n== 独立程序构建静态约束 ==\n'
has 'uvicorn\.run' app/standalone.py "standalone 使用 uvicorn.run"
has '\-\-check' app/standalone.py "standalone 提供 --check"
has 'APP_DATA_DIR' app/standalone.py "standalone 设置 APP_DATA_DIR"
has 'PUBLIC_BASE_URL' app/standalone.py "standalone 设置 PUBLIC_BASE_URL"
has '"public_base_url"' deploy/standalone/config.example.json "standalone 示例含 public_base_url"
has '"host"' deploy/standalone/config.example.json "standalone 示例含 host"
has '"port"' deploy/standalone/config.example.json "standalone 示例含 port"
has '"data_dir"' deploy/standalone/config.example.json "standalone 示例含 data_dir"
has '"upstream_proxy"' deploy/standalone/config.example.json "standalone 示例含 upstream_proxy"
has '"log_level"' deploy/standalone/config.example.json "standalone 示例含 log_level"
has '^  standalone:' .github/workflows/publish-image.yml "publish workflow 含 standalone job"
has 'ubuntu-22\.04' .github/workflows/publish-image.yml "standalone 使用 ubuntu-22.04"
has 'pyinstaller' .github/workflows/publish-image.yml "standalone 安装 PyInstaller"
has '\-\-add-data' .github/workflows/publish-image.yml "standalone 收集资源"
has '\-\-check' .github/workflows/publish-image.yml "standalone smoke 使用 --check"
has 'upload-artifact' .github/workflows/publish-image.yml "standalone 上传 artifact"

printf '\n== CI 与构建静态约束 ==\n'
# 恰好两个 workflow：ci.yml（门禁 + amd64 构建检查）与 publish-image.yml（构建并推送 GHCR）。
exists .github/workflows/ci.yml
exists .github/workflows/publish-image.yml
workflow_count="$(ls -1 .github/workflows/*.yml .github/workflows/*.yaml 2>/dev/null | grep -c .)"
if [ "$workflow_count" -eq 2 ]; then
    pass "workflow 恰为两个（ci.yml + publish-image.yml）"
else
    bad ".github/workflows 下 workflow 数量为 $workflow_count（应为 2）"
fi

# 固定版本：基础镜像必须带明确 version tag，任何位置都不得出现 latest。
has '^FROM python:3\.12-slim-bookworm$' Dockerfile "基础镜像使用明确版本 tag（python:3.12-slim-bookworm）"
hasnt '^FROM[[:space:]]+[^[:space:]]*:latest([[:space:]]|$)' Dockerfile "Dockerfile 基础镜像不使用 latest"
hasnt '^FROM[[:space:]]+[^[:space:]]*:(main|master|stable|edge)([[:space:]]|$)' Dockerfile \
    "Dockerfile 基础镜像不使用浮动 tag"
hasnt '^(image|tags):[[:space:]]*[^[:space:]]*:latest$' .github/workflows/ci.yml "CI 构建 tag 不使用 latest"
has 'tags: chatgpt2api-lite-app:sha-\$\{\{ github\.sha \}\}' .github/workflows/ci.yml \
    "CI 构建 tag 使用 commit SHA"
has '^accountFile/$' .dockerignore ".dockerignore 继续排除 accountFile/"
has '^\.env$' .dockerignore ".dockerignore 继续排除 .env"
has '^tests/$' .dockerignore ".dockerignore 继续排除 tests/"

# CI 门禁：触发、Python 版本、依赖安装、门禁命令、最小权限、无 secrets/无 pull_request_target。
has '^  pull_request:$' .github/workflows/ci.yml "CI 触发 pull_request"
has '^    branches: \[main\]$' .github/workflows/ci.yml "CI 触发 push 到 main"
has 'python-version: "3\.12"' .github/workflows/ci.yml "CI 使用 Python 3.12"
has 'pip install -e "\.\[dev\]"' .github/workflows/ci.yml "CI 按 pyproject 安装 dev extra"
has 'bash scripts/verify-phase0\.sh' .github/workflows/ci.yml "CI 运行现有静态门禁"
has 'python -m compileall -q app tests' .github/workflows/ci.yml "CI 运行 compileall"
has 'python -m unittest discover -s tests -t \.' .github/workflows/ci.yml "CI 运行项目既有 unittest 门禁"
has '^permissions:$' .github/workflows/ci.yml "CI 声明显式 permissions"
has '^  contents: read$' .github/workflows/ci.yml "CI 权限最小化（contents: read）"
hasnt 'permissions: write-all|contents: write|packages: write' .github/workflows/ci.yml \
    "CI 不授予写权限"
hasnt 'pull_request_target' .github/workflows/ci.yml "CI 不使用 pull_request_target"
hasnt 'secrets\.|\$\{\{ *secrets' .github/workflows/ci.yml "CI 不读取 secrets"
hasnt 'password' .github/workflows/ci.yml "CI 不含口令类字段"

# CI 构建检查：只用 buildx 构建 linux/amd64，push: false，无 QEMU、无 login/push/发布步骤。
has 'docker/setup-buildx-action@v3' .github/workflows/ci.yml "CI 使用官方 buildx action"
has 'docker/build-push-action@v6' .github/workflows/ci.yml "CI 使用官方构建 action"
has '^          platforms: linux/amd64$' .github/workflows/ci.yml "CI 只构建 linux/amd64"
has '^          push: false$' .github/workflows/ci.yml "构建验证必须 push: false"
hasnt 'setup-qemu-action|qemu' .github/workflows/ci.yml "CI 不使用 QEMU（amd64 本机构建）"
hasnt 'linux/arm64' .github/workflows/ci.yml "CI 不再构建 arm64"
hasnt 'push: true|docker push|docker/login-action|username:|registry:|publish' .github/workflows/ci.yml \
    "CI 无 registry 登录/push/发布步骤"

# Publish workflow：main/tag/dispatch 触发，为 GHCR 构建并推送 amd64 镜像。
has '^  workflow_dispatch:$' .github/workflows/publish-image.yml "publish 支持手动触发"
has '^    branches: \[main\]$' .github/workflows/publish-image.yml "publish 在 push main 触发"
has '^permissions:$' .github/workflows/publish-image.yml "publish 声明显式 permissions"
has '^  contents: read$' .github/workflows/publish-image.yml "publish 只读仓库内容"
has '^  packages: write$' .github/workflows/publish-image.yml "publish 可推送 packages"
has 'docker/login-action@v3' .github/workflows/publish-image.yml "publish 登录镜像仓库"
has '^          registry: ghcr\.io$' .github/workflows/publish-image.yml "publish 登录 GHCR"
has 'secrets\.GITHUB_TOKEN' .github/workflows/publish-image.yml "publish 用 GITHUB_TOKEN 登录"
has 'ghcr\.io/\$\{\{ github\.repository \}\}' .github/workflows/publish-image.yml \
    "publish 镜像地址为 ghcr.io/<repo>"
has 'docker/build-push-action@v6' .github/workflows/publish-image.yml "publish 使用官方构建 action"
has '^          platforms: linux/amd64$' .github/workflows/publish-image.yml "publish 只构建 linux/amd64"
has '^          push: true$' .github/workflows/publish-image.yml "publish 必须 push: true"
has 'metadata-action@v5' .github/workflows/publish-image.yml "publish 用 metadata 生成 tag"
has 'tags: \$\{\{ steps\.meta\.outputs\.tags \}\}' .github/workflows/publish-image.yml \
    "publish 构建 tag 来自 metadata 输出（非裸 latest）"

# RUNBOOK 必须说明 CI 只是门禁 + 非发布构建，真实镜像由 GitHub 构建并推到 GHCR。
has 'workflow' RUNBOOK.md "RUNBOOK 说明 CI 查看方式"
has '非发布' RUNBOOK.md "RUNBOOK 明确构建检查非发布"
has 'GHCR' RUNBOOK.md "RUNBOOK 说明 GHCR 预构建镜像"
has 'docker pull ghcr\.io/' RUNBOOK.md "RUNBOOK 记录服务器 pull 预构建镜像"
has 'docker tag' RUNBOOK.md "RUNBOOK 说明 tag 到本地固定镜像名"

printf '\n== 运维文档与包装脚本（RUNBOOK / ops.sh）==\n'
# RUNBOOK：固定容器内调用、维护态前置、命令/退出码/快照限制。
has 'docker compose run --rm --no-deps app' RUNBOOK.md "RUNBOOK 固定容器内调用方式"
has 'python -m app\.readiness' RUNBOOK.md "RUNBOOK 记录 readiness"
has 'python -m app\.backup create' RUNBOOK.md "RUNBOOK 记录 backup create"
has 'python -m app\.backup verify' RUNBOOK.md "RUNBOOK 记录 backup verify"
has 'python -m app\.backup restore' RUNBOOK.md "RUNBOOK 记录 backup restore"
has --confirm RUNBOOK.md "RUNBOOK 记录 restore 确认参数"
has 'docker compose stop app' RUNBOOK.md "RUNBOOK 要求恢复前先停 app"
has 'rollback' RUNBOOK.md "RUNBOOK 记录覆盖前 rollback 快照"
has '退出码' RUNBOOK.md "RUNBOOK 记录退出码语义"
has '不包含' RUNBOOK.md "RUNBOOK 明确快照不含 secrets"
has '不是跨资源崩溃原子' RUNBOOK.md "RUNBOOK 明确 DB/媒体非跨资源原子"
has '密钥卷' RUNBOOK.md "RUNBOOK 要求密钥卷单独备份"
has '未在真实 Docker' RUNBOOK.md "RUNBOOK 不声称 Docker/Linux/HTTPS 已实测"
hasnt ':latest|APP_IMAGE_TAG=latest' RUNBOOK.md "RUNBOOK 不使用 latest tag"
hasnt 'accountFile' RUNBOOK.md "RUNBOOK 不引用凭据样本目录"
# 升级/回滚：tag 只从 .env 读取，且启动一律 --no-build（禁止隐式 build 污染旧 tag）。
has 'docker compose up -d --no-build app' RUNBOOK.md "RUNBOOK 启动/回滚使用 --no-build"
hasnt 'APP_IMAGE_TAG=[^[:space:]]+[[:space:]]+docker[[:space:]]+compose' RUNBOOK.md \
    "RUNBOOK 不用单命令 APP_IMAGE_TAG 前缀切换 tag"
# 密钥卷：不提供明文 tar 之类的可复制备份命令。
hasnt 'entrypoint[[:space:]]+tar|secrets-[^[:space:]]*\.tar' RUNBOOK.md \
    "RUNBOOK 不提供密钥卷明文 tar 命令"
# 危险命令只允许出现在同一行的“禁止”说明里（禁止复制成可执行步骤）。
doc_unsafe="$(grep -nE 'down[[:space:]]+-v|volume[[:space:]]+prune|system[[:space:]]+prune|rm[[:space:]]+-rf[[:space:]]+/' RUNBOOK.md \
    | grep -v '禁止' || true)"
if [ -z "$doc_unsafe" ]; then
    pass "RUNBOOK 危险删除命令仅出现在禁止说明行"
else
    bad "RUNBOOK 含非禁止语境的危险删除命令"
fi

# ops.sh：POSIX sh、固定子命令、参数校验、无危险删除、不自动启停。
if [ "$(sed -n 1p scripts/ops.sh)" = "#!/bin/sh" ]; then
    pass "scripts/ops.sh 固定 POSIX shebang"
else
    bad "scripts/ops.sh shebang 必须为 #!/bin/sh"
fi
has '^set -eu$' scripts/ops.sh "ops.sh 启用 set -eu"
for sub in readiness backup-create backup-verify backup-restore; do
    if grep -Fq -- "    $sub)" scripts/ops.sh; then
        pass "ops.sh 固定子命令：$sub"
    else
        bad "ops.sh 缺少固定子命令：$sub"
    fi
done
has 'docker compose run --rm --no-deps app' scripts/ops.sh "ops.sh 固定容器内调用方式"
has 'snapshot-\[0-9\]' scripts/ops.sh "ops.sh 快照名按严格单段形态校验"
has 'invalid_snapshot_name' scripts/ops.sh "ops.sh 非法快照名固定错误"
has 'confirmation_required' scripts/ops.sh "ops.sh 缺少 --confirm 固定错误"
has 'restore "\$1" --confirm' scripts/ops.sh "ops.sh restore 固定追加 --confirm"
has 'docker compose stop app' scripts/ops.sh "ops.sh 恢复前固定提示先停 app"
hasnt 'eval' scripts/ops.sh "ops.sh 无动态求值"
hasnt 'down[[:space:]]+-v|volume[[:space:]]+prune|system[[:space:]]+prune|rm[[:space:]]+-rf[[:space:]]+/' scripts/ops.sh \
    "ops.sh 无危险卷/目录删除"
hasnt '^[[:space:]]*docker compose (up|start|stop|restart)\b' scripts/ops.sh \
    "ops.sh 不自动启停 app（stop 仅作提示文本）"
hasnt '\[\[|function[[:space:]]|readonly |local ' scripts/ops.sh "ops.sh 无 bash 专有语法"
hasnt 'accountFile|:latest' scripts/ops.sh "ops.sh 不引用凭据样本目录/不使用 latest"
if [ -x scripts/ops.sh ]; then
    pass "scripts/ops.sh 可执行位已设置"
else
    bad "scripts/ops.sh 缺少可执行位（应 0755）"
fi
ops_mode="$(git ls-files -s -- scripts/ops.sh 2>/dev/null | awk '{print $1}')"
if [ -z "$ops_mode" ] || [ "$ops_mode" = "100755" ]; then
    pass "scripts/ops.sh git 索引模式为可执行（或尚未纳管）"
else
    bad "scripts/ops.sh git 索引模式为 $ops_mode（应为 100755）"
fi

printf '\n== 禁用面（仅本阶段文件）==\n'
SCAN_FILES=(
    pyproject.toml Dockerfile compose.yaml .env.example
    deploy/Caddyfile scripts/entrypoint.sh
)
for f in "${SCAN_FILES[@]}"; do
    if grep -Eqi 'healthz|react|next\.js|node_modules' "$f"; then
        bad "$f 含禁用技术/端点关键词"
    else
        pass "$f 无 healthz/React/Node 相关关键词"
    fi
done

printf '\n'
if [ "$fail" -eq 0 ]; then
    printf 'PHASE0-STATIC-CHECKS: PASS\n'
    exit 0
fi
printf 'PHASE0-STATIC-CHECKS: FAIL (%d)\n' "$fail"
exit 1
