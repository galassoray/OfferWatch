"""Month-end checklist export (CSV), audited like every export (see reports/exports.py)."""

from __future__ import annotations

from pathlib import Path

from private_ledger.agents.month_end import Checklist
from private_ledger.reports.exports import SavedExport, csv_text, current_checkpoint, safe_cell, save_audited, stamp
from private_ledger.workspaces import Workspace

STATUS_TEXT = {"done": "Done", "open": "Open", "attention": "Needs attention"}


def render_csv(cl: Checklist, client_name: str, prepared_by: str, generated_at: str, checkpoint: str = "") -> str:
    rows = [["Month-end checklist", safe_cell(client_name)], ["Month", cl.month], ["Month end", cl.month_end],
            ["Prepared by", safe_cell(prepared_by)], ["Generated at (UTC)", generated_at[:19].replace("T", " ")],
            ["Audit checkpoint", safe_cell(checkpoint)], [], ["Item", "Status", "Detail", "Where to fix it"]]
    for i in cl.items:
        rows.append([safe_cell(i.title), STATUS_TEXT.get(i.status, i.status), safe_cell(i.detail), i.where])
    return csv_text(rows)


def export_csv(ws: Workspace, cl: Checklist, actor: str, download_dir: Path, generated_at: str) -> SavedExport:
    return save_audited(ws, f"month_end_{cl.month}_{stamp(generated_at)}.csv",
                        render_csv(cl, ws.name, actor, generated_at, current_checkpoint(ws)), actor=actor,
                        action="month_end.exported", download_dir=download_dir,
                        details={"month": cl.month, "done": len(cl.by_status("done")), "open": len(cl.by_status("open")),
                                 "attention": len(cl.by_status("attention"))})
