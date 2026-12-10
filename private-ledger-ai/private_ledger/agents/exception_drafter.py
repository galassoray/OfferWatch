"""Exception drafter: "Suggest entries for all exceptions" after a reconciliation run.

For every statement exception the reconciliation diagnosed as **not in the books**, it asks the
journal drafter (statement-line mode) for one entry: the entry must record that line on the cash
account with the same amount and direction, cite the statement, and pass the validator, the
evidence check and the duplicate guard. Each draft is a separate ``journal_entry`` proposal that
a named reviewer approves on its own.

It does not draft a line that a pending journal entry already covers (same cash account, same absolute
amount, dated within the matching window: ``controls.history.pending_entries_for_line``); it says
"An entry for this line is already waiting: #N" instead, so a line is never drafted twice.

It deliberately does NOT draft for exceptions whose diagnosis points at an existing entry (booked
backwards, timing difference, another account, possible duplicate charge, transposed digits) or
that are ambiguous or unverifiable: a new entry there would double-count. Those are listed with
the reason so the reviewer can correct the existing entry instead.

It cannot record a match, approve or post: it only calls the drafter, which only enqueues.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from private_ledger.agents import runctx
from private_ledger.controls import audit, history
from private_ledger.controls.reconciliation import NOT_IN_BOOKS, parse_signed_cents
from private_ledger.db import transaction
from private_ledger.workspaces import Workspace

AGENT_NAME = "exception-drafter"
MAX_LINES = 25          # statement lines drafted per run (each is one model call, sometimes two)

# draft(statement_line, instruction) -> journal_drafter.AgentResult
DraftFn = Callable[[dict, str], object]


@dataclass
class LineOutcome:
    exception: dict
    status: str                  # proposed | declined | skipped | error
    message: str
    proposal_ids: list[int] = field(default_factory=list)
    evidence: str = ""
    result: object = None        # the drafter's AgentResult, when it ran
    waiting: list[int] = field(default_factory=list)   # pending entries that already cover the line


@dataclass
class SuggestResult:
    outcomes: list[LineOutcome] = field(default_factory=list)

    def by_status(self, status: str) -> list[LineOutcome]:
        return [o for o in self.outcomes if o.status == status]

    @property
    def proposal_ids(self) -> list[int]:
        return [p for o in self.outcomes for p in o.proposal_ids]


def suggest_entries_for_exceptions(ws: Workspace, exceptions: list[dict], account: str, *, draft: DraftFn,
                                   actor: str, chat_model: str) -> SuggestResult:
    result = SuggestResult()
    drafted = 0
    for e in exceptions:
        category = e.get("category")
        if category != NOT_IN_BOOKS:
            why = e.get("explanation") or e.get("reason") or "not diagnosed as missing from the books"
            result.outcomes.append(LineOutcome(e, "skipped", f"No new entry: {why}"))
            continue
        if not e.get("chunk_id"):
            result.outcomes.append(LineOutcome(e, "skipped", "No new entry: the line has no cited statement source."))
            continue
        waiting = _waiting(ws, e, account, [x for x in exceptions if x is not e and x.get("category") == NOT_IN_BOOKS])
        if waiting:
            result.outcomes.append(LineOutcome(e, "skipped", history.already_waiting_message(waiting) + ".",
                                               waiting=waiting))
            continue
        if drafted >= MAX_LINES:
            result.outcomes.append(LineOutcome(e, "skipped", f"Not drafted: at most {MAX_LINES} lines per run; run "
                                                             "it again for the rest."))
            continue
        drafted += 1
        line = {"date": e.get("date"), "description": e.get("description", ""), "amount": e.get("amount"),
                "chunk_id": e.get("chunk_id"), "account": account, "document": e.get("document", "")}
        instruction = (f"Record the bank statement line dated {line['date']}: '{line['description']}' for "
                       f"{line['amount']} on cash account {account}. The reconciliation found no entry for it; it "
                       f"looks like {e.get('hint') or 'a transaction missing from the books'}.")
        try:
            r = draft(line, instruction)
        except Exception as exc:  # one failing line never stops the others
            result.outcomes.append(LineOutcome(e, "error", f"The drafter failed: {exc}"))
            continue
        status = getattr(r, "status", "error")
        result.outcomes.append(LineOutcome(e, status, getattr(r, "message", ""), list(getattr(r, "proposal_ids", [])),
                                           getattr(r, "evidence", ""), r))
    _record(ws, actor, account, result, chat_model)
    return result


def _cents_of(e: dict) -> int:
    return parse_signed_cents(str(e.get("amount", "")).replace(" ", "")) or 0


def _waiting(ws: Workspace, e: dict, account: str, others: list[dict]) -> list[int]:
    """Pending entries that already cover this statement line (checked afresh before every line, so a
    draft made earlier in the same run counts too). ``others``: the other missing lines of the run."""
    conn = ws.connect()
    try:
        return history.pending_entries_for_line(conn, account, _cents_of(e), str(e.get("date") or ""),
                                                str(e.get("description") or ""),
                                                [(_cents_of(x), str(x.get("date") or "")) for x in others])
    finally:
        conn.close()


def _record(ws: Workspace, actor: str, account: str, result: SuggestResult, chat_model: str) -> None:
    conn = ws.connect()
    try:
        with transaction(conn):
            audit.record(conn, actor, "agent.run", f"agent:{AGENT_NAME}", {**runctx.tag(),
                "instruction": f"Suggest entries for {len(result.outcomes)} statement exception(s) on {account}",
                "outcome": "proposed" if result.proposal_ids else "declined",
                "proposal_ids": result.proposal_ids,
                "sources": sorted({str(o.exception.get("chunk_id")) for o in result.outcomes if o.exception.get("chunk_id")}),
                "source_labels": sorted({str(o.exception.get("document")) for o in result.outcomes
                                         if o.exception.get("document")}),
                "lines": [{"date": o.exception.get("date"), "description": str(o.exception.get("description", ""))[:80],
                           "amount": o.exception.get("amount"), "category": o.exception.get("category"),
                           "status": o.status, "proposal_ids": o.proposal_ids, "waiting": o.waiting,
                           "message": o.message[:200]}
                          for o in result.outcomes][:100],
                "exceptions": [],
                "chat_model": chat_model,
            })
    finally:
        conn.close()
