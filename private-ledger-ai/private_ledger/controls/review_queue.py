"""Human review queue: the only gate between a proposal and the ledger.

Flow::

    agent / user  --enqueue()-->  proposals(pending)  --approve()/reject()-->  human decision
                                                        |
                                    validator re-run, entry posted, audit rows,
                                    all in one transaction (all or nothing)
"""

from __future__ import annotations

import json
import secrets
import sqlite3
from dataclasses import dataclass

from private_ledger.controls import audit
from private_ledger.controls.corrections import reversal_conflict
from private_ledger.controls.ledger import _post_approved_entry, load_chart
from private_ledger.controls.period import get_period_lock
from private_ledger.controls.review_notes import note_context, validate_review_note
from private_ledger.controls.reconciliation import (
    MatchValidation,
    _record_approved_group,
    _record_approved_match,
    _record_approved_unmatch,
    validate_bank_proposal,
)
from private_ledger.controls.validation import ValidationResult, parse_payload, validate_journal_entry
from private_ledger.db import transaction

BANK_KINDS = {"bank_match", "bank_match_group", "bank_unmatch"}
KINDS = {"journal_entry", "review_note"} | BANK_KINDS


class ReviewError(RuntimeError):
    pass


@dataclass(frozen=True)
class Decision:
    proposal_id: int
    status: str
    journal_entry_id: int | None = None
    validation: ValidationResult | MatchValidation | None = None
    bank_match_id: int | None = None
    group_id: int | None = None          # split match recorded
    void_id: int | None = None           # match undone
    note_acknowledged: bool = False      # review note acknowledged (changes nothing in the books)

    def outcome(self) -> str:
        """Plain-English result of an approval."""
        if self.journal_entry_id:
            return f"posted as journal entry #{self.journal_entry_id}"
        if self.bank_match_id:
            return f"bank match #{self.bank_match_id} recorded"
        if self.group_id:
            return f"split match #{self.group_id} recorded"
        if self.void_id:
            return "match undone (kept in the history)"
        if self.note_acknowledged:
            return "review note acknowledged (the books are unchanged)"
        return self.status


def _require_reviewer(reviewer: str) -> str:
    reviewer = (reviewer or "").strip()
    if len(reviewer) < 2:
        raise ReviewError("Enter your name or initials as reviewer before deciding.")
    return reviewer


def enqueue(
    conn: sqlite3.Connection,
    *,
    source: str,
    kind: str,
    payload: dict,
    rationale: str = "",
    citations: list | None = None,
) -> int:
    """Queue a proposal. Never touches the ledger. Validation result is stored for display only."""
    if kind not in KINDS:
        raise ReviewError(f"unknown proposal kind {kind!r}")
    if not (source.startswith("agent:") or source.startswith("user:")):
        raise ReviewError("source must be 'agent:<name>' or 'user:<name>'")
    payload_json = audit.canonical_json(payload)
    with transaction(conn):
        if kind in BANK_KINDS:
            result = validate_bank_proposal(conn, kind, parse_payload(payload_json))
        elif kind == "review_note":
            parsed = parse_payload(payload_json)
            result = validate_review_note(parsed, note_context(conn, parsed))
        else:
            result = validate_journal_entry(parse_payload(payload_json), load_chart(conn), get_period_lock(conn))
        now = audit.utc_now()
        cur = conn.execute(
            "INSERT INTO proposals (created_at, source, kind, payload, rationale, citations, validation) "
            "VALUES (?,?,?,?,?,?,?)",
            (now, source, kind, payload_json, rationale or "", json.dumps(citations or []), result.to_json()),
        )
        pid = int(cur.lastrowid)
        audit.record(conn, source, "proposal.queued", f"proposal:{pid}",
                     {"kind": kind, "valid": result.ok, "error_codes": [e["code"] for e in result.errors]})
    return pid


def list_proposals(conn: sqlite3.Connection, status: str | None = "pending") -> list[sqlite3.Row]:
    if status:
        return conn.execute("SELECT * FROM proposals WHERE status = ? ORDER BY id", (status,)).fetchall()
    return conn.execute("SELECT * FROM proposals ORDER BY id DESC").fetchall()


def get_proposal(conn: sqlite3.Connection, proposal_id: int) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM proposals WHERE id = ?", (proposal_id,)).fetchone()
    if row is None:
        raise ReviewError(f"proposal {proposal_id} not found")
    return row


