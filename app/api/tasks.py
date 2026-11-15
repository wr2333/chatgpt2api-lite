"""异步图片任务 HTTP 接口（``/api/image-tasks``）。

* API Key 鉴权与同步端点一致；
* 任务输入只在内存中执行，不落库；返回的任务只含状态/进度/媒体 URL；
* 创建返回 ``202``；查询按 API Key 隔离；
* ``resume-poll`` 只对超时且保存了 conversation_id/account_id 的任务有效；
* 所有错误使用固定错误体，不包含上游原文/凭据。
"""

from __future__ import annotations

import re

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool

from app.api import errors as api_errors
from app.api.image_inputs import build_json_edit_request
from app.api.multipart import MultipartError, parse_multipart
from app.api.routes import (
    _authenticate,
    _build_edit_request,
    _fixed_error,
    _json,
    _max_body_bytes,
    _parse_generation_payload,
    _paths,
    _read_body,
    _resolved_settings,
    _PayloadTooLarge,
)
from app.images import models as image_models
from app.tasks import TaskNotFound, create_task, get_task, list_tasks, resume_task
from app.upstream.errors import UpstreamError, api_error_code
from app.upstream.models import IMAGE_CATALOG

__all__ = ["router"]

router = APIRouter()
_TASK_ID_RE = re.compile(r"\A[0-9a-f]{32}\Z")


def _task_id(value: str) -> str:
    if _TASK_ID_RE.fullmatch(value) is None:
        raise image_models.ImageContractError(image_models.INVALID_REQUEST)
    return value


def _reject_stream(contract: object) -> None:
    if getattr(contract, "stream", False):
        raise image_models.ImageContractError(image_models.STREAM_UNSUPPORTED)


@router.get("/api/image-tasks")
async def list_image_tasks(request: Request, ids: str = "") -> object:
    failure, view = _authenticate(request)
    if failure is not None:
        return failure
    requested = [item.strip() for item in ids.split(",") if item.strip()]
    result = await run_in_threadpool(
        list_tasks,
        _paths(request),
        _resolved_settings(request),
        key_id=str(getattr(view, "id", "")),
        task_ids=requested or None,
    )
    return _json(result)


@router.get("/api/image-tasks/{task_id}")
async def get_image_task(request: Request, task_id: str) -> object:
    failure, view = _authenticate(request)
    if failure is not None:
        return failure
    try:
        clean_id = _task_id(task_id)
    except image_models.ImageContractError as exc:
        return _fixed_error(exc.code)
    task = await run_in_threadpool(
        get_task,
        _paths(request),
        _resolved_settings(request),
        key_id=str(getattr(view, "id", "")),
        task_id=clean_id,
    )
    if task is None:
        return _fixed_error(api_errors.TASK_NOT_FOUND)
    return _json(task)


@router.post("/api/image-tasks/generations")
async def create_generation_task(request: Request) -> object:
    failure, view = _authenticate(request)
    if failure is not None:
        return failure
    try:
        body = await _read_body(request, _max_body_bytes(request))
    except _PayloadTooLarge:
        return _fixed_error(api_errors.PAYLOAD_TOO_LARGE)
    try:
        payload = _parse_generation_payload(body)
        generation = image_models.build_generation_request(
            prompt=payload.get("prompt"),
            model=payload.get("model"),
            n=payload.get("n", 1),
            size=payload.get("size"),
            quality=payload.get("quality"),
            response_format=payload.get("response_format"),
            stream=payload.get("stream", False),
        )
        contract = IMAGE_CATALOG.resolve_generation(generation)
        _reject_stream(contract)
    except image_models.ImageContractError as exc:
        return _fixed_error(exc.code)
    task_id = await run_in_threadpool(
        create_task,
        _paths(request),
        _resolved_settings(request),
        key_id=str(getattr(view, "id", "")),
        key_name=str(getattr(view, "name", "") or ""),
        mode="generate",
        contract=contract,
    )
    return _json({"id": task_id, "status": "queued"}, status_code=202)


@router.post("/api/image-tasks/edits")
async def create_edit_task(request: Request) -> object:
    failure, view = _authenticate(request)
    if failure is not None:
        return failure
    try:
        body = await _read_body(request, _max_body_bytes(request))
    except _PayloadTooLarge:
        return _fixed_error(api_errors.PAYLOAD_TOO_LARGE)
    try:
        content_type = (
            request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        )
        if content_type == "application/json":
            edit = build_json_edit_request(
                _parse_generation_payload(body), _resolved_settings(request)
            )
        else:
            edit = _build_edit_request(
                parse_multipart(request.headers.get("content-type"), body)
            )
        contract = IMAGE_CATALOG.resolve_edit(edit)
        _reject_stream(contract)
    except MultipartError:
        return _fixed_error(image_models.INVALID_REQUEST)
    except image_models.ImageContractError as exc:
        return _fixed_error(exc.code)
    task_id = await run_in_threadpool(
        create_task,
        _paths(request),
        _resolved_settings(request),
        key_id=str(getattr(view, "id", "")),
        key_name=str(getattr(view, "name", "") or ""),
        mode="edit",
        contract=contract,
    )
    return _json({"id": task_id, "status": "queued"}, status_code=202)


@router.post("/api/image-tasks/{task_id}/resume-poll")
async def resume_image_task(request: Request, task_id: str) -> object:
    failure, view = _authenticate(request)
    if failure is not None:
        return failure
    try:
        clean_id = _task_id(task_id)
    except image_models.ImageContractError as exc:
        return _fixed_error(exc.code)
    try:
        body = await _read_body(request, _max_body_bytes(request))
        payload = _parse_generation_payload(body) if body else {}
    except _PayloadTooLarge:
        return _fixed_error(api_errors.PAYLOAD_TOO_LARGE)
    except image_models.ImageContractError as exc:
        return _fixed_error(exc.code)
    extra = payload.get("extra_timeout_secs", 30.0)
    if not isinstance(extra, (int, float)) or isinstance(extra, bool):
        return _fixed_error(api_errors.INVALID_REQUEST)
    try:
        task = await run_in_threadpool(
            resume_task,
            _paths(request),
            _resolved_settings(request),
            key_id=str(getattr(view, "id", "")),
            task_id=clean_id,
            extra_timeout_seconds=float(extra),
        )
    except TaskNotFound:
        return _fixed_error(api_errors.TASK_NOT_FOUND)
    except UpstreamError as exc:
        return _fixed_error(api_error_code(exc), retry_after=exc.retry_after)
    return _json(task)
