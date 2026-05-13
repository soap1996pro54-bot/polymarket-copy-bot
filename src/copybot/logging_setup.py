"""Centralized logging configuration.

We use the standard ``logging`` module with a single ``copybot`` parent
logger. Sub-modules import a child logger via ``logging.getLogger(__name__)``
so log levels can be tuned per-module if needed.
"""

from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path


def configure_logging(level: str = "INFO", log_file: str | Path | None = None) -> None:
    """Configure root logging for the bot.

    Args:
        level: One of DEBUG / INFO / WARNING / ERROR.
        log_file: If provided, also log to this file with rotation
                  (5 × 5 MB files).
    """
    root = logging.getLogger()
    # Wipe any handlers attached by libraries (e.g. when re-running in tests).
    for h in list(root.handlers):
        root.removeHandler(h)

    root.setLevel(getattr(logging, level.upper(), logging.INFO))

    fmt = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    stream = logging.StreamHandler(sys.stdout)
    stream.setFormatter(fmt)
    root.addHandler(stream)

    if log_file is not None:
        path = Path(log_file)
        path.parent.mkdir(parents=True, exist_ok=True)
        rotating = RotatingFileHandler(
            path, maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8"
        )
        rotating.setFormatter(fmt)
        root.addHandler(rotating)

    # Quiet down noisy 3rd-party libraries.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("urllib3").setLevel(logging.WARNING)
