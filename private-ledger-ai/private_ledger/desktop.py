"""The installed app's entry point: ``pythonw.exe -m private_ledger.desktop`` (started by PrivateLedgerAI.exe).

Same start-up as ``python -m private_ledger`` (``__main__.main``: settings, data folder, offline
guard, local AI status, already-running detection, automatic port fallback), with three differences
that suit an installed desktop program:

* there is no console, so problems that stop the start appear in a message box, and the
  console output goes to ``<data folder>\\logs\\app-<date>.log``;
* the interface opens in the app's own window (Windows' built-in WebView2 engine, through
  pywebview) that carries the Private Ledger AI icon and taskbar identity; if that window cannot
  be created, the default browser is used, exactly as when running from source;
* a second start brings the open window to the front instead of starting another copy.

Closing the window stops the app. Nothing here reads, moves or deletes client data; the data
folder is created by the normal start-up (with this user's permissions) only if it does not exist.
"""

from __future__ import annotations

import os
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

import private_ledger  # noqa: F401  (applies the offline settings first)
from private_ledger import install

TITLE = "Private Ledger AI"
MUTEX = "Local\\PrivateLedgerAI.Running"
IS_WINDOWS = sys.platform.startswith("win")
_mutex_handle = None


# ------------------------------------------------------------------ Windows integration (no-ops elsewhere)
def set_app_id() -> None:
    """Taskbar identity: the window groups and pins with the Start-menu shortcut (same AppUserModelID)."""
    if IS_WINDOWS:
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(install.APP_ID)
        except (OSError, AttributeError):
            pass


def hold_instance_mutex() -> None:
    """A named mutex for as long as this copy runs: the launcher uses it to find a running copy."""
    global _mutex_handle
    if IS_WINDOWS:
        try:
            import ctypes
            _mutex_handle = ctypes.windll.kernel32.CreateMutexW(None, False, MUTEX)
        except (OSError, AttributeError):
            _mutex_handle = None


def message_box(text: str, error: bool = True) -> None:
    if IS_WINDOWS:
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, text, TITLE, 0x10 if error else 0x40)
            return
        except (OSError, AttributeError):
            pass
    print(text, file=sys.stderr)


def activate_window() -> bool:
    """Bring an open Private Ledger AI window to the front. True if one was found."""
    if not IS_WINDOWS:
        return False
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        found = []

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def each(hwnd, _):
            if user32.IsWindowVisible(hwnd):
                n = user32.GetWindowTextLengthW(hwnd)
                buf = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, buf, n + 1)
                if is_app_title(buf.value):
                    found.append(hwnd)
                    return False
            return True

        user32.EnumWindows(each, 0)
        if not found:
            return False
        user32.ShowWindow(found[0], 9)            # SW_RESTORE
        user32.SetForegroundWindow(found[0])
        return True
    except (OSError, AttributeError):
        return False


def is_app_title(title: str) -> bool:
    """The app window's title: 'Private Ledger AI' or '<client> · Private Ledger AI' (not a browser tab,
    whose title ends with the browser's name)."""
    return title == TITLE or title.endswith(" · " + TITLE)


# ------------------------------------------------------------------ logging (no console when installed)
def log_path(now: datetime | None = None) -> Path:
    from private_ledger.config import ConfigError, load_settings
    now = now or datetime.now()
    try:
        folder = load_settings().data_dir / "logs"
        folder.mkdir(parents=True, exist_ok=True)
    except (ConfigError, OSError):
        import tempfile
        folder = Path(tempfile.gettempdir()) / "PrivateLedgerAI-logs"
        folder.mkdir(parents=True, exist_ok=True)
    return folder / f"app-{now:%Y%m%d}.log"


def redirect_output() -> Path | None:
    """pythonw has no console: send what the console would show to a dated log file."""
    if "--console" in sys.argv:            # troubleshooting from a Command Prompt: keep the console
        return None
    try:
        path = log_path()
        stream = open(path, "a", encoding="utf-8", buffering=1)      # noqa: SIM115 (lives for the process)
        stream.write(f"\n---- start {datetime.now():%Y-%m-%d %H:%M:%S} (version {private_ledger.__version__})\n")
        sys.stdout = sys.stderr = stream
        return path
    except OSError:
        return None


# ------------------------------------------------------------------ how start-up talks, and the window
class Dialogs:
    """Start-up reporter for the installed app: information to the log, problems in a message box."""

    def info(self, text: str) -> None:
        print(text)

    def problem(self, text: str) -> None:
        print(text, file=sys.stderr)
        message_box(text.strip())

    def already_running(self, url: str, message: str) -> None:
        print(message)
        if not activate_window():
            import webbrowser
            webbrowser.open(url)


def want_window() -> bool:
    """The app's own window, unless PLA_UI=browser (troubleshooting) or not on Windows."""
    return IS_WINDOWS and os.environ.get("PLA_UI", "").strip().lower() != "browser"


