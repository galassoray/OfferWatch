"""Vertical-slice finishing work: form feedback, Excel upload, review summaries,
reconciliation report, period lock. Every path still ends at the human review queue."""

import csv
import hashlib
import io
import json
import sqlite3
from pathlib import Path

import pytest
from openpyxl import Workbook

from conftest import FakeChat, FakeEmbedder
from private_ledger.agents.proposals import submit_journal_entry_proposal
from private_ledger.controls import audit, ledger, period, reconciliation, review_queue
from private_ledger.controls.ledger import STARTER_CHART
from private_ledger.controls.validation import Account, validate_journal_entry
from private_ledger.entries import bulk_csv, common, form
from private_ledger.entries.bulk_csv import process_bulk_csv
from private_ledger.reports import reconciliation as recon_report
from private_ledger.services import Services
from private_ledger.ui.review_view import proposal_summary_md

SAMPLES = Path(__file__).resolve().parents[1] / "samples"
CHART = {c: Account(c, n, t) for c, n, t in STARTER_CHART}
FEE = {"date": "2026-04-28", "memo": "Bank fee", "lines": [{"account": "6100", "debit": "25.00"},
                                                           {"account": "1000", "credit": "25.00"}]}


@pytest.fixture
def ws(services):
    return services.workspaces.create("Acme Plumbing")


def posted(ws):
    conn = ws.connect()
    try:
        return conn.execute("SELECT COUNT(*) FROM journal_entries").fetchone()[0]
    finally:
        conn.close()


def forbid_decisions(monkeypatch):
    def forbidden(*a, **k):
        raise AssertionError("reached a decision/posting function")

    for target, name in ((review_queue, "approve"), (review_queue, "reject"), (ledger, "_post_approved_entry"),
                         (review_queue, "_post_approved_entry"), (reconciliation, "_record_approved_match"),
                         (review_queue, "_record_approved_match")):
        monkeypatch.setattr(target, name, forbidden)


# ================================================== 1. form live feedback
def test_balance_badge_states():
    assert "pla-balance-empty" in form.balance_html([("6100", "", "", "")])
    assert "✓ Balanced: debits 25.00 = credits 25.00" in form.balance_html([("6100", "25", "", ""), ("1000", "", "25.00", "")])
    html_ = form.balance_html([("6100", "25", "", ""), ("1000", "", "24", "")])
    assert "pla-balance-unbalanced" in html_ and "Out of balance by 1.00" in html_ and "more debits" in html_
    assert "pla-balance-invalid" in form.balance_html([("6100", "abc", "", "")])


def test_live_problems_are_plain_language_and_numbered_by_line():
    payload = form.build_payload("", "Fee", [("6100 - Bank and merchant fees", "25.00", "", ""),
                                             ("7777", "", "24.00", "")])
    problems = form.form_problems(payload, CHART, None)
    assert "Pick a date." in problems
    assert any(p.startswith("Line 2:") and "7777" in p for p in problems)
    assert any("Total debits (25.00) and total credits (24.00) must be equal" in p for p in problems)
    assert form.form_problems(form.build_payload("2026-04-28", "Fee", [("6100", "25", "", "")]), CHART, None) == [
        "Add at least two lines (one debit and one credit)."] or any(
        "at least two lines" in p for p in form.form_problems(form.build_payload("2026-04-28", "Fee",
                                                                                   [("6100", "25", "", "")]), CHART, None))
    ok = form.build_payload("2026-04-28", "Fee", [("6100", "25", "", ""), ("1000", "", "25", "")])
    assert form.form_problems(ok, CHART, None) == []
    assert any("locked through 2026-04-30" in p for p in form.form_problems(ok, CHART, "2026-04-30"))


