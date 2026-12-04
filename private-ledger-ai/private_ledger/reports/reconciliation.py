"""Reconciliation report export (CSV). Read-only: it formats a finished run.

One table that opens cleanly in Excel. The ``section`` column says what each
row is: report details, a match, a statement exception, an outstanding
ledger item, or a statement line matched earlier / awaiting review.
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
import shutil
import uuid
from decimal import Decimal, InvalidOperation
from pathlib import Path

from private_ledger.agents.reconciliation_matcher import ReconResult
from private_ledger.controls import audit
from private_ledger.controls.reconciliation import proposal_statuses
from private_ledger.db import transaction
from private_ledger.workspaces import Workspace

COLUMNS = ["Section", "Date", "Description", "Amount", "Status / reason", "Reference"]
SECTIONS = {
    "details": "Report details",
    "match": "Proposed match",
    "exception": "Statement exception",
    "outstanding": "Outstanding ledger item",
    "earlier": "Matched earlier / awaiting review",
}


def _safe(text: str) -> str:
    """Neutralise spreadsheet formulas in exported text (CSV injection)."""
    text = "" if text is None else str(text)
    return "'" + text if text[:1] in ("=", "+", "-", "@") and not re.fullmatch(r"-?[\d,]+(\.\d+)?", text) else text


def _total(amounts) -> str:
    total = Decimal(0)
    for a in amounts:
        try:
            total += Decimal(str(a).replace(",", ""))
        except InvalidOperation:
            continue
    return f"{total:,.2f}"


def render_csv(result: ReconResult, client_name: str, statuses: dict[int, str], prepared_by: str = "",
               account_name: str = "") -> str:
    """A workpaper-ready table: a details block, one section per result type, and a total row per section."""
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(COLUMNS)
    dates = sorted({x.get("date") for x in [*result.proposals, *result.exceptions, *result.already] if x.get("date")})
    book = "" if result.book_balance_cents is None else f"{result.book_balance_cents / 100:,.2f}"
    details = [
        ("Report", "Bank reconciliation (prepared by Private Ledger AI; matches are proposals until approved)"),
        ("Client", client_name),
        ("Statement", result.document_name),
        ("Statement period", f"{dates[0]} to {dates[-1]}" if dates else ""),
        ("Cash account", f"{result.account} {account_name}".strip()),
        ("Run at (UTC)", result.run_at[:19].replace("T", " ")),
        ("Prepared by", prepared_by),
        ("Summary", f"{len(result.proposals)} proposed matches; {len(result.exceptions)} statement exceptions; "
                    f"{len(result.outstanding)} outstanding ledger items; {len(result.already)} matched earlier"),
        ("Completeness", result.completeness),
        ("Book balance at last statement date", book),
    ]
    for key, value in details:
        w.writerow([SECTIONS["details"], "", key, "", _safe(value), ""])

    def block(name, rows, amounts):
        for r in rows:
            w.writerow(r)
        if rows:
            w.writerow([name, "", f"Total ({len(rows)})", _total(amounts), "", ""])

    block(SECTIONS["match"], [
        [SECTIONS["match"], p["date"], _safe(p["description"]), p["amount"],
         f"match proposal {statuses.get(p['proposal_id'], 'pending')}",
         f"proposal #{p['proposal_id']}; journal entry #{p['journal_entry_id']}"] for p in result.proposals],
        [p["amount"] for p in result.proposals])
    block(SECTIONS["exception"], [
        [SECTIONS["exception"], e.get("date", ""), _safe(e.get("description", "")), e.get("amount", ""),
         _safe(e.get("reason", "")), _safe(f"{e.get('document', '')} {e.get('locator', '')}".strip())]
        for e in result.exceptions], [e.get("amount", "") for e in result.exceptions])
    block(SECTIONS["outstanding"], [
        [SECTIONS["outstanding"], o["date"], _safe(o["memo"]), o["amount"], "in the ledger, not on this statement",
         f"journal entry #{o['journal_entry_id']}"] for o in result.outstanding],
        [o["amount"] for o in result.outstanding])
    block(SECTIONS["earlier"], [
        [SECTIONS["earlier"], a.get("date", ""), _safe(a.get("description", "")), a.get("amount", ""),
         a.get("status", ""), f"proposal #{a['proposal_id']}" if a.get("proposal_id") else ""]
        for a in result.already], [a.get("amount", "") for a in result.already])
    return buf.getvalue()


def _accounts(ws: Workspace):
    conn = ws.connect()
    try:
        return conn.execute("SELECT code, name FROM accounts").fetchall()
    finally:
        conn.close()


def export_report(ws: Workspace, result: ReconResult, actor: str, download_dir: Path) -> Path:
    """Save the report in the client's folder (evidence copy, audited) and return a copy for download."""
    conn = ws.connect()
    try:
        statuses = proposal_statuses(conn, [p["proposal_id"] for p in result.proposals])
    finally:
        conn.close()
    chart = {r["code"]: r["name"] for r in _accounts(ws)}
    text = render_csv(result, ws.name, statuses, actor, chart.get(result.account, ""))
    stamp = (result.run_at or audit.utc_now())[:19].replace(":", "").replace("-", "").replace("T", "-")
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(result.document_name or "statement").stem)[:40]
    name = f"reconciliation_{stem}_{stamp}.csv"
    reports = ws.root / "reports"
    reports.mkdir(exist_ok=True)
    saved = reports / name
    saved.write_text(text, encoding="utf-8-sig", newline="")   # BOM: Excel opens it as UTF-8
    digest = hashlib.sha256(saved.read_bytes()).hexdigest()
    conn = ws.connect()
    try:
        with transaction(conn):
            audit.record(conn, actor, "reconciliation.report_saved", f"report:{name}",
                         {"sha256": digest, "matches": len(result.proposals), "exceptions": len(result.exceptions),
                          "outstanding": len(result.outstanding), "run_at": result.run_at})
    finally:
        conn.close()
    target = download_dir / uuid.uuid4().hex
    target.mkdir(parents=True, exist_ok=True)
    return Path(shutil.copy2(saved, target / name))
