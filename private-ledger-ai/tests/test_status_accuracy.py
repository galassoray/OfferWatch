"""Status accuracy and duplicate-draft risk (design-partner review, December 2026).

C1  a statement line that a pending entry already covers is never drafted again, on any drafting path,
    and two pending entries for the same cash line are never "high priority" or "quick approval";
C2  a reconciliation is "Reconciled" only when it is complete (three states, same wording everywhere);
H1  an empty period is "Nothing to Close for This Period";
H2  the workflow strip and Home agree with a close run the moment it finishes;
H3  default periods follow the client's data (the practice client is March 2026);
H5  Bank Reconciliation shows the latest run when it opens.

Everything here only reads or queues proposals: the human review queue stays the only path that posts
or matches."""

import io
import json
from pathlib import Path

import gradio as gr
import pytest
from conftest import FakeChat, FakeEmbedder
from openpyxl import load_workbook
from pypdf import PdfReader
from test_automation import RouterLLM

from private_ledger import actions, practice
from private_ledger.agents import exception_drafter, month_end
from private_ledger.agents.proposals import submit_journal_entry_proposal
from private_ledger.agents.reconciliation_matcher import ReconResult
from private_ledger.controls import history, review_queue
from private_ledger.reports import close_package
from private_ledger.reports import reconciliation as recon_report
from private_ledger.reports.recon_pdf import STATUS_COLORS
from private_ledger.reports.workbook import TONES
from private_ledger.services import Services
from private_ledger.ui import queries as q
from private_ledger.ui.app import build_app

WAITING = "An entry for this line is already waiting: #"


@pytest.fixture
def unapproved(settings):
    """The practice client exactly as it opens: 7 sample entries waiting, nothing posted."""
    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=RouterLLM())
    ws = svc.workspace(practice.create_practice_workspace(svc, "RG").client_id)
    conn = ws.connect()
    doc = conn.execute("SELECT id FROM documents").fetchone()["id"]
    conn.close()
    return svc, ws, doc


def journal_proposals(ws):
    conn = ws.connect()
    try:
        return [dict(r) for r in conn.execute("SELECT id, source, status FROM proposals WHERE kind = 'journal_entry' "
                                              "ORDER BY id")]
    finally:
        conn.close()


def counts(ws):
    conn = ws.connect()
    try:
        return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                for t in ("journal_entries", "journal_lines", "bank_matches")}
    finally:
        conn.close()


# ------------------------------------------------------------------ C1: no second draft for a covered line
def test_processing_a_statement_before_approving_drafts_only_the_line_nobody_entered(unapproved):
    svc, ws, doc = unapproved
    before = counts(ws)
    r = svc.process_statement(ws.id, doc, "1000")
    assert r.status == "completed" and counts(ws) == before           # nothing posted or matched
    drafts = [p for p in journal_proposals(ws) if p["source"].startswith("agent:")]
    assert len(drafts) == 1 and r.entry_proposal_ids == [drafts[0]["id"]]   # only "Interest earned" is new
    detail = next(s.detail for s in r.steps if s.name == "Draft missing entries")
    # one-for-one (same amount), split (two pending invoices make up one deposit), and one pending entry
    # that records two statement lines: every covered line names the entry instead of drafting it again
    assert "2026-03-01 Owner deposit: " + WAITING + "1" in detail
    assert "2026-03-02 Rent payment Landlord LLC: " + WAITING + "2" in detail
    assert "2026-03-06 Mobile deposit two checks: " + WAITING + "3, #4" in detail
    assert "2026-03-12 Card purchase Office Depot: " + WAITING + "5" in detail
    assert "2026-03-13 Card purchase Office Depot: " + WAITING + "5" in detail
    assert "2026-03-28 Monthly service fee: " + WAITING + "6" in detail


