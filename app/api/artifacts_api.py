"""Artifact store management endpoints (document 07)."""
from __future__ import annotations

import os
from typing import Any, Optional

from fastapi import APIRouter, Depends, Request
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
from fastapi.responses import Response

from app.api.common import ok, parse_pagination, require_admin
from app.api.middleware import get_actor, get_request_id
from app.core.errors import ARTIFACT_INVALID, ARTIFACT_NOT_FOUND, ARTIFACT_TOO_LARGE, EngineError

router = APIRouter(dependencies=[Depends(require_admin)])


def _engine(request: Request) -> Any:
    return request.app.state.engine


async def _call(fn: Any, *args: Any, **kwargs: Any) -> Any:
    import asyncio
    return await asyncio.to_thread(fn, *args, **kwargs)


def _sanitize_upload_name(raw: str) -> str:
    base = os.path.basename(raw.replace("\\", "/"))
    base = "".join(c for c in base if ord(c) >= 32 and ord(c) != 127)
    return base[:255] or "artifact"


@router.post("/artifacts", tags=["artifacts"])
async def create_artifact(request: Request) -> Any:
    engine = _engine(request)
    limit = engine.settings.artifact_max_bytes

    async def bounded_body():
        total = 0
        async for chunk in request.stream():
            total += len(chunk)
            if total > limit + 65536:
                raise EngineError(ARTIFACT_TOO_LARGE, "Multipart request exceeds upload budget")
            yield chunk

    parser = MultiPartParser(request.headers, bounded_body(), max_files=1, max_fields=3, max_part_size=4096)
    try:
        form = await parser.parse()
    except BaseException as exc:
        for handle in parser._files_to_close_on_error:
            handle.close()
        if isinstance(exc, (MultiPartException, ValueError)):
            raise EngineError(ARTIFACT_INVALID, "Invalid multipart upload") from exc
        raise
    try:
        file = form.get("file")
        if not isinstance(file, UploadFile):
            raise EngineError(ARTIFACT_INVALID, "Expected a file part")
        if file.size is not None and file.size > limit:
            raise EngineError(ARTIFACT_TOO_LARGE, "Artifact exceeds upload limit")

        def field(key):
            values = form.getlist(key) + request.query_params.getlist(key)
            if any(not isinstance(v, str) for v in values) or len(set(values)) > 1:
                raise EngineError(ARTIFACT_INVALID, f"Conflicting {key} values")
            return values[0] if values else None

        ttl = field("ttl_seconds")
        if ttl is not None:
            if not ttl.isascii() or not ttl.isdigit() or len(ttl) > 12 or not 1 <= int(ttl) <= engine.settings.artifact_ttl_seconds:
                raise EngineError(ARTIFACT_INVALID, "ttl_seconds is out of range")
            ttl = int(ttl)
        name = field("name")
        if name is None:
            name = _sanitize_upload_name(file.filename or "artifact")
        run_id = field("run_id")
        if run_id == "":
            raise EngineError(ARTIFACT_INVALID, "Invalid run_id")
        service = engine.artifact_service
        actor = get_actor(request)

        def publish():
            service.ensure_dir()
            staged = service.stage(run_id, None, name, file.content_type or "application/octet-stream")
            try:
                while chunk := file.file.read(65536):
                    staged.write(chunk)
                data = staged.finish(ttl_seconds=ttl, actor=actor, verify_run=True)
                return service.get_meta(data["artifact_id"])
            finally:
                staged.abort()

        import anyio
        return ok(await anyio.to_thread.run_sync(publish), 201)
    finally:
        await form.close()


@router.get("/artifacts", tags=["artifacts"])
async def list_artifacts(request: Request) -> Any:
    engine = _engine(request)
    page, page_size = parse_pagination(request)
    run_id = request.query_params.get("run_id")
    return ok(await _call(engine.artifact_service.list_artifacts, page=page, page_size=page_size, run_id=run_id))


@router.get("/artifacts/{artifact_id}", tags=["artifacts"])
async def get_artifact(artifact_id: str, request: Request) -> Any:
    engine = _engine(request)
    return ok(await _call(engine.artifact_service.get_meta, artifact_id))


@router.get("/artifacts/{artifact_id}/content", tags=["artifacts"])
async def get_artifact_content(artifact_id: str, request: Request) -> Any:
    engine = _engine(request)
    try:
        meta = await _call(engine.artifact_service.get_meta, artifact_id)
        content = await _call(engine.artifact_service.read, artifact_id)
    except EngineError as exc:
        if exc.code == ARTIFACT_NOT_FOUND:
            raise
        raise
    return Response(
        content=content,
        media_type=meta["content_type"],
        headers={"ETag": f'"{meta["sha256"]}"', "Content-Length": str(meta["size_bytes"])},
    )


@router.delete("/artifacts/{artifact_id}", tags=["artifacts"])
async def delete_artifact(artifact_id: str, request: Request) -> Any:
    engine = _engine(request)
    return ok(await _call(engine.artifact_service.delete_artifact, artifact_id,
                          actor=get_actor(request), request_id=get_request_id(request)))
