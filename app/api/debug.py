"""Optional database viewer and separately enabled business editor endpoints for local debugging.

Disabled by default. Enable with ``ENGINE_DEBUG_DB_API=true``; endpoints remain
protected by the admin token (same dependency as management APIs).

Security model:
- SQLite connections are opened read-only (URI ``mode=ro`` + ``PRAGMA query_only=ON``).
- Arbitrary SQL accepts only a single SELECT / WITH / EXPLAIN statement and runs
  under an SQLite authorizer that permits only SELECT / READ / FUNCTION / RECURSIVE.
- Table browsing validates the identifier against ``sqlite_master`` and quotes it.
"""
from __future__ import annotations

import asyncio
from typing import Any
from fastapi import APIRouter, Depends, Request

from app.api.common import ok, parse_pagination, read_json_object, require_admin
from app.core.errors import DEBUG_DB_API_DISABLED, INVALID_REQUEST, EngineError
from app.storage.sqlite import debug_editor
from app.core.logging import get_logger, kv

logger = get_logger("debug")

router = APIRouter(prefix="/debug/db", tags=["debug"], dependencies=[Depends(require_admin)])


def _require_enabled(settings: Any) -> None:
    if not getattr(settings, "debug_db_api", False):
        raise EngineError(
            DEBUG_DB_API_DISABLED,
            "Debug database API is disabled; start the engine with ENGINE_DEBUG_DB_API=true to enable read-only DB inspection",
            details=[{"env": "ENGINE_DEBUG_DB_API", "required_value": "true"}],
        )


@router.get("/tables", summary="List tables and row counts in engine/business SQLite database (debug only)")
async def list_tables(request: Request) -> Any:
    engine = request.app.state.engine
    _require_enabled(engine.settings)
    db = request.query_params.get("db", "engine") or "engine"
    data = await asyncio.to_thread(engine.inspector.list_tables, engine.settings, db)
    data["editable"] = debug_editor.enabled(engine.settings, db)
    return ok(data)


@router.get("/tables/{table_name:path}", summary="Browse a table's schema and rows with pagination (debug only)")
async def get_table(table_name: str, request: Request) -> Any:
    engine = request.app.state.engine
    _require_enabled(engine.settings)
    db = request.query_params.get("db", "engine") or "engine"
    page, page_size = parse_pagination(request)
    page_size = min(page_size, engine.inspector.MAX_TABLE_PAGE_SIZE)
    data = await asyncio.to_thread(engine.inspector.get_table, engine.settings, db, table_name, page, page_size)
    logger.info("debug db table read %s", kv({"db": db, "table": table_name, "page": page, "page_size": page_size}))
    return ok(data)


@router.post("/query", summary="Run a read-only SELECT/WITH/EXPLAIN query (debug only)")
async def run_query(request: Request) -> Any:
    engine = request.app.state.engine
    _require_enabled(engine.settings)
    body = await read_json_object(request, allow_empty=False, error_code=INVALID_REQUEST)
    db = body.get("db") or "engine"
    if not isinstance(db, str):
        raise EngineError(INVALID_REQUEST, "Field 'db' must be a string", details=[{"field": "db"}])
    data = await asyncio.to_thread(engine.inspector.run_query, engine.settings, db, body.get("sql"), body.get("params"), body.get("limit"))
    logger.info("debug db query %s", kv({"db": db, "rows": data.get("row_count"), "duration_ms": data.get("duration_ms")}))
    return ok(data)


@router.post("/business/edit", summary="Create a business table, add a column, insert or edit one row")
async def edit_business(request: Request) -> Any:
    settings = request.app.state.engine.settings
    _require_enabled(settings)
    body = await read_json_object(request, allow_empty=False, error_code=INVALID_REQUEST)
    return ok(await asyncio.to_thread(debug_editor.mutate, settings, body))


async def _body(request: Request) -> dict:
    return await read_json_object(request, allow_empty=False, error_code=INVALID_REQUEST)


