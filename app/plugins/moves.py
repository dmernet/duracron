"""Recoverable same-volume renames. Callers hold the package guard before preparing."""
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import shutil
import uuid

from sqlalchemy import text
from app.core.errors import EngineError, INVALID_STATE, PLUGIN_VERSION_EXISTS


def _identity(path):
    stat = path.stat()
    return f"{stat.st_dev}:{stat.st_ino}"


def _hashes(root):
    result = {}
    for path in root.rglob("*"):
        if path.is_symlink():
            raise EngineError(INVALID_STATE, "Unexpected package symlink")
        if path.is_file():
            with path.open("rb") as handle:
                result[str(path.relative_to(root))] = hashlib.file_digest(handle, "sha256").hexdigest()
    return result


class PackageMoves:
    def __init__(self, db, directory):
        self.db = db
        self.root = Path(directory).resolve()

    def _path(self, name):
        path = self.root / name
        if path.resolve() != path or not path.is_relative_to(self.root) or len(path.relative_to(self.root).parts) < 2:
            raise EngineError(INVALID_STATE, "Unexpected package path")
        return path

    @contextmanager
    def writer(self, source=None, destination=None, manifest_digest=""):
        if source is None:
            with self.db.transaction() as conn:
                yield conn
            return
        src = self._path(Path(source).absolute())
        dst = self._path(Path(destination).absolute())
        if dst.exists():
            raise EngineError(PLUGIN_VERSION_EXISTS, "Package destination already exists")
        dst.parent.mkdir(parents=True, exist_ok=True)
        move = dict(operation_id=uuid.uuid4().hex, source=str(src.relative_to(self.root)),
                    destination=str(dst.relative_to(self.root)), identity=_identity(src),
                    hashes_json=json.dumps(_hashes(src), sort_keys=True),
                    manifest_digest=manifest_digest or "")
        with self.db.transaction() as conn:
            conn.execute(text("INSERT INTO package_moves(operation_id,source,destination,identity,hashes_json,manifest_digest)"
                              " VALUES(:operation_id,:source,:destination,:identity,:hashes_json,:manifest_digest)"), move)
        try:
            with self.db.transaction() as conn:
                yield conn
                if dst.exists() or dst.is_symlink() or _identity(src) != move["identity"]:
                    raise EngineError(INVALID_STATE, "Package changed during publication")
                src.rename(dst)
                conn.execute(text("UPDATE package_moves SET committed=1 WHERE operation_id=:operation_id"), move)
        finally:
            # COMMIT can fail after durable publication. Consult a new connection.
            self.reconcile(move["operation_id"])

    def reconcile(self, operation_id=None):
        with self.db.read() as conn:
            rows = conn.execute(text("SELECT * FROM package_moves WHERE :id IS NULL OR operation_id=:id"),
                                {"id": operation_id}).mappings().all()
        for row in rows:
            src, dst = self._path(row["source"]), self._path(row["destination"])
            target, other = (dst, src) if row["committed"] else (src, dst)
            private = target.relative_to(self.root).parts[0] in (".tmp", ".trash")
            if other.exists() and _identity(other) == row["identity"]:
                if target.exists() or _hashes(other) != json.loads(row["hashes_json"]):
                    raise EngineError(INVALID_STATE, "Package move needs manual reconciliation")
                target.parent.mkdir(parents=True, exist_ok=True)
                other.rename(target)
            if target.exists():
                if _identity(target) != row["identity"] or _hashes(target) != json.loads(row["hashes_json"]):
                    raise EngineError(INVALID_STATE, "Package identity mismatch")
                if private:
                    shutil.rmtree(target)
            elif not private:
                raise EngineError(INVALID_STATE, "Package missing during reconciliation")
            with self.db.transaction() as conn:
                conn.execute(text("DELETE FROM package_moves WHERE operation_id=:operation_id"), row)
