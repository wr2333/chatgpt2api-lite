"""极简 HTTP 会话封装：``curl_cffi``（浏览器 TLS 指纹）优先，``urllib`` 兜底。

* 只暴露本包需要的动词：``get``/``post``/``put``/``patch``；
* 统一返回 :class:`Response`，提供 ``status_code``/``headers``/``text``/``content``/
  ``json()``/``iter_lines()``/``close()``；
* 非 2xx **不抛异常**：由调用方（:mod:`app.upstream.client`）按上游状态码决定
  是否重试/刷新 token，并折叠成固定错误；
* 代理只来自显式配置；不读取环境变量里的隐性代理设置（``curl_cffi`` 默认行为
  除外），也不记录请求 URL 或响应体。
"""

from __future__ import annotations

import json as _json
import urllib.error
import urllib.request
from typing import Any, Iterator, Mapping

__all__ = ["HttpSession", "Response"]

try:  # pragma: no cover - 依赖缺失时走 urllib 兜底
    from curl_cffi import requests as _curl_requests
except Exception:  # pragma: no cover
    _curl_requests = None  # type: ignore[assignment]

_DEFAULT_TIMEOUT = 60.0
_MAX_BODY_BYTES = 64 * 1024 * 1024


class Response:
    """统一响应视图（保留原始响应对象以支持流式读取与关闭）。"""

    def __init__(self, raw: Any) -> None:
        self._raw = raw

    @property
    def status_code(self) -> int:
        return int(getattr(self._raw, "status_code", 0) or 0)

    @property
    def url(self) -> str:
        value = getattr(self._raw, "url", "")
        return str(value or "")

    @property
    def headers(self) -> Mapping[str, str]:
        raw_headers = getattr(self._raw, "headers", None)
        if raw_headers is None:
            return {}
        return raw_headers

    @property
    def text(self) -> str:
        value = getattr(self._raw, "text", None)
        if value is not None:
            return str(value)
        content = getattr(self._raw, "content", b"") or b""
        try:
            return bytes(content).decode("utf-8", errors="replace")
        except Exception:
            return ""

    @property
    def content(self) -> bytes:
        value = getattr(self._raw, "content", None)
        if value is not None:
            return bytes(value)
        return b""

    def json(self) -> Any:
        return _json.loads(self.text or "null")

    def iter_lines(self) -> Iterator[bytes]:
        iterator = getattr(self._raw, "iter_lines", None)
        if iterator is not None:
            for line in iterator():
                yield line.encode("utf-8", errors="replace") if isinstance(line, str) else bytes(line)
            return
        stream = getattr(self._raw, "stream", None)
        if stream is not None:
            for line in stream:
                yield line.encode("utf-8", errors="replace") if isinstance(line, str) else bytes(line)
            return
        for line in self.text.splitlines():
            yield line.encode("utf-8", errors="replace")

    def read_all(self) -> bytes:
        stream = getattr(self._raw, "stream", None)
        if stream is not None and not self.content:
            chunks: list[bytes] = []
            total = 0
            for chunk in stream:
                piece = chunk.encode("utf-8") if isinstance(chunk, str) else bytes(chunk)
                total += len(piece)
                if total > _MAX_BODY_BYTES:
                    break
                chunks.append(piece)
            return b"".join(chunks)
        return self.content

    def close(self) -> None:
        closer = getattr(self._raw, "close", None)
        if callable(closer):
            try:
                closer()
            except Exception:
                pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """禁止 urllib 自动跟随重定向（由调用方逐跳校验）。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        return None


class _UrllibResponse:
    """urllib 兜底响应，形状与 ``curl_cffi`` 响应保持最小一致。"""

    def __init__(self, raw: Any) -> None:
        self._raw = raw
        self._content: bytes | None = None

    @property
    def status_code(self) -> int:
        return int(getattr(self._raw, "status", 0) or 0)

    @property
    def headers(self) -> Mapping[str, str]:
        return dict(getattr(self._raw, "headers", {}) or {})

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", errors="replace")

    @property
    def content(self) -> bytes:
        if self._content is None:
            try:
                self._content = self._raw.read(_MAX_BODY_BYTES)
            except Exception:
                self._content = b""
        return self._content

    def json(self) -> Any:
        return _json.loads(self.text or "null")

    def iter_lines(self) -> Iterator[bytes]:
        while True:
            try:
                line = self._raw.readline()
            except Exception:
                return
            if not line:
                return
            yield line

    def close(self) -> None:
        try:
            self._raw.close()
        except Exception:
            pass


class HttpSession:
    """同步 HTTP 会话；构造失败（无可用传输层）抛 ``RuntimeError``。"""

    def __init__(
        self,
        *,
        headers: Mapping[str, str] | None = None,
        proxy: str | None = None,
        impersonate: str = "chrome110",
        verify: bool = True,
    ) -> None:
        self._proxy = proxy or None
        self._impersonate = impersonate or "chrome110"
        self._headers: dict[str, str] = dict(headers or {})
        self._session: Any = None
        if _curl_requests is not None:
            kwargs: dict[str, Any] = {
                "impersonate": self._impersonate,
                "verify": verify,
            }
            if self._proxy:
                kwargs["proxies"] = {"http": self._proxy, "https": self._proxy}
            try:
                self._session = _curl_requests.Session(**kwargs)
                self._session.headers.update(self._headers)
            except Exception:
                self._session = None
        handlers: list[Any] = []
        if self._proxy:
            handlers.append(
                urllib.request.ProxyHandler({"http": self._proxy, "https": self._proxy})
            )
        self._opener = urllib.request.build_opener(*handlers)

    # ---------------------------------------------------------------- 内部
    def headers(self) -> dict[str, str]:
        return dict(self._headers)

    def update_headers(self, values: Mapping[str, str]) -> None:
        self._headers.update({str(k): str(v) for k, v in values.items()})
        if self._session is not None:
            try:
                self._session.headers.update(dict(values))
            except Exception:
                pass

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
        if self._session is not None:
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
            raw = self._session.request(method, url, **kwargs)
            return Response(raw)

        payload: bytes | None
        if json is not None:
            payload = _json.dumps(json, ensure_ascii=False).encode()
            merged.setdefault("Content-Type", "application/json")
        elif data is None:
            payload = None
        elif isinstance(data, str):
            payload = data.encode()
        else:
            payload = bytes(data)
        request = urllib.request.Request(
            url, data=payload, headers=merged, method=method.upper()
        )
        opener = self._opener
        if not allow_redirects:
            opener = urllib.request.build_opener(
                *(
                    [urllib.request.ProxyHandler({"http": self._proxy, "https": self._proxy})]
                    if self._proxy
                    else []
                ),
                urllib.request.HTTPRedirectHandler() if allow_redirects else _NoRedirect(),
            )
        try:
            raw = opener.open(request, timeout=timeout)
        except urllib.error.HTTPError as exc:  # 非 2xx 也按响应返回
            raw = exc  # type: ignore[assignment]
        except urllib.error.URLError as exc:
            raise RuntimeError("upstream_transport_failed") from exc
        return Response(_UrllibResponse(raw))

    # ---------------------------------------------------------------- 动词
    def get(self, url: str, **kwargs: Any) -> Response:
        return self._request("GET", url, **kwargs)

    def post(self, url: str, **kwargs: Any) -> Response:
        return self._request("POST", url, **kwargs)

    def put(self, url: str, **kwargs: Any) -> Response:
        return self._request("PUT", url, **kwargs)

    def patch(self, url: str, **kwargs: Any) -> Response:
        return self._request("PATCH", url, **kwargs)

    def set_cookie(self, name: str, value: str, *, domain: str = "") -> None:
        if self._session is None:
            return
        try:
            self._session.cookies.set(name, value, domain=domain or None)
        except Exception:
            pass

    def close(self) -> None:
        if self._session is not None:
            try:
                self._session.close()
            except Exception:
                pass
            self._session = None
