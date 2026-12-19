"""ChatGPT Web 后端客户端（图片链路）。

覆盖真实上游流程：

1. ``GET /`` 预热并提取 sentinel 脚本来源；
2. ``POST /backend-api/sentinel/chat-requirements/{prepare,finalize}`` 取 sentinel 令牌
   （含 PoW 与可选 turnstile 本地求解）；
3. ``POST /backend-api/f/conversation/prepare`` 取 ``conduit_token``；
4. ``POST /backend-api/files`` + PUT 上传原始图（img2img、mask）；
5. ``POST /backend-api/f/conversation`` 发起 SSE 生成，扫描会话 ID / 图片引用；
6. 轮询 ``GET /backend-api/conversation/{id}`` 直到图片 file id 出现；
7. 解析 ``/backend-api/files/{id}/download`` 或 conversation 附件下载地址并取回字节；
8. 可选 ``PATCH /backend-api/conversation/{id}`` 隐藏会话。

安全边界：

* 只在内存中持有 access token；请求 URL、响应体、上游错误文本都不写入日志；
* 所有非 2xx 折叠成 :mod:`app.upstream.errors` 的固定分类；
* 不实现浏览器自动化、验证码识别服务或代理池；代理只来自显式配置。
"""

from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit
from typing import Any, Final, Iterator

from app.upstream import pow as pow_module
from app.upstream.errors import (
    UpstreamContentPolicy,
    UpstreamError,
    UpstreamInvalidAccount,
    UpstreamNoImage,
    UpstreamNoQuota,
    UpstreamTimeout,
)
from app.upstream.http import HttpSession, Response
from app.upstream.imageinfo import image_info
from app.upstream.turnstile import solve_turnstile_token

__all__ = [
    "BASE_URL",
    "ChatRequirements",
    "ChatGPTClient",
    "ConversationScan",
    "build_image_prompt",
    "is_content_policy_message",
    "is_model_text_reply",
    "upstream_model_for",
]

BASE_URL: Final = "https://chatgpt.com"
DEFAULT_CLIENT_VERSION: Final = "prod-a194cd50d4416d3c0b47c740f206b12ce60f5887"
DEFAULT_CLIENT_BUILD_NUMBER: Final = "6708908"

_POW_SCRIPT: Final = "https://chatgpt.com/backend-api/sentinel/sdk.js"
_IMAGE_POLL_INITIAL_WAIT: Final = 8.0
_IMAGE_POLL_INTERVAL: Final = 5.0
_IMAGE_SETTLE: Final = 2.0

_CONVERSATION_ID_RE: Final = re.compile(r'"conversation_id"\s*:\s*"([^"]+)"')
_FILE_SERVICE_RE: Final = re.compile(r"file-service://([A-Za-z0-9_-]+)")
_REAL_IMAGE_FILE_ID_RE: Final = re.compile(r"\bfile_00000000[a-f0-9]{24}\b")
_SEDIMENT_RE: Final = re.compile(r"sediment://([A-Za-z0-9_-]+)")
_ANNOTATION_RE: Final = re.compile(r"\ue200[^\ue201]*\ue201")
_CONTENT_POLICY_HINTS: Final = (
    "内容政策",
    "防护限制",
    "moderation",
    "policy",
    "blocked",
    "不能生成",
    "无法生成",
    "不能帮助",
    "无法帮助",
    "裸体",
    "裸露",
    "色情",
    "性内容",
    "未成年",
)


