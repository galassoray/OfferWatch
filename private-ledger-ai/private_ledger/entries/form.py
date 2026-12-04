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


# ----------------------------------------------------------- live feedback
def balance_state(rows) -> dict:
    """Running totals for the form (display only; the validator is what decides)."""
    debit = credit = 0
    bad = False
    any_amount = False
    for _account, d, c, _memo in rows:
        for text, is_debit in ((d, True), (c, False)):
            if not str(text or "").strip():
                continue
            any_amount = True
            cents = _cents(text)
            if cents is None:
                bad = True
            elif is_debit:
                debit += cents
            else:
                credit += cents
    if bad:
        state = "invalid"
    elif not any_amount:
        state = "empty"
    elif debit == credit and debit > 0:
        state = "balanced"
    else:
        state = "unbalanced"
    return {"state": state, "debit": debit, "credit": credit, "diff": debit - credit}


def balance_html(rows) -> str:
    b = balance_state(rows)
    d, c = f"{b['debit'] / 100:,.2f}", f"{b['credit'] / 100:,.2f}"
    text = {
        "empty": "Enter a debit or credit on each line",
        "invalid": "An amount is not a number",
        "balanced": f"✓ Balanced: debits {d} = credits {c}",
        "unbalanced": f"✗ Out of balance by {abs(b['diff']) / 100:,.2f} "
                      f"(debits {d}, credits {c}; more {'debits' if b['diff'] > 0 else 'credits'})",
    }[b["state"]]
    return f'<div class="pla-balance pla-balance-{b["state"]}" role="status">{text}</div>'


_FRIENDLY = {
    "too_few_lines": "Add at least two lines (one debit and one credit).",
    "lines_missing": "Add at least two lines (one debit and one credit).",
}


def form_problems(payload: dict, chart, lock_date: str | None) -> list[str]:
    """Plain-language problems for the live check, numbered by form line ('Line 2: ...')."""
    from private_ledger.controls.validation import validate_journal_entry
    from private_ledger.entries.common import describe_errors

    result = validate_journal_entry(payload, chart, lock_date)
    names = {i: f"Line {i}" for i in range(1, len(payload.get("lines") or []) + 1)}
    out = []
    for err, text in zip(result.errors, describe_errors(result.errors, names)):
        if err["code"] == "date_format" and not payload.get("date"):
            text = "Pick a date."
        text = _FRIENDLY.get(err["code"], text)
        if err["code"] == "unbalanced":
            b = balance_state([(ln.get("account"), ln.get("debit"), ln.get("credit"), "")
                               for ln in payload.get("lines") or [] if isinstance(ln, dict)])
            text = (f"Total debits ({b['debit'] / 100:,.2f}) and total credits ({b['credit'] / 100:,.2f}) "
                    f"must be equal; they differ by {abs(b['diff']) / 100:,.2f}.")
        if text not in out:
            out.append(text)
    return out


def tidy_amount(text):
    """Display tidy-up after typing: '1250' -> '1,250.00'. Anything that is not a plain amount with at
    most two decimals is returned unchanged, so the validator still sees and reports it."""
    raw = clean_amount(text)
    if not raw:
        return text
    try:
        value = Decimal(raw.replace(",", ""))
    except InvalidOperation:
        return text
    if not value.is_finite() or value != value.quantize(Decimal("0.01")) or value < 0:
        return text
    return f"{value:,.2f}"
