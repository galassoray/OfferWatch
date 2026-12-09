"""Month-end checklist and pack exports (Excel workbooks; CSV renderers), audited like every export (see reports/exports.py)."""

from __future__ import annotations

from pathlib import Path

from private_ledger.agents.month_end import Checklist
from private_ledger.reports.exports import (SavedExport, csv_text, current_checkpoint, provenance_rows, safe_cell,
                                           save_audited, stamp)
from private_ledger.workspaces import Workspace

STATUS_TEXT = {"done": "Done", "open": "Open", "attention": "Needs attention"}


def render_csv(cl: Checklist, client_name: str, prepared_by: str, generated_at: str, checkpoint: str = "") -> str:
    rows = provenance_rows("Month-end checklist", client_name, generated_at, checkpoint,
                           f"{cl.month} (month ending {cl.month_end})") + [
            ["Prepared by", safe_cell(prepared_by)],
            [], ["Item", "Status", "Detail", "Where to fix it"]]
    for i in cl.items:
        rows.append([safe_cell(i.title), STATUS_TEXT.get(i.status, i.status), safe_cell(i.detail), i.where])
    return csv_text(rows)


def export_csv(ws: Workspace, cl: Checklist, actor: str, download_dir: Path, generated_at: str) -> SavedExport:
    return save_audited(ws, f"month_end_{cl.month}_{stamp(generated_at)}.csv",
                        render_csv(cl, ws.name, actor, generated_at, current_checkpoint(ws)), actor=actor,
                        action="month_end.exported", download_dir=download_dir,
                        details={"month": cl.month, "done": len(cl.by_status("done")), "open": len(cl.by_status("open")),
                                 "attention": len(cl.by_status("attention"))})


def render_pack_csv(pack, client_name: str, prepared_by: str, generated_at: str, checkpoint: str = "") -> str:
    """The month-end pack: identification, then four sections, each with its own header row."""
    cl = pack.checklist
    rows = provenance_rows("Month-end preparation pack", client_name, generated_at, checkpoint, pack.month) + [
        ["Prepared by", safe_cell(prepared_by)], ["Automated run", pack.batch_id],
        ["Summary", safe_cell(pack.message)], [],
        ["1. Checklist"], ["Item", "Status", "Detail", "Where to fix it"]]
    rows += [[safe_cell(i.title), STATUS_TEXT.get(i.status, i.status), safe_cell(i.detail), i.where] for i in cl.items]
    rows += [[], ["2. Statement lines still unmatched"],
             ["Account", "Date", "Description", "Amount", "Diagnosis", "Explanation", "Statement"]]
    rows += [[u["account"], u["date"], safe_cell(u["description"]), safe_cell(u["amount"]),
              u["category"].replace("_", " "), safe_cell(u["explanation"]), safe_cell(u["document"])]
             for u in pack.unmatched] or [["(none)"]]
    rows += [[], ["3. Suggested review order (the Review Queue, in this order)"],
             ["Rank", "Proposal #", "Group", "Type", "What", "Why here", "From run"]]
    rows += [[p.rank, p.proposal_id, p.group_name, p.kind.replace("_", " "), safe_cell(p.what), safe_cell(p.reason),
              safe_cell(p.origin)] for p in pack.priority] or [["(nothing waiting)"]]
    rows += [[], ["4. Findings raised by this run (review notes)"], ["Severity", "Finding", "Review note #"]]
    rows += [[f.severity, safe_cell(f.title), f.proposal_id or "already raised"] for f in pack.findings] or [["(none)"]]
    if getattr(pack, "package", None) is not None:
        from private_ledger.reports.close_package import csv_sections
        rows += csv_sections(pack.package, first=5)
    return csv_text(rows)


def export_pack(ws: Workspace, pack, actor: str, download_dir: Path, generated_at: str) -> SavedExport:
    return save_audited(ws, f"month_end_pack_{pack.month}_{stamp(generated_at)}.csv",
                        render_pack_csv(pack, ws.name, actor, generated_at, current_checkpoint(ws)), actor=actor,
                        action="month_end.pack_exported", download_dir=download_dir,
                        details={"month": pack.month, "batch_id": pack.batch_id, "unmatched": len(pack.unmatched),
                                 "review_order": len(pack.priority), "notes": len(pack.proposal_ids)})


def export_pack_pdf(ws: Workspace, pack, actor: str, download_dir: Path, generated_at: str) -> SavedExport:
    from private_ledger.reports.close_package import render_pdf
    data = render_pdf(pack.package, title=f"Month-end close package {pack.month}", client_name=ws.name,
                      prepared_by=actor, generated_at=generated_at, checkpoint=current_checkpoint(ws),
                      run=pack.batch_id)
    return save_audited(ws, f"month_end_pack_{pack.month}_{stamp(generated_at)}.pdf", data, actor=actor,
                        action="month_end.pack_exported", download_dir=download_dir,
                        details={"month": pack.month, "batch_id": pack.batch_id, "format": "pdf",
                                 "review_order": len(pack.priority), "notes": len(pack.proposal_ids)})


