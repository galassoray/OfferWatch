"""Client backup (one ZIP file) and restore.

**Export** (Audit & Controls -> Backup, or ``export_client_backup``) writes one ZIP per client to
``<data folder>/backups/<client id>/`` - outside the client's own folder, so deleting that folder
does not take the backups with it. The ZIP holds:

* ``client/client.sqlite3`` - a consistent snapshot made with SQLite's backup API (safe while the
  app runs; every committed change is included, nothing half-written);
* ``client/documents/`` - the original uploaded files;
* ``client/vectors/`` - the search index (it can also be rebuilt from the database);
* ``client/reports/`` - saved workpapers and exports;
* ``manifest.json`` - client id and name, app schema version, the audit-chain head and its
  verification, the client's independent checkpoints, and the SHA-256 of every file.

The export is recorded as ``client.backup_exported`` (with the ZIP's SHA-256) and a checkpoint is
recorded in the client list. Copy the ZIP off this computer (USB drive, firm file server).

**Restore** (``python -m private_ledger.backup restore <zip>`` or ``restore.bat``) verifies every
checksum and the audit chain of the snapshot, then puts the client back. It never overwrites: if
the client's folder still exists, move it aside first (the message says how). If the client is no
longer in the client list, it is added back and the restore is recorded in the client list's
audit trail.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import sys
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path

from private_ledger import db
from private_ledger.controls import audit, checkpoints
from private_ledger.workspaces import Workspace, WorkspaceManager, local_user

FORMAT = "private-ledger-client-backup/1"
FOLDERS = ("documents", "vectors", "reports")


class BackupError(RuntimeError):
    pass


@dataclass
class BackupResult:
    path: Path
    sha256: str
    files: int
    bytes: int
    audit_seq: int


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def backups_dir(manager: WorkspaceManager, client_id: str) -> Path:
    return manager.settings.data_dir / "backups" / client_id


def list_backups(manager: WorkspaceManager, client_id: str) -> list[dict]:
    d = backups_dir(manager, client_id)
    out = []
    for p in sorted(d.glob("*.zip"), reverse=True) if d.exists() else []:
        out.append({"name": p.name, "path": p, "bytes": p.stat().st_size})
    return out


def export_client_backup(manager: WorkspaceManager, ws: Workspace, actor: str) -> BackupResult:
    stamp = audit.utc_now()[:19].replace(":", "").replace("-", "")
    target_dir = backups_dir(manager, ws.id)
    target_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=manager.settings.data_dir) as tmp:
        staging = Path(tmp) / "client"
        staging.mkdir()
        src = ws.connect()
        try:
            chain = audit.verify_chain(src)
            head = checkpoints.head(src)
            dst = sqlite3.connect(str(staging / "client.sqlite3"))
            try:
                src.backup(dst)
                version = dst.execute("PRAGMA user_version").fetchone()[0]
            finally:
                dst.close()
        finally:
            src.close()
        for folder in FOLDERS:
            if (ws.root / folder).exists():
                shutil.copytree(ws.root / folder, staging / folder, ignore=shutil.ignore_patterns("*.lock"))
        files = {str(p.relative_to(staging.parent)).replace("\\", "/"): _sha(p)
                 for p in sorted(staging.rglob("*")) if p.is_file()}
        manifest = {"format": FORMAT, "client_id": ws.id, "client_name": ws.name, "schema_version": version,
                    "created_at": audit.utc_now(), "created_by": actor, "audit_head": head,
                    "audit_chain_ok": chain.ok, "audit_events": chain.events,
                    "checkpoints": manager.checkpoints(ws.id), "files": files}
        safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in ws.name)[:40]
        path = target_dir / f"backup-{safe}-{stamp}.zip"
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("manifest.json", json.dumps(manifest, indent=2, sort_keys=True))
            for rel in files:
                z.write(staging.parent / rel, rel)
    digest = _sha(path)
    conn = ws.connect()
    try:
        with db.transaction(conn):
            audit.record(conn, actor, "client.backup_exported", f"backup:{path.name}",
                         {"sha256": digest, "bytes": path.stat().st_size, "files": len(files),
                          "audit_head": head, "schema_version": version})
        seq = int(conn.execute("SELECT MAX(seq) FROM audit_log").fetchone()[0])
    finally:
        conn.close()
    manager.anchor(ws, actor, f"backup {path.name}")
    return BackupResult(path, digest, len(files), path.stat().st_size, seq)


def read_manifest(zip_path: Path) -> dict:
    try:
        with zipfile.ZipFile(zip_path) as z:
            manifest = json.loads(z.read("manifest.json"))
    except (OSError, KeyError, zipfile.BadZipFile, ValueError) as exc:
        raise BackupError(f"{zip_path} is not a Private Ledger AI client backup ({exc}).") from exc
    if manifest.get("format") != FORMAT:
        raise BackupError("This file is not a Private Ledger AI client backup (unknown format).")
    return manifest


def verify_backup(zip_path: Path) -> dict:
    """Check every file against the manifest and the snapshot's audit chain. Returns the manifest."""
    manifest = read_manifest(zip_path)
    with tempfile.TemporaryDirectory() as tmp, zipfile.ZipFile(zip_path) as z:
        names = set(z.namelist()) - {"manifest.json"}
        if names != set(manifest["files"]):
            raise BackupError("The backup is incomplete or has extra files; it cannot be trusted.")
        for rel, digest in manifest["files"].items():
            if hashlib.sha256(z.read(rel)).hexdigest() != digest:
                raise BackupError(f"{rel} in the backup does not match its checksum; the file is damaged.")
        z.extract("client/client.sqlite3", tmp)
        conn = sqlite3.connect(Path(tmp) / "client" / "client.sqlite3")
        conn.row_factory = sqlite3.Row
        try:
            if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise BackupError("The database inside the backup is damaged.")
            chain = audit.verify_chain(conn)
            head = checkpoints.head(conn)
        finally:
            conn.close()
    if not chain.ok:
        raise BackupError(f"The audit trail inside the backup is broken at event #{chain.first_bad_seq}.")
    if head != manifest.get("audit_head"):
        raise BackupError("The database inside the backup does not match its manifest.")
    return manifest


