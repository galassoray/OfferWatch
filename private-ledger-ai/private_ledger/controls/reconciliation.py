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

Split matches (schema v5), kind ``bank_match_group``: one statement line equals
several ledger lines, or several statement lines equal one ledger line (or, after
an unmatch, a fresh one-to-one)::

    {"account": "1000", "journal_line_ids": [7, 9], "bank_lines": [{...as above...}]}

Unmatch (schema v5), kind ``bank_unmatch``: undo a recorded match. The match is
never deleted; approval adds a void row that points at it::

    {"bank_match_id": 3, "reason": "..."}     or     {"group_id": 2, "reason": "..."}

All three kinds are validated by ``validate_bank_proposal`` when queued and again,
against fresh database facts, when a named reviewer approves.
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


ACTIVE_SINGLE_SQL = ("SELECT m.* FROM bank_matches m WHERE NOT EXISTS "
                     "(SELECT 1 FROM bank_match_voids v WHERE v.bank_match_id = m.id)")
ACTIVE_GROUP_ITEMS_SQL = ("SELECT i.*, g.proposal_id FROM bank_match_group_items i JOIN bank_match_groups g "
                          "ON g.id = i.group_id WHERE g.status = 'recorded' AND NOT EXISTS "
                          "(SELECT 1 FROM bank_match_voids v WHERE v.group_id = g.id)")
MATCH_KINDS = ("bank_match", "bank_match_group")


def _payload_keys(p: dict) -> tuple[list[int], list[tuple]]:
    """Journal line ids and (document_id, line_ref) keys a match payload claims (either kind)."""
    ids = [p.get("journal_line_id")] if "journal_line_id" in p else list(p.get("journal_line_ids") or [])
    banks = [p.get("bank_line")] if "bank_line" in p else list(p.get("bank_lines") or [])
    return ([i for i in ids if isinstance(i, int)],
            [(b.get("document_id"), str(b.get("line_ref"))) for b in banks if isinstance(b, dict)])


def active_keys(conn: sqlite3.Connection) -> tuple[set[int], set[tuple[int, str]]]:
    """Journal lines and statement lines in a recorded match that has not been undone."""
    lines: set[int] = set()
    bank: set[tuple[int, str]] = set()
    for r in conn.execute(ACTIVE_SINGLE_SQL):
        lines.add(r["journal_line_id"])
        bank.add((r["bank_document_id"], r["bank_line_ref"]))
    for r in conn.execute(ACTIVE_GROUP_ITEMS_SQL):
        if r["journal_line_id"] is not None:
            lines.add(r["journal_line_id"])
        else:
            bank.add((r["bank_document_id"], r["bank_line_ref"]))
    return lines, bank


def claimed_keys(conn: sqlite3.Connection) -> tuple[set[int], set[tuple[int, str]]]:
    """Journal lines and statement lines already matched or awaiting review as a match."""
    lines, bank = active_keys(conn)
    for r in conn.execute("SELECT payload FROM proposals WHERE kind IN ('bank_match', 'bank_match_group') "
                          "AND status = 'pending'"):
        p = json.loads(r["payload"])
        if isinstance(p, dict):
            ids, banks = _payload_keys(p)
            lines.update(ids)
            bank.update(banks)
    return lines, bank


