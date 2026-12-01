"""Unified lazy daily-file logging utilities."""

import logging
import os
from datetime import datetime
from typing import Optional

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def get_module_logger(name: str, level: int = logging.DEBUG) -> logging.Logger:
    """Return a configured logger without attaching file handlers eagerly."""
    logger = logging.getLogger(name)
    logger.setLevel(level)
    return logger


def ensure_daily_file_handler(
    logger: logging.Logger,
    prefix: str,
    base_dir: Optional[str] = None,
) -> None:
    """Attach a daily rotating FileHandler to ``logger`` once per process/day."""
    root = base_dir or _PROJECT_ROOT
    log_dir = os.path.join(root, "logs")
    target_path = os.path.abspath(
        os.path.join(log_dir, f"{prefix}_{datetime.now().strftime('%Y%m%d')}.log")
    )

    for handler in list(logger.handlers):
        if isinstance(handler, logging.FileHandler):
            if os.path.abspath(getattr(handler, "baseFilename", "")) == target_path:
                return
            # Rotate to the new day's log file if the process stayed alive past midnight.
            logger.removeHandler(handler)
            handler.close()

    os.makedirs(log_dir, exist_ok=True)
    fh = logging.FileHandler(target_path, mode="a", encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
    logger.addHandler(fh)
