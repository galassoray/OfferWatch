"""Every export reaches the person as a real file: written into Downloads under a readable name, non-empty,
with the expected content (Excel: a header block with client, period, preparer, time and status, then the
data with real numbers; PDF: running header with client, period and time on every page, a plain-language summary, page numbers).
Also: the delivery rules (never overwrite, plain errors, Open / Show in folder only for files we saved)
and the installed window's size memory."""

import io
import re
import zipfile
from datetime import date
from pathlib import Path

import pytest
from pypdf import PdfReader

from conftest import FakeChat, FakeEmbedder, workbook_text
from test_automation import RouterLLM
from private_ledger import backup, practice
from private_ledger.agents import month_end
from private_ledger.controls import audit, review_queue
from private_ledger.reports import journal as journal_report
from private_ledger.reports import month_end as month_end_report
from private_ledger.reports import reconciliation as recon_report
from private_ledger.reports import trial_balance as tb_report
from private_ledger.services import Services
from private_ledger.ui import delivery
from private_ledger.ui import queries as q

TODAY = date.today().isoformat()
STAMP = re.compile(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}(:\d{2})? UTC")


@pytest.fixture
def downloads(tmp_path, monkeypatch):
    folder = tmp_path / "Downloads"
    monkeypatch.setenv("PLA_DOWNLOADS_DIR", str(folder))
    monkeypatch.setenv("PLA_DELIVERY", "downloads")
    return folder


@pytest.fixture(scope="module")
def books(tmp_path_factory):
    """A practice client with its entries approved and its March statement reconciled."""
    from private_ledger.config import Settings
    settings = Settings(data_dir=tmp_path_factory.mktemp("data"), chunk_size=400, chunk_overlap=50)
    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=RouterLLM())
    ws = svc.workspace(practice.create_practice_workspace(svc, "RG").client_id)
    conn = ws.connect()
    review_queue.approve_batch(conn, [p["id"] for p in review_queue.list_proposals(conn)], "RG")
    doc = conn.execute("SELECT id FROM documents").fetchone()["id"]
    recon = svc.reconcile(ws.id, doc, "1000")
    return svc, ws, recon, tmp_path_factory.mktemp("offered")


def delivered(src, client, title, suffix):
    d = delivery.save_copy(src, client, title)
    assert d.path.parent == Path(delivery.downloads_dir())
    assert d.path.name == f"{client} - {title} - {TODAY}{suffix}"
    assert d.path.stat().st_size > 0 and d.path.read_bytes() == Path(src).read_bytes()
    return d.path


# ------------------------------------------------------------------ each export type, end to end
def xlsx_parts(path: Path):
    """(workbook, header block as a dict, the first sheet). The header block is the light band at the top."""
    from openpyxl import load_workbook
    assert path.read_bytes()[:2] == b"PK", "a real Excel workbook"
    wb = load_workbook(path)
    sheet = wb.worksheets[0]
    meta = {}
    for r in range(2, 20):
        label, value = sheet.cell(r, 1).value, sheet.cell(r, 2).value
        if label is None:
            break
        meta[label] = value
    return wb, meta, sheet


def assert_meta(meta: dict, client: str, period_like: str = ""):
    assert meta["Client"] == client
    assert meta["Period"] and (period_like in meta["Period"])
    assert STAMP.fullmatch(meta["Generated at"]) and meta["Prepared by"] and meta["Status"]


def test_posted_journal_xlsx(books, downloads):
    svc, ws, _, offered = books
    src, _ = journal_report.export_workbook(ws, q.posted_journal(ws), "RG", offered)
    path = delivered(src, ws.name, "Posted journal", ".xlsx")
    _, meta, sheet = xlsx_parts(path)
    assert_meta(meta, ws.name, "every posted entry")
    text = workbook_text(path)
    assert "Entry #,Date,Memo,Line,Account,Account name,Debit,Credit" in text and "Generated locally" in text
    debits = [c for c in sheet["G"] if isinstance(c.value, (int, float))]
    assert len(debits) > 5 and all(c.data_type == "n" for c in debits)   # amounts are numbers, not text


def test_trial_balance_xlsx(books, downloads):
    svc, ws, _, offered = books
    out = tb_report.export_workbook(ws, q.trial_balance(ws, None, "2026-03-31"), "RG", offered, audit.utc_now())
    path = delivered(out.download, ws.name, "Trial balance", ".xlsx")
    _, meta, sheet = xlsx_parts(path)
    assert_meta(meta, ws.name, "2026-03-31")
    total = next(r for r in sheet.iter_rows() if r[0].value == "Total")
    assert total[3].value == total[4].value and total[3].font.b


