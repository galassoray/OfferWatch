"""Client backup and recovery: one verified ZIP, restore after folder deletion, never overwrite,
tampering detected, checkpoints stay honest across a restore, migrations back up first."""

import json
import shutil
import sqlite3
import zipfile

import pytest

from private_ledger import backup, db, doctor
from private_ledger.controls import audit, checkpoints, review_queue
from private_ledger.workspaces import WorkspaceManager

FEE = {"date": "2026-04-28", "memo": "Bank fee", "lines": [{"account": "6100", "debit": "25.00"},
                                                           {"account": "1000", "credit": "25.00"}]}


@pytest.fixture
def client(services, tmp_path):
    ws = services.workspaces.create("Acme Plumbing")
    conn = ws.connect()
    review_queue.approve(conn, review_queue.enqueue(conn, source="user:JD", kind="journal_entry", payload=FEE), "RG")
    doc = tmp_path / "receipt.txt"
    doc.write_text("Bank fee 25.00 on April 28 2026", encoding="utf-8")
    services.ingest(ws.id, [(doc, doc.name)])
    return services, ws


def state(ws):
    conn = ws.connect()
    try:
        return ([tuple(r) for r in conn.execute("SELECT * FROM journal_entries ORDER BY id")],
                [tuple(r) for r in conn.execute("SELECT * FROM proposals ORDER BY id")])
    finally:
        conn.close()


def test_export_is_one_verified_zip_outside_the_client_folder(client):
    services, ws = client
    conn = ws.connect()
    head_before = checkpoints.head(conn)
    r = backup.export_client_backup(services.workspaces, ws, "RG")
    assert r.path.parent == services.settings.data_dir / "backups" / ws.id and ws.root not in r.path.parents
    with zipfile.ZipFile(r.path) as z:
        names = set(z.namelist())
    assert {"manifest.json", "client/client.sqlite3"} <= names and any(n.startswith("client/documents/") for n in names)
    manifest = backup.verify_backup(r.path)
    assert manifest["client_id"] == ws.id and manifest["audit_head"] == head_before and manifest["audit_chain_ok"]
    event = audit.recent(conn, 1)[0]
    assert event["action"] == "client.backup_exported" and json.loads(event["details"])["sha256"] == r.sha256
    assert services.workspaces.checkpoints(ws.id)[-1]["reason"] == f"backup {r.path.name}"
    assert backup.list_backups(services.workspaces, ws.id)[0]["name"] == r.path.name


def test_recover_from_an_accidentally_deleted_client_folder(client):
    services, ws = client
    before = state(ws)
    r = backup.export_client_backup(services.workspaces, ws, "RG")
    shutil.rmtree(ws.root)
    assert any(c.status == "FAIL" and "missing" in c.detail for c in doctor._databases(services.settings))
    restored = backup.restore_client_backup(services.workspaces, r.path, "RG")
    entries, proposals = state(restored)
    assert (entries, proposals) == before
    conn = restored.connect()
    assert audit.verify_chain(conn).ok and audit.recent(conn, 1)[0]["action"] == "workspace.restored"
    # The checkpoint made after the snapshot is superseded by the recorded restore; earlier ones still match.
    assert checkpoints.check(conn, services.workspaces.checkpoints(ws.id)).ok
    assert all(c.status == "OK" for c in doctor._databases(services.settings))
    assert (restored.root / "documents").exists() and list((restored.root / "documents").iterdir())


def test_restore_never_overwrites_an_existing_client_folder(client):
    services, ws = client
    r = backup.export_client_backup(services.workspaces, ws, "RG")
    with pytest.raises(backup.BackupError, match="still exists.*rename that folder"):
        backup.restore_client_backup(services.workspaces, r.path, "RG")
    assert state(ws)[0]                                     # untouched


