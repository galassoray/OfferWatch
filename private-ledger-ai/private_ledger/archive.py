"""Archive and restore client workspaces. Archiving is NOT deletion: nothing is ever deleted.

Archive (``archive_client``), in this order:

1. **Check** the client is active and the typed confirmation equals its name exactly (case-sensitive).
2. **Lock and record**: take an exclusive lock on the client's database (refused if it is in use) and,
   in the same transaction, record ``client.archived`` in the client's own audit trail.
3. **Checkpoint**: copy the client's audit head into the client list (as every export and backup does),
   so a restore can be verified against it.
4. **Move** the whole folder (database, documents, search index, reports, backups made inside it) with
   one ``rename`` from ``clients/<id>`` to ``archived/<id>`` (``archived/<id>__<time>`` if that name is
   taken). A rename moves everything or nothing.
5. **Commit** in one client-list transaction: record ``client.archived`` (name, time, actor, original
   and archived folder, file count and size) and free the name (the row's ``name_key`` becomes an
   ``archived:`` placeholder, so a new client may reuse the name). This is the point of no return.
6. **Manifest**: write ``archive.json`` into the archived folder (a readable copy of the same facts;
   the client list's audit trail stays the source of truth).

If step 2 fails nothing changed. If step 4 or 5 fails the folder is renamed back, ``client.archive_cancelled``
is recorded in the client's audit trail, and the client is exactly as usable as before.

Restore (``restore_client``) refuses, changing nothing, if the archived folder is missing or belongs to
another client, if an active client now has the same name (it never renames on its own: rename or
archive that client first), or if a folder already exists at the original place. Otherwise it moves
the folder back, restores the name in one client-list transaction that records ``client.restored``,
keeps the manifest under ``archive-history/`` and records ``client.restored`` in the client's audit trail.

Archived clients are hidden from the client list and refused by ``WorkspaceManager.get``; no posting,
matching or locking happens here. The client list's schema and triggers are unchanged (its rows are
never deleted).
"""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from private_ledger import db
from private_ledger.controls import audit
from private_ledger.workspaces import (CLIENT_ID_RE, Workspace, WorkspaceError, WorkspaceManager, anchor_checkpoint,
                                       archived_clients, local_user)

MANIFEST = "archive.json"
PLACEHOLDER = "archived:{id}:{key}"


class ArchiveError(RuntimeError):
    """A refusal or failure, explained for the user. Whatever raised it left the client as it was."""


@dataclass(frozen=True)
class ArchivedClient:
    client_id: str
    name: str
    archived_at: str
    archived_by: str
    folder: str                 # folder name under archived/
    path: Path
    files: int = 0
    bytes: int = 0
    ready: bool = True          # the folder is there and belongs to this client
    problem: str = ""


def _stamp(ts: str) -> str:
    """'2026-12-09T10:11:12...' -> '20261209T101112Z' (safe in a folder name on every system)."""
    return ts[:19].replace("-", "").replace(":", "") + "Z"


def _folder_stats(root: Path) -> tuple[int, int]:
    files = size = 0
    for p in root.rglob("*"):
        if p.is_file():
            files += 1
            size += p.stat().st_size
    return files, size


def _owner(db_path: Path) -> str | None:
    """The client id recorded inside a client database (read-only), or None."""
    if not db_path.exists():
        return None
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
        try:
            row = conn.execute("SELECT value FROM meta WHERE key = 'client_id'").fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return None
    return row[0] if row else None


def list_archived(manager: WorkspaceManager) -> list[ArchivedClient]:
    """Every archived client, newest first, with whether it can be restored as it stands (read-only)."""
    reg = db.connect(manager.settings.registry_path)
    try:
        archived = archived_clients(reg)
        names = {r["id"]: r["display_name"] for r in reg.execute("SELECT id, display_name FROM clients")}
    finally:
        reg.close()
    out = []
    for cid, d in archived.items():
        path = manager.settings.archived_dir / str(d.get("folder", ""))
        owner = _owner(path / "client.sqlite3")
        problem = ("" if owner == cid else
                   f"its folder {path} is missing" if not path.exists() else
                   f"the folder {path} does not hold this client's database")
        out.append(ArchivedClient(cid, d.get("name") or names.get(cid, cid), d.get("archived_at") or d["ts"],
                                  d.get("actor", ""), str(d.get("folder", "")), path, int(d.get("files", 0)),
                                  int(d.get("bytes", 0)), not problem, problem))
    return sorted(out, key=lambda a: a.archived_at, reverse=True)


