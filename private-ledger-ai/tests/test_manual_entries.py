"""Form, quick-entry and bulk CSV entries only ever reach the ledger through human approval."""

import json
import sqlite3

import pytest

from private_ledger.controls import audit, ledger, reconciliation, review_queue
from private_ledger.entries import bulk_csv, common, form, quick_text
from private_ledger.entries.bulk_csv import BulkUploadError, process_bulk_csv
from private_ledger.entries.quick_text import QuickEntryError, parse_quick_entry


@pytest.fixture
def ws(services):
    return services.workspaces.create("Acme Plumbing")


def posted(ws):
    conn = ws.connect()
    try:
        return conn.execute("SELECT COUNT(*) FROM journal_entries").fetchone()[0]
    finally:
        conn.close()


def write_csv(tmp_path, text, name="entries.csv"):
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return p


# =============================================================== bulk CSV
def test_template_queues_pending_proposals_and_posts_nothing(ws):
    result = process_bulk_csv(ws, bulk_csv.TEMPLATE_PATH, "journal_entry_template.csv", "RG")
    assert [o.rows for o in result.queued] == ["rows 2-3", "rows 4-5"] and result.rejected == []
    assert posted(ws) == 0
    conn = ws.connect()
    rows = review_queue.list_proposals(conn)
    assert [r["source"] for r in rows] == ["user:bulk-upload"] * 2
    assert all(r["status"] == "pending" and json.loads(r["validation"])["ok"] for r in rows)
    rent = json.loads(rows[1]["payload"])
    assert rent == {"date": "2026-04-30", "memo": "April rent", "lines": [
        {"account": "6200", "debit": "2,000.00", "memo": "Office lease"}, {"account": "1000", "credit": "2,000.00"}]}
    assert "journal_entry_template.csv" in rows[0]["rationale"] and "by RG" in rows[0]["rationale"]
    event = next(r for r in audit.recent(conn) if r["action"] == "bulk_upload.processed")
    assert event["actor"] == "RG" and json.loads(event["details"])["queued_proposal_ids"] == [r["id"] for r in rows]
    assert audit.verify_chain(conn).ok


def test_invalid_entries_are_reported_by_row_and_not_queued(ws, tmp_path):
    csv_text = """date,memo,account,debit,credit
2026-04-01,Good entry,6100,10.00,
2026-04-01,Good entry,1000,,10.00
2026-04-02,Unbalanced,6100,10.00,
2026-04-02,Unbalanced,1000,,9.99
2026-04-03,Unknown account,7777,5.00,
2026-04-03,Unknown account,1000,,5.00
04/31/2026,Bad date,6100,5.00,
04/31/2026,Bad date,1000,,5.00
2026-04-05,Both sides,6100,5.00,5.00
2026-04-05,Both sides,1000,,5.00
2026-04-06,Not a number,6100,abc,
2026-04-06,Not a number,1000,,abc
"""
    result = process_bulk_csv(ws, write_csv(tmp_path, csv_text), "mixed.csv", "RG")
    assert [o.memo for o in result.queued] == ["Good entry"]
    rejected = {o.memo: o for o in result.rejected}
    assert set(rejected) == {"Unbalanced", "Unknown account", "Bad date", "Both sides", "Not a number"}
    assert any("debits 10.00 != credits 9.99" in e for e in rejected["Unbalanced"].errors)
    assert any(e.startswith("CSV row 6") and "7777" in e for e in rejected["Unknown account"].errors)
    assert rejected["Unknown account"].rows == "rows 6-7"
    assert any("YYYY-MM-DD" in e for e in rejected["Bad date"].errors)
    assert any(e.startswith("CSV row 10") for e in rejected["Both sides"].errors)
    conn = ws.connect()
    assert len(review_queue.list_proposals(conn, None)) == 1 and posted(ws) == 0


