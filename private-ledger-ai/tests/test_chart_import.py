"""Chart of accounts import: validated per row, safer rule for used accounts, audited, isolated,
never creates entries; the same rule holds at database level (schema v4 triggers)."""

import json
import sqlite3
from pathlib import Path

import pytest
from openpyxl import Workbook

from private_ledger import db
from private_ledger.controls import audit, chart, review_queue
from private_ledger.controls.validation import validate_journal_entry
from private_ledger.controls.ledger import load_chart
from private_ledger.entries.chart_file import TEMPLATE_PATH, read_chart_file
from private_ledger.workspaces import WorkspaceManager

FEE = {"date": "2026-04-28", "memo": "Bank fee", "lines": [{"account": "6100", "debit": "25.00"},
                                                           {"account": "1000", "credit": "25.00"}]}


@pytest.fixture
def ws(services):
    w = services.workspaces.create("Acme Plumbing")
    conn = w.connect()
    review_queue.approve(conn, review_queue.enqueue(conn, source="user:JD", kind="journal_entry", payload=FEE), "RG")
    return w


def rows(*items):
    return [chart.ChartRow(f"row {i + 2}", *item) for i, item in enumerate(items)]


def accounts(conn):
    return {r["code"]: (r["name"], r["type"], r["active"]) for r in conn.execute("SELECT * FROM accounts")}


def test_adds_updates_unused_and_refuses_used_changes(ws):
    conn = ws.connect()
    result = chart.import_chart(conn, rows(
        ("6150", "Software subscriptions", "Expense", ""),     # new (type case-insensitive)
        ("4100", "Service income", "income", "yes"),           # new (alias income -> revenue)
        ("6300", "Wages and salaries", "expense", ""),         # unused existing: rename allowed
        ("6100", "Bank charges", "expense", ""),               # used: rename refused
        ("1000", "Operating cash", "liability", ""),           # used: type change refused
        ("6200", "Rent", "expense", "no"),                     # unused: deactivate
        ("1100", "Accounts receivable", "asset", ""),          # identical: unchanged
    ), "RG", "coa.csv", "abc123")
    assert result.added == ["6150", "4100"] and result.updated == ["6300", "6200"]
    assert result.unchanged == ["1100"]
    assert [(r, c) for r, c, _ in result.rejected] == [("row 5", "6100"), ("row 6", "1000")]
    a = accounts(conn)
    assert a["6150"] == ("Software subscriptions", "expense", 1) and a["4100"][1] == "revenue"
    assert a["6300"][0] == "Wages and salaries" and a["6200"][2] == 0
    assert a["6100"][0] == "Bank and merchant fees" and a["1000"][1] == "asset"      # unchanged


def test_used_accounts_may_be_deactivated_and_then_refuse_new_entries(ws):
    conn = ws.connect()
    result = chart.import_chart(conn, rows(("6100", "Bank and merchant fees", "expense", "no")), "RG", "f", "s")
    assert result.updated == ["6100"]
    check = validate_journal_entry(FEE, load_chart(conn))
    assert not check.ok and check.errors[0]["code"] == "account_inactive"
    assert conn.execute("SELECT COUNT(*) FROM journal_lines WHERE account_code = '6100'").fetchone()[0] == 1


@pytest.mark.parametrize("item, reason", [
    (("", "Name", "asset", ""), "code must be"),
    (("12 34", "Name", "asset", ""), "code must be"),
    (("7000", "", "expense", ""), "name is required"),
    (("7000", "Name", "stuff", ""), "is not one of"),
    (("7000", "Name", "expense", "maybe"), "active must be yes or no"),
])
def test_invalid_rows_are_reported_and_not_applied(ws, item, reason):
    conn = ws.connect()
    before = accounts(conn)
    result = chart.import_chart(conn, rows(item), "RG", "f", "s")
    assert result.rejected and reason in result.rejected[0][2]
    assert accounts(conn) == before


def test_duplicate_codes_in_one_file(ws):
    conn = ws.connect()
    result = chart.import_chart(conn, rows(("7000", "A", "expense", ""), ("7000", "B", "expense", "")), "RG", "f", "s")
    assert result.added == ["7000"] and "more than once (first at row 2)" in result.rejected[0][2]