def test_every_drafting_path_refuses_a_covered_line(unapproved):
    svc, ws, doc = unapproved
    svc.reconcile(ws.id, doc, "1000")
    conn = ws.connect()
    try:
        run = actions.latest_run_for(conn, doc, "1000")
        lines = month_end.open_lines(conn, run)
    finally:
        conn.close()
    owner = next(e for e in lines if e["description"] == "Owner deposit")
    n = len(journal_proposals(ws))
    # 1. one click "Draft entry for this line": not offered, and refused if clicked anyway
    act = actions.target("draft_line", doc, "1000", owner["line_ref"])
    ok, why = actions.available(ws, act)
    assert not ok and why == "an entry for this line is already waiting: #1"
    assert "already waiting: #1" in actions.perform(svc, ws.id, act).message
    # 2. the journal drafter for one statement line (Draft with AI, "Ask the AI drafter")
    line = {"date": owner["date"], "description": owner["description"], "amount": owner["amount"],
            "chunk_id": owner["chunk_id"], "account": "1000", "document": owner.get("document", "")}
    r = svc.draft_entry(ws.id, "", statement_line=line)
    assert r.status == "declined" and r.message.startswith(WAITING + "1.")
    # 3. the exception drafter ("Draft entries for all missing lines" and Process end to end)
    called = []
    out = exception_drafter.suggest_entries_for_exceptions(ws, [owner], "1000", draft=lambda *a: called.append(a),
                                                           actor="RG", chat_model="test")
    assert not called and out.outcomes[0].status == "skipped" and out.outcomes[0].waiting == [1]
    assert out.outcomes[0].message == WAITING + "1."
    assert len(journal_proposals(ws)) == n                             # nothing was queued by any path


def test_an_ai_draft_for_another_line_does_not_cover_this_one(unapproved):
    """Two equal fees a week apart are two lines: the draft for the first does not block the second."""
    svc, ws, _ = unapproved
    conn = ws.connect()
    try:
        review_queue.approve_batch(conn, [p["id"] for p in review_queue.list_proposals(conn)], "RG")
    finally:
        conn.close()
    pid = submit_journal_entry_proposal(ws, "journal-drafter", {
        "date": "2026-03-20", "memo": "Wire fee", "lines": [{"account": "6100", "debit": "15.00"},
                                                             {"account": "1000", "credit": "15.00"}]},
        "fee", [{"type": "evidence", "strength": "strong",
                 "notes": ["records statement line 2026-03-20 'Wire fee' -15.00 on account 1000"]}])
    conn = ws.connect()
    try:
        assert history.pending_entries_for_line(conn, "1000", -1500, "2026-03-20", "Wire fee") == [pid]
        assert history.pending_entries_for_line(conn, "1000", -1500, "2026-03-25", "Wire fee") == []
    finally:
        conn.close()


def test_two_pending_entries_for_one_cash_line_are_never_high_or_quick(unapproved):
    svc, ws, _ = unapproved
    # the same owner deposit keyed again by hand two days later: a near-duplicate of proposal #1
    twin = submit_journal_entry_proposal(ws, "voucher", {
        "date": "2026-03-03", "memo": "Owner deposit", "lines": [{"account": "1000", "debit": "10000.00"},
                                                                  {"account": "3000", "credit": "10000.00"}]},
        "keyed by hand", [])
    items = {p.proposal_id: p for p in q.priority_items(ws)}
    for pid, other in ((1, twin), (twin, 1)):
        p = items[pid]
        assert p.group == 4 and p.group_name == "Entry: check carefully"     # never "quick approval"
        assert not p.high and not p.blocks_reconciliation
        assert p.signals[0] == f"possible duplicate of #{other}" and "approve at most one" in p.reason
    others = [p for pid, p in items.items() if pid not in (1, twin)]
    assert all("possible duplicate" not in p.reason for p in others)
    att = q.attention(ws)
    assert att.first_high not in (1, twin)


def test_after_processing_the_queue_offers_no_duplicate_as_a_quick_approval(unapproved):
    svc, ws, doc = unapproved
    svc.process_statement(ws.id, doc, "1000")
    conn = ws.connect()
    try:
        assert history.pending_near_duplicates(conn) == {}
    finally:
        conn.close()
    quick = [p for p in q.priority_items(ws) if p.group == 5]
    assert {p.what.split(" ", 1)[1] for p in quick if p.blocks_reconciliation} <= {"Interest earned"}


# ------------------------------------------------------------------ C2: "Reconciled" only when it is complete




def result(**kw):
    """A finished run on account 1000: statement closes at 1,000.00, books at 1,000.00."""
    base = dict(status="completed", message="", account="1000", document_name="march.csv",
                run_at="2026-04-02T10:00:00Z", period_start="2026-03-01", period_end="2026-03-31",
                statement_opening_cents=0, statement_closing_cents=100000, book_balance_cents=100000,
                completeness="CSV statement: every row was read deterministically.", statement_lines=2)
    base.update(kw)
    return ReconResult(**base)


