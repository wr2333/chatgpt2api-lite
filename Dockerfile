# syntax=docker/dockerfile:1
# chatgpt2api-lite app 镜像：Python 3.12 + FastAPI/Uvicorn，单进程单 worker，不含任何 JS 运行时与浏览器。
# 构建上下文由 .dockerignore 收窄：accountFile/ 不在上下文内，本文件也绝不 COPY 它。
FROM python:3.12-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app \
    APP_DATA_DIR=/data

ARG APP_UID=10001
ARG APP_GID=10001

# setpriv（util-linux）是入口脚本降权所需的最小依赖；不安装 JS 运行时、浏览器或编译器工具链。
RUN apt-get update \
    && apt-get install -y --no-install-recommends util-linux \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid "${APP_GID}" app \
    && useradd --uid "${APP_UID}" --gid "${APP_GID}" \
        --no-create-home --home-dir /app --shell /usr/sbin/nologin app

WORKDIR /app

# 依赖只从 pyproject.toml 读取，避免版本在 Dockerfile 中重复定义。
COPY pyproject.toml ./
RUN python - <<'PY'
import subprocess
import sys
import tomllib

with open("pyproject.toml", "rb") as fh:
    deps = tomllib.load(fh)["project"]["dependencies"]
subprocess.check_call([sys.executable, "-m", "pip", "install", *deps])
PY

COPY app ./app
COPY scripts/entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod 0755 /usr/local/bin/entrypoint.sh

# 仅容器内暴露：compose 中 app 只 expose，不映射宿主端口。
EXPOSE 8080

# 容器以 root 启动只为初始化卷目录与权限，入口脚本随即 setpriv 降权到 APP_UID:APP_GID。
# 单 worker + proxy-headers，但不信任任意来源的 X-Forwarded-*：
# Phase 0 不配置可信代理白名单；Phase 4 将按 Caddy 固定网络收紧可信代理后再显式配置。
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--workers", "1", "--proxy-headers"]
