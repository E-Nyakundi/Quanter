"""
gui/components/broker_switcher.py
==================================
BrokerSwitcherPanel — Tkinter widget for selecting the active MT5 broker.

Use as a floating Toplevel (most common) or embed in a sidebar frame.

    from gui.components.broker_switcher import open_broker_switcher
    open_broker_switcher(parent=self, on_change=my_callback)

After Apply & Save:
  - active_broker is written to core/broker_paths.json
  - On next launch the saved broker is restored automatically
  - symbol suffix is applied to every MT5 data fetch and order

INTEGRATION NOTES
-----------------
MT5DataProvider already calls active_profile().resolve_symbol() before every
copy_rates_from_pos() call — so once you hit Apply & Save and restart the live
session, data will flow using the correct broker symbol (e.g. XAUUSDm).
"""

import os
import tkinter as tk
from tkinter import filedialog
from typing import Callable, Optional

from core.broker_profiles import (
    BROKER_PROFILES,
    BrokerProfile,
    active_profile,
    active_key,
    set_active,
    save_overrides,
)

# ── Colours (matches Quanter dark theme) ──────────────────────────────────────
_C = {
    "BG":     "#0F0F14",
    "BG2":    "#16161E",
    "BG3":    "#1E1E2A",
    "BORDER": "#2A2A3C",
    "TEXT":   "#E0E0F0",
    "TEXT2":  "#7A7A9A",
    "ACCENT": "#6C8EF5",
    "GREEN":  "#4CAF7D",
    "RED":    "#F05050",
    "YELLOW": "#E8C84A",
}

FT  = ("Consolas", 11, "bold")
FL  = ("Consolas",  9)
FS  = ("Consolas",  8)
FB  = ("Consolas",  9, "bold")
FM  = ("Consolas", 10, "bold")


