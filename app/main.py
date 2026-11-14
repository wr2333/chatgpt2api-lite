"""FastAPI 应用对象（Phase 4C 管理面 + 4D 图片 API shell + 5B 签名媒体读取）。

* lifespan 只做 Phase 0 bootstrap（目录、密钥、SQLite、迁移、过期媒体清理）；
* **只注册** ``app.admin.routes``、``app.api.routes`` 与 ``app.media.routes`` 的
  显式白名单路由，以及 ``/static`` 静态资源；不注册任何非白名单业务路由、
  探测端点、账号/导入/OAuth 回调或流式端点；
* 交互式文档全部关闭：``docs_url`` / ``redoc_url`` / ``openapi_url`` 均为 ``None``；
* 启动失败只记录脱敏后的错误类型与消息，绝不记录配置值或密钥内容。
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.admin.routes import STATIC_DIR
from app.admin.routes import router as admin_router
from app.api.routes import router as api_router
from app.bootstrap import BootstrapResult, bootstrap
from app.config import Settings, load_settings
from app.logging import configure_logging, redact_text
from app.media.routes import router as media_router

__all__ = ["app", "create_app"]

logger = logging.getLogger("app.main")


def create_app(settings: Settings | None = None) -> FastAPI:
    """构造应用。``settings`` 为 None 时在 lifespan 内才读取环境变量。"""

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        configure_logging()
        resolved = settings if settings is not None else load_settings()
        application.state.settings = resolved
        try:
            result = bootstrap(resolved.paths)
        except Exception as exc:
            # 只输出错误类型与脱敏消息；不输出环境变量、不输出任何密钥
            logger.error("启动引导失败：%s: %s", type(exc).__name__, redact_text(str(exc)))
            raise
        application.state.bootstrap = result
        logger.info(
            "Phase 0 引导完成：迁移版本=%d，本次应用迁移=%d，密钥新建=%d",
            result.current_version,
            len(result.applied_migrations),
            len(result.created_keys),
        )
        try:
            yield
        finally:
            logger.info("应用已停止")

    application = FastAPI(
        title="chatgpt2api-lite",
        version="0.1.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    application.state.settings = settings
    application.state.bootstrap = None
    application.include_router(admin_router)
    application.include_router(api_router)
    application.include_router(media_router)
    application.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
    return application


app = create_app()
