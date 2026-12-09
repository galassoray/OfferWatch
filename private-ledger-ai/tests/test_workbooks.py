"""The Excel exports look like a bookkeeper's workpapers: a header block set apart from the data, bold
section bars, real numbers in the accounting format, real dates, bold totals, frozen column headers,
readable widths, technical details kept at the bottom, and nothing Excel would run as a formula.

Built from the practice client, so every major export is checked on real figures."""

import re
from datetime import date, datetime

import pytest
from conftest import FakeChat, FakeEmbedder, workbook_text
from openpyxl import load_workbook
from openpyxl.utils import get_column_letter
from test_automation import RouterLLM

from private_ledger import practice
from private_ledger.agents import month_end
from private_ledger.controls import audit, review_queue
from private_ledger.reports import journal as journal_report
from private_ledger.reports import month_end as month_end_report
from private_ledger.reports import reconciliation as recon_report
from private_ledger.reports import trial_balance as tb_report
from private_ledger.reports.workbook import (
    AMOUNT_FORMAT,
    NAVY,
    Col,
    Report,
    Sheet,
    Table,
    render_xlsx,
)
from private_ledger.services import Services
from private_ledger.ui import queries as q

HEADER_LABELS = ["Client", "Period", "Prepared by", "Generated at"]


@pytest.fixture(scope="module")
def files(tmp_path_factory):
    from private_ledger.config import Settings
    settings = Settings(data_dir=tmp_path_factory.mktemp("data"), chunk_size=400, chunk_overlap=50)
    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=RouterLLM())
    ws = svc.workspace(practice.create_practice_workspace(svc, "RG").client_id)
    conn = ws.connect()
    review_queue.approve_batch(conn, [p["id"] for p in review_queue.list_proposals(conn)], "RG")
    doc = conn.execute("SELECT id FROM documents").fetchone()["id"]
    conn.close()
    recon = svc.reconcile(ws.id, doc, "1000")
    out = tmp_path_factory.mktemp("out")
    now = audit.utc_now()
    pack = svc.prepare_month_end_pack(ws.id, "2026-03")
    period = svc.prepare_period_close(ws.id, "2026-03-01", "2026-03-31")
    return {
        "recon": recon_report.export_workbook(ws, recon, "RG", out).saved,
        "tb": tb_report.export_workbook(ws, q.trial_balance(ws, None, "2026-03-31"), "RG", out, now).saved,
        "journal": journal_report.export_workbook(ws, q.posted_journal(ws), "RG", out)[0],
        "checklist": month_end_report.export_workbook(ws, month_end.build_checklist(ws, "2026-03"), "RG", out,
                                                      now).saved,
        "pack": pack.export.saved,
        "period": period.export.saved,
    }


def section_bars(sheet) -> list[str]:
    """Titles of the navy section bars (bold white text on the dark fill)."""
    return [r[0].value for r in sheet.iter_rows() if r[0].value and r[0].fill.fgColor.rgb.endswith(NAVY)]


def header_row(sheet, first: str) -> int:
    return next(r[0].row for r in sheet.iter_rows() if r[0].value == first and r[0].font.b and r[0].row > 8)


@pytest.mark.parametrize("name,title", [("recon", "Bank reconciliation workpaper"), ("tb", "Trial balance"),
                                        ("journal", "Posted journal"), ("checklist", "Month-end checklist"),
                                        ("pack", "Month-end preparation pack"), ("period", "Period close package")])
def test_every_export_opens_with_a_separate_header_block(files, name, title):
    path = files[name]
    assert path.suffix == ".xlsx"
    wb = load_workbook(path)
    for sheet in wb:
        assert sheet["A1"].value == title and sheet["A1"].font.b and sheet["A1"].font.sz >= 14
        labels = [sheet.cell(r, 1).value for r in range(2, 12)]
        assert labels[:4] == HEADER_LABELS and "Status" in labels
        status_row = labels.index("Status") + 2
        assert sheet.cell(status_row, 2).value and sheet.cell(status_row, 2).font.b
        assert sheet.cell(status_row, 1).border.bottom.style == "medium"     # the block ends with a rule
        assert all(sheet.cell(status_row + 1, c).value is None for c in range(1, 6))   # then one blank row
        assert sheet.cell(status_row + 2, 1).value                            # then the first section
        assert sheet.sheet_view.showGridLines is False
        assert sheet.oddFooter.right.text == "Page &P of &N"
    first = wb.worksheets[0]
    assert section_bars(first) and all(first.cell(r, 1).font.b for r in range(1, 2))


def test_section_bars_are_bold_and_name_each_part(files):
    recon = load_workbook(files["recon"]).worksheets[0]
    bars = section_bars(recon)
    assert bars == ["Reconciliation summary", "Proposed matches",
                    "Statement exceptions (on the statement, not in the books)",
                    "Outstanding items (in the books, not on the statement)", "Matched earlier or awaiting review",
                    "Notes", "Sign-off"]
    for row in recon.iter_rows():
        if row[0].value in bars:
            assert row[0].font.b and row[0].font.color.rgb.endswith("FFFFFF")
    pack = load_workbook(files["pack"])
    assert pack.sheetnames == ["Summary", "Review order", "Decisions", "Checklist", "Unmatched lines"]
    assert section_bars(pack["Summary"])[:4] == ["Summary", "Close readiness", "Suggested next actions",
                                                 "Open items"]
    assert any(b.startswith("Cash position") for b in section_bars(pack["Summary"]))
    assert section_bars(pack["Decisions"]) == ["Blockers: decide these before the period closes",
                                               "Nice to have: informational, the period can close without them"]
    period = load_workbook(files["period"])
    assert period.sheetnames == ["Summary", "Review order", "Decisions", "Documents", "Checklists"]
    assert section_bars(period["Documents"]) == ["Documents", "Bank statements"]