def _is_chatgpt_origin(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme.lower() == "https" and (parts.hostname or "").lower() in {
        "chatgpt.com",
        "chat.openai.com",
    }


def build_image_prompt(
    prompt: str,
    size: str | None,
    quality: str | None,
    *,
    background: str | None = None,
) -> str:
    """把尺寸/质量与透明背景意图附加到 prompt 末尾。"""
    hints: list[str] = []
    if size:
        hints.append(f"输出图片尺寸为 {size}。")
    if quality and quality.lower() not in {"auto", "default"}:
        hints.append(f"输出图片质量为 {quality}。")
    if background == "transparent":
        hints.append("输出图片背景应为透明。")
    text = str(prompt or "").strip()
    return f"{text}\n\n{''.join(hints)}" if hints else text


def upstream_model_for(model: str) -> str:
    """解析目录 ID 对应的实际上游模型（去掉套餐前缀）。"""
    value = str(model or "").strip().lower()
    for prefix in ("plus-", "team-", "pro-"):
        if value.startswith(prefix):
            value = value[len(prefix) :]
            break
    return value


@dataclass
class ChatRequirements:
    token: str
    proof_token: str = ""
    turnstile_token: str = ""
    so_token: str = ""


@dataclass
class ConversationScan:
    conversation_id: str = ""
    file_ids: list[str] = field(default_factory=list)
    sediment_ids: list[str] = field(default_factory=list)
    blocked: bool = False
    tool_invoked: bool | None = None
    turn_use_case: str = ""
    message: str = ""


class _ScanState:
    def __init__(self) -> None:
        self.scan = ConversationScan()

    def add(self, source: list[str], values: list[str]) -> None:
        for value in values:
            if value and value not in source:
                source.append(value)


def _assistant_text(message: Any) -> str:
    if not isinstance(message, dict):
        return ""
    author = message.get("author") or {}
    if str(author.get("role") or "").strip().lower() != "assistant":
        return ""
    metadata = message.get("metadata") or {}
    if isinstance(metadata, dict) and metadata.get("is_visually_hidden_from_conversation") is True:
        return ""
    recipient = str(message.get("recipient") or "").strip().lower()
    if recipient and recipient != "all":
        return ""
    channel = str(message.get("channel") or "").strip().lower()
    if channel and channel != "final":
        return ""
    content = message.get("content") or {}
    if not isinstance(content, dict):
        return ""
    parts = content.get("parts")
    if isinstance(parts, list) and parts:
        text = "".join(part for part in parts if isinstance(part, str))
        if text:
            return text
    text_field = content.get("text")
    if isinstance(text_field, str):
        return text_field
    return ""


def _extract_ids(payload: str) -> tuple[str, list[str], list[str]]:
    match = _CONVERSATION_ID_RE.search(payload)
    conversation_id = match.group(1) if match else ""
    file_ids: list[str] = []
    for value in _FILE_SERVICE_RE.findall(payload):
        if value and value not in file_ids:
            file_ids.append(value)
    for value in _REAL_IMAGE_FILE_ID_RE.findall(payload):
        if value and value not in file_ids:
            file_ids.append(value)
    sediment_ids: list[str] = []
    for value in _SEDIMENT_RE.findall(payload):
        if value and value not in sediment_ids:
            sediment_ids.append(value)
    return conversation_id, file_ids, sediment_ids


def _is_user_message_event(event: dict[str, Any]) -> bool:
    for candidate in (event, event.get("v")):
        if not isinstance(candidate, dict):
            continue
        message = candidate.get("message")
        if isinstance(message, dict):
            author = message.get("author") or {}
            if str(author.get("role") or "").strip().lower() == "user":
                return True
    return False


def _is_image_tool_event(event: dict[str, Any]) -> bool:
    value = event.get("v")
    message = event.get("message") or (value.get("message") if isinstance(value, dict) else None)
    if not isinstance(message, dict):
        return False
    author = message.get("author") or {}
    metadata = message.get("metadata") or {}
    content = message.get("content") or {}
    if str(author.get("role") or "") != "tool":
        return False
    if isinstance(metadata, dict) and metadata.get("async_task_type") == "image_gen":
        return True
    if content.get("content_type") != "multimodal_text":
        return False
    return any(
        isinstance(part, dict)
        and (
            part.get("content_type") == "image_asset_pointer"
            or str(part.get("asset_pointer") or "").startswith(
                ("file-service://", "sediment://")
            )
        )
        for part in content.get("parts") or []
    )


def scan_payload(payload: str, state: _ScanState) -> None:
    """增量扫描一条 SSE ``data:`` 载荷，更新会话扫描状态。"""
    if not payload:
        return
    conversation_id, file_ids, sediment_ids = _extract_ids(payload)
    if conversation_id and not state.scan.conversation_id:
        state.scan.conversation_id = conversation_id
    try:
        event = json.loads(payload)
    except (ValueError, RecursionError):
        state.add(state.scan.file_ids, file_ids)
        state.add(state.scan.sediment_ids, sediment_ids)
        return
    if not isinstance(event, dict):
        return
    is_user_message = _is_user_message_event(event)
    value = event.get("v")
    if isinstance(value, dict):
        stated = str(value.get("conversation_id") or "")
        if stated and not state.scan.conversation_id:
            state.scan.conversation_id = stated
    stated = str(event.get("conversation_id") or "")
    if stated and not state.scan.conversation_id:
        state.scan.conversation_id = stated
    is_patch = event.get("o") == "patch"
    image_context = (
        _is_image_tool_event(event)
        or (state.scan.tool_invoked is True and not is_user_message)
        or (
            is_patch
            and not is_user_message
            and ("asset_pointer" in payload or "file-service://" in payload)
        )
    )
    if image_context:
        state.add(state.scan.file_ids, file_ids)
        state.add(state.scan.sediment_ids, sediment_ids)
    if event.get("type") == "moderation":
        moderation = event.get("moderation_response")
        if isinstance(moderation, dict) and moderation.get("blocked") is True:
            state.scan.blocked = True
    if event.get("type") == "server_ste_metadata":
        metadata = event.get("metadata")
        if isinstance(metadata, dict):
            if isinstance(metadata.get("tool_invoked"), bool):
                state.scan.tool_invoked = metadata["tool_invoked"]
            turn_use_case = str(metadata.get("turn_use_case") or "")
            if turn_use_case:
                state.scan.turn_use_case = turn_use_case
    text = _assistant_text(event.get("message") if isinstance(event.get("message"), dict) else None)
    if not text and isinstance(value, dict):
        text = _assistant_text(value.get("message"))
    if text:
        state.scan.message = _ANNOTATION_RE.sub("", text).strip()


def _message_policy_violation(text: str) -> bool:
    lowered = str(text or "").lower()
    return any(hint in lowered for hint in _CONTENT_POLICY_HINTS)


def is_content_policy_message(text: str) -> bool:
    """判断上游文本是否表达内容策略拒绝（只做保守关键词匹配）。"""
    return _message_policy_violation(text)


_TEXT_REPLY_RE: Final = re.compile(
    r'"referenced_image_ids"|"size"\s*:\s*"\d+x\d+"'
)


def is_model_text_reply(message: str) -> bool:
    """模型返回了工具参数文本而不是图片（需要延长轮询）。"""
    return bool(message and _TEXT_REPLY_RE.search(message))


class ChatGPTClient:
    """单账号、单次生成的同步客户端（用完即关）。"""

    def __init__(
        self,
        access_token: str,
        *,
        proxy: str | None = None,
        impersonate: str = "chrome110",
        client_version: str = DEFAULT_CLIENT_VERSION,
        client_build_number: str = DEFAULT_CLIENT_BUILD_NUMBER,
        user_agent: str | None = None,
        verify_tls: bool = True,
    ) -> None:
        if not isinstance(access_token, str) or not access_token:
            raise UpstreamInvalidAccount()
        self.access_token = access_token
        self.client_version = client_version or DEFAULT_CLIENT_VERSION
        self.client_build_number = client_build_number or DEFAULT_CLIENT_BUILD_NUMBER
        self.user_agent = user_agent or (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36 Edg/143.0.0.0"
        )
        self.device_id = pow_module.new_uuid()
        self.session_id = pow_module.new_uuid()
        self.pow_script_sources: list[str] = [_POW_SCRIPT]
        self.pow_data_build = ""
        self._last_requirements = ChatRequirements(token="")
        headers = {
            "User-Agent": self.user_agent,
            "Origin": BASE_URL,
            "Referer": BASE_URL + "/",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8,en-US;q=0.7",
            "Cache-Control": "no-cache",
            "Pragma": "no-cache",
            "Priority": "u=1, i",
            "Sec-Ch-Ua": '"Microsoft Edge";v="143", "Chromium";v="143", "Not A(Brand";v="24"',
            "Sec-Ch-Ua-Arch": '"x86"',
            "Sec-Ch-Ua-Bitness": '"64"',
            "Sec-Ch-Ua-Full-Version": '"143.0.3650.96"',
            "Sec-Ch-Ua-Full-Version-List": (
                '"Microsoft Edge";v="143.0.3650.96", '
                '"Chromium";v="143.0.7499.147", "Not A(Brand";v="24.0.0.0"'
            ),
            "Sec-Ch-Ua-Mobile": "?0",
            "Sec-Ch-Ua-Model": '""',
            "Sec-Ch-Ua-Platform": '"Windows"',
            "Sec-Ch-Ua-Platform-Version": '"19.0.0"',
        }
        self._session = HttpSession(
            headers=headers,
            proxy=proxy,
            impersonate=impersonate,
            verify=verify_tls,
        )
        self._closed = False

    # ---------------------------------------------------------------- 生命周期
    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._session.close()

    def __enter__(self) -> "ChatGPTClient":
        return self

    def __exit__(self, *exc: object) -> bool:
        self.close()
        return False

    def __repr__(self) -> str:  # 绝不打印 token
        return "ChatGPTClient(access_token=***)"

    # ---------------------------------------------------------------- 请求基础
    def _headers(self, path: str, extra: dict[str, str] | None = None) -> dict[str, str]:
        headers = {
            "X-OpenAI-Target-Path": path,
            "X-OpenAI-Target-Route": path,
            "OAI-Device-Id": self.device_id,
            "OAI-Session-Id": self.session_id,
            "OAI-Language": "zh-CN",
            "OAI-Client-Version": self.client_version,
            "OAI-Client-Build-Number": self.client_build_number,
            "Authorization": f"Bearer {self.access_token}",
        }
        if extra:
            headers.update(extra)
        return headers

    @staticmethod
    def _retry_after(response: Response) -> int | None:
        raw = None
        try:
            raw = response.headers.get("Retry-After")
        except Exception:
            return None
        if raw is None:
            return None
        text = str(raw).strip()
        return int(text) if text.isdigit() and 0 < int(text) <= 3600 else None

    def _fail(self, response: Response, path: str) -> None:
        status = response.status_code
        if status in (401, 403):
            raise UpstreamInvalidAccount(status_code=status)
        if status == 429:
            raise UpstreamNoQuota(status_code=status, retry_after=self._retry_after(response))
        if status == 402:
            raise UpstreamNoQuota(status_code=status)
        raise UpstreamError(status_code=status)

    def _ensure_ok(self, response: Response, path: str) -> Response:
        if 200 <= response.status_code < 300:
            return response
        try:
            self._fail(response, path)
        finally:
            response.close()
        raise UpstreamError()  # pragma: no cover - _fail 总是抛出

    # ---------------------------------------------------------------- 账号信息
    def get_user_info(self) -> dict[str, Any]:
        """读取 email/套餐/生图额度；任何一个子请求失败都折叠成上游错误。"""
        me = self._ensure_ok(
            self._session.get(
                BASE_URL + "/backend-api/me",
                headers=self._headers("/backend-api/me"),
                timeout=20,
            ),
            "/backend-api/me",
        )
        me_payload = self._json(me)
        init = self._ensure_ok(
            self._session.post(
                BASE_URL + "/backend-api/conversation/init",
                headers=self._headers(
                    "/backend-api/conversation/init",
                    {"Content-Type": "application/json"},
                ),
                json={
                    "gizmo_id": None,
                    "requested_default_model": None,
                    "conversation_id": None,
                    "timezone_offset_min": -480,
                },
                timeout=20,
            ),
            "/backend-api/conversation/init",
        )
        init_payload = self._json(init)
        accounts = self._ensure_ok(
            self._session.get(
                BASE_URL
                + "/backend-api/accounts/check/v4-2023-04-27?timezone_offset_min=-480",
                headers=self._headers(
                    "/backend-api/accounts/check/v4-2023-04-27"
                ),
                timeout=20,
            ),
            "/backend-api/accounts/check",
        )
        accounts_payload = self._json(accounts)
        default_account = (
            ((accounts_payload.get("accounts") or {}).get("default") or {}).get(
                "account"
            )
            or {}
        )
        limits = init_payload.get("limits_progress")
        limits = limits if isinstance(limits, list) else []
        quota = 0
        quota_known = False
        restore_at = ""
        for item in limits:
            if isinstance(item, dict) and item.get("feature_name") == "image_gen":
                quota_known = True
                try:
                    quota = int(item.get("remaining") or 0)
                except (TypeError, ValueError):
                    quota = 0
                restore_at = str(item.get("reset_after") or "")
                break
        return {
            "email": str(me_payload.get("email") or ""),
            "user_id": str(me_payload.get("id") or ""),
            "plan_type": str(default_account.get("plan_type") or "free"),
            "quota": max(0, quota),
            "quota_known": quota_known,
            "limits_progress": limits,
            "restore_at": restore_at,
            "default_model_slug": str(init_payload.get("default_model_slug") or ""),
        }

    @staticmethod
    def _json(response: Response) -> dict[str, Any]:
        try:
            value = response.json()
        except Exception:
            raise UpstreamError() from None
        finally:
            response.close()
        return value if isinstance(value, dict) else {}

    # ---------------------------------------------------------------- sentinel
    def bootstrap(self, *, timeout: float = 30.0) -> None:
        response = self._session.get(
            BASE_URL + "/",
            headers=self._headers(
                "/",
                {
                    "User-Agent": self.user_agent,
                    "Accept": (
                        "text/html,application/xhtml+xml,application/xml;q=0.9,"
                        "image/avif,image/webp,*/*;q=0.8"
                    ),
                    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                    "Sec-Ch-Ua": self._session.headers()["Sec-Ch-Ua"],
                    "Sec-Ch-Ua-Mobile": "?0",
                    "Sec-Ch-Ua-Platform": '"Windows"',
                    "Sec-Fetch-Dest": "document",
                    "Sec-Fetch-Mode": "navigate",
                    "Sec-Fetch-Site": "none",
                    "Sec-Fetch-User": "?1",
                    "Upgrade-Insecure-Requests": "1",
                },
            ),
            timeout=timeout,
        )
        try:
            self._ensure_ok(response, "bootstrap")
            sources, data_build = pow_module.parse_pow_resources(response.text)
            self.pow_script_sources = sources or [_POW_SCRIPT]
            self.pow_data_build = data_build
        finally:
            response.close()

    def chat_requirements(self, *, timeout: float = 30.0) -> ChatRequirements:
        prepare_token = pow_module.build_legacy_requirements_token(
            self.user_agent, self.pow_script_sources, self.pow_data_build
        )
        prepare_path = "/backend-api/sentinel/chat-requirements/prepare"
        prepare = self._ensure_ok(
            self._session.post(
                BASE_URL + prepare_path,
                headers=self._headers(prepare_path, {"Content-Type": "application/json"}),
                json={"p": prepare_token},
                timeout=timeout,
            ),
            prepare_path,
        )
        prepare_data = self._json(prepare)
        if (prepare_data.get("arkose") or {}).get("required"):
            # 需要 Arkose 人机挑战：当前链路无法在不接入第三方服务的情况下完成。
            raise UpstreamError(status_code=403)
        proof_token = ""
        proof_info = prepare_data.get("proofofwork") or {}
        if proof_info.get("required"):
            proof_token = pow_module.build_proof_token(
                str(proof_info.get("seed") or ""),
                str(proof_info.get("difficulty") or ""),
                self.user_agent,
                script_sources=self.pow_script_sources,
                data_build=self.pow_data_build,
            )
        turnstile_token = ""
        turnstile_info = prepare_data.get("turnstile") or {}
        if turnstile_info.get("required") and turnstile_info.get("dx"):
            turnstile_token = (
                solve_turnstile_token(str(turnstile_info["dx"]), prepare_token) or ""
            )
        finalize_path = "/backend-api/sentinel/chat-requirements/finalize"
        finalize = self._ensure_ok(
            self._session.post(
                BASE_URL + finalize_path,
                headers=self._headers(finalize_path, {"Content-Type": "application/json"}),
                json={
                    "prepare_token": str(prepare_data.get("prepare_token") or ""),
                    "proof_token": proof_token,
                    "turnstile_token": turnstile_token,
                },
                timeout=timeout,
            ),
            finalize_path,
        )
        finalize_data = self._json(finalize)
        token = str(finalize_data.get("token") or "")
        if not token:
            raise UpstreamError(status_code=401)
        return ChatRequirements(
            token=token,
            proof_token=proof_token,
            turnstile_token=turnstile_token,
            so_token=str(finalize_data.get("so_token") or ""),
        )

    # ---------------------------------------------------------------- 图片链路
    def _image_headers(
        self,
        path: str,
        requirements: ChatRequirements,
        conduit_token: str = "",
        accept: str = "*/*",
    ) -> dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": accept,
            "OpenAI-Sentinel-Chat-Requirements-Token": requirements.token,
        }
        if requirements.proof_token:
            headers["OpenAI-Sentinel-Proof-Token"] = requirements.proof_token
        if requirements.turnstile_token:
            headers["OpenAI-Sentinel-Turnstile-Token"] = requirements.turnstile_token
        if requirements.so_token:
            headers["OpenAI-Sentinel-SO-Token"] = requirements.so_token
        if conduit_token:
            headers["X-Conduit-Token"] = conduit_token
        if accept == "text/event-stream":
            headers["X-Oai-Turn-Trace-Id"] = pow_module.new_uuid()
        return self._headers(path, headers)

    def prepare_image_conversation(
        self, prompt: str, *, upstream_model: str, timeout: float = 60.0
    ) -> str:
        path = "/backend-api/f/conversation/prepare"
        payload = {
            "action": "next",
            "fork_from_shared_post": False,
            "parent_message_id": pow_module.new_uuid(),
            "model": upstream_model,
            "client_prepare_state": "success",
            "timezone_offset_min": -480,
            "timezone": "Asia/Shanghai",
            "conversation_mode": {"kind": "primary_assistant"},
            "system_hints": ["picture_v2"],
            "partial_query": {
                "id": pow_module.new_uuid(),
                "author": {"role": "user"},
                "content": {"content_type": "text", "parts": [prompt]},
            },
            "supports_buffering": True,
            "supported_encodings": ["v1"],
            "client_contextual_info": {"app_name": "chatgpt.com"},
        }
        response = self._ensure_ok(
            self._session.post(
                BASE_URL + path,
                headers=self._image_headers(path, self._last_requirements),
                json=payload,
                timeout=timeout,
            ),
            path,
        )
        return str(self._json(response).get("conduit_token") or "")

    def upload_image(
        self, data: bytes, filename: str = "image.png", *, timeout: float = 120.0
    ) -> dict[str, Any]:
        """三步上传：申请 upload_url → PUT 直传 → 标记 uploaded。"""
        info = image_info(data, filename=filename)
        if info is None:
            raise UpstreamError(status_code=400)
        mime, width, height = info
        path = "/backend-api/files"
        response = self._ensure_ok(
            self._session.post(
                BASE_URL + path,
                headers=self._headers(
                    path, {"Content-Type": "application/json", "Accept": "application/json"}
                ),
                json={
                    "file_name": filename,
                    "file_size": len(data),
                    "use_case": "multimodal",
                    "width": width,
                    "height": height,
                },
                timeout=min(60.0, timeout),
            ),
            path,
        )
        upload_meta = self._json(response)
        file_id = str(upload_meta.get("file_id") or "")
        upload_url = str(upload_meta.get("upload_url") or "")
        if not file_id or not upload_url:
            raise UpstreamError()
        put_response = self._session.put(
            upload_url,
            headers={
                "Content-Type": mime,
                "x-ms-blob-type": "BlockBlob",
                "x-ms-version": "2020-04-08",
                "Origin": BASE_URL,
                "Referer": BASE_URL + "/",
                "User-Agent": self.user_agent,
                "Accept": "application/json, text/plain, */*",
                "Accept-Language": "en-US,en;q=0.8",
            },
            data=data,
            timeout=timeout,
        )
        try:
            self._ensure_ok(put_response, "image_upload")
        finally:
            put_response.close()
        done_path = f"/backend-api/files/{file_id}/uploaded"
        done = self._session.post(
            BASE_URL + done_path,
            headers=self._headers(
                done_path, {"Content-Type": "application/json", "Accept": "application/json"}
            ),
            data=b"{}",
            timeout=min(60.0, timeout),
        )
        try:
            self._ensure_ok(done, done_path)
        finally:
            done.close()
        return {
            "file_id": file_id,
            "file_name": filename,
            "file_size": len(data),
            "mime_type": mime,
            "width": width,
            "height": height,
        }

    def start_image_generation(
        self,
        prompt: str,
        *,
        upstream_model: str,
        references: list[dict[str, Any]] | None = None,
        conduit_token: str = "",
        timeout: float = 300.0,
    ) -> Response:
        references = references or []
        parts: list[Any] = [
            {
                "content_type": "image_asset_pointer",
                "asset_pointer": f"file-service://{item['file_id']}",
                "width": item["width"],
                "height": item["height"],
                "size_bytes": item["file_size"],
            }
            for item in references
        ]
        parts.append(prompt)
        content = (
            {"content_type": "multimodal_text", "parts": parts}
            if references
            else {"content_type": "text", "parts": [prompt]}
        )
        metadata: dict[str, Any] = {
            "developer_mode_connector_ids": [],
            "selected_github_repos": [],
            "selected_all_github_repos": False,
            "system_hints": ["picture_v2"],
            "serialization_metadata": {"custom_symbol_offsets": []},
        }
        if references:
            metadata["attachments"] = [
                {
                    "id": item["file_id"],
                    "mimeType": item["mime_type"],
                    "name": item["file_name"],
                    "size": item["file_size"],
                    "width": item["width"],
                    "height": item["height"],
                }
                for item in references
            ]
        payload = {
            "action": "next",
            "messages": [
                {
                    "id": pow_module.new_uuid(),
                    "author": {"role": "user"},
                    "create_time": time.time(),
                    "content": content,
                    "metadata": metadata,
                }
            ],
            "parent_message_id": pow_module.new_uuid(),
            "model": upstream_model,
            "client_prepare_state": "sent",
            "timezone_offset_min": -480,
            "timezone": "Asia/Shanghai",
            "conversation_mode": {"kind": "primary_assistant"},
            "enable_message_followups": True,
            "system_hints": ["picture_v2"],
            "supports_buffering": True,
            "supported_encodings": ["v1"],
            "client_contextual_info": {
                "is_dark_mode": False,
                "time_since_loaded": 1200,
                "page_height": 1072,
                "page_width": 1724,
                "pixel_ratio": 1.2,
                "screen_height": 1440,
                "screen_width": 2560,
                "app_name": "chatgpt.com",
            },
            "paragen_cot_summary_display_override": "allow",
            "force_parallel_switch": "auto",
        }
        path = "/backend-api/f/conversation"
        response = self._session.post(
            BASE_URL + path,
            headers=self._image_headers(
                path, self._last_requirements, conduit_token, "text/event-stream"
            ),
            json=payload,
            timeout=timeout,
            stream=True,
        )
        try:
            self._ensure_ok(response, path)
        except BaseException:
            response.close()
            raise
        return response

    # ---------------------------------------------------------------- SSE
    def prepare(
        self, *, upstream_model: str, prompt: str, timeout: float = 60.0
    ) -> tuple[ChatRequirements, str]:
        """完整准备阶段：预热 → sentinel → conduit，返回令牌与 conduit token。"""
        self.bootstrap(timeout=min(30.0, timeout))
        requirements = self.chat_requirements(timeout=min(30.0, timeout))
        self._last_requirements = requirements
        conduit_token = self.prepare_image_conversation(
            prompt, upstream_model=upstream_model, timeout=timeout
        )
        return requirements, conduit_token

    def scan_stream(self, response: Response, *, hard_cap_seconds: float) -> ConversationScan:
        """消费 SSE 直到 ``[DONE]`` 或硬上限；返回扫描结果。

        使用看门狗定时关闭连接：底层读取阻塞在库里时也能在硬上限退出。
        """
        state = _ScanState()
        cap = max(0.0, float(hard_cap_seconds))
        watchdog = threading.Timer(cap, response.close)
        watchdog.daemon = True
        watchdog.start()
        try:
            for payload in self._iter_sse(response):
                scan_payload(payload, state)
                if payload == "[DONE]":
                    break
                if not watchdog.is_alive():
                    break
        except Exception:
            # Closing a stalled transport can make iter_lines raise; the hard-cap
            # is a normal stop condition, not a failed generation by itself.
            if watchdog.is_alive():
                raise
        finally:
            watchdog.cancel()
            response.close()
        return state.scan

    @staticmethod
    def _iter_sse(response: Response) -> Iterator[str]:
        for raw_line in response.iter_lines():
            line = (
                raw_line.decode("utf-8", errors="ignore")
                if isinstance(raw_line, bytes)
                else str(raw_line)
            )
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload:
                yield payload

    # ---------------------------------------------------------------- 会话文档
    def get_conversation(self, conversation_id: str) -> dict[str, Any]:
        path = f"/backend-api/conversation/{conversation_id}"
        response = self._session.get(
            BASE_URL + path,
            headers=self._headers(path, {"Accept": "application/json"}),
            timeout=60,
        )
        try:
            if response.status_code in (429, 500, 502, 503, 504):
                raise UpstreamError(status_code=response.status_code, retry_after=self._retry_after(response))
            return self._json(self._ensure_ok(response, path))
        finally:
            response.close()

    def delete_conversation(self, conversation_id: str) -> None:
        path = f"/backend-api/conversation/{conversation_id}"
        response = None
        try:
            response = self._session.patch(
                BASE_URL + path,
                headers=self._headers(
                    path,
                    {
                        "Accept": "*/*",
                        "Content-Type": "application/json",
                        "Referer": f"{BASE_URL}/c/{conversation_id}",
                    },
                ),
                json={"is_visible": False},
                timeout=30,
            )
            if not 200 <= response.status_code < 300:
                return
        except Exception:
            return
        finally:
            if response is not None:
                response.close()

    @staticmethod
    def _image_records(data: dict[str, Any]) -> list[dict[str, list[str]]]:
        records: list[dict[str, list[str]]] = []
        mapping = data.get("mapping") or {}
        if not isinstance(mapping, dict):
            return records
        for node in mapping.values():
            message = (node or {}).get("message") if isinstance(node, dict) else None
            if not isinstance(message, dict):
                continue
            author = message.get("author") or {}
            if str(author.get("role") or "") not in {"tool", "assistant"}:
                continue
            content = message.get("content") or {}
            if not isinstance(content, dict):
                continue
            parts = content.get("parts")
            if not isinstance(parts, list):
                continue
            pointer_parts = [
                part
                for part in parts
                if isinstance(part, dict)
                and (
                    part.get("content_type") == "image_asset_pointer"
                    or str(part.get("asset_pointer") or "").startswith(
                        ("file-service://", "sediment://")
                    )
                )
            ]
            if not pointer_parts:
                continue
            file_ids: list[str] = []
            sediment_ids: list[str] = []
            for part in pointer_parts:
                pointer = str(part.get("asset_pointer") or "")
                if pointer.startswith("file-service://"):
                    value = pointer.split("://", 1)[1]
                    if value and value not in file_ids:
                        file_ids.append(value)
                elif pointer.startswith("sediment://"):
                    value = pointer.split("://", 1)[1]
                    if value and value not in sediment_ids:
                        sediment_ids.append(value)
            if file_ids or sediment_ids:
                records.append({"file_ids": file_ids, "sediment_ids": sediment_ids})
        return records

    @staticmethod
    def _policy_error_text(data: dict[str, Any]) -> str:
        mapping = data.get("mapping") or {}
        if not isinstance(mapping, dict):
            return ""
        for node in mapping.values():
            message = (node or {}).get("message") if isinstance(node, dict) else None
            if not isinstance(message, dict):
                continue
            author = message.get("author") or {}
            if str(author.get("role") or "") not in {"assistant", "tool"}:
                continue
            content = message.get("content") or {}
            if not isinstance(content, dict):
                continue
            parts = content.get("parts")
            text = ""
            if isinstance(parts, list):
                text = "".join(part for part in parts if isinstance(part, str))
            if not text:
                text = str(content.get("text") or "")
            if text and _message_policy_violation(text):
                return text.strip()[:500]
        return ""

    def poll_image_results(
        self,
        conversation_id: str,
        timeout_seconds: float,
        file_ids: list[str] | None = None,
        sediment_ids: list[str] | None = None,
    ) -> tuple[list[str], list[str]]:
        """轮询会话文档直到出现图片引用；超时抛 :class:`UpstreamTimeout`。"""
        start = time.time()
        found_files = list(dict.fromkeys(file_ids or []))
        found_sediment = list(dict.fromkeys(sediment_ids or []))
        if not found_files and not found_sediment and _IMAGE_POLL_INITIAL_WAIT > 0:
            time.sleep(min(_IMAGE_POLL_INITIAL_WAIT, max(0.0, timeout_seconds)))
        hit_key: tuple[tuple[str, ...], tuple[str, ...]] | None = None
        backoff = 2.0
        while time.time() - start < timeout_seconds:
            try:
                conversation = self.get_conversation(conversation_id)
            except UpstreamError as exc:
                if exc.status_code in (429, 500, 502, 503, 504):
                    remaining = timeout_seconds - (time.time() - start)
                    wait = min(
                        float(exc.retry_after or backoff), max(0.0, remaining)
                    )
                    if wait > 0:
                        time.sleep(wait)
                    backoff = min(backoff * 2, 16.0)
                    continue
                raise
            for record in self._image_records(conversation):
                for value in record["file_ids"]:
                    if value not in found_files:
                        found_files.append(value)
                for value in record["sediment_ids"]:
                    if value not in found_sediment:
                        found_sediment.append(value)
            if not found_files and not found_sediment:
                text = self._policy_error_text(conversation)
                if text:
                    raise UpstreamContentPolicy()
            if found_files or found_sediment:
                key = (tuple(found_files), tuple(found_sediment))
                if hit_key == key:
                    return found_files, found_sediment
                hit_key = key
                time.sleep(min(_IMAGE_SETTLE, max(0.0, timeout_seconds - (time.time() - start))))
                continue
            remaining = timeout_seconds - (time.time() - start)
            if remaining <= 0:
                break
            time.sleep(min(_IMAGE_POLL_INTERVAL, remaining))
        if found_files or found_sediment:
            return found_files, found_sediment
        raise UpstreamTimeout()

    # ---------------------------------------------------------------- 模型目录
    def list_models(self) -> list[str]:
        """读取上游模型目录（仅 id）；失败返回空列表。"""
        path = "/backend-api/models?history_and_training_disabled=false"
        response = self._session.get(
            BASE_URL + path,
            headers=self._headers(path, {"Accept": "application/json"}),
            timeout=20,
        )
        if not 200 <= response.status_code < 300:
            response.close()
            return []
        try:
            payload = response.json()
        except Exception:
            return []
        finally:
            response.close()
        models = payload.get("models") if isinstance(payload, dict) else None
        if not isinstance(models, list):
            return []
        result: list[str] = []
        for item in models:
            if not isinstance(item, dict):
                continue
            slug = str(item.get("slug") or "").strip()
            if slug and slug not in result:
                result.append(slug)
        return sorted(result)

    # ---------------------------------------------------------------- 恢复/任务错误
    def query_backend_tasks(self, conversation_id: str) -> str:
        """读取 /backend-api/tasks 中该会话的结构化错误文本；失败返回空串。"""
        path = "/backend-api/tasks"
        response = self._session.get(
            BASE_URL + path,
            headers=self._headers(path, {"Accept": "application/json"}),
            timeout=5,
        )
        if not 200 <= response.status_code < 300:
            response.close()
            return ""
        try:
            payload = response.json()
        except Exception:
            return ""
        finally:
            response.close()
        tasks = payload.get("tasks") if isinstance(payload, dict) else None
        if not isinstance(tasks, list):
            return ""
        for task in tasks:
            if not isinstance(task, dict):
                continue
            if conversation_id and conversation_id not in {
                str(task.get("conversation_id") or ""),
                str(task.get("original_conversation_id") or ""),
            }:
                continue
            message = task.get("image_gen_message")
            if not isinstance(message, dict):
                continue
            metadata = message.get("metadata") or {}
            content = message.get("content") or {}
            if metadata.get("is_error") is not True:
                continue
            if content.get("content_type") != "text":
                continue
            parts = content.get("parts")
            text = "".join(part for part in parts or [] if isinstance(part, str))
            if text.strip():
                return text.strip()[:500]
        return ""

    # ---------------------------------------------------------------- 下载
    def _download_url_for_file(self, file_id: str, *, timeout: float = 60.0) -> str:
        path = f"/backend-api/files/{file_id}/download"
        response = self._ensure_ok(
            self._session.get(
                BASE_URL + path,
                headers=self._headers(path, {"Accept": "application/json"}),
                timeout=timeout,
            ),
            path,
        )
        data = self._json(response)
        return str(data.get("download_url") or data.get("url") or "")

    def _download_url_for_attachment(
        self, conversation_id: str, attachment_id: str, *, timeout: float = 60.0
    ) -> str:
        path = (
            f"/backend-api/conversation/{conversation_id}"
            f"/attachment/{attachment_id}/download"
        )
        response = self._ensure_ok(
            self._session.get(
                BASE_URL + path,
                headers=self._headers(path, {"Accept": "application/json"}),
                timeout=timeout,
            ),
            path,
        )
        data = self._json(response)
        return str(data.get("download_url") or data.get("url") or "")

    def resolve_image_urls(
        self,
        conversation_id: str,
        file_ids: list[str],
        sediment_ids: list[str],
        *,
        timeout: float = 60.0,
    ) -> list[str]:
        urls: list[str] = []
        for file_id in file_ids:
            if not file_id or file_id.startswith("file_upload"):
                continue
            try:
                url = self._download_url_for_file(file_id, timeout=timeout)
            except Exception:
                continue
            if url and url not in urls:
                urls.append(url)
        if conversation_id and sediment_ids:
            for sediment_id in sediment_ids:
                try:
                    url = self._download_url_for_attachment(
                        conversation_id, sediment_id, timeout=timeout
                    )
                except Exception:
                    continue
                if url and url not in urls:
                    urls.append(url)
        return urls

    def download_image_bytes(
        self, urls: list[str], *, timeout: float = 120.0
    ) -> list[bytes]:
        images: list[bytes] = []
        for url in urls:
            current_url = url
            for redirect_count in range(6):
                parts = urlsplit(current_url)
                headers = (
                    self._headers(parts.path or "/", {"Accept": "*/*"})
                    if _is_chatgpt_origin(current_url)
                    else {"Accept": "*/*"}
                )
                kwargs = {
                    "headers": headers,
                    "timeout": timeout,
                    "stream": True,
                    "allow_redirects": False,
                }
                try:
                    response = self._session.get(current_url, **kwargs)
                except TypeError:
                    # Older/simple test doubles may not accept stream or redirect flags.
                    kwargs.pop("stream")
                    kwargs.pop("allow_redirects")
                    try:
                        response = self._session.get(current_url, **kwargs)
                    except TypeError:
                        # Retain compatibility with legacy get(url, timeout=...) fakes.
                        response = self._session.get(current_url, timeout=timeout)
                status = response.status_code
                if status in (301, 302, 303, 307, 308):
                    location = response.headers.get("Location")
                    response.close()
                    if not location or redirect_count == 5:
                        break
                    current_url = urljoin(current_url, str(location))
                    continue
                try:
                    if not 200 <= status < 300:
                        break
                    payload = response.read_all()
                    if payload and payload not in images:
                        images.append(payload)
                finally:
                    response.close()
                break
        if not images:
            raise UpstreamNoImage()
        return images
