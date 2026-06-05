"""
core/logging_setup.py
=====================
Centralised logging configuration.
Call setup_logging() once at startup. All modules use
logging.getLogger(__name__) after that.
"""

import logging
import os
from datetime import datetime, timezone, timedelta

NAIROBI_TZ = timezone(timedelta(hours=3))


def setup_logging(log_to_file: bool = False, log_dir: str = "logs") -> None:
    """
    Configure root logger with console handler.
    Optionally adds a rotating file handler.

    Args:
        log_to_file: If True, also writes logs to a dated file in log_dir.
        log_dir:     Directory for log files (created if missing).
    """
    fmt = "%(asctime)s | %(levelname)-8s | %(name)-28s | %(message)s"
    datefmt = "%Y-%m-%d %H:%M:%S"

    handlers = [logging.StreamHandler()]

    if log_to_file:
        os.makedirs(log_dir, exist_ok=True)
        date_str  = datetime.now(NAIROBI_TZ).strftime("%Y%m%d")
        log_path  = os.path.join(log_dir, f"ict_smc_{date_str}.log")
        file_handler = logging.FileHandler(log_path, encoding="utf-8")
        file_handler.setFormatter(logging.Formatter(fmt, datefmt=datefmt))
        handlers.append(file_handler)

    logging.basicConfig(
        level=logging.INFO,
        format=fmt,
        datefmt=datefmt,
        handlers=handlers,
    )