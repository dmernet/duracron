"""Logging setup for the engine (system / plugin / run / node loggers)."""
from __future__ import annotations

import logging
import sys

_CONFIGURED = False

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"


def setup_logging(level: str = "INFO") -> None:
    global _CONFIGURED
    root = logging.getLogger()
    lvl = getattr(logging, str(level).upper(), logging.INFO)
    if not _CONFIGURED:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(logging.Formatter(LOG_FORMAT))
        root.handlers = [handler]
        root.setLevel(lvl)
        _CONFIGURED = True
    else:
        root.setLevel(lvl)
    # Keep third-party loggers quieter
    for noisy in ("httpx", "httpcore", "uvicorn.access", "sqlalchemy.engine"):
        logging.getLogger(noisy).setLevel(max(lvl, logging.WARNING))


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(f"duracron.{name}")


def kv(fields: dict) -> str:
    parts = []
    for k, v in fields.items():
        if v is None:
            continue
        s = str(v).replace("\n", " ").replace('"', "'")
        parts.append(f'{k}="{s}"')
    return " ".join(parts)


def log_event(logger: logging.Logger, level: int, message: str, **fields) -> None:
    if fields:
        logger.log(level, "%s %s", message, kv(fields))
    else:
        logger.log(level, "%s", message)
