"""Versioned, independently readable snapshots. No delta chain on recovery."""
import base64
import zlib

from sqlalchemy import text

from app.core.utils import json_dumps, json_loads

_CODEC = "$duracron.zlib.v1"


def encode(state, threshold):
    raw = json_dumps(state)
    if threshold <= 0 or len(raw) < threshold // 4:
        return raw
    data = raw.encode()
    if len(data) >= threshold:
        compressed = base64.b64encode(zlib.compress(data, level=1)).decode()
        if len(compressed) + 32 < len(data):
            return json_dumps({_CODEC: compressed})
    return raw


def decode(raw):
    value = json_loads(raw)
    # Read a single-field zlib envelope independently of its producer namespace.
    if isinstance(value, dict) and len(value) == 1 and next(iter(value)).endswith(".zlib.v1"):
        try:
            value = json_loads(zlib.decompress(base64.b64decode(next(iter(value.values())), validate=True)))
        except (ValueError, TypeError, zlib.error):
            return None
    return value if isinstance(value, dict) else None


def save(conn, run_id, state, now, settings):
    previous = conn.execute(text(
        "SELECT checkpoint_version, execution_state_json FROM execution_checkpoints "
        "WHERE run_id=:rid ORDER BY checkpoint_version DESC LIMIT 1"
    ), {"rid": run_id}).first()
    raw = encode(state, settings.checkpoint_compress_bytes)
    if previous and previous.execution_state_json == raw:
        return previous.checkpoint_version
    version = previous.checkpoint_version + 1 if previous else 1
    conn.execute(text(
        "INSERT INTO execution_checkpoints (run_id, checkpoint_version, execution_state_json, created_at) "
        "VALUES (:rid, :v, :state, :now)"
    ), {"rid": run_id, "v": version, "state": raw, "now": now})
    keep = settings.checkpoint_keep
    if 0 < keep < version:
        conn.execute(text(
            "DELETE FROM execution_checkpoints WHERE run_id=:rid AND checkpoint_version<=:old"
        ), {"rid": run_id, "old": version - keep})
    return version
