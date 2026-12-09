"""Month-end preparation pack: everything a reviewer needs to close a month, in one run.

Composes existing propose-only pieces, in this order:

1. the **anomaly review** for the month's dates -> review notes (findings not raised twice);
2. the **month-end checklist** (read-only);
3. optionally, a **review note for each checklist item that needs attention**;
4. the **statement lines still unmatched** for the month (from the latest reconciliations);
5. a **suggested review order** for everything waiting in the Review Queue (read-only; it orders,
   it never approves);
6. the **close package** (``reports.close_package``): open items, the cash position from posted
   entries, and suggested next actions;
7. one **Excel workbook** and one **PDF** with all of the above, saved and audited like every export.

It cannot approve, post, match, lock the period or change anything: it receives the anomaly
review, the note raiser and the exporter as functions, which only enqueue or save a report.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from private_ledger.agents import month_end, runctx
from private_ledger.agents.journal_drafter import read_chart
from private_ledger.controls import audit
from private_ledger.controls.period import get_period_lock
from private_ledger.controls.priority import PriorityItem, review_priority
from private_ledger.db import transaction
from private_ledger.workspaces import Workspace

AGENT_NAME = "close-pack"


@dataclass
class PackResult:
    month: str
    batch_id: str = ""
    checklist: month_end.Checklist | None = None
    findings: list = field(default_factory=list)          # anomaly findings
    finding_ids: list[int] = field(default_factory=list)  # review notes queued by the anomaly review
    checklist_note_ids: list[int] = field(default_factory=list)
    unmatched: list[dict] = field(default_factory=list)
    priority: list[PriorityItem] = field(default_factory=list)
    export: object = None                                 # reports.exports.SavedExport (Excel workbook)
    export_pdf: object = None                             # the same pack as a PDF
    package: object = None                                # reports.close_package.ClosePackage
    message: str = ""

    @property
    def proposal_ids(self) -> list[int]:
        return self.finding_ids + self.checklist_note_ids


def review_order(ws: Workspace) -> list[PriorityItem]:
    conn = ws.connect()
    try:
        return review_priority(conn, read_chart(ws), get_period_lock(conn))
    finally:
        conn.close()


def prepare_pack(ws: Workspace, month: str, *, review_anomalies: Callable, checklist_notes: Callable | None,
                 export: Callable | None, actor: str, progress: Callable[[float, str], None] | None = None,
                 export_pdf: Callable | None = None) -> PackResult:
    """``review_anomalies(date_from, date_to) -> AnomalyResult``; ``checklist_notes(checklist) -> ids``;
    ``export(pack) -> SavedExport`` (Excel); ``export_pdf(pack) -> SavedExport``."""
    from private_ledger.reports import close_package

    progress = progress or (lambda f, d: None)
    start, end = month_end.month_bounds(month)
    pack = PackResult(month)
    with runctx.batch(AGENT_NAME) as run:
        pack.batch_id = run["batch_id"]
        progress(0.1, "Step 1 of 5: reviewing the month's postings and documents for anomalies")
        anomalies = review_anomalies(start, end)
        pack.findings = list(anomalies.findings)
        pack.finding_ids = [i for i in anomalies.proposal_ids]
        progress(0.35, "Step 2 of 5: building the month-end checklist")
        pack.checklist = month_end.run_month_end(ws, month, actor=actor)
        if checklist_notes is not None:
            progress(0.5, "Step 3 of 5: raising review notes for checklist items that need attention")
            pack.checklist_note_ids = list(checklist_notes(pack.checklist))
        progress(0.65, "Step 4 of 5: listing statement lines still unmatched")
        pack.unmatched = month_end.unmatched_statement_lines(ws, month)
        progress(0.8, "Step 5 of 5: ordering the Review Queue")
        pack.priority = review_order(ws)
        pack.package = close_package.build_package(ws, start, end, pack.priority)
        cl = pack.checklist
        pack.message = (f"Month-end pack for {month}: checklist {len(cl.by_status('done'))} done, "
                        f"{len(cl.by_status('open'))} open, {len(cl.by_status('attention'))} need attention; "
                        f"{len(pack.finding_ids)} new anomaly note(s), {len(pack.checklist_note_ids)} checklist "
                        f"note(s); {len(pack.unmatched)} statement line(s) still unmatched; {len(pack.priority)} "
                        "item(s) in the suggested review order. Nothing was approved, posted or locked.")
        if export is not None:
            pack.export = export(pack)
        if export_pdf is not None:
            pack.export_pdf = export_pdf(pack)
        progress(1.0, "Done")
        _record(ws, actor, pack)
    return pack


def _record(ws: Workspace, actor: str, pack: PackResult) -> None:
    conn = ws.connect()
    try:
        with transaction(conn):
            audit.record(conn, actor, "agent.run", f"agent:{AGENT_NAME}", {**runctx.tag(),
                "batch": True, "instruction": f"Prepare the month-end pack for {pack.month}",
                "outcome": "proposed" if pack.proposal_ids else "completed", "message": pack.message[:500],
                "proposal_ids": pack.proposal_ids,
                "sources": ["books: posted entries, reconciliations, review queue, documents, period lock"],
                "unmatched_lines": len(pack.unmatched), "period": list(month_end.month_bounds(pack.month)),
                "readiness": getattr(getattr(pack.package, "readiness", None), "label", ""), "review_order": [p.proposal_id for p in pack.priority][:200],
                "export": getattr(pack.export, "saved", None) and pack.export.saved.name,
                "export_pdf": getattr(pack.export_pdf, "saved", None) and pack.export_pdf.saved.name,
                "exceptions": []})
    finally:
        conn.close()
