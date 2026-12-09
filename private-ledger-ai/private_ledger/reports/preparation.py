"""Hands-off preparation review package (CSV), audited like every export (see reports/exports.py)."""

from __future__ import annotations

from pathlib import Path

from private_ledger.reports.exports import (SavedExport, csv_text, current_checkpoint, provenance_rows, safe_cell,
                                           save_audited, stamp)
from private_ledger.workspaces import Workspace


def render_csv(res, client_name: str, prepared_by: str, generated_at: str, checkpoint: str = "") -> str:
    pkg = getattr(res, "package", None)
    rows = provenance_rows("Prepared work package", client_name, generated_at, checkpoint,
                           f"{pkg.start} to {pkg.end}" if pkg else "") + [
        ["Prepared by", safe_cell(prepared_by)], ["Automated run", res.batch_id], ["Summary", safe_cell(res.message)], [],
        ["1. Documents"], ["Document", "Result", "Type", "Proposals", "Notes"]]
    rows += [[safe_cell(" + ".join(a.names) or " + ".join(f"#{d}" for d in a.document_ids)),
              "assembled into one entry" if a.status == "proposed" else f"assembly {a.status}", "related documents",
              " ".join(f"#{p}" for p in a.proposal_ids), safe_cell(a.message[:300])]
             for a in getattr(res, "assemblies", [])]
    docs = res.documents.outcomes if res.documents else []
    rows += [[safe_cell(o.name), o.status_text, o.doc_type.replace("_", " "), " ".join(f"#{p}" for p in o.proposal_ids),
              safe_cell(o.message[:300])] for o in docs] or [["(no new documents)"]]
    rows += [[], ["2. Bank statements"], ["Statement", "Result", "Proposals", "Notes"]]
    rows += [[safe_cell(s.name), s.status, " ".join(f"#{p}" for p in s.proposal_ids), safe_cell(s.message[:300])]
             for s in res.statements] or [["(no new statements)"]]
    rows += [[], ["3. Suggested review order (the Review Queue, in this order)"],
             ["Rank", "Proposal #", "Group", "Type", "What", "Why here", "From run"]]
    rows += [[p.rank, p.proposal_id, p.group_name, p.kind.replace("_", " "), safe_cell(p.what), safe_cell(p.reason),
              safe_cell(p.origin)] for p in res.priority] or [["(nothing waiting)"]]
    if getattr(res, "package", None) is not None:
        from private_ledger.reports.close_package import csv_sections
        rows += csv_sections(res.package, first=4)
    return csv_text(rows)


def export_csv(ws: Workspace, res, actor: str, download_dir: Path, generated_at: str) -> SavedExport:
    return save_audited(ws, f"preparation_{res.batch_id}_{stamp(generated_at)}.csv",
                        render_csv(res, ws.name, actor, generated_at, current_checkpoint(ws)), actor=actor,
                        action="preparation.exported", download_dir=download_dir,
                        details={"batch_id": res.batch_id, "proposals": len(res.proposal_ids),
                                 "review_order": len(res.priority)})


def export_pdf(ws: Workspace, res, actor: str, download_dir: Path, generated_at: str) -> SavedExport:
    from private_ledger.reports.close_package import render_pdf
    data = render_pdf(res.package, title="Prepared work package", client_name=ws.name, prepared_by=actor,
                      generated_at=generated_at, checkpoint=current_checkpoint(ws), run=res.batch_id)
    return save_audited(ws, f"preparation_{res.batch_id}_{stamp(generated_at)}.pdf", data, actor=actor,
                        action="preparation.exported", download_dir=download_dir,
                        details={"batch_id": res.batch_id, "format": "pdf", "proposals": len(res.proposal_ids),
                                 "review_order": len(res.priority)})