def restore_client_backup(manager: WorkspaceManager, zip_path: Path, actor: str | None = None) -> Workspace:
    """Put a verified backup back. Never overwrites an existing client folder."""
    actor = actor or local_user()
    manifest = verify_backup(zip_path)
    if manifest["schema_version"] > db.SCHEMA_VERSION:
        raise BackupError("This backup was made by a newer version of the app; install that version to restore it.")
    client_id = manifest["client_id"]
    if manager.is_archived(client_id):
        raise BackupError("This client is archived. Restore it from System → Archived clients instead (its folder "
                          "is kept in the archive); a backup restore would create a second copy.")
    root = manager.settings.clients_dir / client_id
    if root.exists():
        raise BackupError(f"The client's folder still exists: {root}. Close the app, rename that folder (for example "
                          f"add '.damaged' to its name) so nothing is lost, then restore again.")
    manager.settings.clients_dir.mkdir(parents=True, exist_ok=True)
    tmp = root.with_name(root.name + ".restoring")
    if tmp.exists():
        shutil.rmtree(tmp)
    with zipfile.ZipFile(zip_path) as z:
        for rel in manifest["files"]:
            out = tmp / Path(rel).relative_to("client")
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(z.read(rel))
    for folder in FOLDERS[:2]:
        (tmp / folder).mkdir(exist_ok=True)
    tmp.rename(root)
    reg = db.connect(manager.settings.registry_path)
    try:
        known = reg.execute("SELECT display_name FROM clients WHERE id = ?", (client_id,)).fetchone()
        with db.transaction(reg):
            if known is None:
                name = manifest["client_name"]
                if reg.execute("SELECT 1 FROM clients WHERE name_key = ?", (name.casefold(),)).fetchone():
                    name = f"{name} (restored {manifest['created_at'][:10]})"
                reg.execute("INSERT INTO clients (id, display_name, name_key, created_at, created_by) "
                            "VALUES (?,?,?,?,?)", (client_id, name, name.casefold(), audit.utc_now(), actor))
            audit.record(reg, actor, "workspace.restored", f"client:{client_id}",
                         {"backup": Path(zip_path).name, "audit_head": manifest.get("audit_head"),
                          "re_registered": known is None})
    finally:
        reg.close()
    ws = manager.get(client_id)
    conn = ws.connect()          # upgrades an older snapshot (with its own backup first)
    try:
        with db.transaction(conn):
            audit.record(conn, actor, "workspace.restored", f"client:{client_id}", {"backup": Path(zip_path).name})
    finally:
        conn.close()
    return ws


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[0] not in ("restore", "verify"):
        print("Usage: python -m private_ledger.backup verify <backup.zip>\n"
              "       python -m private_ledger.backup restore <backup.zip>   (close the app first)")
        return 2
    import private_ledger  # noqa: F401
    from private_ledger.config import load_settings
    try:
        if argv[0] == "verify":
            m = verify_backup(Path(argv[1]))
            print(f"OK: backup of '{m['client_name']}' from {m['created_at'][:16]} UTC is complete and intact "
                  f"({len(m['files'])} files, {m['audit_events']} audit events).")
            return 0
        ws = restore_client_backup(WorkspaceManager(load_settings()), Path(argv[1]))
        from private_ledger import install
        print(f"Restored '{ws.name}'. Next: {install.start_hint()}; it appears in the client list.")
        return 0
    except BackupError as exc:
        print(f"Not restored: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