def single_match_keys(conn: sqlite3.Connection) -> tuple[set[int], set[tuple[int, str]]]:
    """Every line that ever had a one-to-one match (undone ones included). The bank_matches table keeps
    one row per line for good, so such a line can only be matched again as a split match."""
    lines: set[int] = set()
    bank: set[tuple[int, str]] = set()
    for r in conn.execute("SELECT journal_line_id, bank_document_id, bank_line_ref FROM bank_matches"):
        lines.add(r["journal_line_id"])
        bank.add((r["bank_document_id"], r["bank_line_ref"]))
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
    line_matched_before: bool = False          # had a one-to-one match that was undone
    bank_line_matched_before: bool = False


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
    if (ctx.line_matched_before and not ctx.line_already_matched) or (
            ctx.bank_line_matched_before and not ctx.bank_line_already_matched):
        errors.append(_err("matched_before", "bank_line", "this line had a match that was undone; it can only be "
                                                          "matched again as a split match (run matching again: the "
                                                          "matcher proposes it that way)"))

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
    act_lines, act_bank = active_keys(conn)
    ever_lines, ever_bank = single_match_keys(conn)
    key = (bank.get("document_id"), str(bank.get("line_ref")))
    return MatchContext(acct["type"] if acct else None, jl, dict(ch) if ch else None,
                        p.get("journal_line_id") in act_lines, key in act_bank,
                        p.get("journal_line_id") in ever_lines, key in ever_bank)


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
    """Read-only: line_ref -> {"status", "proposal_id", "journal_line_id"} for lines that are matched
    (and not undone) or awaiting review. Undone matches do not appear: those lines are open again."""
    out: dict[str, dict] = {}
    for r in conn.execute(ACTIVE_SINGLE_SQL + " AND m.bank_document_id = ?", (document_id,)):
        out[r["bank_line_ref"]] = {"status": "matched", "proposal_id": r["proposal_id"],
                                   "journal_line_id": r["journal_line_id"]}
    for r in conn.execute(ACTIVE_GROUP_ITEMS_SQL + " AND i.bank_document_id = ?", (document_id,)):
        out[r["bank_line_ref"]] = {"status": "matched (split match)", "proposal_id": r["proposal_id"],
                                   "journal_line_id": None}
    for r in conn.execute("SELECT id, kind, payload FROM proposals WHERE kind IN ('bank_match', 'bank_match_group') "
                          "AND status = 'pending' ORDER BY id"):
        p = json.loads(r["payload"])
        if not isinstance(p, dict):
            continue
        ids, banks = _payload_keys(p)
        for doc, ref in banks:
            if doc == document_id and ref not in out:
                out[ref] = {"status": "pending review" + (" (split match)" if r["kind"] == "bank_match_group" else ""),
                            "proposal_id": r["id"], "journal_line_id": ids[0] if len(ids) == 1 else None}
    return out


def proposal_statuses(conn: sqlite3.Connection, ids: list[int]) -> dict[int, str]:
    if not ids:
        return {}
    marks = ",".join("?" * len(ids))
    return {r["id"]: r["status"] for r in conn.execute(f"SELECT id, status FROM proposals WHERE id IN ({marks})", ids)}


# ---------------------------------------------------------- split matches
GROUP_KEYS = {"account", "journal_line_ids", "bank_lines"}
MAX_GROUP_SIDE = 10


@dataclass(frozen=True)
class GroupContext:
    """Database facts for ``validate_bank_match_group`` (gathered by ``group_context``)."""
    account_type: str | None
    journal_lines: dict                 # id -> account_code, debit_cents, credit_cents, entry_date, entry_status
    chunks: dict                        # chunk id -> {document_id, text}
    active_lines: frozenset = frozenset()     # journal line ids in a recorded, not undone match
    active_bank: frozenset = frozenset()      # (document_id, line_ref) in a recorded, not undone match


def _bank_line_checks(bank: dict, where: str, chunk: dict | None, errors: list[dict]):
    """Shared statement-line checks. Returns (signed cents or None, date or None)."""
    for key in bank:
        if key not in BANK_LINE_KEYS:
            errors.append(_err("unknown_field", f"{where}.{key}", f"unexpected field {key!r}"))
    raw = bank.get("amount")
    cents = parse_signed_cents(raw) if isinstance(raw, str) else None
    if not isinstance(raw, str):
        errors.append(_err("amount_type", f"{where}.amount", "amount must be text like \"-25.00\""))
    elif cents is None or cents == 0:
        errors.append(_err("amount_format", f"{where}.amount", "amount must be a non-zero number with at most 2 decimals"))
        cents = None
    try:
        when = date.fromisoformat(str(bank.get("date")))
        if str(bank.get("date")) != when.isoformat():
            raise ValueError
    except (TypeError, ValueError):
        errors.append(_err("date_format", f"{where}.date", "date must be YYYY-MM-DD"))
        when = None
    if not isinstance(bank.get("document_id"), int) or not str(bank.get("chunk_id") or "") \
            or not str(bank.get("line_ref") or ""):
        errors.append(_err("source_missing", where, "document_id, chunk_id and line_ref are required"))
    if chunk is None:
        errors.append(_err("source_unknown", f"{where}.chunk_id", "cited statement chunk does not exist"))
    else:
        if chunk["document_id"] != bank.get("document_id"):
            errors.append(_err("source_mismatch", f"{where}.chunk_id", "chunk does not belong to that document"))
        if cents is not None and not amount_appears_in(chunk["text"], cents):
            errors.append(_err("amount_not_in_source", f"{where}.amount",
                               "amount does not appear in the cited statement text"))
    return cents, when


