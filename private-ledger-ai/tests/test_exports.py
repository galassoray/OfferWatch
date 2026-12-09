"""Trial balance by date/period, Excel-safe CSVs, the PDF workpaper, and audited exports.

Every export is read-only with respect to the ledger, is saved in the client's folder first, and
writes one audit event carrying the SHA-256 of the saved file.
"""

import csv
import hashlib
import io
import json

import pytest
from pypdf import PdfReader

from private_ledger.agents.reconciliation_matcher import ReconResult
from private_ledger.controls import audit, chart, period, review_queue
from private_ledger.reports import journal as journal_report
from private_ledger.reports import reconciliation as recon_report
from private_ledger.reports import trial_balance as tb_report
from private_ledger.reports.exports import csv_text, plain_amount, safe_cell
from private_ledger.ui import queries as q


def post(conn, day, memo, lines):
    payload = {"date": day, "memo": memo, "lines": [{"account": a, **({"debit": d} if d else {"credit": c})}
                                                    for a, d, c in lines]}
    review_queue.approve(conn, review_queue.enqueue(conn, source="user:JD", kind="journal_entry", payload=payload), "RG")


@pytest.fixture
def ws(services):
    w = services.workspaces.create("Acme Plumbing")
    conn = w.connect()
    post(conn, "2026-01-15", "January rent", [("6200", "1000.00", None), ("1000", None, "1000.00")])
    post(conn, "2026-02-10", "Invoice 7 paid", [("1000", "2500.00", None), ("4000", None, "2500.00")])
    post(conn, "2026-03-05", "Bank fee", [("6100", "25.00", None), ("1000", None, "25.00")])
    return w


def snapshot(conn):
    return [conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in ("journal_entries", "journal_lines", "proposals", "bank_matches")]


def saved_event(conn, action):
    row = conn.execute("SELECT * FROM audit_log WHERE action = ? ORDER BY seq DESC LIMIT 1", (action,)).fetchone()
    return row, json.loads(row["details"])


# ----------------------------------------------------------- trial balance
def test_balances_as_of_a_date_and_activity_for_a_period(ws):
    all_dates = q.trial_balance(ws)
    assert {ln["code"]: (ln["debit_cents"], ln["credit_cents"]) for ln in all_dates.lines} == {
        "1000": (147500, 0), "4000": (0, 250000), "6100": (2500, 0), "6200": (100000, 0)}
    assert all_dates.balanced and all_dates.total_debit == 250000

    feb = q.trial_balance(ws, None, "2026-02-28")                     # balances as of Feb 28
    assert {ln["code"] for ln in feb.lines} == {"1000", "4000", "6200"} and feb.basis == "Balances as of 2026-02-28"
    assert next(ln for ln in feb.lines if ln["code"] == "1000")["debit_cents"] == 150000

    march = q.trial_balance(ws, "2026-03-01", "2026-03-31")           # activity of March only
    assert {ln["code"]: (ln["debit_cents"], ln["credit_cents"]) for ln in march.lines} == {
        "1000": (0, 2500), "6100": (2500, 0)}
    assert march.basis.startswith("Period activity from 2026-03-01") and march.balanced

    rows = q.trial_balance_rows(ws, "2026-03-01", "2026-03-31")
    assert rows == [["1000", "Operating cash", "asset", "", "25.00"], ["6100", "Bank and merchant fees", "expense",
                                                                         "25.00", ""], ["", "Total", "", "25.00", "25.00"]]
    assert q.trial_balance_rows(ws, "2027-01-01", "2027-12-31") == []


def test_period_lock_is_stated_on_the_trial_balance(ws):
    assert "No period lock" in q.trial_balance(ws, None, "2026-01-31").lock_status
    period.set_period_lock(ws.connect(), "2026-02-28", "RG", "February closed")
    closed = q.trial_balance(ws, None, "2026-01-31")
    assert closed.final and closed.lock_status.startswith("Final") and "2026-02-28" in closed.lock_status
    open_ = q.trial_balance(ws, None, "2026-03-31")
    assert not open_.final and "still open" in open_.lock_status


