#!/bin/sh
# chatgpt2api-lite 容器入口：
#   1) 以 root 创建卷目录，并只对 $DATA_DIR 根与各一级目录做必要属主/权限初始化；
#   2) 密钥目录内文件严格落为 0400 且属主 = app 运行 UID（其他用户不可读）；
#   3) 立即 setpriv 降权到 APP_UID:APP_GID 后 exec 应用主进程。
# 硬性约束：不打印任何密钥值、不打印任何目录内容清单、不读取密钥文件内容；
#           不对媒体等大卷做递归 chown（仅初始化根目录/本层目录）。
set -eu

# 新建文件默认不含组/其他权限位
umask 077

APP_UID="${APP_UID:-10001}"
APP_GID="${APP_GID:-10001}"

DATA_DIR="${APP_DATA_DIR:-/data}"
DB_DIR="${DATA_DIR}/db"
MEDIA_DIR="${DATA_DIR}/media"
MEDIA_TMP_DIR="${MEDIA_DIR}/tmp"
CONFIG_DIR="${DATA_DIR}/config"
SECRETS_DIR="${DATA_DIR}/secrets"
BACKUP_DIR="${DATA_DIR}/backup"

DATA_SUBDIRS="$DB_DIR $MEDIA_DIR $MEDIA_TMP_DIR $CONFIG_DIR $BACKUP_DIR"

log() { printf '%s\n' "entrypoint: $*"; }

log "initializing volume directories"

for dir in $DATA_SUBDIRS "$SECRETS_DIR"; do
    mkdir -p "$dir"
done

# 数据目录根与一级目录：属主为 app 运行 UID，0750（组可进入、其他用户不可访问）。
# 只改本层目录本身，不递归进入 media 等大卷。
# shellcheck disable=SC2086
chown "${APP_UID}:${APP_GID}" "$DATA_DIR" $DATA_SUBDIRS
# shellcheck disable=SC2086
chmod 0750 "$DATA_DIR" $DATA_SUBDIRS

# 密钥目录：只有 app 可进入；已存在的密钥/初始化文件统一落到 0400 + app 属主
# （严格单一规则：0400 且属主为 app 运行 UID，不再接受 0440 组读）。
chown "${APP_UID}:${APP_GID}" "$SECRETS_DIR"
chmod 0700 "$SECRETS_DIR"
# 只改权限，不读取内容；管理员提供的文件内容绝不重写
find "$SECRETS_DIR" -mindepth 1 -maxdepth 1 -type f \
    -exec chown "${APP_UID}:${APP_GID}" {} + \
    -exec chmod 0400 {} +

log "dropping privileges to ${APP_UID}:${APP_GID}"

exec setpriv --reuid "${APP_UID}" --regid "${APP_GID}" --init-groups -- "$@"
