"""Behaviour added in the polish and packaging pass: the practice client is always reachable, the
"What's new" note appears once after an update, start-up problems end in one next step, the About
facts, the icon, and messages a bookkeeper can act on."""

import socket
import sqlite3
from pathlib import Path

import pytest

from conftest import FakeChat, FakeEmbedder
from private_ledger import plain, practice, release, startup
from private_ledger.services import Services
from private_ledger.ui import components as ui
from private_ledger.ui import errors

PKG = Path(__file__).resolve().parents[1] / "private_ledger"


# ------------------------------------------------------------------ practice client discoverability
def test_practice_client_is_found_among_other_clients_and_reused(settings):
    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat())
    svc.workspaces.create("Acme Plumbing LLC", "RG")
    assert practice.find_practice_clients(svc) == []                 # real clients are never "practice"
    made = practice.create_practice_workspace(svc, "RG")
    svc.workspaces.create("Zeta Dental PC", "RG")
    assert practice.find_practice_clients(svc) == [(made.client_id, made.name)]
    fresh = practice.create_practice_workspace(svc, "RG")            # "Start a fresh practice client"
    assert fresh.name != made.name and len(practice.find_practice_clients(svc)) == 2


def test_the_practice_client_has_an_entry_point_outside_the_first_screen():
    source = (PKG / "ui" / "app.py").read_text(encoding="utf-8")
    # System → Sample data (always visible), and beside "+ New client" (visible when clients exist).
    for label in ("Open the Practice Client (Sample Data)", "Start a Fresh Practice Client",
                  "Or Open the Practice Client (Sample Data)", "Open a Practice Client (Sample Data)"):
        assert f'"{label}"' in source, label
    assert source.count("find_practice_clients") >= 1


# ------------------------------------------------------------------ what's new
def test_whats_new_shows_once_after_an_update_and_never_on_a_fresh_install(tmp_path):
    fresh, upgraded = tmp_path / "fresh", tmp_path / "upgraded"
    fresh.mkdir(), upgraded.mkdir()
    assert release.whats_new(fresh, has_clients=False) == []                 # brand-new installation
    assert release.load_state(fresh)["seen_version"] == release.VERSION
    notes = release.whats_new(upgraded, has_clients=True)                    # clients from an earlier version
    assert notes and notes == release.NOTES[release.VERSION]
    assert release.whats_new(upgraded, has_clients=True) == notes            # still there until dismissed
    release.dismiss_whats_new(upgraded)
    assert release.whats_new(upgraded, has_clients=True) == []
    release.save_state(upgraded, seen_version="0.0.1")                       # the next update shows it again
    assert release.whats_new(upgraded, has_clients=True) == notes
    (upgraded / release.STATE_FILE).write_text("{not json", encoding="utf-8")
    assert release.load_state(upgraded) == {}                                # a damaged file is not a crash
    html = ui.whats_new_html(release.VERSION, notes)
    assert f"What's New in Version {release.VERSION}" in html and all(ui.esc(n) in html for n in notes)
    assert ui.whats_new_html(release.VERSION, []) == ""


def test_version_and_release_notes_agree():
    import tomllib
    meta = tomllib.loads((PKG.parent / "pyproject.toml").read_text(encoding="utf-8"))
    assert meta["project"]["version"] == release.VERSION
    assert release.VERSION in release.NOTES and all(10 < len(n) < 260 for n in release.NOTES[release.VERSION])


# ------------------------------------------------------------------ start-up recovery
def test_unwritable_data_folder_gets_one_next_step(tmp_path):
    assert startup.data_folder_problem(tmp_path / "ok") == ""
    blocker = tmp_path / "a-file"
    blocker.write_text("x", encoding="utf-8")
    msg = startup.data_folder_problem(blocker / "data")                     # a file where a folder should be
    assert "cannot save files" in msg and "Next step" in msg and "PLA_DATA_DIR" in msg
    assert "Errno" not in msg and "Traceback" not in msg


