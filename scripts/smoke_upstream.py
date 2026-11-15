#!/usr/bin/env python3
"""真实上游冒烟测试（手动运行，需要真实账号与网络代理）。

用途：用账号文件里的真实账号走完整链路
``/v1/images/generations`` / ``/v1/images/edits`` → ChatGPT 网页图片生成 →
媒体落盘 → 稳定媒体 URL。

安全约束：

* 不打印、不落库任何 token/密码；只输出状态、计数与固定错误码；
* 数据目录使用独立目录，测试结束可选择保留（``--keep``）；
* 只在显式指定账号文件时读取该文件，不扫描其它目录；
* 失败时输出固定错误码，不输出上游原文。

用法（Windows 本地示例）：

    set PUBLIC_BASE_URL=https://api.example.test
    set UPSTREAM_PROXY=socks5h://127.0.0.1:10808
    python scripts/smoke_upstream.py --account-file accountFile/cpa-xxx.json \\
        --data-dir .smoke-data --prompt "画一只戴墨镜的橘猫，卡通风格"
"""

from __future__ import annotations

import argparse
import base64
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import bootstrap  # noqa: E402
from app.accounts.models import AccountError, DuplicateAccount, ValidationError  # noqa: E402
from app.accounts.service import AccountService  # noqa: E402
from app.api_keys.service import ApiKeyService  # noqa: E402
from app.config import Paths, Settings  # noqa: E402
from app.db import connect  # noqa: E402
from app.imports import ParseMode, parse_cpa, parse_sub2api  # noqa: E402
from app.security.aead import FieldCipher  # noqa: E402

PNG_MAGIC = bytes([137, 80, 78, 71, 13, 10, 26, 10])


def _parse_account_file(path: Path):
    raw = path.read_bytes()
    name = path.name.lower()
    if name.startswith("sub2api") or b'"accounts"' in raw[:4096]:
        return parse_sub2api(raw, ParseMode.AUTO)
    return parse_cpa(raw, ParseMode.AUTO)


def _settings(data_dir: Path) -> Settings:
    env = dict(os.environ)
    if not env.get("PUBLIC_BASE_URL"):
        env["PUBLIC_BASE_URL"] = "https://api.example.test"
    env["APP_DATA_DIR"] = str(data_dir)
    return Settings.from_environment(env)


def _open_cipher(paths: Paths) -> FieldCipher:
    return FieldCipher.from_secrets_dir(
        paths.secrets_dir, allow_non_posix=os.name != "posix"
    )


