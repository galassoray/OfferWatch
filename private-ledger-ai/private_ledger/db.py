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

SCHEMA_VERSION = 6

# The proposals table and its triggers are shared by fresh databases and the
# v1 -> v2 migration so the trigger text is identical in both.
# v2 change: kind also allows 'bank_match' (reconciliation proposals).
# v5 change: kind also allows 'bank_match_group' (split matches) and 'bank_unmatch'.
# v6 change: kind also allows 'review_note' (a finding for a reviewer; never changes the books).
PROPOSALS_TABLE = """CREATE TABLE IF NOT EXISTS proposals (
    id            INTEGER PRIMARY KEY,
    created_at    TEXT NOT NULL,
    source        TEXT NOT NULL,      -- 'agent:<name>' or 'user:<name>'
    kind          TEXT NOT NULL CHECK (kind IN ('journal_entry','bank_match','bank_match_group','bank_unmatch','review_note')),
    payload       TEXT NOT NULL,      -- JSON, exactly as proposed (immutable)
    rationale     TEXT NOT NULL DEFAULT '',
    citations     TEXT NOT NULL DEFAULT '[]',
    status        TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','rejected')),
    validation    TEXT,               -- JSON result of the deterministic validator
    decided_by    TEXT,
    decided_at    TEXT,
    decision_note TEXT
);
"""

PROPOSALS_TRIGGERS = """CREATE TRIGGER IF NOT EXISTS proposals_insert_pending BEFORE INSERT ON proposals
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

"""

# Added in schema v2. Nothing here relaxes a v1 rule.
V2_ADDITIONS = """
-- A journal entry can only come from a journal_entry proposal (an approved
-- bank_match proposal must never be usable to post an entry).
CREATE TRIGGER IF NOT EXISTS je_requires_journal_proposal BEFORE INSERT ON journal_entries
WHEN (SELECT kind FROM proposals WHERE id = NEW.proposal_id) IS NOT 'journal_entry'
BEGIN SELECT RAISE(ABORT, 'journal entries can only come from journal_entry proposals'); END;

-- ------------------------------------------------------- bank reconciliation
-- An approved bank_match proposal records that one statement line corresponds
-- to one line of a POSTED entry. It never creates or changes ledger rows.
CREATE TABLE IF NOT EXISTS bank_matches (
    id                INTEGER PRIMARY KEY,
    proposal_id       INTEGER NOT NULL UNIQUE REFERENCES proposals(id),
    journal_line_id   INTEGER NOT NULL UNIQUE REFERENCES journal_lines(id),
    account_code      TEXT NOT NULL REFERENCES accounts(code),
    bank_document_id  INTEGER NOT NULL REFERENCES documents(id),
    bank_chunk_id     TEXT NOT NULL REFERENCES chunks(id),
    bank_line_ref     TEXT NOT NULL,
    bank_date         TEXT NOT NULL,
    bank_description  TEXT NOT NULL DEFAULT '',
    bank_amount_cents INTEGER NOT NULL CHECK (bank_amount_cents <> 0),  -- negative = withdrawal
    matched_by        TEXT NOT NULL CHECK (trim(matched_by) <> ''),
    matched_at        TEXT NOT NULL,
    UNIQUE (bank_document_id, bank_line_ref)
);
CREATE TRIGGER IF NOT EXISTS bm_insert_rules BEFORE INSERT ON bank_matches
WHEN (SELECT kind FROM proposals WHERE id = NEW.proposal_id) IS NOT 'bank_match'
  OR (SELECT status FROM proposals WHERE id = NEW.proposal_id) IS NOT 'approved'
  OR (SELECT e.status FROM journal_lines l JOIN journal_entries e ON e.id = l.entry_id
      WHERE l.id = NEW.journal_line_id) IS NOT 'posted'
  OR (SELECT account_code FROM journal_lines WHERE id = NEW.journal_line_id) IS NOT NEW.account_code
  OR NOT (
       (NEW.bank_amount_cents < 0 AND (SELECT credit_cents FROM journal_lines WHERE id = NEW.journal_line_id) = -NEW.bank_amount_cents)
    OR (NEW.bank_amount_cents > 0 AND (SELECT debit_cents  FROM journal_lines WHERE id = NEW.journal_line_id) =  NEW.bank_amount_cents))
  OR (SELECT document_id FROM chunks WHERE id = NEW.bank_chunk_id) IS NOT NEW.bank_document_id
BEGIN SELECT RAISE(ABORT, 'match needs an approved bank_match proposal and a posted line with the same account, amount and side'); END;
CREATE TRIGGER IF NOT EXISTS bm_no_update BEFORE UPDATE ON bank_matches
BEGIN SELECT RAISE(ABORT, 'bank matches are immutable'); END;
CREATE TRIGGER IF NOT EXISTS bm_no_delete BEFORE DELETE ON bank_matches
BEGIN SELECT RAISE(ABORT, 'bank matches are immutable'); END;
"""

