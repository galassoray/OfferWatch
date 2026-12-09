"""Windows scripts are well-formed, and the installation check reports every problem plainly,
read-only (it never upgrades or repairs a client database)."""

import re
import socket
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from private_ledger import __main__ as app_main
from private_ledger import db, doctor
from private_ledger.controls import audit
from private_ledger.workspaces import WorkspaceManager

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ["setup.bat", "run.bat", "verify.bat", "restore.bat"]


@pytest.mark.parametrize("name", SCRIPTS)
def test_windows_scripts_are_well_formed(name):
    raw = (ROOT / name).read_bytes()
    assert raw.count(b"\r\n") == raw.count(b"\n") > 10, "CRLF line endings"
    text = raw.decode("ascii")
    assert "/dev/null" not in text and text.startswith("@echo off")
    labels = set(re.findall(r"^:(\w+)", text, re.M))
    for target in re.findall(r"goto (\w+)", text):
        assert target in labels, f"{name}: goto {target} has no :{target} label"
    for label in labels:
        assert f"goto {label}" in text, f"{name}: label :{label} is never used"


def test_scripts_use_the_checker():
    assert "private_ledger.doctor --startup" in (ROOT / "run.bat").read_text()
    assert "private_ledger.doctor" in (ROOT / "setup.bat").read_text()
    assert "private_ledger.doctor" in (ROOT / "verify.bat").read_text()
    setup = (ROOT / "setup.bat").read_text()
    for problem in (":in_zip", ":not_writable", ":wrong_version", ":store_stub", ":no_python", ":not_64bit",
                    ":broken_venv", ":pip_failed"):
        assert problem in setup


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def env(monkeypatch, tmp_path):
    data = tmp_path / "data"
    monkeypatch.setenv("PLA_DATA_DIR", str(data))
    monkeypatch.setenv("PLA_PORT", str(free_port()))
    monkeypatch.setenv("PLA_OLLAMA_URL", f"http://127.0.0.1:{free_port()}")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "nowhere"))
    monkeypatch.setattr(doctor.shutil, "which", lambda name: None)
    return data


def by_name(checks):
    return {c.name: c for c in checks}


def test_fresh_machine_is_ready_with_an_ollama_warning(env):
    checks = by_name(doctor.run_checks())
    assert checks["Python"].status == "OK" and checks["Python architecture"].status == "OK"
    assert all(c.status == "OK" for n, c in checks.items() if n.startswith("Component"))
    assert checks["Data folder"].status == "OK" and checks["Web port"].status == "OK"
    ollama = checks["Ollama (local AI)"]
    assert ollama.status == "WARN" and ollama.detail == "not installed" and "ollama.com/download" in ollama.fix
    assert checks["Client list"].detail.startswith("no clients yet")
    text = doctor.render(list(checks.values()))
    assert "RESULT: ready, with" in text and "Fix: Install 'Ollama for Windows'" in text


def test_installed_but_stopped_ollama_is_told_apart(env, monkeypatch, tmp_path):
    exe = tmp_path / "nowhere" / "Programs" / "Ollama" / "ollama.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"")
    c = by_name(doctor.run_checks())["Ollama (local AI)"]
    assert c.status == "WARN" and "installed" in c.detail and "not running" in c.detail and "Start menu" in c.fix


def test_port_used_by_another_program_or_by_the_app_itself(env, monkeypatch):
    port = free_port()
    monkeypatch.setenv("PLA_PORT", str(port))
    blocker = socket.socket()
    blocker.bind(("127.0.0.1", port))
    blocker.listen()
    try:
        c = by_name(doctor.run_checks(include_port=True))["Web port"]
        # Not a blocker any more: the app moves to the next free port by itself (private_ledger/startup.py).
        assert c.status == "WARN" and f"PLA_PORT={port + 1}" in c.fix and "next free port" in c.fix
        code, text = doctor.startup_checks()
        assert code == 0 and "another program is using port" in text and "next free port" in text
    finally:
        blocker.close()

    class Page(BaseHTTPRequestHandler):
        def do_GET(self):
            body = b"<title>Private Ledger AI</title>"
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", port), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        assert doctor.startup_checks()[0] == doctor.ALREADY_RUNNING
    finally:
        server.shutdown()
        server.server_close()


def test_unwritable_data_folder_fails_with_a_fix(env, monkeypatch, tmp_path):
    blocker = tmp_path / "a-file"
    blocker.write_text("x")
    monkeypatch.setenv("PLA_DATA_DIR", str(blocker / "data"))
    c = by_name(doctor.run_checks())["Data folder"]
    assert c.status == "FAIL" and "PLA_DATA_DIR" in c.fix
    assert app_main.main() == 4                       # the app itself stops with the same advice


def test_client_databases_are_checked_read_only(env):
    from private_ledger.config import load_settings

    settings = load_settings()
    m = WorkspaceManager(settings)
    good, old, broken, missing = (m.create(n) for n in ("Good Co", "Old Co", "Broken Co", "Missing Co"))
    for w in (good, old, broken, missing):
        w.connect().close()
    m.anchor(good, "RG", "test")
    conn = sqlite3.connect(old.db_path)
    conn.execute("PRAGMA user_version = 5")
    conn.close()
    conn = sqlite3.connect(broken.db_path)
    conn.execute("DROP TRIGGER audit_no_update")
    conn.execute("UPDATE audit_log SET actor = 'someone else' WHERE seq = 1")
    conn.commit()
    conn.close()
    import shutil as sh
    sh.rmtree(missing.root)

    checks = by_name(doctor.run_checks())
    assert checks["Client 'Good Co'"].status == "OK" and "1 checkpoint(s) match" in checks["Client 'Good Co'"].detail
    assert checks["Client 'Old Co'"].status == "OK" and "will be upgraded from schema 5" in checks["Client 'Old Co'"].detail
    assert checks["Client 'Broken Co'"].status == "FAIL" and "BROKEN at event #1" in checks["Client 'Broken Co'"].detail
    assert checks["Client 'Missing Co'"].status == "FAIL" and "missing" in checks["Client 'Missing Co'"].detail
    # Read-only: the old database was not upgraded and no backup was made.
    assert sqlite3.connect(old.db_path).execute("PRAGMA user_version").fetchone()[0] == 5
    assert not list(old.root.glob("*backup*"))
    assert "RESULT: 2 problem(s) must be fixed" in doctor.render(list(checks.values()))
    assert doctor.main() == 1 and db.SCHEMA_VERSION == 6 and audit.GENESIS


def test_unexpected_crash_is_explained_and_logged(env, monkeypatch, capsys):
    def boom():
        raise RuntimeError("something odd")

    monkeypatch.setattr(app_main, "main", boom)
    assert app_main._run() == 1
    err = capsys.readouterr().err
    assert "Your data is safe" in err and "Details were saved to" in err
    logs = list((env / "logs").glob("error-*.txt"))
    assert logs and "something odd" in logs[0].read_text(encoding="utf-8")