def test_import_is_audited_needs_a_name_and_creates_no_entries(ws):
    conn = ws.connect()
    counts = lambda: [conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]  # noqa: E731
                      for t in ("journal_entries", "journal_lines", "proposals")]
    before = counts()
    with pytest.raises(chart.ChartImportError, match="name or initials"):
        chart.import_chart(conn, rows(("7000", "A", "expense", "")), " ", "f", "s")
    chart.import_chart(conn, rows(("7000", "Misc", "expense", ""), ("1000", "Cash", "equity", "")), "RG",
                       "coa.csv", "deadbeef")
    assert counts() == before
    event = audit.recent(conn, 1)[0]
    details = json.loads(event["details"])
    assert event["action"] == "accounts.imported" and event["actor"] == "RG" and event["target"] == "file:coa.csv"
    assert details["sha256"] == "deadbeef" and details["added"] == ["7000"] and details["rejected"][0]["code"] == "1000"
    assert audit.verify_chain(conn).ok


def test_import_is_isolated_to_the_selected_client(services, ws):
    other = services.workspaces.create("Other Co")
    before = accounts(other.connect())
    chart.import_chart(ws.connect(), rows(("7000", "Misc", "expense", "")), "RG", "f", "s")
    assert accounts(other.connect()) == before and "7000" not in before


def test_database_triggers_enforce_the_rule(ws):
    conn = ws.connect()
    with pytest.raises(sqlite3.IntegrityError, match="name and type can no longer change"):
        conn.execute("UPDATE accounts SET type = 'liability' WHERE code = '6100'")
    with pytest.raises(sqlite3.IntegrityError, match="name and type can no longer change"):
        conn.execute("UPDATE accounts SET name = 'Renamed' WHERE code = '1000'")
    with pytest.raises(sqlite3.IntegrityError, match="codes cannot be changed"):
        conn.execute("UPDATE accounts SET code = '6199' WHERE code = '6200'")
    with pytest.raises(sqlite3.IntegrityError, match="never deleted"):
        conn.execute("DELETE FROM accounts WHERE code = '6200'")
    conn.execute("UPDATE accounts SET name = 'Rent and occupancy' WHERE code = '6200'")   # unused: allowed
    conn.execute("UPDATE accounts SET active = 0 WHERE code = '6100'")                    # deactivation: allowed


def test_csv_and_excel_files(ws, tmp_path):
    rows_csv, sha = read_chart_file(TEMPLATE_PATH)
    assert len(rows_csv) == 15 and len(sha) == 64 and rows_csv[0] == chart.ChartRow("row 2", "1000", "Operating cash",
                                                                                     "asset", "yes")
    wb = Workbook()
    sh = wb.active
    sh.append(["Account Code", "Account Name", "Account Type"])
    sh.append([7100, "Travel", "Expense"])
    path = tmp_path / "coa.xlsx"
    wb.save(path)
    xrows, _ = read_chart_file(path)
    assert xrows == [chart.ChartRow("row 2", "7100", "Travel", "Expense", "")]
    result = chart.import_chart(ws.connect(), xrows, "RG", path.name, "s")
    assert result.added == ["7100"]
    bad = tmp_path / "bad.csv"
    bad.write_text("code,name\n1,x\n", encoding="utf-8")
    with pytest.raises(chart.ChartImportError, match="Missing column"):
        read_chart_file(bad)


def test_v3_database_upgrades_to_v4_with_only_the_new_triggers(settings):
    v3 = (Path(__file__).parent / "fixtures" / "client_schema_v3.sql").read_text(encoding="utf-8")
    ws = WorkspaceManager(settings).create("V3 Co")
    ws.db_path.unlink()
    for suffix in ("-wal", "-shm"):
        Path(str(ws.db_path) + suffix).unlink(missing_ok=True)
    conn = db.connect(ws.db_path)
    conn.executescript(v3)
    conn.execute("PRAGMA user_version = 3")
    with db.transaction(conn):
        conn.execute("INSERT INTO meta VALUES ('client_id', ?)", (ws.id,))
        conn.execute("INSERT INTO accounts (code, name, type) VALUES ('1000','Cash','asset'), ('6100','Fees','expense')")
        audit.record(conn, "RG", "workspace.created", f"client:{ws.id}")
    trig = lambda c: {r[0]: r[1] for r in c.execute("SELECT name, sql FROM sqlite_master WHERE type='trigger'")}  # noqa
    before = trig(conn)
    conn.close()
    conn = ws.connect()
    after = trig(conn)
    assert db.schema_version(conn) == db.SCHEMA_VERSION
    assert {k: after[k] for k in before} == before
    assert {"accounts_code_fixed", "accounts_frozen_when_used", "accounts_no_delete"} <= set(after) - set(before)
    assert len(list(ws.root.glob("client.sqlite3.v3-backup-*"))) == 1 and audit.verify_chain(conn).ok
