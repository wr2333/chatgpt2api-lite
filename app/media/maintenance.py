"""媒体定期清理线程：只清理到期图片。

* 间隔来自 ``MEDIA_CLEANUP_INTERVAL_MINUTES``（0 = 关闭；生产默认 30 分钟）；
* 只删除**已到期**记录；永久图片永不自动删除；
* 线程内自开 SQLite 连接，``stop`` 后最多等待当前轮结束；不记录文件名/路径。
"""

from __future__ import annotations

import logging
import threading

from app.config import Paths, Settings
from app.db import connect
from app.media.service import MediaService

__all__ = ["MediaCleanupScheduler"]

logger = logging.getLogger(__name__)


class MediaCleanupScheduler:
    def __init__(self, paths: Paths, settings: Settings) -> None:
        self._paths = paths
        self._settings = settings
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._settings.media_cleanup_interval_minutes <= 0:
            return
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="media-cleanup", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=2.0)
            if not thread.is_alive():
                self._thread = None

    def _run(self) -> None:
        interval = max(1, int(self._settings.media_cleanup_interval_minutes)) * 60
        while not self._stop.is_set():
            # 首轮延迟一个周期：启动清理已由 bootstrap 完成，避免与启动期写盘竞争。
            if self._stop.wait(interval):
                return
            try:
                self._cycle()
            except Exception as exc:
                logger.warning("media cleanup failed exception=%s", type(exc).__name__)

    def _cycle(self) -> None:
        conn = connect(self._paths.db_path)
        try:
            service = MediaService(
                conn,
                media_dir=self._paths.media_dir,
                result_max_bytes=self._settings.result_max_bytes,
                base_url=self._settings.base_url,
            )
            service.purge_expired()
        finally:
            conn.close()
