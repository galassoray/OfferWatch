"""Per-client SQLite schema.

The ledger-integrity rules live here as SQLite triggers, so they hold even if
some future Python code (or an agent tool) tried to write to the tables
directly:

* audit_log rows can never be updated or deleted;
* proposals leave ``pending`` only once, approval needs a named reviewer, and
  the proposed payload is immutable;
* journal entries are created as ``staging``; they can only become ``posted``
  when they have >= 2 lines, debits == credits, and the source proposal is
  ``approved``; posted entries and their lines are immutable.

Amounts are stored as integer cents: no floating point anywhere in the ledger.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

SCHEMA_VERSION = 1

CLIENT_SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS documents (
    id            INTEGER PRIMARY KEY,
    sha256        TEXT NOT NULL UNIQUE,
    original_name TEXT NOT NULL,
    stored_name   TEXT NOT NULL,
    kind          TEXT NOT NULL,
    size_bytes    INTEGER NOT NULL,
    uploaded_at   TEXT NOT NULL,
    uploaded_by   TEXT NOT NULL,
    status        TEXT NOT NULL CHECK (status IN ('received','parsed','indexed','failed')),
    units         INTEGER,            -- pages (PDF) / data rows (CSV) / lines (text)
    chunks        INTEGER NOT NULL DEFAULT 0,
    embed_model   TEXT,
    warnings      TEXT,
    error         TEXT
);

CREATE TABLE IF NOT EXISTS chunks (
    id           TEXT PRIMARY KEY,
    document_id  INTEGER NOT NULL REFERENCES documents(id),
    ordinal      INTEGER NOT NULL,
    locator      TEXT NOT NULL,       -- JSON, e.g. {"page": 3} or {"rows": [2, 40]}
    label        TEXT NOT NULL,       -- human-readable locator, e.g. "p. 3"
    text         TEXT NOT NULL,
    UNIQUE (document_id, ordinal)
);

CREATE TABLE IF NOT EXISTS chat_log (
    id          INTEGER PRIMARY KEY,
    asked_at    TEXT NOT NULL,
    asked_by    TEXT NOT NULL,
    question    TEXT NOT NULL,
    answer      TEXT NOT NULL,
    chat_model  TEXT NOT NULL,
    embed_model TEXT NOT NULL,
    sources     TEXT NOT NULL         -- JSON list of chunk ids shown to the model
);

-- ---------------------------------------------------------------- audit trail
CREATE TABLE IF NOT EXISTS audit_log (
    seq        INTEGER PRIMARY KEY AUTOINCREMENT,
    ts         TEXT NOT NULL,
    actor      TEXT NOT NULL,
    action     TEXT NOT NULL,
    target     TEXT NOT NULL,
    details    TEXT NOT NULL,
    prev_hash  TEXT NOT NULL,
    hash       TEXT NOT NULL UNIQUE
);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;

-- ---------------------------------------------------------- chart of accounts
CREATE TABLE IF NOT EXISTS accounts (
    code    TEXT PRIMARY KEY,
    name    TEXT NOT NULL,
    type    TEXT NOT NULL CHECK (type IN ('asset','liability','equity','revenue','expense')),
    active  INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1))
);

-- ----------------------------------------------------------- review queue
CREATE TABLE IF NOT EXISTS proposals (
    id            INTEGER PRIMARY KEY,
    created_at    TEXT NOT NULL,
    source        TEXT NOT NULL,      -- 'agent:<name>' or 'user:<name>'
    kind          TEXT NOT NULL CHECK (kind IN ('journal_entry')),
    payload       TEXT NOT NULL,      -- JSON, exactly as proposed (immutable)
    rationale     TEXT NOT NULL DEFAULT '',
    citations     TEXT NOT NULL DEFAULT '[]',
    status        TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','rejected')),
    validation    TEXT,               -- JSON result of the deterministic validator
    decided_by    TEXT,
    decided_at    TEXT,
    decision_note TEXT
);
CREATE TRIGGER IF NOT EXISTS proposals_insert_pending BEFORE INSERT ON proposals
WHEN NEW.status <> 'pending'
BEGIN SELECT RAISE(ABORT, 'proposals must enter the queue as pending'); END;
CREATE TRIGGER IF NOT EXISTS proposals_payload_immutable BEFORE UPDATE OF payload, kind, source, created_at ON proposals
BEGIN SELECT RAISE(ABORT, 'a proposal cannot be altered once queued'); END;
CREATE TRIGGER IF NOT EXISTS proposals_decided_once BEFORE UPDATE OF status ON proposals
WHEN OLD.status <> 'pending'
BEGIN SELECT RAISE(ABORT, 'proposal already decided'); END;
CREATE TRIGGER IF NOT EXISTS proposals_need_reviewer BEFORE UPDATE OF status ON proposals
WHEN NEW.status <> 'pending' AND (NEW.decided_by IS NULL OR trim(NEW.decided_by) = '' OR NEW.decided_at IS NULL)
BEGIN SELECT RAISE(ABORT, 'a decision needs a named human reviewer'); END;
CREATE TRIGGER IF NOT EXISTS proposals_no_delete BEFORE DELETE ON proposals
BEGIN SELECT RAISE(ABORT, 'proposals are never deleted'); END;

-- ---------------------------------------------------------------- ledger
CREATE TABLE IF NOT EXISTS journal_entries (
    id          INTEGER PRIMARY KEY,
    proposal_id INTEGER NOT NULL UNIQUE REFERENCES proposals(id),
    entry_date  TEXT NOT NULL,
    memo        TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL CHECK (status IN ('staging','posted')),
    posted_by   TEXT,
    posted_at   TEXT
);
CREATE TABLE IF NOT EXISTS journal_lines (
    id           INTEGER PRIMARY KEY,
    entry_id     INTEGER NOT NULL REFERENCES journal_entries(id),
    line_no      INTEGER NOT NULL,
    account_code TEXT NOT NULL REFERENCES accounts(code),
    debit_cents  INTEGER NOT NULL DEFAULT 0 CHECK (debit_cents >= 0),
    credit_cents INTEGER NOT NULL DEFAULT 0 CHECK (credit_cents >= 0),
    memo         TEXT NOT NULL DEFAULT '',
    CHECK ((debit_cents > 0) + (credit_cents > 0) = 1),
    UNIQUE (entry_id, line_no)
);
CREATE TRIGGER IF NOT EXISTS je_insert_staging BEFORE INSERT ON journal_entries
WHEN NEW.status <> 'staging'
BEGIN SELECT RAISE(ABORT, 'journal entries are created as staging'); END;
CREATE TRIGGER IF NOT EXISTS je_post_rules BEFORE UPDATE OF status ON journal_entries
WHEN NEW.status = 'posted' AND (
       (SELECT COUNT(*) FROM journal_lines WHERE entry_id = NEW.id) < 2
    OR (SELECT COALESCE(SUM(debit_cents), 0) FROM journal_lines WHERE entry_id = NEW.id)
       <> (SELECT COALESCE(SUM(credit_cents), 0) FROM journal_lines WHERE entry_id = NEW.id)
    OR (SELECT status FROM proposals WHERE id = NEW.proposal_id) IS NOT 'approved'
    OR NEW.posted_by IS NULL OR trim(NEW.posted_by) = '' OR NEW.posted_at IS NULL)
BEGIN SELECT RAISE(ABORT, 'entry is unbalanced, has < 2 lines, or lacks human approval'); END;
CREATE TRIGGER IF NOT EXISTS je_posted_immutable BEFORE UPDATE ON journal_entries
WHEN OLD.status = 'posted'
BEGIN SELECT RAISE(ABORT, 'posted entries are immutable; post a reversing entry'); END;
CREATE TRIGGER IF NOT EXISTS je_no_delete_posted BEFORE DELETE ON journal_entries
WHEN OLD.status = 'posted'
BEGIN SELECT RAISE(ABORT, 'posted entries are immutable; post a reversing entry'); END;
CREATE TRIGGER IF NOT EXISTS jl_insert_staging BEFORE INSERT ON journal_lines
WHEN (SELECT status FROM journal_entries WHERE id = NEW.entry_id) IS NOT 'staging'
BEGIN SELECT RAISE(ABORT, 'lines can only be added to a staging entry'); END;
CREATE TRIGGER IF NOT EXISTS jl_no_update BEFORE UPDATE ON journal_lines
BEGIN SELECT RAISE(ABORT, 'journal lines are immutable'); END;
CREATE TRIGGER IF NOT EXISTS jl_no_delete_posted BEFORE DELETE ON journal_lines
WHEN (SELECT status FROM journal_entries WHERE id = OLD.entry_id) = 'posted'
BEGIN SELECT RAISE(ABORT, 'posted entries are immutable'); END;
"""

