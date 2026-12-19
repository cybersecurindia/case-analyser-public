"""Windows taskbar identity of MIRA Process / MIRA Examine (no-ops on other platforms; never raises).

A source installation runs as ``pythonw.exe windows\\launch.pyw processor|examiner``: without help Windows groups
its windows under "Python" and shows the Python icon on the taskbar button. Two things fix that:

* ``set_app_id(kind)`` - an explicit AppUserModelID per app (``APP_IDS``), set before any window exists. The
  Start-menu / desktop shortcuts carry the same ID (System.AppUserModel.ID, set by windows/install.ps1 and
  windows/update.ps1), so a pinned shortcut and the running window share one taskbar button.
* ``set_window_icon(window, path)`` - WM_SETICON (small + big) with the app's .ico on a pywebview window's handle.
  pywebview's WinForms backend sets the form icon itself in recent versions; this also covers older versions,
  the frameless splash and pop-out windows.
"""
from __future__ import annotations

import logging
import os

log = logging.getLogger("analyser.desktop")

APP_IDS = {
    "processor": "Arcanix.MIRA.Process",
    "examiner": "Arcanix.MIRA.Examine",
}

WM_SETICON, ICON_SMALL, ICON_BIG = 0x0080, 0, 1
IMAGE_ICON, LR_LOADFROMFILE = 1, 0x0010
SM_CXICON, SM_CYICON, SM_CXSMICON, SM_CYSMICON = 11, 12, 49, 50
SMTO_ABORTIFHUNG = 0x0002

_ICONS: dict = {}       # (path, cx, cy) -> HICON; loaded once per process and kept (windows reference them)


def _is_windows() -> bool:
    return os.name == "nt"


def set_app_id(kind: str) -> bool:
    """SetCurrentProcessExplicitAppUserModelID for the app. Call before the first window is created."""
    app_id = APP_IDS.get(kind)
    if not app_id or not _is_windows():
        return False
    try:
        import ctypes
        fn = ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID
        fn.argtypes = [ctypes.c_wchar_p]
        fn.restype = ctypes.c_long
        ok = fn(app_id) == 0          # S_OK
        if not ok:
            log.debug("SetCurrentProcessExplicitAppUserModelID(%s) failed", app_id)
        return ok
    except Exception:  # noqa: BLE001
        log.debug("AppUserModelID not set", exc_info=True)
        return False


def window_handle(window) -> int | None:
    """HWND of a pywebview window (WinForms backend: window.native is the Form)."""
    try:
        h = window.native.Handle
        return int(h.ToInt64()) if hasattr(h, "ToInt64") else int(h)
    except Exception:  # noqa: BLE001
        return None


def _load_icon(user32, path: str, cx: int, cy: int):
    key = (path, cx, cy)
    if key not in _ICONS:
        _ICONS[key] = user32.LoadImageW(None, path, IMAGE_ICON, cx, cy, LR_LOADFROMFILE)
    return _ICONS[key]


def set_window_icon(window, path: str | None) -> bool:
    """Set the title-bar / taskbar / Alt+Tab icon of a pywebview window from an .ico file."""
    if not _is_windows() or window is None or not path or not os.path.isfile(path):
        return False
    hwnd = window_handle(window)
    if not hwnd:
        return False
    try:
        import ctypes
        from ctypes import wintypes
        u = ctypes.WinDLL("user32", use_last_error=True)
        u.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int, ctypes.c_int,
                                 wintypes.UINT]
        u.LoadImageW.restype = wintypes.HANDLE
        u.GetSystemMetrics.argtypes = [ctypes.c_int]
        u.GetSystemMetrics.restype = ctypes.c_int
        u.SendMessageTimeoutW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
                                          wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t)]
        u.SendMessageTimeoutW.restype = ctypes.c_size_t
        done = False
        for which, mx, my in ((ICON_SMALL, SM_CXSMICON, SM_CYSMICON), (ICON_BIG, SM_CXICON, SM_CYICON)):
            hicon = _load_icon(u, path, u.GetSystemMetrics(mx), u.GetSystemMetrics(my))
            if hicon:
                res = ctypes.c_size_t(0)
                u.SendMessageTimeoutW(hwnd, WM_SETICON, which, hicon, SMTO_ABORTIFHUNG, 2000, ctypes.byref(res))
                done = True
        return done
    except Exception:  # noqa: BLE001
        log.debug("window icon not set", exc_info=True)
        return False


def attach_icon(window, path: str | None) -> None:
    """Set the icon once the window exists on screen (pywebview ``shown`` event); fail-safe."""
    if not _is_windows() or window is None or not path:
        return
    try:
        window.events.shown += lambda: set_window_icon(window, path)
    except Exception:  # noqa: BLE001
        log.debug("cannot attach the window icon", exc_info=True)
