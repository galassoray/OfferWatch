"""Read-only views of a client's books for agents: past entries, pending drafts, duplicates.

Agents may not touch ledger tables (tests/test_architecture.py), so everything an agent needs
to know about the books comes through these SELECT-only functions. Nothing here writes.
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date

from private_ledger.controls.reconciliation import amount_appears_in, parse_signed_cents
from private_ledger.controls.validation import ValidatedEntry

STOPWORDS = {"the", "and", "for", "from", "with", "this", "that", "record", "entry", "journal", "payment", "paid",
             "bank", "statement", "draft", "into", "month", "line", "dated"}


@dataclass
class PastEntry:
    kind: str                          # posted | pending
    ref: int                           # journal entry id (posted) or proposal id (pending)
    date: str
    memo: str
    lines: list[tuple[str, int, int]] = field(default_factory=list)   # (account, debit_cents, credit_cents)

    @property
    def total_cents(self) -> int:
        return sum(d for _, d, _ in self.lines)

    @property
    def accounts(self) -> frozenset[str]:
        return frozenset(a for a, _, _ in self.lines)

    def describe(self) -> str:
        who = f"journal entry #{self.ref}" if self.kind == "posted" else f"pending proposal #{self.ref}"
        parts = " / ".join(f"{'Dr' if d else 'Cr'} {a} {(d or c) / 100:.2f}" for a, d, c in self.lines)
        return f"{who}, {self.date}, '{self.memo}': {parts}"


def words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z]{4,}", (text or "").lower()) if w not in STOPWORDS}


def posted_entries(conn: sqlite3.Connection, date_from: str | None = None, date_to: str | None = None) -> list[PastEntry]:
    out: dict[int, PastEntry] = {}
    for r in conn.execute(
            "SELECT e.id, e.entry_date, e.memo, l.account_code, l.debit_cents, l.credit_cents "
            "FROM journal_entries e JOIN journal_lines l ON l.entry_id = e.id WHERE e.status = 'posted' "
            "AND (:f IS NULL OR e.entry_date >= :f) AND (:t IS NULL OR e.entry_date <= :t) "
            "ORDER BY e.entry_date, e.id, l.line_no", {"f": date_from, "t": date_to}):
        pe = out.setdefault(r["id"], PastEntry("posted", r["id"], r["entry_date"], r["memo"]))
        pe.lines.append((r["account_code"], r["debit_cents"], r["credit_cents"]))
    return list(out.values())


def pending_journal_proposals(conn: sqlite3.Connection) -> list[PastEntry]:
    out = []
    for r in conn.execute("SELECT id, payload FROM proposals WHERE kind = 'journal_entry' AND status = 'pending'"):
        try:
            p = json.loads(r["payload"])
        except ValueError:
            continue
        if not isinstance(p, dict):
            continue
        lines = []
        for ln in p.get("lines") or []:
            if not isinstance(ln, dict):
                continue
            d = parse_signed_cents(ln.get("debit")) if ln.get("debit") else 0
            c = parse_signed_cents(ln.get("credit")) if ln.get("credit") else 0
            lines.append((str(ln.get("account", "")), d or 0, c or 0))
        out.append(PastEntry("pending", r["id"], str(p.get("date", "")), str(p.get("memo", "")), lines))
    return out


def similar_entries(conn: sqlite3.Connection, text: str, limit: int = 6) -> list[PastEntry]:
    """Posted entries whose memo shares words with ``text`` (most overlap, then most recent)."""
    want = words(text)
    if not want:
        return []
    scored = [(len(want & words(e.memo)), e) for e in posted_entries(conn)]
    scored = [s for s in scored if s[0] > 0]
    scored.sort(key=lambda s: (-s[0], -_ordinal(s[1].date)))
    return [e for _, e in scored[:limit]]


def entries_with_amounts_in(conn: sqlite3.Connection, texts: list[str], limit: int = 10) -> list[PastEntry]:
    """Posted entries and pending drafts whose total is written in any of ``texts``: what the books
    already hold for the figures in front of the agent."""
    blob = "\n".join(texts)
    found = [e for e in posted_entries(conn) + pending_journal_proposals(conn)
             if e.total_cents and amount_appears_in(blob, e.total_cents)]
    found.sort(key=lambda e: -_ordinal(e.date))
    return found[:limit]


def _ordinal(iso: str) -> int:
    try:
        return date.fromisoformat(iso).toordinal()
    except (TypeError, ValueError):
        return 0


DUPLICATE, LIKELY, POSSIBLE = "exact", "likely", "possible"


def find_duplicates(conn: sqlite3.Connection, entry: ValidatedEntry, window_days: int = 7) -> list[dict]:
    """Posted entries and pending drafts that look like ``entry``.

    * exact    - same date and the same lines;
    * likely   - same total, same accounts, dates at most 3 days apart;
    * possible - same total, dates at most ``window_days`` apart.
    """
    mine = sorted((ln.account, ln.debit_cents, ln.credit_cents) for ln in entry.lines)
    accounts = frozenset(ln.account for ln in entry.lines)
    day = _ordinal(entry.entry_date)
    out = []
    for e in posted_entries(conn) + pending_journal_proposals(conn):
        if e.total_cents != entry.total_cents:
            continue
        gap = abs(_ordinal(e.date) - day)
        if gap > window_days:
            continue
        if gap == 0 and sorted(e.lines) == mine:
            level = DUPLICATE
        elif gap <= 3 and e.accounts == accounts:
            level = LIKELY
        else:
            level = POSSIBLE
        out.append({"level": level, "kind": e.kind, "ref": e.ref, "date": e.date, "memo": e.memo,
                    "description": e.describe()})
    order = {DUPLICATE: 0, LIKELY: 1, POSSIBLE: 2}
    return sorted(out, key=lambda d: (order[d["level"]], d["ref"]))


# ----------------------------------------------------------------- for the anomaly scan
def posted_entry_details(conn: sqlite3.Connection, date_from: str | None = None,
                         date_to: str | None = None) -> list[dict]:
    """Posted entries with their lines (account name and type), approval and source proposal."""
    accounts = {r["code"]: (r["name"], r["type"]) for r in conn.execute("SELECT code, name, type FROM accounts")}
    out: dict[int, dict] = {}
    for r in conn.execute(
            "SELECT e.id, e.entry_date, e.memo, e.posted_by, e.posted_at, e.proposal_id, p.source, p.citations, "
            "l.account_code, l.debit_cents, l.credit_cents FROM journal_entries e "
            "JOIN proposals p ON p.id = e.proposal_id JOIN journal_lines l ON l.entry_id = e.id "
            "WHERE e.status = 'posted' AND (:f IS NULL OR e.entry_date >= :f) AND (:t IS NULL OR e.entry_date <= :t) "
            "ORDER BY e.entry_date, e.id, l.line_no", {"f": date_from, "t": date_to}):
        e = out.get(r["id"])
        if e is None:
            try:
                cites = json.loads(r["citations"] or "[]")
            except ValueError:
                cites = []
            e = out[r["id"]] = {"id": r["id"], "date": r["entry_date"], "memo": r["memo"], "posted_by": r["posted_by"],
                                "posted_at": r["posted_at"], "proposal_id": r["proposal_id"], "source": r["source"],
                                "citations": cites if isinstance(cites, list) else [], "lines": []}
        name, typ = accounts.get(r["account_code"], ("", ""))
        e["lines"].append({"account": r["account_code"], "name": name, "type": typ,
                           "debit_cents": r["debit_cents"], "credit_cents": r["credit_cents"]})
    for e in out.values():
        e["total_cents"] = sum(ln["debit_cents"] for ln in e["lines"])
    return list(out.values())


def lock_history(conn: sqlite3.Connection) -> list[tuple[str, str | None]]:
    """(time, lock date or None when cleared) for every period-lock change, oldest first."""
    out = []
    for r in conn.execute("SELECT ts, details FROM audit_log WHERE action = 'period_lock.changed' ORDER BY seq"):
        try:
            out.append((r["ts"], json.loads(r["details"]).get("to")))
        except ValueError:
            continue
    return out


def document_usage(conn: sqlite3.Connection) -> list[dict]:
    """Every document with its status and how many proposals cite one of its sections."""
    chunk_doc = {r["id"]: r["document_id"] for r in conn.execute("SELECT id, document_id FROM chunks")}
    cited: dict[int, int] = {}
    for r in conn.execute("SELECT citations FROM proposals"):
        try:
            cites = json.loads(r["citations"] or "[]")
        except ValueError:
            continue
        docs = {chunk_doc.get(c.get("chunk_id")) for c in cites if isinstance(c, dict)}
        for d in docs - {None}:
            cited[d] = cited.get(d, 0) + 1
    return [{"id": r["id"], "name": r["original_name"], "status": r["status"], "uploaded_at": r["uploaded_at"],
             "cited_by": cited.get(r["id"], 0)}
            for r in conn.execute("SELECT id, original_name, status, uploaded_at FROM documents ORDER BY id")]


def reversal_pairs(conn: sqlite3.Connection) -> set[frozenset]:
    """{original, reversal} entry pairs (so a reversal is never flagged as a duplicate or oddity)."""
    by_proposal = {r["proposal_id"]: r["id"] for r in
                   conn.execute("SELECT id, proposal_id FROM journal_entries WHERE status = 'posted'")}
    pairs = set()
    for r in conn.execute("SELECT id, citations FROM proposals WHERE kind = 'journal_entry' AND status = 'approved'"):
        try:
            cites = json.loads(r["citations"] or "[]")
        except ValueError:
            continue
        for c in cites if isinstance(cites, list) else []:
            if isinstance(c, dict) and c.get("type") == "reversal_of" and by_proposal.get(r["id"]):
                pairs.add(frozenset({c.get("journal_entry_id"), by_proposal[r["id"]]}))
    return pairs


def account_activity(conn: sqlite3.Connection, account: str, start: str, end: str) -> dict:
    """Posted activity of one account (read-only): balance before ``start`` (debit positive), and
    the debits and credits dated ``start``..``end``."""
    row = conn.execute(
        "SELECT COALESCE(SUM(CASE WHEN e.entry_date < ? THEN l.debit_cents - l.credit_cents END), 0) AS opening, "
        "COALESCE(SUM(CASE WHEN e.entry_date BETWEEN ? AND ? THEN l.debit_cents END), 0) AS debits, "
        "COALESCE(SUM(CASE WHEN e.entry_date BETWEEN ? AND ? THEN l.credit_cents END), 0) AS credits, "
        "COALESCE(SUM(CASE WHEN e.entry_date BETWEEN ? AND ? THEN 1 END), 0) AS lines "
        "FROM journal_lines l JOIN journal_entries e ON e.id = l.entry_id "
        "WHERE e.status = 'posted' AND l.account_code = ?", (start, start, end, start, end, start, end, account)).fetchone()
    return {"opening": row["opening"], "debits": row["debits"], "credits": row["credits"], "lines": row["lines"]}


def latest_posted_date(conn: sqlite3.Connection) -> str | None:
    return conn.execute("SELECT MAX(entry_date) FROM journal_entries WHERE status = 'posted'").fetchone()[0]


def last_posted_at(conn: sqlite3.Connection, account: str) -> str | None:
    """When the latest entry touching ``account`` was posted (read-only)."""
    return conn.execute("SELECT MAX(e.posted_at) FROM journal_entries e JOIN journal_lines l ON l.entry_id = e.id "
                        "WHERE e.status = 'posted' AND l.account_code = ?", (account,)).fetchone()[0]