# Added in schema v3: period lock. meta.period_lock = 'YYYY-MM-DD' means no
# journal entry dated on or before that day can be created or posted.
V3_ADDITIONS = """
CREATE TRIGGER IF NOT EXISTS je_period_lock_insert BEFORE INSERT ON journal_entries
WHEN NEW.entry_date <= (SELECT value FROM meta WHERE key = 'period_lock')
BEGIN SELECT RAISE(ABORT, 'entry date is in a locked period'); END;
CREATE TRIGGER IF NOT EXISTS je_period_lock_update BEFORE UPDATE OF entry_date, status ON journal_entries
WHEN OLD.status <> 'posted' AND NEW.entry_date <= (SELECT value FROM meta WHERE key = 'period_lock')
BEGIN SELECT RAISE(ABORT, 'entry date is in a locked period'); END;
"""

# Added in schema v4: the chart of accounts cannot be rewritten under posted history.
V4_ADDITIONS = """
CREATE TRIGGER IF NOT EXISTS accounts_code_fixed BEFORE UPDATE OF code ON accounts
WHEN NEW.code IS NOT OLD.code
BEGIN SELECT RAISE(ABORT, 'account codes cannot be changed; add a new account instead'); END;
CREATE TRIGGER IF NOT EXISTS accounts_frozen_when_used BEFORE UPDATE OF name, type ON accounts
WHEN (NEW.name IS NOT OLD.name OR NEW.type IS NOT OLD.type)
 AND EXISTS (SELECT 1 FROM journal_lines WHERE account_code = OLD.code)
BEGIN SELECT RAISE(ABORT, 'this account has journal lines; its name and type can no longer change'); END;
CREATE TRIGGER IF NOT EXISTS accounts_no_delete BEFORE DELETE ON accounts
BEGIN SELECT RAISE(ABORT, 'accounts are never deleted; deactivate them instead'); END;
"""

