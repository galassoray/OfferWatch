"""Archive and restore client workspaces: never deletes, fully recoverable, atomic, isolated."""

import hashlib
import json
import os
import sqlite3

import pytest

from conftest import FakeChat, FakeEmbedder
from private_ledger import archive, db, practice
from private_ledger.controls import review_queue
from private_ledger.services import Services
from private_ledger.workspaces import WorkspaceError


def tree(root):
    """relative path -> sha256 of every file under root."""
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()}


def books(ws):
    """Everything in the client database except its audit trail (which archiving appends to)."""
    conn = ws.connect()
    try:
        return {t: [tuple(r) for r in conn.execute(f"SELECT * FROM {t} ORDER BY rowid")]
                for t in ("documents", "chunks", "proposals", "journal_entries", "journal_lines", "accounts",
                          "bank_matches", "meta")}
    finally:
        conn.close()


def events(path, action):
    conn = sqlite3.connect(path)
    try:
        return [json.loads(r[0]) for r in conn.execute("SELECT details FROM audit_log WHERE action = ? ORDER BY seq",
                                                       (action,))]
    finally:
        conn.close()


@pytest.fixture
def svc(settings, tmp_path):
    s = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat())
    ws = s.workspace(practice.create_practice_workspace(s, "RG").client_id)
    conn = ws.connect()
    review_queue.approve_batch(conn, [p["id"] for p in review_queue.list_proposals(conn)], "RG")
    note = tmp_path / "memo.txt"
    note.write_text("MEMO to file\nThe client called about April.\n", encoding="utf-8")
    s.ingest(ws.id, [(note, "memo.txt")])
    return s, ws


def test_archive_hides_the_client_and_keeps_every_file(svc):
    s, ws = svc
    before_files, before_books = tree(ws.root), books(ws)
    a = s.archive_client(ws.id, ws.name)
    assert a.path == s.settings.archived_dir / ws.id and a.files == len(before_files)
    assert not ws.root.exists() and a.path.is_dir()
    after = tree(a.path)
    # Every original file is there unchanged, except the database, which recorded the archive event.
    assert {k: v for k, v in after.items() if not k.startswith("client.sqlite3")} == \
        {k: v for k, v in before_files.items() if not k.startswith("client.sqlite3")} | \
        {"archive.json": after["archive.json"]}
    manifest = json.loads((a.path / "archive.json").read_text(encoding="utf-8"))
    assert manifest["client_id"] == ws.id and manifest["name"] == ws.name
    assert manifest["original_folder"] == f"clients/{ws.id}" and manifest["folder"] == ws.id
    # Gone from the active list; refused by get(); its row is kept; its name is free again.
    assert ws.id not in [w.id for w in s.workspaces.list()] and s.workspaces.is_archived(ws.id)
    with pytest.raises(WorkspaceError, match="is archived"):
        s.workspace(ws.id)
    reg = db.connect(s.settings.registry_path)
    row = reg.execute("SELECT display_name, name_key FROM clients WHERE id = ?", (ws.id,)).fetchone()
    reg.close()
    assert row["display_name"] == ws.name and row["name_key"].startswith(f"archived:{ws.id}:")
    assert [e["name"] for e in events(s.settings.registry_path, "client.archived")] == [ws.name]
    client_events = events(a.path / "client.sqlite3", "client.archived")
    assert client_events[0]["client_id"] == ws.id
    (listed,) = s.archived_clients()
    assert (listed.client_id, listed.name, listed.ready) == (ws.id, ws.name, True)


def test_restore_brings_everything_back_unchanged(svc):
    s, ws = svc
    before_files, before_books = tree(ws.root), books(ws)
    s.archive_client(ws.id, ws.name)
    back = s.restore_client(ws.id)
    assert back.id == ws.id and back.root == ws.root and ws.id in [w.id for w in s.workspaces.list()]
    assert books(back) == before_books                             # documents, ledger, queue, chart: identical
    restored = tree(back.root)
    for path, digest in before_files.items():
        if not path.startswith("client.sqlite3"):
            assert restored[path] == digest, path
    assert any(p.startswith("archive-history/archived-") for p in restored)      # manifest kept, not deleted
    reg = db.connect(s.settings.registry_path)
    assert reg.execute("SELECT name_key FROM clients WHERE id = ?", (ws.id,)).fetchone()[0] == ws.name.casefold()
    reg.close()
    assert events(s.settings.registry_path, "client.restored")[0]["name"] == ws.name
    assert events(back.db_path, "client.restored")
    assert s.archived_clients() == []
    # The audit trail still verifies, against the checkpoint taken before archiving too.
    from private_ledger.controls import audit, checkpoints
    conn = back.connect()
    assert audit.verify_chain(conn).ok and checkpoints.check(conn, s.workspaces.checkpoints(ws.id)).ok
    conn.close()
    assert s.ask is not None and s.store(back).count() >= 1          # the search index works again


@pytest.mark.parametrize("typed", ["", "practice co (sample data)", "Practice Co (sample data) ", "Practice Co"])
def test_a_wrong_name_does_nothing(svc, typed):
    s, ws = svc
    before = tree(ws.root)
    reg_before = events(s.settings.registry_path, "client.archived")
    with pytest.raises(archive.ArchiveError, match="does not match"):
        s.archive_client(ws.id, typed)
    assert tree(ws.root) == before and ws.id in [w.id for w in s.workspaces.list()]
    assert events(s.settings.registry_path, "client.archived") == reg_before
    assert events(ws.db_path, "client.archived") == []
    assert not s.settings.archived_dir.exists() or not any(s.settings.archived_dir.iterdir())