def approve(conn: sqlite3.Connection, proposal_id: int, reviewer: str, note: str = "") -> Decision:
    reviewer = _require_reviewer(reviewer)
    with transaction(conn):
        row = get_proposal(conn, proposal_id)
        if row["status"] != "pending":
            raise ReviewError(f"proposal {proposal_id} is already {row['status']}")
        if row["kind"] in BANK_KINDS:
            decision = _approve_bank_proposal(conn, row, reviewer, note)
            if decision.status == "approved":
                return decision
            blocked = decision.validation
        elif row["kind"] == "review_note":
            payload = parse_payload(row["payload"])
            result = validate_review_note(payload, note_context(conn, payload))
            if result.ok:
                now = audit.utc_now()
                conn.execute(
                    "UPDATE proposals SET status = 'approved', decided_by = ?, decided_at = ?, decision_note = ?, "
                    "validation = ? WHERE id = ?", (reviewer, now, note, result.to_json(), proposal_id))
                audit.record(conn, reviewer, "proposal.approved", f"proposal:{proposal_id}",
                             {"note": note, "kind": "review_note"})
                audit.record(conn, reviewer, "review_note.acknowledged", f"proposal:{proposal_id}",
                             {"title": result.note["title"], "severity": result.note["severity"],
                              "rule": result.note.get("rule", ""), "note": note})
                return Decision(proposal_id, "approved", None, result, note_acknowledged=True)
            blocked = result
        else:
            # Never trust the stored validation: re-run it against the current chart.
            result = validate_journal_entry(parse_payload(row["payload"]), load_chart(conn), get_period_lock(conn))
            conflict = reversal_conflict(conn, row) if result.ok else None
            if conflict is not None:  # an entry can be reversed only once
                result = ValidationResult(False, [conflict])
            if not result.ok or result.entry is None:
                blocked = result
            else:
                blocked = None
                now = audit.utc_now()
                conn.execute(
                    "UPDATE proposals SET status = 'approved', decided_by = ?, decided_at = ?, decision_note = ?, "
                    "validation = ? WHERE id = ?",
                    (reviewer, now, note, result.to_json(), proposal_id),
                )
                audit.record(conn, reviewer, "proposal.approved", f"proposal:{proposal_id}", {"note": note})
                entry_id = _post_approved_entry(conn, proposal_id, result.entry, reviewer, now)
                return Decision(proposal_id, "approved", entry_id, result)
    # Record the blocked attempt in its own transaction (the one above wrote nothing).
    with transaction(conn):
        audit.record(conn, reviewer, "proposal.approval_blocked", f"proposal:{proposal_id}",
                     {"error_codes": [e["code"] for e in blocked.errors]})
    return Decision(proposal_id, "pending", None, blocked)


def _approve_bank_proposal(conn: sqlite3.Connection, row: sqlite3.Row, reviewer: str, note: str) -> Decision:
    """Re-validate a reconciliation proposal against fresh database facts and record it.
    Caller owns the transaction. The triggers check the write a final time."""
    kind = row["kind"]
    result = validate_bank_proposal(conn, kind, parse_payload(row["payload"]))
    if not result.ok or result.match is None:
        return Decision(row["id"], "pending", None, result)
    now = audit.utc_now()
    conn.execute(
        "UPDATE proposals SET status = 'approved', decided_by = ?, decided_at = ?, decision_note = ?, "
        "validation = ? WHERE id = ?",
        (reviewer, now, note, result.to_json(), row["id"]),
    )
    audit.record(conn, reviewer, "proposal.approved", f"proposal:{row['id']}", {"note": note, "kind": kind})
    if kind == "bank_match":
        return Decision(row["id"], "approved", None, result,
                        bank_match_id=_record_approved_match(conn, row["id"], result.match, reviewer, now))
    if kind == "bank_match_group":
        return Decision(row["id"], "approved", None, result,
                        group_id=_record_approved_group(conn, row["id"], result.match, reviewer, now))
    return Decision(row["id"], "approved", None, result,
                    void_id=_record_approved_unmatch(conn, row["id"], result.match, reviewer, now))