# ================================================== 2. bulk upload CSV + Excel
@pytest.mark.parametrize("name", ["bulk_upload_test.csv", "bulk_upload_test.xlsx"])
def test_sample_files_queue_valid_and_list_invalid_rows(ws, name):
    result = process_bulk_csv(ws, SAMPLES / name, name, "RG")
    assert [o.memo for o in result.queued] == ["Office supplies (valid)", "Bank fee (valid)"]
    problems = [(w, o.memo, p) for o in result.rejected for w, p in o.problem_rows()]
    by_memo = {m: (w, p) for w, m, p in problems}
    assert by_memo["Unknown account (invalid)"] == ("row 8", "Account 7777 is not in the chart of accounts")
    assert by_memo["Unbalanced (invalid)"][0] == "rows 6-7"
    assert "do not equal total credits" in by_memo["Unbalanced (invalid)"][1]
    assert ("row 10", "Both sides on one line (invalid)", "Each line needs exactly one positive debit or credit") in problems
    assert "'2026-02-30' is not a valid date" in by_memo["Impossible date (invalid)"][1]
    conn = ws.connect()
    assert [r["source"] for r in review_queue.list_proposals(conn)] == ["user:bulk-upload"] * 2
    assert posted(ws) == 0


def test_excel_template_matches_csv_template(ws, services):
    xr = process_bulk_csv(ws, bulk_csv.XLSX_TEMPLATE_PATH, "t.xlsx", "RG")
    other = services.workspaces.create("Other Co")
    cr = process_bulk_csv(other, bulk_csv.TEMPLATE_PATH, "t.csv", "RG")
    assert len(xr.queued) == len(cr.queued) == 2
    a = [json.loads(r["payload"]) for r in review_queue.list_proposals(ws.connect())]
    b = [json.loads(r["payload"]) for r in review_queue.list_proposals(other.connect())]
    norm = lambda ps: [{**p, "lines": [{k: v.replace(",", "").replace(".00", "") if k in ("debit", "credit") else v
                                        for k, v in ln.items()} for ln in p["lines"]]} for p in ps]
    assert norm(a) == norm(b)
    with open(bulk_csv.TEMPLATE_PATH, newline="") as fh:
        assert next(csv.reader(fh)) == ["entry", "date", "memo", "account", "debit", "credit", "line_memo"]


def test_excel_numbers_dates_and_formula_results(ws, tmp_path):
    from datetime import datetime

    wb = Workbook()
    sh = wb.active
    sh.append(["Date", "Memo", "Account", "Dr", "Cr"])           # aliases Dr/Cr accepted
    sh.append([datetime(2026, 4, 28), "Fee", 6100, 25.1, None])
    sh.append([datetime(2026, 4, 28), "Fee", 1000, None, 25.1])
    sh.append([datetime(2026, 4, 29), "Split", 6100, 10 / 3, None])  # a formula-like float: rejected, not rounded
    sh.append([datetime(2026, 4, 29), "Split", 1000, None, 10 / 3])
    path = tmp_path / "x.xlsx"
    wb.save(path)
    result = process_bulk_csv(ws, path, "x.xlsx", "RG")
    assert [o.memo for o in result.queued] == ["Fee"]
    fee = json.loads(review_queue.list_proposals(ws.connect())[0]["payload"])
    assert fee == {"date": "2026-04-28", "memo": "Fee", "lines": [{"account": "6100", "debit": "25.1"},
                                                                  {"account": "1000", "credit": "25.1"}]}
    assert result.rejected[0].problem_rows() == [("row 4", "More than 2 decimal places"),
                                                 ("row 5", "More than 2 decimal places")]
    assert any(w.startswith("row ") for w, _ in result.rejected[0].problem_rows())


def test_broken_excel_file_is_rejected_clearly(ws, tmp_path):
    bad = tmp_path / "bad.xlsx"
    bad.write_bytes(b"PK\x03\x04 not really a workbook")
    with pytest.raises(bulk_csv.BulkUploadError, match="Could not open the Excel file"):
        process_bulk_csv(ws, bad, "bad.xlsx", "RG")


def test_excel_upload_cannot_bypass_the_queue(ws, monkeypatch):
    forbid_decisions(monkeypatch)
    result = process_bulk_csv(ws, SAMPLES / "bulk_upload_test.xlsx", "t.xlsx", "RG")
    assert len(result.queued) == 2 and posted(ws) == 0
    assert {r["status"] for r in review_queue.list_proposals(ws.connect(), None)} == {"pending"}


