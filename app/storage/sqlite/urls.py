"""File URL policy shared by the Engine, business adapter and migrations."""
from pathlib import Path

from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError


def sqlite_path_from_url(url: str, setting: str = "ENGINE_DATABASE_URL") -> str:
    try:
        parsed = make_url(url)
        path = parsed.database
        if (parsed.drivername in {"sqlite", "sqlite+pysqlite"}
                and not parsed.host and parsed.username is None and parsed.password is None
                and parsed.port is None and path and path != ":memory:"
                and not path.startswith("file:") and not parsed.query):
            return path
    except (ArgumentError, ValueError, TypeError, AttributeError):
        # SQLAlchemy parse errors may contain the original DSN.
        pass
    raise ValueError(f"{setting} requires a local sqlite:/// or sqlite+pysqlite:/// file URL")


def validate_files(engine: str, business: str) -> None:
    a = Path(sqlite_path_from_url(engine)).resolve()
    b = Path(sqlite_path_from_url(business, "ENGINE_BUSINESS_DATABASE_URL")).resolve()
    if a == b or (a.exists() and b.exists() and a.samefile(b)):
        raise ValueError("ENGINE_DATABASE_URL and ENGINE_BUSINESS_DATABASE_URL must use separate files")
