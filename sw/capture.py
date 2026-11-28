"""Captura de pantalla y selección de ventanas/regiones (Windows)."""

from __future__ import annotations

import ctypes
import os
from ctypes import wintypes
from typing import Callable, Optional

import cv2
import numpy as np

# Hacemos que las coordenadas de Windows y las de mss/Tkinter sean píxeles
# físicos, no unidades escaladas por el DPI.
if os.name == "nt":
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Ventanas de Windows
# ---------------------------------------------------------------------------

_user32 = ctypes.windll.user32 if os.name == "nt" else None
_dwmapi = ctypes.windll.dwmapi if os.name == "nt" else None

_DWMWA_EXTENDED_FRAME_BOUNDS = 9
_SM_XVIRTUALSCREEN = 76
_SM_YVIRTUALSCREEN = 77
_SM_CXVIRTUALSCREEN = 78
_SM_CYVIRTUALSCREEN = 79


def virtual_screen() -> tuple[int, int, int, int]:
    """Rectángulo que abarca todos los monitores."""
    if not _user32:
        return (0, 0, 1920, 1080)
    return (
        int(_user32.GetSystemMetrics(_SM_XVIRTUALSCREEN)),
        int(_user32.GetSystemMetrics(_SM_YVIRTUALSCREEN)),
        int(_user32.GetSystemMetrics(_SM_CXVIRTUALSCREEN)),
        int(_user32.GetSystemMetrics(_SM_CYVIRTUALSCREEN)),
    )


def _window_text(hwnd: int) -> str:
    length = int(_user32.GetWindowTextLengthW(hwnd))
    buf = ctypes.create_unicode_buffer(length + 1)
    _user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


def get_window_rect(hwnd: int) -> tuple[int, int, int, int]:
    """Rectángulo visible de una ventana, sin sombras del marco."""
    rect = wintypes.RECT()
    ok = False
    if _dwmapi:
        try:
            hr = _dwmapi.DwmGetWindowAttribute(
                wintypes.HWND(hwnd),
                _DWMWA_EXTENDED_FRAME_BOUNDS,
                ctypes.byref(rect),
                ctypes.sizeof(rect),
            )
            ok = hr == 0
        except Exception:
            ok = False
    if not ok:
        _user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect))
    return (
        int(rect.left),
        int(rect.top),
        max(0, int(rect.right - rect.left)),
        max(0, int(rect.bottom - rect.top)),
    )


def list_windows() -> list[dict]:
    """Lista ventanas visibles con título y rectángulo."""
    if not _user32:
        return []
    windows: list[dict] = []
    own_pid = os.getpid()

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _callback(hwnd, _lparam):
        if not _user32.IsWindowVisible(hwnd):
            return True
        title = _window_text(hwnd).strip()
        if not title:
            return True
        if title in ("Program Manager", "Default IME", "MSCTFIME UI", "WorkerW"):
            return True
        pid = wintypes.DWORD()
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if int(pid.value) == own_pid:
            return True
        x, y, w, h = get_window_rect(hwnd)
        if w < 220 or h < 140:
            return True
        if x <= -30000 or y <= -30000:
            return True
        windows.append({"hwnd": int(hwnd), "title": title, "rect": (x, y, w, h)})
        return True

    _user32.EnumWindows(_callback, 0)
    windows.sort(key=lambda item: item["title"].lower())
    return windows


# ---------------------------------------------------------------------------
# Captura con mss
# ---------------------------------------------------------------------------


class ScreenCapture:
    """Captura rápida de una región de la pantalla."""

    def __init__(self) -> None:
        import mss

        self._sct = mss.mss()

    def grab(self, region: tuple[int, int, int, int]) -> np.ndarray:
        x, y, w, h = (int(v) for v in region)
        w = max(1, w)
        h = max(1, h)
        monitor = {"left": x, "top": y, "width": w, "height": h}
        shot = self._sct.grab(monitor)
        frame = np.frombuffer(shot.rgb, dtype=np.uint8).reshape(shot.height, shot.width, 3)
        return cv2.cvtColor(frame, cv2.COLOR_RGB2BGR)

    def close(self) -> None:
        try:
            self._sct.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Selector de región con el ratón
# ---------------------------------------------------------------------------


class RegionSelector:
    """Ventana semitransparente para arrastrar un rectángulo."""

    def __init__(self, parent=None) -> None:
        import tkinter as tk

        self.tk = tk
        self.parent = parent
        self.result: Optional[tuple[int, int, int, int]] = None
        self._start: Optional[tuple[int, int]] = None
        self._rect_id: Optional[int] = None

        vx, vy, vw, vh = virtual_screen()
        self.offset = (vx, vy)

        if parent is not None:
            self.win = tk.Toplevel(parent)
        else:
            self.win = tk.Tk()
        self.win.overrideredirect(True)
        self.win.geometry(f"{vw}x{vh}+{vx}+{vy}")
        self.win.attributes("-topmost", True)
        self.win.attributes("-alpha", 0.30)
        self.win.configure(bg="black")
        self.win.config(cursor="crosshair")

        self.canvas = tk.Canvas(self.win, bg="black", highlightthickness=0, cursor="crosshair")
        self.canvas.pack(fill="both", expand=True)

        self.hint = tk.Label(
            self.canvas,
            text="Arrastra para seleccionar la zona a vigilar  ·  Esc para cancelar",
            bg="black",
            fg="white",
            font=("Segoe UI", 14, "bold"),
            padx=16,
            pady=8,
        )
        self.hint.place(relx=0.5, rely=0.04, anchor="n")

        self.canvas.bind("<ButtonPress-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)
        self.win.bind("<Escape>", self._on_cancel)
        self.win.focus_force()
        self.win.grab_set()

    def _on_press(self, event) -> None:
        self._start = (event.x, event.y)
        if self._rect_id is not None:
            self.canvas.delete(self._rect_id)
        self._rect_id = self.canvas.create_rectangle(
            event.x, event.y, event.x, event.y, outline="#ff3030", width=3
        )

    def _on_drag(self, event) -> None:
        if self._start is None or self._rect_id is None:
            return
        self.canvas.coords(self._rect_id, self._start[0], self._start[1], event.x, event.y)

    def _on_release(self, event) -> None:
        if self._start is None:
            return
        x1, y1 = self._start
        x2, y2 = event.x, event.y
        x, y = min(x1, x2), min(y1, y2)
        w, h = abs(x2 - x1), abs(y2 - y1)
        if w >= 20 and h >= 20:
            ox, oy = self.offset
            self.result = (ox + x, oy + y, w, h)
        self._close()

    def _on_cancel(self, _event=None) -> None:
        self.result = None
        self._close()

    def _close(self) -> None:
        try:
            self.win.grab_release()
        except Exception:
            pass
        self.win.destroy()

    def show(self) -> Optional[tuple[int, int, int, int]]:
        self.win.wait_window()
        return self.result


def select_region(parent=None) -> Optional[tuple[int, int, int, int]]:
    return RegionSelector(parent).show()