def _int_list(value) -> list | None:
    if not isinstance(value, list) or not all(isinstance(v, int) and not isinstance(v, bool) for v in value):
        return None
    return value


def validate_bank_match_group(payload, ctx: GroupContext, window_days: int = MATCH_WINDOW_DAYS) -> MatchValidation:
    """Pure and deterministic. Every statement line is verified against its cited text, every ledger
    line must be posted on the account, all amounts run in one direction, both sides total the same,
    all dates fall within the window, and no line is already in a recorded match."""
    if not isinstance(payload, dict):
        return MatchValidation(False, [_err("payload_type", "", "payload must be an object")])
    errors: list[dict] = [_err("unknown_field", k, f"unexpected field {k!r}") for k in payload if k not in GROUP_KEYS]
    account = payload.get("account")
    if not isinstance(account, str) or not account:
        errors.append(_err("account_missing", "account", "account is required"))
    elif ctx.account_type is None:
        errors.append(_err("account_unknown", "account", f"account {account} is not in the chart of accounts"))
    elif ctx.account_type != "asset":
        errors.append(_err("account_not_bank", "account", "bank matches must be against an asset (cash) account"))
    ids = _int_list(payload.get("journal_line_ids"))
    banks = payload.get("bank_lines")
    if ids is None or not 1 <= len(ids) <= MAX_GROUP_SIDE:
        errors.append(_err("lines_missing", "journal_line_ids",
                           f"a split match needs 1 to {MAX_GROUP_SIDE} ledger lines"))
        ids = []
    elif len(set(ids)) != len(ids):
        errors.append(_err("duplicate_line", "journal_line_ids", "a journal line is listed twice"))
    if not isinstance(banks, list) or not 1 <= len(banks) <= MAX_GROUP_SIDE \
            or not all(isinstance(b, dict) for b in banks):
        errors.append(_err("bank_lines_missing", "bank_lines",
                           f"a split match needs 1 to {MAX_GROUP_SIDE} statement lines"))
        banks = []
    if len(ids) > 1 and len(banks) > 1:
        errors.append(_err("many_to_many", "", "a split match joins one statement line to several ledger lines, "
                                               "or several statement lines to one ledger line"))

    bank_out, dates, signs, seen = [], [], set(), set()
    bank_total = 0
    for n, bank in enumerate(banks):
        where = f"bank_lines[{n}]"
        cents, when = _bank_line_checks(bank, where, ctx.chunks.get(str(bank.get("chunk_id"))), errors)
        key = (bank.get("document_id"), str(bank.get("line_ref")))
        if key in seen:
            errors.append(_err("duplicate_line", where, "a statement line is listed twice"))
        seen.add(key)
        if key in ctx.active_bank:
            errors.append(_err("bank_line_already_matched", where, "statement line is already matched"))
        if cents is not None:
            bank_total += cents
            signs.add(cents > 0)
        if when is not None:
            dates.append(when)
        if cents is not None and when is not None:
            bank_out.append({"document_id": bank["document_id"], "chunk_id": bank["chunk_id"],
                             "line_ref": str(bank["line_ref"]), "date": when.isoformat(),
                             "description": str(bank.get("description") or "")[:300], "amount_cents": cents})

    ledger_out, ledger_total = [], 0
    for line_id in ids:
        where = f"journal_line_ids[{line_id}]"
        jl = ctx.journal_lines.get(line_id)
        if jl is None:
            errors.append(_err("line_unknown", where, f"journal line {line_id} does not exist"))
            continue
        if jl["entry_status"] != "posted":
            errors.append(_err("line_not_posted", where, "journal line is not part of a posted entry"))
        if jl["account_code"] != account:
            errors.append(_err("line_account", where, f"journal line is on account {jl['account_code']}, not {account}"))
        if line_id in ctx.active_lines:
            errors.append(_err("line_already_matched", where, "journal line is already matched"))
        signed = jl["debit_cents"] - jl["credit_cents"]
        ledger_total += signed
        signs.add(signed > 0)
        dates.append(date.fromisoformat(jl["entry_date"]))
        ledger_out.append({"journal_line_id": line_id, "amount_cents": signed})

    if len(signs) > 1:
        errors.append(_err("direction_mixed", "", "money in and money out cannot be combined in one match"))
    if ids and banks and ledger_total != bank_total:
        errors.append(_err("totals_differ", "", f"statement lines total {bank_total / 100:.2f}, "
                                                f"ledger lines total {ledger_total / 100:.2f}"))
    if dates and (max(dates) - min(dates)).days > window_days:
        errors.append(_err("date_window", "", f"lines are {(max(dates) - min(dates)).days} days apart "
                                              f"(limit {window_days})"))
    if errors:
        return MatchValidation(False, errors)
    return MatchValidation(True, [], {"account": account, "ledger": ledger_out, "bank": bank_out,
                                      "total_cents": bank_total})


