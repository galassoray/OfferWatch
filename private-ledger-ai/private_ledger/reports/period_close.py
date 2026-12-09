"""Period close package (Excel workbook and PDF; CSV renderer), audited like every export (see reports/exports.py)."""

from __future__ import annotations

from pathlib import Path

from private_ledger.reports.month_end import STATUS_TEXT
from private_ledger.reports.exports import (SavedExport, csv_text, current_checkpoint, provenance_rows, safe_cell,
                                           save_audited, stamp)
from private_ledger.workspaces import Workspace


def render_csv(res, client_name: str, prepared_by: str, generated_at: str, checkpoint: str = "") -> str:
    prep = res.preparation
    rows = provenance_rows("Period close package", client_name, generated_at, checkpoint,
                           f"{res.start} to {res.end}") + [
        ["Prepared by", safe_cell(prepared_by)], ["Automated run", res.batch_id],
        ["Summary", safe_cell(res.message)]]
    rows += [["Warning", safe_cell(w)] for w in res.warnings]
    rows += [[], ["1. Documents"], ["Document", "Result", "Type", "Proposals", "Notes"]]
    rows += [[safe_cell(" + ".join(a.names) or " + ".join(f"#{d}" for d in a.document_ids)),
              "assembled into one entry" if a.status == "proposed" else f"assembly {a.status}", "related documents",
              " ".join(f"#{p}" for p in a.proposal_ids), safe_cell(a.message[:300])] for a in prep.assemblies]
    docs = prep.documents.outcomes if prep.documents else []
    rows += [[safe_cell(o.name), o.status_text, o.doc_type.replace("_", " "),
              " ".join([f"#{p}" for p in o.proposal_ids] + ([f"note #{o.note_proposal_id}"] if o.note_proposal_id else [])),
              safe_cell(o.message[:300])] for o in docs]
    if not docs and not prep.assemblies:
        rows.append(["(no new documents)"])
    rows += [[], ["2. Bank statements"], ["Statement", "Result", "Proposals", "Notes"]]
    rows += [[safe_cell(s.name), s.status, " ".join(f"#{p}" for p in s.proposal_ids), safe_cell(s.message[:300])]
             for s in prep.statements] or [["(no new statements)"]]
    rows += [[safe_cell(name), "processed again (entries approved since)", " ".join(f"#{p}" for p in pr.proposal_ids),
              safe_cell(pr.message[:300])] for _, name, pr in getattr(res, "refreshed", [])]
    rows += [["Workpaper saved", safe_cell(w.saved.name), f"SHA-256 {w.sha256[:16]}"] for w in res.workpapers]
    rows += [[], ["3. Month-end checklists"], ["Month", "Item", "Status", "Detail", "Where to fix it"]]
    rows += [[cl.month, safe_cell(i.title), STATUS_TEXT.get(i.status, i.status), safe_cell(i.detail), i.where]
             for cl in res.checklists for i in cl.items] or [["(not built: the run stopped early)"]]
    rows += [[], ["4. Suggested review order (the Review Queue, in this order)"],
             ["Rank", "Proposal #", "Group", "Type", "What", "Amount", "High priority", "Why here", "From run"]]
    rows += [[p.rank, p.proposal_id, p.group_name, p.kind.replace("_", " "), safe_cell(p.what), p.amount,
              "yes" if p.high else "", safe_cell(p.reason), safe_cell(p.origin)] for p in res.priority] \
        or [["(nothing waiting)"]]
    rows += [[], ["5. Prepared entries dated outside the period (check they belong here)"],
             ["Proposal #", "Date", "Memo"]]
    rows += [[o["proposal_id"], o["date"], safe_cell(o["memo"])] for o in res.outside_period] or [["(none)"]]
    from private_ledger.reports.close_package import csv_sections
    rows += csv_sections(res.package, first=6)
    return csv_text(rows)


def _details(res, fmt: str) -> dict:
    return {"batch_id": res.batch_id, "period": [res.start, res.end], "format": fmt,
            "proposals": len(res.proposal_ids), "review_order": len(res.priority), "workpapers": len(res.workpapers)}


def export_csv(ws: Workspace, res, actor: str, download_dir: Path, generated_at: str) -> SavedExport:
    return save_audited(ws, f"period_close_{res.start}_{res.end}_{stamp(generated_at)}.csv",
                        render_csv(res, ws.name, actor, generated_at, current_checkpoint(ws)), actor=actor,
                        action="period_close.exported", download_dir=download_dir, details=_details(res, "csv"))


def export_pdf(ws: Workspace, res, actor: str, download_dir: Path, generated_at: str) -> SavedExport:
    from private_ledger.reports.close_package import render_pdf
    data = render_pdf(res.package, title=f"Period close package {res.start} to {res.end}", client_name=ws.name,
                      prepared_by=actor, generated_at=generated_at, checkpoint=current_checkpoint(ws),
                      summary=" ".join(res.warnings), run=res.batch_id)
    return save_audited(ws, f"period_close_{res.start}_{res.end}_{stamp(generated_at)}.pdf", data, actor=actor,
                        action="period_close.exported", download_dir=download_dir, details=_details(res, "pdf"))


# ------------------------------------------------------------------ Excel (the formatted export)
def build_workbook(res, client_name: str, prepared_by: str, generated_at: str, checkpoint: str = ""):
    """The period close package: Summary, Review order, Decisions, Documents and Checklists tabs."""
    from private_ledger.reports.close_package import readiness_status, workbook_documents, workbook_sheets
    from private_ledger.reports.exports import about_rows, utc_label
    from private_ledger.reports.month_end import _checklist_table
    from private_ledger.reports.workbook import Report, Sheet
    prep = res.preparation
    docs = workbook_documents(prep.assemblies, prep.documents.outcomes if prep.documents else [], prep.statements,
                              getattr(res, "refreshed", []), res.workpapers)
    checklists = _checklist_table([(cl.month, i) for cl in res.checklists for i in cl.items], month="",
                                  title="Month-end checklists")
    extra = [Sheet("Documents", docs), Sheet("Checklists", [checklists])]
    status, tone = readiness_status(res.package)
    return Report("Period close package", client_name, f"{res.start} to {res.end}", prepared_by,
                  utc_label(generated_at), status, tone,
                  sheets=workbook_sheets(res.package, summary=[res.message, *res.warnings], priority=res.priority,
                                         outside=res.outside_period, extra=extra),
                  about=about_rows(checkpoint, ("Automated run", res.batch_id)))


def export_workbook(ws: Workspace, res, actor: str, download_dir: Path, generated_at: str) -> SavedExport:
    from private_ledger.reports.exports import save_workbook
    return save_workbook(ws, f"period_close_{res.start}_{res.end}_{stamp(generated_at)}",
                         build_workbook(res, ws.name, actor, generated_at, current_checkpoint(ws)), actor=actor,
                         action="period_close.exported", download_dir=download_dir, details=_details(res, "xlsx"))
