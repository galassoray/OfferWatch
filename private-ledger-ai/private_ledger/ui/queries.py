"""Read-only data for the screens. Nothing here writes to a database."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from private_ledger.controls import audit, corrections, ledger, review_queue
from private_ledger.controls.period import get_period_lock
from private_ledger.controls.reconciliation import (parse_signed_cents, pending_unmatch, recorded_matches,
                                                   validate_bank_proposal)
from private_ledger.controls.review_notes import note_context, validate_review_note
from private_ledger.controls.validation import validate_journal_entry
from private_ledger.ingest.pipeline import list_documents
from private_ledger.ui.components import actor_label, describe_event, fmt_ts, money, plural
from private_ledger.workspaces import Workspace

STATUS_FILTERS = {"High priority": "pending", "Pending": "pending", "Approved": "approved", "Rejected": "rejected",
                  "All": None}
KIND_FILTERS = {"All types": None, "Journal entries": ("journal_entry",),
                "Bank matches": ("bank_match", "bank_match_group"), "Undo match": ("bank_unmatch",),
                "Review notes": ("review_note",)}
BANK_KINDS = review_queue.BANK_KINDS
KIND_LABELS = {"journal_entry": "Journal entry", "bank_match": "Bank match", "bank_match_group": "Split match",
               "bank_unmatch": "Undo match", "review_note": "Review note"}
# The Review Queue table. Explicit, proportional widths that fit the minimum supported window (1024 px)
# without horizontal scrolling; Status, Validation, Date and Amount never wrap (see TABLE_CSS in ui/theme.py)
# and Amount is right-aligned. When a proposal was made is in its detail view ("Proposed by ... on ...").
QUEUE_HEADERS = ["#", "From", "Type", "Status", "Validation", "Date", "Description", "Amount"]
QUEUE_WIDTHS = ["5%", "14%", "11%", "9%", "10%", "12%", "27%", "12%"]
QUEUE_NOWRAP = (0, 3, 4, 5, 7)       # #, Status, Validation, Date, Amount
QUEUE_RIGHT = (7,)                   # Amount
DOC_HEADERS = ["#", "File", "Type", "Pages / rows", "Searchable sections", "Status", "Uploaded", "By", "Notes",
               "Document type (AI)"]
AGENT_HEADERS = ["When", "Agent", "Requested by", "What it was asked", "Outcome", "Proposals", "Evidence / sources"]
AGENT_NAMES = {"journal-drafter": "Journal drafter", "reconciliation-matcher": "Reconciliation matcher",
               "exception-drafter": "Exception drafter", "anomaly-reviewer": "Anomaly reviewer",
               "document-summarizer": "Document summarizer", "month-end-checklist": "Month-end checklist",
               "statement-processor": "Statement processor", "document-batch": "Document batch",
               "close-pack": "Month-end pack", "hands-off": "Hands-off preparation",
               "transaction-assembler": "Transaction assembler", "period-close": "Period close"}
OUTCOME_WORDS = {"proposed": "Proposed for review", "completed": "Completed", "declined": "Declined",
                 "error": "Failed", "summarized": "Summarized"}
AUDIT_HEADERS = ["#", "Time", "Who", "What happened", "Event", "Details"]
TB_HEADERS = ["Account code", "Account name", "Type", "Debit balance", "Credit balance"]
TB_PERIODS = ["All dates", "As of today", "End of last month", "This month", "Last month", "This quarter",
              "Year to date", "Last year", "Custom dates"]


@dataclass
class Dashboard:
    client_name: str
    pending: int = 0
    pending_journal: int = 0
    pending_matches: int = 0
    approved: int = 0
    rejected: int = 0
    posted_entries: int = 0
    docs_total: int = 0
    docs_indexed: int = 0
    docs_waiting: int = 0
    lock_date: str | None = None
    audit_ok: bool = True
    audit_events: int = 0
    audit_problem: str = ""
    practice: bool = False                    # sample-data client (see private_ledger.practice)
    last_activity: tuple[str, str, str] | None = None
    recent: list[tuple[str, str, str]] = field(default_factory=list)


def dashboard(ws: Workspace) -> Dashboard:
    d = Dashboard(ws.name)
    docs = list_documents(ws)
    d.docs_total = len(docs)
    d.docs_indexed = sum(x["status"] == "indexed" for x in docs)
    d.docs_waiting = sum(x["status"] == "parsed" for x in docs)
    conn = ws.connect()
    try:
        for r in conn.execute("SELECT status, kind, COUNT(*) n FROM proposals GROUP BY status, kind"):
            if r["status"] == "pending":
                d.pending += r["n"]
                if r["kind"] in BANK_KINDS:
                    d.pending_matches += r["n"]
                else:
                    d.pending_journal += r["n"]
            elif r["status"] == "approved":
                d.approved += r["n"]
            else:
                d.rejected += r["n"]
        d.posted_entries = conn.execute("SELECT COUNT(*) FROM journal_entries WHERE status = 'posted'").fetchone()[0]
        d.lock_date = get_period_lock(conn)
        d.practice = conn.execute("SELECT 1 FROM audit_log WHERE action = 'practice.loaded' LIMIT 1").fetchone() \
            is not None
        chk = audit.verify_chain(conn)
        d.audit_ok, d.audit_events = chk.ok, chk.events
        d.audit_problem = "" if chk.ok else f"event #{chk.first_bad_seq}: {chk.reason}"
        d.recent = [(r["ts"], r["actor"], describe_event(r["action"], r["target"], r["details"]))
                    for r in conn.execute("SELECT ts, actor, action, target, details FROM audit_log "
                                          "WHERE action NOT IN ('document.parsed', 'accounts.seeded') "
                                          "ORDER BY seq DESC LIMIT 8")]
        d.last_activity = d.recent[0] if d.recent else None
    finally:
        conn.close()
    return d


def next_step(d: Dashboard) -> tuple[str, str, str, str]:
    """The single most useful next action for a client: (title, why, button label, tab id)."""
    if not d.audit_ok:
        return ("Investigate the audit trail first", "Its verification failed; restore from a backup if needed.",
                "Open Audit & Controls", "audit")
    if d.docs_total == 0:
        return ("Upload this client's documents", "Bank statements, invoices and exports make search, drafting "
                "and reconciliation possible.", "Upload Documents", "docs")
    if d.pending:
        return (f"{d.pending} proposal{'s' if d.pending != 1 else ''} waiting for your review",
                "Nothing reaches the ledger until a named reviewer approves it.", "Open Review Queue", "review")
    if d.docs_waiting:
        return ("Some documents are not searchable yet", "Start Ollama, then retry indexing on the Documents tab.",
                "Open Documents", "docs")
    if d.posted_entries == 0:
        return ("Record the first journal entry", "Use the voucher form, the AI drafter, or a bulk upload.",
                "Open Journal Entries", "journal")
    return ("Reconcile the bank account", "Match a statement against posted cash entries, or process it end to end.",
            "Open Bank Reconciliation", "recon")


def is_practice(ws: Workspace) -> bool:
    """A practice (sample-data) client: created by 'Open a practice client'. Read-only."""
    conn = ws.connect()
    try:
        return conn.execute("SELECT 1 FROM audit_log WHERE action = 'practice.loaded' LIMIT 1").fetchone() is not None
    finally:
        conn.close()


def practice_step(ws: Workspace) -> tuple[int, str, str]:
    """Where a practice client is on the guided path (read-only): (step 1-5, title, the exact next click).

    1 approve the sample entries -> 2 process the statement -> 3 approve the proposals it made ->
    4 run it again and download the PDF workpaper -> 5 done.
    """
    conn = ws.connect()
    try:
        pending = conn.execute("SELECT COUNT(*) FROM proposals WHERE status = 'pending'").fetchone()[0]
        sample_pending = conn.execute("SELECT COUNT(*) FROM proposals WHERE status = 'pending' "
                                      "AND source = 'user:bulk-upload'").fetchone()[0]
        last_run = conn.execute("SELECT MAX(seq) FROM audit_log WHERE action = 'agent.run' AND "
                                "target IN ('agent:reconciliation-matcher', 'agent:statement-processor')").fetchone()[0]
        last_approval = conn.execute("SELECT MAX(seq) FROM audit_log WHERE action = 'proposal.approved'").fetchone()[0]
        runs = conn.execute("SELECT COUNT(*) FROM audit_log WHERE action = 'agent.run' AND "
                            "target = 'agent:reconciliation-matcher'").fetchone()[0]
        last_pdf = conn.execute("SELECT MAX(seq) FROM audit_log WHERE action = 'reconciliation.report_saved' "
                                "AND details LIKE '%\"format\":\"pdf\"%'").fetchone()[0]
    finally:
        conn.close()
    recon = ("Open Bank Reconciliation, choose practice_bank_statement.csv and 1000 - Operating cash, and click "
             "Process End to End.")
    approve = ("Open Review Queue, type your initials in Reviewer, open Approve Several Proposals at Once, click "
               "Select All Shown, then Approve Selected.")
    if sample_pending:
        return 1, f"Approve the {sample_pending} sample journal entries", approve
    if not last_run:
        return 2, "Reconcile the sample bank statement", recon
    if pending and runs > 1:
        return 3, (f"Approve the {pending} new match{'es' if pending != 1 else ''} for the entries you just approved "
                   "(then process the statement once more)"), approve
    if pending:
        return 3, f"Approve the {pending} proposal{'s' if pending != 1 else ''} the reconciliation made", approve
    if not last_pdf or (last_approval and last_pdf < last_approval):
        return 4, "Reconcile again and download the workpaper", recon + (
            " Then click Download Workpaper (PDF). If it proposes a match for an entry you just approved, approve it "
            "and process once more.")
    return 5, "Practice path complete", ("Try Audit & Controls → Trial Balance, then Backup → Export Client Backup. "
                                         "When ready, click + New Client to create your real client.")


def queue_counts(ws: Workspace) -> dict:
    db = dashboard(ws)
    return {"pending": db.pending, "journal": db.pending_journal, "matches": db.pending_matches,
            "approved": db.approved, "rejected": db.rejected}


def priority_items(ws: Workspace, today: str | None = None) -> list:
    """Every pending proposal in the suggested review order (controls.priority; read-only)."""
    from private_ledger.controls.priority import review_priority
    conn = ws.connect()
    try:
        return review_priority(conn, ledger.load_chart(conn), get_period_lock(conn), today)
    finally:
        conn.close()


def queue_rows(ws: Workspace, status_label: str = "Pending", kind_label: str = "All types") -> list[list]:
    """Rows for the Review Queue table. "High priority": pending items flagged high, in the suggested
    review order; every other view is by proposal number."""
    if status_label == "High priority":
        rows = {r[0]: r for r in queue_rows(ws, "Pending", kind_label)}
        return [rows[p.proposal_id] for p in priority_items(ws) if p.high and p.proposal_id in rows]
    status = STATUS_FILTERS.get(status_label, "pending")
    kind = KIND_FILTERS.get(kind_label)
    conn = ws.connect()
    try:
        rows = review_queue.list_proposals(conn, status)
        chart, lock = ledger.load_chart(conn), get_period_lock(conn)
        live = {}
        for r in rows:  # pending items are re-checked now (read-only), so a later lock or chart change shows
            if r["status"] != "pending" or (kind and r["kind"] not in kind):
                continue
            payload = json.loads(r["payload"])
            if r["kind"] in BANK_KINDS:
                live[r["id"]] = validate_bank_proposal(conn, r["kind"], payload).ok
            elif r["kind"] == "review_note":
                live[r["id"]] = validate_review_note(payload, note_context(conn, payload)).ok
            else:
                live[r["id"]] = validate_journal_entry(payload, chart, lock).ok
    finally:
        conn.close()
    out = []
    for r in sorted(rows, key=lambda r: r["id"], reverse=status != "pending"):
        if kind and r["kind"] not in kind:
            continue
        payload = json.loads(r["payload"])
        validation = json.loads(r["validation"] or "{}")
        if r["status"] == "pending":
            checks = "Passes" if live.get(r["id"]) else "Fails"
        else:
            checks = "Passed" if r["status"] == "approved" else "—"
        who = table_actor(r["source"])
        if r["kind"] == "bank_match":
            bank = payload.get("bank_line") or {}
            target = ledger_line(ws, payload.get("journal_line_id"))
            where = f"journal entry #{target['entry_id']}" if target else "a ledger line"
            out.append([r["id"], who, "Bank match", r["status"], checks, table_date(bank.get("date")),
                        f"{bank.get('description', '')} ↔ {where}", table_amount(bank.get("amount"))])
            continue
        if r["kind"] == "bank_match_group":
            banks = [b for b in payload.get("bank_lines") or [] if isinstance(b, dict)]
            entries = [ln["entry_id"] for ln in ledger_lines(ws, payload.get("journal_line_ids"))]
            total = sum(parse_cents(b.get("amount")) for b in banks)
            desc = " + ".join(str(b.get("description", "")) for b in banks)
            out.append([r["id"], who, "Split match", r["status"], checks,
                        table_date(banks[0].get("date")) if banks else "",
                        f"{desc} ↔ journal entr{'y' if len(entries) == 1 else 'ies'} "
                        + ", ".join(f"#{e}" for e in entries), money(total)])
            continue
        if r["kind"] == "review_note":
            refs = ", ".join(f"#{e}" for e in payload.get("entry_ids") or [])
            out.append([r["id"], who, "Review note", r["status"], checks,
                        table_date(payload.get("period")), f"[{payload.get('severity', '?')}] {payload.get('title', '')}"
                        + (f" (entries {refs})" if refs else ""), ""])
            continue
        if r["kind"] == "bank_unmatch":
            what = (f"match #{payload.get('bank_match_id')}" if payload.get("bank_match_id") is not None
                    else f"split match #{payload.get('group_id')}")
            out.append([r["id"], who, "Undo match", r["status"], checks,
                        "", f"Undo {what}: {payload.get('reason', '')}", ""])
            continue
        total = sum(line["debit_cents"] for line in validation["entry"]["lines"]) if validation.get("entry") else None
        out.append([r["id"], who, "Journal entry", r["status"], checks,
                    table_date(payload.get("date")), payload.get("memo", ""), money(total)])
    return out


_DATE = re.compile(r"\d{4}-\d{2}(?:-\d{2})?")


def table_date(value) -> str:
    """The date a table row shows: the first date in ``value`` (a review note's period can be a range or
    carry a statement line reference; the detail view shows it in full)."""
    m = _DATE.search(str(value or ""))
    return m.group(0) if m else str(value or "")


def table_amount(value) -> str:
    """An amount as every table shows it: 1,234.56 / -2,000.00 (a statement's raw text when unreadable)."""
    if value in (None, ""):
        return ""
    cents = parse_signed_cents(str(value))
    return money(cents) if cents is not None else str(value)


def table_actor(source: str | None) -> str:
    """Who proposed it, short enough for a table column: 'Reconciliation matcher (AI)', 'Bulk upload',
    'RG'. The detail view keeps the full wording."""
    kind, sep, name = str(source or "").partition(":")
    if sep and kind == "agent":
        return f"{AGENT_NAMES.get(name, name.replace('-', ' ').capitalize())} (AI)"
    return actor_label(source)


def doc_rows(ws: Workspace) -> list[list]:
    from private_ledger.agents.document_summarizer import TYPE_LABELS, latest_summaries

    status_words = {"indexed": "Ready", "parsed": "Waiting for AI", "failed": "Could not read", "received": "Received"}
    summaries = latest_summaries(ws)

    def kind(doc_id):
        sm = summaries.get(doc_id)
        if not sm:
            return ""
        label = TYPE_LABELS.get(sm.get("doc_type"), sm.get("doc_type", ""))
        return label + (" (uncertain)" if str(sm.get("type_check", "")).startswith("uncertain") else "")

    return [[d["id"], d["original_name"], d["kind"].upper(), d["units"] or "", d["chunks"],
             status_words.get(d["status"], d["status"]), fmt_ts(d["uploaded_at"]), d["uploaded_by"],
             d["error"] or d["warnings"] or "", kind(d["id"])] for d in list_documents(ws)]


ONE_AT_A_TIME = "agent:alternative-sketcher"


def alternatives_among(ws: Workspace, ids) -> set[int]:
    """Alternative entries (drafted beside a judgment note) among ``ids``: they are decided one at a
    time, never by bulk approval, because approving two alternatives would record one item twice."""
    ids = [int(i) for i in ids or []]
    if not ids:
        return set()
    conn = ws.connect()
    try:
        marks = ",".join("?" * len(ids))
        return {r["id"] for r in conn.execute(f"SELECT id FROM proposals WHERE source = ? AND id IN ({marks})",
                                              [ONE_AT_A_TIME, *ids])}
    finally:
        conn.close()


def pending_runs(ws: Workspace) -> list[tuple[str, str, list[int]]]:
    """(label, batch id, pending proposal ids) for every automated run with proposals still waiting
    (alternatives excluded: they are decided one at a time)."""
    from private_ledger.controls.priority import proposal_origins
    conn = ws.connect()
    try:
        pending = [r["id"] for r in conn.execute("SELECT id FROM proposals WHERE status = 'pending' AND source != ? "
                                                 "ORDER BY id", (ONE_AT_A_TIME,))]
        origins = proposal_origins(conn)
    finally:
        conn.close()
    runs: dict[str, tuple[str, list[int]]] = {}
    for pid in pending:
        o = origins.get(pid)
        if o and o.get("batch_id"):
            runs.setdefault(o["batch_id"], (o["label"], []))[1].append(pid)
    return [(label, key, ids) for key, (label, ids) in runs.items()]


def proposal_origin(ws: Workspace, proposal_id: int) -> dict | None:
    """The automated run that queued a proposal (None for proposals entered by a person)."""
    from private_ledger.controls.priority import proposal_origins
    conn = ws.connect()
    try:
        o = proposal_origins(conn).get(proposal_id)
    finally:
        conn.close()
    return o if o and o.get("batch_id") else None


def agent_activity_rows(ws: Workspace, limit: int = 200) -> list[list]:
    """Every agent run, newest first, in plain words (read-only, from the audit trail)."""
    conn = ws.connect()
    try:
        rows = conn.execute("SELECT ts, actor, target, details FROM audit_log WHERE action = 'agent.run' "
                            "ORDER BY seq DESC LIMIT ?", (limit,)).fetchall()
    finally:
        conn.close()
    out = []
    for r in rows:
        try:
            d = json.loads(r["details"])
        except ValueError:
            d = {}
        agent = r["target"].partition(":")[2]
        ids = d.get("proposal_ids") or ([d["proposal_id"]] if d.get("proposal_id") else [])
        evidence = {"strong": "Strong citations", "moderate": "Moderate evidence"}.get(d.get("evidence") or "", "")
        sources = d.get("source_labels") or ([f"document #{d['document_id']}"] if d.get("document_id") else [])
        detail = "; ".join(x for x in [evidence, ", ".join(sources[:3]) + (" …" if len(sources) > 3 else "")] if x)
        if d.get("outcome") in ("declined", "error"):
            detail = (d.get("message") or "")[:200]
        name = AGENT_NAMES.get(agent, agent)
        if d.get("batch") and d.get("batch_kind", agent) == agent:     # the run itself (not a run inside it)
            name = f"▶ {name} (run {d.get('batch_id', '')})"
        elif d.get("batch_id"):
            name = f"↳ {name} (part of run {d['batch_id']})"
        out.append([fmt_ts(r["ts"]), name, actor_label(r["actor"]),
                    (d.get("instruction") or "")[:160], OUTCOME_WORDS.get(d.get("outcome"), d.get("outcome", "")),
                    ", ".join(f"#{i}" for i in ids[:12]) + (" …" if len(ids) > 12 else ""), detail])
    return out


def audit_rows(ws: Workspace, limit: int = 300) -> list[list]:
    conn = ws.connect()
    try:
        return [[r["seq"], fmt_ts(r["ts"], seconds=True), actor_label(r["actor"]),
                 describe_event(r["action"], r["target"], r["details"]), r["action"], r["details"][:240]]
                for r in audit.recent(conn, limit)]
    finally:
        conn.close()


def period_range(preset: str, today: str) -> tuple[str | None, str | None]:
    """(date_from, date_to) for a trial-balance period choice. date_from None = balances as of date_to."""
    from datetime import date, timedelta

    t = date.fromisoformat(today)
    month_start = t.replace(day=1)
    last_month_end = month_start - timedelta(days=1)
    q_start = t.replace(month=3 * ((t.month - 1) // 3) + 1, day=1)
    return {
        "As of today": (None, t.isoformat()),
        "End of last month": (None, last_month_end.isoformat()),
        "This month": (month_start.isoformat(), t.isoformat()),
        "Last month": (last_month_end.replace(day=1).isoformat(), last_month_end.isoformat()),
        "This quarter": (q_start.isoformat(), t.isoformat()),
        "Year to date": (t.replace(month=1, day=1).isoformat(), t.isoformat()),
        "Last year": (date(t.year - 1, 1, 1).isoformat(), date(t.year - 1, 12, 31).isoformat()),
    }.get(preset, (None, None))


def trial_balance(ws: Workspace, date_from: str | None = None, date_to: str | None = None):
    """The trial balance (reports.trial_balance.TrialBalance) for the given dates. Read-only."""
    from private_ledger.reports import trial_balance as tb_report

    conn = ws.connect()
    try:
        rows = ledger.trial_balance(conn, date_from, date_to)
        lock = get_period_lock(conn)
    finally:
        conn.close()
    return tb_report.build(rows, date_from, date_to, lock)


def trial_balance_rows(ws: Workspace, date_from: str | None = None, date_to: str | None = None,
                       tb=None) -> list[list]:
    """Rows for the screen: one per account with a balance (or activity), then a totals row."""
    tb = tb or trial_balance(ws, date_from, date_to)
    out = [[ln["code"], ln["name"], ln["type"], money(ln["debit_cents"]) if ln["debit_cents"] else "",
            money(ln["credit_cents"]) if ln["credit_cents"] else ""] for ln in tb.lines]
    if out:
        out.append(["", "Total", "", money(tb.total_debit), money(tb.total_credit)])
    return out


def latest_event_seq(ws: Workspace, action: str) -> int | None:
    conn = ws.connect()
    try:
        row = conn.execute("SELECT MAX(seq) FROM audit_log WHERE action = ?", (action,)).fetchone()
        return row[0]
    finally:
        conn.close()


def ledger_line(ws: Workspace, line_id) -> dict | None:
    if not isinstance(line_id, int):
        return None
    conn = ws.connect()
    try:
        row = conn.execute(
            "SELECT l.entry_id, l.line_no, l.debit_cents, l.credit_cents, e.entry_date, e.memo "
            "FROM journal_lines l JOIN journal_entries e ON e.id = l.entry_id WHERE l.id = ?", (line_id,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def parse_cents(text) -> int:
    from private_ledger.controls.reconciliation import parse_signed_cents
    return parse_signed_cents(text) or 0 if isinstance(text, str) else 0


def ledger_lines(ws: Workspace, ids) -> list[dict]:
    """Ledger lines by id, in the given order (unknown ids skipped). Read-only."""
    return [ln for ln in (ledger_line(ws, i) for i in (ids if isinstance(ids, list) else [])) if ln]


def review_context(ws: Workspace, row) -> dict:
    """What the reviewer needs to see beside a reconciliation proposal (read-only)."""
    payload = json.loads(row["payload"])
    if row["kind"] == "bank_match":
        return {"ledger_line": ledger_line(ws, payload.get("journal_line_id"))}
    if row["kind"] == "bank_match_group":
        return {"ledger_lines": ledger_lines(ws, payload.get("journal_line_ids"))}
    if row["kind"] == "bank_unmatch":
        kind = "single" if payload.get("bank_match_id") is not None else "group"
        mid = payload.get("bank_match_id") if kind == "single" else payload.get("group_id")
        conn = ws.connect()
        try:
            match = next((m for m in recorded_matches(conn) if m["kind"] == kind and m["id"] == mid), None)
        finally:
            conn.close()
        return {"match": match}
    return {}


MATCH_HEADERS = ["Match", "Type", "Statement date", "Statement line(s)", "Amount", "Journal entries", "Recorded by",
                 "Recorded", "Status"]
MATCH_WIDTHS = ["8%", "9%", "9%", "28%", "9%", "10%", "8%", "10%", "9%"]


def match_rows(ws: Workspace, include_undone: bool = True) -> list[list]:
    """Recorded bank matches for the Reconcile tab, newest first (read-only)."""
    conn = ws.connect()
    try:
        matches = recorded_matches(conn, include_undone)
        waiting = pending_unmatch(conn)
    finally:
        conn.close()
    rows = []
    for m in matches:
        ref = f"{'M' if m['kind'] == 'single' else 'S'}{m['id']}"
        if m["undone"]:
            status = f"Undone by {m['undone']['voided_by']}"
        elif (m["kind"], m["id"]) in waiting:
            status = f"Undo pending (#{waiting[(m['kind'], m['id'])]})"
        else:
            status = "Active"
        rows.append([ref, "One-to-one" if m["kind"] == "single" else "Split",
                     min((x["date"] for x in m["statement"]), default=""),
                     " + ".join(x["description"] or x["line_ref"] for x in m["statement"]), money(m["total_cents"]),
                     ", ".join(f"#{e}" for e in m["entries"]), m["matched_by"], fmt_ts(m["matched_at"]), status])
    return rows


def live_validation(ws: Workspace, row) -> dict:
    """Validation of a proposal as of now (current chart, period lock and matches). Read-only; the
    review queue runs the same checks again at approval, so this is for display only."""
    payload = json.loads(row["payload"])
    conn = ws.connect()
    try:
        if row["kind"] in BANK_KINDS:
            res = validate_bank_proposal(conn, row["kind"], payload)
        elif row["kind"] == "review_note":
            res = validate_review_note(payload, note_context(conn, payload))
        else:
            res = validate_journal_entry(payload, ledger.load_chart(conn), get_period_lock(conn))
    finally:
        conn.close()
    return {"ok": res.ok, "errors": res.errors}


# ------------------------------------------------------------------ posted journal (read-only)
# The posted journal table, with the same rules as the Review Queue: when an entry was approved is in its
# detail view ("Approved and posted by ... on ...").
JOURNAL_HEADERS = ["Entry #", "Date", "Memo", "Accounts", "Debits", "Credits", "Approved by", "Status"]
JOURNAL_WIDTHS = ["8%", "12%", "15%", "22%", "11%", "11%", "11%", "10%"]
JOURNAL_NOWRAP = (0, 1, 4, 5)        # Entry #, Date, Debits, Credits
JOURNAL_RIGHT = (4, 5)               # Debits, Credits
JOURNAL_LINE_HEADERS = ["Line", "Account", "Name", "Debit", "Credit", "Line memo"]


def posted_journal(ws: Workspace) -> list[dict]:
    """Every posted entry with its lines, oldest first. Read-only."""
    conn = ws.connect()
    try:
        names = {r["code"]: r["name"] for r in conn.execute("SELECT code, name FROM accounts")}
        entries = {}
        for r in conn.execute(
                "SELECT e.id, e.entry_date, e.memo, e.posted_by, e.posted_at, e.proposal_id, p.source, p.created_at, "
                "p.rationale FROM journal_entries e JOIN proposals p ON p.id = e.proposal_id "
                "WHERE e.status = 'posted' ORDER BY e.entry_date, e.id"):
            entries[r["id"]] = {"entry_id": r["id"], "date": r["entry_date"], "memo": r["memo"],
                                "approved_by": r["posted_by"], "approved_at": r["posted_at"],
                                "proposal_id": r["proposal_id"], "proposed_by": r["source"],
                                "proposed_at": r["created_at"], "rationale": r["rationale"], "lines": []}
        for r in conn.execute("SELECT entry_id, line_no, account_code, debit_cents, credit_cents, memo "
                              "FROM journal_lines ORDER BY entry_id, line_no"):
            if r["entry_id"] in entries:
                entries[r["entry_id"]]["lines"].append({
                    "line_no": r["line_no"], "account": r["account_code"], "name": names.get(r["account_code"], ""),
                    "debit_cents": r["debit_cents"], "credit_cents": r["credit_cents"], "memo": r["memo"]})
        links = corrections.reversal_links(conn)
        reverses = {}
        for original, items in links.items():
            for link in items:
                if link["journal_entry_id"]:
                    reverses[link["journal_entry_id"]] = original
    finally:
        conn.close()
    out = list(entries.values())
    for e in out:
        e["debit_cents"] = sum(ln["debit_cents"] for ln in e["lines"])
        e["credit_cents"] = sum(ln["credit_cents"] for ln in e["lines"])
        e["reverses"] = reverses.get(e["entry_id"])
        done = [x for x in links.get(e["entry_id"], []) if x["status"] == "approved"]
        pending = [x for x in links.get(e["entry_id"], []) if x["status"] == "pending"]
        e["reversed_by"] = done[0]["journal_entry_id"] if done else None
        e["reversal_pending"] = pending[0]["proposal_id"] if pending else None
    return out


def reversal_status(e: dict) -> str:
    if e.get("reversed_by"):
        return f"Reversed by #{e['reversed_by']}"
    if e.get("reversal_pending"):
        return f"Reversal pending (proposal #{e['reversal_pending']})"
    if e.get("reverses"):
        return f"Reversal of #{e['reverses']}"
    return ""


def filter_journal(entries: list[dict], search: str = "", date_from: str | None = None,
                   date_to: str | None = None) -> list[dict]:
    needle = (search or "").strip().lower()
    out = []
    for e in entries:
        if date_from and e["date"] < str(date_from)[:10]:
            continue
        if date_to and e["date"] > str(date_to)[:10]:
            continue
        if needle:
            hay = " ".join([e["memo"], str(e["entry_id"])] + [f"{ln['account']} {ln['name']} {ln['memo']}"
                                                              for ln in e["lines"]]).lower()
            if needle not in hay:
                continue
        out.append(e)
    return out


def journal_rows(entries: list[dict]) -> list[list]:
    rows = []
    for e in entries:
        accts = " · ".join(f"{ln['account']} {ln['name']} ({'Dr' if ln['debit_cents'] else 'Cr'})" for ln in e["lines"])
        rows.append([e["entry_id"], table_date(e["date"]), e["memo"], accts, money(e["debit_cents"]),
                     money(e["credit_cents"]), e["approved_by"], reversal_status(e)])
    return rows


def journal_line_rows(entry: dict) -> list[list]:
    return [[ln["line_no"], ln["account"], ln["name"], money(ln["debit_cents"]) if ln["debit_cents"] else "",
             money(ln["credit_cents"]) if ln["credit_cents"] else "", ln["memo"]] for ln in entry["lines"]]


@dataclass
class Attention:
    high: int = 0
    lines: list[str] = field(default_factory=list)       # plain-language items, most important first
    first_high: int | None = None
    last_run: str = ""                                   # latest automated run: "when · what"
    readiness: object = None                             # reports.close_package.Readiness for `period`
    links: list = field(default_factory=list)            # navigation target for each line (or None)
    run_id: str = ""
    period: tuple[str, str] = ("", "")
    unmatched: int = 0                                   # statement lines not in the books (the period)
    cash_issues: int = 0                                 # accounts to process again / with a difference
    unreconciled: int = 0                                # accounts with postings but no statement reconciled
    reconciled: int = 0                                  # accounts whose latest statement reconciles
    recon_target: str = ""                               # where the latest reconciliation opens


def attention(ws: Workspace) -> Attention:
    """"What needs attention" for the Home screen, recomputed from the books, the queue and the latest
    automated run every time it is shown (read-only). Each line has a navigation target
    (``links``, parallel to ``lines``) that opens exactly where it is resolved."""
    from private_ledger import navigation as nav
    from private_ledger.controls.priority import GROUPS
    from private_ledger.reports import close_package
    items = priority_items(ws)
    high = [p for p in items if p.high]
    a = Attention(high=len(high), first_high=high[0].proposal_id if high else None)

    def add(text: str, target: str | None):
        a.lines.append(text)
        a.links.append(target)

    by_group: dict[int, int] = {}
    for p in high:
        by_group[p.group] = by_group.get(p.group, 0) + 1
    for g in sorted(by_group):
        if g <= 4:
            add(f"{by_group[g]} × {GROUPS[g].lower()}", nav.queue("high"))
    judged = sum(1 for p in items if any(s.startswith("needs your judgment") for s in p.signals))
    if judged:
        add(f"{judged} item(s) need your judgment: automation proposed no entry for them (review notes say what is "
            "missing and what to check)", nav.queue("high"))
    blocks = sum(p.blocks_reconciliation for p in items)
    if blocks:
        add(f"{blocks} entr{'y' if blocks == 1 else 'ies'} holding up a bank reconciliation (approve, then process the "
            "statement again)", nav.queue("high"))
    large = sum(1 for p in items if p.kind == "journal_entry" and p.signals and any(
        s.startswith("a large amount") for s in p.signals))
    if large:
        add(f"{large} large entr{'y' if large == 1 else 'ies'} (5,000.00 or more)", nav.queue("entries"))
    conn = ws.connect()
    try:
        row = conn.execute("SELECT ts, target, details FROM audit_log WHERE action = 'agent.run' AND "
                           "details LIKE '%\"batch\":true%' ORDER BY seq DESC LIMIT 1").fetchone()
    finally:
        conn.close()
    latest = json.loads(row["details"]) if row else {}
    run_details = latest
    # The period of the latest automated run, so Home always describes what that run prepared.
    period = latest.get("period") if isinstance(latest.get("period"), list) and len(latest["period"]) == 2 else None
    start, end = period or close_package.default_period(ws)
    a.period = (start, end)
    pkg = close_package.build_package(ws, start, end, items)
    a.readiness = pkg.readiness
    a.unmatched, a.unreconciled = len(pkg.open_items.unmatched), len(pkg.open_items.unreconciled)
    a.cash_issues = sum(1 for c in pkg.cash if c.stale or c.unexplained_cents)
    a.reconciled = sum(1 for c in pkg.cash if c.statement_closing_cents is not None and not c.stale
                       and not c.unexplained_cents)
    latest = next((c for c in pkg.cash if c.document_id), None)
    a.recon_target = nav.recon(latest.document_id, latest.account) if latest else nav.screen("recon")
    if pkg.open_items.unmatched:
        u = pkg.open_items.unmatched[0]
        add(f"{len(pkg.open_items.unmatched)} statement line(s) not in the books ({start} to {end})",
            nav.recon(u["document_id"], u["account"]) if u.get("document_id") else nav.screen("recon"))
    for c in pkg.cash:
        target = nav.recon(c.document_id, c.account) if c.document_id else nav.screen("recon")
        if c.stale:
            add(f"Account {c.account}: entries posted since its statement was processed; process it again", target)
        elif c.unexplained_cents:
            add(f"Account {c.account}: unexplained difference of {money(c.unexplained_cents)}", target)
    for code in pkg.open_items.unreconciled:
        add(f"Account {code}: postings in {start} to {end} but no statement reconciled", nav.screen("recon"))
    for g in pkg.coverage:
        add(g[0].upper() + g[1:], nav.screen("recon"))
    if row:
        d = run_details
        if d.get("batch_kind", row["target"].partition(":")[2]) == row["target"].partition(":")[2]:
            a.last_run = f"{fmt_ts(row['ts'])} · {(d.get('message') or '')[:300]}"
            a.run_id = str(d.get("batch_id") or "")
    return a


# ------------------------------------------------------------------ where the client is in the monthly workflow
FLOW = [("docs", "Documents"), ("journal", "Journal Entries"), ("review", "Review Queue"),
        ("recon", "Bank Reconciliation"), ("close", "Close")]


@dataclass
class FlowStep:
    key: str
    number: int
    label: str
    target: str            # a navigation target (navigation.py)
    status: str            # one short line: what is there now
    state: str             # done | attn | todo


@dataclass
class Flow:
    """Where a client stands in the monthly workflow Documents -> Journal Entries -> Review Queue ->
    Bank reconciliation -> Close, read from the books, the queue and the latest close package
    (read-only; recomputed every time it is shown)."""
    docs_total: int = 0
    docs_waiting: int = 0
    posted: int = 0
    pending: int = 0
    pending_entries: int = 0
    pending_matches: int = 0
    pending_notes: int = 0
    high: int = 0
    first_high: int | None = None
    unmatched: int = 0
    cash_issues: int = 0
    unreconciled: int = 0
    reconciled: int = 0
    recon_target: str = "screen:recon"
    readiness: object = None
    period: tuple[str, str] = ("", "")
    lock_date: str | None = None
    audit_ok: bool = True
    steps: list[FlowStep] = field(default_factory=list)

    @property
    def locked(self) -> bool:
        """The whole period of the close package is inside the period lock."""
        return bool(self.lock_date and self.period[1] and self.period[1] <= self.lock_date)


def workflow(ws: Workspace, d: Dashboard | None = None, att: Attention | None = None) -> Flow:
    from private_ledger import navigation as nav
    d = d or dashboard(ws)
    att = att or attention(ws)
    f = Flow(docs_total=d.docs_total, docs_waiting=d.docs_waiting, posted=d.posted_entries, pending=d.pending,
             high=att.high, first_high=att.first_high, unmatched=att.unmatched, cash_issues=att.cash_issues,
             unreconciled=att.unreconciled, reconciled=att.reconciled,
             recon_target=att.recon_target or nav.screen("recon"), readiness=att.readiness, period=att.period,
             lock_date=d.lock_date, audit_ok=d.audit_ok)
    conn = ws.connect()
    try:
        for r in conn.execute("SELECT kind, COUNT(*) n FROM proposals WHERE status = 'pending' GROUP BY kind"):
            if r["kind"] in BANK_KINDS:
                f.pending_matches += r["n"]
            elif r["kind"] == "review_note":
                f.pending_notes += r["n"]
            else:
                f.pending_entries += r["n"]
    finally:
        conn.close()

    def step(key, status, state, target):
        n, label = next((i, lab) for i, (k, lab) in enumerate(FLOW, 1) if k == key)
        f.steps.append(FlowStep(key, n, label, target, status, state))

    if not f.docs_total:
        step("docs", "Nothing uploaded yet", "todo", nav.screen("docs"))
    elif f.docs_waiting:
        step("docs", f"{f.docs_waiting} not searchable yet", "attn", nav.screen("docs"))
    else:
        step("docs", plural(f.docs_total, "document"), "done", nav.screen("docs"))
    if f.pending_entries:
        step("journal", f"{plural(f.pending_entries, 'entry', 'entries')} drafted, to review", "attn",
             nav.queue("entries"))
    else:
        step("journal", f"{f.posted} posted" if f.posted else "None posted yet", "done" if f.posted else "todo",
             nav.screen("journal"))
    if f.pending:
        step("review", f"{f.pending} waiting" + (f", {f.high} high priority" if f.high else ""), "attn",
             nav.queue("high") if f.high else nav.queue("pending"))
    else:
        step("review", "Nothing waiting", "done", nav.queue("pending"))
    if f.unmatched or f.cash_issues:
        text = (f"{plural(f.unmatched, 'statement line')} not in the books" if f.unmatched
                else "Process the statement again")
        step("recon", text, "attn", f.recon_target)
    elif f.pending_matches:
        step("recon", f"{plural(f.pending_matches, 'match', 'matches')} to approve", "attn", nav.queue("matches"))
    elif f.reconciled and not f.unreconciled:
        step("recon", "Reconciled", "done", f.recon_target)
    elif f.unreconciled:
        step("recon", f"{plural(f.unreconciled, 'account')} not reconciled", "todo", nav.screen("recon"))
    else:
        step("recon", "No statement reconciled yet", "todo", nav.screen("recon"))
    if f.locked:
        step("close", f"Locked through {f.lock_date}", "done", nav.screen("lock"))
    elif f.readiness is not None:
        r = f.readiness
        step("close", r.label, {"ready": "done", "review": "todo", "empty": "todo"}.get(r.level, "attn"),
             nav.screen("period-close"))
    else:
        step("close", "Not prepared yet", "todo", nav.screen("period-close"))
    return f


def flow_next(f: Flow, current: str) -> tuple[str, str, str] | None:
    """What typically comes next from screen ``current`` (a FLOW key): (sentence, target, link text), or
    None when there is nothing to suggest."""
    from private_ledger import navigation as nav
    close_link = (nav.screen("lock"), "Open Period Lock") if f.readiness is not None and \
        f.readiness.level == "ready" and not f.locked else (nav.screen("period-close"), "Open Prepare Period Close")
    if current in ("review", "recon", "journal") and not f.docs_total and not f.posted and not f.pending:
        return ("Nothing to work on yet: start by uploading this client's documents and bank statements.",
                nav.screen("docs"), "Open Documents")
    if current == "docs":
        if not f.docs_total:
            return ("Upload the period's documents and bank statements below. Then draft entries from them: "
                    "Journal Entries → Draft with AI, or process several at once below.", nav.screen("draft"),
                    "Open Draft with AI")
        if f.pending_entries:
            return (f"{plural(f.pending_entries, 'drafted entry', 'drafted entries')} from documents "
                    "wait in the Review Queue.", nav.queue("entries"), "Review Drafted Entries")
        return ("Draft entries from these documents (Journal Entries → Draft with AI) or process a bank "
                "statement on Bank Reconciliation.", nav.screen("draft"), "Open Draft with AI")
    if current == "journal":
        if f.pending_entries:
            return (f"Entries you draft or upload wait in the Review Queue: "
                    f"{plural(f.pending_entries, 'entry', 'entries')} waiting now.", nav.queue("entries"),
                    "Review Entries")
        return ("Once entries are posted, reconcile the bank statement against them.", f.recon_target,
                "Open Bank Reconciliation")
    if current == "review":
        if f.pending and f.high:
            return (f"Start with the {plural(f.high, 'high-priority item')}. After approving entries, process the "
                    "bank statement again so they get matched.", nav.queue("high"), "Show High Priority First")
        if f.pending:
            return ("After approving entries, process the bank statement again so they get matched.",
                    f.recon_target, "Open Bank Reconciliation")
        if f.unmatched or f.cash_issues or not f.reconciled:
            return ("Queue is clear. Next: bring the bank reconciliation up to date.", f.recon_target,
                    "Open Bank Reconciliation")
        return ("Queue is clear and the bank is reconciled. Next: the close.", *close_link)
    if current == "recon":
        if f.pending_matches:
            return (f"Approve or reject the {plural(f.pending_matches, 'proposed match', 'proposed matches')} in the "
                    "Review Queue; nothing is matched until you do.", nav.queue("matches"), "Review Proposed Matches")
        if f.pending_entries:
            return (f"{plural(f.pending_entries, 'drafted entry', 'drafted entries')} wait in the Review Queue. "
                    + ("Approve them, then process the statement again to match them." if f.reconciled or
                       f.unmatched or f.cash_issues else
                       "Approve them first: matching only sees posted entries."), nav.queue("entries"),
                    "Review Drafted Entries")
        if f.unmatched or f.cash_issues:
            return ("Explain the open statement lines (Process End to End drafts entries for lines missing from "
                    "the books), then approve the drafts in the Review Queue.", nav.queue("pending"),
                    "Open Review Queue")
        if f.reconciled:
            return ("The bank is reconciled. Next: prepare the close.", *close_link)
        return ("Choose a bank statement and a cash account above, then click Run Matching.", "", "")
    if current == "close":
        if f.pending:
            return (f"{plural(f.pending, 'item')} still wait in the Review Queue"
                    + (f", {f.high} of them high priority" if f.high else "") + ".",
                    nav.queue("high") if f.high else nav.queue("pending"), "Open Review Queue")
        if f.readiness is not None and f.readiness.level == "ready" and not f.locked:
            return ("Everything is decided. When you are satisfied, lock the period yourself.", nav.screen("lock"),
                    "Open Period Lock")
        if f.locked:
            return (f"The books are locked through {f.lock_date}.", nav.screen("trial-balance"),
                    "Open Trial Balance")
        return None
    return None


def primary_action(d: Dashboard, f: Flow) -> tuple[str, str, str, str]:
    """Home: the one most useful next action (title, why, button label, target). The target is a
    navigation target, or "review_high" / "review" (open the first item of the queue)."""
    from private_ledger import navigation as nav
    if not d.audit_ok:
        return ("Investigate the audit trail first", "Its verification failed; restore from a backup if needed.",
                "Open Audit Trail", nav.screen("audit"))
    if not d.docs_total:
        return ("Upload this client's documents", "Bank statements, invoices and exports make drafting and "
                "reconciliation possible.", "Upload Documents", nav.screen("docs"))
    if f.high:
        return (f"Review {plural(f.high, 'high-priority item')} first",
                f"Out of {f.pending} waiting: items that would fail their checks, high-severity findings, "
                "corrections, entries holding up a reconciliation and large amounts. They open in the suggested "
                "order.", f"Review {plural(f.high, 'High-Priority Item')}", "review_high")
    if f.pending:
        return (f"{plural(f.pending, 'item')} waiting for your review",
                "Nothing reaches the ledger until a named reviewer approves it.", "Open Review Queue", "review")
    if d.docs_waiting:
        return ("Some documents are not searchable yet", "Start Ollama, then retry indexing on the Documents tab.",
                "Open Documents", nav.screen("docs"))
    if not d.posted_entries:
        return ("Record the first journal entry", "Use the voucher form, the AI drafter, or a bulk upload.",
                "Enter an Entry", nav.screen("voucher"))
    if f.unmatched or f.cash_issues:
        return ("Bring the bank reconciliation up to date",
                (f"{plural(f.unmatched, 'statement line')} {'is' if f.unmatched == 1 else 'are'} not in the books."
                 if f.unmatched else "Entries were posted after the statement was processed: process it again."),
                "Open the Reconciliation", f.recon_target)
    if not f.reconciled:
        return ("Reconcile the bank account", "Match a statement against posted cash entries, or process it end to "
                "end.", "Open Bank Reconciliation", nav.screen("recon"))
    if f.readiness is not None and f.readiness.level == "ready" and not f.locked:
        return ("Ready to Close", f"Everything for {f.period[0]} to {f.period[1]} is decided and reconciled. Lock "
                "the period when you are satisfied.", "Open Period Lock", nav.screen("lock"))
    if f.locked:
        return (f"Books locked through {f.lock_date}", "Prepare the next period when its documents arrive.",
                "Open Prepare Period Close", nav.screen("period-close"))
    return ("Prepare the period close", "Checklists, workpapers, the cash position and a close readiness status in "
            "one run; nothing is approved for you.", "Open Prepare Period Close", nav.screen("period-close"))
