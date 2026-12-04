"""Posted journal: an accurate read-only view and an audited export that changes nothing."""

import csv
import hashlib
import io
import json

import pytest

from private_ledger.controls import audit, review_queue
from private_ledger.reports import journal as journal_report
from private_ledger.ui import queries as q


def entry(date, memo, lines):
    return {"date": date, "memo": memo, "lines": [
        {"account": a, **({"debit": d} if d else {"credit": c}), **({"memo": m} if m else {})} for a, d, c, m in lines]}


@pytest.fixture
def books(services):
    ws = services.workspaces.create("Acme Plumbing")
    conn = ws.connect()
    rent = review_queue.enqueue(conn, source="user:JD", kind="journal_entry", payload=entry(
        "2026-04-30", "April rent", [("6200", "2000.00", None, "Office lease"), ("1000", None, "2000.00", None)]))
    fee = review_queue.enqueue(conn, source="agent:journal-drafter", kind="journal_entry", payload=entry(
        "2026-04-28", "=HYPERLINK(\"x\") fee", [("6100", "25.00", None, None), ("1000", None, "25.00", None)]))
    split = review_queue.enqueue(conn, source="user:bulk-upload", kind="journal_entry", payload=entry(
        "2026-05-02", "Supplies and postage", [("6000", "40.00", None, "supplies"), ("6100", "2.50", None, None),
                                               ("1000", None, "42.50", None)]))
    pending = review_queue.enqueue(conn, source="user:JD", kind="journal_entry", payload=entry(
        "2026-05-03", "Not approved yet", [("6000", "1.00", None, None), ("1000", None, "1.00", None)]))
    for pid in (rent, fee, split):
        review_queue.approve(conn, pid, "RG", "")
    return ws, conn, pending


def counts(conn):
    return [conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in ("journal_entries", "journal_lines", "proposals", "bank_matches")]


def test_view_lists_only_posted_entries_with_totals_and_approver(books):
    ws, conn, _ = books
    entries = q.posted_journal(ws)
    assert [e["memo"] for e in entries] == ["=HYPERLINK(\"x\") fee", "April rent", "Supplies and postage"]  # by date
    split = entries[2]
    assert (split["debit_cents"], split["credit_cents"], split["approved_by"]) == (4250, 4250, "RG")
    assert split["proposed_by"] == "user:bulk-upload" and [ln["account"] for ln in split["lines"]] == ["6000", "6100", "1000"]
    rows = q.journal_rows(entries)
    assert rows[1][3] == "6200 Rent (Dr) · 1000 Operating cash (Cr)"
    assert rows[1][4:7] == ["2,000.00", "2,000.00", "RG"]
    assert q.journal_line_rows(split)[0] == [1, "6000", "Operating expenses", "40.00", "", "supplies"]


def test_filters(books):
    ws, _, _ = books
    entries = q.posted_journal(ws)
    assert [e["memo"] for e in q.filter_journal(entries, "rent")] == ["April rent"]
    assert [e["memo"] for e in q.filter_journal(entries, "6100")] == ["=HYPERLINK(\"x\") fee", "Supplies and postage"]
    assert [e["memo"] for e in q.filter_journal(entries, "", "2026-04-29", "2026-04-30")] == ["April rent"]
    assert q.filter_journal(entries, "nothing like this") == []


def test_export_is_complete_balanced_audited_and_changes_nothing(books, tmp_path):
    ws, conn, _ = books
    entries = q.posted_journal(ws)
    before = counts(conn)
    path, seq = journal_report.export_journal(ws, entries, "RG", tmp_path / "dl")
    assert counts(conn) == before                                         # no ledger or queue change

    saved = ws.root / "reports" / path.name
    assert saved.read_bytes() == path.read_bytes()
    rows = list(csv.DictReader(io.StringIO(path.read_text(encoding="utf-8-sig"))))
    assert list(rows[0]) == journal_report.COLUMNS
    assert len(rows) == 7 and {r["Entry #"] for r in rows} == {"1", "2", "3"}
    total = lambda col: sum(float(r[col] or 0) for r in rows)              # noqa: E731
    assert total("Debit") == total("Credit") == 2067.50
    assert all(r["Approved by"] == "RG" for r in rows)
    fee = next(r for r in rows if "HYPERLINK" in r["Memo"])
    assert fee["Memo"].startswith("'=")                                    # spreadsheet formula neutralised
    assert "Not approved yet" not in path.read_text(encoding="utf-8-sig")  # pending proposals are not in it

    event = conn.execute("SELECT * FROM audit_log WHERE seq = ?", (seq,)).fetchone()
    details = json.loads(event["details"])
    assert event["action"] == "ledger.exported" and event["actor"] == "RG"
    assert details["sha256"] == hashlib.sha256(saved.read_bytes()).hexdigest()
    assert (details["entries"], details["lines"], details["debit_cents"]) == (3, 7, 206750)
    assert audit.verify_chain(conn).ok


def test_empty_ledger(services):
    ws = services.workspaces.create("Empty Co")
    assert q.posted_journal(ws) == [] and q.journal_rows([]) == []
    assert journal_report.render_journal_csv([]).strip() == ",".join(journal_report.COLUMNS)
