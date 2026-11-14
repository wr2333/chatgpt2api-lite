"""SQLite + 媒体备份/恢复维护工具（``python -m app.backup``）。

Master 已批准的离线运维切片，只提供三个维护子命令：

* ``create``：生成快照——SQLite 一致性副本（标准库 backup API）+ 媒体文件
  （排除 ``media/tmp``）+ 严格 manifest（格式版本、当前 schema 版本、创建
  时间、数据库/媒体相对路径、大小、SHA-256）；
* ``verify <snapshot>``：只读校验 manifest、路径、类型、大小、SHA-256 与
  schema；
* ``restore <snapshot> --confirm``：维护态（停机）离线恢复；先暂存并复核，
  覆盖前创建 ``rollback-*`` 回滚快照，失败尽力回滚。

明确不在本包范围：跨版本迁移/降级、云端或远程备份、定时任务、自动保留
策略、secrets/初始密码/环境变量/凭据样本目录备份、任何 HTTP 管理路由、
Docker/网络操作、对具名卷的破坏性删除。快照与恢复路径一律限制在
configured ``Paths.backup_dir`` 下（单段严格名称 + lstat 拒绝符号链接）。

模块划分：``models``（清单/名称/路径纯校验）、``layout``（受控文件系统边界）、
``service``（create/verify/restore 编排）、``cli``/``__main__``（固定文案与
退出码）。错误只含固定 code，不含凭据、数据库内容或媒体原文。
"""

from __future__ import annotations

from app.backup.models import BackupError, Manifest, parse_manifest
from app.backup.service import (
    RestoreResult,
    SnapshotInfo,
    create_snapshot,
    restore_snapshot,
    verify_snapshot,
)

__all__ = [
    "BackupError",
    "Manifest",
    "RestoreResult",
    "SnapshotInfo",
    "create_snapshot",
    "parse_manifest",
    "restore_snapshot",
    "verify_snapshot",
]
