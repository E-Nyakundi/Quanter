"""
gui.py
======
Quanter GUI launcher.

Usage
-----
    python gui.py
    python gui.py --broker pepperstone
    python gui.py --broker exness
"""

import sys
import ctypes
from pathlib import Path

from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QApplication

from core.broker_profiles import init_from_argv

# Must be called before GUI imports so broker profile is ready
init_from_argv()

from gui.app import QuanterApp


def main():
    # Fix Windows taskbar icon grouping (important for EXE builds too)
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
        "Quanter.TradingBot.v1"
    )

    app = QApplication(sys.argv)

    # Path to PNG logo
    icon_path = Path(__file__).parent / "assets" / "logo.png"
    icon = QIcon(str(icon_path))

    # Set application-wide icon
    app.setWindowIcon(icon)

    window = QuanterApp()

    # Set window-specific icon (important fallback)
    window.setWindowIcon(icon)

    window.show()

    sys.exit(app.exec())


if __name__ == "__main__":
    main()