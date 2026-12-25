"""Version-scoped, explicitly declared plugin files."""

import hashlib
import json
import os
import re
import stat
from urllib.parse import urlsplit

from fastapi import APIRouter, Request
from starlette.responses import Response

from app.core.errors import EngineError

router = APIRouter()
MIME = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
    "gif": "image/gif",
    "ico": "image/x-icon",
    "css": "text/css",
    "woff2": "font/woff2",
    "js": "text/javascript",
    "svg": "image/svg+xml",
}
LIMIT = 5 * 1024 * 1024


def origin(base):
    if not base:
        return ""
    u = urlsplit(base)
    if (
        not u.hostname
        or u.username is not None
        or u.query
        or u.fragment
        or (
            u.scheme != "https"
            and not (u.scheme == "http" and u.hostname in ("localhost", "127.0.0.1", "::1"))
        )
        or not re.fullmatch(r"[a-zA-Z0-9._~/-]*", u.path)
        or ".." in u.path.split("/")
    ):
        raise ValueError("Invalid public base URL")
    return u.scheme + "://" + u.netloc


def index_assets(names, read, settings):
    def check(ok):
        if not ok:
            raise EngineError("PLUGIN_MANIFEST_INVALID", "Invalid public asset declaration")

    check(isinstance(names, list) and len(names) <= 128)
    seen, index = set(), {}
    for name in names:
        check(isinstance(name, str) and name.lower() not in seen)
        seen.add(name.lower())
        check(all(re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9._-]*", part) for part in name.split("/")))
        ext = name.split(".")[-1].lower()
        check("." in name and ext in MIME)
        if ext in ("js", "svg"):
            check(
                settings.asset_active_content
                and settings.asset_base_url
                and settings.public_base_url
                and origin(settings.asset_base_url) != origin(settings.public_base_url)
            )
        data = read("public/" + name)
        check(data is not None and len(data) <= LIMIT)
        index[name] = dict(
            size_bytes=len(data), sha256=hashlib.sha256(data).hexdigest(), content_type=MIME[ext]
        )
    return index


class AssetURLs:
    def __init__(self, settings, ref, index):
        base = (settings.asset_base_url or settings.public_base_url).rstrip("/")
        self.prefix = f"{base}/assets/{ref.plugin_id}/{ref.plugin_version}/"
        self.index = index

    def url(self, name):
        if name not in self.index:
            raise EngineError("ASSET_NOT_DECLARED", "Unknown asset")
        return self.prefix + name


def read_verified(root, name, entry):
    flags = os.O_RDONLY | os.O_NOFOLLOW
    fd = os.open(root, flags | os.O_DIRECTORY)
    try:
        parts = name.split("/")
        for part in ["public", *parts[:-1]]:
            new = os.open(part, flags | os.O_DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = new
        with os.fdopen(os.open(parts[-1], flags | os.O_NONBLOCK, dir_fd=fd), "rb") as f:
            info = os.fstat(f.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size != entry["size_bytes"]:
                raise ValueError()
            data = f.read(LIMIT + 1)
            if hashlib.sha256(data).hexdigest() != entry["sha256"]:
                raise ValueError()
            return data
    finally:
        os.close(fd)


@router.get("/assets/{plugin_id}/{version}/{path:path}")
@router.head("/assets/{plugin_id}/{version}/{path:path}", include_in_schema=False)
def serve_asset(request: Request, plugin_id: str, version: str, path: str):
    engine = request.app.state.engine
    manager = engine.plugin_manager
    try:
        if b"%" in request.scope.get("raw_path", b""):
            raise ValueError()
        row = manager._get_version_row(plugin_id, version)
        if row["status"] != "enabled":
            raise ValueError()
        index = json.loads(row["manifest_json"]).get("_asset_index", {})
        entry = index[path]
        name = next(n for n in index if n == path)
        settings = engine.settings
        if entry["content_type"] in ("image/svg+xml", "text/javascript"):
            if (
                not settings.asset_active_content
                or origin(settings.asset_base_url) != str(request.base_url).rstrip("/")
                or not settings.asset_base_url
            ):
                raise ValueError()
        root = manager.resolve_install_path(plugin_id, version, row["install_path"])
        if not root:
            raise ValueError()
        data = read_verified(root, name, entry)
    except (KeyError, EngineError, OSError, ValueError):
        return Response(status_code=404)
    etag = '"' + entry["sha256"] + '"'
    headers = {
        "ETag": etag,
        "Cache-Control": "public, max-age=0, must-revalidate",
        "X-Content-Type-Options": "nosniff",
        "Content-Type": entry["content_type"],
    }
    if entry["content_type"] == "font/woff2" and settings.public_base_url:
        headers["Access-Control-Allow-Origin"] = origin(settings.public_base_url)
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    headers["Content-Length"] = str(len(data))
    return Response(data if request.method == "GET" else b"", headers=headers)