def archive_client(manager: WorkspaceManager, client_id: str, confirm_name: str, actor: str | None = None,
                   release: Callable[[Workspace], None] | None = None) -> ArchivedClient:
    """Archive one client (see the module docstring for the steps). Raises ArchiveError, leaving the
    client unchanged and usable, when it refuses or fails."""
    actor = actor or local_user()
    try:
        ws = manager.get(client_id)
    except WorkspaceError as exc:
        raise ArchiveError(str(exc)) from exc
    if confirm_name != ws.name:
        raise ArchiveError("The name typed does not match the client's name exactly (it is case-sensitive). "
                           "Nothing was archived.")
    if release is not None:
        release(ws)
    now = audit.utc_now()
    archived_dir = manager.settings.archived_dir
    dest = archived_dir / ws.id
    if dest.exists():
        dest = archived_dir / f"{ws.id}__{_stamp(now)}"
    if dest.exists():
        raise ArchiveError("An archived folder with the same name and time already exists; try again in a moment.")
    original = ws.root
    files, size = _folder_stats(original)
    facts = {"name": ws.name, "client_id": ws.id, "archived_at": now, "original_folder": f"clients/{ws.id}",
             "folder": dest.name, "files": files, "bytes": size}

    # 2. lock the database (refuse if in use) and record the archive in the client's own audit trail
    conn = ws.connect()
    try:
        conn.execute("PRAGMA busy_timeout = 1500")
        try:
            conn.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as exc:
            raise ArchiveError(f"The client's database is in use ({exc}). Wait for any running task to finish, "
                               "then archive again. Nothing was changed.") from exc
        try:
            audit.record(conn, actor, "client.archived", f"client:{ws.id}", facts)
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()

    def cancelled(reason: str) -> None:
        try:
            c = ws.connect()
            try:
                with db.transaction(c):
                    audit.record(c, actor, "client.archive_cancelled", f"client:{ws.id}", {"reason": reason[:300]})
            finally:
                c.close()
        except Exception:      # pragma: no cover - the client is back in place either way
            pass

    # 3. checkpoint of the audit head, for verifying the client after a restore
    try:
        anchor_checkpoint(manager.settings.registry_path, ws, actor, "before archiving")
    except Exception as exc:
        cancelled(f"checkpoint failed: {exc}")
        raise ArchiveError(f"The audit checkpoint could not be recorded ({exc}). Nothing was archived.") from exc

    # 4. move the folder (all or nothing)
    try:
        archived_dir.mkdir(parents=True, exist_ok=True)
        os.rename(original, dest)
    except OSError as exc:
        cancelled(f"move failed: {exc}")
        raise ArchiveError(f"The client's folder could not be moved ({exc}). It may be open in another program "
                           "(a file explorer window, a backup or sync tool): close it and try again. Nothing was "
                           "archived; the client is still active.") from exc

    # 5. commit: record the archive in the client list and free the name
    try:
        _commit_archive(manager, ws, actor, facts)
    except Exception as exc:
        try:
            os.rename(dest, original)
        except OSError as back:     # pragma: no cover - would need the disk to fail twice in a row
            raise ArchiveError(f"Archiving failed ({exc}) and the folder could not be moved back ({back}). It is "
                               f"intact at {dest}; move it back to {original} by hand.") from exc
        cancelled(f"client list update failed: {exc}")
        raise ArchiveError(f"The client list could not be updated ({exc}). The folder was moved back; nothing was "
                           "archived and the client is still active.") from exc

    # 6. the readable manifest (best effort: the client list's audit trail is the source of truth)
    try:
        _write_json(dest / MANIFEST, {**facts, "archived_by": actor, "schema_version": db.SCHEMA_VERSION,
                                      "note": "Restore from System → Archived clients. Do not edit this folder."})
    except OSError:
        pass
    return ArchivedClient(ws.id, ws.name, now, actor, dest.name, dest, files, size)


