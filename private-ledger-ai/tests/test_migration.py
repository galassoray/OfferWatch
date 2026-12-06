"""v1 -> v2 schema migration: existing client data and every v1 rule survive."""

import re
import sqlite3
from pathlib import Path

import pytest

from private_ledger import db
from private_ledger.controls import audit, review_queue
from private_ledger.workspaces import WorkspaceManager

V1_SQL = (Path(__file__).parent / "fixtures" / "client_schema_v1.sql").read_text(encoding="utf-8")
V2_SQL = (Path(__file__).parent / "fixtures" / "client_schema_v2.sql").read_text(encoding="utf-8")
V5_TRIGGERS = {"bmg_insert_rules", "bmg_record_rules", "bmg_no_delete", "bmgi_insert_rules", "bmgi_no_update",
               "bmgi_no_delete", "bm_not_in_active_group", "bmv_insert_rules", "bmv_no_update", "bmv_no_delete"}
GOOD = {"date": "2026-03-31", "memo": "fee", "lines": [{"account": "6100", "debit": "25.00"},
                                                        {"account": "1000", "credit": "25.00"}]}


def triggers(conn) -> dict[str, str]:
    return {r[0]: re.sub(r"\s+", " ", r[1]).strip() for r in
            conn.execute("SELECT name, sql FROM sqlite_master WHERE type = 'trigger'")}


@pytest.fixture
def v1_workspace(settings):
    """A workspace whose database was created by the v1 code, with a posted entry and a pending proposal."""
    m = WorkspaceManager(settings)
    ws = m.create("Legacy Co")
    ws.db_path.unlink()
    for suffix in ("-wal", "-shm"):
        Path(str(ws.db_path) + suffix).unlink(missing_ok=True)
    conn = db.connect(ws.db_path)
    conn.executescript(V1_SQL)
    conn.execute("PRAGMA user_version = 1")
    with db.transaction(conn):
        conn.execute("INSERT INTO meta VALUES ('client_id', ?)", (ws.id,))
        conn.execute("INSERT INTO accounts (code, name, type) VALUES ('1000','Cash','asset'), ('6100','Fees','expense')")
        audit.record(conn, "RG", "workspace.created", f"client:{ws.id}")
    # v1-era activity, written with the v1 schema (the review queue code is kind-agnostic for these).
    posted = review_queue.enqueue(conn, source="user:JD", kind="journal_entry", payload=GOOD)
    review_queue.approve(conn, posted, "RG")
    pending = review_queue.enqueue(conn, source="agent:journal-drafter", kind="journal_entry", payload=GOOD)
    v1_triggers = triggers(conn)
    conn.close()
    return ws, posted, pending, v1_triggers


def test_v1_database_is_backed_up_and_migrated(v1_workspace):
    ws, posted, pending, v1_triggers = v1_workspace
    conn = ws.connect()  # triggers the migration
    assert db.schema_version(conn) == db.SCHEMA_VERSION == 5
    backups = list(ws.root.glob("client.sqlite3.v1-backup-*"))
    assert len(backups) == 1
    with sqlite3.connect(backups[0]) as b:
        assert b.execute("PRAGMA user_version").fetchone()[0] == 1
        assert b.execute("SELECT COUNT(*) FROM proposals").fetchone()[0] == 2

    # Data preserved, ledger intact, chain intact and the migration is audited.
    assert review_queue.get_proposal(conn, posted)["status"] == "approved"
    assert review_queue.get_proposal(conn, pending)["status"] == "pending"
    assert conn.execute("SELECT COUNT(*) FROM journal_entries WHERE status='posted'").fetchone()[0] == 1
    assert audit.recent(conn, 1)[0]["action"] == "schema.migrated"
    assert audit.verify_chain(conn).ok
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"

    # Every v1 trigger still exists with identical text; v2 only adds.
    v2 = triggers(conn)
    for name, sql in v1_triggers.items():
        assert v2[name] == sql, name
    assert set(v2) - set(v1_triggers) == {"je_requires_journal_proposal", "bm_insert_rules", "bm_no_update",
                                          "bm_no_delete", "je_period_lock_insert", "je_period_lock_update",
                                          "accounts_code_fixed", "accounts_frozen_when_used", "accounts_no_delete",
                                          *V5_TRIGGERS}

    # v1 rules still enforced after the rebuild.
    for sql in ("UPDATE proposals SET payload='{}' WHERE id=1", "DELETE FROM proposals",
                "UPDATE journal_entries SET memo='x'", "DELETE FROM audit_log"):
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(sql)
    # And the pending v1 proposal can still be approved normally.
    assert review_queue.approve(conn, pending, "RG").status == "approved"


def test_migration_runs_once(v1_workspace):
    ws, *_ = v1_workspace
    ws.connect().close()
    ws.connect().close()
    assert len(list(ws.root.glob("client.sqlite3.v1-backup-*"))) == 1
    conn = ws.connect()
    assert [r["action"] for r in audit.recent(conn, 50)].count("schema.migrated") == 1


def test_fresh_and_migrated_schemas_have_the_same_triggers(settings, v1_workspace):
    ws, *_ = v1_workspace
    fresh = WorkspaceManager(settings).create("Fresh Co")
    assert triggers(ws.connect()) == triggers(fresh.connect())


def test_v2_database_gets_period_lock_triggers_only(settings):
    """The databases users have today (v2) upgrade to v3 by ADDING triggers; nothing else changes."""
    m = WorkspaceManager(settings)
    ws = m.create("V2 Co")
    ws.db_path.unlink()
    for suffix in ("-wal", "-shm"):
        Path(str(ws.db_path) + suffix).unlink(missing_ok=True)
    conn = db.connect(ws.db_path)
    conn.executescript(V2_SQL)
    conn.execute("PRAGMA user_version = 2")
    with db.transaction(conn):
        conn.execute("INSERT INTO meta VALUES ('client_id', ?)", (ws.id,))
        conn.execute("INSERT INTO accounts (code, name, type) VALUES ('1000','Cash','asset'), ('6100','Fees','expense')")
        audit.record(conn, "RG", "workspace.created", f"client:{ws.id}")
    pid = review_queue.enqueue(conn, source="user:JD", kind="journal_entry", payload=GOOD)
    review_queue.approve(conn, pid, "RG")
    before = triggers(conn)
    conn.close()

    conn = ws.connect()
    assert db.schema_version(conn) == db.SCHEMA_VERSION
    assert len(list(ws.root.glob("client.sqlite3.v2-backup-*"))) == 1
    after = triggers(conn)
    assert {k: v for k, v in after.items() if k in before} == before
    assert {"je_period_lock_insert", "je_period_lock_update", "accounts_code_fixed",
            "accounts_frozen_when_used", "accounts_no_delete"} <= set(after) - set(before)
    assert conn.execute("SELECT COUNT(*) FROM journal_entries WHERE status='posted'").fetchone()[0] == 1
    assert audit.verify_chain(conn).ok and audit.recent(conn, 1)[0]["action"] == "schema.migrated"

