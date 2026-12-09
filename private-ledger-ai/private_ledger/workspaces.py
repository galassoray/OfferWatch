"""Isolated client workspaces.

Layout under the data folder::

    registry.sqlite3                 list of clients + app-level audit chain
    archived/<client_id>[__<time>]/  archived clients, moved here whole (see archive.py)
    clients/<client_id>/
        client.sqlite3               documents, chunks, chat log, audit, review queue, ledger
        documents/<sha256>.<ext>     original uploads, content-addressed, read-only
        vectors/                     this client's Chroma store (nothing shared)

Isolation rules:
* a client id is validated against a strict pattern before it touches a path;
* every client database records its own id; opening a folder whose database
  names a different client is refused (catches copied / swapped folders);
* the UI resolves the workspace from the selected id on *every* request; there
  is no global "current client" in server memory.
"""

from __future__ import annotations

import getpass
import json
import os
import re
import secrets
import sqlite3
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from private_ledger import db
from private_ledger.config import Settings
from private_ledger.controls import audit
from private_ledger.controls.ledger import seed_starter_chart

CLIENT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{2,62}$")


class WorkspaceError(RuntimeError):
    pass


def local_user() -> str:
    """Name of the OS user running the app, used as the default audit actor."""
    try:
        return getpass.getuser()
    except Exception:  # pragma: no cover - getuser can fail in odd Windows sessions
        return os.environ.get("USERNAME") or "local-user"


def _slug(name: str) -> str:
    text = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode("ascii").lower()
    text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    return text[:40].strip("-") or "client"


@dataclass(frozen=True)
class Workspace:
    id: str
    name: str
    root: Path

    @property
    def db_path(self) -> Path:
        return self.root / "client.sqlite3"

    @property
    def documents_dir(self) -> Path:
        return self.root / "documents"

    @property
    def vectors_dir(self) -> Path:
        return self.root / "vectors"

    def connect(self) -> sqlite3.Connection:
        conn = db.connect(self.db_path)
        row = conn.execute("SELECT value FROM meta WHERE key = 'client_id'").fetchone()
        if row is None or row["value"] != self.id:
            conn.close()
            raise WorkspaceError(
                f"Workspace folder {self.root} does not belong to client {self.id}. Refusing to open it."
            )
        if db.schema_version(conn) < db.SCHEMA_VERSION:
            conn.close()
            db.migrate_client_db(self.db_path, actor=local_user())  # backs up first
            conn = db.connect(self.db_path)
        return conn