class BrokerSwitcherPanel(tk.Frame):
    """
    Embeddable panel.

    Parameters
    ----------
    master    : Tk parent widget
    on_change : optional callback(profile: BrokerProfile) fired after Apply & Save
    """

    def __init__(self, master, on_change: Optional[Callable] = None, **kw):
        super().__init__(master, bg=_C["BG2"], **kw)
        self._on_change    = on_change
        self._selected     = tk.StringVar(value=active_key())
        self._path_vars:   dict = {}
        self._suffix_vars: dict = {}
        self._build()

    # ── Build ─────────────────────────────────────────────────────────────────

    def _build(self):
        # Title
        hdr = tk.Frame(self, bg=_C["BG2"])
        hdr.pack(fill="x", padx=12, pady=(12, 4))
        tk.Label(hdr, text="MT5 BROKER", font=FT,
                 bg=_C["BG2"], fg=_C["ACCENT"]).pack(side="left")
        tk.Label(hdr, text="  select terminal + symbol suffix", font=FS,
                 bg=_C["BG2"], fg=_C["TEXT2"]).pack(side="left", pady=(2,0))

        tk.Frame(self, bg=_C["BORDER"], height=1).pack(fill="x", padx=12, pady=4)

        # Broker list
        self._radio_frame = tk.Frame(self, bg=_C["BG2"])
        self._radio_frame.pack(fill="x", padx=12, pady=2)
        self._rebuild_radios()

        tk.Frame(self, bg=_C["BORDER"], height=1).pack(fill="x", padx=12, pady=8)

        # Detail editor
        self._detail_frame = tk.Frame(self, bg=_C["BG2"])
        self._detail_frame.pack(fill="x", padx=12, pady=(0, 6))
        self._refresh_detail()

        # Status / apply row
        tk.Frame(self, bg=_C["BORDER"], height=1).pack(fill="x", padx=12, pady=4)
        btn_row = tk.Frame(self, bg=_C["BG2"])
        btn_row.pack(fill="x", padx=12, pady=(4, 14))

        tk.Button(
            btn_row, text="✔  APPLY & SAVE",
            font=FB, bg=_C["ACCENT"], fg=_C["BG"],
            relief="flat", cursor="hand2", padx=12, pady=5,
            command=self._apply,
        ).pack(side="left")

        self._status_lbl = tk.Label(btn_row, text="", font=FS,
                                    bg=_C["BG2"], fg=_C["GREEN"])
        self._status_lbl.pack(side="left", padx=(12, 0))

    def _rebuild_radios(self):
        for w in self._radio_frame.winfo_children():
            w.destroy()
        cur = active_key()
        for key, profile in BROKER_PROFILES.items():
            row = tk.Frame(self._radio_frame, bg=_C["BG2"])
            row.pack(fill="x", pady=3)

            rb = tk.Radiobutton(
                row, variable=self._selected, value=key,
                text=f"  {profile.name}",
                font=FL, bg=_C["BG2"], fg=_C["TEXT"],
                selectcolor=_C["BG3"],
                activebackground=_C["BG2"], activeforeground=_C["TEXT"],
                command=self._refresh_detail,
            )
            rb.pack(side="left")

            tk.Label(row, text="●", font=("Consolas", 9),
                     bg=_C["BG2"], fg=profile.color).pack(side="left", padx=(4,0))

            tk.Label(row, text=profile.description, font=FS,
                     bg=_C["BG2"], fg=_C["TEXT2"]).pack(side="left", padx=(8,0))

            if key == cur:
                tk.Label(row, text=" ACTIVE ", font=FS,
                         bg=_C["GREEN"], fg=_C["BG"],
                         padx=4).pack(side="right", padx=(0,4))

    # ── Detail editor ─────────────────────────────────────────────────────────

    def _refresh_detail(self, *_):
        for w in self._detail_frame.winfo_children():
            w.destroy()

        key     = self._selected.get()
        profile = BROKER_PROFILES[key]

        if key not in self._path_vars:
            self._path_vars[key]   = tk.StringVar(value=profile.terminal_path or "")
        if key not in self._suffix_vars:
            self._suffix_vars[key] = tk.StringVar(value=profile.symbol_suffix)

        path_var   = self._path_vars[key]
        suffix_var = self._suffix_vars[key]

        # ── Terminal path row ─────────────────────────────────────────────────
        pr = tk.Frame(self._detail_frame, bg=_C["BG2"])
        pr.pack(fill="x", pady=(4, 3))

        tk.Label(pr, text="terminal64.exe:", font=FS,
                 bg=_C["BG2"], fg=_C["TEXT2"], width=18, anchor="w").pack(side="left")

        tk.Entry(pr, textvariable=path_var, font=FS,
                 bg=_C["BG3"], fg=_C["TEXT"], insertbackground=_C["TEXT"],
                 relief="flat", width=40).pack(side="left", padx=(4,4))

        tk.Button(pr, text="Browse…", font=FS,
                  bg=_C["BORDER"], fg=_C["TEXT"],
                  relief="flat", cursor="hand2", padx=6,
                  command=lambda pv=path_var: self._browse(pv)).pack(side="left")

        tk.Label(pr, text="(blank = auto-detect)", font=FS,
                 bg=_C["BG2"], fg=_C["TEXT2"]).pack(side="left", padx=(8,0))

        # ── Symbol suffix row ─────────────────────────────────────────────────
        sr = tk.Frame(self._detail_frame, bg=_C["BG2"])
        sr.pack(fill="x", pady=3)

        tk.Label(sr, text="symbol suffix:", font=FS,
                 bg=_C["BG2"], fg=_C["TEXT2"], width=18, anchor="w").pack(side="left")

        tk.Entry(sr, textvariable=suffix_var, font=FM,
                 bg=_C["BG3"], fg=profile.color,
                 insertbackground=_C["TEXT"],
                 relief="flat", width=5).pack(side="left", padx=(4,12))

        # Live preview label
        preview = tk.Label(sr, font=FS, bg=_C["BG2"], fg=_C["TEXT2"])
        preview.pack(side="left")

        def _update(*_):
            sfx = suffix_var.get()
            syms = ["XAUUSD", "EURUSD", "GBPUSD"]
            resolved = "   ".join(f"{s}→{s}{sfx}" for s in syms)
            preview.config(text=resolved)

        suffix_var.trace_add("write", _update)
        _update()

        # ── Important note about restart ──────────────────────────────────────
        note = tk.Label(
            self._detail_frame,
            text="⚠  Stop and restart the live session after switching broker.",
            font=FS, bg=_C["BG2"], fg=_C["YELLOW"],
        )
        note.pack(anchor="w", pady=(6, 0))

    # ── Apply / save ──────────────────────────────────────────────────────────

    def _apply(self):
        import os
        key     = self._selected.get()
        profile = BROKER_PROFILES[key]

        # Write edits back into the live profile object
        raw_path = self._path_vars.get(key, tk.StringVar()).get().strip()

        # Validate path if one is given
        if raw_path and not os.path.isfile(raw_path):
            self._status_lbl.config(
                text=f"Path not found — leave blank for auto-detect",
                fg=_C["RED"],
            )
            self.after(6000, lambda: self._status_lbl.config(text=""))
            return

        profile.terminal_path = raw_path or None
        profile.symbol_suffix = self._suffix_vars.get(key, tk.StringVar()).get()

        # Set active and persist EVERYTHING (including active_broker key)
        set_active(key)
        save_overrides()

        # Refresh ACTIVE badges
        self._rebuild_radios()

        resolved = profile.resolve_symbol("XAUUSD")
        path_note = profile.terminal_path or "(auto-detect)"
        self._status_lbl.config(
            text=f"Saved  ·  {profile.name}  ·  XAUUSD → {resolved}  ·  {path_note}",
            fg=_C["GREEN"],
        )
        self.after(6000, lambda: self._status_lbl.config(text=""))

        if self._on_change:
            self._on_change(profile)

    def _browse(self, path_var: tk.StringVar):
        path = filedialog.askopenfilename(
            title     = "Select terminal64.exe",
            filetypes = [("MT5 terminal", "terminal64.exe"), ("All files", "*.*")],
            initialdir= "C:/Program Files",
        )
        if path:
            path_var.set(path)


