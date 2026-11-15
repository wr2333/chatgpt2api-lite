"""ChatGPT Web 上游图片链路（真实 adapter、账号凭据、令牌刷新与生成编排）。

边界：

* 网络访问只发生在本包（``curl_cffi`` 优先，缺失时降级到标准库 ``urllib``）；
* 凭据只在本包内按账号临时解密，用于构造上游请求，绝不写入日志/响应/模板；
* 上游错误一律折叠为固定 code（见 :mod:`app.upstream.errors`），不把上游原文
  透传给客户端；
* 生成结果的落盘/稳定媒体 URL 仍由 :mod:`app.media` 承担，本包只返回 bytes。
"""

from __future__ import annotations

__all__ = ["__version__"]

__version__ = "1.0.0"