# ------------------------------------------------------------------ Excel (the formatted exports)
WHERE_LABELS = {"review": "Review Queue", "recon": "Bank Reconciliation", "journal": "Journal Entries",
                "docs": "Documents", "close": "Close & Review", "audit": "Audit & Controls", "home": "Home"}


def _checklist_table(items, month: str | None = None, title: str = "Month-end checklist"):
    from private_ledger.reports.workbook import Col, Table
    cols = ([Col("Month", "text", 9)] if month is not None else []) + [
        Col("Item", "wrap", 30), Col("Status", "status", 16), Col("Where to fix it", "wrap", 18),
        Col("Detail", "wrap", 50)]
    rows = [([m] if month is not None else []) + [i.title, STATUS_TEXT.get(i.status, i.status), WHERE_LABELS.get(i.where, i.where), i.detail]
            for m, i in items]
    return Table(title, cols, rows, empty="Not built: the run stopped early.", freeze=True)


def _counts(cl) -> str:
    done, open_, att = (len(cl.by_status(s)) for s in ("done", "open", "attention"))
    return f"{done} done, {open_} open, {att} need{'s' * (att == 1)} attention"


def build_workbook(cl: Checklist, client_name: str, prepared_by: str, generated_at: str, checkpoint: str = ""):
    from private_ledger.reports.exports import about_rows, utc_label
    from private_ledger.reports.workbook import Report, Sheet
    att = len(cl.by_status("attention"))
    return Report("Month-end checklist", client_name, f"{cl.month} (month ending {cl.month_end})", prepared_by,
                  utc_label(generated_at), _counts(cl), "attention" if att else (
                      "good" if not cl.by_status("open") else "info"),
                  sheets=[Sheet("Checklist", [_checklist_table([(None, i) for i in cl.items])])],
                  about=about_rows(checkpoint))


def export_workbook(ws: Workspace, cl: Checklist, actor: str, download_dir: Path, generated_at: str) -> SavedExport:
    from private_ledger.reports.exports import save_workbook
    return save_workbook(ws, f"month_end_{cl.month}_{stamp(generated_at)}",
                         build_workbook(cl, ws.name, actor, generated_at, current_checkpoint(ws)), actor=actor,
                         action="month_end.exported", download_dir=download_dir,
                         details={"month": cl.month, "done": len(cl.by_status("done")),
                                  "open": len(cl.by_status("open")), "attention": len(cl.by_status("attention"))})


def build_pack_workbook(pack, client_name: str, prepared_by: str, generated_at: str, checkpoint: str = ""):
    """The month-end pack: Summary, Review order, Decisions, Checklist and Unmatched lines tabs."""
    from private_ledger.reports.close_package import readiness_status, workbook_sheets
    from private_ledger.reports.exports import about_rows, utc_label
    from private_ledger.reports.workbook import Col, Report, Sheet, Table
    pkg = getattr(pack, "package", None)
    unmatched = Table("Statement lines still unmatched", [
        Col("Account", "text", 9), Col("Date", "date"), Col("Description", "wrap", 30), Col("Amount", "amount"),
        Col("Diagnosis", "text", 18), Col("Statement", "wrap", 22), Col("Explanation", "wrap", 44)],
        [[u["account"], u["date"], u["description"], u["amount"], u["category"].replace("_", " ").capitalize(),
          u["document"], u["explanation"]] for u in pack.unmatched], total="Total unmatched",
        empty="None: every statement line is matched or under review.", freeze=True)
    extra = [Sheet("Checklist", [_checklist_table([(None, i) for i in pack.checklist.items])]),
             Sheet("Unmatched lines", [unmatched])]
    status, tone = readiness_status(pkg, _counts(pack.checklist))
    return Report("Month-end preparation pack", client_name, pack.month, prepared_by, utc_label(generated_at),
                  status, tone, sheets=workbook_sheets(pkg, summary=[pack.message], priority=pack.priority,
                                                       with_amount=False, findings=pack.findings, extra=extra),
                  about=about_rows(checkpoint, ("Automated run", pack.batch_id)))


def export_pack_workbook(ws: Workspace, pack, actor: str, download_dir: Path, generated_at: str) -> SavedExport:
    from private_ledger.reports.exports import save_workbook
    return save_workbook(ws, f"month_end_pack_{pack.month}_{stamp(generated_at)}",
                         build_pack_workbook(pack, ws.name, actor, generated_at, current_checkpoint(ws)),
                         actor=actor, action="month_end.pack_exported", download_dir=download_dir,
                         details={"month": pack.month, "batch_id": pack.batch_id, "unmatched": len(pack.unmatched),
                                  "review_order": len(pack.priority), "notes": len(pack.proposal_ids)})