# ─────────────────────────────────────────────────────────────────────────────
#  Floating window helper
# ─────────────────────────────────────────────────────────────────────────────

def open_broker_switcher(
    parent=None,
    on_change: Optional[Callable] = None,
) -> tk.Toplevel:
    """Open the broker switcher as a floating window."""
    win = tk.Toplevel(parent)
    win.title("Quanter — MT5 Broker Switcher")
    win.resizable(False, False)
    win.configure(bg=_C["BG"])

    bar = tk.Frame(win, bg=_C["BG3"])
    bar.pack(fill="x")
    tk.Label(bar, text="  ⚙  MT5 BROKER SWITCHER", font=FT,
             bg=_C["BG3"], fg=_C["ACCENT"]).pack(side="left", padx=10, pady=8)

    BrokerSwitcherPanel(win, on_change=on_change).pack(fill="both", expand=True)

    win.update_idletasks()
    w, h = win.winfo_width(), win.winfo_height()
    if parent:
        px = parent.winfo_rootx() + parent.winfo_width()  // 2 - w // 2
        py = parent.winfo_rooty() + parent.winfo_height() // 2 - h // 2
    else:
        px = (win.winfo_screenwidth()  - w) // 2
        py = (win.winfo_screenheight() - h) // 2
    win.geometry(f"+{px}+{py}")
    win.lift()
    win.focus_force()
    return win


# ─────────────────────────────────────────────────────────────────────────────
#  Standalone preview
# ─────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    import sys
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

    root = tk.Tk()
    root.title("Broker Switcher preview")
    root.configure(bg="#0F0F14")
    root.resizable(False, False)

    def _cb(profile):
        print(f"Selected: {profile.name}  |  XAUUSD → {profile.resolve_symbol('XAUUSD')}")

    BrokerSwitcherPanel(root, on_change=_cb).pack(fill="both", expand=True, padx=2, pady=2)
    root.mainloop()