# Added in schema v5: split matches (one statement line <-> several ledger lines, or
# the reverse) and undoing a match. Both need an approved proposal of their own kind.
# A recorded match is never deleted: "unmatch" adds a void row that points at it, so
# the history stays. Nothing here changes a v1-v4 table or trigger.
_ACTIVE_SINGLE = "NOT EXISTS (SELECT 1 FROM bank_match_voids v WHERE v.bank_match_id = m.id)"
_ACTIVE_GROUP = ("g.status = 'recorded' AND NOT EXISTS (SELECT 1 FROM bank_match_voids v WHERE v.group_id = g.id)")
V5_ADDITIONS = """
CREATE TABLE IF NOT EXISTS bank_match_voids (
    id            INTEGER PRIMARY KEY,
    proposal_id   INTEGER NOT NULL UNIQUE REFERENCES proposals(id),
    bank_match_id INTEGER UNIQUE REFERENCES bank_matches(id),
    group_id      INTEGER UNIQUE REFERENCES bank_match_groups(id),
    reason        TEXT NOT NULL CHECK (length(trim(reason)) >= 5),
    voided_by     TEXT NOT NULL CHECK (trim(voided_by) <> ''),
    voided_at     TEXT NOT NULL,
    CHECK ((bank_match_id IS NULL) <> (group_id IS NULL))
);
CREATE TABLE IF NOT EXISTS bank_match_groups (
    id           INTEGER PRIMARY KEY,
    proposal_id  INTEGER NOT NULL UNIQUE REFERENCES proposals(id),
    account_code TEXT NOT NULL REFERENCES accounts(code),
    status       TEXT NOT NULL CHECK (status IN ('staging','recorded')),
    matched_by   TEXT NOT NULL CHECK (trim(matched_by) <> ''),
    matched_at   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS bank_match_group_items (
    id               INTEGER PRIMARY KEY,
    group_id         INTEGER NOT NULL REFERENCES bank_match_groups(id),
    journal_line_id  INTEGER REFERENCES journal_lines(id),
    bank_document_id INTEGER REFERENCES documents(id),
    bank_chunk_id    TEXT REFERENCES chunks(id),
    bank_line_ref    TEXT,
    bank_date        TEXT,
    bank_description TEXT NOT NULL DEFAULT '',
    amount_cents     INTEGER NOT NULL CHECK (amount_cents <> 0),  -- bank-side sign: negative = money out
    CHECK ((journal_line_id IS NULL) <> (bank_document_id IS NULL)),
    CHECK (bank_document_id IS NULL OR (bank_chunk_id IS NOT NULL AND bank_line_ref IS NOT NULL
                                        AND bank_date IS NOT NULL))
);
CREATE TRIGGER IF NOT EXISTS bmg_insert_rules BEFORE INSERT ON bank_match_groups
WHEN NEW.status <> 'staging'
  OR (SELECT kind FROM proposals WHERE id = NEW.proposal_id) IS NOT 'bank_match_group'
  OR (SELECT status FROM proposals WHERE id = NEW.proposal_id) IS NOT 'approved'
  OR (SELECT type FROM accounts WHERE code = NEW.account_code) IS NOT 'asset'
BEGIN SELECT RAISE(ABORT, 'a split match needs an approved bank_match_group proposal on a cash account'); END;
CREATE TRIGGER IF NOT EXISTS bmg_record_rules BEFORE UPDATE ON bank_match_groups
WHEN OLD.status <> 'staging' OR NEW.status <> 'recorded'
  OR NEW.id IS NOT OLD.id OR NEW.proposal_id IS NOT OLD.proposal_id OR NEW.account_code IS NOT OLD.account_code
  OR NEW.matched_by IS NOT OLD.matched_by OR NEW.matched_at IS NOT OLD.matched_at
  OR (SELECT COUNT(*) FROM bank_match_group_items WHERE group_id = NEW.id AND journal_line_id IS NOT NULL) < 1
  OR (SELECT COUNT(*) FROM bank_match_group_items WHERE group_id = NEW.id AND bank_document_id IS NOT NULL) < 1
  OR (SELECT SUM(amount_cents) FROM bank_match_group_items WHERE group_id = NEW.id AND journal_line_id IS NOT NULL)
     IS NOT (SELECT SUM(amount_cents) FROM bank_match_group_items WHERE group_id = NEW.id AND bank_document_id IS NOT NULL)
BEGIN SELECT RAISE(ABORT, 'a split match is immutable once recorded, and both sides must total the same'); END;
CREATE TRIGGER IF NOT EXISTS bmg_no_delete BEFORE DELETE ON bank_match_groups
BEGIN SELECT RAISE(ABORT, 'bank matches are immutable'); END;
CREATE TRIGGER IF NOT EXISTS bmgi_insert_rules BEFORE INSERT ON bank_match_group_items
WHEN (SELECT status FROM bank_match_groups WHERE id = NEW.group_id) IS NOT 'staging'
  OR (NEW.journal_line_id IS NOT NULL AND (
        (SELECT e.status FROM journal_lines l JOIN journal_entries e ON e.id = l.entry_id
         WHERE l.id = NEW.journal_line_id) IS NOT 'posted'
     OR (SELECT account_code FROM journal_lines WHERE id = NEW.journal_line_id)
        IS NOT (SELECT account_code FROM bank_match_groups WHERE id = NEW.group_id)
     OR (SELECT debit_cents - credit_cents FROM journal_lines WHERE id = NEW.journal_line_id) IS NOT NEW.amount_cents
     OR EXISTS (SELECT 1 FROM bank_matches m WHERE m.journal_line_id = NEW.journal_line_id AND """ + _ACTIVE_SINGLE + """)
     OR EXISTS (SELECT 1 FROM bank_match_group_items i JOIN bank_match_groups g ON g.id = i.group_id
                WHERE i.journal_line_id = NEW.journal_line_id AND (g.id = NEW.group_id OR (""" + _ACTIVE_GROUP + """)))))
  OR (NEW.bank_document_id IS NOT NULL AND (
        (SELECT document_id FROM chunks WHERE id = NEW.bank_chunk_id) IS NOT NEW.bank_document_id
     OR EXISTS (SELECT 1 FROM bank_matches m WHERE m.bank_document_id = NEW.bank_document_id
                AND m.bank_line_ref = NEW.bank_line_ref AND """ + _ACTIVE_SINGLE + """)
     OR EXISTS (SELECT 1 FROM bank_match_group_items i JOIN bank_match_groups g ON g.id = i.group_id
                WHERE i.bank_document_id = NEW.bank_document_id AND i.bank_line_ref = NEW.bank_line_ref
                  AND (g.id = NEW.group_id OR (""" + _ACTIVE_GROUP + """)))))
BEGIN SELECT RAISE(ABORT, 'split match item must be a posted line on this account with this amount, or a cited statement line, and not already matched'); END;
CREATE TRIGGER IF NOT EXISTS bmgi_no_update BEFORE UPDATE ON bank_match_group_items
BEGIN SELECT RAISE(ABORT, 'bank matches are immutable'); END;
CREATE TRIGGER IF NOT EXISTS bmgi_no_delete BEFORE DELETE ON bank_match_group_items
BEGIN SELECT RAISE(ABORT, 'bank matches are immutable'); END;
CREATE TRIGGER IF NOT EXISTS bm_not_in_active_group BEFORE INSERT ON bank_matches
WHEN EXISTS (SELECT 1 FROM bank_match_group_items i JOIN bank_match_groups g ON g.id = i.group_id
             WHERE (""" + _ACTIVE_GROUP + """)
               AND (i.journal_line_id = NEW.journal_line_id
                    OR (i.bank_document_id = NEW.bank_document_id AND i.bank_line_ref = NEW.bank_line_ref)))
BEGIN SELECT RAISE(ABORT, 'that line is already part of a split match'); END;
CREATE TRIGGER IF NOT EXISTS bmv_insert_rules BEFORE INSERT ON bank_match_voids
WHEN (SELECT kind FROM proposals WHERE id = NEW.proposal_id) IS NOT 'bank_unmatch'
  OR (SELECT status FROM proposals WHERE id = NEW.proposal_id) IS NOT 'approved'
  OR (NEW.bank_match_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM bank_matches WHERE id = NEW.bank_match_id))
  OR (NEW.group_id IS NOT NULL AND (SELECT status FROM bank_match_groups WHERE id = NEW.group_id) IS NOT 'recorded')
BEGIN SELECT RAISE(ABORT, 'undoing a match needs an approved bank_unmatch proposal for a recorded match'); END;
CREATE TRIGGER IF NOT EXISTS bmv_no_update BEFORE UPDATE ON bank_match_voids
BEGIN SELECT RAISE(ABORT, 'undone matches are part of the history and cannot be changed'); END;
CREATE TRIGGER IF NOT EXISTS bmv_no_delete BEFORE DELETE ON bank_match_voids
BEGIN SELECT RAISE(ABORT, 'undone matches are part of the history and cannot be changed'); END;
"""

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
""" + PROPOSALS_TABLE + PROPOSALS_TRIGGERS + """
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
""" + V2_ADDITIONS + V3_ADDITIONS + V4_ADDITIONS + V5_ADDITIONS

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


def _statements(script: str) -> list[str]:
    """Split a SQL script into complete statements (triggers contain inner ';')."""
    out, buf = [], ""
    for line in script.splitlines(keepends=True):
        if not buf and (not line.strip() or line.lstrip().startswith("--")):
            continue
        buf += line
        if sqlite3.complete_statement(buf):
            out.append(buf.strip())
            buf = ""
    if buf.strip():
        raise ValueError("incomplete SQL statement in migration script")
    return out


def schema_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def _rebuild_proposals(conn: sqlite3.Connection) -> None:
    """Widen proposals.kind. SQLite cannot alter a CHECK, so the table is rebuilt (the documented
    procedure: copy, drop, rename) and its triggers are recreated from the same text. Every row
    is copied unchanged; the caller's transaction makes it all-or-nothing."""
    cols = ("id, created_at, source, kind, payload, rationale, citations, status, validation, "
            "decided_by, decided_at, decision_note")
    conn.execute(PROPOSALS_TABLE.replace("CREATE TABLE IF NOT EXISTS proposals (", "CREATE TABLE proposals_new ("))
    conn.execute(f"INSERT INTO proposals_new ({cols}) SELECT {cols} FROM proposals")
    conn.execute("DROP TABLE proposals")
    conn.execute("ALTER TABLE proposals_new RENAME TO proposals")
    for stmt in _statements(PROPOSALS_TRIGGERS):
        conn.execute(stmt)


