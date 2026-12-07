""""Needs your judgment" review notes: when automation cannot confidently propose, say why.

A silent decline leaves the reviewer guessing whether a document or a statement line was looked at.
These helpers turn a decline into a review note that says exactly what is missing or conflicting and
what the reviewer should check. They are pure: they build a note payload; the caller decides whether
to raise it (through ``agents.proposals.submit_review_note``, so it waits in the Review Queue like any
other proposal and changes nothing in the books).

No note is raised when no decision is needed: the transaction is already in the books (the duplicate
guard worked), the local AI was unavailable (an operational error shown on screen), or the document
simply records no transaction (a memo).
"""

from __future__ import annotations

# Document types that normally record a transaction (from the document summarizer).
TRANSACTION_TYPES = {"invoice", "bill", "receipt", "payroll_report"}

_ACCOUNT = {"account_unknown", "account_inactive", "account_missing"}
_SHAPE = {"unbalanced", "line_sides", "too_few_lines", "too_many_lines", "lines_missing", "amount_format",
          "amount_negative", "amount_precision", "amount_too_large", "amount_type", "line_type", "date_format",
          "payload_type", "unknown_field", "memo_type"}


def explain(result) -> tuple[str, str] | None:
    """(what is missing or conflicting, what to check) for a declined journal-drafter result, or None
    when the decline needs no decision."""
    if getattr(result, "status", "") != "declined":
        return None
    codes = {e.get("code") for e in getattr(result, "errors", []) or [] if isinstance(e, dict)}
    message = str(getattr(result, "message", "")).removeprefix("No proposal made: ")
    # "Already in the books" needs no decision only when it is the draft's ONLY problem: a draft with
    # invented amounts that happens to resemble an existing entry says nothing about the document.
    if codes == {"duplicate"} or (not codes and "already in the books" in message):
        return None
    if "weak_evidence" in codes:
        return (f"the AI's draft used amounts that are not in the document ({_short(message)})",
                "Compare the document's figures with what should be recorded. If the document supports an entry, "
                "enter it on the voucher form (Journal Entries → Enter an entry).")
    if "period_locked" in codes:
        return ("the transaction is dated in a locked period",
                "Decide whether it belongs in the next open period (a correcting entry) or whether the period "
                "lock should be lifted; the app never changes the lock for you.")
    if codes & _ACCOUNT:
        return (f"the draft used an account that is not in the chart or is inactive ({_short(message)})",
                "Choose the right account; add it in Audit & Controls → Chart of accounts if it is missing.")
    if "statement_line_mismatch" in codes or "statement_line_not_cited" in codes:
        return (f"the draft did not record the statement line on the cash account with the same amount "
                f"({_short(message)})", "Check the statement line and record it by hand if it belongs in the books.")
    if codes & _SHAPE or "citations" in codes or "no_rationale" in codes:
        return (f"the AI could not produce a valid entry ({_short(message)})",
                "Read the document and enter the entry on the voucher form if it records a transaction.")
    if getattr(result, "rejected_drafts", 0) == 0 and message:
        return (f"the AI found no entry it could support: {_short(message)}",
                "Read the document. If it records a transaction, enter it on the voucher form; if not, dismiss "
                "this note.")
    return None


def _short(text: str, n: int = 300) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 1] + "…"


def document_note(document_id: int, name: str, doc_type: str, what: str, check: str) -> tuple[dict, str, list]:
    payload = {"title": f"Needs your judgment: {name}"[:160], "severity": "medium",
               "rule": "document:needs_judgment", "entry_ids": [], "document_ids": [int(document_id)],
               "finding": (f"No entry was proposed for {name}"
                           + (f" ({doc_type.replace('_', ' ')})" if doc_type and doc_type != "other" else "")
                           + f": {what}.")[:2000],
               "suggested_action": check[:500]}
    return payload, "Automation could not propose an entry with confidence; a person should decide.", [
        {"type": "document", "document": name, "locator": "whole document"}]


def statement_line_note(line: dict, document_id: int | None, what: str, check: str) -> tuple[dict, str, list]:
    desc = f"{line.get('date', '')} '{line.get('description', '')}' {line.get('amount', '')}".strip()
    payload = {"title": f"Needs your judgment: statement line {desc}"[:160], "severity": "medium",
               "rule": "reconciliation:needs_judgment", "entry_ids": [],
               "document_ids": [int(document_id)] if document_id else [],
               "period": f"{line.get('date', '')} {line.get('line_ref', '')}".strip(),
               "finding": (f"Statement line {desc} is not in the books, and no entry was proposed: {what}.")[:2000],
               "suggested_action": check[:500]}
    return payload, "The line is missing from the books and automation could not draft it with confidence.", [
        {"type": "document", "document": line.get("document", ""), "locator": line.get("line_ref", "statement line")}]


def incomplete_statement_note(document_id: int, name: str, missing: int, completeness: str) -> tuple[dict, str, list]:
    payload = {"title": f"Needs your judgment: {missing} line(s) of {name} not in the books"[:160],
               "severity": "medium", "rule": "reconciliation:not_drafted_incomplete", "entry_ids": [],
               "document_ids": [int(document_id)],
               "finding": (f"{missing} statement line(s) are not in the books, but no entries were drafted because "
                           f"the statement could not be proven read in full ({completeness}).")[:2000],
               "suggested_action": ("Check the statement's lines against the exceptions list (Bank Reconciliation), "
                                    "then draft each missing line from the exceptions table or enter it by hand.")}
    return payload, "Entries are only drafted from a statement read in full.", [
        {"type": "document", "document": name, "locator": "whole document"}]