def test_damaged_or_foreign_files_are_refused(client, tmp_path):
    services, ws = client
    r = backup.export_client_backup(services.workspaces, ws, "RG")
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(r.path) as src, zipfile.ZipFile(bad, "w") as dst:
        for item in src.namelist():
            data = src.read(item)
            if item.startswith("client/documents/"):
                data += b" tampered"
            dst.writestr(item, data)
    with pytest.raises(backup.BackupError, match="does not match its checksum"):
        backup.verify_backup(bad)
    other = tmp_path / "other.zip"
    with zipfile.ZipFile(other, "w") as z:
        z.writestr("hello.txt", "hi")
    with pytest.raises(backup.BackupError, match="not a Private Ledger AI client backup"):
        backup.verify_backup(other)
    assert backup.main(["verify", str(r.path)]) == 0 and backup.main(["verify", str(other)]) == 1


def test_restore_puts_a_client_back_in_a_lost_client_list(client, settings):
    services, ws = client
    r = backup.export_client_backup(services.workspaces, ws, "RG")
    shutil.rmtree(ws.root)
    services.settings.registry_path.unlink()
    for suffix in ("-wal", "-shm"):
        (services.settings.registry_path.parent / (services.settings.registry_path.name + suffix)).unlink(missing_ok=True)
    fresh = WorkspaceManager(settings)
    restored = backup.restore_client_backup(fresh, r.path, "RG")
    assert [c.name for c in fresh.list()] == ["Acme Plumbing"] and restored.id == ws.id
    assert fresh.registry_audit_ok().ok
    reg = sqlite3.connect(settings.registry_path)
    assert reg.execute("SELECT COUNT(*) FROM audit_log WHERE action = 'workspace.restored'").fetchone()[0] == 1


def test_a_real_gap_is_still_reported_after_a_restore(client):
    """Only checkpoints AFTER the restored head are superseded; a rewrite of older history is still caught."""
    services, ws = client
    services.workspaces.anchor(ws, "RG", "before backup")
    r = backup.export_client_backup(services.workspaces, ws, "RG")
    shutil.rmtree(ws.root)
    restored = backup.restore_client_backup(services.workspaces, r.path, "RG")
    conn = restored.connect()
    conn.execute("DROP TRIGGER audit_no_update")
    conn.execute("UPDATE audit_log SET actor = 'XX' WHERE seq = 2")
    rows = [dict(x) for x in conn.execute("SELECT * FROM audit_log ORDER BY seq")]
    prev = audit.GENESIS
    for row in rows:
        h = audit._row_hash(prev, row["ts"], row["actor"], row["action"], row["target"], row["details"])
        conn.execute("UPDATE audit_log SET prev_hash = ?, hash = ? WHERE seq = ?", (prev, h, row["seq"]))
        prev = h
    assert audit.verify_chain(conn).ok
    assert not checkpoints.check(conn, services.workspaces.checkpoints(ws.id)).ok


def test_migration_makes_a_verified_backup_before_upgrading(settings, tmp_path):
    from pathlib import Path
    v5 = (Path(__file__).parent / "fixtures" / "client_schema_v5.sql").read_text(encoding="utf-8")
    ws = WorkspaceManager(settings).create("Old Co")
    ws.db_path.unlink()
    for suffix in ("-wal", "-shm"):
        Path(str(ws.db_path) + suffix).unlink(missing_ok=True)
    conn = db.connect(ws.db_path)
    conn.executescript(v5)
    conn.execute("PRAGMA user_version = 5")
    with db.transaction(conn):
        conn.execute("INSERT INTO meta VALUES ('client_id', ?)", (ws.id,))
        audit.record(conn, "RG", "workspace.created", f"client:{ws.id}")
    conn.close()
    ws.connect().close()
    (b,) = list(ws.root.glob("client.sqlite3.v5-backup-*"))
    bconn = sqlite3.connect(b)
    assert bconn.execute("PRAGMA user_version").fetchone()[0] == 5
    assert bconn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
