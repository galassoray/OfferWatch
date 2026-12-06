"""Chart of accounts import: add accounts, update unused ones, (de)activate any.

Rule (the safer of the options): an account that any journal line uses keeps its name and type
forever; only its active flag may change. Codes are never renamed and accounts are never deleted.
The same rule is enforced by SQLite triggers (schema v4), so no other code path can bypass it.

The whole import runs in one transaction with one ``accounts.imported`` audit event (actor, file
name and SHA-256, what changed, what was refused). Invalid rows are reported and not applied.
Importing creates no journal entries and no proposals.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field

from private_ledger.controls import audit
from private_ledger.db import transaction

ACCOUNT_TYPES = ("asset", "liability", "equity", "revenue", "expense")
TYPE_ALIASES = {"assets": "asset", "liabilities": "liability", "income": "revenue", "revenues": "revenue",
                "sales": "revenue", "expenses": "expense", "cost of sales": "expense", "cogs": "expense",
                "capital": "equity"}
CODE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.\-]{0,19}$")
TRUE, FALSE = {"yes", "y", "true", "1", "active"}, {"no", "n", "false", "0", "inactive"}


class ChartImportError(ValueError):
    pass


@dataclass(frozen=True)
class ChartRow:
    row: str          # "row 5"
    code: str
    name: str
    type: str
    active: str = ""  # "", yes/no...


@dataclass
class ChartImportResult:
    added: list[str] = field(default_factory=list)
    updated: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)
    rejected: list[tuple[str, str, str]] = field(default_factory=list)   # (row, code, reason)


def _used_codes(conn: sqlite3.Connection) -> set[str]:
    return {r[0] for r in conn.execute("SELECT DISTINCT account_code FROM journal_lines")}


def plan_import(conn: sqlite3.Connection, rows: list[ChartRow]) -> tuple[ChartImportResult, list[tuple]]:
    """Decide what each row does, without writing. Returns (result, operations)."""
    existing = {r["code"]: dict(r) for r in conn.execute("SELECT code, name, type, active FROM accounts")}
    used = _used_codes(conn)
    result, ops, first_seen = ChartImportResult(), [], {}
    for r in rows:
        code, name = r.code.strip(), " ".join(r.name.split())
        kind = TYPE_ALIASES.get(r.type.strip().lower(), r.type.strip().lower())
        flag = r.active.strip().lower()
        if not CODE_RE.fullmatch(code):
            result.rejected.append((r.row, code, "code must be 1-20 letters, digits, '.' or '-'"))
            continue
        if code in first_seen:
            result.rejected.append((r.row, code, f"code appears more than once (first at {first_seen[code]})"))
            continue
        first_seen[code] = r.row
        if not name or len(name) > 100:
            result.rejected.append((r.row, code, "name is required (at most 100 characters)"))
            continue
        if kind not in ACCOUNT_TYPES:
            result.rejected.append((r.row, code, f"type '{r.type}' is not one of {', '.join(ACCOUNT_TYPES)}"))
            continue
        if flag and flag not in TRUE | FALSE:
            result.rejected.append((r.row, code, f"active must be yes or no, not '{r.active}'"))
            continue
        old = existing.get(code)
        active = (1 if flag in TRUE else 0) if flag else (old["active"] if old else 1)
        if old is None:
            ops.append(("insert", code, name, kind, active))
            result.added.append(code)
            continue
        changes_identity = name != old["name"] or kind != old["type"]
        if changes_identity and code in used:
            result.rejected.append((r.row, code, "this account already has journal lines, so its name and type "
                                                 "cannot change (you may still deactivate it)"))
            continue
        if not changes_identity and active == old["active"]:
            result.unchanged.append(code)
            continue
        ops.append(("update", code, name, kind, active))
        result.updated.append(code)
    return result, ops


def import_chart(conn: sqlite3.Connection, rows: list[ChartRow], actor: str, file_name: str,
                 sha256: str) -> ChartImportResult:
    actor = " ".join(str(actor or "").split())
    if len(actor) < 2:
        raise ChartImportError("Enter your name or initials as the person importing the chart of accounts.")
    if not rows:
        raise ChartImportError("The file has no account rows.")
    with transaction(conn):
        result, ops = plan_import(conn, rows)
        for op, code, name, kind, active in ops:
            if op == "insert":
                conn.execute("INSERT INTO accounts (code, name, type, active) VALUES (?,?,?,?)",
                             (code, name, kind, active))
            else:
                conn.execute("UPDATE accounts SET name = ?, type = ?, active = ? WHERE code = ?",
                             (name, kind, active, code))
        audit.record(conn, actor, "accounts.imported", f"file:{file_name}", {
            "sha256": sha256, "rows": len(rows), "added": result.added[:500], "updated": result.updated[:500],
            "unchanged": len(result.unchanged),
            "rejected": [{"row": r, "code": c, "reason": why} for r, c, why in result.rejected[:200]]})
    return result


def chart_rows(conn: sqlite3.Connection) -> list[dict]:
    used = _used_codes(conn)
    return [{**dict(r), "used": r["code"] in used}
            for r in conn.execute("SELECT code, name, type, active FROM accounts ORDER BY code")]
