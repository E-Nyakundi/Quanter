"""
gui.py
======
Quanter GUI launcher.

Usage
-----
    python gui.py                       # auto-detect / last-used broker
    python gui.py --broker pepperstone  # start pinned to Pepperstone
    python gui.py --broker exness       # start pinned to Exness

Run two instances simultaneously on the same machine:
    python gui.py --broker pepperstone
    python gui.py --broker exness

Each instance connects to its own MT5 terminal and writes to a separate
session log (session_log_pepperstone.jsonl / session_log_exness.jsonl).
"""

from core.broker_profiles import init_from_argv
# Must be called before QuanterApp is imported so the active profile is set
# before the GUI reads it during __init__.
init_from_argv()

from gui.app import QuanterApp

if __name__ == "__main__":
    QuanterApp().mainloop()
