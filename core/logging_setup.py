"""
core/logging_setup.py
=====================
Centralised logging configuration.
Call setup_logging() once at startup. All modules use
logging.getLogger(__name__) after that.

Console output
--------------
On Windows, if the process was launched without a console (pythonw.exe /
double-click / shortcut), this module allocates a new console window via
the Win32 API so that log output is always visible.  On Linux/macOS the
StreamHandler writes to stdout as normal.
"""

import logging
import os
import sys
from datetime import datetime, timezone, timedelta

NAIROBI_TZ = timezone(timedelta(hours=3))


def _ensure_console() -> None:
    """
    On Windows: if there is no console attached (e.g. launched via
    pythonw.exe or a shortcut), allocate one so StreamHandler output
    is visible.  No-op on non-Windows or if a console already exists.
    """
    if sys.platform != "win32":
        return
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        # GetConsoleWindow() returns NULL when no console is attached
        if kernel32.GetConsoleWindow() == 0:
            kernel32.AllocConsole()
            # Re-open the standard streams to point at the new console
            sys.stdout = open("CONOUT$", "w", encoding="utf-8")
            sys.stderr = open("CONOUT$", "w", encoding="utf-8")
            sys.stdin  = open("CONIN$",  "r", encoding="utf-8")
    except Exception:
        pass   # never crash the app because of logging setup


def setup_logging(log_to_file: bool = True, log_dir: str = "logs") -> None:
    """
    Configure root logger with a console handler AND a daily file handler.

    Args:
        log_to_file: If True (default), also writes logs to a dated file
                     in log_dir.  Pass False to suppress file output.
        log_dir:     Directory for log files (created if missing).
    """
    # Make sure a console window exists before creating the StreamHandler
    _ensure_console()

    fmt     = "%(asctime)s | %(levelname)-8s | %(name)-28s | %(message)s"
    datefmt = "%Y-%m-%d %H:%M:%S"

    # ── Console handler ───────────────────────────────────────────────────────
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(logging.Formatter(fmt, datefmt=datefmt))
    handlers: list = [console_handler]

    # ── File handler (always on by default) ───────────────────────────────────
    if log_to_file:
        os.makedirs(log_dir, exist_ok=True)
        date_str     = datetime.now(NAIROBI_TZ).strftime("%Y%m%d")
        log_path     = os.path.join(log_dir, f"quanter_{date_str}.log")
        file_handler = logging.FileHandler(log_path, encoding="utf-8")
        file_handler.setFormatter(logging.Formatter(fmt, datefmt=datefmt))
        handlers.append(file_handler)

    logging.basicConfig(
        level=logging.INFO,
        format=fmt,
        datefmt=datefmt,
        handlers=handlers,
        force=True,   # override any prior basicConfig calls
    )

    logging.getLogger(__name__).info(
        "Logging initialised — console%s",
        f" + file ({log_path})" if log_to_file else " only",
    )