def _v1_to_v2(conn: sqlite3.Connection) -> None:
    """Widen proposals.kind to allow 'bank_match' and add the reconciliation table and triggers."""
    _rebuild_proposals(conn)
    for stmt in _statements(V2_ADDITIONS):
        conn.execute(stmt)


def _v2_to_v3(conn: sqlite3.Connection) -> None:
    """Add the period-lock triggers (nothing is rebuilt or relaxed)."""
    for stmt in _statements(V3_ADDITIONS):
        conn.execute(stmt)


def _v3_to_v4(conn: sqlite3.Connection) -> None:
    """Add the chart-of-accounts protection triggers (nothing is rebuilt or relaxed)."""
    for stmt in _statements(V4_ADDITIONS):
        conn.execute(stmt)


def _v4_to_v5(conn: sqlite3.Connection) -> None:
    """Allow the split-match and unmatch proposal kinds; add their tables and triggers."""
    before = conn.execute("SELECT COUNT(*) FROM proposals").fetchone()[0]
    _rebuild_proposals(conn)
    if conn.execute("SELECT COUNT(*) FROM proposals").fetchone()[0] != before:
        raise RuntimeError("proposal count changed during the v5 rebuild")
    for stmt in _statements(V5_ADDITIONS):
        conn.execute(stmt)