def open_ui(demo, services) -> None:
    """Serve the app and show it: in its own window, or in the default browser as a fallback."""
    from private_ledger.ui.app import ICON_PATH, launch_kwargs
    s = services.settings
    url = f"http://{s.host}:{s.port}/"
    kwargs = {**launch_kwargs(services), "inbrowser": False, "prevent_thread_lock": True}
    demo.queue(default_concurrency_limit=1).launch(**kwargs)
    if want_window():
        # The window's browser engine does not save downloads: the app copies files into Downloads itself.
        os.environ.setdefault("PLA_DELIVERY", "downloads")
        try:
            show_window(url, s.data_dir, ICON_PATH.with_suffix(".ico"))
            demo.close()
            return
        except Exception as exc:        # no WebView2, no .NET, a driver problem: the browser still works
            print(f"The app window could not open ({type(exc).__name__}: {exc}); using the browser instead.")
    os.environ.setdefault("PLA_DELIVERY", "browser")      # the browser downloads files itself (an explicit
    #                                                         PLA_DELIVERY, e.g. for support, is kept)
    import webbrowser
    webbrowser.open(url)
    demo.block_thread()


MIN_SIZE = (1024, 680)          # the smallest window in which every screen stays usable
FIRST_MAX = (1480, 980)         # first start: large enough for the main workflow, not a whole 4K screen


def initial_geometry(saved: dict | None, screens: list[tuple[int, int, int, int]]) -> dict:
    """Where the window opens: as it was last closed (if that is still on a screen), else 85% of the
    primary screen, centred. ``screens``: (x, y, width, height) of each screen, primary first."""
    sx, sy, sw, sh = screens[0] if screens else (0, 0, 1600, 1000)
    if isinstance(saved, dict):
        try:
            w, h = max(int(saved["width"]), MIN_SIZE[0]), max(int(saved["height"]), MIN_SIZE[1])
            x, y = int(saved["x"]), int(saved["y"])
            visible = any(x + 80 < scx + scw and x + w - 80 > scx and scy <= y < scy + sch - 40
                          for scx, scy, scw, sch in screens or [(sx, sy, sw, sh)])
            if visible:
                return {"width": w, "height": h, "x": x, "y": y, "maximized": bool(saved.get("maximized"))}
        except (KeyError, TypeError, ValueError):
            pass
    w = max(MIN_SIZE[0], min(FIRST_MAX[0], int(sw * 0.85)))
    h = max(MIN_SIZE[1], min(FIRST_MAX[1], int(sh * 0.85)))
    return {"width": w, "height": h, "x": sx + max(0, (sw - w) // 2), "y": sy + max(0, (sh - h) // 3),
            "maximized": False}


def _screens(webview) -> list[tuple[int, int, int, int]]:
    try:
        return [(int(getattr(s, "x", 0)), int(getattr(s, "y", 0)), int(s.width), int(s.height)) for s in webview.screens]
    except Exception:
        return []


def show_window(url: str, data_dir: Path, icon: Path) -> None:
    """The native window (blocks until it is closed). Its title follows the page title; its size and
    position are remembered in the data folder's ui-state.json (a settings file, not client data)."""
    import webview
    from private_ledger import release
    geo = initial_geometry(release.load_state(data_dir).get("window"), _screens(webview))
    window = webview.create_window(TITLE, url, width=geo["width"], height=geo["height"], x=geo["x"], y=geo["y"],
                                   min_size=MIN_SIZE, maximized=geo["maximized"], text_select=True, zoomable=True)
    state = dict(geo)

    def remember(**changes):
        state.update(changes)

    window.events.resized += lambda width, height: remember(width=width, height=height) \
        if not state.get("maximized") else None
    window.events.moved += lambda x, y: remember(x=x, y=y) if not state.get("maximized") else None
    window.events.maximized += lambda: remember(maximized=True)
    window.events.restored += lambda: remember(maximized=False)
    window.events.closing += lambda: release.save_state(data_dir, window=state)

    def follow_title():
        last = TITLE
        while True:
            time.sleep(1.5)
            try:
                title = window.evaluate_js("document.title") or TITLE
                if title != last:
                    window.set_title(title)
                    last = title
            except Exception:
                return                      # the window is closing

    storage = Path(data_dir) / "tmp" / "window"       # the app's own cache (theme choice), never client data
    webview.start(lambda: threading.Thread(target=follow_title, daemon=True).start(), private_mode=False,
                  storage_path=str(storage), icon=str(icon) if icon.exists() else None)


# ------------------------------------------------------------------ entry point
def main() -> int:
    set_app_id()
    hold_instance_mutex()
    redirect_output()
    from private_ledger.__main__ import main as start
    try:
        return start(reporter=Dialogs(), open_ui=open_ui)
    except KeyboardInterrupt:
        return 0
    except Exception:
        import traceback
        print(traceback.format_exc())
        message_box("Private Ledger AI stopped because of an unexpected problem. Your data is safe: every change is "
                    "saved in a database transaction, so nothing is half-written.\n\nNext step: start Private Ledger "
                    "AI again from the Start menu. If it happens again, open Start menu → Private Ledger AI → Check "
                    f"the installation. The technical details are in {log_path()}.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
