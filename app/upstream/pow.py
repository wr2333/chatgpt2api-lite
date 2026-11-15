"""Sentinel PoW（proof-of-work）令牌计算。

上游 ``/sentinel/chat-requirements`` 会要求客户端完成一次工作量证明；本模块只
按公开的挑战参数做本地哈希计算，不联网、不读凭据、不写任何文件。

* :func:`parse_pow_resources` 从首页 HTML 中提取 ``sdk.js`` 与 ``data-build``；
* :func:`build_legacy_requirements_token` 生成 ``gAAAAAC`` 前缀的兼容令牌；
* :func:`build_proof_token` 在给定难度内搜索满足条件的答案。

所有随机量只影响指纹字段，不影响挑战求解；计算失败抛 ``RuntimeError``，由
调用方折叠成固定上游错误。
"""

from __future__ import annotations

import base64
import hashlib
import json
import random
import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from typing import Any, Sequence

__all__ = [
    "DEFAULT_POW_SCRIPT",
    "build_legacy_requirements_token",
    "build_pow_config",
    "build_proof_token",
    "new_uuid",
    "parse_pow_resources",
]

DEFAULT_POW_SCRIPT = "https://chatgpt.com/backend-api/sentinel/sdk.js"

_CORES = [8, 16, 24, 32]
_DOCUMENT_KEYS = [
    "__reactContainer$fzelfjyxej8",
    "_reactListening5dehydibo78",
    "location",
]
_SCREEN_RESOLUTIONS = [[1920, 1080], [1440, 900], [2560, 1440], [3840, 2160]]
_NAVIGATOR_KEYS = [
    "registerProtocolHandler−function registerProtocolHandler() { [native code] }",
    "storage−[object StorageManager]",
    "locks−[object LockManager]",
    "appCodeName−Mozilla",
    "permissions−[object Permissions]",
    "share−function share() { [native code] }",
    "webdriver−false",
    "managed−[object NavigatorManagedData]",
    "canShare−function canShare() { [native code] }",
    "vendor−Google Inc.",
    "mediaDevices−[object MediaDevices]",
    "vibrate−function vibrate() { [native code] }",
    "storageBuckets−[object StorageBucketManager]",
    "mediaCapabilities−[object MediaCapabilities]",
    "cookieEnabled−true",
    "virtualKeyboard−[object VirtualKeyboard]",
    "product−Gecko",
    "presentation−[object Presentation]",
    "onLine−true",
    "mimeTypes−[object MimeTypeArray]",
    "credentials−[object CredentialsContainer]",
    "serviceWorker−[object ServiceWorkerContainer]",
    "keyboard−[object Keyboard]",
    "gpu−[object GPU]",
    "doNotTrack",
    "serial−[object Serial]",
    "pdfViewerEnabled−true",
    "language−zh-CN",
    "geolocation−[object Geolocation]",
    "userAgentData−[object NavigatorUAData]",
    "getUserMedia−function getUserMedia() { [native code] }",
    "sendBeacon−function sendBeacon() { [native code] }",
    "hardwareConcurrency−32",
    "windowControlsOverlay−[object WindowControlsOverlay]",
]
_WINDOW_KEYS = [
    "0",
    "window",
    "self",
    "document",
    "name",
    "location",
    "customElements",
    "history",
    "navigation",
    "innerWidth",
    "innerHeight",
    "scrollX",
    "scrollY",
    "visualViewport",
    "screenX",
    "screenY",
    "outerWidth",
    "outerHeight",
    "devicePixelRatio",
    "screen",
    "chrome",
    "navigator",
    "onresize",
    "performance",
    "crypto",
    "indexedDB",
    "sessionStorage",
    "localStorage",
    "scheduler",
    "alert",
    "atob",
    "btoa",
    "fetch",
    "matchMedia",
    "postMessage",
    "queueMicrotask",
    "requestAnimationFrame",
    "setInterval",
    "setTimeout",
    "caches",
    "__NEXT_DATA__",
    "__BUILD_MANIFEST",
    "__NEXT_PRELOADREADY",
]