def _v5_to_v6(conn: sqlite3.Connection) -> None:
    """Allow the 'review_note' kind. Only the proposals CHECK changes (same rebuild as v5); no table
    or trigger is added or relaxed: posting and matching triggers already require their own kinds."""
    before = conn.execute("SELECT COUNT(*) FROM proposals").fetchone()[0]
    _rebuild_proposals(conn)
    if conn.execute("SELECT COUNT(*) FROM proposals").fetchone()[0] != before:
        raise RuntimeError("proposal count changed during the v6 rebuild")


_STEPS = {1: _v1_to_v2, 2: _v2_to_v3, 3: _v3_to_v4, 4: _v4_to_v5, 5: _v5_to_v6}


def migrate_client_db(path: Path, actor: str = "system") -> Path | None:
    """Upgrade a client database to SCHEMA_VERSION. Returns the backup path, or None if current.

    A full backup (``client.sqlite3.v<N>-backup-<UTC time>``) is written first;
    every step then runs in ONE transaction, so a failure leaves the database
    exactly as it was. The upgrade is recorded as one ``schema.migrated`` event.
    """
    from datetime import datetime, timezone

    from private_ledger.controls import audit  # local import: controls imports db

    conn = connect(path)
    try:
        version = schema_version(conn)
        if version >= SCHEMA_VERSION:
            return None
        if version not in _STEPS:
            raise RuntimeError(f"{path} has unsupported schema version {version}")
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        backup = path.with_name(f"{path.name}.v{version}-backup-{stamp}")
        dst = sqlite3.connect(str(backup))
        try:
            conn.backup(dst)
            # Never upgrade without a usable backup: re-read it before touching the original.
            if dst.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or \
                    dst.execute("PRAGMA user_version").fetchone()[0] != version:
                raise RuntimeError(f"the backup {backup.name} could not be verified; the database was not upgraded")
        finally:
            dst.close()

        conn.execute("PRAGMA foreign_keys = OFF")
        # Keep trigger/FK references to "proposals" textual during the v1 rename.
        conn.execute("PRAGMA legacy_alter_table = ON")
        try:
            with transaction(conn):
                current = schema_version(conn)
                if current >= SCHEMA_VERSION:  # migrated concurrently
                    return None
                for step in range(current, SCHEMA_VERSION):
                    _STEPS[step](conn)
                problems = conn.execute("PRAGMA foreign_key_check").fetchall()
                if problems:
                    raise RuntimeError(f"foreign key check failed after migration: {problems[:3]}")
                audit.record(conn, actor, "schema.migrated", "client_db",
                             {"from": current, "to": SCHEMA_VERSION, "backup": backup.name})
                conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        finally:
            conn.execute("PRAGMA legacy_alter_table = OFF")
            conn.execute("PRAGMA foreign_keys = ON")
        return backup
    finally:
        conn.close()
