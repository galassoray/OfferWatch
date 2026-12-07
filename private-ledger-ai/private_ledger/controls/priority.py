"""Read-only views for reviewing prepared work: where each proposal came from, and a suggested order.

* ``proposal_origins`` - proposal id -> the automated run (or single agent run) that queued it, from
  the ``agent.run`` audit events (batch runs record a ``batch_id``).
* ``review_priority`` - every pending proposal in a suggested review order, with the reason. It
  only orders; it never approves, rejects or changes anything, and the reviewer may ignore it.

Order: (1) items that would fail their checks now (reject or redo them), (2) high-severity review
notes, (3) corrections (reversals, undoing a match), (4) entries that need care (moderate evidence
or a possible duplicate), (5) entries ready for a quick approval, (6) bank matches, (7) other review
notes. Oldest first within each group.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass

from private_ledger.controls.reconciliation import validate_bank_proposal
from private_ledger.controls.review_notes import note_context, validate_review_note
from private_ledger.controls.validation import validate_journal_entry

RUN_LABELS = {"document-batch": "Document batch", "statement-processor": "End-to-end statement",
              "close-pack": "Month-end pack", "hands-off": "Hands-off preparation"}
GROUPS = {1: "Fix or reject first", 2: "High-priority finding", 3: "Correction", 4: "Entry: check carefully",
          5: "Entry: quick approval", 6: "Bank match", 7: "Finding"}


def proposal_origins(conn: sqlite3.Connection) -> dict[int, dict]:
    """proposal id -> {"label", "batch_id", "agent", "ts"} (the outermost run wins)."""
    out: dict[int, dict] = {}
    for r in conn.execute("SELECT ts, target, details FROM audit_log WHERE action = 'agent.run' ORDER BY seq"):
        try:
            d = json.loads(r["details"])
        except ValueError:
            continue
        ids = d.get("proposal_ids") or ([d["proposal_id"]] if d.get("proposal_id") else [])
        agent = r["target"].partition(":")[2]
        kind = d.get("batch_kind")
        label = (f"{RUN_LABELS.get(kind, kind)} {d['batch_id']}" if d.get("batch_id") else
                 agent.replace("-", " ").capitalize())
        for pid in ids:
            if not isinstance(pid, int):
                continue
            current = out.get(pid)
            if current is None or (d.get("batch_id") and not current.get("batch_id")):
                out[pid] = {"label": label, "batch_id": d.get("batch_id"), "agent": agent, "ts": r["ts"]}
    return out


@dataclass
class PriorityItem:
    rank: int
    proposal_id: int
    group: int
    kind: str
    what: str
    reason: str
    origin: str

    @property
    def group_name(self) -> str:
        return GROUPS[self.group]


def review_priority(conn: sqlite3.Connection, chart: dict, lock: str | None) -> list[PriorityItem]:
    origins = proposal_origins(conn)
    items = []
    for r in conn.execute("SELECT id, kind, created_at, payload, citations FROM proposals WHERE status = 'pending' "
                          "ORDER BY id"):
        payload = json.loads(r["payload"])
        cites = json.loads(r["citations"] or "[]")
        evidence = next((c for c in cites if isinstance(c, dict) and c.get("type") == "evidence"), None)
        if r["kind"] == "journal_entry":
            ok = validate_journal_entry(payload, chart, lock).ok
        elif r["kind"] == "review_note":
            ok = validate_review_note(payload, note_context(conn, payload)).ok
        else:
            ok = validate_bank_proposal(conn, r["kind"], payload).ok
        is_reversal = any(isinstance(c, dict) and c.get("type") == "reversal_of" for c in cites)
        if not ok:
            group, reason = 1, "it would be blocked by its checks now (for example the period lock): reject or redo it"
        elif r["kind"] == "review_note" and payload.get("severity") == "high":
            group, reason = 2, "a high-severity finding: decide on it before approving related work"
        elif is_reversal or r["kind"] == "bank_unmatch":
            group, reason = 3, "a correction of something already in the books"
        elif r["kind"] == "journal_entry" and evidence and (
                evidence.get("strength") != "strong" or any("possible duplicate" in n for n in evidence.get("notes", []))):
            group, reason = 4, ("moderate evidence or a possible duplicate: read the evidence check before approving")
        elif r["kind"] == "journal_entry":
            group, reason = 5, ("strong citations: every amount and the date are in the document" if evidence else
                                "entered by a person: check it against your source")
        elif r["kind"] in ("bank_match", "bank_match_group"):
            group, reason = 6, "matches a statement line to posted entries; it never changes the books"
        else:
            group, reason = 7, "a finding to acknowledge or dismiss"
        if r["kind"] == "journal_entry":
            what = f"{payload.get('date', '')} {payload.get('memo', '')}".strip()
        elif r["kind"] == "review_note":
            what = f"[{payload.get('severity', '')}] {payload.get('title', '')}"
        elif r["kind"] == "bank_unmatch":
            what = f"Undo match: {payload.get('reason', '')}"
        else:
            lines = payload.get("bank_lines") or [payload.get("bank_line") or {}]
            what = " + ".join(f"{b.get('date', '')} {b.get('description', '')} {b.get('amount', '')}".strip()
                              for b in lines if isinstance(b, dict))
        items.append((group, r["created_at"], r["id"], r["kind"], what[:160], reason,
                      origins.get(r["id"], {}).get("label", "Entered by a person")))
    items.sort(key=lambda x: (x[0], x[1], x[2]))
    return [PriorityItem(n, pid, g, kind, what, reason, origin)
            for n, (g, _, pid, kind, what, reason, origin) in enumerate(items, 1)]
