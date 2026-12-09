"""Verify the installation: ``python -m private_ledger.doctor`` (or double-click verify.bat).

Every check is read-only: it never upgrades, repairs or creates a client database (client
databases are opened read-only). Each result is OK, WARN or FAIL with a plain-language fix. The
exit code is 1 if anything FAILs, so setup.bat can stop on a broken install.

Checks: Python version and architecture, installed components, configuration, data folder
(writable, not synced by OneDrive), free disk space, the web port, Ollama (installed, running,
models), the client list and every client database (integrity, schema version, audit chain,
independent checkpoints, folder present), and the offline settings.
"""

from __future__ import annotations


import importlib
import json
import os
import shutil
import socket
import sqlite3
import struct
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path

from private_ledger import install

OK, WARN, FAIL = "OK", "WARN", "FAIL"
PACKAGES = [("gradio", "the web interface"), ("chromadb", "the search index"), ("pypdf", "reading PDFs"),
            ("httpx", "talking to Ollama"), ("openpyxl", "Excel files"), ("fpdf", "PDF workpapers")]
SUPPORTED_PYTHON = ((3, 10), (3, 13))


@dataclass
class Check:
    name: str
    status: str
    detail: str
    fix: str = ""


def _fix(from_source: str) -> str:
    """The repair advice for this kind of installation (installer, or source checkout)."""
    if install.is_installed():
        return "Run the Private Ledger AI installer again (it repairs the program and never touches your data)."
    return from_source


def _python() -> list[Check]:
    v = sys.version_info[:2]
    out = []
    if SUPPORTED_PYTHON[0] <= v <= SUPPORTED_PYTHON[1]:
        out.append(Check("Python", OK, f"Python {sys.version.split()[0]}"))
    else:
        out.append(Check("Python", FAIL, f"Python {sys.version.split()[0]} is not supported (3.10 to 3.13 are).",
                         _fix("Install Python 3.12 (64-bit) from python.org, delete the .venv folder, run setup.bat.")))
    bits = struct.calcsize("P") * 8
    out.append(Check("Python architecture", OK if bits == 64 else FAIL, f"{bits}-bit",
                     "" if bits == 64 else _fix("Install 64-bit Python 3.12, delete the .venv folder, run setup.bat.")))
    return out


def _packages() -> list[Check]:
    out = []
    for name, purpose in PACKAGES:
        try:
            mod = importlib.import_module(name)
            out.append(Check(f"Component {name}", OK, f"{getattr(mod, '__version__', 'installed')} ({purpose})"))
        except Exception as exc:  # ImportError, or a broken install raising something else
            out.append(Check(f"Component {name}", FAIL, f"cannot be loaded ({purpose}): {exc}",
                             _fix("Run setup.bat again (it is safe to re-run). If it still fails, delete the .venv "
                                  "folder and run setup.bat.")))
    return out


def _settings():
    from private_ledger.config import ConfigError, load_settings
    try:
        return load_settings(), Check("Configuration", OK, "settings are valid")
    except ConfigError as exc:
        return None, Check("Configuration", FAIL, str(exc), "Correct or remove the PLA_... setting named above "
                                                             "(Command Prompt: set PLA_NAME=), then try again.")


def _data_folder(settings) -> list[Check]:
    d = settings.data_dir
    out = []
    try:
        d.mkdir(parents=True, exist_ok=True)
        probe = d / f".write-test-{uuid.uuid4().hex}"
        probe.write_bytes(b"ok")
        probe.unlink()
        out.append(Check("Data folder", OK, f"{d} (writable)"))
    except OSError as exc:
        out.append(Check("Data folder", FAIL, f"{d} cannot be written: {exc}",
                         ("Choose a folder you can write to: " + install.env_hint(
                             "PLA_DATA_DIR", "C:\\Users\\<you>\\PrivateLedgerData") + "; or ask IT to allow writing there."
                          if install.is_installed() else
                          "Choose a folder you can write to: in Command Prompt run  set PLA_DATA_DIR=C:\\Users\\<you>\\"
                          "PrivateLedgerData  then run.bat; or ask IT to allow writing there.")))
        return out
    if "onedrive" in str(d).lower() or "dropbox" in str(d).lower() or "google drive" in str(d).lower():
        out.append(Check("Data folder location", WARN, "the data folder is inside a cloud-synced folder",
                         "Sync tools can lock or copy half-written database files. Move it to a local folder "
                         "(set PLA_DATA_DIR) and keep backups with Export client backup instead."))
    try:
        free = shutil.disk_usage(d).free
        gb = free / 1024 ** 3
        status = FAIL if gb < 1 else WARN if gb < 5 else OK
        out.append(Check("Free disk space", status, f"{gb:.1f} GB free on the data folder's drive",
                         "" if status == OK else "Free some space: documents, search indexes and backups need room "
                                                 "(the AI models need about 5 GB more where Ollama stores them)."))
    except OSError:
        pass
    return out


