"""Version, the one-sentence description, and the "What's new" note shown once after an update.

Whether the note was seen is kept in ``<data folder>/ui-state.json`` (a small settings file, not a
client database). A brand-new installation does not show it: there is nothing "new" to someone who
has never used the app, so the current version is recorded as seen on first start.
"""

from __future__ import annotations

import json
from pathlib import Path

from private_ledger import __version__

VERSION = __version__
NAME = "Private Ledger AI"
DESCRIPTION = ("A private bookkeeping assistant for accounting firms: it prepares entries, bank reconciliations and "
               "close workpapers, and nothing reaches the books until a named reviewer approves it.")
LOCAL = "Everything runs on this computer."

# Newest first. Plain language, one line each, what changed for the person using it.
NOTES: dict[str, list[str]] = {
    "0.2.0": [
        "Investigate a difference: point at an account, a statement line or an amount and get a cited explanation "
        "with the likely causes and one recommended next step (Close & Review).",
        "Archive a client without deleting anything, and restore it later (System).",
        "A cleaner, calmer look: one application header, clearer tabs, visible keyboard focus, and a dark mode "
        "designed for long sessions.",
        "The practice client is always available from System → Sample data, even when you already have clients.",
        "An About section with the version, the data folder and the installation check (System).",
    ],
}

STATE_FILE = "ui-state.json"


def _path(data_dir: Path) -> Path:
    return Path(data_dir) / STATE_FILE


def load_state(data_dir: Path) -> dict:
    try:
        value = json.loads(_path(data_dir).read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(data_dir: Path, **changes) -> None:
    state = {**load_state(data_dir), **changes}
    try:
        _path(data_dir).write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")
    except OSError:
        pass                      # an unwritable data folder is reported elsewhere; never block the screen


def whats_new(data_dir: Path, has_clients: bool) -> list[str]:
    """The notes to show now (empty: nothing to show). A fresh installation (no state file and no
    clients) records the current version as seen and shows nothing."""
    state = load_state(data_dir)
    seen = state.get("seen_version")
    if seen == VERSION:
        return []
    if seen is None and not has_clients:
        save_state(data_dir, seen_version=VERSION)
        return []
    return list(NOTES.get(VERSION, []))


def dismiss_whats_new(data_dir: Path) -> None:
    save_state(data_dir, seen_version=VERSION)
