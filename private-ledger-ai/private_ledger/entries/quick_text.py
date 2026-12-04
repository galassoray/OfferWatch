"""Plain-English quick entry, parsed deterministically (no AI).

Examples it understands::

    Debit 6100 25.00, Credit 1000 25.00, memo: Monthly service fee, date: 2026-04-28
    Dr 6200 $2,000.00 (April rent); Cr 1000 2,000.00; date 4/30/2026; memo April rent

Parsing only fills the form. Nothing is queued until the user clicks
"Add to review queue", and the validator still checks everything.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from private_ledger.entries.common import normalize_date
from private_ledger.entries.form import MAX_FORM_LINES

_LINE = re.compile(
    r"\b(?P<side>debit|credit|dr|cr)\b\.?\s+(?:account\s+|acct\.?\s+)?(?P<account>[A-Za-z0-9][\w.-]*)"
    r"\s+(?:for\s+)?(?P<amount>-?\$?\s?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)(?:\s*\((?P<memo>[^)]*)\))?",
    re.IGNORECASE,
)
_DATE = re.compile(r"\bdate\b\s*[:=]?\s*(?P<date>\d{4}-\d{1,2}-\d{1,2}|\d{1,2}/\d{1,2}/\d{4})", re.IGNORECASE)
_MEMO = re.compile(r"\b(?:memo|description)\b\s*[:=]?\s*(?P<memo>.+?)\s*(?=[,;\n]\s*(?:date|debit|credit|dr|cr)\b|$)",
                   re.IGNORECASE | re.DOTALL)
_FILLER = re.compile(r"^[\s,;.]*(?:and[\s,;.]*)*$", re.IGNORECASE)


class QuickEntryError(ValueError):
    pass


@dataclass
class QuickEntry:
    date: str = ""
    memo: str = ""
    lines: list[tuple[str, str, str, str]] = field(default_factory=list)  # account, debit, credit, line memo


def parse_quick_entry(text: str) -> QuickEntry:
    text = (text or "").strip()
    if not text:
        raise QuickEntryError("Type an entry, e.g. 'Debit 6100 25.00, Credit 1000 25.00, memo: Bank fee, date: 2026-04-28'.")
    if len(text) > 2000:
        raise QuickEntryError("That is too long for quick entry; use the form or a CSV upload.")

    spans: list[tuple[int, int]] = []
    entry = QuickEntry()

    m = _DATE.search(text)
    if m:
        entry.date = normalize_date(m.group("date"))
        spans.append(m.span())
        if len(_DATE.findall(text)) > 1:
            raise QuickEntryError("More than one date was given.")

    for m in _LINE.finditer(text):
        side = m.group("side").lower()
        amount = m.group("amount").replace("$", "").replace(" ", "")
        memo = (m.group("memo") or "").strip()
        if side in ("debit", "dr"):
            entry.lines.append((m.group("account"), amount, "", memo))
        else:
            entry.lines.append((m.group("account"), "", amount, memo))
        spans.append(m.span())

    # Memo is matched on the text with line/date clauses blanked out, so it cannot swallow them.
    masked = _mask(text, spans)
    m = _MEMO.search(masked)
    if m:
        entry.memo = re.sub(r"[\s,;]+$", "", m.group("memo")).strip()
        spans.append(m.span())

    leftover = _mask(text, spans)
    junk = [piece.strip() for piece in re.split(r"[,;\n]", leftover) if not _FILLER.match(piece)]
    if junk:
        raise QuickEntryError(f"Could not understand: \"{junk[0][:80]}\". Use 'Debit <account> <amount>', "
                              "'Credit <account> <amount>', 'memo: ...' and 'date: YYYY-MM-DD'.")
    if not entry.lines:
        raise QuickEntryError("No lines found. Write each line as 'Debit <account> <amount>' or 'Credit <account> <amount>'.")
    if len(entry.lines) > MAX_FORM_LINES:
        raise QuickEntryError(f"Quick entry supports up to {MAX_FORM_LINES} lines; use a CSV upload for more.")
    return entry


def _mask(text: str, spans: list[tuple[int, int]]) -> str:
    chars = list(text)
    for start, end in spans:
        for i in range(start, end):
            if chars[i] not in ",;\n":
                chars[i] = " "
    return "".join(chars)