def test_amounts_are_numbers_in_the_accounting_format_and_dates_are_dates(files):
    recon = load_workbook(files["recon"]).worksheets[0]
    top = header_row(recon, "Date")
    assert [recon.cell(top, c).value for c in range(1, 4)] == ["Date", "Statement description", "Amount"]
    first = recon.cell(top + 1, 1)
    assert isinstance(first.value, datetime) and first.value.date() == date(2026, 3, 1)
    assert first.number_format == "yyyy-mm-dd"
    amount = recon.cell(top + 1, 3)
    assert amount.value == 10000.0 and amount.number_format == AMOUNT_FORMAT and amount.data_type == "n"
    negative = recon.cell(top + 2, 3)
    assert negative.value == -2000.0                                 # shown as (2,000.00) by the format
    summary = {r[0].value: r[2].value for r in recon.iter_rows() if r[0].value and r[2].value is not None}
    assert summary["Statement closing balance"] == 9676.25 and summary["Adjusted bank balance"] == 9226.25
    assert summary["Adjusted book balance"] == 9226.25
    # nowhere an amount stored as text, with quotes, or with a leading apostrophe
    money_text = re.compile(r"\(?-?[\d,]+\.\d{2}\)?")
    for path in files.values():
        for sheet in load_workbook(path):
            for row in sheet.iter_rows():
                for c in row:
                    if isinstance(c.value, str):
                        assert not money_text.fullmatch(c.value.strip()), (path.name, c.coordinate, c.value)
                        assert not c.value.startswith(("'", '"')) and not c.quotePrefix
                    elif isinstance(c.value, (int, float)) and c.number_format == AMOUNT_FORMAT:
                        assert c.data_type == "n"


def test_totals_are_bold_with_a_double_rule_and_add_up(files):
    tb = load_workbook(files["tb"]).worksheets[0]
    rows = {r[1].value or r[0].value: r for r in tb.iter_rows() if (r[1].value or r[0].value)}
    total = rows["Total"]
    assert total[0].font.b and total[3].font.b and total[3].border.bottom.style == "double"
    assert total[3].value == total[4].value == 12000.0
    assert rows["Total assets"][3].value == 9225.0 and rows["Total assets"][3].font.b   # subtotals, in bold
    assert rows["Total expenses"][3].value == 2775.0
    journal = load_workbook(files["journal"]).worksheets[0]
    last = next(r for r in journal.iter_rows() if r[0].value == "Total")
    assert last[6].value == last[7].value == 14775.0 and last[6].font.b
    recon = load_workbook(files["recon"]).worksheets[0]
    matches = next(r for r in recon.iter_rows() if r[0].value == "Total proposed matches")
    assert matches[2].value == 9675.0 and matches[2].font.b


def test_column_headers_are_frozen_and_widths_fit_the_screen(files):
    for name in ("tb", "journal", "checklist"):
        sheet = load_workbook(files[name]).worksheets[0]
        frozen = int(sheet.freeze_panes[1:])
        assert sheet.cell(frozen - 1, 1).font.b and sheet.cell(frozen - 1, 1).fill.fgColor.rgb.endswith("DCE6F2")
        assert sheet.print_title_rows
    journal = load_workbook(files["journal"]).worksheets[0]
    assert journal.auto_filter.ref                                   # filter buttons on the journal
    for path in files.values():
        for sheet in load_workbook(path):
            widths = [sheet.column_dimensions[get_column_letter(i)].width for i in range(1, sheet.max_column + 1)]
            assert all(6 <= w <= 72 for w in widths), (path.name, sheet.title, widths)
            assert sum(widths) <= 180, (path.name, sheet.title, sum(widths))   # no sideways scrolling at 100%


def test_technical_details_are_at_the_bottom_and_shorthand_is_gone(files):
    for name, path in files.items():
        text = workbook_text(path)
        first_sheet = text.split("\n== ")[0]
        about = first_sheet.rindex("About this file")
        assert "Audit checkpoint" in first_sheet[about:] and "Generated locally by Private Ledger AI" in first_sheet[about:]
        assert "Audit checkpoint" not in first_sheet[:about] and "SHA-256" not in first_sheet[:about]
        for shorthand in ("proposal_id", "journal_entry_id", "bank_match_group", "user:", "agent:", "None,"):
            assert shorthand not in text, (name, shorthand)
    pack = workbook_text(files["pack"])
    assert "Where to fix it" in pack and ",Review Queue," in pack and ",recon," not in pack


def test_text_that_looks_like_a_formula_is_stored_as_text():
    report = Report("Test", "=HYPERLINK(\"x\")", "2026-03", "RG", "2026-03-31 00:00:00 UTC", "Fine", sheets=[
        Sheet("Data", [Table("Rows", [Col("Memo", "text"), Col("Amount", "amount")],
                             [["=1+2", "-12.50"], ["+cmd|' /C calc'!A0", "1,234.56"], ["@SUM(A1)", ""]],
                             total="Total")])])
    import io
    sheet = load_workbook(io.BytesIO(render_xlsx(report))).worksheets[0]
    cells = [c for row in sheet.iter_rows() for c in row if isinstance(c.value, str) and c.value[:1] in "=+@"]
    assert len(cells) == 4 and all(c.data_type == "s" for c in cells)     # stored as text, never evaluated
    amounts = [c.value for row in sheet.iter_rows() for c in row if isinstance(c.value, float)]
    assert amounts == [-12.5, 1234.56, 1222.06]
