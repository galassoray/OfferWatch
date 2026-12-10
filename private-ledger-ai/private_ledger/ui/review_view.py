"""Plain-language rendering of a proposal for the reviewer (no JSON).

Pure formatting: it reads nothing and decides nothing. The validator and the
review queue remain the only judges of whether a proposal can be approved.
"""

from __future__ import annotations

import json
from decimal import Decimal, InvalidOperation

from private_ledger import navigation as nav
from private_ledger.entries.common import describe_errors


def _cell(value) -> str:
    text = "" if value is None else str(value)
    return text.replace("\\", "\\\\").replace("|", "\\|").replace("\n", " ").replace("<", "&lt;").strip()


def _entry(n, label: str | None = None) -> str:
    try:
        return nav.md(nav.entry(int(n)), label or f"journal entry #{int(n)}")
    except (TypeError, ValueError):
        return _cell(n)


def _account(code: str, label: str | None = None) -> str:
    return nav.md(nav.account(code), label or code) if code else ""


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
        return "**Bulk Upload** (spreadsheet)"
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
        out.append(f"| {_account(code) if acct else _cell(code)} | {_cell(name)} | "
                   f"{_money(dr) if dr is not None else _cell(ln.get('debit'))} | "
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
        ledger = (ledger_line["entry_date"], f"{_cell(ledger_line['memo'])} ("
                                              f"{_entry(ledger_line['entry_id'], 'journal entry ' + str(ledger_line['entry_id']))}, "
                                              f"line {ledger_line['line_no']})", f"{side} {_money(Decimal(cents) / 100)}")
    else:
        ledger = ("", "⚠️ ledger line not found", "")
    return [
        "| | Bank statement | Ledger |", "|---|---|---|",
        f"| Date | {_cell(bank.get('date'))} | {_cell(ledger[0])} |",
        f"| Description | {_cell(bank.get('description'))} | {ledger[1]} |",
        f"| Account | | {_account(account) if acct_name else _cell(account)} {_cell(acct_name)} |",
        f"| Amount | {_money(amt) if amt is not None else _cell(bank.get('amount'))}{direction} | {ledger[2]} |",
        f"| Where | {_cell(bank.get('line_ref'))} | |",
        "",
        "Approving records that these two are the same transaction. **It does not create or change any "
        "journal entry.**",
    ]


def _group_table(payload: dict, lines: list[dict], chart: dict) -> list[str]:
    banks = [b for b in payload.get("bank_lines") or [] if isinstance(b, dict)]
    account = str(payload.get("account", ""))
    acct_name = chart[account].name if account in chart else ""
    out = [f"Cash account **{_account(account) if acct_name else _cell(account)} {_cell(acct_name)}**", "",
           "| Side | Date | Description | Amount |", "|---|---|---|--:|"]
    bank_total = Decimal(0)
    for b in banks:
        amt = _amount(b.get("amount"))
        bank_total += amt or 0
        out.append(f"| Statement ({_cell(b.get('line_ref'))}) | {_cell(b.get('date'))} | {_cell(b.get('description'))} | "
                   f"{_money(amt) if amt is not None else _cell(b.get('amount'))} |")
    ledger_total = Decimal(0)
    for ln in lines:
        signed = Decimal(ln["debit_cents"] - ln["credit_cents"]) / 100
        ledger_total += signed
        out.append(f"| Ledger ({_entry(ln['entry_id'], 'entry ' + str(ln['entry_id']))}, line {ln['line_no']}) | "
                   f"{_cell(ln['entry_date'])} | "
                   f"{_cell(ln['memo'])} | {_money(signed)} |")
    if len(lines) < len(payload.get("journal_line_ids") or []):
        out.append("| Ledger | | ⚠️ a cited ledger line was not found | |")
    same = "the two sides agree" if bank_total == ledger_total else "**the two sides differ**"
    out += [f"| **Totals** | | Statement {_money(bank_total)} · Ledger {_money(ledger_total)} | {same} |", "",
            "A **split match** joins one statement line to several posted ledger lines (or several statement lines "
            "to one ledger line), for example a deposit of two checks. Approving records that link. **It does not "
            "create or change any journal entry.**"]
    return out


def _unmatch_block(payload: dict, match: dict | None) -> list[str]:
    if not match:
        return ["⚠️ The match this request refers to was not found."]
    label = f"match #{match['id']}" if match["kind"] == "single" else f"split match #{match['id']}"
    out = [f"Undo recorded **{label}** on account {_cell(match['account'])}, recorded by "
           f"{_cell(match['matched_by'])} on {str(match['matched_at'])[:16].replace('T', ' ')} UTC.", "",
           "| Statement line | Date | Amount |", "|---|---|--:|"]
    for x in match["statement"]:
        out.append(f"| {_cell(x['description']) or _cell(x['line_ref'])} | {_cell(x['date'])} | "
                   f"{_money(Decimal(x['amount_cents']) / 100)} |")
    out += ["", "Journal entries in the match: " + ", ".join(_entry(e, f"#{e}") for e in match["entries"]),
            "", f"**Reason given:** {_cell(payload.get('reason'))}", "",
            "Approving marks the match as undone: its lines become open for matching again. **The match itself "
            "is not deleted**; it stays in the history with this reason and your name. No journal entry changes."]
    if match.get("undone"):
        out.insert(0, f"⚠️ This match was already undone by {_cell(match['undone']['voided_by'])}.")
    return out


def _citations(citations: list, documents: dict | None = None, accounts=frozenset()) -> list[str]:
    documents = documents or {}

    def doc(name) -> str:
        if name in documents:
            return nav.md(nav.document(documents[name]), name)
        return nav.md(nav.docname(name), name) if name else ""

    out = []
    for c in citations or []:
        if not isinstance(c, dict):
            continue
        if c.get("type") == "reversal_of":
            out.append(f"- ↩ Reverses {_entry(c.get('journal_entry_id'))} ({_cell(c.get('entry_date'))}, "
                       f"\"{_cell(c.get('memo'))}\", {_cell(c.get('amount'))})")
        elif c.get("type") == "assembly":
            docs = ", ".join(doc(d) for d in c.get("documents") or [])
            out.append(f"- 🧩 Assembled from {len(c.get('documents') or [])} documents: {docs}")
            if c.get("grouped_because"):
                out.append(f"  - **Why these documents were grouped** (checked in code): "
                           f"{_cell(c.get('grouped_because'))}")
            elif c.get("shared_amounts"):
                out.append(f"  - Amount in every document: {_cell((c.get('shared_amounts') or [''])[0])}")
            for ctx in (c.get("context") or [])[:3]:
                out.append("  - Already in the books (read-only context): "
                           + nav.linkify(str(ctx).replace("pending proposal", "proposal"), markdown=True))
        elif c.get("type") in ("match", "evidence"):
            continue                      # shown in their own sections
        elif c.get("type") == "ledger":
            out.append(f"- 📒 Ledger: {_entry(c.get('journal_entry_id'))}, {_cell(c.get('entry_date'))}, "
                       f"\"{_cell(c.get('memo'))}\", {_cell(c.get('amount'))}")
        else:
            where = ", ".join(x for x in (doc(c.get("document")) if c.get("document") else "", _cell(c.get("locator")))
                              if x)
            excerpt = _cell(c.get("excerpt"))[:240]
            out.append(f"- 📄 {where or 'document'}" + (f": \"{excerpt}\"" if excerpt else ""))
    return out


KIND_LABELS = {"journal_entry": "Journal entry", "bank_match": "Bank match", "bank_match_group": "Split match",
               "bank_unmatch": "Undo a match", "review_note": "Review note"}


def proposal_summary_md(row: dict, chart: dict, ledger_line: dict | None = None,
                        live_validation: dict | None = None, context: dict | None = None) -> str:
    """``live_validation`` (for pending proposals) is shown instead of the result stored at queue time.
    ``context`` carries the ledger lines of a split match or the recorded match an undo refers to."""
    payload = json.loads(row["payload"])
    validation = live_validation if live_validation is not None else json.loads(row.get("validation") or "{}")
    context = context or {}
    kind = KIND_LABELS.get(row["kind"], row["kind"])
    parts = [f"### Proposal {row['id']} · {kind} · {row['status']}",
             f"Proposed by {who(row['source'])} on {str(row['created_at'])[:16].replace('T', ' ')} UTC", "",
             _validation(validation, live=live_validation is not None), ""]
    reversed_entry = next((c for c in json.loads(row.get("citations") or "[]")
                           if isinstance(c, dict) and c.get("type") == "reversal_of"), None)
    if reversed_entry:
        parts += [f"> ↩ **Reversal of {_entry(reversed_entry.get('journal_entry_id'))}** "
                  f"({_cell(reversed_entry.get('entry_date'))}, \"{_cell(reversed_entry.get('memo'))}\", "
                  f"{_cell(reversed_entry.get('amount'))}). Approving posts the opposite entry; the original entry "
                  "stays exactly as it is. An entry can be reversed only once.", ""]
    if row["kind"] == "bank_match":
        parts += ["#### The match", *_match_table(payload, ledger_line or context.get("ledger_line"), chart)]
    elif row["kind"] == "bank_match_group":
        parts += ["#### The split match", *_group_table(payload, context.get("ledger_lines") or [], chart)]
    elif row["kind"] == "review_note":
        sev = {"high": "🔴 High", "medium": "🟡 Medium", "low": "⚪ Low"}.get(payload.get("severity"), "?")
        refs = ", ".join(_entry(e, f"#{e}") for e in payload.get("entry_ids") or [] if isinstance(e, int))
        by_id = {v: k for k, v in (context.get("documents") or {}).items()}
        docs = ", ".join(nav.md(nav.document(d), by_id[d]) for d in payload.get("document_ids") or []
                         if isinstance(d, int) and d in by_id)
        link = lambda t: nav.linkify(t, markdown=True, accounts=context.get("accounts") or frozenset(),  # noqa: E731
                                     documents=context.get("documents") or {})
        parts += ["#### The finding", f"**{link(payload.get('title'))}** · severity {sev}"
                  + (f" · period {_cell(payload.get('period'))}" if payload.get("period") else ""), "",
                  f"> {link(payload.get('finding'))}", ""]
        if refs:
            parts.append(f"Journal entries concerned: {refs}.")
        if docs:
            parts.append(f"Documents concerned: {docs}.")
        if payload.get("suggested_action"):
            parts.append(f"**Suggested action:** {link(payload.get('suggested_action'))}")
        if context.get("actions"):
            parts += ["", "**One click** (queues a proposal for review; nothing is posted): "
                      + " ".join(nav.md(t, label) for label, t in context["actions"])]
        parts += ["", "**Approve = acknowledge** (you reviewed it); **Reject = dismiss** (not an issue). Either way "
                  "the books do not change: any correction is a separate proposal with its own approval."]
    elif row["kind"] == "bank_unmatch":
        parts += ["#### Undo a recorded match", *_unmatch_block(payload, context.get("match"))]
    else:
        parts += ["#### The entry", *_journal_table(payload, chart)]
    all_cites = json.loads(row.get("citations") or "[]")
    if context.get("links"):
        parts += ["", "**Go to:** " + " · ".join(nav.md(t, label) for label, t in context["links"])]
    if row["status"] == "pending":
        from private_ledger.controls.priority import impact
        what = impact(row["kind"], payload if isinstance(payload, dict) else {}, all_cites, chart)
        if what:
            parts += ["", f"**If you approve:** {_cell(what)}"]
    if (row.get("rationale") or "").strip():
        parts += ["", "#### Why", "> " + nav.linkify(row["rationale"], markdown=True,
                                                     accounts=context.get("accounts") or frozenset(),
                                                     documents=context.get("documents") or {})]
    check = next((c for c in all_cites if isinstance(c, dict) and c.get("type") == "evidence"), None)
    if check:
        icon = {"strong": "🟢", "moderate": "🟡", "weak": "🔴"}.get(check.get("strength"), "⚪")
        parts += ["", "#### Evidence check (done in code before queuing)",
                  f"{icon} **{_cell(check.get('label') or check.get('strength'))}**",
                  *[f"- {_cell(n)}" for n in check.get("notes") or []]]
    cites = _citations(all_cites, context.get("documents"), context.get("accounts") or frozenset())
    if cites:
        parts += ["", "#### Evidence", *cites]
    if row["status"] != "pending":
        parts += ["", f"**Decision:** {row['status']} by {_cell(row.get('decided_by'))} on "
                      f"{str(row.get('decided_at') or '')[:16].replace('T', ' ')} UTC"
                  + (f": \"{_cell(row.get('decision_note'))}\"" if row.get("decision_note") else "")]
    return "\n".join(parts)