def group_context(conn: sqlite3.Connection, payload) -> GroupContext:
    p = payload if isinstance(payload, dict) else {}
    acct = conn.execute("SELECT type FROM accounts WHERE code = ?", (str(p.get("account")),)).fetchone()
    lines = {}
    for line_id in _int_list(p.get("journal_line_ids")) or []:
        row = conn.execute(
            "SELECT l.account_code, l.debit_cents, l.credit_cents, e.entry_date, e.status AS entry_status "
            "FROM journal_lines l JOIN journal_entries e ON e.id = l.entry_id WHERE l.id = ?", (line_id,)).fetchone()
        if row:
            lines[line_id] = dict(row)
    chunks = {}
    for b in p.get("bank_lines") if isinstance(p.get("bank_lines"), list) else []:
        if isinstance(b, dict):
            ch = conn.execute("SELECT document_id, text FROM chunks WHERE id = ?", (str(b.get("chunk_id")),)).fetchone()
            if ch:
                chunks[str(b.get("chunk_id"))] = dict(ch)
    act_lines, act_bank = active_keys(conn)
    return GroupContext(acct["type"] if acct else None, lines, chunks, frozenset(act_lines), frozenset(act_bank))


def _record_approved_group(conn: sqlite3.Connection, proposal_id: int, group: dict, reviewer: str, now: str) -> int:
    """Write a validated, approved split match. Only ``review_queue.approve`` calls this, inside its
    transaction. The group is created as staging, filled, then marked recorded; the triggers check
    every item and the totals at that moment."""
    if not conn.in_transaction:
        raise RuntimeError("recording a match must happen inside the approval transaction")
    gid = int(conn.execute(
        "INSERT INTO bank_match_groups (proposal_id, account_code, status, matched_by, matched_at) "
        "VALUES (?,?, 'staging', ?,?)", (proposal_id, group["account"], reviewer, now)).lastrowid)
    for item in group["ledger"]:
        conn.execute("INSERT INTO bank_match_group_items (group_id, journal_line_id, amount_cents) VALUES (?,?,?)",
                     (gid, item["journal_line_id"], item["amount_cents"]))
    for b in group["bank"]:
        conn.execute(
            "INSERT INTO bank_match_group_items (group_id, bank_document_id, bank_chunk_id, bank_line_ref, bank_date, "
            "bank_description, amount_cents) VALUES (?,?,?,?,?,?,?)",
            (gid, b["document_id"], b["chunk_id"], b["line_ref"], b["date"], b["description"], b["amount_cents"]))
    conn.execute("UPDATE bank_match_groups SET status = 'recorded' WHERE id = ?", (gid,))
    audit.record(conn, reviewer, "reconciliation.group_matched", f"bank_match_group:{gid}",
                 {"proposal_id": proposal_id, "journal_line_ids": [i["journal_line_id"] for i in group["ledger"]],
                  "line_refs": [b["line_ref"] for b in group["bank"]], "total_cents": group["total_cents"]})
    return gid