def test_a_failure_mid_archive_leaves_the_client_active_and_unmodified(svc, monkeypatch):
    s, ws = svc
    before_files, before_books = tree(ws.root), books(ws)

    def boom(*a, **k):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(archive, "_commit_archive", boom)            # fails after the folder was moved
    with pytest.raises(archive.ArchiveError, match="moved back"):
        s.archive_client(ws.id, ws.name)
    assert ws.root.is_dir() and not (s.settings.archived_dir / ws.id).exists()
    assert books(s.workspace(ws.id)) == before_books and ws.id in [w.id for w in s.workspaces.list()]
    after = tree(ws.root)
    assert {k: v for k, v in after.items() if not k.startswith("client.sqlite3")} == \
        {k: v for k, v in before_files.items() if not k.startswith("client.sqlite3")}
    assert events(ws.db_path, "client.archive_cancelled")[0]["reason"].startswith("client list update failed")
    assert not s.workspaces.is_archived(ws.id)
    # A move that fails (a folder open in another program on Windows) changes nothing either.
    monkeypatch.undo()
    real = os.rename
    monkeypatch.setattr(archive.os, "rename", lambda a, b: (_ for _ in ()).throw(PermissionError(13, "in use")))
    with pytest.raises(archive.ArchiveError, match="could not be moved"):
        s.archive_client(ws.id, ws.name)
    assert ws.root.is_dir() and books(s.workspace(ws.id)) == before_books
    monkeypatch.setattr(archive.os, "rename", real)
    assert s.archive_client(ws.id, ws.name).client_id == ws.id       # and it works once the cause is gone


def test_a_client_in_use_is_not_archived(svc):
    s, ws = svc
    before = books(ws)
    holder = sqlite3.connect(ws.db_path, isolation_level=None)
    holder.execute("BEGIN IMMEDIATE")                                 # another task is writing
    try:
        with pytest.raises(archive.ArchiveError, match="in use"):
            s.archive_client(ws.id, ws.name)
    finally:
        holder.execute("ROLLBACK")
        holder.close()
    assert ws.root.is_dir() and books(ws) == before and not s.workspaces.is_archived(ws.id)


def test_archiving_one_client_never_touches_another(svc, settings):
    s, ws = svc
    other = s.workspaces.create("Neighbour Co")
    reg = db.connect(s.settings.registry_path)
    other_row = tuple(reg.execute("SELECT * FROM clients WHERE id = ?", (other.id,)).fetchone())
    reg.close()
    other_files = tree(other.root)
    s.archive_client(ws.id, ws.name)
    s.restore_client(ws.id)
    s.archive_client(ws.id, ws.name)
    assert tree(other.root) == other_files and [w.id for w in s.workspaces.list()] == [other.id]
    reg = db.connect(s.settings.registry_path)
    assert tuple(reg.execute("SELECT * FROM clients WHERE id = ?", (other.id,)).fetchone()) == other_row
    reg.close()
    assert not s.workspaces.is_archived(other.id)


def test_restore_refuses_when_the_name_is_taken_by_a_new_client(svc):
    s, ws = svc
    s.archive_client(ws.id, ws.name)
    newer = s.workspaces.create(ws.name)                             # the name is free while archived
    with pytest.raises(archive.ArchiveError, match="already exists"):
        s.restore_client(ws.id)
    assert s.workspaces.is_archived(ws.id) and (s.settings.archived_dir / ws.id).is_dir()
    assert [w.id for w in s.workspaces.list()] == [newer.id]
    s.archive_client(newer.id, newer.name)                           # once the newer one is archived...
    assert s.restore_client(ws.id).id == ws.id                       # ...the original comes back
    with pytest.raises(archive.ArchiveError, match="already exists"):
        s.restore_client(newer.id)                                   # and now the newer one waits


def test_folder_collisions_long_names_missing_folders_and_empty_list(settings):
    s = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat())
    assert s.archived_clients() == []
    long_name = "Extremely Long Client Name " + "Holdings & Partners " * 5
    long_name = long_name[:120]
    ws = s.workspaces.create(long_name)
    (s.settings.archived_dir / ws.id).mkdir(parents=True)          # something already uses the plain name
    a = s.archive_client(ws.id, " ".join(long_name.split()))
    assert a.folder.startswith(f"{ws.id}__") and a.folder.endswith("Z") and a.path.is_dir()
    assert (s.settings.archived_dir / ws.id).is_dir()               # the other folder is untouched
    assert s.archived_clients()[0].name == " ".join(long_name.split())
    os.rename(a.path, a.path.with_name("moved-by-hand"))
    (entry,) = s.archived_clients()
    assert not entry.ready and "missing" in entry.problem
    with pytest.raises(archive.ArchiveError, match="missing"):
        s.restore_client(ws.id)
    os.rename(a.path.with_name("moved-by-hand"), a.path)
    assert s.restore_client(ws.id).name == " ".join(long_name.split())


def test_backup_restore_and_verify_know_about_archived_clients(svc, tmp_path):
    from private_ledger import backup, doctor
    s, ws = svc
    zip_path = backup.export_client_backup(s.workspaces, ws, "RG").path
    s.archive_client(ws.id, ws.name)
    with pytest.raises(backup.BackupError, match="archived"):
        backup.restore_client_backup(s.workspaces, zip_path, "RG")
    checks = {c.name: c for c in doctor._databases(s.settings)}
    archived_check = checks[f"Client '{ws.name}' (archived)"]
    assert archived_check.status == doctor.OK, archived_check.detail
