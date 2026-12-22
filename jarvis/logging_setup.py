"""Logging configuration."""

from __future__ import annotations

import logging
import sys
import threading
import time
from collections import deque
from typing import Any

_RING: deque[dict[str, Any]] = deque(maxlen=500)
_RING_LOCK = threading.Lock()


class RingBufferHandler(logging.Handler):
    """Keep the most recent log lines for the web control panel."""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            message = record.getMessage()
            if record.exc_info:
                message = f"{message}\n{logging.Formatter().formatException(record.exc_info)}"
        except Exception:
            return
        row = {
            "at": time.time(),
            "level": record.levelname,
            "logger": record.name,
            "message": message[:4000],
        }
        with _RING_LOCK:
            _RING.append(row)


def recent_logs(limit: int = 200, level: str | None = None) -> list[dict[str, Any]]:
    """Return recent log records, newest last."""
    wanted = (level or "").upper()
    with _RING_LOCK:
        rows = list(_RING)
    if wanted:
        rows = [row for row in rows if row["level"] == wanted]
    limit = max(1, min(500, int(limit or 200)))
    return rows[-limit:]


def setup_logging(level: str = "INFO") -> None:
    root = logging.getLogger()
    has_ring = any(isinstance(handler, RingBufferHandler) for handler in root.handlers)
    if not has_ring:
        root.addHandler(RingBufferHandler())

    if not root.handlers or not any(
        isinstance(handler, logging.StreamHandler) for handler in root.handlers
    ):
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(
            logging.Formatter(
                fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
                datefmt="%H:%M:%S",
            )
        )
        root.addHandler(handler)
    root.setLevel(getattr(logging, level.upper(), logging.INFO))

    # discord.py is chatty at debug level; keep it at warning unless asked.
    logging.getLogger("discord").setLevel(logging.WARNING)
    logging.getLogger("aiohttp").setLevel(logging.WARNING)