# ================================================== 3. review summaries
def _row(conn, pid):
    return dict(review_queue.get_proposal(conn, pid))


def test_journal_entry_summary_is_plain_language(ws):
    pid = submit_journal_entry_proposal(ws, "journal-drafter", FEE, "Statement shows a 25.00 fee.",
                                        [{"tag": "S1", "document": "march.pdf", "locator": "p. 2",
                                          "excerpt": "Service fee 25.00"}])
    conn = ws.connect()
    from private_ledger.ui.queries import live_validation

    md = proposal_summary_md(_row(conn, pid), CHART, None, live_validation(ws, _row(conn, pid)))
    for text in ("Journal entry · pending", "AI agent **journal-drafter**", "Passes every check as of now",
                 "| [6100](#nav:account:6100) | Bank and merchant fees | 25.00 |", "| **Total** | | **25.00** | **25.00** | balanced |",
                 "#### Why", "Statement shows a 25.00 fee.", "📄 [march.pdf](#nav:docname:march.pdf), p. 2: \"Service fee 25.00\""):
        assert text in md, text
    assert "{" not in md and "\"lines\"" not in md


def test_invalid_and_decided_summaries(ws):
    conn = ws.connect()
    bad = review_queue.enqueue(conn, source="user:JD", kind="journal_entry",
                               payload={**FEE, "lines": [FEE["lines"][0], {"account": "1000", "credit": "20.00"}]})
    md = proposal_summary_md(_row(conn, bad), CHART)
    assert "Cannot be approved" in md and "not balanced" in md and "**JD** (entered by a person)" in md
    good = review_queue.enqueue(conn, source="user:bulk-upload", kind="journal_entry", payload=FEE)
    review_queue.approve(conn, good, "RG", "ok per statement")
    md = proposal_summary_md(_row(conn, good), CHART)
    assert "**Bulk Upload**" in md and "**Decision:** approved by RG" in md and "ok per statement" in md


def test_bank_match_summary_shows_both_sides(settings, tmp_path):
    from test_reconciliation import BOOKED, STATEMENT_CSV, post

    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=lambda m, s: "{}")
    ws = svc.workspaces.create("Recon Co")
    conn = ws.connect()
    for b in BOOKED:
        post(conn, *b)
    doc = tmp_path / "bank.csv"
    doc.write_text(STATEMENT_CSV)
    doc_id = svc.ingest(ws.id, [(doc, doc.name)])[0].document_id
    svc.reconcile(ws.id, doc_id, "1000")
    row = _row(conn, review_queue.list_proposals(conn)[2]["id"])
    line_id = json.loads(row["payload"])["journal_line_id"]
    ledger_line = dict(conn.execute(
        "SELECT l.entry_id, l.line_no, l.debit_cents, l.credit_cents, e.entry_date, e.memo FROM journal_lines l "
        "JOIN journal_entries e ON e.id = l.entry_id WHERE l.id = ?", (line_id,)).fetchone())
    md = proposal_summary_md(row, CHART, ledger_line)
    for text in ("Bank match · pending", "| Date | 2026-03-28 | 2026-03-28 |", "Monthly service fee",
                 "March bank service fee ([journal entry 3](#nav:entry:3), line 2)", "-25.00 (money out) | Credit 25.00",
                 "does not create or change any journal entry", "📒 Ledger: [journal entry \\#3](#nav:entry:3)", "📄 [bank.csv](#nav:docname:bank.csv), row 5"):
        assert text in md, text
    assert "{" not in md