def _change_keys(body: dict) -> dict:
    return {key: body[key] for key in ("name", "type", "notnull", "default") if key in body}


@router.post("/business/tables", summary="Create a business table (debug write mode)")
async def create_business_table(request: Request) -> Any:
    settings = request.app.state.engine.settings
    _require_enabled(settings)
    body = await _body(request)
    return ok(await asyncio.to_thread(debug_editor.create_table, settings, body.get("name"), body.get("columns")))


@router.patch("/business/tables/{table}", summary="Rename a business table (debug write mode)")
async def rename_business_table(table: str, request: Request) -> Any:
    settings = request.app.state.engine.settings
    _require_enabled(settings)
    body = await _body(request)
    return ok(await asyncio.to_thread(
        debug_editor.rename_table, settings, table, body.get("name"), body.get("schema_revision")))


@router.delete("/business/tables/{table}", summary="Delete a business table (debug write mode)")
async def delete_business_table(table: str, request: Request) -> Any:
    settings = request.app.state.engine.settings
    _require_enabled(settings)
    schema_rev = request.query_params.get("schema_revision")
    return ok(await asyncio.to_thread(debug_editor.drop_table, settings, table, schema_rev))


@router.post("/business/tables/{table}/columns", summary="Add a column to a business table (debug write mode)")
async def add_business_column(table: str, request: Request) -> Any:
    settings = request.app.state.engine.settings
    _require_enabled(settings)
    body = await _body(request)
    return ok(await asyncio.to_thread(
        debug_editor.add_column, settings, table, body.get("column"), body.get("schema_revision")))


@router.patch("/business/tables/{table}/columns/{column}", summary="Rename or alter a business column (debug write mode)")
async def alter_business_column(table: str, column: str, request: Request) -> Any:
    settings = request.app.state.engine.settings
    _require_enabled(settings)
    body = await _body(request)
    return ok(await asyncio.to_thread(
        debug_editor.alter_column, settings, table, column, _change_keys(body), body.get("schema_revision")))


@router.delete("/business/tables/{table}/columns/{column}", summary="Drop a business column (debug write mode)")
async def drop_business_column(table: str, column: str, request: Request) -> Any:
    settings = request.app.state.engine.settings
    _require_enabled(settings)
    schema_rev = request.query_params.get("schema_revision")
    return ok(await asyncio.to_thread(debug_editor.drop_column, settings, table, column, schema_rev))


@router.post("/business/tables/{table}/rows", summary="Insert a business row (debug write mode)")
async def insert_business_row(table: str, request: Request) -> Any:
    settings = request.app.state.engine.settings
    _require_enabled(settings)
    body = await _body(request)
    return ok(await asyncio.to_thread(debug_editor.insert_row, settings, table, body.get("values")))


@router.patch("/business/tables/{table}/rows/{row_id}", summary="Update one business row (debug write mode)")
async def update_business_row(table: str, row_id: str, request: Request) -> Any:
    settings = request.app.state.engine.settings
    _require_enabled(settings)
    body = await _body(request)
    return ok(await asyncio.to_thread(
        debug_editor.update_row, settings, table, row_id, body.get("values"), body.get("revision")))


@router.post("/business/tables/{table}/rows/delete", summary="Delete business rows (debug write mode)")
async def delete_business_rows(table: str, request: Request) -> Any:
    settings = request.app.state.engine.settings
    _require_enabled(settings)
    body = await _body(request)
    return ok(await asyncio.to_thread(debug_editor.delete_rows, settings, table, body.get("rows")))


@router.delete("/business/tables/{table}/rows/{row_id}", summary="Delete one business row (debug write mode)")
async def delete_business_row(table: str, row_id: str, request: Request) -> Any:
    settings = request.app.state.engine.settings
    _require_enabled(settings)
    rows = [{"row_id": row_id, "revision": request.query_params.get("revision")}]
    return ok(await asyncio.to_thread(debug_editor.delete_rows, settings, table, rows))