def test_month_end_checklist_xlsx(books, downloads):
    svc, ws, _, offered = books
    out = month_end_report.export_workbook(ws, month_end.build_checklist(ws, "2026-03"), "RG", offered,
                                           audit.utc_now())
    path = delivered(out.download, ws.name, "Month-end checklist", ".xlsx")
    _, meta, _ = xlsx_parts(path)
    assert_meta(meta, ws.name, "2026-03")
    assert "Item,Status,Where to fix it,Detail" in workbook_text(path)


def test_reconciliation_workpaper_xlsx_and_pdf(books, downloads):
    svc, ws, recon, offered = books
    src = recon_report.export_workbook(ws, recon, "RG", offered).download
    path = delivered(src, ws.name, "Bank reconciliation workpaper", ".xlsx")
    _, meta, _ = xlsx_parts(path)
    assert_meta(meta, ws.name, "2026-03-01 to 2026-03-31")
    assert meta["Status"].startswith("Awaiting review: 5 matches still pending")   # approved entries, matches not yet
    assert "\nReconciliation summary\n" in workbook_text(path)
    pdf = recon_report.export_pdf(ws, recon, "RG", offered)
    path = delivered(pdf.download, ws.name, "Bank reconciliation workpaper", ".pdf")
    pages = check_pdf(path, ws.name, "Bank reconciliation", "2026-03-01 to 2026-03-31")
    first = pages[0]
    assert "What this is" in first and "Key figure" in first and "Next step" in first
    assert "Unexplained difference" in first and "Sign-off" in "\n".join(pages)


def test_close_package_xlsx_and_pdf(books, downloads):
    svc, ws, _, _ = books
    pack = svc.prepare_month_end_pack(ws.id, "2026-03")
    assert pack.export and pack.export_pdf
    path = delivered(pack.export.download, ws.name, "Month-end pack", ".xlsx")
    wb, meta, _ = xlsx_parts(path)
    assert_meta(meta, ws.name, "2026-03")
    assert wb.sheetnames == ["Summary", "Review order", "Decisions", "Checklist", "Unmatched lines"]
    path = delivered(pack.export_pdf.download, ws.name, "Close package", ".pdf")
    pages = check_pdf(path, ws.name, "Month-end close package", "2026-03-01 to 2026-03-31")
    assert "What this is" in pages[0] and "Status" in pages[0] and "Next step" in pages[0]
    assert pack.batch_id not in pages[0].split("Verification")[0]          # the run id is kept to the small print


def test_client_backup_zip(books, downloads):
    svc, ws, _, _ = books
    r = backup.export_client_backup(svc.workspaces, ws, "RG")
    path = delivered(r.path, ws.name, "Client backup", ".zip")
    with zipfile.ZipFile(path) as z:
        assert z.testzip() is None and any(n.endswith("client.sqlite3") for n in z.namelist())


def test_templates_are_delivered_without_a_client(downloads):
    from private_ledger.entries import bulk_csv, chart_file
    for src, title in ((bulk_csv.TEMPLATE_PATH, "Journal entries template"),
                       (bulk_csv.XLSX_TEMPLATE_PATH, "Journal entries template"),
                       (chart_file.TEMPLATE_PATH, "Chart of accounts template")):
        d = delivery.save_copy(src, "", title)
        assert d.path.name.startswith(f"{title} - {TODAY}") and d.path.stat().st_size > 0


def check_pdf(path: Path, client: str, title: str, period: str) -> list[str]:
    raw = path.read_bytes()
    assert raw.startswith(b"%PDF-")
    pages = [p.extract_text() for p in PdfReader(io.BytesIO(raw)).pages]
    for n, text in enumerate(pages, 1):
        flat = " ".join(text.split())
        assert title in flat and client in flat and period in flat, f"running header on page {n}"
        assert STAMP.search(flat), f"generation time on page {n}"
        assert f"Page {n} of {len(pages)}" in flat
        assert "Private Ledger AI" in flat
    body = pages[0].split("Verification")[0]
    for leak in ("chunk", "sha256", "proposal_id", "journal_entry_id", "None", "Traceback"):
        assert leak not in body, leak
    return pages


# ------------------------------------------------------------------ delivery rules
def test_never_overwrites_and_names_are_safe(downloads, tmp_path):
    src = tmp_path / "x.csv"
    src.write_text("a,b\r\n", encoding="utf-8")
    a = delivery.save_copy(src, 'Acme: "Plumbing"/LLC', "Trial balance")
    b = delivery.save_copy(src, 'Acme: "Plumbing"/LLC', "Trial balance")
    assert a.path.name == f"Acme Plumbing LLC - Trial balance - {TODAY}.csv"
    assert b.path.name == f"Acme Plumbing LLC - Trial balance - {TODAY} (2).csv" and a.path.exists()


