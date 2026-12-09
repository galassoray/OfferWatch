"""Start-up checks that turn the most common failures into one clear next step.

* the data folder cannot be written     -> say which folder and how to choose another;
* the port is taken by this app          -> it is already open: open it in the browser instead;
* the port is taken by something else    -> use the next free port and say which;
* the local AI (Ollama) is not running   -> the app still opens; say how to start it.

Only this computer is ever contacted (127.0.0.1 / the configured local host).
"""

from __future__ import annotations

import socket
import uuid
from dataclasses import dataclass
from pathlib import Path

PORT_TRIES = 10


@dataclass
class PortChoice:
    port: int | None              # None: do not start (already running, or nothing free)
    already_running: bool = False
    message: str = ""


def data_folder_problem(data_dir: Path) -> str:
    """'' if the data folder can be created and written; otherwise what to do (plain language)."""
    try:
        Path(data_dir).mkdir(parents=True, exist_ok=True)
        probe = Path(data_dir) / f".write-test-{uuid.uuid4().hex}"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return ""
    except OSError:
        from private_ledger import install
        how = (install.env_hint("PLA_DATA_DIR", "C:\\Users\\<you>\\PrivateLedgerData") if install.is_installed() else
               "In Command Prompt type  set PLA_DATA_DIR=C:\\Users\\<you>\\PrivateLedgerData  and then run run.bat from "
               "that same window")
        return (f"Private Ledger AI cannot save files in its data folder ({data_dir}). Next step: choose a folder "
                f"you can write to. {how[0].upper() + how[1:]} (or ask IT to allow writing to the folder above).")


def port_free(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
            return True
        except OSError:
            return False


def is_this_app(host: str, port: int, timeout: float = 1.5) -> bool:
    """Whether the program answering on host:port is Private Ledger AI (its page title)."""
    try:
        with socket.create_connection((host, port), timeout=timeout) as s:
            s.sendall(f"GET / HTTP/1.0\r\nHost: {host}:{port}\r\n\r\n".encode())
            s.settimeout(timeout)
            data = b""
            while len(data) < 200_000:
                chunk = s.recv(65536)
                if not chunk:
                    break
                data += chunk
                if b"Private Ledger AI" in data:
                    return True
        return False
    except OSError:
        return False


def choose_port(host: str, port: int, tries: int = PORT_TRIES) -> PortChoice:
    if port_free(host, port):
        return PortChoice(port)
    if is_this_app(host, port):
        return PortChoice(None, True, f"Private Ledger AI is already open at http://{host}:{port}. Next step: use "
                                      "that browser tab (it was opened for you). Only one copy needs to run.")
    for candidate in range(port + 1, port + 1 + tries):
        if port_free(host, candidate):
            return PortChoice(candidate, False, f"Another program is using port {port}, so Private Ledger AI "
                                                f"started on port {candidate} instead: http://{host}:{candidate}")
    from private_ledger import install
    how = (install.env_hint("PLA_PORT", "8765") if install.is_installed() else
           "in Command Prompt type  set PLA_PORT=8765  and run run.bat from that same window")
    return PortChoice(None, False, f"Ports {port} to {port + tries} are all in use by other programs. Next step: "
                                   f"close the program using them, or {how}.")


def ollama_hint(installed: bool, chat_model: str, embed_model: str) -> str:
    if installed:
        return ("The local AI (Ollama) is installed but not running. Next step: start 'Ollama' from the Start menu; "
                "the app notices within a minute. Documents, entries and reviews work without it.")
    return ("The local AI (Ollama) is not installed. Next step: install it from ollama.com/download, then in Command "
            f"Prompt run  ollama pull {chat_model}  and  ollama pull {embed_model}. Documents, entries and reviews "
            "work without it.")


def open_folder(path) -> bool:
    """Open a folder in the computer's file manager (File Explorer on Windows). False if not possible."""
    import os
    import subprocess
    import sys
    try:
        if sys.platform.startswith("win"):
            os.startfile(str(path))                              # noqa: S606 (a local folder, by design)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(path)])                 # noqa: S603,S607
        else:
            subprocess.Popen(["xdg-open", str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # noqa
        return True
    except (OSError, AttributeError):
        return False
