"""媒体结果安全存储包（Phase 5B + Phase 5C 管理面图片库）。

本包提供媒体结果的**元数据 + 文件**安全内核、唯一公开媒体读取路由，以及
管理面图片库的安全模型/批量软删除：

* ``models``：格式/魔数/大小/严格相对路径/时间/固定安全错误；
* ``repository``：只对 ``images`` 做固定 SQL，
  不开事务、不写审计；
* ``storage``：媒体根安全创建、``0600`` 临时文件 + ``os.replace`` 原子写、
  删除、``shutil.disk_usage`` 水位判定（不删任何文件）；
* ``service``：``store_result``/``delete_result``/``purge_expired``/
  ``build_public_url``/``open_active_image`` 与管理面只读列表/批量软删除，
  运行参数经 ``RuntimeSettingsService`` 只读解析并 fail-closed；
* ``admin``：管理面安全视图（掩码 ID、派生状态、固定分页与批量上限）；
* ``routes``：唯一公开端点 ``GET /media/images/{image_id}``（ID 即能力凭据，
  统一 404 + ``no-store``/``nosniff``）。

不包含：真实上游 adapter、账号凭据读取/解密、网络请求、定时后台任务、
假图片输出或批量恢复。``store_result`` 只由上游 gateway 调用。管理面图片库页面只展示掩码 ID/格式/字节/时间/状态；
管理面下载直接返回附件，不落额外令牌。
"""

from __future__ import annotations

from app.media.admin import AdminImageListItem, AdminImagePage, ImageState
from app.media.models import (
    MediaStorageError,
    StoredImage,
    detect_format,
    media_error,
)
from app.media.service import MediaService, purge_expired_images

__all__ = [
    "AdminImageListItem",
    "AdminImagePage",
    "ImageState",
    "MediaService",
    "MediaStorageError",
    "StoredImage",
    "detect_format",
    "media_error",
    "purge_expired_images",
]
