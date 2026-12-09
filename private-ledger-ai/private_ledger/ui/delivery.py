"""Delivering exported files to the person.

Every export is first saved in the client's own ``reports`` folder (the audited evidence copy, see
``reports.exports``). How the person then receives a copy depends on how the app runs:

* **Installed app (its own window):** the embedded browser engine does not hand downloads to Windows,
  so the app itself copies the file into the person's **Downloads** folder (the real one, even when it
  was moved), under a readable name such as ``Acme Plumbing LLC - Bank reconciliation - 2026-12-09.pdf``,
  and says where it is, with **Open** and **Show in folder**.
* **From source in a browser:** the browser downloads the file as before (``DownloadButton``).

``PLA_DELIVERY=downloads`` or ``browser`` overrides the choice; ``PLA_DOWNLOADS_DIR`` overrides the
folder (used by tests). Open and Show in folder only act on files this process saved (a registry of
tokens), never on a path sent by the page.
"""

from __future__ import annotations

import errno
import os
import re
import shutil
import subprocess
import sys
import uuid
from dataclasses import dataclass
from datetime import date
from pathlib import Path

_SAVED: dict[str, Path] = {}          # token -> file saved in Downloads by this process
_MAX_TOKENS = 500


class DeliveryError(Exception):
    """A copy could not be saved; ``str()`` is a plain-language message with the next step."""


@dataclass(frozen=True)
class Delivered:
    path: Path
    token: str


def saves_to_downloads() -> bool:
    mode = os.environ.get("PLA_DELIVERY", "").strip().lower()
    if mode in ("downloads", "browser"):
        return mode == "downloads"
    from private_ledger import install
    return install.is_installed()


def downloads_dir() -> Path:
    """The person's Downloads folder (Windows known folder, so a moved Downloads folder is found)."""
    override = os.environ.get("PLA_DOWNLOADS_DIR", "").strip()
    if override:
        return Path(override)
    if sys.platform.startswith("win"):
        found = _windows_downloads()
        if found:
            return found
    xdg = Path.home() / ".config" / "user-dirs.dirs"
    try:
        m = re.search(r'XDG_DOWNLOAD_DIR="([^"]+)"', xdg.read_text(encoding="utf-8"))
        if m:
            return Path(m.group(1).replace("$HOME", str(Path.home())))
    except OSError:
        pass
    return Path.home() / "Downloads"


def _windows_downloads() -> Path | None:
    try:
        import ctypes
        from ctypes import wintypes

        class GUID(ctypes.Structure):
            _fields_ = [("a", wintypes.DWORD), ("b", wintypes.WORD), ("c", wintypes.WORD), ("d", ctypes.c_ubyte * 8)]

        fid = GUID(0x374DE290, 0x123F, 0x4565, (ctypes.c_ubyte * 8)(0x91, 0x64, 0x39, 0xC4, 0x92, 0x5E, 0x46, 0x7B))
        out = ctypes.c_wchar_p()
        if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(fid), 0, None, ctypes.byref(out)) == 0:
            path = out.value
            ctypes.windll.ole32.CoTaskMemFree(out)
            return Path(path)
    except (OSError, AttributeError, ValueError):
        pass
    return None


_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


def friendly_name(client: str, title: str, suffix: str, when: date | None = None) -> str:
    """'Acme Plumbing LLC - Trial balance - 2026-12-09.csv' (safe on Windows; at most 150 characters)."""
    day = (when or date.today()).isoformat()
    parts = [p for p in (_BAD.sub(" ", client or "").strip(), _BAD.sub(" ", title or "").strip(), day) if p]
    stem = " - ".join(" ".join(p.split()) for p in parts)[:140].rstrip(" .")
    return f"{stem or 'Private Ledger AI export'}{suffix if suffix.startswith('.') else '.' + suffix}"


def _unique(folder: Path, name: str) -> Path:
    target = folder / name
    stem, suffix, n = target.stem, target.suffix, 2
    while target.exists():                 # never overwrite: a file of the same name may be open in Excel
        target = folder / f"{stem} ({n}){suffix}"
        n += 1
    return target


def explain(exc: OSError, folder: Path) -> str:
    if isinstance(exc, PermissionError):
        return (f"Windows did not allow saving in {folder}. Next step: check that the folder exists and that you "
                "can save files in it (some antivirus programs block it; allow Private Ledger AI), then try again.")
    if getattr(exc, "errno", None) == errno.ENOSPC:
        return f"The disk is full, so the file could not be saved in {folder}. Next step: free some space, then try again."
    if isinstance(exc, FileNotFoundError):
        return (f"The folder {folder} could not be found or created. Next step: create it in File Explorer (or set "
                "PLA_DOWNLOADS_DIR to another folder), then try again.")
    return f"The file could not be saved in {folder}. Next step: close any program that may be using it and try again."


def save_copy(source: Path | str, client: str, title: str) -> Delivered:
    """Copy an exported file into Downloads under a readable name; never overwrites an existing file."""
    src = Path(source)
    folder = downloads_dir()
    if not src.is_file():
        raise DeliveryError("The exported file is no longer available (it may have been cleaned up). Next step: "
                            "export it again.")
    try:
        folder.mkdir(parents=True, exist_ok=True)
        target = _unique(folder, friendly_name(client, title, src.suffix))
        shutil.copyfile(src, target)
    except OSError as exc:
        raise DeliveryError(explain(exc, folder)) from exc
    token = uuid.uuid4().hex
    if len(_SAVED) >= _MAX_TOKENS:
        _SAVED.pop(next(iter(_SAVED)))
    _SAVED[token] = target
    return Delivered(target, token)


def saved_path(token: str) -> Path | None:
    return _SAVED.get(str(token))


def open_saved(token: str, reveal: bool = False) -> tuple[bool, str]:
    """Open a file this process saved (or show it selected in its folder). (ok, message)."""
    path = saved_path(token)
    if path is None:
        return False, "That file was saved in an earlier session; open your Downloads folder to find it."
    if not path.exists():
        return False, f"{path.name} is no longer in {path.parent} (it may have been moved or deleted)."
    try:
        if sys.platform.startswith("win"):
            if reveal:
                subprocess.Popen(["explorer", f"/select,{path}"])        # noqa: S603,S607 (a file we saved)
            else:
                os.startfile(str(path))                                   # noqa: S606
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-R", str(path)] if reveal else ["open", str(path)])  # noqa: S603,S607
        else:
            subprocess.Popen(["xdg-open", str(path.parent if reveal else path)],  # noqa: S603,S607
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        return False, (f"No program could {'show' if reveal else 'open'} it automatically. The file is "
                       f"{path} (copy that into the File Explorer address bar).")
    return True, (f"Showing {path.name} in {path.parent}." if reveal else f"Opening {path.name}.")
