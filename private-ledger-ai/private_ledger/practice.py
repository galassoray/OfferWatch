"""Practice client: a sample workspace for learning the workflow safely.

``create_practice_workspace`` creates a separate, clearly named client and loads sample data
through the SAME paths a user would use:

* seven sample journal entries go through the bulk-upload path, so they arrive in the Review
  Queue as PENDING proposals. Nothing is posted until the user approves them;
* a sample bank statement (CSV) is uploaded like any document.

Once the entries are approved, reconciling the statement against account 1000 shows a one-to-one
match, a split deposit (one statement line = two checks), a split card purchase (two statement
lines = one entry), an outstanding check and an interest exception, and it reconciles exactly.
The practice client is isolated like any other client and does not touch real client data.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from private_ledger.controls import audit
from private_ledger.db import transaction
from private_ledger.entries import bulk_csv

PRACTICE_DIR = Path(__file__).resolve().parent / "templates" / "practice"
JOURNAL_FILE = PRACTICE_DIR / "practice_journal.csv"
STATEMENT_FILE = PRACTICE_DIR / "practice_bank_statement.csv"
PRACTICE_NAME = "Practice Co (sample data)"


@dataclass
class PracticeResult:
    client_id: str
    name: str
    queued: int
    rejected: int
    statement_status: str        # indexed | parsed | failed ...
    statement_message: str


def find_practice_clients(services) -> list[tuple[str, str]]:
    """(client id, name) of every practice client in the client list (archived ones are not listed)."""
    out = []
    for c in services.workspaces.list():
        try:
            conn = services.workspace(c.id).connect()
        except Exception:                      # an unreadable client is not a practice client we can open
            continue
        try:
            if conn.execute("SELECT 1 FROM audit_log WHERE action = 'practice.loaded' LIMIT 1").fetchone():
                out.append((c.id, c.name))
        finally:
            conn.close()
    return out


def create_practice_workspace(services, actor: str) -> PracticeResult:
    """Create a new practice client with pending sample entries and a sample statement."""
    existing = {c.name.casefold() for c in services.workspaces.list()}
    name = PRACTICE_NAME
    n = 2
    while name.casefold() in existing:
        name, n = f"{PRACTICE_NAME} {n}", n + 1
    ws = services.workspaces.create(name, actor)
    conn = ws.connect()
    try:
        with transaction(conn):
            audit.record(conn, actor, "practice.loaded", f"client:{ws.id}", {
                "journal_file": JOURNAL_FILE.name, "statement_file": STATEMENT_FILE.name,
                "note": "sample data; the entries are pending proposals until a reviewer approves them"})
    finally:
        conn.close()
    bulk = bulk_csv.process_bulk_csv(ws, JOURNAL_FILE, JOURNAL_FILE.name, actor)
    ingest = services.ingest(ws.id, [(STATEMENT_FILE, STATEMENT_FILE.name)])[0]
    return PracticeResult(ws.id, ws.name, len(bulk.queued), len(bulk.rejected), ingest.status, ingest.message)
