"""Workpaper reconciliation summary: statement balance, book balance, adjusted balances, difference.
Matching itself is unchanged (covered by test_reconciliation.py)."""

import csv
import io

import pytest

from conftest import FakeChat, FakeEmbedder, make_pdf
from private_ledger.agents.reconciliation_matcher import ReconResult
from private_ledger.controls import review_queue
from private_ledger.reports.reconciliation import reconciliation_summary, render_csv
from private_ledger.services import Services
from test_reconciliation import BOOKED, STATEMENT_CSV, ScriptedLLM, post


@pytest.fixture
def run(settings, tmp_path):
    def _run(statement=STATEMENT_CSV, booked=BOOKED, name="bank.csv", llm=None):
        svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=llm or (lambda m, s: "{}"))
        ws = svc.workspaces.create(f"Co {len(svc.workspaces.list())}")
        conn = ws.connect()
        for b in booked:
            post(conn, *b)
        if name.endswith(".pdf"):
            doc = make_pdf(tmp_path / name, statement)
        else:
            doc = tmp_path / name
            doc.write_text(statement)
        doc_id = svc.ingest(ws.id, [(doc, doc.name)])[0].document_id
        return svc.reconcile(ws.id, doc_id, "1000")
    return _run


def test_csv_balances_and_unexplained_difference(run):
    r = run()
    assert (r.statement_opening_cents, r.statement_closing_cents) == (500000, 432555)
    assert (r.period_start, r.period_end) == ("2026-03-03", "2026-03-31")
    assert "Opening balance + transactions = closing balance" in r.completeness
    s = reconciliation_summary(r)
    assert s["book"] == -97500                       # -1250 + 600 - 25 - 300, as of 2026-03-31
    assert s["outstanding_total"] == -30000          # check 1043 not yet on the statement
    assert s["exceptions_total"] == 55               # interest earned not yet booked
    assert s["adjusted_bank"] == 432555 - 30000 and s["adjusted_book"] == -97500 + 55
    assert s["difference"] == 500000 and s["status"] == "difference"   # the opening balance was never booked


def test_reconciles_to_zero_once_the_opening_balance_is_booked(run):
    opening = ("2026-02-28", "Opening balance", [("1000", "5000.00", None), ("3000", None, "5000.00")])
    s = reconciliation_summary(run(booked=[opening, *BOOKED]))
    assert s["difference"] == 0 and s["status"] == "reconciled"


def test_newest_first_export_gives_the_same_balances(run):
    header, *rows = STATEMENT_CSV.strip().splitlines()
    reversed_csv = "\n".join([header, *reversed(rows)]) + "\n"
    r = run(statement=reversed_csv)
    assert (r.statement_opening_cents, r.statement_closing_cents) == (500000, 432555)


def test_no_balance_column_means_no_difference_claimed(run):
    plain = "Date,Description,Amount\n2026-03-28,Monthly service fee,-25.00\n"
    s = reconciliation_summary(run(statement=plain))
    assert s["statement_closing"] is None and s["difference"] is None and s["status"] == "no_statement_balance"


def test_pdf_balances_come_from_verified_text(run):
    pages = ["Opening balance 5,000.00\n03/03 ACH Payroll Gusto -1,250.00", "Closing balance 3,750.00"]
    reply = {"lines": [{"date": "2026-03-03", "description": "ACH Payroll Gusto", "amount": "-1,250.00", "source": "S1"},
                       {"date": "2026-03-04", "description": "Invented", "amount": "-9.99", "source": "S1"}],
             "opening_balance": "5,000.00", "closing_balance": "3,750.00"}
    r = run(statement=pages, name="s.pdf", llm=ScriptedLLM(reply))
    assert (r.statement_opening_cents, r.statement_closing_cents) == (500000, 375000)
    s = reconciliation_summary(r)
    assert s["unverified"] == 1 and s["exceptions_total"] == 0   # the invented line is excluded from totals


def test_csv_report_leads_with_the_summary(run):
    r = run()
    text = render_csv(r, "Co", {}, "RG", "Operating cash")
    head, _, table = text.partition("\r\n\r\n")                    # identification block, blank row, the table
    assert head.startswith("Bank reconciliation workpaper") and "Period,2026-03-03 to 2026-03-31" in head
    rows = list(csv.DictReader(io.StringIO(table)))
    summary = {x["Description"]: x["Status / reason"] for x in rows if x["Section"] == "Reconciliation summary"}
    assert rows[0]["Section"] == "Reconciliation summary"
    assert summary["Statement closing balance"] == "4,325.55"
    assert summary["Adjusted bank balance"] == "4,025.55"
    assert summary["Book balance at period end"] == "-975.00"
    assert summary["Adjusted book balance"] == "-974.45"
    assert summary["Unexplained difference"] == "5,000.00"
    assert summary["Status"].startswith("Not reconciled: unexplained difference of 5,000.00")
    assert summary["Statement period"] == "2026-03-03 to 2026-03-31"
    assert summary["Cash account"] == "1000 Operating cash" and summary["Prepared by"] == "RG"


def test_summary_is_pure():
    r = ReconResult("completed", "", proposals=[], exceptions=[{"amount": "-25.00", "reason": "no match"}],
                    outstanding=[{"amount": "-300.00"}], book_balance_cents=10000, statement_closing_cents=12500)
    s = reconciliation_summary(r)
    assert (s["adjusted_bank"], s["adjusted_book"], s["difference"]) == (12500 - 30000, 10000 - 2500, -25000)
