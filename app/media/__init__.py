"""媒体结果安全存储包（Phase 5B）。

本包只提供媒体结果的**元数据 + 文件**安全内核与唯一公开签名读取路由：

* ``models``：格式/魔数/大小/严格相对路径/时间/固定安全错误（纯函数）；
* ``repository``：只对 ``images`` 表做固定 SQL，不开事务、不写审计；
* ``storage``：媒体根安全创建、``0600`` 临时文件 + ``fsync`` + ``os.replace``
  原子写、删除、``shutil.disk_usage`` 水位判定（不删任何文件）；
* ``service``：``store_result``/``delete_result``/``purge_expired``/
  ``build_signed_url``/``open_active_image``，运行参数经
  ``RuntimeSettingsService`` 只读解析并 fail-closed；
* ``routes``：唯一公开端点 ``GET /media/images/{image_id}``（先验签后查库，
  统一 404 + ``no-store``/``nosniff``）。

不包含：图片库管理、下载令牌、批量删除（Phase 5C，已批准未实施）、真实
上游 adapter、账号凭据读取、网络请求、定时后台任务或假图片输出。
``store_result`` 仅由未来 adapter 调用，当前任何路由都不调用它。
"""

from __future__ import annotations

from app.media.models import (
    MediaStorageError,
    StoredImage,
    detect_format,
    media_error,
)
from app.media.service import MediaService, purge_expired_images

__all__ = [
    "MediaService",
    "MediaStorageError",
    "StoredImage",
    "detect_format",
    "media_error",
    "purge_expired_images",
]