# ------------------------------------------------------------------ unmatch
UNMATCH_KEYS = {"bank_match_id", "group_id", "reason"}


@dataclass(frozen=True)
class UnmatchContext:
    target: dict | None        # {"kind": "single"|"group", "id", "status"} of the match to undo
    already_undone: bool


def validate_bank_unmatch(payload, ctx: UnmatchContext) -> MatchValidation:
    """Pure. A recorded match that has not been undone, and a reason of at least 5 characters."""
    if not isinstance(payload, dict):
        return MatchValidation(False, [_err("payload_type", "", "payload must be an object")])
    errors = [_err("unknown_field", k, f"unexpected field {k!r}") for k in payload if k not in UNMATCH_KEYS]
    single, group = payload.get("bank_match_id"), payload.get("group_id")
    given = [v for v in (single, group) if v is not None]
    if len(given) != 1 or not all(isinstance(v, int) and not isinstance(v, bool) for v in given):
        errors.append(_err("target_missing", "", "the request must name exactly one recorded match"))
    elif ctx.target is None:
        errors.append(_err("target_unknown", "", "that match does not exist in this workspace"))
    elif ctx.target.get("status") != "recorded":
        errors.append(_err("target_not_recorded", "", "that split match was never recorded"))
    elif ctx.already_undone:
        errors.append(_err("already_undone", "", "that match was already undone"))
    reason = payload.get("reason")
    if not isinstance(reason, str) or len(" ".join(reason.split())) < 5:
        errors.append(_err("reason_missing", "reason", "give the reason for undoing the match (5+ characters)"))
    if errors:
        return MatchValidation(False, errors)
    return MatchValidation(True, [], {"bank_match_id": single, "group_id": group, "reason": " ".join(reason.split())})


def unmatch_context(conn: sqlite3.Connection, payload) -> UnmatchContext:
    p = payload if isinstance(payload, dict) else {}
    target, undone = None, False
    if isinstance(p.get("bank_match_id"), int) and p.get("group_id") is None:
        if conn.execute("SELECT 1 FROM bank_matches WHERE id = ?", (p["bank_match_id"],)).fetchone():
            target = {"kind": "single", "id": p["bank_match_id"], "status": "recorded"}
        undone = conn.execute("SELECT 1 FROM bank_match_voids WHERE bank_match_id = ?",
                              (p["bank_match_id"],)).fetchone() is not None
    elif isinstance(p.get("group_id"), int) and p.get("bank_match_id") is None:
        row = conn.execute("SELECT status FROM bank_match_groups WHERE id = ?", (p["group_id"],)).fetchone()
        if row:
            target = {"kind": "group", "id": p["group_id"], "status": row["status"]}
        undone = conn.execute("SELECT 1 FROM bank_match_voids WHERE group_id = ?",
                              (p["group_id"],)).fetchone() is not None
    return UnmatchContext(target, undone)


def _record_approved_unmatch(conn: sqlite3.Connection, proposal_id: int, void: dict, reviewer: str, now: str) -> int:
    """Undo a recorded match by adding a void row (the match row itself stays). Only
    ``review_queue.approve`` calls this, inside its transaction."""
    if not conn.in_transaction:
        raise RuntimeError("undoing a match must happen inside the approval transaction")
    vid = int(conn.execute(
        "INSERT INTO bank_match_voids (proposal_id, bank_match_id, group_id, reason, voided_by, voided_at) "
        "VALUES (?,?,?,?,?,?)",
        (proposal_id, void["bank_match_id"], void["group_id"], void["reason"], reviewer, now)).lastrowid)
    target = (f"bank_match:{void['bank_match_id']}" if void["bank_match_id"] is not None
              else f"bank_match_group:{void['group_id']}")
    audit.record(conn, reviewer, "reconciliation.unmatched", target,
                 {"proposal_id": proposal_id, "void_id": vid, "reason": void["reason"]})
    return vid


