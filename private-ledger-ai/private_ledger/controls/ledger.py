"""Ledger reads, and the single write path used by the review queue.

``_post_approved_entry`` is private on purpose: the only caller is
``review_queue.approve``, which runs the validator and records the human
decision in the same transaction. Agents, RAG and LLM code must never import
this module's write function (enforced by tests/test_architecture.py), and the
database triggers refuse to post anything unbalanced or unapproved anyway.
"""

from __future__ import annotations

import sqlite3

from private_ledger.controls import audit
from private_ledger.controls.validation import Account, ValidatedEntry

STARTER_CHART = [
    ("1000", "Operating cash", "asset"),
    ("1100", "Accounts receivable", "asset"),
    ("1500", "Fixed assets", "asset"),
    ("2000", "Accounts payable", "liability"),
    ("2100", "Credit card payable", "liability"),
    ("2200", "Sales tax payable", "liability"),
    ("3000", "Owner's equity", "equity"),
    ("3900", "Retained earnings", "equity"),
    ("4000", "Revenue", "revenue"),
    ("5000", "Cost of goods sold", "expense"),
    ("6000", "Operating expenses", "expense"),
    ("6100", "Bank and merchant fees", "expense"),
    ("6200", "Rent", "expense"),
    ("6300", "Payroll", "expense"),
    ("6900", "Uncategorized expense", "expense"),
]


def seed_starter_chart(conn: sqlite3.Connection, actor: str) -> None:
    """Insert a generic starter chart. Must run inside a transaction."""
    conn.executemany("INSERT OR IGNORE INTO accounts (code, name, type) VALUES (?,?,?)", STARTER_CHART)
    audit.record(conn, actor, "accounts.seeded", "chart_of_accounts",
                 {"template": "starter", "accounts": len(STARTER_CHART)})


def load_chart(conn: sqlite3.Connection) -> dict[str, Account]:
    return {
        r["code"]: Account(r["code"], r["name"], r["type"], bool(r["active"]))
        for r in conn.execute("SELECT code, name, type, active FROM accounts")
    }


def _post_approved_entry(
    conn: sqlite3.Connection, proposal_id: int, entry: ValidatedEntry, reviewer: str, now: str
) -> int:
    """Write a validated, approved entry. Caller owns the transaction."""
    if not conn.in_transaction:
        raise RuntimeError("posting must happen inside the approval transaction")
    cur = conn.execute(
        "INSERT INTO journal_entries (proposal_id, entry_date, memo, status) VALUES (?,?,?, 'staging')",
        (proposal_id, entry.entry_date, entry.memo),
    )
    entry_id = int(cur.lastrowid)
    conn.executemany(
        "INSERT INTO journal_lines (entry_id, line_no, account_code, debit_cents, credit_cents, memo) VALUES (?,?,?,?,?,?)",
        [(entry_id, ln.line_no, ln.account, ln.debit_cents, ln.credit_cents, ln.memo) for ln in entry.lines],
    )
    # The je_post_rules trigger re-checks balance, line count and approval here.
    conn.execute(
        "UPDATE journal_entries SET status = 'posted', posted_by = ?, posted_at = ? WHERE id = ?",
        (reviewer, now, entry_id),
    )
    audit.record(conn, reviewer, "ledger.posted", f"journal_entry:{entry_id}",
                 {"proposal_id": proposal_id, "date": entry.entry_date, "total_cents": entry.total_cents,
                  "lines": [[ln.account, ln.debit_cents, ln.credit_cents] for ln in entry.lines]})
    return entry_id


def trial_balance(conn: sqlite3.Connection, date_from: str | None = None,
                  date_to: str | None = None) -> list[sqlite3.Row]:
    """Debit and credit totals per account from posted entries, optionally limited to entry dates
    ``date_from`` .. ``date_to`` (inclusive, YYYY-MM-DD). Read-only."""
    return conn.execute(
        """
        SELECT a.code, a.name, a.type,
               COALESCE(SUM(p.debit_cents), 0)  AS debit_cents,
               COALESCE(SUM(p.credit_cents), 0) AS credit_cents
        FROM accounts a
        LEFT JOIN (
            SELECT l.account_code, l.debit_cents, l.credit_cents
            FROM journal_lines l JOIN journal_entries e ON e.id = l.entry_id
            WHERE e.status = 'posted'
              AND (:date_from IS NULL OR e.entry_date >= :date_from)
              AND (:date_to IS NULL OR e.entry_date <= :date_to)
        ) p ON p.account_code = a.code
        GROUP BY a.code ORDER BY a.code
        """,
        {"date_from": date_from or None, "date_to": date_to or None},
    ).fetchall()
