"""Encrypted secret store (document 06).

Secrets are write-only and encrypted at rest with AES-256-GCM. Plaintext values
exist only during an API write or a single method invocation. The module also
provides reference scanning and deletion-protection helpers.
"""
from __future__ import annotations

import base64
import binascii
import os
import re
from typing import Any, Optional

from sqlalchemy import text

from app.audit import record_audit
from app.core.errors import (
    SECRET_CONFLICT,
    SECRET_IN_USE,
    SECRET_INVALID,
    SECRET_NOT_FOUND,
    EngineError,
)
from app.core.logging import get_logger
from app.core.utils import json_loads, now_ts, ts_to_iso
from app.references import SECRET_NAME_RE, is_valid_secret_name, walk_references
from app.storage.database import DatabaseBackend

logger = get_logger("secrets")

MAX_VALUE_BYTES = 65536


class SecretCrypto:
    """AES-256-GCM encryption with per-write nonces and authenticated names."""

    def __init__(self, key: bytes) -> None:
        assert len(key) == 32
        self.key = key

    def encrypt(self, name: str, revision: int, plaintext: str) -> tuple[bytes, bytes]:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        nonce = os.urandom(12)
        aad = f"{name}|{revision}".encode("utf-8")
        ciphertext = AESGCM(self.key).encrypt(nonce, plaintext.encode("utf-8"), aad)
        return ciphertext, nonce

    def decrypt(self, name: str, revision: int, ciphertext: bytes, nonce: bytes) -> str:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        aad = f"{name}|{revision}".encode("utf-8")
        plaintext = AESGCM(self.key).decrypt(nonce, bytes(ciphertext), aad)
        return plaintext.decode("utf-8")


def _load_key(settings: Any) -> tuple[bytes, str]:
    """Load or generate the 32-byte AES key. Returns (key, key_source)."""
    if settings.secret_key:
        raw = settings.secret_key.strip()
        try:
            if re.fullmatch(r"[0-9a-fA-F]{64}", raw):
                key = bytes.fromhex(raw)
                source = "env"
            else:
                key = base64.b64decode(raw)
                if len(key) != 32:
                    raise ValueError("base64 key must decode to 32 bytes")
                source = "env"
        except (ValueError, binascii.Error) as exc:
            raise ValueError("ENGINE_SECRET_KEY must be 64 hex chars or base64 decoding to 32 bytes") from exc
        if len(key) != 32:
            raise ValueError("ENGINE_SECRET_KEY must decode to exactly 32 bytes")
        return key, source
    path = settings.secret_key_file
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.exists(path):
        with open(path, "rb") as fh:
            key = fh.read()
        if len(key) != 32:
            raise ValueError(f"Secret key file {path} must contain exactly 32 bytes")
        return key, "file"
    key = os.urandom(32)
    # Write in binary mode (os.open on Windows defaults to text mode, which would
    # translate a 0x0A key byte into 0x0D 0x0A and corrupt the key length).
    with open(path, "wb") as fh:
        fh.write(key)
        fh.flush()
        os.fsync(fh.fileno())
    if os.name != "nt":
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    return key, "file"


def _secret_meta(m: dict) -> dict:
    return {
        "name": m["name"],
        "description": m.get("description"),
        "revision": m["revision"],
        "created_by": m.get("created_by"),
        "updated_by": m.get("updated_by"),
        "created_at": ts_to_iso(m.get("created_at")),
        "updated_at": ts_to_iso(m.get("updated_at")),
        "last_used_at": ts_to_iso(m.get("last_used_at")),
    }


