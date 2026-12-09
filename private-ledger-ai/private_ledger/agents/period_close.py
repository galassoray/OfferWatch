"""Prepare period close: a date range, documents and bank statements in; the fullest safe close
package out. Everything it produces is a proposal in the Review Queue or an audited report.

One user-triggered run, composed only of existing propose-only pieces:

1. **Check the range** (code): a valid from/to, at most 366 days. A range that is entirely inside
   the period lock is refused (nothing can be posted there); a range that starts inside it is
   prepared with a warning, because entries dated in the locked part would fail their checks.
2. **Hands-off preparation for the range** (``hands_off``): upload the files; assemble related
   documents into one entry (optional); process the other new documents; process each new bank
   statement end to end (matches incl. splits, diagnosis, entries for missing lines, review notes);
   anomaly review limited to the range.
3. **Month-end checklist for every month in the range**, with a review note for each item that
   needs attention (``month_end``).
4. **Statements processed again** when entries were approved for their account since they were
   last processed (so the matches for those entries are proposed in the same click), then the
   **reconciliation workpaper (PDF)** for each statement processed, saved and audited.
5. **Close package** for the range (``reports.close_package``): open items, cash position from
   posted entries, suggested next actions, the suggested review order; plus the prepared entries
   dated outside the range (to check they belong to this period).
6. **One audited Excel workbook and one audited PDF** with all of the above.

What it refuses to do:
* approve, reject, post, record or undo a match, acknowledge a note, lock or unlock the period, or
  change any posted record or proposal (it receives only agent, upload and report functions);
* prepare a range that is entirely locked;
* guess the cash account when the client has several (statements are listed as "choose the cash
  account");
* everything its parts refuse (incompletely read statements, weak evidence, duplicates, other
  clients' documents, more than 25 documents or 5 statements per run).

The user can stop it between documents, statements and steps; what was queued stays queued.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date

from private_ledger.agents import close_pack, hands_off, month_end, runctx
from private_ledger.controls import audit
from private_ledger.controls.period import get_period_lock
from private_ledger.db import transaction
from private_ledger.workspaces import Workspace

AGENT_NAME = "period-close"
MAX_DAYS = 366


@dataclass
class PeriodCloseResult:
    start: str
    end: str
    status: str = "completed"                 # completed | refused | stopped
    batch_id: str = ""
    warnings: list[str] = field(default_factory=list)
    preparation: object = None                # hands_off.HandsOffResult
    checklists: list = field(default_factory=list)          # month_end.Checklist, one per month
    checklist_note_ids: list[int] = field(default_factory=list)
    refreshed: list = field(default_factory=list)           # statements processed again (books changed since)
    workpapers: list = field(default_factory=list)          # reports.exports.SavedExport (PDF)
    outside_period: list[dict] = field(default_factory=list)  # prepared entries dated outside the range
    priority: list = field(default_factory=list)
    package: object = None                    # reports.close_package.ClosePackage
    export: object = None
    export_pdf: object = None
    message: str = ""

    @property
    def proposal_ids(self) -> list[int]:
        prep = self.preparation.proposal_ids if self.preparation else []
        again = [p for _, _, pr in self.refreshed for p in pr.proposal_ids]
        return prep + again + self.checklist_note_ids


def months_in(start: str, end: str) -> list[str]:
    out, y, m = [], int(start[:4]), int(start[5:7])
    while f"{y:04d}-{m:02d}" <= end[:7]:
        out.append(f"{y:04d}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def check_range(start: str, end: str, lock: str | None) -> tuple[str | None, list[str]]:
    """(refusal, warnings) for a date range."""
    try:
        a, b = date.fromisoformat(start), date.fromisoformat(end)
    except (TypeError, ValueError):
        return "Enter the period as two dates, YYYY-MM-DD (for example 2026-03-01 to 2026-03-31).", []
    if b < a:
        return "The period ends before it starts.", []
    if (b - a).days >= MAX_DAYS:
        return f"Choose a period of at most {MAX_DAYS} days.", []
    if lock and end <= lock:
        return (f"The books are locked through {lock}, so nothing can be posted in this period. Choose a later "
                "period, or lift the lock yourself on Audit & Controls → Period lock if it must be reopened."), []
    warnings = []
    if lock and start <= lock:
        warnings.append(f"The books are locked through {lock}: entries dated on or before it would fail their "
                        "checks and are listed first in the review order, to reject or redate.")
    return None, warnings


def prepare_period_close(ws: Workspace, start: str, end: str, *, files: list | None, account: str | None,
                         prepare: Callable, checklist_notes: Callable | None, workpaper: Callable | None,
                         export: Callable | None, export_pdf: Callable | None, actor: str,
                         should_stop: Callable[[], bool] | None = None,
                         progress: Callable[[float, str], None] | None = None,
                         reprocess: Callable | None = None) -> PeriodCloseResult:
    """``prepare(files, account, review_anomalies_range, progress) -> HandsOffResult`` (hands-off for the
    range); ``checklist_notes(checklist) -> ids``; ``workpaper(recon_result) -> SavedExport``;
    ``export(result)`` / ``export_pdf(result) -> SavedExport``; ``reprocess(document_id, account) ->
    ProcessResult`` runs a statement end to end again."""
    from private_ledger.reports import close_package

    should_stop = should_stop or (lambda: False)
    progress = progress or (lambda f, d: None)
    res = PeriodCloseResult(start, end)
    conn = ws.connect()
    try:
        lock = get_period_lock(conn)
    finally:
        conn.close()
    refusal, res.warnings = check_range(start, end, lock)
    with runctx.batch(AGENT_NAME) as run:
        res.batch_id = run["batch_id"]
        if refusal:
            res.status, res.message = "refused", refusal
            _record(ws, actor, res)
            return res
        progress(0.02, f"Preparing {start} to {end}: documents, statements and anomalies")
        res.preparation = prepare(files, account, (start, end),
                                  lambda f, d: progress(0.02 + 0.68 * f, d))
        stopped = bool(res.preparation.stopped) or should_stop()
        if reprocess is not None and not stopped:
            for doc_id, account, name in stale_statements(ws, start, end,
                                                          {s.document_id for s in res.preparation.statements}):
                if should_stop():
                    stopped = True
                    break
                progress(0.7, f"Processing {name} again: entries were approved since it was last processed")
                res.refreshed.append((doc_id, name, reprocess(doc_id, account)))
        if not stopped:
            for n, month in enumerate(months_in(start, end)):
                progress(0.72 + 0.08 * n / max(len(months_in(start, end)), 1), f"Month-end checklist for {month}")
                cl = month_end.run_month_end(ws, month, actor=actor)
                res.checklists.append(cl)
                if checklist_notes is not None and cl.by_status("attention"):
                    res.checklist_note_ids += list(checklist_notes(cl))
        if workpaper is not None:
            runs = [(s.name, s.result) for s in res.preparation.statements if s.status == "processed"]
            runs += [(name, pr) for _, name, pr in res.refreshed if pr.status == "completed"]
            for name, pr in runs:
                if getattr(pr, "recon", None) is not None:
                    progress(0.82, f"Saving the reconciliation workpaper for {name}")
                    res.workpapers.append(workpaper(pr.recon))
        progress(0.88, "Building the close package and the review order")
        res.priority = close_pack.review_order(ws)
        res.package = close_package.build_package(ws, start, end, res.priority)
        res.outside_period = _outside(ws, res.preparation.proposal_ids, start, end)
        res.status = "stopped" if stopped else "completed"
        prep, pkg = res.preparation, res.package
        assembled = sum(a.status == "proposed" for a in prep.assemblies)
        res.message = (f"Period close {res.batch_id} for {start} to {end}: {len(res.proposal_ids)} proposal(s) prepared "
                       f"({assembled} assembled entr{'y' if assembled == 1 else 'ies'}, "
                       f"{sum(s.status == 'processed' for s in prep.statements)} statement(s) processed"
                       + (f", {len(res.refreshed)} processed again" if res.refreshed else "") + ", "
                       f"{len(res.checklist_note_ids)} checklist note(s)). Close readiness: {pkg.readiness.label}. {pkg.headline} "
                       f"{len(res.workpapers)} workpaper(s) saved."
                       + (" Stopped early at your request." if stopped else "")
                       + " Nothing was approved, posted, matched or locked.")
        if export is not None:
            res.export = export(res)
        if export_pdf is not None:
            res.export_pdf = export_pdf(res)
        progress(1.0, "Done")
        _record(ws, actor, res)
    return res


def stale_statements(ws: Workspace, start: str, end: str, skip: set[int]) -> list[tuple[int, str, str]]:
    """(document id, account, name) of statements reconciled for the period whose account received
    postings after that reconciliation ran (read-only): processing them again proposes the matches
    for entries approved since."""
    from private_ledger.controls import history
    conn = ws.connect()
    try:
        out = []
        for acct, run in sorted(month_end.latest_reconciliations(conn, start, end).items()):
            doc = run.get("document_id")
            posted = history.last_posted_at(conn, acct)
            if doc and doc not in skip and posted and posted > str(run.get("_ts") or ""):
                name = conn.execute("SELECT original_name FROM documents WHERE id = ?", (doc,)).fetchone()
                out.append((int(doc), acct, name["original_name"] if name else f"#{doc}"))
        return out
    finally:
        conn.close()


def _outside(ws: Workspace, proposal_ids: list[int], start: str, end: str) -> list[dict]:
    """Journal proposals from this run dated outside the period (read-only)."""
    if not proposal_ids:
        return []
    conn = ws.connect()
    try:
        marks = ",".join("?" * len(proposal_ids))
        rows = conn.execute(f"SELECT id, payload FROM proposals WHERE kind = 'journal_entry' AND status = 'pending' "
                            f"AND id IN ({marks}) ORDER BY id", list(proposal_ids)).fetchall()
    finally:
        conn.close()
    out = []
    for r in rows:
        p = json.loads(r["payload"])
        day = str(p.get("date", ""))
        if day and not start <= day <= end:
            out.append({"proposal_id": r["id"], "date": day, "memo": str(p.get("memo", ""))[:120]})
    return out


def _record(ws: Workspace, actor: str, res: PeriodCloseResult) -> None:
    conn = ws.connect()
    try:
        with transaction(conn):
            audit.record(conn, actor, "agent.run", f"agent:{AGENT_NAME}", {**runctx.tag(),
                "batch": True, "instruction": f"Prepare the period close for {res.start} to {res.end}",
                "outcome": "refused" if res.status == "refused" else ("proposed" if res.proposal_ids else "completed"),
                "message": res.message[:500], "proposal_ids": res.proposal_ids, "period": [res.start, res.end],
                "warnings": res.warnings, "stopped": res.status == "stopped",
                "sources": ["books: posted entries, reconciliations, review queue, documents, period lock"],
                "checklist_note_ids": res.checklist_note_ids,
                "workpapers": [w.saved.name for w in res.workpapers],
                "refreshed": [doc for doc, _, _ in res.refreshed],
                "readiness": getattr(getattr(res.package, "readiness", None), "label", ""),
                "outside_period": [o["proposal_id"] for o in res.outside_period],
                "export": getattr(res.export, "saved", None) and res.export.saved.name,
                "export_pdf": getattr(res.export_pdf, "saved", None) and res.export_pdf.saved.name,
                "exceptions": []})
    finally:
        conn.close()