def reject(conn: sqlite3.Connection, proposal_id: int, reviewer: str, note: str = "") -> Decision:
    reviewer = _require_reviewer(reviewer)
    with transaction(conn):
        row = get_proposal(conn, proposal_id)
        if row["status"] != "pending":
            raise ReviewError(f"proposal {proposal_id} is already {row['status']}")
        conn.execute(
            "UPDATE proposals SET status = 'rejected', decided_by = ?, decided_at = ?, decision_note = ? WHERE id = ?",
            (reviewer, audit.utc_now(), note, proposal_id),
        )
        audit.record(conn, reviewer, "proposal.rejected", f"proposal:{proposal_id}", {"note": note})
    return Decision(proposal_id, "rejected")


# --------------------------------------------------------------------------- bulk approval
MAX_BATCH = 200


@dataclass(frozen=True)
class BatchItem:
    proposal_id: int
    outcome: str                      # approved | blocked | skipped
    detail: str
    journal_entry_id: int | None = None
    bank_match_id: int | None = None
    errors: tuple = ()


@dataclass(frozen=True)
class BatchResult:
    batch_id: str
    reviewer: str
    items: tuple[BatchItem, ...]

    def by_outcome(self, outcome: str) -> list[BatchItem]:
        return [i for i in self.items if i.outcome == outcome]


def approve_batch(conn: sqlite3.Connection, proposal_ids, reviewer: str, note: str = "") -> BatchResult:
    """Approve several proposals with one named reviewer.

    Behaviour (chosen as the safer and clearer option):
    * every proposal goes through ``approve()`` individually: fresh validation against the
      current chart and period lock, its own transaction, its own audit rows, and the
      database triggers. A batch can never approve anything a single approval would refuse;
    * proposals that fail stay pending and are reported with their reasons; valid ones are
      approved. Blocking the whole batch would add no safety and would hide which items
      need attention;
    * the batch is bracketed by ``proposal.batch_started`` and ``proposal.batch_completed``
      audit events. A crash part-way leaves a start without a completion, and every item
      processed before it already has its own approval or block record;
    * a database refusal of one item (e.g. a trigger) is recorded as blocked and the batch
      continues; nothing is posted for that item.
    """
    reviewer = _require_reviewer(reviewer)
    try:
        ids = list(dict.fromkeys(int(i) for i in proposal_ids))
    except (TypeError, ValueError):
        raise ReviewError("Proposal numbers must be whole numbers.") from None
    if not ids:
        raise ReviewError("Select at least one pending proposal.")
    if len(ids) > MAX_BATCH:
        raise ReviewError(f"Approve at most {MAX_BATCH} proposals at a time.")
    batch_id = secrets.token_hex(6)
    with transaction(conn):
        audit.record(conn, reviewer, "proposal.batch_started", f"batch:{batch_id}",
                     {"proposal_ids": ids, "note": note})

    items: list[BatchItem] = []
    for pid in ids:
        try:
            row = get_proposal(conn, pid)
        except ReviewError:
            items.append(BatchItem(pid, "skipped", "not found in this workspace"))
            continue
        if row["status"] != "pending":
            items.append(BatchItem(pid, "skipped", f"already {row['status']}"))
            continue
        try:
            d = approve(conn, pid, reviewer, note)
        except ReviewError as exc:
            items.append(BatchItem(pid, "skipped", str(exc)))
            continue
        except sqlite3.DatabaseError as exc:  # a trigger refused it; approve() rolled back
            items.append(BatchItem(pid, "blocked", f"the database refused it: {exc}"))
            continue
        if d.status == "approved":
            what = d.outcome()
            items.append(BatchItem(pid, "approved", what, d.journal_entry_id, d.bank_match_id))
        else:
            errors = tuple(d.validation.errors) if d.validation else ()
            items.append(BatchItem(pid, "blocked", "failed validation", errors=errors))

    with transaction(conn):
        audit.record(conn, reviewer, "proposal.batch_completed", f"batch:{batch_id}", {
            "approved": [i.proposal_id for i in items if i.outcome == "approved"],
            "blocked": {str(i.proposal_id): [e.get("code") for e in i.errors] or [i.detail] for i in items
                        if i.outcome == "blocked"},
            "skipped": {str(i.proposal_id): i.detail for i in items if i.outcome == "skipped"},
        })
    return BatchResult(batch_id, reviewer, tuple(items))