# --------------------------------------------------------------- dispatch
def validate_bank_proposal(conn: sqlite3.Connection, kind: str, payload) -> MatchValidation:
    """Gather fresh facts (read-only) and run the pure validator for a reconciliation proposal kind."""
    if kind == "bank_match":
        return validate_bank_match(payload, match_context(conn, payload))
    if kind == "bank_match_group":
        return validate_bank_match_group(payload, group_context(conn, payload))
    if kind == "bank_unmatch":
        return validate_bank_unmatch(payload, unmatch_context(conn, payload))
    raise ValueError(f"not a reconciliation proposal kind: {kind!r}")


# -------------------------------------------------------------- read model
def recorded_matches(conn: sqlite3.Connection, include_undone: bool = True) -> list[dict]:
    """Every recorded match (one-to-one and split), newest first, with its undo status. Read-only."""
    voids = {}
    for v in conn.execute("SELECT * FROM bank_match_voids"):
        voids[("single", v["bank_match_id"]) if v["bank_match_id"] is not None else ("group", v["group_id"])] = dict(v)
    entry_of = {r["id"]: r["entry_id"] for r in conn.execute("SELECT id, entry_id FROM journal_lines")}
    out = []
    for m in conn.execute("SELECT * FROM bank_matches"):
        out.append({"kind": "single", "id": m["id"], "proposal_id": m["proposal_id"], "account": m["account_code"],
                    "statement": [{"date": m["bank_date"], "description": m["bank_description"],
                                   "amount_cents": m["bank_amount_cents"], "document_id": m["bank_document_id"],
                                   "line_ref": m["bank_line_ref"]}],
                    "entries": [entry_of.get(m["journal_line_id"])], "total_cents": m["bank_amount_cents"],
                    "matched_by": m["matched_by"], "matched_at": m["matched_at"],
                    "undone": voids.get(("single", m["id"]))})
    for g in conn.execute("SELECT * FROM bank_match_groups WHERE status = 'recorded'"):
        items = conn.execute("SELECT * FROM bank_match_group_items WHERE group_id = ? ORDER BY id", (g["id"],)).fetchall()
        stmt = [{"date": i["bank_date"], "description": i["bank_description"], "amount_cents": i["amount_cents"],
                 "document_id": i["bank_document_id"], "line_ref": i["bank_line_ref"]}
                for i in items if i["bank_document_id"] is not None]
        out.append({"kind": "group", "id": g["id"], "proposal_id": g["proposal_id"], "account": g["account_code"],
                    "statement": stmt, "entries": [entry_of.get(i["journal_line_id"]) for i in items
                                                   if i["journal_line_id"] is not None],
                    "total_cents": sum(x["amount_cents"] for x in stmt), "matched_by": g["matched_by"],
                    "matched_at": g["matched_at"], "undone": voids.get(("group", g["id"]))})
    out.sort(key=lambda r: r["matched_at"], reverse=True)
    return [r for r in out if include_undone or not r["undone"]]


def pending_unmatch(conn: sqlite3.Connection) -> dict[tuple[str, int], int]:
    """(kind, match id) -> pending bank_unmatch proposal id."""
    out = {}
    for r in conn.execute("SELECT id, payload FROM proposals WHERE kind = 'bank_unmatch' AND status = 'pending'"):
        p = json.loads(r["payload"])
        if isinstance(p, dict):
            key = ("single", p.get("bank_match_id")) if p.get("bank_match_id") is not None else ("group", p.get("group_id"))
            out.setdefault(key, r["id"])
    return out


class UnmatchError(ValueError):
    pass