def test_trial_balance_is_read_only(ws):
    conn = ws.connect()
    before, events = snapshot(conn), audit.verify_chain(conn).events
    q.trial_balance(ws, "2026-01-01", "2026-12-31"), q.trial_balance_rows(ws)
    assert snapshot(conn) == before and audit.verify_chain(conn).events == events


def test_period_presets():
    assert q.period_range("As of today", "2026-12-06") == (None, "2026-12-06")
    assert q.period_range("End of last month", "2026-03-15") == (None, "2026-02-28")
    assert q.period_range("Last month", "2026-01-10") == ("2025-12-01", "2025-12-31")
    assert q.period_range("This quarter", "2026-08-20") == ("2026-07-01", "2026-08-20")
    assert q.period_range("Year to date", "2026-12-06") == ("2026-01-01", "2026-12-06")
    assert q.period_range("Last year", "2026-12-06") == ("2025-01-01", "2025-12-31")
    assert q.period_range("All dates", "2026-12-06") == (None, None)


def test_trial_balance_export_is_audited_with_checksum(ws, tmp_path):
    conn = ws.connect()
    before = snapshot(conn)
    tb = q.trial_balance(ws, None, "2026-03-31")
    out = tb_report.export_csv(ws, tb, "RG", tmp_path / "dl", audit.utc_now())
    assert snapshot(conn) == before                                    # nothing in the ledger changed
    raw = out.saved.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf") and b"\r\n" in raw and out.download.read_bytes() == raw
    event, details = saved_event(conn, "trial_balance.exported")
    assert event["actor"] == "RG" and event["target"] == f"report:{out.saved.name}" and event["seq"] == out.audit_seq
    assert details["sha256"] == hashlib.sha256(raw).hexdigest() == out.sha256
    assert details["balanced"] and details["total_debit_cents"] == 250000 and details["date_to"] == "2026-03-31"
    rows = list(csv.reader(io.StringIO(raw.decode("utf-8-sig"))))
    header = rows.index(tb_report.COLUMNS)
    assert rows[header + 1] == ["1000", "Operating cash", "asset", "1475.00", ""]
    assert rows[-1] == ["", "Total", "", "2500.00", "2500.00"]
    assert audit.verify_chain(conn).ok


# ---------------------------------------------------------------- CSV safety
@pytest.mark.parametrize("value, expected", [
    ("=HYPERLINK(\"http://x\")", "'=HYPERLINK(\"http://x\")"), ("+1 555 0100", "'+1 555 0100"), ("@SUM(A1)", "'@SUM(A1)"),
    ("-2+3", "'-2+3"), ("\tcmd", "'\tcmd"), ("\rcmd", "'\rcmd"), ("-25.00", "-25.00"), ("-1,250.00", "-1,250.00"),
    ("Rent", "Rent"), (None, ""), (12, "12"),
])
def test_safe_cell_neutralises_formulas_but_keeps_numbers(value, expected):
    assert safe_cell(value) == expected


def test_plain_amounts_and_quoting():
    assert [plain_amount(c) for c in (123456, -2500, 0, 5)] == ["1234.56", "-25.00", "0.00", "0.05"]
    assert plain_amount(0, blank_zero=True) == "" and plain_amount(None) == ""
    assert csv_text([["a,b", 'say "hi"', "line\nbreak"]]) == '"a,b","say ""hi""","line\nbreak"\r\n'


def test_hostile_names_and_memos_are_neutralised_in_every_csv(ws, tmp_path):
    conn = ws.connect()
    chart.import_chart(conn, [chart.ChartRow("row 2", "6900", "=cmd|' /C calc'!A0", "expense", "")], "RG", "f", "s")
    post(conn, "2026-03-20", "@SUM(1+1)", [("6900", "10.00", None), ("1000", None, "10.00")])
    tb_text = tb_report.export_csv(ws, q.trial_balance(ws), "RG", tmp_path / "a", audit.utc_now()).saved.read_text(
        encoding="utf-8-sig")
    j_path, _ = journal_report.export_journal(ws, q.posted_journal(ws), "RG", tmp_path / "b")
    j_text = j_path.read_text(encoding="utf-8-sig")
    for text in (tb_text, j_text):
        cells = [c for row in csv.reader(io.StringIO(text)) for c in row]
        assert not any(c[:1] in "=+@" for c in cells if c), [c for c in cells if c[:1] in "=+@"]
        assert "'=cmd|' /C calc'!A0" in cells
    assert "'@SUM(1+1)" in j_text


