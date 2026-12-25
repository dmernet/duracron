"""Export sealed fixture manifests or compare an upgraded copy before installation."""

import argparse
import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from scripts.review23_catalog import inventory, scan


def export(label, path):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        revisions = db.execute("SELECT version_num FROM alembic_version").fetchall()
        if len(revisions) != 1:
            raise ValueError("Expected one source revision")
        revision = revisions[0][0]
        if (
            Path(str(path) + "-wal").exists()
            and Path(str(path) + "-wal").stat().st_size
        ):
            raise ValueError("Checkpoint the sealed source before export")
    with path.open("rb") as f:
        digest = hashlib.file_digest(f, "sha256").hexdigest()
    return {
        "fixture": label,
        "source_revision": revision,
        "source_sha256": digest,
        "functions": inventory(path),
    }


def compare(source, upgraded, output, code):
    expected = [
        {k: v for k, v in row.items() if k != "manifest_sha256"}
        for row in source["functions"]
        if row["missing_fields"]
    ]
    return {
        "fixture": source["fixture"],
        "pins": source["functions"] == inventory(upgraded),
        "scan": output == expected == scan(upgraded),
        "exit_code": code == int(bool(expected)),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sources", nargs="+", metavar="LABEL=PATH")
    parser.add_argument(
        "--compare", nargs=4, metavar=("INVENTORY", "UPGRADED", "STDOUT", "EXIT")
    )
    args = parser.parse_args()
    rows = []
    for item in sorted(args.sources):
        label, path = item.split("=", 1)
        if not label or any(row["fixture"] == label for row in rows):
            parser.error("Expected unique fixture labels")
        rows.append(export(label, Path(path)))
    if args.compare:
        old, copy, stdout, code = args.compare
        if len(rows) != 1:
            parser.error("Compare one fixture at a time")
        report = compare(
            rows[0], Path(copy), json.loads(Path(stdout).read_text()), int(code)
        )
        report["source"] = [
            r
            for r in json.loads(Path(old).read_text())
            if r["fixture"] == rows[0]["fixture"]
        ] == rows
        print(json.dumps(report))
        return int(not all(report.values()))
    print(json.dumps(sorted(rows, key=lambda row: row["fixture"]), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