REGISTRY_SCHEMA = """
CREATE TABLE IF NOT EXISTS clients (
    id           TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    name_key     TEXT NOT NULL UNIQUE,
    created_at   TEXT NOT NULL,
    created_by   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_log (
    seq        INTEGER PRIMARY KEY AUTOINCREMENT,
    ts         TEXT NOT NULL,
    actor      TEXT NOT NULL,
    action     TEXT NOT NULL,
    target     TEXT NOT NULL,
    details    TEXT NOT NULL,
    prev_hash  TEXT NOT NULL,
    hash       TEXT NOT NULL UNIQUE
);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS clients_no_delete BEFORE DELETE ON clients
BEGIN SELECT RAISE(ABORT, 'client workspaces are archived, never deleted, in this version'); END;
"""


def connect(path: Path) -> sqlite3.Connection:
    """Autocommit connection; use ``transaction()`` for multi-statement writes."""
    conn = sqlite3.connect(str(path), isolation_level=None, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = FULL")
    return conn


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """BEGIN IMMEDIATE ... COMMIT; rollback on any exception.

    IMMEDIATE takes the write lock up front, which also serialises audit-chain
    appends (each needs the previous hash).
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def init_client_db(conn: sqlite3.Connection) -> None:
    conn.executescript(CLIENT_SCHEMA)
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")


def init_registry_db(conn: sqlite3.Connection) -> None:
    conn.executescript(REGISTRY_SCHEMA)
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
