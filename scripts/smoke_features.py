#!/usr/bin/env python3
"""真实上游功能回归：异步任务、SSE、mask 编辑、图片库运维（手动运行）。

需要真实账号文件、网络/代理与 3 次生图额度。脚本不打印 token/密码。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import bootstrap  # noqa: E402
from app.accounts.service import AccountService  # noqa: E402
from app.api_keys.service import ApiKeyService  # noqa: E402
from app.config import Settings  # noqa: E402
from app.db import connect  # noqa: E402
from app.imports import ParseMode, parse_cpa  # noqa: E402
from app.media.service import MediaService  # noqa: E402
from app.security.aead import FieldCipher  # noqa: E402

PNG_MAGIC = bytes([137, 80, 78, 71, 13, 10, 26, 10])


def _settings(data_dir: Path) -> Settings:
    env = dict(os.environ)
    env.setdefault("PUBLIC_BASE_URL", "https://api.example.test")
    env.setdefault("REFRESH_ACCOUNT_INTERVAL_MINUTES", "0")
    env.setdefault("MEDIA_CLEANUP_INTERVAL_MINUTES", "0")
    env["APP_DATA_DIR"] = str(data_dir)
    return Settings.from_environment(env)


def _patches(os_name: str):
    from unittest import mock

    from app.security import keys as key_files

    if os_name == "posix":
        return []
    original = key_files.load_key

    def load_key(path_arg, **kwargs):
        kwargs["allow_non_posix"] = True
        return original(path_arg, **kwargs)

    return [
        mock.patch.object(key_files, "load_key", load_key),
        mock.patch.object(key_files, "permission_allowed", lambda *a, **k: True),
    ]


def _import_account(paths, cipher, account_file: Path) -> None:
    parsed = parse_cpa(account_file.read_bytes(), ParseMode.AUTO)
    if not parsed.candidates:
        raise SystemExit("FAIL no_valid_candidate")
    conn = connect(paths.db_path)
    try:
        AccountService(conn, cipher).create_accounts(
            [item.candidate for item in parsed.candidates], actor="admin"
        )
    except Exception as exc:
        if type(exc).__name__ != "DuplicateAccount":
            raise
    finally:
        conn.close()


def _create_key(paths, cipher) -> str:
    conn = connect(paths.db_path)
    try:
        return ApiKeyService(conn, cipher).create(name="feature-smoke").token
    finally:
        conn.close()


def _png_size(data: bytes) -> tuple[int, int] | None:
    from app.upstream.imageinfo import image_dimensions

    return image_dimensions(data)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--account-file", required=True)
    parser.add_argument("--data-dir", default=".smoke-data")
    parser.add_argument("--timeout", type=int, default=420)
    args = parser.parse_args()
    data_dir = Path(args.data_dir)
    settings = _settings(data_dir)
    paths = settings.paths
    bootstrap.bootstrap(paths, allow_non_posix=os.name != "posix")
    cipher = FieldCipher.from_secrets_dir(
        paths.secrets_dir, allow_non_posix=os.name != "posix"
    )
    _import_account(paths, cipher, Path(args.account_file))
    api_key = _create_key(paths, cipher)
    headers = {"Authorization": f"Bearer {api_key}"}

    from fastapi.testclient import TestClient

    from app import main as main_module

    patches = _patches(os.name)
    patches.append(
        mock.patch.object(
            main_module,
            "bootstrap",
            lambda p, **kw: bootstrap.bootstrap(
                p, allow_non_posix=os.name != "posix"
            ),
        )
    )
    for patch in patches:
        patch.start()
    try:
        app = main_module.create_app(settings)
        with TestClient(app, base_url=settings.base_url) as client:
            # 1) 异步任务
            response = client.post(
                "/api/image-tasks/generations",
                json={"prompt": "画一个蓝色的圆形图标", "model": "gpt-image-2"},
                headers=headers,
            )
            print("task create:", response.status_code)
            if response.status_code != 202:
                print("FAIL task_create", response.text[:120])
                return 1
            task_id = response.json()["id"]
            deadline = time.time() + args.timeout
            task = {}
            while time.time() < deadline:
                task = client.get(f"/api/image-tasks/{task_id}", headers=headers).json()
                print("task:", task.get("status"), task.get("progress"))
                if task.get("status") in {"success", "error"}:
                    break
                time.sleep(3)
            if task.get("status") != "success" or not task.get("data"):
                print("FAIL task_not_success", task.get("status"), task.get("error"))
                return 1
            image_url = task["data"][0]["url"]
            media = client.get(image_url[len(settings.base_url) :])
            print(
                "task image:",
                media.status_code,
                len(media.content),
                _png_size(media.content),
            )
            source_png = media.content

            # 2) SSE 流式
            with client.stream(
                "POST",
                "/v1/images/generations",
                json={
                    "prompt": "画一个绿色三角图标",
                    "model": "gpt-image-2",
                    "stream": True,
                    "response_format": "url",
                },
                headers=headers,
                timeout=args.timeout,
            ) as stream:
                text = "".join(stream.iter_text())
            print(
                "stream:",
                stream.status_code,
                "chunk" if "image.generation.chunk" in text else "no-chunk",
                "result" if "image.generation.result" in text else "no-result",
                "done" if "[DONE]" in text else "no-done",
            )
            if "image.generation.result" not in text or "[DONE]" not in text:
                print("FAIL stream")
                return 1

            # 3) mask 编辑（仅第一张图合成蒙版）
            from io import BytesIO

            from PIL import Image, ImageDraw

            with Image.open(BytesIO(source_png)) as image:
                size = image.size
            mask = Image.new("RGBA", size, (255, 255, 255, 255))
            draw = ImageDraw.Draw(mask)
            draw.ellipse(
                (
                    size[0] // 4,
                    size[1] // 4,
                    size[0] * 3 // 4,
                    size[1] * 3 // 4,
                ),
                fill=(0, 0, 0, 0),
            )
            buffer = BytesIO()
            mask.save(buffer, format="PNG")
            edit = client.post(
                "/v1/images/edits",
                data={
                    "prompt": "把透明区域改成红色圆点",
                    "model": "gpt-image-2",
                    "quality": "high",
                },
                files={
                    "image": ("source.png", source_png, "image/png"),
                    "mask": ("mask.png", buffer.getvalue(), "image/png"),
                },
                headers=headers,
                timeout=args.timeout,
            )
            print("mask edit:", edit.status_code)
            if edit.status_code != 200 or not edit.json().get("data"):
                print("FAIL mask_edit", edit.text[:120])
                return 1
            edited_url = edit.json()["data"][0].get("url") or ""
            if edited_url:
                edited = client.get(edited_url[len(settings.base_url) :])
                print("edited image:", edited.status_code, len(edited.content))
    finally:
        for patch in reversed(patches):
            patch.stop()

    # 4) 图片库运维（本地）
    conn = connect(paths.db_path)
    try:
        media = MediaService(
            conn,
            media_dir=paths.media_dir,
            result_max_bytes=settings.result_max_bytes,
            base_url=settings.base_url,
        )
        stats = media.stats()
        print("stats:", {k: stats[k] for k in ("total", "active", "total_bytes")})
        page = media.list_images()
        if not page.items:
            print("FAIL no_images_for_library")
            return 1
        first = page.items[0]
        media.set_tags(first.id, ["smoke", "blue"])
        tagged = media.list_images(tag="smoke")
        thumb = media.ensure_thumbnail(first.id)
        thumb_size = thumb.stat().st_size if thumb.is_file() else 0
        zipped = media.zip_images([first.id])
        compressed = media.compress_images()
        free = stats["disk_free_bytes"]
        target = media.delete_to_target(free)
        print(
            "library:",
            "tagged=" + str(len(tagged.items)),
            "thumb=" + str(thumb_size),
            "zip=" + str(len(zipped)),
            "compressed=" + str(compressed["compressed"]),
            "target_removed=" + str(target["removed"]),
        )
    finally:
        conn.close()
    print("FEATURES-OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
