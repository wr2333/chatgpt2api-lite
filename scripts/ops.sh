#!/bin/sh
# chatgpt2api-lite 运维薄包装：固定子命令 + 固定容器内调用方式。
#
# 硬边界：
#   * 只接受 readiness / backup-create / backup-verify <snapshot> /
#     backup-restore <snapshot> --confirm；其他形态一律用法错误（退出 2）；
#   * 参数先做固定形态校验再逐字引用，不做动态字符串求值，也不把用户输入拼进命令行；
#   * 不删除卷、不做破坏性清理；不自动启动或停止 app（恢复失败时不得自动暴露服务）；
#   * 退出码直接透传 app 命令（0 成功 / 1 失败 / 2 用法或缺少确认）。
#
# 用法：
#   sh scripts/ops.sh readiness
#   sh scripts/ops.sh backup-create
#   sh scripts/ops.sh backup-verify <snapshot>
#   sh scripts/ops.sh backup-restore <snapshot> --confirm
#
# OPS_DRY_RUN=1 只打印将要执行的固定命令，不调用 Docker（仅用于本地校验包装逻辑）。
set -eu

USAGE='usage: sh scripts/ops.sh {readiness | backup-create | backup-verify <snapshot> | backup-restore <snapshot> --confirm}'

usage() {
    printf '%s\n' "$USAGE" >&2
    exit 2
}

require_snapshot() {
    # 单段名：snapshot-/rollback- + YYYYMMDDTHHMMSSZ + 8 位小写 hex。
    case "$1" in
        snapshot-[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]T[0-9][0-9][0-9][0-9][0-9][0-9]Z-[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]) ;;
        rollback-[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]T[0-9][0-9][0-9][0-9][0-9][0-9]Z-[0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f]) ;;
        *)
            printf '%s\n' 'error: invalid_snapshot_name' >&2
            return 1
            ;;
    esac
    return 0
}

run_app() {
    if [ "${OPS_DRY_RUN:-0}" = "1" ]; then
        printf 'would run: docker compose run --rm --no-deps app'
        for arg in "$@"; do
            printf ' %s' "$arg"
        done
        printf '\n'
        return 0
    fi
    docker compose run --rm --no-deps app "$@"
}

if [ "$#" -lt 1 ]; then
    usage
fi
command_name=$1
shift

case "$command_name" in
    readiness)
        [ "$#" -eq 0 ] || usage
        run_app python -m app.readiness
        ;;
    backup-create)
        [ "$#" -eq 0 ] || usage
        printf '%s\n' 'maintenance: 建议在停机静止点创建快照；本脚本不自动停止或启动 app。' >&2
        run_app python -m app.backup create
        ;;
    backup-verify)
        [ "$#" -eq 1 ] || usage
        require_snapshot "$1" || exit 2
        run_app python -m app.backup verify "$1"
        ;;
    backup-restore)
        [ "$#" -eq 2 ] || usage
        require_snapshot "$1" || exit 2
        if [ "$2" != "--confirm" ]; then
            printf '%s\n' 'error: confirmation_required' >&2
            usage
        fi
        printf '%s\n' 'maintenance: 先停止 app（docker compose stop app）再恢复；本脚本不自动启动 app。' >&2
        run_app python -m app.backup restore "$1" --confirm
        ;;
    *)
        usage
        ;;
esac