def test_port_in_use_moves_to_the_next_free_port():
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen(1)
        port = taken.getsockname()[1]
        assert not startup.port_free("127.0.0.1", port)
        choice = startup.choose_port("127.0.0.1", port, tries=20)
        assert choice.port and choice.port > port and not choice.already_running
        assert f"started on port {choice.port}" in choice.message
    with socket.socket() as free_check:
        free_check.bind(("127.0.0.1", 0))
        free = free_check.getsockname()[1]
    assert startup.choose_port("127.0.0.1", free).port == free


def test_a_copy_already_running_is_reused_not_duplicated(monkeypatch):
    monkeypatch.setattr(startup, "port_free", lambda h, p: False)
    monkeypatch.setattr(startup, "is_this_app", lambda h, p: True)
    choice = startup.choose_port("127.0.0.1", 7860)
    assert choice.port is None and choice.already_running and "already open" in choice.message
    monkeypatch.setattr(startup, "is_this_app", lambda h, p: False)
    stuck = startup.choose_port("127.0.0.1", 7860, tries=3)
    assert stuck.port is None and not stuck.already_running and "Next step" in stuck.message


def test_local_ai_not_running_says_what_to_do():
    for installed in (True, False):
        text = startup.ollama_hint(installed, "llama3.1:8b", "nomic-embed-text")
        assert "Next step" in text and "work without it" in text
    assert "Start menu" in startup.ollama_hint(True, "m", "e")
    assert "ollama pull m" in startup.ollama_hint(False, "m", "e")


# ------------------------------------------------------------------ about, icon, window title
def test_about_states_version_purpose_and_that_everything_is_local():
    html = ui.about_html(release.VERSION, release.DESCRIPTION, release.LOCAL,
                         [("Data folder", "<code>C:\\data</code>")])
    assert release.VERSION in html and release.DESCRIPTION in html
    assert "Everything runs on this computer." in html and "Data folder" in html


def test_icon_files_exist_and_are_packaged():
    for name in ("icon.svg", "icon.png", "icon.ico"):
        assert (PKG / "ui" / "assets" / name).stat().st_size > 100, name
    meta = (PKG.parent / "pyproject.toml").read_text(encoding="utf-8")
    assert "ui/assets/*.png" in meta and "ui/assets/*.ico" in meta
    from private_ledger.ui.app import ICON_PATH
    assert ICON_PATH.exists() and "favicon_path=str(ICON_PATH)" in (PKG / "ui" / "app.py").read_text(encoding="utf-8")
    head = ui.header_html(ui.HeaderState())
    assert "<svg" in head and "Skip to the current screen" in head


# ------------------------------------------------------------------ messages a bookkeeper can act on
LEAKS = ("Traceback", "Claude", "private_ledger", "sqlite3", "Error:", "Exception", "ValueError", "KeyError",
         "TypeError", "RuntimeError", "payload")


@pytest.mark.parametrize("exc", [
    ValueError("bad"), KeyError("payload"), TypeError("x"), RuntimeError("boom"), ZeroDivisionError(),
    sqlite3.DatabaseError("file is not a database"), sqlite3.IntegrityError("CHECK constraint failed: x"),
    FileNotFoundError(2, "No such file"), TimeoutError(), OSError(28, "No space"),
])
def test_unexpected_failures_never_show_internals(exc, tmp_path):
    text = plain.explain(exc)
    for leak in LEAKS:
        assert leak not in text, (leak, text)
    errors.set_log_dir(tmp_path / "logs")
    screen = errors.message("doing the thing", exc)
    assert screen.startswith("Something went wrong while doing the thing.")
    assert "Run the Installation Check" in screen
    assert all(leak not in screen.replace(str(tmp_path), "") for leak in LEAKS)
    assert plain.technical(exc).startswith(type(exc).__name__)               # kept for support, never shown


def test_support_sentence_points_inside_the_app():
    assert "System → Run the Installation Check" in ui.SUPPORT_SENTENCE


def test_no_user_facing_text_names_the_assistant_or_shows_stack_traces():
    for path in list((PKG / "ui").glob("*.py")) + [PKG / "plain.py", PKG / "startup.py", PKG / "release.py"]:
        text = path.read_text(encoding="utf-8")
        assert "Claude" not in text, path
        assert "format_exc" not in text or path.name == "errors.py", path      # tracebacks only into log files
