"""HTTP 会话封装（``curl_cffi`` 浏览器 TLS 指纹）。

* 只暴露本包需要的动词：``get``/``post``/``put``/``patch``；
* 统一返回 :class:`Response`，提供 ``status_code``/``headers``/``text``/``content``/
  ``json()``/``iter_lines()``/``close()``；
* 非 2xx **不抛异常**：由调用方（:mod:`app.upstream.client`）按上游状态码决定
  是否重试/刷新 token，并折叠成固定错误；
* 代理只来自显式配置；不记录请求 URL 或响应体。
"""

from __future__ import annotations

import json as _json
from typing import Any, Iterator, Mapping

from curl_cffi import requests as _curl_requests

__all__ = ["HttpSession", "Response", "ResponseTooLargeError"]

_DEFAULT_TIMEOUT = 60.0
_MAX_BODY_BYTES = 64 * 1024 * 1024


class ResponseTooLargeError(ValueError):
    """Response body exceeded the configured safe read limit."""


class Response:
    """统一响应视图（保留原始响应对象以支持流式读取与关闭）。"""

    def __init__(self, raw: Any) -> None:
        self._raw = raw

    @property
    def status_code(self) -> int:
        return int(getattr(self._raw, "status_code", 0) or 0)

    @property
    def url(self) -> str:
        return str(getattr(self._raw, "url", "") or "")

    @property
    def headers(self) -> Mapping[str, str]:
        return getattr(self._raw, "headers", None) or {}

    @property
    def text(self) -> str:
        value = getattr(self._raw, "text", None)
        if value is not None:
            return str(value)
        return self.content.decode("utf-8", errors="replace")

    @property
    def content(self) -> bytes:
        value = getattr(self._raw, "content", None)
        return bytes(value or b"")

    def json(self) -> Any:
        return _json.loads(self.text or "null")

    def iter_lines(self) -> Iterator[bytes]:
        for line in self._raw.iter_lines():
            yield (
                line.encode("utf-8", errors="replace")
                if isinstance(line, str)
                else bytes(line)
            )

    def read_all(self, *, max_bytes: int | None = None) -> bytes:
        limit = _MAX_BODY_BYTES if max_bytes is None else int(max_bytes)
        if limit < 0:
            raise ValueError("max_bytes must be non-negative")
        content_length = None
        try:
            headers = self.headers
            raw_length = next(
                (value for key, value in headers.items() if str(key).lower() == "content-length"),
                None,
            )
            if raw_length is not None:
                content_length = int(raw_length)
        except (TypeError, ValueError):
            content_length = None
        if content_length is not None and content_length > limit:
            self.close()
            raise ResponseTooLargeError("response body exceeds max_bytes")

        def checked(chunks: Iterator[Any]) -> bytes:
            pieces: list[bytes] = []
            total = 0
            for chunk in chunks:
                piece = chunk.encode("utf-8") if isinstance(chunk, str) else bytes(chunk)
                total += len(piece)
                if total > limit:
                    self.close()
                    raise ResponseTooLargeError("response body exceeds max_bytes")
                pieces.append(piece)
            return b"".join(pieces)

        iter_content = getattr(self._raw, "iter_content", None)
        stream = getattr(self._raw, "stream", None)
        if callable(iter_content):
            try:
                return checked(iter_content())
            except AssertionError:
                payload = self.content
                if len(payload) > limit:
                    self.close()
                    raise ResponseTooLargeError("response body exceeds max_bytes")
                return payload
            except TypeError:
                try:
                    return checked(iter_content(chunk_size=64 * 1024))
                except AssertionError:
                    payload = self.content
                    if len(payload) > limit:
                        self.close()
                        raise ResponseTooLargeError("response body exceeds max_bytes")
                    return payload
        if stream is not None:
            return checked(iter(stream) if not callable(stream) else stream())
        payload = self.content
        if len(payload) > limit:
            self.close()
            raise ResponseTooLargeError("response body exceeds max_bytes")
        return payload

    def __enter__(self) -> "Response":
        return self

    def __exit__(self, *exc: object) -> bool:
        self.close()
        return False

    def close(self) -> None:
        try:
            self._raw.close()
        except Exception:
            pass


class HttpSession:
    """同步 HTTP 会话（curl_cffi 为硬依赖）。"""

    def __init__(
        self,
        *,
        headers: Mapping[str, str] | None = None,
        proxy: str | None = None,
        impersonate: str = "chrome110",
        verify: bool = True,
    ) -> None:
        self._proxy = proxy or None
        self._headers: dict[str, str] = dict(headers or {})
        kwargs: dict[str, Any] = {
            "impersonate": impersonate or "chrome110",
            "verify": verify,
        }
        if self._proxy:
            kwargs["proxies"] = {"http": self._proxy, "https": self._proxy}
        self._session = _curl_requests.Session(**kwargs)
        self._session.headers.update(self._headers)

    def headers(self) -> dict[str, str]:
        return dict(self._headers)

    def update_headers(self, values: Mapping[str, str]) -> None:
        self._headers.update({str(k): str(v) for k, v in values.items()})
        self._session.headers.update(dict(values))

    def _request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        json: Any = None,
        data: bytes | str | None = None,
        timeout: float = _DEFAULT_TIMEOUT,
        stream: bool = False,
        allow_redirects: bool = True,
    ) -> Response:
        merged = dict(self._headers)
        merged.update({str(k): str(v) for k, v in (headers or {}).items()})
        kwargs: dict[str, Any] = {
            "headers": merged,
            "timeout": timeout,
            "stream": stream,
            "allow_redirects": allow_redirects,
        }
        if json is not None:
            kwargs["json"] = json
        if data is not None:
            kwargs["data"] = data
        return Response(self._session.request(method, url, **kwargs))

    def get(self, url: str, **kwargs: Any) -> Response:
        return self._request("GET", url, **kwargs)

    def post(self, url: str, **kwargs: Any) -> Response:
        return self._request("POST", url, **kwargs)

    def put(self, url: str, **kwargs: Any) -> Response:
        return self._request("PUT", url, **kwargs)

    def patch(self, url: str, **kwargs: Any) -> Response:
        return self._request("PATCH", url, **kwargs)

    def set_cookie(self, name: str, value: str, *, domain: str = "") -> None:
        self._session.cookies.set(name, value, domain=domain or None)

    def cookie(self, name: str) -> str:
        """读取会话 cookie 当前值（只读；调用方负责不记录返回值）。"""
        try:
            return str(self._session.cookies.get(name) or "")
        except Exception:
            return ""

    def close(self) -> None:
        self._session.close()
