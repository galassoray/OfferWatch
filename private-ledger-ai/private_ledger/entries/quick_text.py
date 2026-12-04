"""Plain-English quick entry, parsed deterministically (no AI).

Accepted phrasings (case-insensitive; clauses separated by commas, semicolons, new lines or "and"):

  Lines
    Debit 6100 25.00            Dr 6100 $25          Credit account 1000 for 25.00   (side, account, amount)
    Debit 25.00 to 6100         Cr $25 from 1000                                     (side, amount, to/from, account)
    6100 Dr 25.00               1000 Cr 25.00                                        (account, side, amount)
    6100 25.00, 1000 (25.00)    1000 -25.00                                          (accounting notation:
                                                                                      plain = debit, (x) or -x = credit)
    Any line may end with a line memo in parentheses: "Dr 6100 25.00 (April fee)".
    With an explicit side, an amount in parentheses is just the amount: "Cr 1000 (25.00)".
  Date
    date: 2026-04-28   on 4/28/2026   dated Apr 28, 2026   28 April 2026   2026/04/28   4/28/26
  Memo
    memo: Monthly service fee     description: ...     note: ...

Parsing only fills the form. Nothing is queued until the user clicks
"Add to review queue", and the validator still checks everything.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime

from private_ledger.entries.form import MAX_FORM_LINES

_AMT = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
_AMOUNT = rf"(?:\(\s*\$?\s?{_AMT}\s*\)|-?\$?\s?{_AMT})"
_SIDE = r"(?P<side>debit|credit|dr|cr)\b\.?"
_ACCT = r"(?:account\s+|acct\.?\s+|a/c\s+)?(?P<account>[A-Za-z0-9][\w.-]*)"
_LINE_MEMO = r"(?:\s*\((?P<memo>[^)\d][^)]*)\))?"
_CLAUSE_START = r"(?:^|(?<=[,;\n])|(?<=and )|(?<=& ))"

# side, account, amount   (the canonical form)
_FORM_A = re.compile(rf"\b{_SIDE}\s+{_ACCT}\s+(?:for\s+|of\s+)?(?P<amount>{_AMOUNT}){_LINE_MEMO}", re.I)
# side, amount, to/from, account
_FORM_B = re.compile(rf"\b{_SIDE}\s+(?P<amount>{_AMOUNT})\s+(?:to|from|on|into|in|out\s+of)\s+{_ACCT}{_LINE_MEMO}",
                     re.I)
# account, side, amount (account must look like a code and start the clause)
_FORM_C = re.compile(rf"{_CLAUSE_START}\s*(?P<account>\d[\w.-]*)\s+{_SIDE}\s+(?P<amount>{_AMOUNT}){_LINE_MEMO}", re.I)
# accounting notation: account amount  |  account (amount)  |  account -amount   (whole clause only)
_FORM_D = re.compile(rf"{_CLAUSE_START}\s*(?P<account>\d[\w.-]*)\s+(?P<amount>{_AMOUNT}){_LINE_MEMO}\s*(?=[,;\n]|\s+and\s|$)",
                     re.I)

_MONTH = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
          r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)")
_DATE_VALUE = (rf"(?P<date>\d{{4}}[-/]\d{{1,2}}[-/]\d{{1,2}}|\d{{1,2}}/\d{{1,2}}/(?:\d{{4}}|\d{{2}})"
               rf"|{_MONTH}\.?\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+\d{{4}}|\d{{1,2}}(?:st|nd|rd|th)?\s+{_MONTH}\.?,?\s+\d{{4}})")
_DATE_KEYWORD = re.compile(rf"\b(?:date\b\s*[:=]?|dated\b|on\b)\s*{_DATE_VALUE}", re.I)
_DATE_BARE = re.compile(rf"(?<![\w/]){_DATE_VALUE}(?![\w/])", re.I)
_MEMO = re.compile(
    rf"\b(?:memo|description|desc|note)\b\s*[:=]?\s*(?P<memo>.+?)\s*"
    rf"(?=[,;\n]\s*(?:date\b|dated\b|on\s+(?:\d|{_MONTH})|debit\b|credit\b|dr\b|cr\b|\d[\w.-]*\s+(?:\(|-|\$)?\s?\d)|$)",
    re.I | re.DOTALL)
_FILLER = re.compile(r"^[\s,;.&]*(?:and[\s,;.&]*)*$", re.I)


class QuickEntryError(ValueError):
    pass


@dataclass
class QuickEntry:
    date: str = ""
    memo: str = ""
    lines: list[tuple[str, str, str, str]] = field(default_factory=list)  # account, debit, credit, line memo


def _to_iso(text: str) -> str:
    raw = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", text.strip(), flags=re.I).replace(",", " ")
    raw = re.sub(r"\.", "", re.sub(r"\s+", " ", raw)).strip()
    if re.fullmatch(r"\d{4}[-/]\d{1,2}[-/]\d{1,2}", raw):
        y, m, d = re.split(r"[-/]", raw)
        return date(int(y), int(m), int(d)).isoformat()
    m = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{2}|\d{4})", raw)
    if m:  # US month/day/year
        year = int(m.group(3)) + (2000 if len(m.group(3)) == 2 else 0)
        return date(year, int(m.group(1)), int(m.group(2))).isoformat()
    raw = re.sub(r"\bsept\b", "sep", raw, flags=re.I)
    for fmt in ("%b %d %Y", "%B %d %Y", "%d %b %Y", "%d %B %Y"):
        try:
            return datetime.strptime(raw, fmt).date().isoformat()
        except ValueError:
            continue
    raise ValueError(text)


def _amount_text(raw: str) -> tuple[str, bool]:
    """('(1,250.00)' -> ('1,250.00', True)); the flag says the amount was written as negative."""
    raw = raw.replace("$", "").replace(" ", "")
    if raw.startswith("(") and raw.endswith(")"):
        return raw[1:-1], True
    if raw.startswith("-"):
        return raw[1:], True
    return raw, False


def parse_quick_entry(text: str) -> QuickEntry:
    text = (text or "").strip()
    if not text:
        raise QuickEntryError("Type an entry, e.g. 'Debit 6100 25.00, Credit 1000 25.00, memo: Bank fee, date: 2026-04-28'.")
    if len(text) > 2000:
        raise QuickEntryError("That is too long for quick entry; use the form or a bulk upload.")

    entry = QuickEntry()
    spans: list[tuple[int, int]] = []

    # 1. Date: a keyword-introduced date wins; otherwise one bare date anywhere.
    keyed = list(_DATE_KEYWORD.finditer(text))
    found = keyed or list(_DATE_BARE.finditer(text))
    if len(found) > 1:
        raise QuickEntryError("More than one date was given. Keep one, e.g. 'date: 2026-04-28'.")
    if found:
        try:
            entry.date = _to_iso(found[0].group("date"))
        except ValueError:
            raise QuickEntryError(f"\"{found[0].group('date')}\" is not a real date.") from None
        spans.append(found[0].span())

    # 2. Lines, in the order written. Each form only sees text not already claimed.
    found_lines: list[tuple[int, tuple[str, str, str, str]]] = []
    for pattern, notation in ((_FORM_A, False), (_FORM_B, False), (_FORM_C, False), (_FORM_D, True)):
        masked = _mask(text, spans)
        for m in pattern.finditer(masked):
            amount, negative = _amount_text(m.group("amount"))
            memo = (m.group("memo") or "").strip()
            if notation:
                is_debit = not negative
            else:
                is_debit = m.group("side").lower() in ("debit", "dr")
                if negative and not m.group("amount").strip().startswith("("):
                    amount = "-" + amount  # an explicit minus with a side is kept so the validator flags it
            line = (m.group("account"), amount, "", memo) if is_debit else (m.group("account"), "", amount, memo)
            found_lines.append((m.start("account") if notation else m.start(), line))
            spans.append(m.span())
        if notation:
            break
        # memo is located after the explicit-side forms so it cannot swallow them, and before
        # accounting notation so "memo: Invoice 1001 250.00" is not read as a line
        if pattern is _FORM_C:
            mm = _MEMO.search(_mask(text, spans))
            if mm:
                entry.memo = re.sub(r"[\s,;]+$", "", mm.group("memo")).strip()
                spans.append(mm.span())
    entry.lines = [line for _, line in sorted(found_lines)]

    leftover = _mask(text, spans)
    junk = [piece.strip() for piece in re.split(r"[,;\n]", leftover) if not _FILLER.match(piece)]
    if junk:
        raise QuickEntryError(f"Could not understand: \"{junk[0][:80]}\". Write lines like 'Debit 6100 25.00' or "
                              "'6100 Dr 25.00', a memo like 'memo: ...' and a date like 'date: 2026-04-28'.")
    if not entry.lines:
        raise QuickEntryError("No lines found. Write each line as 'Debit <account> <amount>' or 'Credit <account> <amount>'.")
    if len(entry.lines) > MAX_FORM_LINES:
        raise QuickEntryError(f"Quick entry supports up to {MAX_FORM_LINES} lines; use a bulk upload for more.")
    return entry


def _mask(text: str, spans: list[tuple[int, int]]) -> str:
    chars = list(text)
    for start, end in spans:
        for i in range(start, end):
            if chars[i] not in ",;\n":
                chars[i] = " "
    return "".join(chars)