# --------------------------------------------------------------- PDF workpaper
def _result(**kw):
    base = dict(status="completed", message="", account="1000", document_name="march.csv", run_at="2026-04-02T10:00:00Z",
                period_start="2026-03-01", period_end="2026-03-31", statement_opening_cents=500000,
                statement_closing_cents=617500, book_balance_cents=617500, completeness="CSV statement: every row "
                "was read deterministically.", statement_lines=3,
                proposals=[{"proposal_id": 1, "date": "2026-03-05", "description": "Mobile deposit — two checks",
                            "amount": "1,500.00", "journal_entry_id": 4, "journal_entry_ids": [4, 5],
                            "split": "1 statement line = 2 ledger lines"},
                           {"proposal_id": 2, "date": "2026-03-20", "description": "Monthly service fee",
                            "amount": "-25.00", "journal_entry_id": 6}])
    base.update(kw)
    return ReconResult(**base)


def _pdf_text(data: bytes) -> tuple[int, str]:
    reader = PdfReader(io.BytesIO(data))
    return len(reader.pages), "\n".join(p.extract_text() for p in reader.pages)


def test_pdf_workpaper_content_and_audit(ws, tmp_path):
    conn = ws.connect()
    before = snapshot(conn)
    out = recon_report.export_pdf(ws, _result(), "RG", tmp_path / "dl")
    data = out.saved.read_bytes()
    assert data.startswith(b"%PDF-") and out.download.read_bytes() == data and out.saved.suffix == ".pdf"
    pages, text = _pdf_text(data)
    assert pages == 1
    for needle in ("Bank reconciliation", "Acme Plumbing", "RECONCILED", "Adjusted bank balance", "6,175.00",
                   "Mobile deposit - two checks", "split", "entries 4, 5", "Sign-off", "Reviewed by", "Page 1 of 1"):
        assert needle in text, needle
    event, details = saved_event(conn, "reconciliation.report_saved")
    assert details["format"] == "pdf" and details["sha256"] == hashlib.sha256(data).hexdigest()
    assert details["matches"] == 2 and details["split_matches"] == 1 and details["status"] == "reconciled"
    assert snapshot(conn) == before and audit.verify_chain(conn).ok


def test_pdf_stays_within_two_pages_and_says_what_was_cut(ws, tmp_path):
    many = [{"proposal_id": i, "date": "2026-03-10", "description": f"Card purchase {i} " + "x" * 80,
             "amount": "-10.00", "journal_entry_id": i} for i in range(1, 61)]
    exc = [{"date": "2026-03-11", "description": f"Unknown {i}", "amount": "-1.00", "reason": "no posted cash entry",
            "document": "march.csv", "locator": f"row {i}"} for i in range(40)]
    outs = [{"journal_entry_id": i, "date": "2026-03-12", "memo": f"Check {i}", "amount": "-5.00"} for i in range(30)]
    r = _result(proposals=many, exceptions=exc, outstanding=outs, statement_closing_cents=None)
    pages, text = _pdf_text(recon_report.export_pdf(ws, r, "RG", tmp_path).saved.read_bytes())
    assert pages <= 2
    assert "and 42 more line(s)" in text and "and 26 more line(s)" in text and "and 20 more line(s)" in text
    assert "STATEMENT BALANCE NOT AVAILABLE" in text and "Sign-off" in text


def test_csv_workpaper_is_audited_with_format_and_checksum(ws, tmp_path):
    conn = ws.connect()
    path = recon_report.export_report(ws, _result(), "RG", tmp_path)
    event, details = saved_event(conn, "reconciliation.report_saved")
    saved = ws.root / "reports" / path.name
    assert details["format"] == "csv" and details["sha256"] == hashlib.sha256(saved.read_bytes()).hexdigest()
    text = saved.read_text(encoding="utf-8-sig")
    assert "split match proposal approved (1 statement line = 2 ledger lines)" in text   # proposal #1 is approved
    assert "journal entries #4, #5" in text and "2 proposed matches (1 split" in text