def _port(settings) -> Check:
    host, port = settings.host, settings.port
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind((host, port))
            return Check("Web port", OK, f"{host}:{port} is free")
        except OSError:
            pass
    try:
        import httpx
        page = httpx.get(f"http://{host}:{port}/", timeout=2).text
        if "Private Ledger AI" in page:
            return Check("Web port", WARN, f"Private Ledger AI is already running at http://{host}:{port}",
                         "Use that window or browser tab." + ("" if install.is_installed() else
                                                              " (Or close the other run.bat window first.)"))
    except Exception:
        pass
    return Check("Web port", WARN, f"another program is using port {port}",
                 "The app starts on the next free port by itself and shows the address. To choose the port "
                 + (f"yourself: {install.env_hint('PLA_PORT', str(port + 1))}." if install.is_installed() else
                    f"yourself: in Command Prompt run  set PLA_PORT={port + 1}  then run.bat from the same window."))


def ollama_executable() -> str | None:
    found = shutil.which("ollama")
    if found:
        return found
    local = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama" / "ollama.exe"
    return str(local) if os.environ.get("LOCALAPPDATA") and local.exists() else None


def _ollama(settings) -> list[Check]:
    from private_ledger.llm.ollama import OllamaClient, OllamaError
    client = OllamaClient(settings.ollama_url, min(settings.request_timeout_s, 5), settings.allow_remote_ollama)
    try:
        version = client.version()
        models = client.installed_models()
    except OllamaError:
        exe = ollama_executable()
        if exe:
            return [Check("Ollama (local AI)", WARN, f"installed ({exe}) but not running",
                          "Start 'Ollama' from the Start menu (it appears in the system tray), then check again. "
                          "Documents, entries and reviews work without it; search, Ask and agents need it.")]
        return [Check("Ollama (local AI)", WARN, "not installed",
                      "Install 'Ollama for Windows' from https://ollama.com/download, open a NEW Command Prompt and "
                      f"run: ollama pull {settings.chat_model}  and  ollama pull {settings.embed_model}")]
    out = [Check("Ollama (local AI)", OK, f"running, version {version}")]
    for role, model in (("language model", settings.chat_model), ("search model", settings.embed_model)):
        wanted = model if ":" in model else f"{model}:latest"
        ok = wanted in models or model in models
        out.append(Check(f"AI {role}", OK if ok else WARN, f"{model} {'installed' if ok else 'is missing'}",
                         "" if ok else f"In Command Prompt run:  ollama pull {model}  (needs internet once)"))
    return out


