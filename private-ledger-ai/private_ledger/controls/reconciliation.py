"""Bank reconciliation controls: read-only ledger views, the deterministic
bank-match validator, and the private writer used by the review queue.

A bank match says "statement line X is the same transaction as line Y of a
posted journal entry". It never creates or changes ledger rows. Approving one
writes a ``bank_matches`` row; SQLite triggers re-check approval, posting,
account, amount and side, and make the row immutable.

Payload of a ``bank_match`` proposal::

    {
      "account": "1000",
      "journal_line_id": 7,
      "bank_line": {
        "document_id": 3, "chunk_id": "ab12...-00001", "line_ref": "row 5",
        "date": "2026-03-28", "description": "Monthly service fee", "amount": "-25.00"
      }
    }

``amount`` is the statement amount as signed text: negative = money out of the
account (matches a credit to cash), positive = money in (matches a debit).
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation

from private_ledger.controls import audit

MATCH_WINDOW_DAYS = 10
PAYLOAD_KEYS = {"account", "journal_line_id", "bank_line"}
BANK_LINE_KEYS = {"document_id", "chunk_id", "line_ref", "date", "description", "amount"}


# ------------------------------------------------------------- amounts/text
def parse_signed_cents(value) -> int | None:
    """Exact signed cents from text like '-1,250.00', '(25.00)', '600'. None if invalid."""
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    text = str(value).strip().replace(",", "").replace("$", "").replace(" ", "")
    negative = text.startswith("(") and text.endswith(")")
    if negative:
        text = text[1:-1]
    try:
        amount = Decimal(text)
    except InvalidOperation:
        return None
    if not amount.is_finite() or amount != amount.quantize(Decimal("0.01")):
        return None
    cents = int(amount * 100)
    return -cents if negative else cents


def amount_appears_in(text: str, cents: int) -> bool:
    """True if |amount| is written in ``text`` (with or without thousands separators)."""
    whole, frac = divmod(abs(cents), 100)
    plain = f"{whole}.{frac:02d}"
    grouped = f"{whole:,}.{frac:02d}"
    for needle in {plain, grouped}:
        if re.search(rf"(?<![\d.,]){re.escape(needle)}(?![\d])", text):
            return True
    return False


# ------------------------------------------------------------- read models
@dataclass(frozen=True)
class CashLine:
    line_id: int
    entry_id: int
    entry_date: str
    memo: str
    line_memo: str
    debit_cents: int
    credit_cents: int

    @property
    def signed_cents(self) -> int:
        """Bank-side sign: debit to cash = money in (+), credit = money out (-)."""
        return self.debit_cents - self.credit_cents


def posted_lines_for_account(conn: sqlite3.Connection, account: str) -> list[CashLine]:
    rows = conn.execute(
        """
        SELECT l.id, l.entry_id, e.entry_date, e.memo, l.memo AS line_memo, l.debit_cents, l.credit_cents
        FROM journal_lines l JOIN journal_entries e ON e.id = l.entry_id
        WHERE e.status = 'posted' AND l.account_code = ?
        ORDER BY e.entry_date, l.id
        """,
        (account,),
    ).fetchall()
    return [CashLine(r["id"], r["entry_id"], r["entry_date"], r["memo"], r["line_memo"],
                     r["debit_cents"], r["credit_cents"]) for r in rows]


def claimed_keys(conn: sqlite3.Connection) -> tuple[set[int], set[tuple[int, str]]]:
    """Journal lines and statement lines already matched or awaiting review as a match."""
    lines: set[int] = set()
    bank: set[tuple[int, str]] = set()
    for r in conn.execute("SELECT journal_line_id, bank_document_id, bank_line_ref FROM bank_matches"):
        lines.add(r["journal_line_id"])
        bank.add((r["bank_document_id"], r["bank_line_ref"]))
    for r in conn.execute("SELECT payload FROM proposals WHERE kind = 'bank_match' AND status = 'pending'"):
        p = json.loads(r["payload"])
        if isinstance(p.get("journal_line_id"), int):
            lines.add(p["journal_line_id"])
        bl = p.get("bank_line") or {}
        if isinstance(bl, dict):
            bank.add((bl.get("document_id"), str(bl.get("line_ref"))))
    return lines, bank


def account_balance_cents(conn: sqlite3.Connection, account: str, as_of: str | None = None) -> int:
    sql = ("SELECT COALESCE(SUM(l.debit_cents - l.credit_cents), 0) FROM journal_lines l "
           "JOIN journal_entries e ON e.id = l.entry_id WHERE e.status = 'posted' AND l.account_code = ?")
    args: list = [account]
    if as_of:
        sql += " AND e.entry_date <= ?"
        args.append(as_of)
    return int(conn.execute(sql, args).fetchone()[0])


# --------------------------------------------------------------- validator
@dataclass
class MatchValidation:
    ok: bool
    errors: list[dict] = field(default_factory=list)
    match: dict | None = None

    def to_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True)


@dataclass(frozen=True)
class MatchContext:
    """Database facts the pure validator needs (gathered by ``match_context``)."""
    account_type: str | None
    journal_line: dict | None          # account_code, debit_cents, credit_cents, entry_date, entry_status
    chunk: dict | None                 # document_id, text
    line_already_matched: bool
    bank_line_already_matched: bool


def _err(code: str, where: str, message: str) -> dict:
    return {"code": code, "where": where, "message": message}


def validate_bank_match(payload, ctx: MatchContext, window_days: int = MATCH_WINDOW_DAYS) -> MatchValidation:
    """Pure and deterministic: same payload + same facts -> same verdict."""
    errors: list[dict] = []
    if not isinstance(payload, dict):
        return MatchValidation(False, [_err("payload_type", "", "payload must be an object")])
    for key in payload:
        if key not in PAYLOAD_KEYS:
            errors.append(_err("unknown_field", key, f"unexpected field {key!r}"))
    account = payload.get("account")
    line_id = payload.get("journal_line_id")
    bank = payload.get("bank_line")
    if not isinstance(account, str) or not account:
        errors.append(_err("account_missing", "account", "account is required"))
    elif ctx.account_type is None:
        errors.append(_err("account_unknown", "account", f"account {account} is not in the chart of accounts"))
    elif ctx.account_type != "asset":
        errors.append(_err("account_not_bank", "account", "bank matches must be against an asset (cash) account"))
    if not isinstance(line_id, int) or isinstance(line_id, bool):
        errors.append(_err("line_missing", "journal_line_id", "journal_line_id must be an integer"))
    if not isinstance(bank, dict):
        errors.append(_err("bank_line_missing", "bank_line", "bank_line must be an object"))
        return MatchValidation(False, errors)
    for key in bank:
        if key not in BANK_LINE_KEYS:
            errors.append(_err("unknown_field", f"bank_line.{key}", f"unexpected field {key!r}"))

    cents = parse_signed_cents(bank.get("amount"))
    if isinstance(bank.get("amount"), (int, float)) and not isinstance(bank.get("amount"), str):
        errors.append(_err("amount_type", "bank_line.amount", "amount must be text like \"-25.00\""))
        cents = None
    elif cents is None or cents == 0:
        errors.append(_err("amount_format", "bank_line.amount", "amount must be a non-zero number with at most 2 decimals"))
        cents = None
    try:
        bank_date = date.fromisoformat(str(bank.get("date")))
        if str(bank.get("date")) != bank_date.isoformat():
            raise ValueError
    except (TypeError, ValueError):
        errors.append(_err("date_format", "bank_line.date", "date must be YYYY-MM-DD"))
        bank_date = None
    if not isinstance(bank.get("document_id"), int) or not str(bank.get("chunk_id") or "") or not str(bank.get("line_ref") or ""):
        errors.append(_err("source_missing", "bank_line", "document_id, chunk_id and line_ref are required"))

    # Evidence: the cited chunk belongs to that document and shows the amount.
    if ctx.chunk is None:
        errors.append(_err("source_unknown", "bank_line.chunk_id", "cited statement chunk does not exist"))
    else:
        if ctx.chunk["document_id"] != bank.get("document_id"):
            errors.append(_err("source_mismatch", "bank_line.chunk_id", "chunk does not belong to that document"))
        if cents is not None and not amount_appears_in(ctx.chunk["text"], cents):
            errors.append(_err("amount_not_in_source", "bank_line.amount", "amount does not appear in the cited statement text"))

    # Ledger side: a posted line on this account, same amount and side, close in date.
    jl = ctx.journal_line
    if jl is None:
        errors.append(_err("line_unknown", "journal_line_id", "journal line does not exist"))
    else:
        if jl["entry_status"] != "posted":
            errors.append(_err("line_not_posted", "journal_line_id", "journal line is not part of a posted entry"))
        if jl["account_code"] != account:
            errors.append(_err("line_account", "journal_line_id", f"journal line is on account {jl['account_code']}, not {account}"))
        if cents is not None:
            ledger_signed = jl["debit_cents"] - jl["credit_cents"]
            if ledger_signed != cents:
                errors.append(_err("amount_mismatch", "bank_line.amount",
                                   f"statement {cents / 100:.2f} vs ledger {ledger_signed / 100:.2f} (sign = direction)"))
        if bank_date is not None:
            gap = abs((date.fromisoformat(jl["entry_date"]) - bank_date).days)
            if gap > window_days:
                errors.append(_err("date_window", "bank_line.date", f"{gap} days apart (limit {window_days})"))
    if ctx.line_already_matched:
        errors.append(_err("line_already_matched", "journal_line_id", "journal line is already matched"))
    if ctx.bank_line_already_matched:
        errors.append(_err("bank_line_already_matched", "bank_line", "statement line is already matched"))

    if errors:
        return MatchValidation(False, errors)
    return MatchValidation(True, [], {
        "account": account, "journal_line_id": line_id, "document_id": bank["document_id"],
        "chunk_id": bank["chunk_id"], "line_ref": str(bank["line_ref"]), "date": bank_date.isoformat(),
        "description": str(bank.get("description") or "")[:300], "amount_cents": cents,
    })


def match_context(conn: sqlite3.Connection, payload) -> MatchContext:
    """Gather the facts for ``validate_bank_match`` from the client database (read-only)."""
    p = payload if isinstance(payload, dict) else {}
    bank = p.get("bank_line") if isinstance(p.get("bank_line"), dict) else {}
    acct = conn.execute("SELECT type FROM accounts WHERE code = ?", (str(p.get("account")),)).fetchone()
    jl = None
    if isinstance(p.get("journal_line_id"), int):
        row = conn.execute(
            "SELECT l.account_code, l.debit_cents, l.credit_cents, e.entry_date, e.status AS entry_status "
            "FROM journal_lines l JOIN journal_entries e ON e.id = l.entry_id WHERE l.id = ?",
            (p["journal_line_id"],)).fetchone()
        jl = dict(row) if row else None
    ch = conn.execute("SELECT document_id, text FROM chunks WHERE id = ?", (str(bank.get("chunk_id")),)).fetchone()
    line_taken = conn.execute("SELECT 1 FROM bank_matches WHERE journal_line_id = ?",
                              (p.get("journal_line_id"),)).fetchone() is not None
    bank_taken = conn.execute("SELECT 1 FROM bank_matches WHERE bank_document_id = ? AND bank_line_ref = ?",
                              (bank.get("document_id"), str(bank.get("line_ref")))).fetchone() is not None
    return MatchContext(acct["type"] if acct else None, jl, dict(ch) if ch else None, line_taken, bank_taken)


# ------------------------------------------------------------ write path
def _record_approved_match(conn: sqlite3.Connection, proposal_id: int, match: dict, reviewer: str, now: str) -> int:
    """Write a validated, approved match. Only ``review_queue.approve`` calls this, inside its transaction."""
    if not conn.in_transaction:
        raise RuntimeError("recording a match must happen inside the approval transaction")
    cur = conn.execute(
        "INSERT INTO bank_matches (proposal_id, journal_line_id, account_code, bank_document_id, bank_chunk_id, "
        "bank_line_ref, bank_date, bank_description, bank_amount_cents, matched_by, matched_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (proposal_id, match["journal_line_id"], match["account"], match["document_id"], match["chunk_id"],
         match["line_ref"], match["date"], match["description"], match["amount_cents"], reviewer, now),
    )
    match_id = int(cur.lastrowid)
    audit.record(conn, reviewer, "reconciliation.matched", f"bank_match:{match_id}",
                 {"proposal_id": proposal_id, "journal_line_id": match["journal_line_id"],
                  "line_ref": match["line_ref"], "amount_cents": match["amount_cents"]})
    return match_id


def statement_line_status(conn: sqlite3.Connection, document_id: int) -> dict[str, dict]:
    """Read-only: line_ref -> {"status": "matched" | "pending review", "proposal_id", "journal_line_id"}."""
    out: dict[str, dict] = {}
    for r in conn.execute("SELECT bank_line_ref, proposal_id, journal_line_id FROM bank_matches WHERE bank_document_id = ?",
                          (document_id,)):
        out[r["bank_line_ref"]] = {"status": "matched", "proposal_id": r["proposal_id"],
                                   "journal_line_id": r["journal_line_id"]}
    for r in conn.execute("SELECT id, payload FROM proposals WHERE kind = 'bank_match' AND status = 'pending'"):
        p = json.loads(r["payload"])
        bl = p.get("bank_line") if isinstance(p.get("bank_line"), dict) else {}
        if bl.get("document_id") == document_id and str(bl.get("line_ref")) not in out:
            out[str(bl.get("line_ref"))] = {"status": "pending review", "proposal_id": r["id"],
                                            "journal_line_id": p.get("journal_line_id")}
    return out


def proposal_statuses(conn: sqlite3.Connection, ids: list[int]) -> dict[int, str]:
    if not ids:
        return {}
    marks = ",".join("?" * len(ids))
    return {r["id"]: r["status"] for r in conn.execute(f"SELECT id, status FROM proposals WHERE id IN ({marks})", ids)}