def _non_posix_patches():
    """Windows 本机无法校验 POSIX 权限位：冒烟脚本显式放宽（仅本地测试）。"""
    from unittest import mock

    from app.security import keys as key_files

    if os.name == "posix":
        return []

    original_load_key = key_files.load_key

    def _load_key(path_arg, **kwargs):
        kwargs["allow_non_posix"] = True
        return original_load_key(path_arg, **kwargs)

    return [
        mock.patch.object(key_files, "load_key", _load_key),
        mock.patch.object(key_files, "permission_allowed", lambda *a, **k: True),
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description="真实上游图片生成冒烟测试")
    parser.add_argument("--account-file", required=True, help="CPA 或 Sub2API 账号 JSON")
    parser.add_argument("--data-dir", default="", help="数据目录（默认临时目录）")
    parser.add_argument("--prompt", default="画一只戴墨镜的橘猫，卡通插画风格")
    parser.add_argument("--model", default="gpt-image-2")
    parser.add_argument("--mode", choices=("generate", "edit"), default="generate")
    parser.add_argument("--image", default="", help="edit 模式的输入图片路径")
    parser.add_argument("--size", default="1024x1024")
    parser.add_argument("--n", type=int, default=1)
    parser.add_argument("--response-format", choices=("url", "b64_json"), default="url")
    parser.add_argument("--timeout", type=int, default=420)
    parser.add_argument("--keep", action="store_true", help="保留数据目录")
    args = parser.parse_args()

    account_path = Path(args.account_file)
    if not account_path.is_file():
        print("FAIL account_file_missing")
        return 2

    temp_holder = None
    if args.data_dir:
        data_dir = Path(args.data_dir)
    else:
        temp_holder = tempfile.TemporaryDirectory()
        data_dir = Path(temp_holder.name)

    settings = _settings(data_dir)
    paths = settings.paths
    try:
        result = bootstrap.bootstrap(paths, allow_non_posix=os.name != "posix")
        print(
            f"bootstrap ok: migrations={result.current_version} "
            f"applied={len(result.applied_migrations)}"
        )
    except Exception as exc:
        print(f"FAIL bootstrap {type(exc).__name__}")
        return 2

    conn = connect(paths.db_path)
    try:
        cipher = _open_cipher(paths)
        service = AccountService(conn, cipher)
        parsed = _parse_account_file(account_path)
        print(
            f"parse: kind={parsed.kind.value} valid={parsed.valid_count} "
            f"invalid={parsed.invalid_count} skipped={parsed.skipped}"
        )
        if not parsed.candidates:
            print("FAIL no_valid_candidate")
            return 2
        candidates = [item.candidate for item in parsed.candidates]
        try:
            local_ids = service.create_accounts(candidates, actor="admin")
            print(f"imported: accounts={len(local_ids)}")
        except DuplicateAccount:
            rows = conn.execute("SELECT id FROM accounts ORDER BY id").fetchall()
            print(f"imported: duplicate(skipped) total={len(rows)}")
        except (ValidationError, AccountError) as exc:
            print(f"FAIL import {type(exc).__name__}")
            return 2
        created = ApiKeyService(conn, cipher).create(name="smoke")
        api_key = created.token
        print(f"api_key: created prefix={created.key.prefix}")
    finally:
        conn.close()

    from unittest import mock

    from fastapi.testclient import TestClient

    from app import main as main_module

    def _bootstrap_with_non_posix(paths_arg, **kwargs):
        kwargs.setdefault("allow_non_posix", os.name != "posix")
        return bootstrap.bootstrap(paths_arg, **kwargs)

    patches = _non_posix_patches()
    patches.append(mock.patch.object(main_module, "bootstrap", _bootstrap_with_non_posix))
    for patcher in patches:
        patcher.start()
    try:
        app = main_module.create_app(settings)
        with TestClient(app, base_url=settings.base_url) as client:
            headers = {"Authorization": f"Bearer {api_key}"}
            started = time.time()
            if args.mode == "edit":
                image_path = Path(args.image)
                if not image_path.is_file():
                    print("FAIL edit_image_missing")
                    return 2
                response = client.post(
                    "/v1/images/edits",
                    data={
                        "prompt": args.prompt,
                        "model": args.model,
                        "n": str(args.n),
                        "size": args.size,
                        "response_format": args.response_format,
                    },
                    files={
                        "image": (
                            image_path.name,
                            image_path.read_bytes(),
                            "image/png",
                        )
                    },
                    headers=headers,
                    timeout=args.timeout,
                )
            else:
                response = client.post(
                    "/v1/images/generations",
                    json={
                        "prompt": args.prompt,
                        "model": args.model,
                        "n": args.n,
                        "size": args.size,
                        "response_format": args.response_format,
                    },
                    headers=headers,
                    timeout=args.timeout,
                )
            elapsed = time.time() - started
            print(f"http: status={response.status_code} elapsed={elapsed:.1f}s")
            if response.status_code != 200:
                body = response.json()
                print(f"FAIL http code={body.get('error', {}).get('code')}")
                return 1
            body = response.json()
            data = body.get("data") or []
            print(f"images: count={len(data)}")
            if len(data) != args.n:
                print("FAIL unexpected_image_count")
                return 1
            if args.response_format == "b64_json":
                try:
                    decoded = base64.b64decode(str(data[0].get("b64_json") or ""))
                except Exception:
                    decoded = b""
                print(f"b64: bytes={len(decoded)}")
                if not decoded.startswith(PNG_MAGIC):
                    print("FAIL b64_decode")
                    return 1
                print("SMOKE-OK")
                return 0
            url = str(data[0].get("url") or "")
            if not url.startswith(settings.base_url):
                print("FAIL unexpected_image_url")
                return 1
            relative = url[len(settings.base_url) :]
            media = client.get(relative)
            print(
                f"media: status={media.status_code} bytes={len(media.content)} "
                f"mime={media.headers.get('content-type')}"
            )
            if media.status_code != 200 or not media.content.startswith(PNG_MAGIC):
                print("FAIL media_download")
                return 1
    finally:
        for patcher in reversed(patches):
            patcher.stop()

    conn = connect(paths.db_path)
    try:
        rows = conn.execute(
            "SELECT status, plan_type, consecutive_failures, "
            "json_extract(quota_snapshot, '$.quota') AS quota FROM accounts ORDER BY id"
        ).fetchall()
        for index, row in enumerate(rows, start=1):
            print(
                f"account[{index}]: status={row[0]} plan={row[1]} "
                f"failures={row[2]} quota={row[3]}"
            )
    finally:
        conn.close()

    print("SMOKE-OK")
    if temp_holder is not None and args.keep:
        print(f"data_dir: {data_dir}")
    elif temp_holder is not None:
        temp_holder.cleanup()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
