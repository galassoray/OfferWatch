"""Shared helpers: chart lookup, conservative input cleanup, and the single submit path."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime

from private_ledger.controls import review_queue
from private_ledger.controls.period import get_period_lock
from private_ledger.controls.validation import Account, validate_journal_entry
from private_ledger.workspaces import Workspace

PROPOSER_RE = re.compile(r"^[\w .'@-]{2,60}$")


def read_chart(ws: Workspace) -> dict[str, Account]:
    """Read-only view of the client's chart of accounts."""
    conn = ws.connect()
    try:
        return {r["code"]: Account(r["code"], r["name"], r["type"], bool(r["active"]))
                for r in conn.execute("SELECT code, name, type, active FROM accounts ORDER BY code")}
    finally:
        conn.close()


def read_lock(ws: Workspace) -> str | None:
    conn = ws.connect()
    try:
        return get_period_lock(conn)
    finally:
        conn.close()


def account_choices(ws: Workspace) -> list[str]:
    return [f"{a.code} - {a.name}" for a in read_chart(ws).values() if a.active]


def clean_account(text) -> str:
    """'6100 - Bank and merchant fees' -> '6100'. Anything else is returned trimmed."""
    text = str(text or "").strip()
    return text.split(" - ", 1)[0].strip() if " - " in text else text


def clean_amount(text) -> str:
    """Trim and drop a leading '$'. Everything else is left for the validator to judge."""
    text = str(text if text is not None else "").strip()
    if text.startswith("$"):
        text = text[1:].strip()
    elif text.startswith("-$"):
        text = "-" + text[2:].strip()
    return text


def normalize_date(text) -> str:
    """Accept YYYY-MM-DD (also with a time part) or US M/D/YYYY; otherwise return as typed."""
    text = str(text or "").strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}([ T].*)?", text):
        return text[:10]
    m = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", text)
    if m:
        try:
            return datetime(int(m.group(3)), int(m.group(1)), int(m.group(2))).date().isoformat()
        except ValueError:
            return text
    return text


def check_proposer(name: str) -> str:
    name = " ".join(str(name or "").split())
    if not PROPOSER_RE.fullmatch(name):
        raise ValueError("Enter who is proposing the entry (name or initials, 2-60 characters).")
    return name


@dataclass
class SubmitResult:
    proposal_id: int | None
    errors: list[dict] = field(default_factory=list)

    @property
    def queued(self) -> bool:
        return self.proposal_id is not None


def submit_user_entry(ws: Workspace, source: str, payload: dict, rationale: str) -> SubmitResult:
    """Pre-check with the pure validator; queue only if valid. Approval re-validates regardless."""
    if not source.startswith("user:"):
        raise ValueError("user entries must have a 'user:' source")
    check = validate_journal_entry(payload, read_chart(ws), read_lock(ws))
    if not check.ok:
        return SubmitResult(None, check.errors)
    conn = ws.connect()
    try:
        pid = review_queue.enqueue(conn, source=source, kind="journal_entry", payload=payload,
                                   rationale=rationale[:1000])
    finally:
        conn.close()
    return SubmitResult(pid)


def _plain_where(where: str) -> str:
    """Reconciliation payload locations in plain words (bank_lines[0].amount -> statement line 1 amount)."""
    m = re.fullmatch(r"bank_lines\[(\d+)\](?:\.(\w+))?", where)
    if m:
        return f"statement line {int(m.group(1)) + 1}" + (f" {m.group(2).replace('_', ' ')}" if m.group(2) else "")
    m = re.fullmatch(r"journal_line_ids\[(\d+)\]", where)
    if m:
        return f"ledger line {m.group(1)}"
    m = re.fullmatch(r"bank_line(?:\.(\w+))?", where)
    if m:
        return "statement line" + (f" {m.group(1).replace('_', ' ')}" if m.group(1) else "")
    return {"journal_line_id": "ledger line", "journal_line_ids": "ledger lines", "bank_lines": "statement lines",
            "bank_match_id": "match", "group_id": "split match"}.get(where, where)


def describe_errors(errors: list[dict], line_names: dict[int, str] | None = None) -> list[str]:
    """Human-readable validator errors; 'lines[2]' is renamed via ``line_names`` (e.g. 'CSV row 7')."""
    out = []
    for e in errors:
        where = e.get("where") or ""
        m = re.match(r"lines\[(\d+)\]", where)
        if where == "lines":
            where = "entry"
        if m and line_names:
            where = line_names.get(int(m.group(1)), where)
        elif m:
            where = f"line {m.group(1)}"
        where = _plain_where(where)
        out.append(f"{where + ': ' if where else ''}{e['message']}")
    return out
