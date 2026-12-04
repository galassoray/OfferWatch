"""Build the validator's payload from the plain form (no JSON for the user)."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

from private_ledger.entries.common import clean_account, clean_amount, normalize_date

MAX_FORM_LINES = 12


def build_payload(entry_date, memo, rows) -> dict:
    """rows: iterable of (account, debit, credit, line_memo). Fully blank rows are skipped.

    The result is exactly the validator's format:
    {"date": "...", "memo": "...", "lines": [{"account", "debit" | "credit", "memo"?}]}
    """
    lines = []
    for account, debit, credit, line_memo in rows:
        account, debit, credit = clean_account(account), clean_amount(debit), clean_amount(credit)
        line_memo = str(line_memo or "").strip()
        if not (account or debit or credit or line_memo):
            continue
        line: dict = {"account": account}
        if debit:
            line["debit"] = debit
        if credit:
            line["credit"] = credit
        if line_memo:
            line["memo"] = line_memo
        lines.append(line)
    return {"date": normalize_date(entry_date), "memo": str(memo or "").strip(), "lines": lines}


def _cents(text: str) -> int | None:
    try:
        value = Decimal(clean_amount(text).replace(",", ""))
    except InvalidOperation:
        return None
    return int(value * 100) if value.is_finite() else None


def totals_text(rows) -> str:
    """Live 'Debits / Credits' line for the form. Display only; the validator decides."""
    debit = credit = 0
    bad = False
    for _account, d, c, _memo in rows:
        for text, is_debit in ((d, True), (c, False)):
            if not str(text or "").strip():
                continue
            cents = _cents(text)
            if cents is None:
                bad = True
                continue
            if is_debit:
                debit += cents
            else:
                credit += cents
    status = "✅ balanced" if debit == credit and debit > 0 and not bad else (
        "⚠️ an amount is not a number" if bad else f"difference {abs(debit - credit) / 100:,.2f}")
    return f"Debits **{debit / 100:,.2f}** · Credits **{credit / 100:,.2f}** · {status}"
