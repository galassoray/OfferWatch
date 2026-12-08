"""Plain-language rendering of agent results (pure formatting; decides nothing).

Every agent screen uses these so evidence strength, warnings and the reason for a decline read
the same everywhere.
"""

from __future__ import annotations

from private_ledger import navigation as nav

from private_ledger.entries.common import describe_errors
from private_ledger.ui.components import banner, esc, money

STRENGTH_TEXT = {
    "strong": ("good", "Strong citations", "every amount and the date appear in the cited documents"),
    "moderate": ("attn", "Moderate evidence", "check the notes before approving"),
    "weak": ("bad", "Weak evidence - declined", "amounts are not in the cited documents"),
}
VALIDATOR_CODES = {"account_inactive", "account_missing", "account_unknown", "amount_format", "amount_negative",
                   "amount_precision", "amount_too_large", "amount_type", "date_format", "line_sides", "line_type",
                   "lines_missing", "memo_type", "payload_type", "period_locked", "too_few_lines", "too_many_lines",
                   "unbalanced", "unknown_field"}


def strength_badge(strength: str | None) -> str:
    kind, label, _ = STRENGTH_TEXT.get(strength or "", ("", "Evidence not assessed", ""))
    return f'<span class="pla-ev pla-ev-{kind}">{esc(label)}</span>'


def explain_decline(message: str, errors: list[dict]) -> tuple[str, list[str]]:
    """(why, details) for a declined agent run, in plain language."""
    codes = {e.get("code") for e in errors or []}
    msg = (message or "").removeprefix("No proposal made: ")
    if "weak_evidence" in codes:
        why = ("Weak evidence - declined. The amounts the AI drafted do not appear in the documents it cited, so "
               "nothing was queued. Upload the supporting document or describe the transaction more precisely.")
    elif "duplicate" in codes:
        why = "Already recorded. The books already hold this entry (posted or waiting for review), so it was not drafted again."
    elif "statement_line_mismatch" in codes or "statement_line_not_cited" in codes:
        why = ("The draft did not record the bank statement line as required (same amount and direction on the cash "
               "account, citing the statement), so nothing was queued.")
    elif codes & VALIDATOR_CODES:
        why = "The draft failed the accounting checks even after one correction, so nothing was queued."
    elif "citations" in codes or "no_rationale" in codes:
        why = "The draft did not cite the documents properly or explain itself, so nothing was queued."
    elif "no relevant documents" in msg:
        why = ("No document of this client mentions this. Upload the supporting document first, or describe the "
               "transaction with the words the document uses.")
    elif "not an indexed document" in msg or "not in this client's indexed documents" in msg:
        why = "That document is not available in this client's workspace (or is not searchable yet)."
    else:
        why = f"The AI found nothing the documents clearly support: {msg}" if msg else "The AI made no proposal."
    details = describe_errors([e for e in errors or [] if e.get("code") in VALIDATOR_CODES]) if errors else []
    if not details and msg and not why.endswith(msg):
        details = [msg[:400]]
    return why, details


def drafter_result_html(result, trail: str = "") -> str:
    """Journal-drafter outcome: one card per queued draft, then what was not queued and why."""
    if result.status == "error":
        return banner("danger", "The AI drafter could not run", f"{result.message}. Nothing was queued. If the local "
                      "AI is not running, start Ollama and try again." + trail)
    if result.status != "proposed":
        why, details = explain_decline(result.message, result.errors)
        return banner("info", "The AI did not propose an entry", why + trail, items=details or None)
    queued = [d for d in result.drafts if d.status == "queued"]
    skipped = [d for d in result.drafts if d.status != "queued"]
    head = banner("success", f"{len(queued)} proposal{'s' if len(queued) != 1 else ''} drafted and added to the "
                  "Review Queue", "Nothing has been posted. Each proposal shows its evidence check; a named "
                  "reviewer approves each one." + trail)
    cards = []
    for d in queued:
        ev = d.evidence or {}
        notes = "".join(f"<li>{esc(n)}</li>" for n in ev.get("notes", []))
        cites = ", ".join(f"{nav.a(nav.docname(c['document']), c['document'])} ({esc(c['locator'])})"
                          for c in d.citations)
        cards.append(
            f'<div class="pla-draft"><div class="pla-draft-head"><b>'
            f'{nav.a(nav.proposal(d.proposal_id), "Proposal #" + str(d.proposal_id))}</b> · {esc(d.date)} · '
            f'{esc(d.memo)} · {money(d.total_cents)} {strength_badge(ev.get("strength"))}</div>'
            f'<div class="pla-help">Cites: {cites}</div><ul>{notes}</ul></div>')
    tail = ""
    if skipped:
        tail = banner("warning", f"{len(skipped)} draft{'s' if len(skipped) != 1 else ''} not queued",
                      "These failed a check even after one correction:",
                      items=[f"{d.memo or 'Entry ' + str(d.index)}: {d.problems[0] if d.problems else 'failed'}"
                             for d in skipped])
    return head + "".join(cards) + tail