class SecretService:
    def __init__(self, db: DatabaseBackend, settings: Any) -> None:
        self.db = db
        self.settings = settings
        self._key, self._key_source = _load_key(settings)
        self._crypto = SecretCrypto(self._key)

    # ------------------------------------------------------------------
    def startup_verify(self) -> None:
        """Decrypt every stored row; raise on any failure (wrong key/corruption)."""
        with self.db.read() as conn:
            rows = conn.execute(text("SELECT name, revision, ciphertext, nonce, key_source FROM secrets")).fetchall()
        distribution: dict[str, int] = {}
        active = self._key_source
        for r in rows:
            m = dict(r._mapping)
            distribution[m.get("key_source", "?")] = distribution.get(m.get("key_source", "?"), 0) + 1
            try:
                self._crypto.decrypt(m["name"], m["revision"], m["ciphertext"], m["nonce"])
            except Exception as exc:  # noqa: BLE001
                raise RuntimeError(
                    f"Secret store verification failed: {len(rows)} row(s) present, active key_source={active},"
                    f" stored sources={distribution}. First failure: {type(exc).__name__}"
                ) from exc
        if rows:
            logger.info(
                "secret store verified: %s row(s), active key_source=%s, stored sources=%s",
                len(rows), active, distribution,
            )

    # ------------------------------------------------------------------
    # internal helpers
    # ------------------------------------------------------------------
    def _get_row(self, conn: Any, name: str) -> Optional[dict]:
        row = conn.execute(text("SELECT * FROM secrets WHERE name=:n"), {"n": name}).fetchone()
        return dict(row._mapping) if row is not None else None

    def _require_row(self, conn: Any, name: str) -> dict:
        row = self._get_row(conn, name)
        if row is None:
            raise EngineError(SECRET_NOT_FOUND, f"Secret not found: {name}", details=[{"name": name}])
        return row

    def resolve(self, name: str) -> tuple[str, int]:
        """Resolve a secret to (plaintext, revision); updates last_used_at."""
        with self.db.read() as conn:
            row = self._require_row(conn, name)
            try:
                value = self._crypto.decrypt(row["name"], row["revision"], row["ciphertext"], row["nonce"])
            except Exception as exc:  # noqa: BLE001
                raise EngineError(SECRET_NOT_FOUND, f"Secret not found: {name}",
                                  details=[{"name": name, "error": type(exc).__name__}])
            revision = int(row["revision"])
        self._mark_used(name)
        return value, revision

    def get_value(self, name: str) -> str:
        """Resolve a secret value (used at method execution / webhook auth time)."""
        value, _revision = self.resolve(name)
        return value

    def secret_exists(self, name: str) -> bool:
        with self.db.read() as conn:
            return self._get_row(conn, name) is not None

    def _mark_used(self, name: str) -> None:
        with self.db.transaction() as conn:
            conn.execute(text("UPDATE secrets SET last_used_at=:now WHERE name=:n"),
                         {"now": now_ts(), "n": name})

    # ------------------------------------------------------------------
    # reference scanning (deletion protection)
    # ------------------------------------------------------------------
    def _validate_name(self, name: Any) -> str:
        if not is_valid_secret_name(name):
            raise EngineError(SECRET_INVALID, "Secret name is invalid",
                              details=[{"field": "name", "name": name}])
        return name

    def _validate_value(self, value: Any) -> str:
        if not isinstance(value, str) or not value:
            raise EngineError(SECRET_INVALID, "Secret value must be a non-empty string",
                              details=[{"field": "value"}])
        if len(value.encode("utf-8")) > MAX_VALUE_BYTES:
            raise EngineError(SECRET_INVALID, "Secret value exceeds 65536 bytes",
                              details=[{"field": "value"}])
        return value

    def _scan_references(self, name: str) -> list[dict]:
        """Return sorted references to a specific secret across engine-managed locations."""
        refs: list[dict] = []
        with self.db.read() as conn:
            tv_rows = conn.execute(text("SELECT task_id, version, definition_json FROM task_versions")).fetchall()
            for r in tv_rows:
                m = dict(r._mapping)
                definition = json_loads(m["definition_json"], {})
                if name in self._method_input_secret_names(definition):
                    refs.append({"resource_type": "task_version",
                                 "resource_id": f"{m['task_id']}@{m['version']}",
                                 "resource_version": m["version"]})
            route_rows = conn.execute(text("SELECT route_id, config_json FROM routes")).fetchall()
            for r in route_rows:
                m = dict(r._mapping)
                config = json_loads(m["config_json"], {}) or {}
                auth = config.get("auth") or {}
                if isinstance(auth, dict) and auth.get("secret_name") == name:
                    refs.append({"resource_type": "route", "resource_id": m["route_id"], "resource_version": None})
            sub_rows = conn.execute(text("SELECT subscription_id, secret_name FROM event_subscriptions")).fetchall()
            for r in sub_rows:
                m = dict(r._mapping)
                if m.get("secret_name") == name:
                    refs.append({"resource_type": "event_subscription",
                                 "resource_id": m["subscription_id"], "resource_version": None})
        refs.sort(key=lambda x: (x["resource_type"], x["resource_id"], x["resource_version"] or ""))
        return refs

    @staticmethod
    def _method_input_secret_names(definition: dict) -> list[str]:
        names: list[str] = []
        for node in definition.get("nodes", []):
            if node.get("node_type") != "method":
                continue
            inputs = (node.get("config") or {}).get("inputs")
            if isinstance(inputs, dict):
                walk_references(
                    inputs,
                    on_secret=lambda _p, n, v: names.append(n) if v and isinstance(n, str) else None,
                    on_artifact=lambda _p, _a, _v: None,
                )
        return names

    # ------------------------------------------------------------------
    # CRUD
    # ------------------------------------------------------------------
    def create_secret(self, body: dict, *, actor: str = "anonymous",
                      request_id: Optional[str] = None) -> dict:
        if not isinstance(body, dict):
            raise EngineError(SECRET_INVALID, "Secret payload must be an object", details=[])
        allowed = {"name", "value", "description"}
        unknown = sorted(set(body.keys()) - allowed)
        if unknown:
            raise EngineError(SECRET_INVALID, f"Unknown secret field(s): {', '.join(unknown)}",
                              details=[{"field": k, "code": "UNKNOWN_FIELD"} for k in unknown])
        name = self._validate_name(body.get("name"))
        value = self._validate_value(body.get("value"))
        description = body.get("description")
        if description is not None and not isinstance(description, str):
            raise EngineError(SECRET_INVALID, "description must be a string", details=[{"field": "description"}])
        now = now_ts()
        with self.db.transaction() as conn:
            if self._get_row(conn, name) is not None:
                raise EngineError(SECRET_CONFLICT, f"Secret already exists: {name}", details=[{"name": name}])
            ciphertext, nonce = self._crypto.encrypt(name, 1, value)
            conn.execute(
                text(
                    "INSERT INTO secrets (name, description, ciphertext, nonce, key_source, revision,"
                    " created_by, updated_by, created_at, updated_at, last_used_at)"
                    " VALUES (:n, :d, :c, :nc, :ks, 1, :actor, :actor, :now, :now, NULL)"
                ),
                {"n": name, "d": description, "c": ciphertext, "nc": nonce, "ks": self._key_source,
                 "actor": actor, "now": now},
            )
            record_audit(conn, actor, request_id, "SECRET_CREATE", "secret", name)
            return _secret_meta(self._require_row(conn, name))

    def list_secrets(self, *, page: int = 1, page_size: int = 20) -> dict:
        with self.db.read() as conn:
            total = conn.execute(text("SELECT COUNT(*) AS c FROM secrets")).fetchone()._mapping["c"]
            rows = conn.execute(
                text("SELECT * FROM secrets ORDER BY name ASC LIMIT :limit OFFSET :offset"),
                {"limit": page_size, "offset": (page - 1) * page_size},
            ).fetchall()
        return {"total": int(total), "page": page, "page_size": page_size,
                "items": [_secret_meta(dict(r._mapping)) for r in rows]}

    def get_secret_meta(self, name: str) -> dict:
        with self.db.read() as conn:
            return _secret_meta(self._require_row(conn, name))

    def update_secret(self, name: str, body: dict, *, actor: str = "anonymous",
                      request_id: Optional[str] = None, if_match: Optional[int] = None) -> dict:
        if not isinstance(body, dict):
            raise EngineError(SECRET_INVALID, "Secret payload must be an object", details=[])
        allowed = {"value", "description"}
        unknown = sorted(set(body.keys()) - allowed)
        if unknown:
            raise EngineError(SECRET_INVALID, f"Unknown secret field(s): {', '.join(unknown)}",
                              details=[{"field": k, "code": "UNKNOWN_FIELD"} for k in unknown])
        if "value" not in body:
            raise EngineError(SECRET_INVALID, "value is required", details=[{"field": "value"}])
        value = self._validate_value(body["value"])
        now = now_ts()
        with self.db.transaction() as conn:
            row = self._require_row(conn, name)
            if if_match is not None and if_match != row["revision"]:
                raise EngineError(
                    "REVISION_CONFLICT", "If-Match revision does not match the current resource revision",
                    details={"resource_type": "secret", "resource_id": name,
                             "expected_revision": if_match, "current_revision": row["revision"]},
                )
            new_revision = int(row["revision"]) + 1
            ciphertext, nonce = self._crypto.encrypt(name, new_revision, value)
            description = body.get("description", row.get("description"))
            conn.execute(
                text(
                    "UPDATE secrets SET ciphertext=:c, nonce=:nc, key_source=:ks, revision=:rev,"
                    " description=:d, updated_by=:actor, updated_at=:now WHERE name=:n"
                ),
                {"c": ciphertext, "nc": nonce, "ks": self._key_source, "rev": new_revision,
                 "d": description, "actor": actor, "now": now, "n": name},
            )
            record_audit(conn, actor, request_id, "SECRET_UPDATE", "secret", name)
            return _secret_meta(self._require_row(conn, name))

    def delete_secret(self, name: str, *, actor: str = "anonymous",
                      request_id: Optional[str] = None, if_match: Optional[int] = None) -> dict:
        with self.db.transaction() as conn:
            row = self._require_row(conn, name)
            if if_match is not None and if_match != row["revision"]:
                raise EngineError(
                    "REVISION_CONFLICT", "If-Match revision does not match the current resource revision",
                    details={"resource_type": "secret", "resource_id": name,
                             "expected_revision": if_match, "current_revision": row["revision"]},
                )
            refs = self._scan_references(name)
            if refs:
                raise EngineError(
                    SECRET_IN_USE, f"Secret {name} is referenced and cannot be deleted",
                    details={"references": refs, "count": len(refs)},
                )
            conn.execute(text("DELETE FROM secrets WHERE name=:n"), {"n": name})
            record_audit(conn, actor, request_id, "SECRET_DELETE", "secret", name)
        return {"name": name, "deleted": True}