MATCH = {"proposal_id": 31, "date": "2026-03-05", "description": "Deposit", "amount": "1,000.00",
         "journal_entry_id": 4}
LINE = {"date": "2026-03-31", "description": "Interest earned", "amount": "1.25", "category": "not_in_books",
        "reason": "no posted cash entry"}


@pytest.mark.parametrize("kw,statuses,drafts,key,label,tone,banner", [
    (dict(), {}, [], "reconciled", "Reconciled", "good", "success"),
    # the review's case: nothing posted (book 0.00), every statement line still unrecorded
    (dict(book_balance_cents=0, exceptions=[{**LINE, "amount": "600.00"}, {**LINE, "amount": "400.00"}]), {}, [],
     "open_items", "Balances agree once 2 items are recorded", "attention", "warning"),
    (dict(book_balance_cents=99875, exceptions=[LINE]), {}, [],
     "open_items", "Balances agree once 1 item is recorded", "attention", "warning"),
    (dict(proposals=[MATCH]), {31: "pending"}, [], "awaiting_review", "Awaiting review: 1 match still pending",
     "info", "info"),
    (dict(book_balance_cents=99875, exceptions=[LINE], proposals=[MATCH]), {31: "pending"}, [44],
     "awaiting_review", "Awaiting review: 1 match and 1 entry still pending", "info", "info"),
    (dict(book_balance_cents=99875, exceptions=[LINE]), {}, [44, 45],
     "awaiting_review", "Awaiting review: 2 entries still pending", "info", "info"),
    # a match proposed earlier and still waiting counts too; once approved it does not
    (dict(already=[{**MATCH, "status": "pending review"}]), {}, [], "awaiting_review",
     "Awaiting review: 1 match still pending", "info", "info"),
    (dict(proposals=[MATCH]), {31: "approved"}, [], "reconciled", "Reconciled", "good", "success"),
    (dict(book_balance_cents=95000), {}, [], "difference", "Not reconciled: unexplained difference of 50.00",
     "attention", "warning"),
    (dict(statement_closing_cents=None, proposals=[MATCH]), {31: "pending"}, [], "no_statement_balance",
     "Statement balance not available", "info", "info"),
])
def test_each_state_has_one_wording_and_colour(kw, statuses, drafts, key, label, tone, banner):
    st = recon_report.reconciliation_state(result(**kw), statuses, drafts)
    assert (st.key, st.label, st.tone, st.banner) == (key, label, tone, banner)
    assert st.sentence.startswith(label + ". ") and ": " not in st.sentence[len(label):]
    if key != "reconciled":                       # green, and the word, belong to the complete state only
        assert st.tone != "good" and st.banner != "success" and not st.label.startswith("Reconciled")
    assert recon_report.reconciliation_summary(result(**kw))["status"] in ("reconciled", "difference",
                                                                           "no_statement_balance")


def pdf_page(data: bytes):
    page = PdfReader(io.BytesIO(data)).pages[0]
    return page.extract_text(), page.get_contents().get_data().decode("latin-1")


def fill(rgb) -> str:
    return " ".join(f"{c / 255:.4f}" for c in rgb) + " rg"


def test_the_card_the_pdf_and_the_excel_file_say_the_same_thing(unapproved, tmp_path):
    """The review's sequence: the statement processed before any sample entry was approved."""
    svc, ws, doc = unapproved
    r = svc.process_statement(ws.id, doc, "1000").recon
    state = recon_report.current_state(ws, r)
    # nothing is posted (book balance 0.00) and all 7 lines are open; 7 entries wait: never "Reconciled"
    assert r.book_balance_cents == 0 and len(r.exceptions) == 7
    assert (state.key, state.label, state.tone) == ("awaiting_review", "Awaiting review: 7 entries still pending",
                                                    "info")
    text, ops = pdf_page(recon_report.export_pdf(ws, r, "RG", tmp_path).saved.read_bytes())
    assert "AWAITING REVIEW: 7 ENTRIES STILL PENDING - approve or reject them in the Review Queue" in text
    assert "RECONCILED -" not in text and fill(STATUS_COLORS["awaiting_review"]) in ops
    assert fill(STATUS_COLORS["reconciled"]) not in ops
    book = load_workbook(recon_report.export_workbook(ws, r, "RG", tmp_path).saved)
    sheet = book.worksheets[0]
    row = next(n for n in range(2, 14) if sheet.cell(n, 1).value == "Status")
    assert sheet.cell(row, 2).value == state.sentence
    assert sheet.cell(row, 2).font.color.rgb.endswith(TONES["info"][1])
    conn = ws.connect()
    try:
        saved = [json.loads(x["details"]) for x in conn.execute(
            "SELECT details FROM audit_log WHERE action = 'reconciliation.report_saved' ORDER BY seq")]
    finally:
        conn.close()
    assert [d["state"] for d in saved[-2:]] == ["awaiting_review", "awaiting_review"]


