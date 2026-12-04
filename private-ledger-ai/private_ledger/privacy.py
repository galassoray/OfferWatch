"""Offline / no-telemetry enforcement.

Two layers:

1. ``apply_offline_env`` sets the documented kill switches of every dependency
   that is known to phone home (Gradio analytics, Chroma telemetry, Hugging Face
   hub) and makes sure loopback traffic never goes through a corporate proxy.
2. ``install_network_guard`` patches ``socket.connect`` so this Python process
   cannot open a connection to anything except loopback (Ollama, the local UI).
   Blocked attempts are recorded so the UI can show them.

The guard covers this process only. Ollama itself is a separate process; see the
README for how to keep it local (OLLAMA_HOST=127.0.0.1).
"""

from __future__ import annotations

import ipaddress
import os
import socket
import threading
from urllib.parse import urlparse

OFFLINE_ENV = {
    # Gradio: usage analytics + version check.
    "GRADIO_ANALYTICS_ENABLED": "False",
    # Chroma: anonymised product telemetry.
    "ANONYMIZED_TELEMETRY": "False",
    # Hugging Face hub (pulled in transitively): never reach the network.
    "HF_HUB_OFFLINE": "1",
    "HF_HUB_DISABLE_TELEMETRY": "1",
    "TRANSFORMERS_OFFLINE": "1",
    "DO_NOT_TRACK": "1",
    # OpenTelemetry (pulled in by Chroma; FastAPI >= 0.16x has built-in instrumentation that switches on
    # when a provider exists): no SDK, no exporters, no auto-configuration from the environment.
    "OTEL_SDK_DISABLED": "true",
    "OTEL_TRACES_EXPORTER": "none",
    "OTEL_METRICS_EXPORTER": "none",
    "OTEL_LOGS_EXPORTER": "none",
    "FASTAPI_OTEL_AUTO_CONFIGURE": "false",
}

_LOOPBACK_NAMES = {"localhost", "localhost.localdomain", "ip6-localhost"}


def apply_offline_env() -> None:
    """Force telemetry off. Values are overwritten, not defaulted, on purpose."""
    os.environ.update(OFFLINE_ENV)
    # Local traffic (UI <-> browser, app <-> Ollama) must never be routed through
    # an HTTP proxy: a corporate proxy would otherwise see client documents.
    for var in ("NO_PROXY", "no_proxy"):
        existing = [p for p in os.environ.get(var, "").split(",") if p.strip()]
        for host in ("localhost", "127.0.0.1", "::1"):
            if host not in existing:
                existing.append(host)
        os.environ[var] = ",".join(existing)


def is_loopback_host(host: str | None) -> bool:
    if not host:
        return False
    host = host.strip("[]").lower()
    if host in _LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def is_loopback_url(url: str) -> bool:
    return is_loopback_host(urlparse(url).hostname)


class OfflineViolation(ConnectionRefusedError):
    """Raised when code in this process tries to reach a non-loopback host."""


class _GuardState:
    def __init__(self) -> None:
        self.installed = False
        self.blocked: list[str] = []
        self.lock = threading.Lock()


GUARD = _GuardState()


def _address_allowed(family: int, address) -> bool:
    if family not in (socket.AF_INET, socket.AF_INET6):
        return True  # AF_UNIX etc. are local by definition
    host = address[0] if isinstance(address, tuple) else address
    return is_loopback_host(str(host))


def install_network_guard() -> None:
    """Refuse every outbound connection from this process except loopback."""
    with GUARD.lock:
        if GUARD.installed:
            return
        original_connect = socket.socket.connect
        original_connect_ex = socket.socket.connect_ex

        def _check(sock: socket.socket, address) -> None:
            if not _address_allowed(sock.family, address):
                desc = f"{address[0]}:{address[1]}" if isinstance(address, tuple) else str(address)
                with GUARD.lock:
                    GUARD.blocked.append(desc)
                raise OfflineViolation(f"Private Ledger AI offline guard blocked a connection to {desc}")

        def guarded_connect(self, address):
            _check(self, address)
            return original_connect(self, address)

        def guarded_connect_ex(self, address):
            _check(self, address)
            return original_connect_ex(self, address)

        socket.socket.connect = guarded_connect  # type: ignore[method-assign]
        socket.socket.connect_ex = guarded_connect_ex  # type: ignore[method-assign]
        GUARD.installed = True


def blocked_attempts() -> list[str]:
    with GUARD.lock:
        return list(GUARD.blocked)