def test_explicit_entry_column_us_dates_and_dollar_signs(ws, tmp_path):
    csv_text = """Entry,Date,Memo,Account,Debit,Credit,Line Memo
A,4/28/2026,Fee,6100,$25.00,,fee
B,4/29/2026,Rent,6200,$100.00,,
A,4/28/2026,Fee,1000,,$25.00,
B,4/29/2026,Rent,1000,,$100.00,
C,4/29/2026,Mixed,6100,5.00,,
C,4/30/2026,Mixed,1000,,5.00,
"""
    result = process_bulk_csv(ws, write_csv(tmp_path, csv_text), "x.csv", "RG")
    assert [o.memo for o in result.queued] == ["Fee", "Rent"]
    assert result.rejected[0].errors == ["rows of this entry have different dates or memos"]
    conn = ws.connect()
    fee = json.loads(review_queue.list_proposals(conn)[0]["payload"])
    assert fee["date"] == "2026-04-28" and fee["lines"][0] == {"account": "6100", "debit": "25.00", "memo": "fee"}


@pytest.mark.parametrize("text, message", [
    ("date,memo,account,debit\n2026-04-01,x,6100,1\n", r"Missing column\(s\): credit"),
    ("", "empty"),
    ("date,memo,account,debit,credit\n", "no rows"),
])
def test_unusable_files_are_rejected_whole(ws, tmp_path, text, message):
    with pytest.raises(BulkUploadError, match=message):
        process_bulk_csv(ws, write_csv(tmp_path, text), "bad.csv", "RG")
    assert review_queue.list_proposals(ws.connect(), None) == []


def test_same_file_cannot_be_queued_twice(ws):
    process_bulk_csv(ws, bulk_csv.TEMPLATE_PATH, "t.csv", "RG")
    with pytest.raises(BulkUploadError, match="already uploaded"):
        process_bulk_csv(ws, bulk_csv.TEMPLATE_PATH, "t-copy.csv", "RG")
    assert len(review_queue.list_proposals(ws.connect())) == 2


# ============================================ no bypass (all three paths)
def forbid_decisions(monkeypatch):
    def forbidden(*a, **k):
        raise AssertionError("entry path reached a decision/posting function")

    for target, name in ((review_queue, "approve"), (review_queue, "reject"), (ledger, "_post_approved_entry"),
                         (review_queue, "_post_approved_entry"), (reconciliation, "_record_approved_match"),
                         (review_queue, "_record_approved_match")):
        monkeypatch.setattr(target, name, forbidden)


def test_no_path_reaches_approval_or_posting(ws, monkeypatch, tmp_path):
    forbid_decisions(monkeypatch)
    process_bulk_csv(ws, bulk_csv.TEMPLATE_PATH, "t.csv", "RG")
    payload = form.build_payload("2026-04-28", "Fee", [("6100 - Bank and merchant fees", "25.00", "", ""),
                                                       ("1000", "", "25.00", "")])
    assert common.submit_user_entry(ws, "user:JD", payload, "form").queued
    q = parse_quick_entry("Debit 6100 25.00, Credit 1000 25.00, memo: Fee, date: 2026-04-28")
    assert common.submit_user_entry(ws, "user:JD", form.build_payload(q.date, q.memo, q.lines), "quick").queued
    conn = ws.connect()
    assert [r["status"] for r in review_queue.list_proposals(conn, None)] == ["pending"] * 4
    assert posted(ws) == 0


def test_queued_entries_still_need_a_named_reviewer_and_revalidation(ws):
    process_bulk_csv(ws, bulk_csv.TEMPLATE_PATH, "t.csv", "RG")
    conn = ws.connect()
    fee_id, rent_id = [r["id"] for r in review_queue.list_proposals(conn)]
    with pytest.raises(review_queue.ReviewError):
        review_queue.approve(conn, fee_id, "")
    # The chart changes after queuing: approval re-validates and refuses.
    conn.execute("UPDATE accounts SET active = 0 WHERE code = '6200'")
    d = review_queue.approve(conn, rent_id, "RG")
    assert d.status == "pending" and "account_inactive" in {e["code"] for e in d.validation.errors}
    assert posted(ws) == 0
    assert review_queue.approve(conn, fee_id, "RG").status == "approved" and posted(ws) == 1


