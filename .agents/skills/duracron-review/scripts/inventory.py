"""Read-only review inventory. No application imports or network access."""

import argparse
import ast
import json
import subprocess
from pathlib import Path


def git(root, *args):
    try:
        return subprocess.check_output(
            ["git", "--no-optional-locks", "-C", str(root), *args],
            text=True,
            stderr=subprocess.DEVNULL,
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root", type=Path, default=Path(__file__).resolve().parents[4]
    )
    parser.add_argument("--top", type=int, default=10)
    args = parser.parse_args()
    root = args.root.resolve()
    if (
        not (root / "app/engine.py").is_file()
        and (root / "duracron/app/engine.py").is_file()
    ):
        root = root / "duracron"
    if not (root / "app/engine.py").is_file() or args.top < 1:
        parser.error("Expected a DuraCron checkout and positive --top")
    files, functions, errors = [], [], []
    for path in sorted((root / "app").rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        if rel in {"app/testing.py", "app/api/testing_api.py"} or path.is_symlink():
            continue
        try:
            source = path.read_text(encoding="utf-8-sig")
            tree = ast.parse(source, filename=rel)
        except (OSError, SyntaxError, UnicodeError) as exc:
            errors.append({"file": rel, "error": str(exc)})
            continue
        files.append({"file": rel, "lines": len(source.splitlines())})
        for item in ast.walk(tree):
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                functions.append(
                    {
                        "file": rel,
                        "name": item.name,
                        "start": item.lineno,
                        "lines": item.end_lineno - item.lineno + 1,
                    }
                )
    requirements = root.parent / "requirements"
    status = git(root, "status", "--porcelain", "--untracked-files=all")

    def largest(rows):
        return sorted(rows, key=lambda row: -row["lines"])[: args.top]

    print(
        json.dumps(
            {
                "root": str(root),
                "commit": git(root, "rev-parse", "HEAD"),
                "git_status_entries": len(status.splitlines())
                if status is not None
                else None,
                "documents": [p.name for p in sorted(requirements.glob("[0-9]*.md"))]
                if requirements.is_dir()
                else None,
                "migration_files": [
                    p.name for p in sorted((root / "alembic/versions").glob("*.py"))
                ],
                "parsed_app_files": len(files),
                "largest_files": largest(files),
                "longest_functions": largest(functions),
                "parse_errors": errors,
            },
            indent=2,
        )
    )
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
