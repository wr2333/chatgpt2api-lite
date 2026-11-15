"""Sentinel 令牌生成（密码登录/注册流程）。

移植参考项目 ``utils/sentinel.py``：先请求 sentinel 挑战，再按难度做本地
FNV1a 工作量证明。只做计算与一次 sentinel 请求，不读取账号凭据。
"""

from __future__ import annotations

import base64
import json
import random
import time
import uuid

from app.upstream.http import HttpSession

__all__ = ["build_sentinel_token"]


class SentinelTokenGenerator:
    MAX_ATTEMPTS = 500_000
    ERROR_PREFIX = "wQ8Lk5FbGpA2NcR9dShT6gYjU7VxZ4D"

    def __init__(self, device_id: str, user_agent: str) -> None:
        self.device_id = device_id
        self.user_agent = user_agent
        self.sid = str(uuid.uuid4())

    @staticmethod
    def _fnv1a_32(text: str) -> str:
        h = 2166136261
        for ch in text:
            h ^= ord(ch)
            h = (h * 16777619) & 0xFFFFFFFF
        h ^= h >> 16
        h = (h * 2246822507) & 0xFFFFFFFF
        h ^= h >> 13
        h = (h * 3266489909) & 0xFFFFFFFF
        h ^= h >> 16
        return format(h & 0xFFFFFFFF, "08x")

    def _config(self) -> list:
        perf_now = random.uniform(1000, 50000)
        return [
            "1920x1080",
            time.strftime(
                "%a %b %d %Y %H:%M:%S GMT+0000 (Coordinated Universal Time)",
                time.gmtime(),
            ),
            4294705152,
            1,
            self.user_agent,
            "https://sentinel.openai.com/sentinel/20260124ceb8/sdk.js",
            None,
            None,
            "en-US",
            random.random(),
            random.choice(
                [
                    "vendorSub-undefined",
                    "plugins-undefined",
                    "mimeTypes-undefined",
                    "hardwareConcurrency-undefined",
                ]
            ),
            random.choice(
                ["location", "implementation", "URL", "documentURI", "compatMode"]
            ),
            random.choice(["Object", "Function", "Array", "Number", "parseFloat", "undefined"]),
            perf_now,
            self.sid,
            "",
            random.choice([4, 8, 12, 16]),
            time.time() * 1000 - perf_now,
        ]

    @staticmethod
    def _b64(data: object) -> str:
        raw = json.dumps(
            data, separators=(",", ":"), ensure_ascii=False
        ).encode("utf-8")
        return base64.b64encode(raw).decode("ascii")

    def requirements_token(self) -> str:
        data = self._config()
        data[3] = 1
        data[9] = round(random.uniform(5, 50))
        return "gAAAAAC" + self._b64(data)

    def token(self, seed: str, difficulty: str) -> str:
        start = time.time()
        data = self._config()
        difficulty = str(difficulty or "0")
        for index in range(self.MAX_ATTEMPTS):
            data[3] = index
            data[9] = round((time.time() - start) * 1000)
            payload = self._b64(data)
            if self._fnv1a_32(seed + payload)[: len(difficulty)] <= difficulty:
                return "gAAAAAB" + payload + "~S"
        return "gAAAAAB" + self.ERROR_PREFIX + self._b64(str(None))


DEFAULT_SENTINEL_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/145.0.0.0 Safari/537.36"
)
DEFAULT_SENTINEL_SEC_CH_UA = (
    '"Chromium";v="145", "Google Chrome";v="145", "Not/A)Brand";v="99"'
)


def build_sentinel_token(
    session: HttpSession,
    device_id: str,
    flow: str,
    *,
    user_agent: str = "",
    sec_ch_ua: str = "",
) -> tuple[str, str]:
    """返回 ``(openai-sentinel-token, oai-sc cookie)``；失败抛 RuntimeError。"""
    ua = user_agent or DEFAULT_SENTINEL_USER_AGENT
    ch_ua = sec_ch_ua or DEFAULT_SENTINEL_SEC_CH_UA
    generator = SentinelTokenGenerator(device_id, ua)
    response = session.post(
        "https://sentinel.openai.com/backend-api/sentinel/req",
        headers={
            "Content-Type": "text/plain;charset=UTF-8",
            "Referer": "https://sentinel.openai.com/backend-api/sentinel/frame.html",
            "Origin": "https://sentinel.openai.com",
            "User-Agent": ua,
            "sec-ch-ua": ch_ua,
            "sec-ch-ua-mobile": "?0",
            "sec-ch-ua-platform": '"Windows"',
        },
        data=json.dumps(
            {"p": generator.requirements_token(), "id": device_id, "flow": flow}
        ),
        timeout=20,
    )
    try:
        data = response.json() if response.text else {}
    except Exception:
        fallback = json.dumps(
            {
                "p": generator.requirements_token(),
                "t": "",
                "c": "",
                "id": device_id,
                "flow": flow,
            },
            separators=(",", ":"),
        )
        return fallback, ""
    token = str(data.get("token") or "").strip()
    if response.status_code != 200 or not token:
        raise RuntimeError("sentinel_req_failed")
    pow_data = data.get("proofofwork") or {}
    p_value = (
        generator.token(
            str(pow_data.get("seed") or ""),
            str(pow_data.get("difficulty") or "0"),
        )
        if pow_data.get("required") and pow_data.get("seed")
        else generator.requirements_token()
    )
    sentinel_value = json.dumps(
        {"p": p_value, "t": "", "c": token, "id": device_id, "flow": flow},
        separators=(",", ":"),
    )
    return sentinel_value, "0" + token