def propose_unmatch(conn: sqlite3.Connection, kind: str, match_id: int, proposer: str, reason: str) -> int:
    """Queue a request to undo a recorded match for human review. Records nothing itself."""
    from private_ledger.controls import review_queue  # local: review_queue imports this module

    proposer = " ".join(str(proposer or "").split())
    if len(proposer) < 2:
        raise UnmatchError("Enter your name or initials as the proposer.")
    reason = " ".join(str(reason or "").split())
    if len(reason) < 5:
        raise UnmatchError("Give the reason for undoing the match (it is kept with the proposal and the audit trail).")
    if kind not in ("single", "group"):
        raise UnmatchError("Choose a recorded match first.")
    waiting = pending_unmatch(conn).get((kind, int(match_id)))
    if waiting:
        raise UnmatchError(f"A request to undo this match is already waiting for review as proposal #{waiting}.")
    payload = {"bank_match_id" if kind == "single" else "group_id": int(match_id), "reason": reason}
    check = validate_bank_unmatch(payload, unmatch_context(conn, payload))
    if not check.ok:
        raise UnmatchError("The match cannot be undone: " + "; ".join(e["message"] for e in check.errors))
    label = f"match #{match_id}" if kind == "single" else f"split match #{match_id}"
    return review_queue.enqueue(
        conn, source=f"user:{proposer}", kind="bank_unmatch", payload=payload,
        rationale=f"Undo recorded {label}. Reason: {reason}. The match stays in the history; its lines "
                  "become open for matching again.",
        citations=[{"type": "match", "match_kind": kind, "match_id": int(match_id)}])


# ----------------------------------------------------- exception diagnosis (read-only)
NOT_IN_BOOKS, BACKWARDS, TIMING, OTHER_ACCOUNT, DUPLICATE_CHARGE, TRANSPOSED = (
    "not_in_books", "booked_backwards", "timing", "other_account", "possible_duplicate", "transposed_digits")
EXPLAIN_WINDOW_DAYS = 45
_HINTS = [  # (words, money-out hint, money-in hint)
    (("overdraft", "nsf", "service fee", "monthly fee", "maintenance fee", "service charge", "wire fee", "fee"),
     "a bank fee (usually Bank and merchant fees)", "a fee refund (usually Bank and merchant fees)"),
    (("interest",), "interest expense", "interest earned (revenue or other income)"),
    (("payroll", "gusto", "adp", "paychex", "salary", "wages"), "payroll (wages and withholdings)",
     "a payroll refund"),
    (("transfer", "xfer", "tfr"), "a transfer to another account (not an expense)",
     "a transfer from another account (not revenue)"),
    (("irs", "eftps", "tax"), "a tax payment", "a tax refund"),
    (("refund", "return", "reversal", "chargeback"), "a refund paid out", "a refund received"),
    (("deposit", "remote", "mobile"), "a withdrawal", "a customer deposit (revenue or a receivable)"),
    (("card", "pos", "purchase", "debit"), "a card purchase (an expense or asset)", "a card refund"),
    (("check", "chk"), "a check paid", "a check deposited"),
]


def exception_hint(description: str, cents: int) -> str:
    text = f" {(description or '').lower()} "
    for words, out_hint, in_hint in _HINTS:
        if any(w in text for w in words):
            return out_hint if cents < 0 else in_hint
    return "money out of the account" if cents < 0 else "money into the account"


def _days(a: str, b: str) -> int:
    return abs((date.fromisoformat(a) - date.fromisoformat(b)).days)