class _ScriptSrcParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.script_sources: list[str] = []
        self.data_build = ""

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        if tag != "script":
            return
        source = dict(attrs).get("src")
        if not source:
            return
        self.script_sources.append(source)
        match = re.search(r"c/[^/]*/_", source)
        if match:
            self.data_build = match.group(0)


def parse_pow_resources(html: str) -> tuple[list[str], str]:
    """从首页 HTML 提取脚本来源与 ``data-build``；失败时回退到默认 sdk。"""
    parser = _ScriptSrcParser()
    try:
        parser.feed(str(html or ""))
    except Exception:  # 畸形 HTML 不影响后续：只用默认 sdk
        return [DEFAULT_POW_SCRIPT], ""
    sources = parser.script_sources or [DEFAULT_POW_SCRIPT]
    data_build = parser.data_build
    if not data_build:
        match = re.search(r'<html[^>]*data-build="([^"]*)"', str(html or ""))
        if match:
            data_build = match.group(1)
    return sources, data_build


def new_uuid() -> str:
    return str(uuid.uuid4())


def _legacy_parse_time() -> str:
    now = datetime.now(timezone(timedelta(hours=-5)))
    return now.strftime("%a %b %d %Y %H:%M:%S") + " GMT-0500 (Eastern Standard Time)"


def build_pow_config(
    user_agent: str,
    script_sources: Sequence[str] | None = None,
    data_build: str = "",
) -> list[Any]:
    """构造与浏览器端等价的挑战配置数组（随机字段只用于指纹）。"""
    script_source = (
        random.choice(list(script_sources)) if script_sources else DEFAULT_POW_SCRIPT
    )
    return [
        sum(random.choices(_SCREEN_RESOLUTIONS, k=1)[0]),
        _legacy_parse_time(),
        4294705152,
        1,
        user_agent,
        script_source,
        data_build,
        "en-US",
        "en-US,es-US,en,es",
        random.random(),
        random.choice(_NAVIGATOR_KEYS),
        random.choice(_DOCUMENT_KEYS),
        random.choice(_WINDOW_KEYS),
        time.perf_counter() * 1000,
        new_uuid(),
        "",
        random.choice(_CORES),
        time.time() * 1000 - (time.perf_counter() * 1000),
        0,
        0,
        0,
        0,
        0,
        0,
        0,  # 0 = edge/chrome, 1 = firefox
    ]


def _pow_generate(
    seed: str, difficulty: str, config: list[Any], limit: int = 500000
) -> tuple[str, bool]:
    try:
        target = bytes.fromhex(difficulty)
    except ValueError:
        return "", False
    if not target:
        return "", False
    diff_len = len(difficulty) // 2
    seed_bytes = seed.encode()
    static_1 = (
        json.dumps(config[:3], separators=(",", ":"), ensure_ascii=False)[:-1] + ","
    ).encode()
    static_2 = (
        ","
        + json.dumps(config[4:9], separators=(",", ":"), ensure_ascii=False)[1:-1]
        + ","
    ).encode()
    static_3 = (
        ","
        + json.dumps(config[10:], separators=(",", ":"), ensure_ascii=False)[1:]
    ).encode()
    for index in range(limit):
        final_json = (
            static_1
            + str(index).encode()
            + static_2
            + str(index >> 1).encode()
            + static_3
        )
        encoded = base64.b64encode(final_json)
        digest = hashlib.sha3_512(seed_bytes + encoded).digest()
        if digest[:diff_len] <= target:
            return encoded.decode(), True
    return "", False


def build_legacy_requirements_token(
    user_agent: str,
    script_sources: Sequence[str] | None = None,
    data_build: str = "",
) -> str:
    config = build_pow_config(
        user_agent, script_sources=script_sources, data_build=data_build
    )
    payload = json.dumps(config, separators=(",", ":"), ensure_ascii=False).encode()
    return "gAAAAAC" + base64.b64encode(payload).decode()


def build_proof_token(
    seed: str,
    difficulty: str,
    user_agent: str,
    script_sources: Sequence[str] | None = None,
    data_build: str = "",
) -> str:
    config = build_pow_config(
        user_agent, script_sources=script_sources, data_build=data_build
    )
    answer, solved = _pow_generate(seed, difficulty, config)
    if not solved:
        raise RuntimeError("proof token solve failed")
    return "gAAAAAB" + answer