def _commit_archive(manager: WorkspaceManager, ws: Workspace, actor: str, facts: dict) -> None:
    reg = db.connect(manager.settings.registry_path)
    try:
        with db.transaction(reg):
            reg.execute("UPDATE clients SET name_key = ? WHERE id = ?",
                        (PLACEHOLDER.format(id=ws.id, key=ws.name.casefold()), ws.id))
            audit.record(reg, actor, "client.archived", f"client:{ws.id}", facts)
    finally:
        reg.close()


def restore_client(manager: WorkspaceManager, client_id: str, actor: str | None = None,
                   release: Callable[[Workspace], None] | None = None) -> Workspace:
    """Bring an archived client back (see the module docstring). Raises ArchiveError, changing nothing,
    when it refuses or fails."""
    actor = actor or local_user()
    if not CLIENT_ID_RE.fullmatch(client_id or ""):
        raise ArchiveError("That is not a client id.")
    entry = next((a for a in list_archived(manager) if a.client_id == client_id), None)
    if entry is None:
        raise ArchiveError("That client is not archived.")
    if not entry.ready:
        raise ArchiveError(f"It cannot be restored: {entry.problem}. Nothing was changed.")
    reg = db.connect(manager.settings.registry_path)
    try:
        clash = reg.execute("SELECT display_name FROM clients WHERE name_key = ? AND id != ?",
                            (entry.name.casefold(), client_id)).fetchone()
    finally:
        reg.close()
    if clash:
        raise ArchiveError(f"An active client named {clash['display_name']!r} already exists, so {entry.name!r} "
                           "cannot be restored under its name. Rename or archive that client first, then restore. "
                           "Nothing was changed.")
    target = manager.settings.clients_dir / client_id
    if target.exists():
        raise ArchiveError(f"A folder already exists at {target}. Move it aside (do not delete it), then restore. "
                           "Nothing was changed.")
    if release is not None:
        release(Workspace(client_id, entry.name, target))
    try:
        os.rename(entry.path, target)
    except OSError as exc:
        raise ArchiveError(f"The archived folder could not be moved back ({exc}). It may be open in another "
                           "program: close it and try again. Nothing was changed.") from exc
    now = audit.utc_now()
    try:
        reg = db.connect(manager.settings.registry_path)
        try:
            with db.transaction(reg):
                reg.execute("UPDATE clients SET name_key = ? WHERE id = ?", (entry.name.casefold(), client_id))
                audit.record(reg, actor, "client.restored", f"client:{client_id}",
                             {"name": entry.name, "client_id": client_id, "restored_at": now,
                              "from_folder": f"archived/{entry.folder}", "archived_at": entry.archived_at})
        finally:
            reg.close()
    except Exception as exc:
        try:
            os.rename(target, entry.path)
        except OSError:            # pragma: no cover
            pass
        raise ArchiveError(f"The client list could not be updated ({exc}). The folder was moved back to the "
                           "archive; nothing was changed.") from exc
    manifest = target / MANIFEST
    if manifest.exists():          # kept, not deleted: archive-history/archived-<time>.json
        try:
            (target / "archive-history").mkdir(exist_ok=True)
            os.rename(manifest, target / "archive-history" / f"archived-{_stamp(entry.archived_at)}.json")
        except OSError:
            pass
    ws = manager.get(client_id)
    conn = ws.connect()
    try:
        with db.transaction(conn):
            audit.record(conn, actor, "client.restored", f"client:{client_id}",
                         {"name": entry.name, "restored_at": now, "from_folder": f"archived/{entry.folder}"})
    finally:
        conn.close()
    return ws


def _write_json(path: Path, data: dict) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)
