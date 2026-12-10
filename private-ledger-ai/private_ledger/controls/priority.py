"""Read-only views for reviewing prepared work: where each proposal came from, and a suggested order.

* ``proposal_origins`` - proposal id -> the automated run (or single agent run) that queued it, from
  the ``agent.run`` audit events (batch runs record a ``batch_id``).
* ``review_priority`` - every pending proposal in a suggested review order, with the reason. It
  only orders; it never approves, rejects or changes anything, and the reviewer may ignore it.

Order: (1) items that would fail their checks now (reject or redo them), (2) high-severity review
notes, (3) corrections (reversals, undoing a match), (4) entries that need care (moderate evidence
or a possible duplicate), (5) entries ready for a quick approval, (6) bank matches, (7) other review
notes. Within a group: items that hold up a bank reconciliation first (an entry that records a
statement line not yet in the books), then larger amounts, then the oldest.

**Possible duplicates**: two pending entries that record the same cash-account line (same account,
same absolute amount, dates within the matching window: ``history.pending_near_duplicates``) are each
"check carefully" (group 4) with the other's number, never high priority and never a quick approval:
approving both would count the transaction twice.

**High priority** (what the Home screen asks you to review first): groups 1-4 (except possible duplicates), anything that holds
up a reconciliation, "needs your judgment" notes (automation proposed no entry), entries of
``LARGE_AMOUNT_CENTS`` or more, and medium-severity findings waiting more than ``STALE_DAYS`` days. Every item carries its reasons in plain words.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timezone

from private_ledger.controls import history
from private_ledger.controls.reconciliation import (
    MATCH_WINDOW_DAYS,
    validate_bank_proposal,
)
from private_ledger.controls.review_notes import note_context, validate_review_note
from private_ledger.controls.validation import validate_journal_entry

RUN_LABELS = {"document-batch": "Document batch", "statement-processor": "End-to-end statement",
              "close-pack": "Month-end pack", "hands-off": "Hands-off preparation",
              "period-close": "Period close"}
LARGE_AMOUNT_CENTS = 500000          # 5,000.00
STALE_DAYS = 14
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
    amount_cents: int = 0
    age_days: int = 0
    blocks_reconciliation: bool = False
    high: bool = False
    signals: list[str] = field(default_factory=list)
    impact: str = ""                    # what approving it will do, in plain words
    date: str = ""                      # the date the item is about (entry date, statement line date)
    judged: bool = False                # a "needs your judgment" note
    severity: str = ""                  # review notes

    @property
    def group_name(self) -> str:
        return GROUPS[self.group]

    @property
    def amount(self) -> str:
        return f"{self.amount_cents / 100:,.2f}" if self.amount_cents else ""


def _cents(text) -> int:
    t = str(text or "").replace(",", "").strip().lstrip("-")
    whole, _, frac = t.partition(".")
    try:
        return int(whole or 0) * 100 + int((frac + "00")[:2])
    except ValueError:
        return 0


def _amount(kind: str, payload: dict) -> int:
    if kind == "journal_entry":
        return sum(_cents(ln.get("debit")) for ln in payload.get("lines") or [] if isinstance(ln, dict))
    if kind in ("bank_match", "bank_match_group"):
        lines = payload.get("bank_lines") or [payload.get("bank_line") or {}]
        return sum(_cents(b.get("amount")) for b in lines if isinstance(b, dict))
    return 0


CASH_WORDS = ("cash", "bank", "checking", "operating", "savings")


def impact(kind: str, payload: dict, cites: list, chart: dict) -> str:
    """What approving the proposal will do, in plain words (pure)."""
    if kind == "journal_entry":
        rev = next((c for c in cites if isinstance(c, dict) and c.get("type") == "reversal_of"), None)
        parts, cash = [], 0
        for ln in payload.get("lines") or []:
            if not isinstance(ln, dict):
                continue
            code = str(ln.get("account", ""))
            acct = chart.get(code)
            name = getattr(acct, "name", "") or ""
            debit, credit = _cents(ln.get("debit")), _cents(ln.get("credit"))
            parts.append(f"{'Dr' if debit else 'Cr'} {code} {name} {(debit or credit) / 100:,.2f}".replace("  ", " "))
            if acct is not None and getattr(acct, "type", "") == "asset" and any(w in name.lower() for w in CASH_WORDS):
                cash += debit - credit
        head = (f"Posts the reversal of journal entry #{rev.get('journal_entry_id')} (the original stays; its effect "
                f"is cancelled) dated {payload.get('date', '')}: " if rev else
                f"Posts an entry dated {payload.get('date', '')} to the ledger: ")
        tail = (f"; cash goes {'up' if cash > 0 else 'down'} by {abs(cash) / 100:,.2f}" if cash else
                "; no cash account changes")
        return head + ", ".join(parts) + tail + ". It cannot be edited afterwards, only reversed."
    if kind in ("bank_match", "bank_match_group"):
        n = len(payload.get("bank_lines") or [1])
        return (f"Records that {'this statement line is' if n == 1 else f'these {n} statement lines are'} matched to "
                "posted entries: they stop showing as open in the reconciliation. Nothing in the ledger changes.")
    if kind == "bank_unmatch":
        return ("Marks the recorded match as undone: its statement lines become open again. The match stays in the "
                "history; nothing in the ledger changes.")
    if kind == "review_note":
        return ("Acknowledges the finding (records that you reviewed it, with your name). Nothing in the books "
                "changes; any correction is a separate proposal. Rejecting dismisses it.")
    return ""


def _item_date(kind: str, payload: dict) -> str:
    if kind == "journal_entry":
        return str(payload.get("date", ""))
    if kind in ("bank_match", "bank_match_group"):
        lines = payload.get("bank_lines") or [payload.get("bank_line") or {}]
        return str((lines[0] if lines and isinstance(lines[0], dict) else {}).get("date", ""))
    if kind == "review_note":
        return str(payload.get("period", ""))[:10]
    return ""


def _age_days(created_at: str, today: date) -> int:
    try:
        made = datetime.fromisoformat(str(created_at).replace("Z", "+00:00")).date()
    except ValueError:
        return 0
    return max((today - made).days, 0)


def review_priority(conn: sqlite3.Connection, chart: dict, lock: str | None,
                    today: str | None = None) -> list[PriorityItem]:
    origins = proposal_origins(conn)
    near = history.pending_near_duplicates(conn)
    day = date.fromisoformat(today) if today else datetime.now(timezone.utc).date()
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
        elif r["kind"] == "journal_entry" and any(isinstance(c, dict) and c.get("type") == "alternative"
                                                  for c in cites):
            group, reason = 4, ("an alternative drafted from the client's history beside a 'needs your judgment' "
                                "note, not a confident draft: approve at most one alternative, or none")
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
        twin = near.get(r["id"]) if r["kind"] == "journal_entry" and group in (4, 5) else None
        if twin:
            group, reason = 4, ("a possible duplicate of " + ", ".join(f"#{t}" for t in twin) + " (the same cash "
                                f"account and amount, dated within {MATCH_WINDOW_DAYS} days): approve at most one, "
                                "or both would count the transaction twice")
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
        amount = _amount(r["kind"], payload)
        age = _age_days(r["created_at"], day)
        rule = str(payload.get("rule", "")) if r["kind"] == "review_note" else ""
        judged = rule.endswith(":needs_judgment") or rule == "reconciliation:not_drafted_incomplete"
        blocks = (r["kind"] == "journal_entry" and bool(evidence) and not twin and any(
            str(n).startswith("records statement line") for n in evidence.get("notes", []))) or \
            rule.startswith("reconciliation:") and judged
        signals = []
        if judged:
            signals.append("needs your judgment: automation proposed no entry for it")
        if blocks and r["kind"] == "journal_entry":
            signals.append("records a bank-statement line not yet in the books: approving it lets the "
                           "reconciliation complete")
        elif blocks:
            signals.append("a statement line is not in the books until someone records it")
        if r["kind"] == "journal_entry" and amount >= LARGE_AMOUNT_CENTS:
            signals.append(f"a large amount ({amount / 100:,.2f})")
        stale_note = r["kind"] == "review_note" and payload.get("severity") == "medium" and age > STALE_DAYS
        if age > STALE_DAYS:
            signals.append(f"waiting {age} days")
        high = group <= 4 or blocks or judged or bool(r["kind"] == "journal_entry" and amount >= LARGE_AMOUNT_CENTS) or stale_note
        if twin:
            high = False                  # a possible duplicate is never "review first" nor a quick approval
            signals.insert(0, "possible duplicate of " + ", ".join(f"#{t}" for t in twin))
        full = reason + ("; " + "; ".join(signals) if signals else "")
        items.append(((group, not blocks, -amount, r["created_at"], r["id"]),
                      dict(proposal_id=r["id"], group=group, kind=r["kind"], what=what[:160], reason=full,
                           origin=origins.get(r["id"], {}).get("label", "Entered by a person"), amount_cents=amount,
                           age_days=age, blocks_reconciliation=blocks, high=high, signals=signals,
                           impact=impact(r["kind"], payload, cites, chart), date=_item_date(r["kind"], payload),
                           judged=judged, severity=str(payload.get("severity", "")) if r["kind"] == "review_note"
                           else "")))
    items.sort(key=lambda x: x[0])
    return [PriorityItem(rank=n, **fields) for n, (_, fields) in enumerate(items, 1)]


def high_priority(items: list[PriorityItem]) -> list[PriorityItem]:
    return [p for p in items if p.high]
