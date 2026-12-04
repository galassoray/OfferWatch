import shutil
from pathlib import Path

import pytest

from private_ledger.config import ConfigError, Settings, validate_settings
from private_ledger.controls import audit
from private_ledger.workspaces import WorkspaceError, WorkspaceManager


def test_create_list_and_get(settings):
    m = WorkspaceManager(settings)
    a = m.create("Acme Plumbing, LLC")
    b = m.create("Zeta Dental")
    assert [w.name for w in m.list()] == ["Acme Plumbing, LLC", "Zeta Dental"]
    assert a.id.startswith("acme-plumbing-llc-")
    assert m.get(a.id).root == a.root and a.root != b.root
    for ws in (a, b):
        assert ws.db_path.exists() and ws.documents_dir.is_dir() and ws.vectors_dir.is_dir()
        conn = ws.connect()
        assert audit.verify_chain(conn).ok
        assert conn.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] > 0
    assert m.registry_audit_ok().ok


def test_duplicate_and_invalid_names(settings):
    m = WorkspaceManager(settings)
    m.create("Acme")
    with pytest.raises(WorkspaceError):
        m.create("  ACME ")
    with pytest.raises(WorkspaceError):
        m.create("x")


@pytest.mark.parametrize("bad", ["../etc", "..", "a/b", "C:\\x", "", "UPPER-case", "acme\x00"])
def test_client_ids_cannot_escape(settings, bad):
    m = WorkspaceManager(settings)
    with pytest.raises(WorkspaceError):
        m.get(bad)


def test_swapped_folder_is_refused(settings):
    m = WorkspaceManager(settings)
    a, b = m.create("Alpha Co"), m.create("Beta Co")
    # Someone copies Beta's database over Alpha's folder.
    shutil.copyfile(b.db_path, a.db_path)
    for suffix in ("-wal", "-shm"):
        Path(str(a.db_path) + suffix).unlink(missing_ok=True)
    with pytest.raises(WorkspaceError, match="does not belong"):
        a.connect()


def test_data_dir_inside_git_repo_is_refused(tmp_path):
    (tmp_path / "repo" / ".git").mkdir(parents=True)
    with pytest.raises(ConfigError, match="git repository"):
        validate_settings(Settings(data_dir=tmp_path / "repo" / "data"))


def test_remote_ollama_refused_by_default(tmp_path):
    with pytest.raises(ConfigError, match="loopback"):
        validate_settings(Settings(data_dir=tmp_path, ollama_url="http://10.0.0.5:11434"))
    validate_settings(Settings(data_dir=tmp_path, ollama_url="http://localhost:11434"))
