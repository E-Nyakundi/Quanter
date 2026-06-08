"""
__main__.py
===========
Allows the package to be run as:
    python -m Quanter
"""

# Allocate a console window immediately (Windows only) so log output
# is visible even when launched via double-click or a shortcut.
from core.logging_setup import _ensure_console
_ensure_console()

from main import main

main()
