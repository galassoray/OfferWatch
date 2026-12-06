"""Corrections: a reversing entry is an ordinary journal-entry proposal linked to the original.

* ``propose_reversal`` builds the exact opposite of a posted entry (every debit becomes a credit and
  vice versa) on a date the user chooses, pre-checks it with the pure validator and the period lock,
  and queues it under the proposer's name. It posts nothing.
* The link is a citation of type ``reversal_of`` (no schema change). The original entry is never
  touched; posted entries are immutable at database level.
* One reversal per entry: refused when a reversal is already pending or posted, and, independently,
  ``review_queue.approve`` refuses to post a second reversal of an entry (``reversal_conflict``).
"""

from __future__ import annotations

import json
import sqlite3

from private_ledger.controls.ledger import load_chart
from private_ledger.controls.period import get_period_lock
from private_ledger.controls.validation import validate_journal_entry

REVERSAL = "reversal_of"


class CorrectionError(ValueError):
    pass


def posted_entry(conn: sqlite3.Connection, entry_id: int) -> dict | None:
    row = conn.execute("SELECT id, entry_date, memo FROM journal_entries WHERE id = ? AND status = 'posted'",
                       (entry_id,)).fetchone()
    if row is None:
        return None
    lines = [dict(r) for r in conn.execute(
        "SELECT line_no, account_code, debit_cents, credit_cents, memo FROM journal_lines WHERE entry_id = ? "
        "ORDER BY line_no", (entry_id,))]
    return {"id": row["id"], "date": row["entry_date"], "memo": row["memo"], "lines": lines,
            "total_cents": sum(ln["debit_cents"] for ln in lines)}


def reversal_target(row) -> int | None:
    """The journal entry a proposal reverses, if it is a reversal."""
    try:
        cites = json.loads(row["citations"] or "[]")
    except (TypeError, ValueError):
        return None
    for c in cites if isinstance(cites, list) else []:
        if isinstance(c, dict) and c.get("type") == REVERSAL and isinstance(c.get("journal_entry_id"), int):
            return c["journal_entry_id"]
    return None


def reversal_links(conn: sqlite3.Connection) -> dict[int, list[dict]]:
    """original entry id -> reversal proposals (pending or approved) that cite it."""
    links: dict[int, list[dict]] = {}
    posted_by_proposal = {r["proposal_id"]: r["id"] for r in
                          conn.execute("SELECT id, proposal_id FROM journal_entries WHERE status = 'posted'")}
    for row in conn.execute("SELECT id, status, citations FROM proposals WHERE kind = 'journal_entry' "
                            "AND status IN ('pending', 'approved')"):
        target = reversal_target(row)
        if target is not None:
            links.setdefault(target, []).append({"proposal_id": row["id"], "status": row["status"],
                                                 "journal_entry_id": posted_by_proposal.get(row["id"])})
    return links


def reversal_conflict(conn: sqlite3.Connection, row) -> dict | None:
    """Validation-style error if ``row`` reverses an entry that another approved proposal already reversed."""
    target = reversal_target(row)
    if target is None:
        return None
    for link in reversal_links(conn).get(target, []):
        if link["status"] == "approved" and link["proposal_id"] != row["id"]:
            return {"code": "already_reversed", "where": "entry",
                    "message": f"journal entry #{target} was already reversed by journal entry "
                               f"#{link['journal_entry_id']}"}
    return None


def _amount(cents: int) -> str:
    return f"{cents / 100:.2f}"


def build_reversal_payload(entry: dict, reversal_date: str) -> dict:
    return {
        "date": str(reversal_date or "")[:10],
        "memo": f"Reversal of journal entry #{entry['id']}: {entry['memo']}"[:200],
        "lines": [{"account": ln["account_code"],
                   **({"debit": _amount(ln["credit_cents"])} if ln["credit_cents"] else
                      {"credit": _amount(ln["debit_cents"])}),
                   **({"memo": ln["memo"]} if ln["memo"] else {})} for ln in entry["lines"]],
    }


def propose_reversal(conn: sqlite3.Connection, entry_id: int, reversal_date: str, proposer: str,
                     reason: str) -> int:
    """Queue the reversal of a posted entry for human review. Returns the proposal id."""
    from private_ledger.controls import review_queue  # local: review_queue imports this module

    proposer = " ".join(str(proposer or "").split())
    if len(proposer) < 2:
        raise CorrectionError("Enter your name or initials as the proposer.")
    reason = " ".join(str(reason or "").split())
    if len(reason) < 5:
        raise CorrectionError("Give the reason for the reversal (it is kept with the proposal and the audit trail).")
    entry = posted_entry(conn, int(entry_id))
    if entry is None:
        raise CorrectionError(f"Journal entry #{entry_id} is not a posted entry in this workspace.")
    for link in reversal_links(conn).get(entry["id"], []):
        if link["status"] == "pending":
            raise CorrectionError(f"A reversal of journal entry #{entry['id']} is already waiting for review "
                                  f"as proposal #{link['proposal_id']}.")
        raise CorrectionError(f"Journal entry #{entry['id']} was already reversed by journal entry "
                              f"#{link['journal_entry_id']}.")
    payload = build_reversal_payload(entry, reversal_date)
    check = validate_journal_entry(payload, load_chart(conn), get_period_lock(conn))
    if not check.ok:
        raise CorrectionError("The reversal cannot be proposed: "
                              + "; ".join(e["message"] for e in check.errors))
    return review_queue.enqueue(
        conn, source=f"user:{proposer}", kind="journal_entry", payload=payload,
        rationale=f"Reverses journal entry #{entry['id']} ({entry['date']}, '{entry['memo']}'). Reason: {reason}",
        citations=[{"type": REVERSAL, "journal_entry_id": entry["id"], "entry_date": entry["date"],
                    "memo": entry["memo"], "amount": _amount(entry["total_cents"])}],
    )