def explain_exception(conn: sqlite3.Connection, account: str, line_date: str, cents: int, description: str = "",
                      window_days: int = MATCH_WINDOW_DAYS, claimed_lines: set[int] | None = None) -> dict:
    """Why a statement line found no match, from the books (read-only, deterministic).

    Returns {"category", "explanation", "hint", "related_entry_id"}. Only ``not_in_books`` means
    the books are missing a transaction; every other category points at an existing entry, so a
    new entry would double-count it. ``claimed_lines``: ledger lines already matched or proposed
    (default: recorded matches and pending match proposals).
    """
    amount = abs(cents)
    rows = conn.execute(
        "SELECT l.id, l.entry_id, l.account_code, l.debit_cents, l.credit_cents, e.entry_date, e.memo "
        "FROM journal_lines l JOIN journal_entries e ON e.id = l.entry_id "
        "WHERE e.status = 'posted' AND (l.debit_cents = ? OR l.credit_cents = ?)", (amount, amount)).fetchall()
    near = [r for r in rows if _days(r["entry_date"], line_date) <= EXPLAIN_WINDOW_DAYS]
    cash = [r for r in near if r["account_code"] == account]
    same_side = [r for r in cash if (r["debit_cents"] - r["credit_cents"]) == cents]
    active_lines = claimed_lines if claimed_lines is not None else claimed_keys(conn)[0]
    hint = exception_hint(description, cents)

    def out(category, explanation, entry=None):
        return {"category": category, "explanation": explanation, "hint": hint,
                "related_entry_id": entry["entry_id"] if entry is not None else None}

    for r in same_side:
        if r["id"] in active_lines and _days(r["entry_date"], line_date) <= window_days:
            return out(DUPLICATE_CHARGE, f"Journal entry #{r['entry_id']} ({r['entry_date']}, '{r['memo']}') has this "
                       "amount but is already matched (or proposed) to another statement line. This may be a duplicate charge by "
                       "the bank: check the statement before booking anything.", r)
    for r in same_side:
        gap = _days(r["entry_date"], line_date)
        if gap > window_days:
            return out(TIMING, f"Journal entry #{r['entry_id']} records this amount on {r['entry_date']}, {gap} days "
                       f"from the statement date (matching allows {window_days}). Likely a timing difference or a "
                       "wrong entry date: no new entry is needed.", r)
    for r in cash:
        if (r["debit_cents"] - r["credit_cents"]) == -cents:
            return out(BACKWARDS, f"Journal entry #{r['entry_id']} ({r['entry_date']}, '{r['memo']}') has this amount "
                       f"on account {account} but on the opposite side ({'credit' if cents > 0 else 'debit'} instead "
                       f"of {'debit' if cents > 0 else 'credit'}). It may have been booked backwards: consider "
                       "reversing it and booking it again.", r)
    side_col = "credit_cents" if cents < 0 else "debit_cents"
    elsewhere = [r for r in near if r["account_code"] != account and r[side_col] == amount
                 and _days(r["entry_date"], line_date) <= window_days]
    types = {r["code"]: r["type"] for r in conn.execute("SELECT code, type FROM accounts")}
    for r in elsewhere:
        if types.get(r["account_code"]) in ("asset", "liability"):
            return out(OTHER_ACCOUNT, f"Journal entry #{r['entry_id']} ({r['entry_date']}, '{r['memo']}') records this "
                       f"amount through account {r['account_code']} instead of {account}. If it was paid from this "
                       "bank account, correct that entry rather than booking it twice.", r)
    digits = sorted(str(amount))
    for r in conn.execute(
            "SELECT l.entry_id, l.debit_cents, l.credit_cents, e.entry_date, e.memo FROM journal_lines l "
            "JOIN journal_entries e ON e.id = l.entry_id WHERE e.status = 'posted' AND l.account_code = ?", (account,)):
        other = r["debit_cents"] - r["credit_cents"]
        if (other > 0) == (cents > 0) and abs(other) != amount and sorted(str(abs(other))) == digits \
                and _days(r["entry_date"], line_date) <= window_days:
            return out(TRANSPOSED, f"Journal entry #{r['entry_id']} ({r['entry_date']}, '{r['memo']}') has "
                       f"{abs(other) / 100:,.2f}, the same digits as {amount / 100:,.2f} in another order (difference "
                       f"{abs(abs(other) - amount) / 100:,.2f}, divisible by 9). Possibly transposed digits: check "
                       "and correct that entry.", r)
    return out(NOT_IN_BOOKS, f"Not in the books: no posted entry near this date has this amount. It looks like "
               f"{hint}. If the statement is right, an entry is missing.")
