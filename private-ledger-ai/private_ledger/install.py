"""How this copy of the app was installed: by the Windows installer, or run from source.

The Windows installer ships ``installed.json`` next to the ``private_ledger`` package
(``<install folder>\\app\\installed.json``). Its presence switches the wording of start-up and
repair advice from the developer scripts (``run.bat``, ``setup.bat``, ``verify.bat``) to what an
installed user has: the Start menu, the installer itself and **System → Run the installation check**.

Nothing here reads or writes the data folder.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

APP_ID = "PrivateLedgerAI.Desktop"          # AppUserModelID: shortcuts, launcher and window share it
MARKER = "installed.json"


def app_root() -> Path:
    """The folder that holds the ``private_ledger`` package (the source checkout, or ``<install>\\app``)."""
    return Path(__file__).resolve().parents[1]


@lru_cache(maxsize=1)
def installed() -> dict | None:
    """The installer's marker (version, mode), or None when running from source."""
    try:
        data = json.loads((app_root() / MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def is_installed() -> bool:
    return installed() is not None


def install_folder() -> Path | None:
    return app_root().parent if is_installed() else None


# ------------------------------------------------------------------ wording that depends on the install
def start_hint() -> str:
    return ("start Private Ledger AI from the Start menu" if is_installed() else "run run.bat")


def check_hint() -> str:
    return ("open Start menu → Private Ledger AI → Check the installation (or System → Run the installation check)"
            if is_installed() else "run verify.bat")


def repair_hint() -> str:
    return ("run the Private Ledger AI installer again (it repairs the program and never touches your data)"
            if is_installed() else "run setup.bat again (it is safe to re-run)")


def env_hint(name: str, value: str) -> str:
    """How to set an environment variable for the next start."""
    if is_installed():
        return (f"set it for your Windows account: in Command Prompt type  setx {name} \"{value}\"  then start "
                "Private Ledger AI again from the Start menu")
    return f"in Command Prompt type  set {name}={value}  and then run run.bat from that same window"
