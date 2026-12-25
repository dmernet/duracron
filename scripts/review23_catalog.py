"""Read-only provider inventory and legacy descriptor scan."""

import hashlib
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from app.core.config import Settings
from app.functions.registry import missing_fields


def inventory(path):
    seen = set()
    rows = []
    with closing(
        sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)
    ) as conn:
        conn.execute("PRAGMA query_only=ON")
        for pid, pv, raw in conn.execute(
            "SELECT plugin_id,version,manifest_json FROM plugin_versions"
        ):
            exports = json.loads(raw).get("functions", [])
            if not isinstance(exports, list):
                raise ValueError("Invalid exports")
            for f in exports:
                key = (pid, pv, f["function_id"], f["version"])
                if key in seen or not all(isinstance(v, str) and v for v in key):
                    raise ValueError("Duplicate or invalid function identity")
                seen.add(key)
                rows.append(
                    (
                        key,
                        {
                            "provider_id": pid,
                            "provider_version": pv,
                            "function_id": key[2],
                            "version": key[3],
                            "missing_fields": missing_fields(f),
                            "manifest_sha256": hashlib.sha256(raw.encode()).hexdigest(),
                        },
                    )
                )
    return [row for _, row in sorted(rows)]


def scan(path):
    return [
        {k: v for k, v in row.items() if k != "manifest_sha256"}
        for row in inventory(path)
        if row["missing_fields"]
    ]


def main():
    try:
        gaps = scan(Settings.from_env().engine_db_path)
        print(json.dumps(gaps))
        return int(bool(gaps))
    except Exception as exc:
        print(f"Catalog scan failed: {type(exc).__name__}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
