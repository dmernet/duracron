"""Example plugin and Task catalog endpoints for manual testing in the debug console."""
from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends, Response

from app.api.common import ok, require_admin
from app.core.errors import NOT_FOUND, EngineError
from app.examples import build_example_plugin_zip, examples_catalog

router = APIRouter(prefix="/examples", tags=["examples"], dependencies=[Depends(require_admin)])


@router.get("", summary="List bundled example plugins and example Tasks")
async def list_examples() -> Any:
    return ok(await asyncio.to_thread(examples_catalog))


@router.get("/plugins/{plugin_id}/download", summary="Download a bundled example plugin ZIP for manual upload")
async def download_example_plugin(plugin_id: str) -> Any:
    built = await asyncio.to_thread(build_example_plugin_zip, plugin_id)
    if built is None:
        raise EngineError(
            NOT_FOUND,
            f"Example plugin not found: {plugin_id}",
            details=[{"plugin_id": plugin_id}],
        )
    filename, content = built
    return Response(
        content=content,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Content-Length": str(len(content)),
        },
    )