class WorkspaceManager:
    def __init__(self, settings: Settings):
        self.settings = settings
        settings.data_dir.mkdir(parents=True, exist_ok=True)
        settings.clients_dir.mkdir(parents=True, exist_ok=True)
        conn = self._registry()
        try:
            db.init_registry_db(conn)
        finally:
            conn.close()

    def _registry(self) -> sqlite3.Connection:
        return db.connect(self.settings.registry_path)

    def _root_for(self, client_id: str) -> Path:
        if not CLIENT_ID_RE.fullmatch(client_id or ""):
            raise WorkspaceError(f"invalid client id {client_id!r}")
        root = (self.settings.clients_dir / client_id).resolve()
        if root.parent != self.settings.clients_dir.resolve():
            raise WorkspaceError("client path escapes the clients folder")
        return root

    def list(self) -> list[Workspace]:
        """Active clients (archived clients are listed by archive.list_archived)."""
        conn = self._registry()
        try:
            rows = conn.execute("SELECT id, display_name FROM clients ORDER BY display_name COLLATE NOCASE").fetchall()
            archived = archived_clients(conn)
        finally:
            conn.close()
        return [Workspace(r["id"], r["display_name"], self._root_for(r["id"])) for r in rows if r["id"] not in archived]

    def get(self, client_id: str) -> Workspace:
        root = self._root_for(client_id)
        conn = self._registry()
        try:
            row = conn.execute("SELECT id, display_name FROM clients WHERE id = ?", (client_id,)).fetchone()
            archived = row is not None and client_id in archived_clients(conn)
        finally:
            conn.close()
        if row is None:
            raise WorkspaceError(f"unknown client {client_id!r}")
        if archived:
            raise WorkspaceError(f"Client {row['display_name']!r} is archived. Restore it from System → Archived "
                                 "clients to work in it again.")
        return Workspace(row["id"], row["display_name"], root)

    def is_archived(self, client_id: str) -> bool:
        conn = self._registry()
        try:
            return client_id in archived_clients(conn)
        finally:
            conn.close()

    def create(self, display_name: str, actor: str | None = None) -> Workspace:
        actor = actor or local_user()
        display_name = " ".join((display_name or "").split())
        if len(display_name) < 2 or len(display_name) > 120:
            raise WorkspaceError("Client name must be 2-120 characters.")
        name_key = display_name.casefold()
        client_id = f"{_slug(display_name)}-{secrets.token_hex(3)}"
        root = self._root_for(client_id)

        reg = self._registry()
        try:
            if reg.execute("SELECT 1 FROM clients WHERE name_key = ?", (name_key,)).fetchone():
                raise WorkspaceError(f"A client named {display_name!r} already exists.")
            root.mkdir(parents=False, exist_ok=False)
            (root / "documents").mkdir()
            (root / "vectors").mkdir()
            conn = db.connect(root / "client.sqlite3")
            try:
                db.init_client_db(conn)
                with db.transaction(conn):
                    conn.execute("INSERT INTO meta (key, value) VALUES ('client_id', ?)", (client_id,))
                    conn.execute("INSERT INTO meta (key, value) VALUES ('display_name', ?)", (display_name,))
                    audit.record(conn, actor, "workspace.created", f"client:{client_id}", {"name": display_name})
                    seed_starter_chart(conn, actor)
            finally:
                conn.close()
            with db.transaction(reg):
                reg.execute(
                    "INSERT INTO clients (id, display_name, name_key, created_at, created_by) VALUES (?,?,?,?,?)",
                    (client_id, display_name, name_key, audit.utc_now(), actor),
                )
                audit.record(reg, actor, "workspace.created", f"client:{client_id}", {"name": display_name})
        finally:
            reg.close()
        return Workspace(client_id, display_name, root)

    # ------------------------------------------------------------ audit checkpoints
    def anchor(self, ws: "Workspace", actor: str, reason: str) -> dict | None:
        """Copy the client's audit-chain head into the client-list database (its own hash chain).
        Returns the checkpoint, or None if the client has no events."""
        return anchor_checkpoint(self.settings.registry_path, ws, actor, reason)

    def checkpoints(self, client_id: str) -> list[dict]:
        """The client's checkpoints that must still match (see controls.checkpoints.effective)."""
        conn = self._registry()
        try:
            return registry_checkpoints(conn, client_id)
        finally:
            conn.close()

    def registry_audit_ok(self) -> audit.ChainCheck:
        conn = self._registry()
        try:
            return audit.verify_chain(conn)
        finally:
            conn.close()


def anchor_checkpoint(registry_path: Path, ws: Workspace, actor: str, reason: str) -> dict | None:
    """Record the client's current audit head in the registry chain (see controls.checkpoints)."""
    from private_ledger.controls import checkpoints

    conn = ws.connect()
    try:
        cp = checkpoints.head(conn)
    finally:
        conn.close()
    if cp is None:
        return None
    reg = db.connect(registry_path)
    try:
        with db.transaction(reg):
            audit.record(reg, actor, "audit.anchored", f"client:{ws.id}", {**cp, "reason": reason[:200]})
    finally:
        reg.close()
    return cp


ARCHIVE_EVENTS = ("client.archived", "client.restored")


def archived_clients(reg: sqlite3.Connection) -> dict[str, dict]:
    """client id -> details of its archive event, for every client whose latest archive/restore event
    in the client list's (append-only, hash-chained) audit trail is ``client.archived``. Read-only.

    The archived state lives in the audit trail, not in a column: the client list's schema is unchanged
    and its row is never deleted (a trigger forbids that), so archiving is always recoverable."""
    latest: dict[str, tuple[str, dict]] = {}
    for r in reg.execute("SELECT ts, actor, action, target, details FROM audit_log WHERE action IN (?, ?) "
                         "ORDER BY seq", ARCHIVE_EVENTS):
        cid = r["target"].partition(":")[2]
        latest[cid] = (r["action"], {**json.loads(r["details"]), "ts": r["ts"], "actor": r["actor"]})
    return {cid: d for cid, (action, d) in latest.items() if action == "client.archived"}


def registry_path_for(ws: Workspace) -> Path:
    """The client-list database of the data folder this workspace lives in (data/clients/<id>)."""
    return ws.root.parent.parent / "registry.sqlite3"


def registry_checkpoints(reg: sqlite3.Connection, client_id: str) -> list[dict]:
    """Checkpoints of one client from the client list, after any recorded restores (read-only)."""
    from private_ledger.controls.checkpoints import effective

    anchors, restores = [], []
    for r in reg.execute("SELECT seq, ts, action, details FROM audit_log WHERE target = ? AND action IN "
                         "('audit.anchored', 'workspace.restored') ORDER BY seq", (f"client:{client_id}",)):
        d = {**json.loads(r["details"]), "ts": r["ts"], "reg_seq": r["seq"]}
        (anchors if r["action"] == "audit.anchored" else restores).append(d)
    return effective(anchors, restores)