def _ro(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    return conn


def _databases(settings) -> list[Check]:
    from private_ledger import db
    from private_ledger.controls import audit, checkpoints
    reg_path = settings.registry_path
    if not reg_path.exists():
        return [Check("Client list", OK, "no clients yet (it is created with the first client)")]
    out = []
    try:
        reg = _ro(reg_path)
        try:
            chain = audit.verify_chain(reg)
            clients = reg.execute("SELECT id, display_name FROM clients ORDER BY display_name").fetchall()
            from private_ledger.workspaces import archived_clients, registry_checkpoints
            anchors = {c["id"]: registry_checkpoints(reg, c["id"]) for c in clients}
            archived = archived_clients(reg)
        finally:
            reg.close()
    except sqlite3.Error as exc:
        return [Check("Client list", FAIL, f"cannot be read: {exc}",
                      "Restore registry.sqlite3 from your latest backup (README: Backup and recovery).")]
    out.append(Check("Client list", OK if chain.ok else FAIL,
                     f"{len(clients)} client(s); its audit trail is intact" if chain.ok else
                     f"its audit trail is BROKEN at event #{chain.first_bad_seq}",
                     "" if chain.ok else "Do not keep working: restore registry.sqlite3 from a backup and investigate."))
    for c in clients:
        name = f"Client '{c['display_name']}'"
        path = settings.clients_dir / c["id"] / "client.sqlite3"
        if c["id"] in archived:          # archived: checked where it is kept (data/archived/...)
            name += " (archived)"
            path = settings.archived_dir / str(archived[c["id"]].get("folder", "")) / "client.sqlite3"
        if not path.exists():
            out.append(Check(name, FAIL, f"its folder or database is missing ({path.parent})",
                             "Restore the client's folder from its backup (README: Backup and recovery)."))
            continue
        try:
            conn = _ro(path)
            try:
                quick = conn.execute("PRAGMA quick_check").fetchone()[0]
                version = conn.execute("PRAGMA user_version").fetchone()[0]
                chain = audit.verify_chain(conn)
                cps = checkpoints.check(conn, anchors.get(c["id"], []))
            finally:
                conn.close()
        except sqlite3.Error as exc:
            out.append(Check(name, FAIL, f"its database cannot be read: {exc}",
                             "Restore client.sqlite3 from the client's latest backup or its migration backup "
                             "(client.sqlite3.v<N>-backup-...)."))
            continue
        problems, notes = [], []
        if quick != "ok":
            problems.append(f"database damaged ({quick})")
        if version > db.SCHEMA_VERSION:
            problems.append(f"made by a newer version of the app (schema {version})")
        elif version < db.SCHEMA_VERSION:
            notes.append(f"will be upgraded from schema {version} when opened (a backup is made first)")
        if not chain.ok:
            problems.append(f"audit trail BROKEN at event #{chain.first_bad_seq}")
        if not cps.ok:
            problems.append("history differs from its independent checkpoints (rewritten)")
        detail = (f"{chain.events} audit events verified, {cps.checked} checkpoint(s) match" if not problems
                  else "; ".join(problems))
        if notes:
            detail += "; " + "; ".join(notes)
        out.append(Check(name, FAIL if problems else OK, detail,
                         "Stop using this client and restore it from a backup (README: Backup and recovery)."
                         if problems else ""))
    return out


def _privacy() -> Check:
    from private_ledger.privacy import OFFLINE_ENV
    truthy, falsy = {"1", "true", "yes", "on"}, {"0", "false", "no", "off"}

    def same(actual, wanted) -> bool:     # libraries may rewrite "1" as "True" (Gradio does): same meaning
        a, w = str(actual or "").strip().lower(), wanted.strip().lower()
        return a == w or (a in truthy and w in truthy) or (a in falsy and w in falsy)

    off = [k for k, v in OFFLINE_ENV.items() if not same(os.environ.get(k), v)]
    return Check("Offline settings", OK if not off else WARN,
                 "telemetry and update checks are switched off" if not off else f"not applied: {', '.join(off)}",
                 "" if not off else f"Start the app ({install.start_hint()}); it applies them.")


def run_checks(include_port: bool = True) -> list[Check]:
    import private_ledger  # noqa: F401  (applies the offline settings, as the app does)
    checks = _python() + _packages()
    settings, cfg = _settings()
    checks.append(cfg)
    if settings is None:
        return checks
    checks += _data_folder(settings)
    if include_port:
        checks.append(_port(settings))
    checks += _ollama(settings)
    checks += _databases(settings)
    checks.append(_privacy())
    return checks


def render(checks: list[Check]) -> str:
    lines = ["", " Private Ledger AI - installation check", " ---------------------------------------"]
    for c in checks:
        lines.append(f" [{c.status:^4}] {c.name}: {c.detail}")
        if c.fix:
            lines.append(f"        Fix: {c.fix}")
    fails, warns = sum(c.status == FAIL for c in checks), sum(c.status == WARN for c in checks)
    lines.append("")
    if fails:
        lines.append(f" RESULT: {fails} problem(s) must be fixed before using the app (see Fix above).")
    elif warns:
        lines.append(f" RESULT: ready, with {warns} warning(s). The app works; the warned parts may be limited.")
    else:
        lines.append(" RESULT: everything is ready.")
    return "\n".join(lines) + "\n"


ALREADY_RUNNING = 3


def startup_checks() -> tuple[int, str]:
    """Fast checks before run.bat starts the app: (exit code, text). 0 = start, 1 = cannot start,
    3 = the app is already running (run.bat then opens the browser instead)."""
    checks = _python() + _packages()
    settings, cfg = _settings()
    checks.append(cfg)
    if settings is not None:
        checks += [c for c in _data_folder(settings) if c.name == "Data folder"]
        port = _port(settings)
        if port.status == WARN and "already running" in port.detail:
            return ALREADY_RUNNING, f" {port.detail}. Opening it in your browser."
        note = (f" Note: {port.detail}; the app will use the next free port and show its address."
                if port.status == WARN else "")
    else:
        note = ""
    bad = [c for c in checks if c.status == FAIL]
    if not bad:
        return 0, note
    text = "\n".join(f" PROBLEM: {c.name}: {c.detail}\n   Fix: {c.fix}" for c in bad)
    return 1, text + "\n Run verify.bat for a full check."


def main() -> int:
    if "--startup" in sys.argv:
        try:
            code, text = startup_checks()
        except Exception as exc:
            from private_ledger.plain import explain
            code, text = 1, (f" PROBLEM: the start-up check could not finish. {explain(exc)}\n   Fix: "
                             f"{install.repair_hint()}.")
        if text:
            print(text)
        return code
    if "--url" in sys.argv:          # used by run.bat to open the right address
        from private_ledger.config import load_settings
        s = load_settings()
        print(f"http://{s.host}:{s.port}")
        return 0
    try:
        checks = run_checks()
    except Exception as exc:  # the checker itself must never crash without a message
        from private_ledger.plain import explain
        print(f"The installation check could not run. {explain(exc)}\nNext step: {install.repair_hint()}.",
              file=sys.stderr)
        _pause()
        return 1
    print(render(checks))
    _pause()
    return 1 if any(c.status == FAIL for c in checks) else 0


def _pause() -> None:
    """``--pause``: keep the window open (the Start-menu "Check the installation" item opens a console)."""
    if "--pause" in sys.argv:
        try:
            input("\nPress Enter to close this window.")
        except EOFError:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
