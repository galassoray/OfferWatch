"""Review notes: findings for a human reviewer (kind ``review_note``, schema v6).

An agent (or a person) raises a note such as "entries #4 and #9 look like duplicates" or "cash is
negative at month end". It waits in the Review Queue. The reviewer **acknowledges** it (approve:
"I reviewed this") or **dismisses** it (reject: "not an issue"), by name, with an optional note.

A review note never changes the books: approving one writes no ledger, match or account row (the
posting and matching triggers require their own proposal kinds). Any correction is a separate
proposal (e.g. a reversal) with its own approval.

Payload::

    {"title": "...", "severity": "high" | "medium" | "low", "finding": "...", "rule": "duplicate_entries",
     "entry_ids": [4, 9], "document_ids": [], "suggested_action": "...", "period": "2026-03"}
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, dataclass, field

NOTE_KEYS = {"title", "severity", "finding", "rule", "entry_ids", "document_ids", "suggested_action", "period"}
SEVERITIES = ("high", "medium", "low")
MAX_IDS = 50


@dataclass
class NoteValidation:
    ok: bool
    errors: list[dict] = field(default_factory=list)
    note: dict | None = None
    entry = None                      # duck-type compatibility with ValidationResult

    def to_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True)


@dataclass(frozen=True)
class NoteContext:
    posted_entries: frozenset
    documents: frozenset


def _err(code: str, where: str, message: str) -> dict:
    return {"code": code, "where": where, "message": message}


def _ids(value) -> list | None:
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > MAX_IDS or not all(
            isinstance(v, int) and not isinstance(v, bool) for v in value):
        return None
    return value


def validate_review_note(payload, ctx: NoteContext) -> NoteValidation:
    """Pure. A note must say what was found, how serious it is, and point only at real records."""
    if not isinstance(payload, dict):
        return NoteValidation(False, [_err("payload_type", "", "payload must be an object")])
    errors = [_err("unknown_field", k, f"unexpected field {k!r}") for k in payload if k not in NOTE_KEYS]
    title, finding = payload.get("title"), payload.get("finding")
    if not isinstance(title, str) or not 3 <= len(title.strip()) <= 160:
        errors.append(_err("title", "title", "a title of 3-160 characters is required"))
    if not isinstance(finding, str) or not 10 <= len(finding.strip()) <= 2000:
        errors.append(_err("finding", "finding", "describe the finding (10-2000 characters)"))
    if payload.get("severity") not in SEVERITIES:
        errors.append(_err("severity", "severity", "severity must be high, medium or low"))
    for key in ("rule", "suggested_action", "period"):
        if key in payload and not isinstance(payload[key], str):
            errors.append(_err("field_type", key, f"{key} must be text"))
    entries, docs = _ids(payload.get("entry_ids")), _ids(payload.get("document_ids"))
    if entries is None:
        errors.append(_err("entry_ids", "entry_ids", f"entry_ids must be a list of up to {MAX_IDS} entry numbers"))
    elif any(e not in ctx.posted_entries for e in entries):
        errors.append(_err("entry_unknown", "entry_ids", "a cited journal entry is not a posted entry here"))
    if docs is None:
        errors.append(_err("document_ids", "document_ids", "document_ids must be a list of document numbers"))
    elif any(d not in ctx.documents for d in docs):
        errors.append(_err("document_unknown", "document_ids", "a cited document is not in this workspace"))
    if errors:
        return NoteValidation(False, errors)
    return NoteValidation(True, [], {k: payload[k] for k in NOTE_KEYS if k in payload})


def note_context(conn: sqlite3.Connection, payload) -> NoteContext:
    return NoteContext(
        frozenset(r[0] for r in conn.execute("SELECT id FROM journal_entries WHERE status = 'posted'")),
        frozenset(r[0] for r in conn.execute("SELECT id FROM documents")))


def fingerprint(payload: dict) -> str:
    """Same rule on the same records (and period) = same finding; used to avoid raising it twice."""
    return json.dumps([payload.get("rule", ""), sorted(payload.get("entry_ids") or []),
                       sorted(payload.get("document_ids") or []), payload.get("period", "")])


def raised_findings(conn: sqlite3.Connection) -> dict[str, tuple[int, str]]:
    """fingerprint -> (proposal id, status) for notes that are pending or were acknowledged.
    Dismissed notes are not listed, so a finding can be raised again after new activity."""
    out = {}
    for r in conn.execute("SELECT id, status, payload FROM proposals WHERE kind = 'review_note' "
                          "AND status IN ('pending', 'approved') ORDER BY id"):
        try:
            out.setdefault(fingerprint(json.loads(r["payload"])), (r["id"], r["status"]))
        except (ValueError, AttributeError):
            continue
    return out