def test_save_problems_are_explained_with_a_next_step(tmp_path, monkeypatch):
    blocker = tmp_path / "a-file"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setenv("PLA_DOWNLOADS_DIR", str(blocker / "Downloads"))
    src = tmp_path / "x.pdf"
    src.write_bytes(b"%PDF-1.4")
    with pytest.raises(delivery.DeliveryError) as info:
        delivery.save_copy(src, "Co", "Trial balance")
    assert "Next step" in str(info.value) and "Errno" not in str(info.value)
    with pytest.raises(delivery.DeliveryError, match="export it again"):
        delivery.save_copy(tmp_path / "gone.pdf", "Co", "Trial balance")
    import errno
    full = OSError(errno.ENOSPC, "No space")
    assert "disk is full" in delivery.explain(full, tmp_path)
    assert "did not allow saving" in delivery.explain(PermissionError("x"), tmp_path)


def test_open_and_show_only_act_on_files_we_saved(downloads, tmp_path, monkeypatch):
    src = tmp_path / "x.csv"
    src.write_text("a\r\n", encoding="utf-8")
    d = delivery.save_copy(src, "Co", "Trial balance")
    calls = []
    monkeypatch.setattr(delivery.subprocess, "Popen", lambda args, **k: calls.append(args))
    ok, text = delivery.open_saved(d.token, reveal=True)
    assert ok and calls and str(d.path.parent) in " ".join(map(str, calls[-1]))
    ok, text = delivery.open_saved("not-a-token")
    assert not ok and "Downloads" in text
    def broken(*a, **k):
        raise OSError("no program")
    monkeypatch.setattr(delivery.subprocess, "Popen", broken)
    ok, text = delivery.open_saved(d.token)
    assert not ok and str(d.path) in text


def test_installed_app_saves_to_downloads_and_source_uses_the_browser(monkeypatch):
    from private_ledger import install
    monkeypatch.delenv("PLA_DELIVERY", raising=False)
    install.installed.cache_clear()
    assert not delivery.saves_to_downloads()                 # from source: the browser downloads
    monkeypatch.setattr(install, "is_installed", lambda: True)
    assert delivery.saves_to_downloads()                     # installed: the app saves into Downloads
    monkeypatch.setenv("PLA_DELIVERY", "browser")
    assert not delivery.saves_to_downloads()                 # the browser fallback of the installed app
    install.installed.cache_clear()


def test_every_download_point_is_wired_to_delivery():
    """Each DownloadButton and file list in the interface is connected to the Downloads delivery."""
    source = (Path(__file__).resolve().parents[1] / "private_ledger" / "ui" / "app.py").read_text(encoding="utf-8")
    layout = source[source.index("with gr.Blocks("):source.index("# ================================================================ events")]
    names = set(re.findall(r"^\s+(\w+) = gr\.DownloadButton\(", layout, re.M))
    anonymous = re.findall(r"^\s+gr\.DownloadButton\(", layout, re.M)
    assert len(names) >= 14
    assert not anonymous, "every DownloadButton has a name, so it can be wired"
    wired = source[source.index("# Every download point"):source.index("demo.load(archived_items")]
    for n in names:
        assert f"({n}, " in wired, n
    for files in ("hands_wp", "pc_wp"):
        assert f"({files}, " in wired, files


def test_window_opens_at_a_usable_size_and_remembers_it():
    from private_ledger.desktop import MIN_SIZE, initial_geometry
    first = initial_geometry(None, [(0, 0, 1920, 1040)])
    assert first["width"] >= MIN_SIZE[0] and first["height"] >= MIN_SIZE[1] and not first["maximized"]
    assert 0 <= first["x"] and first["x"] + first["width"] <= 1920
    small = initial_geometry(None, [(0, 0, 1280, 680)])
    assert small["width"] >= MIN_SIZE[0] and small["height"] >= MIN_SIZE[1]
    back = initial_geometry({"x": 40, "y": 30, "width": 1300, "height": 850, "maximized": True}, [(0, 0, 1920, 1040)])
    assert back == {"x": 40, "y": 30, "width": 1300, "height": 850, "maximized": True}
    gone = initial_geometry({"x": 2500, "y": 30, "width": 1300, "height": 850}, [(0, 0, 1920, 1040)])
    assert gone["x"] < 1920                                  # a monitor that was unplugged: back on screen
    assert initial_geometry({"width": "x"}, [(0, 0, 1920, 1040)]) == first