# ================================================== 4. reconciliation report
def test_reconciliation_report_matches_the_run(settings, tmp_path):
    from test_reconciliation import BOOKED, STATEMENT_CSV, post

    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=lambda m, s: "{}")
    ws = svc.workspaces.create("Recon Co")
    conn = ws.connect()
    for b in BOOKED:
        post(conn, *b)
    doc = tmp_path / "march_bank.csv"
    doc.write_text(STATEMENT_CSV + "2026-03-31,=HYPERLINK(\"x\"),-1.00,1\n")
    doc_id = svc.ingest(ws.id, [(doc, doc.name)])[0].document_id
    result = svc.reconcile(ws.id, doc_id, "1000")
    review_queue.approve(conn, result.proposals[0]["proposal_id"], "RG")  # status shown at export time

    out = recon_report.export_report(ws, result, "RG", tmp_path / "downloads")
    saved = ws.root / "reports" / out.name
    assert saved.exists() and out.read_bytes() == saved.read_bytes()
    table = out.read_text(encoding="utf-8-sig").partition("\n\n")[2]   # after the identification block
    rows = list(csv.DictReader(io.StringIO(table)))
    meta = {r["Description"]: r["Status / reason"] for r in rows if r["Section"] == "Reconciliation summary"}
    assert meta["Client"] == "Recon Co" and meta["Statement"] == "march_bank.csv"
    assert meta["Cash account"] == "1000 Operating cash" and meta["Prepared by"] == "RG"
    assert meta["Matching run at (UTC)"] == result.run_at[:19].replace("T", " ") + " UTC"
    assert meta["Generated by"] == "Generated locally by Private Ledger AI" and "SHA-256" in meta["Integrity"]
    assert meta["Statement period"] == "2026-03-03 to 2026-03-31"
    body = [r for r in rows if r["Section"] != "Reconciliation summary" and not r["Description"].startswith("Total (")]
    sections = [r["Section"] for r in body]
    assert sections.count("Proposed match") == len(result.proposals) == 3
    assert sections.count("Statement exception") == len(result.exceptions) == 2
    assert sections.count("Outstanding ledger item") == len(result.outstanding) == 1
    totals = {r["Section"]: r["Amount"] for r in rows if r["Description"].startswith("Total (")}
    assert totals["Proposed match"] == "-675.00" and totals["Outstanding ledger item"] == "-300.00"
    matched = [r for r in rows if r["Section"] == "Proposed match" and not r["Description"].startswith("Total")]
    assert matched[0]["Status / reason"] == "match proposal approved"
    assert matched[1]["Status / reason"] == "match proposal pending"
    injected = next(r for r in rows if "HYPERLINK" in r["Description"])
    assert injected["Description"].startswith("'=")  # spreadsheet formula neutralised
    event = next(r for r in audit.recent(conn) if r["action"] == "reconciliation.report_saved")
    assert json.loads(event["details"])["sha256"] == hashlib.sha256(saved.read_bytes()).hexdigest()
    # A second run shows the earlier lines as matched / pending, in the tab and the report.
    again = svc.reconcile(ws.id, doc_id, "1000")
    assert {a["status"] for a in again.already} == {"matched", "pending review"}
    rows2 = list(csv.DictReader(io.StringIO(recon_report.render_csv(again, ws.name, {}).partition("\r\n\r\n")[2])))
    assert sum(r["Section"] == "Matched earlier / awaiting review" and not r["Description"].startswith("Total")
               for r in rows2) == 3


# ================================================== 5. period lock
def test_validator_rejects_locked_dates_only():
    assert validate_journal_entry(FEE, CHART, "2026-04-27").ok
    for lock in ("2026-04-28", "2026-12-31"):
        r = validate_journal_entry(FEE, CHART, lock)
        assert not r.ok and [e["code"] for e in r.errors] == ["period_locked"]
        assert f"locked through {lock}" in r.errors[0]["message"]
    assert validate_journal_entry(FEE, CHART).ok  # no lock: unchanged behaviour


