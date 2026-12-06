"""Plain-language rendering of a proposal for the reviewer (no JSON).

Pure formatting: it reads nothing and decides nothing. The validator and the
review queue remain the only judges of whether a proposal can be approved.
"""

from __future__ import annotations

import json
from decimal import Decimal, InvalidOperation

from private_ledger.entries.common import describe_errors


def _cell(value) -> str:
    text = "" if value is None else str(value)
    return text.replace("\\", "\\\\").replace("|", "\\|").replace("\n", " ").replace("<", "&lt;").strip()


def _amount(text) -> Decimal | None:
    try:
        return Decimal(str(text).replace(",", "").replace("$", "").strip())
    except (InvalidOperation, ValueError):
        return None


def _money(value: Decimal | int | None) -> str:
    return "" if value is None else f"{Decimal(value):,.2f}"


def who(source: str) -> str:
    kind, _, name = (source or "").partition(":")
    if kind == "agent":
        return f"AI agent **{_cell(name)}** (a machine suggestion: check the evidence)"
    if name == "bulk-upload":
        return "**Bulk upload** (spreadsheet)"
    return f"**{_cell(name)}** (entered by a person)"


def _validation(validation: dict, live: bool = False) -> str:
    if validation.get("ok"):
        return ("✅ **Passes every check as of now** (chart of accounts, balance, period lock). "
                "The validator runs again when you approve." if live else
                "✅ **Passed every check** when it was recorded.")
    errors = describe_errors(validation.get("errors") or [])
    return "❌ **Cannot be approved as it stands:**\n" + "\n".join(f"- {_cell(e)}" for e in errors)


def _journal_table(payload: dict, chart: dict) -> list[str]:
    lines = [ln for ln in payload.get("lines") or [] if isinstance(ln, dict)]
    out = [f"**{_cell(payload.get('date'))} · {_cell(payload.get('memo')) or '(no memo)'}**", "",
           "| Account | Name | Debit | Credit | Line memo |", "|---|---|--:|--:|---|"]
    total_dr = total_cr = Decimal(0)
    for ln in lines:
        code = str(ln.get("account", ""))
        acct = chart.get(code)
        name = acct.name if acct else "⚠️ not in chart of accounts"
        dr, cr = _amount(ln.get("debit")) if ln.get("debit") else None, _amount(ln.get("credit")) if ln.get("credit") else None
        total_dr += dr or 0
        total_cr += cr or 0
        out.append(f"| {_cell(code)} | {_cell(name)} | {_money(dr) if dr is not None else _cell(ln.get('debit'))} | "
                   f"{_money(cr) if cr is not None else _cell(ln.get('credit'))} | {_cell(ln.get('memo'))} |")
    balanced = "balanced" if total_dr == total_cr and total_dr > 0 else f"**not balanced** (difference {_money(abs(total_dr - total_cr))})"
    out.append(f"| **Total** | | **{_money(total_dr)}** | **{_money(total_cr)}** | {balanced} |")
    return out


def _match_table(payload: dict, ledger_line: dict | None, chart: dict) -> list[str]:
    bank = payload.get("bank_line") if isinstance(payload.get("bank_line"), dict) else {}
    amt = _amount(bank.get("amount"))
    direction = "" if amt is None else (" (money out)" if amt < 0 else " (money in)")
    account = str(payload.get("account", ""))
    acct_name = chart[account].name if account in chart else ""
    if ledger_line:
        side = "Credit" if ledger_line["credit_cents"] else "Debit"
        cents = ledger_line["credit_cents"] or ledger_line["debit_cents"]
        ledger = (ledger_line["entry_date"], f"{_cell(ledger_line['memo'])} (journal entry {ledger_line['entry_id']}, "
                                              f"line {ledger_line['line_no']})", f"{side} {_money(Decimal(cents) / 100)}")
    else:
        ledger = ("", "⚠️ ledger line not found", "")
    return [
        "| | Bank statement | Ledger |", "|---|---|---|",
        f"| Date | {_cell(bank.get('date'))} | {_cell(ledger[0])} |",
        f"| Description | {_cell(bank.get('description'))} | {ledger[1]} |",
        f"| Account | | {_cell(account)} {_cell(acct_name)} |",
        f"| Amount | {_money(amt) if amt is not None else _cell(bank.get('amount'))}{direction} | {ledger[2]} |",
        f"| Where | {_cell(bank.get('line_ref'))} | |",
        "",
        "Approving records that these two are the same transaction. **It does not create or change any "
        "journal entry.**",
    ]


def _citations(citations: list) -> list[str]:
    out = []
    for c in citations or []:
        if not isinstance(c, dict):
            continue
        if c.get("type") == "reversal_of":
            out.append(f"- ↩ Reverses journal entry #{_cell(c.get('journal_entry_id'))} ({_cell(c.get('entry_date'))}, "
                       f"\"{_cell(c.get('memo'))}\", {_cell(c.get('amount'))})")
        elif c.get("type") == "ledger":
            out.append(f"- 📒 Ledger: journal entry {_cell(c.get('journal_entry_id'))}, {_cell(c.get('entry_date'))}, "
                       f"\"{_cell(c.get('memo'))}\", {_cell(c.get('amount'))}")
        else:
            where = ", ".join(x for x in (_cell(c.get("document")), _cell(c.get("locator"))) if x)
            excerpt = _cell(c.get("excerpt"))[:240]
            out.append(f"- 📄 {where or 'document'}" + (f": \"{excerpt}\"" if excerpt else ""))
    return out


def proposal_summary_md(row: dict, chart: dict, ledger_line: dict | None = None,
                        live_validation: dict | None = None) -> str:
    """``live_validation`` (for pending proposals) is shown instead of the result stored at queue time."""
    payload = json.loads(row["payload"])
    validation = live_validation if live_validation is not None else json.loads(row.get("validation") or "{}")
    kind = "Bank match" if row["kind"] == "bank_match" else "Journal entry"
    parts = [f"### Proposal {row['id']} · {kind} · {row['status']}",
             f"Proposed by {who(row['source'])} on {str(row['created_at'])[:16].replace('T', ' ')} UTC", "",
             _validation(validation, live=live_validation is not None), ""]
    reversed_entry = next((c for c in json.loads(row.get("citations") or "[]")
                           if isinstance(c, dict) and c.get("type") == "reversal_of"), None)
    if reversed_entry:
        parts += [f"> ↩ **Reversal of journal entry #{_cell(reversed_entry.get('journal_entry_id'))}** "
                  f"({_cell(reversed_entry.get('entry_date'))}, \"{_cell(reversed_entry.get('memo'))}\", "
                  f"{_cell(reversed_entry.get('amount'))}). Approving posts the opposite entry; the original entry "
                  "stays exactly as it is. An entry can be reversed only once.", ""]
    if row["kind"] == "bank_match":
        parts += ["#### The match", *_match_table(payload, ledger_line, chart)]
    else:
        parts += ["#### The entry", *_journal_table(payload, chart)]
    if (row.get("rationale") or "").strip():
        parts += ["", "#### Why", f"> {_cell(row['rationale'])}"]
    cites = _citations(json.loads(row.get("citations") or "[]"))
    if cites:
        parts += ["", "#### Evidence", *cites]
    if row["status"] != "pending":
        parts += ["", f"**Decision:** {row['status']} by {_cell(row.get('decided_by'))} on "
                      f"{str(row.get('decided_at') or '')[:16].replace('T', ' ')} UTC"
                  + (f": \"{_cell(row.get('decision_note'))}\"" if row.get("decision_note") else "")]
    return "\n".join(parts)
