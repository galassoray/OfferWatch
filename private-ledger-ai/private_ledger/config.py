"""Settings, loaded from environment variables (prefix ``PLA_``).

Nothing here is secret; nothing is ever sent anywhere.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path

from private_ledger.privacy import is_loopback_url

APP_DIR_NAME = "PrivateLedgerAI"


class ConfigError(RuntimeError):
    pass


def default_data_dir() -> Path:
    if sys.platform.startswith("win"):
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / APP_DIR_NAME
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_DIR_NAME
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "private-ledger-ai"


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    return int(raw) if raw and raw.strip() else default


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    ollama_url: str = "http://127.0.0.1:11434"
    chat_model: str = "llama3.1:8b"
    embed_model: str = "nomic-embed-text"
    chunk_size: int = 1200
    chunk_overlap: int = 150
    top_k: int = 6
    max_upload_mb: int = 100
    request_timeout_s: int = 300
    network_guard: bool = True
    allow_remote_ollama: bool = False
    allow_data_in_repo: bool = False
    host: str = "127.0.0.1"
    port: int = 7860
    ui_password: str | None = None

    @property
    def clients_dir(self) -> Path:
        return self.data_dir / "clients"

    @property
    def archived_dir(self) -> Path:
        """Archived client folders (moved here whole; never deleted). See private_ledger/archive.py."""
        return self.data_dir / "archived"

    @property
    def registry_path(self) -> Path:
        return self.data_dir / "registry.sqlite3"

    @property
    def upload_tmp_dir(self) -> Path:
        return self.data_dir / "tmp" / "uploads"


def load_settings() -> Settings:
    data_dir = Path(os.environ.get("PLA_DATA_DIR") or default_data_dir()).expanduser().resolve()
    s = Settings(
        data_dir=data_dir,
        ollama_url=os.environ.get("PLA_OLLAMA_URL", Settings.ollama_url).rstrip("/"),
        chat_model=os.environ.get("PLA_CHAT_MODEL", Settings.chat_model),
        embed_model=os.environ.get("PLA_EMBED_MODEL", Settings.embed_model),
        chunk_size=_env_int("PLA_CHUNK_SIZE", Settings.chunk_size),
        chunk_overlap=_env_int("PLA_CHUNK_OVERLAP", Settings.chunk_overlap),
        top_k=_env_int("PLA_TOP_K", Settings.top_k),
        max_upload_mb=_env_int("PLA_MAX_UPLOAD_MB", Settings.max_upload_mb),
        request_timeout_s=_env_int("PLA_REQUEST_TIMEOUT_S", Settings.request_timeout_s),
        network_guard=_env_bool("PLA_NETWORK_GUARD", True),
        allow_remote_ollama=_env_bool("PLA_ALLOW_REMOTE_OLLAMA", False),
        allow_data_in_repo=_env_bool("PLA_ALLOW_DATA_IN_REPO", False),
        port=_env_int("PLA_PORT", Settings.port),
        ui_password=os.environ.get("PLA_UI_PASSWORD") or None,
    )
    validate_settings(s)
    return s


def _inside_git_tree(path: Path) -> Path | None:
    for parent in [path, *path.parents]:
        if (parent / ".git").exists():
            return parent
    return None


def validate_settings(s: Settings) -> None:
    if not s.allow_remote_ollama and not is_loopback_url(s.ollama_url):
        raise ConfigError(
            f"PLA_OLLAMA_URL={s.ollama_url} is not a loopback address. Client documents would leave "
            "this machine. Set PLA_ALLOW_REMOTE_OLLAMA=1 only if you control that host."
        )
    if s.network_guard and s.allow_remote_ollama and not is_loopback_url(s.ollama_url):
        raise ConfigError("A remote Ollama host needs PLA_NETWORK_GUARD=0 as well (explicit opt-out).")
    if not s.allow_data_in_repo:
        repo = _inside_git_tree(s.data_dir)
        if repo is not None:
            raise ConfigError(
                f"Data folder {s.data_dir} is inside a git repository ({repo}). Client data must never "
                "be committed. Choose another PLA_DATA_DIR."
            )
    if s.chunk_overlap >= s.chunk_size:
        raise ConfigError("PLA_CHUNK_OVERLAP must be smaller than PLA_CHUNK_SIZE.")