def test_setting_the_lock_is_named_reasoned_and_audited(ws):
    conn = ws.connect()
    with pytest.raises(period.PeriodLockError):
        period.set_period_lock(conn, "2026-03-31", "")
    assert period.set_period_lock(conn, "2026-03-31", "RG") == "2026-03-31"
    assert period.set_period_lock(conn, "2026-04-30", "RG") == "2026-04-30"   # moving later: no reason needed
    with pytest.raises(period.PeriodLockError, match="reason"):
        period.set_period_lock(conn, "2026-03-31", "RG")
    with pytest.raises(period.PeriodLockError, match="reason"):
        period.set_period_lock(conn, None, "RG")
    period.set_period_lock(conn, None, "RG", "Reopen April for an audit adjustment")
    assert period.get_period_lock(conn) is None
    changes = [json.loads(r["details"]) for r in audit.recent(conn) if r["action"] == "period_lock.changed"]
    assert [(c["from"], c["to"], c["loosened"]) for c in reversed(changes)] == [
        (None, "2026-03-31", False), ("2026-03-31", "2026-04-30", False), ("2026-04-30", None, True)]
    assert audit.verify_chain(conn).ok


def test_locked_period_blocks_queue_and_approval_but_later_dates_work(ws):
    conn = ws.connect()
    early = review_queue.enqueue(conn, source="user:JD", kind="journal_entry", payload=FEE)  # queued before the lock
    period.set_period_lock(conn, "2026-04-30", "RG")
    d = review_queue.approve(conn, early, "RG")
    assert d.status == "pending" and "locked through 2026-04-30" in d.validation.errors[0]["message"]
    late = review_queue.enqueue(conn, source="user:JD", kind="journal_entry", payload={**FEE, "date": "2026-05-01"})
    assert json.loads(review_queue.get_proposal(conn, late)["validation"])["ok"]
    assert review_queue.approve(conn, late, "RG").status == "approved"
    assert posted(ws) == 1


def test_database_trigger_enforces_the_lock(ws):
    conn = ws.connect()
    pid = review_queue.enqueue(conn, source="user:JD", kind="journal_entry", payload={**FEE, "date": "2026-05-02"})
    period.set_period_lock(conn, "2026-04-30", "RG")
    with pytest.raises(sqlite3.IntegrityError, match="locked period"):
        conn.execute("INSERT INTO journal_entries (proposal_id, entry_date, status) VALUES (?, '2026-04-15', 'staging')",
                     (pid,))
    # Staged after the lock, then back-dated before posting: refused.
    conn.execute("INSERT INTO journal_entries (proposal_id, entry_date, status) VALUES (?, '2026-05-02', 'staging')",
                 (pid,))
    eid = conn.execute("SELECT max(id) FROM journal_entries").fetchone()[0]
    with pytest.raises(sqlite3.IntegrityError, match="locked period"):
        conn.execute("UPDATE journal_entries SET entry_date = '2026-04-01' WHERE id = ?", (eid,))


def test_every_entry_path_respects_the_lock(settings, ws, tmp_path):
    conn = ws.connect()
    period.set_period_lock(conn, "2026-04-30", "RG")
    # form / quick entry
    res = common.submit_user_entry(ws, "user:JD", FEE, "form")
    assert not res.queued and res.errors[0]["code"] == "period_locked"
    # bulk upload
    result = process_bulk_csv(ws, bulk_csv.TEMPLATE_PATH, "t.csv", "RG")
    assert result.queued == [] and all("locked through" in p for o in result.rejected for _, p in o.problem_rows())
    # journal-drafter agent
    from test_journal_drafter import GOOD_REPLY, ScriptedLLM, STATEMENT_PAGES
    from conftest import make_pdf

    llm = ScriptedLLM(GOOD_REPLY, GOOD_REPLY)
    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=llm)
    pdf = make_pdf(tmp_path / "s.pdf", STATEMENT_PAGES)
    svc.ingest(ws.id, [(pdf, pdf.name)])
    period.set_period_lock(conn, "2026-03-31", "RG", "move lock back to March for this test")
    out = svc.draft_entry(ws.id, "Record the March monthly service fee from the bank statement")
    assert out.status == "declined" and "period_locked" in {e["code"] for e in out.errors}
    assert review_queue.list_proposals(conn, None) == [] and posted(ws) == 0
