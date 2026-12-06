"""The ONLY way an agent can affect the ledger: submit a proposal to the review queue.

Agents (LLM-driven or rule-based) get this function and nothing else from the
control layer. They cannot approve, cannot post, and cannot change a proposal
once it is queued (SQLite triggers). A human approves in the Review tab; the
deterministic validator runs again at that moment.

Agents may queue journal entries and bank matches (one-to-one or split). Undoing a match is a
human request only (controls.reconciliation.propose_unmatch); no agent can ask for it.
"""

from __future__ import annotations

import re

from private_ledger.controls import review_queue
from private_ledger.workspaces import Workspace

AGENT_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{1,40}$")


def submit_journal_entry_proposal(
    ws: Workspace,
    agent_name: str,
    payload: dict,
    rationale: str,
    citations: list[dict] | None = None,
) -> int:
    """Queue a proposed journal entry. Returns the proposal id. Never writes the ledger."""
    if not AGENT_NAME_RE.fullmatch(agent_name):
        raise ValueError("agent_name must be lowercase letters, digits, '-' or '_'")
    conn = ws.connect()
    try:
        return review_queue.enqueue(
            conn,
            source=f"agent:{agent_name}",
            kind="journal_entry",
            payload=payload,
            rationale=rationale,
            citations=citations or [],
        )
    finally:
        conn.close()


def submit_bank_match_proposal(
    ws: Workspace,
    agent_name: str,
    payload: dict,
    rationale: str,
    citations: list[dict] | None = None,
    *,
    split: bool = False,
) -> int:
    """Queue a proposed bank-statement-to-ledger match (``split=True``: a split match, kind
    ``bank_match_group``). Never records the match itself."""
    if not AGENT_NAME_RE.fullmatch(agent_name):
        raise ValueError("agent_name must be lowercase letters, digits, '-' or '_'")
    conn = ws.connect()
    try:
        return review_queue.enqueue(
            conn,
            source=f"agent:{agent_name}",
            kind="bank_match_group" if split else "bank_match",
            payload=payload,
            rationale=rationale,
            citations=citations or [],
        )
    finally:
        conn.close()


def submit_review_note(
    ws: Workspace,
    agent_name: str,
    payload: dict,
    rationale: str,
    citations: list[dict] | None = None,
) -> int:
    """Queue a finding for a reviewer to acknowledge or dismiss. It never changes the books."""
    if not AGENT_NAME_RE.fullmatch(agent_name):
        raise ValueError("agent_name must be lowercase letters, digits, '-' or '_'")
    conn = ws.connect()
    try:
        return review_queue.enqueue(conn, source=f"agent:{agent_name}", kind="review_note", payload=payload,
                                    rationale=rationale, citations=citations or [])
    finally:
        conn.close()