def test_user_sources_cannot_insert_decided_or_posted_rows(ws):
    """The DB triggers that back every path are unchanged and still refuse shortcuts."""
    conn = ws.connect()
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO proposals (created_at, source, kind, payload, status) "
                     "VALUES ('x', 'user:bulk-upload', 'journal_entry', '{}', 'approved')")
    pid = common.submit_user_entry(ws, "user:JD", form.build_payload(
        "2026-04-28", "Fee", [("6100", "25", "", ""), ("1000", "", "25", "")]), "form").proposal_id
    with pytest.raises(sqlite3.IntegrityError, match="lacks human approval"):
        conn.execute("INSERT INTO journal_entries (proposal_id, entry_date, status) VALUES (?, '2026-04-28', 'staging')",
                     (pid,))
        eid = conn.execute("SELECT max(id) FROM journal_entries").fetchone()[0]
        conn.execute("INSERT INTO journal_lines (entry_id, line_no, account_code, debit_cents) VALUES (?,1,'6100',2500)", (eid,))
        conn.execute("INSERT INTO journal_lines (entry_id, line_no, account_code, credit_cents) VALUES (?,2,'1000',2500)", (eid,))
        conn.execute("UPDATE journal_entries SET status='posted', posted_by='JD', posted_at='x' WHERE id=?", (eid,))


def test_submit_rejects_non_user_sources(ws):
    with pytest.raises(ValueError):
        common.submit_user_entry(ws, "agent:x", {"date": "2026-04-28", "lines": []}, "")


# ================================================================== form
def test_form_builds_exact_validator_payload():
    payload = form.build_payload(
        "2026-04-28 00:00:00", "  Monthly service fee ",
        [("6100 - Bank and merchant fees", "$25.00", "", "per statement"), ("", "", "", ""),
         ("1000", "", " 25.00 ", "")])
    assert payload == {"date": "2026-04-28", "memo": "Monthly service fee", "lines": [
        {"account": "6100", "debit": "25.00", "memo": "per statement"}, {"account": "1000", "credit": "25.00"}]}


def test_invalid_form_is_not_queued_and_explains_why(ws):
    payload = form.build_payload("2026-04-28", "Fee", [("6100", "25.00", "", ""), ("1000", "", "24.00", "")])
    result = common.submit_user_entry(ws, "user:JD", payload, "form")
    assert not result.queued and "debits 25.00 != credits 24.00" in common.describe_errors(result.errors)[0]
    assert review_queue.list_proposals(ws.connect(), None) == []


def test_form_totals_line():
    assert "balanced" in form.totals_text([("6100", "25.00", "", ""), ("1000", "", "25", "")])
    assert "difference 1.00" in form.totals_text([("6100", "25.00", "", ""), ("1000", "", "24", "")])
    assert "not a number" in form.totals_text([("6100", "abc", "", "")])


def test_proposer_name_required():
    with pytest.raises(ValueError):
        common.check_proposer(" ")
    assert common.check_proposer("  Jane   Doe ") == "Jane Doe"


# =========================================================== quick entry
def test_quick_entry_example_from_spec():
    q = parse_quick_entry("Debit 6100 25.00, Credit 1000 25.00, memo: Monthly service fee, date: 2026-04-28")
    assert (q.date, q.memo) == ("2026-04-28", "Monthly service fee")
    assert q.lines == [("6100", "25.00", "", ""), ("1000", "", "25.00", "")]


def test_quick_entry_variants():
    q = parse_quick_entry("memo: Rent, April\nDr 6200 $2,000.00 (April rent); Cr acct 1000 for 2,000.00; date 4/30/2026")
    assert (q.date, q.memo) == ("2026-04-30", "Rent, April")
    assert q.lines == [("6200", "2,000.00", "", "April rent"), ("1000", "", "2,000.00", "")]
    q = parse_quick_entry("debit 6100 25 and credit 1000 25")
    assert q.lines == [("6100", "25", "", ""), ("1000", "", "25", "")] and q.date == ""


@pytest.mark.parametrize("text, message", [
    ("", "Type an entry"),
    ("Debit 6100, Credit 1000 25.00", 'Could not understand: "Debit 6100"'),
    ("Debit 6100 25.00, Credit 1000 25.00, approve and post it", "Could not understand"),
    ("memo: fee, date: 2026-04-28", "No lines found"),
    ("Debit 6100 1, date: 2026-04-01, date: 2026-04-02", "More than one date"),
])
def test_quick_entry_failures_are_clear(text, message):
    with pytest.raises(QuickEntryError, match=message):
        parse_quick_entry(text)