def approve_all(ws):
    conn = ws.connect()
    try:
        ids = [p["id"] for p in review_queue.list_proposals(conn)]
        if ids:
            review_queue.approve_batch(conn, ids, "RG")
    finally:
        conn.close()


def test_complete_reconciliation_is_green_and_says_reconciled(unapproved, tmp_path):
    svc, ws, doc = unapproved
    approve_all(ws)
    for _ in range(3):                             # match, record the interest line, match it: the practice path
        svc.process_statement(ws.id, doc, "1000")
        approve_all(ws)
    r = svc.reconcile(ws.id, doc, "1000")
    state = recon_report.current_state(ws, r)
    assert (state.key, state.label, state.tone, state.banner) == ("reconciled", "Reconciled", "good", "success")
    text, ops = pdf_page(recon_report.export_pdf(ws, r, "RG", tmp_path).saved.read_bytes())
    assert "RECONCILED - balances agree and every statement line is recorded" in text
    assert fill(STATUS_COLORS["reconciled"]) in ops
    sheet = load_workbook(recon_report.export_workbook(ws, r, "RG", tmp_path).saved).worksheets[0]
    row = next(n for n in range(2, 14) if sheet.cell(n, 1).value == "Status")
    assert sheet.cell(row, 2).value.startswith("Reconciled. Adjusted bank and book balances agree")
    assert sheet.cell(row, 2).font.color.rgb.endswith(TONES["good"][1])


# ------------------------------------------------------------------ the interface, as a fresh session sees it

APP_SOURCE = (Path(__file__).resolve().parents[1] / "private_ledger" / "ui" / "app.py").read_text(encoding="utf-8")


def handler(demo, name):
    """The interface's own event function ``name`` (as wired in build_app), to call like an event."""
    return next(f.fn for f in demo.fns.values() if getattr(getattr(f, "fn", None), "__name__", "") == name)


def text_of(value) -> str:
    return value if isinstance(value, str) else str(getattr(value, "value", "") or "")


# ------------------------------------------------------------------ H1: an empty period is not "Ready"
def test_a_brand_new_client_has_nothing_to_close(settings):
    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=RouterLLM())
    ws = svc.workspaces.create("Harbor Dental LLC", "RG")
    r = svc.prepare_period_close(ws.id, "2026-03-01", "2026-03-31")
    rd = r.package.readiness
    assert (rd.level, rd.label) == ("empty", "Nothing to Close for This Period")
    assert "Ready" not in rd.label and "Ready" not in r.message
    home = q.attention(ws).readiness
    assert (home.level, home.label) == ("empty", "Nothing to Close for This Period")
    step = next(s for s in q.workflow(ws).steps if s.key == "close")
    assert (step.status, step.state) == ("Nothing to Close for This Period", "todo")     # neutral, not amber
    assert close_package.readiness_status(r.package) == ("Nothing to Close for This Period", "info")
    sheet = load_workbook(r.export.saved).worksheets[0]
    row = next(n for n in range(2, 14) if sheet.cell(n, 1).value == "Status")
    assert sheet.cell(row, 2).value == "Nothing to Close for This Period"


def test_an_empty_month_of_a_busy_client_is_not_ready_either(unapproved):
    _, ws, _ = unapproved                         # 7 entries waiting, all dated March 2026
    december = close_package.build_package(ws, "2026-12-01", "2026-12-31", q.priority_items(ws))
    assert december.readiness.level == "empty"
    march = close_package.build_package(ws, "2026-03-01", "2026-03-31", q.priority_items(ws))
    assert march.readiness.level == "review"      # waiting work dated in the period is not hidden


