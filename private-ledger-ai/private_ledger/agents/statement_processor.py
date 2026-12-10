"""Statement processor: "Process this bank statement end-to-end" in one user-triggered run.

Steps, each through an existing propose-only agent:

1. **Check the document** - it must be an indexed document of this client that reads like a bank
   statement (deterministic keyword check; a CSV with a balance column qualifies). Anything else
   is refused before any model call.
2. **Extract and match** - the reconciliation matcher reads every line (CSV in code; PDF by the local
   model, every line verified against the cited text), matches one-to-one and unique splits in
   code, and queues ``bank_match`` / ``bank_match_group`` proposals.
3. **Diagnose** - every unmatched line is explained from the books (wrong side, timing, other
   account, possible duplicate charge, transposed digits, ambiguous, unverifiable, or missing).
4. **Draft entries** - ONLY if step 2 proved the extraction complete (CSV read in code, or a PDF
   whose opening balance + lines = closing balance): the exception drafter queues one journal
   proposal per line that is missing from the books, each through the journal drafter's checks
   (validator, evidence, duplicates, statement-line rule). Otherwise drafting is skipped and the
   reason is reported: a misread PDF must never become booked entries.
5. **Report** - what was proposed, what was skipped and why, and what to do next.

What it refuses to do (by construction, and proven by tests):
* approve, reject, post, record or undo a match, lock a period, or change any posted record: it
  only calls agents that enqueue, and it receives no writer;
* propose a match for an entry it drafted in the same run (that entry is not posted yet): after the
  reviewer approves the entries, running it again proposes those matches;
* draft for an exception that points at an existing entry, or for an unverifiable or ambiguous line;
* draft at all when the statement extraction is not proven complete;
* draft more than ``exception_drafter.MAX_LINES`` lines in one run.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from private_ledger.agents import judgment, runctx
from private_ledger.agents.document_summarizer import keyword_type
from private_ledger.controls import audit, history
from private_ledger.db import transaction
from private_ledger.rag.answer import document_sources
from private_ledger.workspaces import Workspace

AGENT_NAME = "statement-processor"
STATEMENT_TYPES = {"bank_statement", "credit_card_statement"}


@dataclass
class Step:
    name: str
    status: str            # done | skipped | refused | failed
    detail: str


@dataclass
class ProcessResult:
    status: str            # completed | refused | error
    message: str
    steps: list[Step] = field(default_factory=list)
    recon: object = None                    # ReconResult
    suggestions: object = None              # exception_drafter.SuggestResult
    match_proposal_ids: list[int] = field(default_factory=list)
    entry_proposal_ids: list[int] = field(default_factory=list)
    note_proposal_ids: list[int] = field(default_factory=list)
    alternative_proposal_ids: list[int] = field(default_factory=list)   # sketches beside judgment notes
    batch_id: str = ""

    @property
    def proposal_ids(self) -> list[int]:
        return self.match_proposal_ids + self.entry_proposal_ids + self.alternative_proposal_ids + self.note_proposal_ids


def check_statement(ws: Workspace, document_id: int) -> tuple[bool, str]:
    """Deterministic: is this an indexed document of this client that reads like a bank statement?"""
    sources = document_sources(ws, int(document_id))
    if not sources:
        return False, "the document is not an indexed document of this client"
    text = "\n".join(s.text for s in sources[:6])
    is_csv_balance = sources[0].text.startswith("Columns: ") and "balance" in sources[0].text[:300].lower()
    kind = keyword_type(text, is_csv_balance)
    if kind in STATEMENT_TYPES:
        return True, f"'{sources[0].document}' reads like a {kind.replace('_', ' ')}"
    if kind is None and sources[0].text.startswith("Columns: "):
        return True, f"'{sources[0].document}' is a CSV export; it will be read as a statement"
    found = f"it reads like {kind.replace('_', ' ')}" if kind else "it shows no statement markers (period, balances)"
    return False, f"'{sources[0].document}' does not look like a bank statement: {found}"


NOTE_RULES = {  # category -> (severity, title, suggested action)
    "possible_duplicate": ("high", "possible duplicate bank charge",
                           "Compare with the statement; if the bank charged twice, ask for a refund. Do not book it twice."),
    "booked_backwards": ("high", "entry booked on the wrong side",
                         "Reverse the related entry (Posted journal -> Reverse this entry) and book it on the right side."),
    "transposed_digits": ("medium", "possible transposed digits",
                          "Check the amount on the source document; reverse and re-enter the related entry if it is wrong."),
    "other_account": ("medium", "booked through another account",
                      "If it was paid from this bank account, correct the related entry instead of booking it again."),
    "timing": ("low", "timing difference or wrong entry date",
               "Confirm the date on the related entry; no new entry is needed."),
    "ambiguous": ("medium", "several entries fit this line",
                  "Decide which posted entry this line is, then match it on the next run or by hand."),
    "unverifiable": ("medium", "line could not be verified in the statement",
                     "Check the printed statement; the line was left out of the reconciliation totals."),
}


def exception_notes(exceptions: list[dict], document_id: int) -> list[tuple[dict, dict]]:
    """(review-note payload, statement citation) for every exception that is NOT simply missing from
    the books (pure)."""
    notes = []
    for e in exceptions:
        rule = NOTE_RULES.get(e.get("category"))
        if not rule:
            continue
        severity, label, action = rule
        related = e.get("related_entry_id")
        finding = e.get("explanation") or e.get("reason") or label
        notes.append(({"title": f"Statement {e.get('date')} {str(e.get('description', ''))[:60]} {e.get('amount')}: "
                               f"{label}"[:160],
                      "severity": severity, "finding": finding[:2000], "rule": f"reconciliation:{e.get('category')}",
                      "entry_ids": [related] if isinstance(related, int) else [], "document_ids": [document_id],
                      "suggested_action": action, "period": f"{e.get('date')} {e.get('line_ref', '')}".strip()},
                      {"type": "document", "chunk_id": e.get("chunk_id"), "document": e.get("document", ""),
                       "locator": e.get("locator", ""), "excerpt": finding[:240]}))
    return notes


def process_statement(ws: Workspace, document_id: int, account: str, *, reconcile: Callable, suggest: Callable,
                      actor: str, chat_model: str, raise_note: Callable | None = None,
                      progress: Callable[[float, str], None] | None = None,
                      sketch: Callable | None = None) -> ProcessResult:
    """``reconcile(document_id, account) -> ReconResult``; ``suggest(exceptions, account) -> SuggestResult``;
    ``raise_note(payload, rationale, citations) -> proposal id`` queues a review note;
    ``sketch(statement_line, account) -> [alternatives.Sketch]`` drafts alternatives beside a note."""
    with runctx.batch(AGENT_NAME) as run:
        res = _process(ws, document_id, account, reconcile, suggest, raise_note, progress or (lambda f, d: None),
                       sketch)
        res.batch_id = run["batch_id"]
        return _finish(ws, actor, document_id, account, res, chat_model)


def _process(ws, document_id, account, reconcile, suggest, raise_note, progress, sketch=None) -> ProcessResult:
    res = ProcessResult("completed", "")
    try:
        progress(0.05, "Step 1 of 5: checking the document")
        ok, why = check_statement(ws, document_id)
        res.steps.append(Step("Check the document", "done" if ok else "refused", why))
        if not ok:
            res.status, res.message = "refused", f"Not processed: {why}."
            return res

        progress(0.15, "Step 2 of 5: reading every statement line and matching it with posted cash entries")
        r = reconcile(document_id, account)
        res.recon = r
        if r.status != "completed":
            res.steps.append(Step("Extract and match", "failed" if r.status == "error" else "refused", r.message))
            res.status, res.message = ("error" if r.status == "error" else "refused"), r.message
            return res
        res.match_proposal_ids = sorted({p["proposal_id"] for p in r.proposals})
        n_split = len({p["proposal_id"] for p in r.proposals if p.get("split")})
        res.steps.append(Step("Extract and match", "done",
                              f"{r.statement_lines} statement line(s) read; {len(res.match_proposal_ids)} match "
                              f"proposal(s) queued ({n_split} split); {r.already_claimed} already matched or waiting. "
                              f"{r.completeness}"))

        progress(0.45, "Step 3 of 5: explaining every unmatched line from the books")
        cats: dict[str, int] = {}
        for e in r.exceptions:
            cats[e.get("category", "other")] = cats.get(e.get("category", "other"), 0) + 1
        missing = cats.get("not_in_books", 0)
        res.steps.append(Step("Diagnose exceptions", "done",
                              f"{len(r.exceptions)} exception(s): " + (", ".join(f"{n} {c.replace('_', ' ')}"
                                                                                for c, n in sorted(cats.items()))
                                                                      or "none") + "."))

        progress(0.55, f"Step 4 of 5: drafting entries for {missing} line(s) missing from the books")
        if not missing:
            res.steps.append(Step("Draft missing entries", "skipped", "No statement line is missing from the books."))
        elif not r.complete_verified:
            judged = ""
            if raise_note is not None:      # say so in the queue, not only on this screen
                pid = raise_note(*judgment.incomplete_statement_note(document_id, r.document_name, missing,
                                                                     r.completeness))
                if pid:
                    res.note_proposal_ids.append(pid)
                    judged = f" Review note #{pid} lists what needs your judgment."
            res.steps.append(Step("Draft missing entries", "refused",
                                  "The statement extraction is not proven complete (" + r.completeness + "). Entries "
                                  "are only drafted from a statement read in full; use the exceptions table to draft "
                                  "them one by one after checking the statement." + judged))
        else:
            out = suggest(r.exceptions, account)
            res.suggestions = out
            res.entry_proposal_ids = out.proposal_ids
            declined = [o for o in out.outcomes if o.status in ("declined", "error")]
            covered = [o for o in out.outcomes if getattr(o, "waiting", None)]
            judged = 0
            for o in out.outcomes:          # a missing line the drafter could not support: ask a person
                why = judgment.explain(o.result) if o.status == "declined" and o.result is not None else None
                if why and raise_note is not None:
                    e = o.exception
                    alts = list(sketch(e, account)) if sketch is not None else []
                    res.alternative_proposal_ids += [a.proposal_id for a in alts]
                    figures = [f"statement line {e.get('date', '')} '{e.get('description', '')}' {e.get('amount', '')} "
                               f"on account {account}"]
                    used = judgment.amounts_mentioned(getattr(o.result, "message", ""))
                    if used:
                        figures.append("the AI's draft used " + ", ".join(used))
                    hint = e.get("hint") or ""
                    readings = ([f"it looks like {hint}"] if hint else []) + judgment.READINGS.get(
                        judgment.category(o.result), [])
                    pid = raise_note(*judgment.statement_line_note(
                        e, document_id, *why, figures, readings[:3],
                        [f"#{a.proposal_id} {a.description}" for a in alts]))
                    if pid:
                        res.note_proposal_ids.append(pid)
                        judged += 1
            res.steps.append(Step("Draft missing entries", "done",
                                  f"{len(res.entry_proposal_ids)} journal proposal(s) queued for {missing} missing "
                                  f"line(s)" + (f"; {len(declined)} not drafted (see the list)" if declined else "")
                                  + ("; " + "; ".join(f"{o.exception.get('date', '')} "
                                                      f"{o.exception.get('description', '')}: "
                                                      + history.already_waiting_message(o.waiting)
                                                      for o in covered) if covered else "")
                                  + (f"; {judged} \"needs your judgment\" review note(s) explain why" if judged else "")
                                  + (f", with {len(res.alternative_proposal_ids)} alternative entr"
                                     f"{'y' if len(res.alternative_proposal_ids) == 1 else 'ies'} from past entries"
                                     if res.alternative_proposal_ids else "")
                                  + ". Lines pointing at existing entries were not drafted, so nothing is counted twice."))
        progress(0.85, "Step 5 of 5: raising review notes for lines that point at existing entries")
        notes = exception_notes(r.exceptions, document_id)
        if notes and raise_note is not None:
            raised = 0
            for payload, cite in notes:
                pid = raise_note(payload, f"Statement exception diagnosed in code: {payload['finding']}"[:1000], [cite])
                if pid:
                    res.note_proposal_ids.append(pid)
                    raised += 1
            res.steps.append(Step("Raise review notes", "done",
                                  f"{raised} review note(s) queued for lines that point at an existing entry or need a "
                                  f"decision ({len(notes) - raised} already raised earlier)."))
        else:
            res.steps.append(Step("Raise review notes", "skipped", "No unmatched line needs a review note."))
        nxt = []
        if res.note_proposal_ids:
            nxt.append("acknowledge or dismiss the review notes after correcting the entries they point at")
        if res.match_proposal_ids:
            nxt.append("approve or reject the match proposals")
        if res.entry_proposal_ids:
            nxt.append("approve or reject the drafted entries, then run this again so the new entries are matched")
        other = len(r.exceptions) - missing
        if other:
            nxt.append(f"correct the {other} exception(s) that point at existing entries")
        res.steps.append(Step("Next steps", "done", ("In the Review Queue: " + "; ".join(nxt) + ".") if nxt else
                              "Nothing is waiting: the statement is fully matched."))
        res.message = (f"Processed '{r.document_name}': {len(res.match_proposal_ids)} match proposal(s), "
                       f"{len(res.entry_proposal_ids)} journal proposal(s) and {len(res.note_proposal_ids)} review "
                       "note(s) queued for review. Nothing was approved, posted or matched.")
        progress(1.0, "Done")
    except Exception as exc:
        res.status, res.message = "error", f"Processing failed: {exc}"
        res.steps.append(Step("Stopped", "failed", str(exc)))
    return res


def _finish(ws, actor, document_id, account, res: ProcessResult, chat_model) -> ProcessResult:
    conn = ws.connect()
    row = conn.execute("SELECT original_name FROM documents WHERE id = ?", (document_id,)).fetchone()
    name = row["original_name"] if row else f"#{document_id}"
    try:
        with transaction(conn):
            audit.record(conn, actor, "agent.run", f"agent:{AGENT_NAME}", {**runctx.tag(),
                "instruction": f"Process statement '{name}' end to end against account {account}",
                "outcome": {"completed": "proposed" if res.proposal_ids else "completed"}.get(res.status, res.status),
                "message": res.message[:500], "proposal_ids": res.proposal_ids,
                "match_proposal_ids": res.match_proposal_ids, "entry_proposal_ids": res.entry_proposal_ids,
                "note_proposal_ids": res.note_proposal_ids, "alternative_proposal_ids": res.alternative_proposal_ids,
                "batch": True,
                "sources": [f"document:{document_id}"], "source_labels": [name], "document_id": document_id,
                "exceptions": [],
                "steps": [{"name": s.name, "status": s.status, "detail": s.detail[:300]} for s in res.steps],
                "chat_model": chat_model})
    finally:
        conn.close()
    return res
