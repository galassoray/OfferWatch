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
from pathlib import Path

from private_ledger.agents.reconciliation_matcher import ReconResult
from private_ledger.controls import audit
from private_ledger.controls.reconciliation import proposal_statuses
from private_ledger.db import transaction
from private_ledger.workspaces import Workspace

COLUMNS = ["section", "date", "description", "amount", "status_or_reason", "reference"]


def _safe(text: str) -> str:
    """Neutralise spreadsheet formulas in exported text (CSV injection)."""
    text = "" if text is None else str(text)
    return "'" + text if text[:1] in ("=", "+", "-", "@") and not re.fullmatch(r"-?[\d,]+(\.\d+)?", text) else text


def render_csv(result: ReconResult, client_name: str, statuses: dict[int, str]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(COLUMNS)
    book = "" if result.book_balance_cents is None else f"{result.book_balance_cents / 100:.2f}"
    for key, value in (("Client", client_name), ("Run at (UTC)", result.run_at[:19].replace("T", " ")),
                       ("Statement", result.document_name), ("Cash account", result.account),
                       ("Outcome", result.message), ("Completeness", result.completeness),
                       ("Book balance at last statement date", book)):
        w.writerow(["report", "", key, "", _safe(value), ""])
    for p in result.proposals:
        status = statuses.get(p["proposal_id"], "pending")
        w.writerow(["matched", p["date"], _safe(p["description"]), p["amount"],
                    f"match proposal {status}", f"proposal {p['proposal_id']}; journal entry {p['journal_entry_id']}"])
    for e in result.exceptions:
        w.writerow(["statement exception", e.get("date", ""), _safe(e.get("description", "")), e.get("amount", ""),
                    _safe(e.get("reason", "")), _safe(f"{e.get('document', '')} {e.get('locator', '')}".strip())])
    for o in result.outstanding:
        w.writerow(["outstanding ledger item", o["date"], _safe(o["memo"]), o["amount"],
                    "in the ledger, not on this statement", f"journal entry {o['journal_entry_id']}"])
    for a in result.already:
        w.writerow(["previously matched / pending", a.get("date", ""), _safe(a.get("description", "")),
                    a.get("amount", ""), a.get("status", ""),
                    f"proposal {a['proposal_id']}" if a.get("proposal_id") else ""])
    return buf.getvalue()


def export_report(ws: Workspace, result: ReconResult, actor: str, download_dir: Path) -> Path:
    """Save the report in the client's folder (evidence copy, audited) and return a copy for download."""
    conn = ws.connect()
    try:
        statuses = proposal_statuses(conn, [p["proposal_id"] for p in result.proposals])
    finally:
        conn.close()
    text = render_csv(result, ws.name, statuses)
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