# ------------------------------------------------------------------ H3: defaults follow the client's records
def test_the_practice_client_defaults_to_march_2026(unapproved, settings):
    svc, ws, _ = unapproved
    assert close_package.default_period(ws, today="2026-12-10") == ("2026-03-01", "2026-03-31")
    assert close_package.default_month(ws, today="2026-12-10") == "2026-03"
    assert q.attention(ws).period == ("2026-03-01", "2026-03-31")                  # Home readiness
    demo = build_app(svc)
    assert handler(demo, "client_periods")(ws.id) == ("2026-03-01", "2026-03-31", "2026-03-01", "2026-03-31",
                                                     "2026-03")      # Prepare the period, period close, checklist
    approve_all(ws)                               # posted entries: still March
    assert close_package.default_period(ws, today="2026-12-10") == ("2026-03-01", "2026-03-31")
    empty = svc.workspaces.create("Harbor Dental LLC", "RG")                         # no data: the current month
    assert close_package.default_period(empty, today="2026-12-10") == ("2026-12-01", "2026-12-31")


# ------------------------------------------------------------------ H2: status agrees with the run just made
def test_after_a_close_run_the_strip_home_and_banner_agree_with_the_queue(unapproved):
    svc, ws, doc = unapproved
    approve_all(ws)
    for _ in range(3):
        svc.process_statement(ws.id, doc, "1000")
        approve_all(ws)
    assert q.attention(ws).readiness.label == "Ready to Close"                     # before: nothing waiting
    demo = build_app(svc)
    out = handler(demo, "run_period_close")(ws.id, "2026-03-01", "2026-03-31", None, None, True,
                                             progress=lambda *a, **k: None)
    banner = text_of(out[0])
    waiting = q.queue_counts(ws)["pending"]
    assert waiting and f"Ready for Review ({waiting} Items)" in banner              # the run raised findings
    strips = handler(demo, "flow_all")(ws.id)                                       # refreshed right after
    close_strip, review_strip = strips[4], strips[2]
    assert f"Ready for Review ({waiting} Items)" in close_strip and "Everything is decided" not in close_strip
    assert f"{waiting} waiting" in review_strip and f"{waiting} items still wait in the Review Queue" in close_strip
    home = handler(demo, "home")(ws.id)
    assert f"Ready for Review ({waiting} Items)" in text_of(home[5]) and "Ready to Close" not in text_of(home[1])
    for button in ("hands_btn", "pc_btn", "pack_btn", "me_notes_btn", "an_btn"):    # every close action refreshes
        assert f"after_close_run({button}.click(" in APP_SOURCE, button
    chain = APP_SOURCE[APP_SOURCE.index("def after_close_run(event):"):]
    chain = chain[:chain.index("\n\n")]
    assert "refresh_queue" in chain and "flow_all" in chain and "home, [client], home_outputs" in chain


# ------------------------------------------------------------------ H5: the reconciliation tab remembers
def test_bank_reconciliation_shows_the_latest_run_in_a_fresh_session(unapproved):
    svc, ws, doc = unapproved
    approve_all(ws)
    first = svc.reconcile(ws.id, doc, "1000")                                       # an earlier session
    before = recon_report.current_state(ws, first)
    demo = build_app(svc)                                                          # a fresh session
    doc_box, acct_box, _ = handler(demo, "recon_choices")(ws.id, None, None)
    assert (doc_box.value, acct_box.value) == (doc, "1000")
    out = handler(demo, "recon_open")(ws.id, doc, "1000", "")
    shown = text_of(out[0])
    assert "Latest reconciliation:" in shown and "No reconciliation run yet" not in shown
    assert before.sentence in shown and "practice_bank_statement.csv · 2026-03-01 to 2026-03-31" in shown
    assert out[-1].startswith(f"{doc}:1000:")
    # already on screen: nothing is reloaded; a link's selection is kept when the tab opens
    assert all(x == gr.skip() for x in handler(demo, "recon_open")(ws.id, doc, "1000", out[-1]))
    kept, _, _ = handler(demo, "recon_choices")(ws.id, doc, "1000")
    assert kept.value == doc
    # rebuilt from the audit trail: the same figures and state as the run itself
    conn = ws.connect()
    try:
        again = recon_report.result_from_run(conn, actions.latest_run_for(conn, doc, "1000"))
    finally:
        conn.close()
    assert recon_report.reconciliation_summary(again)["difference"] == \
        recon_report.reconciliation_summary(first)["difference"]
    assert recon_report.current_state(ws, again) == before
