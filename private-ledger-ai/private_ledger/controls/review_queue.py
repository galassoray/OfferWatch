"""Human review queue: the only gate between a proposal and the ledger.

Flow::

    agent / user  --enqueue()-->  proposals(pending)  --approve()/reject()-->  human decision
                                                        |
                                    validator re-run, entry posted, audit rows,
                                    all in one transaction (all or nothing)
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass

from private_ledger.controls import audit
from private_ledger.controls.ledger import _post_approved_entry, load_chart
from private_ledger.controls.period import get_period_lock
from private_ledger.controls.reconciliation import (
    MatchValidation,
    _record_approved_match,
    match_context,
    validate_bank_match,
)
from private_ledger.controls.validation import ValidationResult, parse_payload, validate_journal_entry
from private_ledger.db import transaction

KINDS = {"journal_entry", "bank_match"}


class ReviewError(RuntimeError):
    pass


@dataclass(frozen=True)
class Decision:
    proposal_id: int
    status: str
    journal_entry_id: int | None = None
    validation: ValidationResult | MatchValidation | None = None
    bank_match_id: int | None = None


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
        if kind == "bank_match":
            parsed = parse_payload(payload_json)
            result = validate_bank_match(parsed, match_context(conn, parsed))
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
        if row["kind"] == "bank_match":
            decision = _approve_bank_match(conn, row, reviewer, note)
            if decision.status == "approved":
                return decision
            blocked = decision.validation
        else:
            # Never trust the stored validation: re-run it against the current chart.
            result = validate_journal_entry(parse_payload(row["payload"]), load_chart(conn), get_period_lock(conn))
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


def _approve_bank_match(conn: sqlite3.Connection, row: sqlite3.Row, reviewer: str, note: str) -> Decision:
    """Re-validate a bank match against fresh database facts and record it. Caller owns the transaction."""
    payload = parse_payload(row["payload"])
    result = validate_bank_match(payload, match_context(conn, payload))
    if not result.ok or result.match is None:
        return Decision(row["id"], "pending", None, result)
    now = audit.utc_now()
    conn.execute(
        "UPDATE proposals SET status = 'approved', decided_by = ?, decided_at = ?, decision_note = ?, "
        "validation = ? WHERE id = ?",
        (reviewer, now, note, result.to_json(), row["id"]),
    )
    audit.record(conn, reviewer, "proposal.approved", f"proposal:{row['id']}", {"note": note, "kind": "bank_match"})
    match_id = _record_approved_match(conn, row["id"], result.match, reviewer, now)
    return Decision(row["id"], "approved", None, result, bank_match_id=match_id)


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
