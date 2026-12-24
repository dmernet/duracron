"""Artifact store management endpoints (document 07)."""
from __future__ import annotations

import os
from typing import Any, Optional

from fastapi import APIRouter, Depends, File, Request, UploadFile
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
async def create_artifact(
    request: Request,
    file: UploadFile = File(...),
    name: Optional[str] = None,
    ttl_seconds: Optional[int] = None,
    run_id: Optional[str] = None,
) -> Any:
    engine = _engine(request)
    content = await file.read()
    if len(content) > int(engine.settings.artifact_max_bytes):
        raise EngineError(ARTIFACT_TOO_LARGE, "Artifact exceeds the upload limit",
                          details=[{"size_bytes": len(content), "limit": engine.settings.artifact_max_bytes}])
    if ttl_seconds is not None:
        if not isinstance(ttl_seconds, int) or ttl_seconds < 1 or ttl_seconds > int(engine.settings.artifact_ttl_seconds):
            raise EngineError(ARTIFACT_INVALID, "ttl_seconds is out of range",
                              details=[{"field": "ttl_seconds"}])
    if run_id is not None:
        with engine.db.read() as conn:
            from sqlalchemy import text
            row = conn.execute(text("SELECT 1 FROM runs WHERE run_id=:rid"), {"rid": run_id}).fetchone()
        if row is None:
            raise EngineError(ARTIFACT_INVALID, f"Unknown run_id: {run_id}", details=[{"field": "run_id"}])
    artifact_name = name if name else _sanitize_upload_name(file.filename or "artifact")
    content_type = file.content_type or "application/octet-stream"
    data = await _call(
        engine.artifact_service.store, artifact_name, content, content_type,
        run_id=run_id, node_id=None, created_by=get_actor(request), ttl_seconds=ttl_seconds,
    )
    meta = await _call(engine.artifact_service.get_meta, data["artifact_id"])
    return ok(meta, 201)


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
