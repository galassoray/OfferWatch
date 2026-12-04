"""Deterministic double-entry validator.

Pure functions: no I/O, no LLM, no randomness. The same payload and chart of
accounts always give the same verdict. The review queue runs this when a
proposal is queued *and again* at approval time; the database triggers in
``db.py`` then re-check balance and approval when the entry is posted.

Expected payload (what an agent or a user proposes)::

    {
      "date": "2026-03-31",
      "memo": "March bank fees",
      "lines": [
        {"account": "6100", "debit": "25.00", "memo": "Monthly fee"},
        {"account": "1000", "credit": "25.00"}
      ]
    }

Amounts must be strings or integers. JSON floats are rejected: binary floating
point cannot represent most cent values exactly.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation

MAX_LINES = 200
MAX_AMOUNT_CENTS = 10**15  # ten trillion: well beyond any real entry, guards overflow


@dataclass(frozen=True)
class Account:
    code: str
    name: str
    type: str
    active: bool = True


@dataclass(frozen=True)
class Line:
    line_no: int
    account: str
    debit_cents: int
    credit_cents: int
    memo: str = ""


@dataclass(frozen=True)
class ValidatedEntry:
    entry_date: str
    memo: str
    lines: tuple[Line, ...]

    @property
    def total_cents(self) -> int:
        return sum(line.debit_cents for line in self.lines)


@dataclass
class ValidationResult:
    ok: bool
    errors: list[dict] = field(default_factory=list)
    entry: ValidatedEntry | None = None

    def to_json(self) -> str:
        data = {"ok": self.ok, "errors": self.errors}
        if self.entry is not None:
            data["entry"] = asdict(self.entry)
        return json.dumps(data, sort_keys=True)


def _to_cents(value, where: str, errors: list[dict]) -> int:
    if value is None or value == "":
        return 0
    if isinstance(value, bool) or isinstance(value, float):
        errors.append({"code": "amount_type", "where": where,
                       "message": "amounts must be strings like \"125.40\" or integers, not floats"})
        return 0
    try:
        amount = Decimal(str(value).replace(",", "").strip())
    except InvalidOperation:
        errors.append({"code": "amount_format", "where": where, "message": f"not a number: {value!r}"})
        return 0
    if not amount.is_finite():
        errors.append({"code": "amount_format", "where": where, "message": "amount must be finite"})
        return 0
    if amount != amount.quantize(Decimal("0.01")):
        errors.append({"code": "amount_precision", "where": where, "message": "more than 2 decimal places"})
        return 0
    if amount < 0:
        errors.append({"code": "amount_negative", "where": where,
                       "message": "negative amounts are not allowed; use the other side"})
        return 0
    cents = int(amount * 100)
    if cents > MAX_AMOUNT_CENTS:
        errors.append({"code": "amount_too_large", "where": where, "message": "amount out of range"})
        return 0
    return cents


def parse_payload(raw: str | dict) -> dict:
    """Parse a JSON payload. JSON floats stay floats so the validator can reject them."""
    if isinstance(raw, dict):
        return raw
    return json.loads(raw)


def validate_journal_entry(payload: dict, chart: dict[str, Account], lock_date: str | None = None) -> ValidationResult:
    """``lock_date`` (YYYY-MM-DD): entries dated on or before it are rejected (period lock)."""
    errors: list[dict] = []
    if not isinstance(payload, dict):
        return ValidationResult(False, [{"code": "payload_type", "where": "", "message": "payload must be an object"}])

    allowed = {"date", "memo", "lines"}
    for key in payload:
        if key not in allowed:
            errors.append({"code": "unknown_field", "where": key, "message": f"unexpected field {key!r}"})

    raw_date = payload.get("date")
    entry_date = ""
    try:
        entry_date = date.fromisoformat(str(raw_date)).isoformat()
        if str(raw_date) != entry_date:
            raise ValueError
    except (TypeError, ValueError):
        errors.append({"code": "date_format", "where": "date", "message": "date must be YYYY-MM-DD"})

    if entry_date and lock_date and entry_date <= lock_date:
        errors.append({"code": "period_locked", "where": "date",
                       "message": f"the books are locked through {lock_date}; use a date after {lock_date}"})

    memo = payload.get("memo", "")
    if not isinstance(memo, str):
        errors.append({"code": "memo_type", "where": "memo", "message": "memo must be text"})
        memo = ""

    raw_lines = payload.get("lines")
    if not isinstance(raw_lines, list):
        errors.append({"code": "lines_missing", "where": "lines", "message": "lines must be a list"})
        raw_lines = []
    if len(raw_lines) < 2:
        errors.append({"code": "too_few_lines", "where": "lines", "message": "an entry needs at least 2 lines"})
    if len(raw_lines) > MAX_LINES:
        errors.append({"code": "too_many_lines", "where": "lines", "message": f"more than {MAX_LINES} lines"})
        raw_lines = raw_lines[:MAX_LINES]

    lines: list[Line] = []
    for i, raw in enumerate(raw_lines, start=1):
        where = f"lines[{i}]"
        if not isinstance(raw, dict):
            errors.append({"code": "line_type", "where": where, "message": "line must be an object"})
            continue
        for key in raw:
            if key not in {"account", "debit", "credit", "memo"}:
                errors.append({"code": "unknown_field", "where": f"{where}.{key}", "message": f"unexpected field {key!r}"})
        code = str(raw.get("account", "")).strip()
        account = chart.get(code)
        if not code:
            errors.append({"code": "account_missing", "where": where, "message": "account is required"})
        elif account is None:
            errors.append({"code": "account_unknown", "where": where, "message": f"account {code} is not in the chart of accounts"})
        elif not account.active:
            errors.append({"code": "account_inactive", "where": where, "message": f"account {code} is inactive"})
        debit = _to_cents(raw.get("debit"), f"{where}.debit", errors)
        credit = _to_cents(raw.get("credit"), f"{where}.credit", errors)
        if (debit > 0) == (credit > 0):
            errors.append({"code": "line_sides", "where": where,
                           "message": "each line needs exactly one positive debit or credit"})
        line_memo = raw.get("memo", "")
        lines.append(Line(i, code, debit, credit, line_memo if isinstance(line_memo, str) else ""))

    total_debit = sum(line.debit_cents for line in lines)
    total_credit = sum(line.credit_cents for line in lines)
    if total_debit != total_credit:
        errors.append({"code": "unbalanced", "where": "lines",
                       "message": f"debits {total_debit / 100:.2f} != credits {total_credit / 100:.2f}"})

    if errors:
        return ValidationResult(False, errors)
    return ValidationResult(True, [], ValidatedEntry(entry_date, memo, tuple(lines)))
