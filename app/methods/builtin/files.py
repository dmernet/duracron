"""Run-local operations using directory descriptors for traversal."""

import asyncio
import ctypes
import os
import secrets
import stat
import sys
from contextlib import contextmanager
from datetime import datetime, timezone

from app.methods.base import BaseMethod, MethodBusinessError
from .core_methods import _run_dir, _safe_relative


@contextmanager
def parent(base, path):
    _safe_relative(path, base)
    parts = path.split("/")
    if any(p in ("", ".", "..") or p.startswith(".duracron") for p in parts):
        raise MethodBusinessError("FILE_PATH_INVALID", "Invalid path")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(base, flags)
    try:
        for p in parts[:-1]:
            child = os.open(p, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd, parts[-1]
    finally:
        os.close(fd)


def info(fd, name, path):
    s = os.stat(name, dir_fd=fd, follow_symlinks=False)
    if not stat.S_ISREG(s.st_mode) or s.st_nlink != 1:
        raise MethodBusinessError("FILE_PATH_INVALID", "Expected regular file")
    return dict(
        path=path,
        size_bytes=s.st_size,
        modified_at=datetime.fromtimestamp(s.st_mtime, timezone.utc).isoformat(),
    )


def move(src, name, dst, target):
    lib = ctypes.CDLL(None, use_errno=True)
    fn = getattr(lib, "renameatx_np" if sys.platform == "darwin" else "renameat2", None)
    if not fn or fn(src, os.fsencode(name), dst, os.fsencode(target), 4 if sys.platform == "darwin" else 1):
        raise MethodBusinessError("FILE_WRITE_FAILED", "Atomic move failed")


class FileAction(BaseMethod):
    version = "1.0.0"
    timeout = 60
    output_schema = {"type": "object"}

    def __init__(self, settings, op):
        self.settings, self.op = settings, op
        self.method_id = "core.file_" + op
        self.name = self.description = "File " + op
        self.side_effect = op in ("move", "copy", "delete")
        self.idempotency = "none" if self.side_effect else "execution_id"
        req = [] if op == "list" else ["source", "destination"] if op in ("move", "copy") else ["path"]
        props = {k: {"type": "string"} for k in req}
        if op == "list":
            props.update(
                directory={"type": "string"},
                after={"type": "string"},
                limit={"type": "integer", "minimum": 1, "maximum": 500},
            )
        if op == "delete":
            props["missing_ok"] = {"type": "boolean"}
        self.input_schema = dict(type="object", required=req, properties=props, additionalProperties=False)

    async def execute(self, context, inputs):
        try:
            if context.node_test_request_id:
                return await context.work_scope.run_test_file(self.run, context, inputs)
            return await self._execute_run(context, inputs)
        except OSError as exc:
            raise MethodBusinessError(
                "FILE_WRITE_FAILED" if self.side_effect else "FILE_PATH_INVALID", "File operation failed"
            ) from exc

    async def _execute_run(self, context, inputs):
        scope = context.work_scope.acquire()

        def run():
            try:
                return self.run(context, inputs)
            finally:
                scope.release()

        try:
            future = asyncio.get_running_loop().run_in_executor(None, run)
        except BaseException:
            scope.release()
            raise
        return await asyncio.shield(future)

    def run(self, ctx, d):
        base = _run_dir(self.settings, ctx)
        if self.op == "list":
            directory = d.get("directory", "")
            prefix = directory + "/" if directory else ""
            with parent(base, prefix + "placeholder") as (fd, _):
                items = []
                for name in sorted(os.listdir(fd)):
                    if name <= d.get("after", "") or name.startswith(".duracron"):
                        continue
                    try:
                        items.append(info(fd, name, prefix + name))
                    except MethodBusinessError:
                        continue
                    if len(items) > d.get("limit", 100):
                        return dict(items=items[:-1], next_after=os.path.basename(items[-2]["path"]))
                return dict(items=items, next_after=None)
        path = d.get("path") or d.get("source")
        with parent(base, path) as (src, name):
            try:
                meta = info(src, name, path)
            except FileNotFoundError:
                if self.op == "exists":
                    return {"exists": False}
                if self.op == "delete" and d.get("missing_ok"):
                    return {"deleted": False}
                raise MethodBusinessError("FILE_PATH_INVALID", "Missing file")
            if self.op == "exists":
                return {"exists": True}
            if self.op == "info":
                return meta
            if self.op == "delete":
                os.unlink(name, dir_fd=src)
                return {"deleted": True}
            with parent(base, d["destination"]) as (dst, target):
                if self.op == "move":
                    move(src, name, dst, target)
                else:
                    tmp = ".duracron-" + secrets.token_hex(16)
                    with os.fdopen(
                        os.open(name, os.O_NOFOLLOW | os.O_RDONLY | os.O_NONBLOCK, dir_fd=src), "rb"
                    ) as f:
                        out = os.open(tmp, os.O_WRONLY | os.O_EXCL | os.O_CREAT, 0o600, dir_fd=dst)
                        try:
                            with os.fdopen(out, "wb") as g:
                                while chunk := f.read(65536):
                                    ctx.raise_if_cancelled()
                                    g.write(chunk)
                            os.link(tmp, target, src_dir_fd=dst, dst_dir_fd=dst, follow_symlinks=False)
                        finally:
                            os.unlink(tmp, dir_fd=dst)
                return dict(path=d["destination"], size_bytes=meta["size_bytes"])
