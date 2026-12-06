"""Split matches (one-to-many / many-to-one) and undoing a match: proposals only.

Neither path can record or remove a match without a named human approving it in the
review queue; the validator re-runs at approval and the schema v5 triggers check the
write a final time. Undoing a match never deletes history.
"""

import json
import re
import sqlite3
from pathlib import Path

import pytest

from conftest import FakeChat, FakeEmbedder
from private_ledger import db
from private_ledger.agents import reconciliation_matcher as rm
from private_ledger.controls import audit, ledger, reconciliation, review_queue
from private_ledger.controls.reconciliation import (
    GroupContext,
    UnmatchContext,
    UnmatchError,
    propose_unmatch,
    recorded_matches,
    validate_bank_match_group,
    validate_bank_unmatch,
)
from private_ledger.reports import reconciliation as report
from private_ledger.services import Services
from private_ledger.workspaces import WorkspaceManager

STATEMENT = """Date,Description,Amount,Balance
2026-03-01,Opening balance,,5000.00
2026-03-05,Mobile deposit two checks,1500.00,6500.00
2026-03-10,Card payment part 1,-200.00,6300.00
2026-03-11,Card payment part 2,-100.00,6200.00
2026-03-20,Monthly service fee,-25.00,6175.00
"""
BOOKED = [
    ("2026-03-03", "Invoice 101 receipt", [("1000", "1000.00", None), ("1100", None, "1000.00")]),
    ("2026-03-04", "Invoice 102 receipt", [("1000", "500.00", None), ("1100", None, "500.00")]),
    ("2026-03-10", "Office supplies by card", [("6000", "300.00", None), ("1000", None, "300.00")]),
    ("2026-03-20", "March bank fee", [("6100", "25.00", None), ("1000", None, "25.00")]),
]
TABLES = ("journal_entries", "journal_lines", "bank_matches", "bank_match_groups", "bank_match_group_items",
          "bank_match_voids")


def post(conn, entry_date, memo, lines):
    payload = {"date": entry_date, "memo": memo, "lines": [
        {"account": a, **({"debit": d} if d else {"credit": c})} for a, d, c in lines]}
    assert review_queue.approve(conn, review_queue.enqueue(conn, source="user:JD", kind="journal_entry",
                                                           payload=payload), "RG").status == "approved"


def counts(conn):
    return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in TABLES}


def pending(conn, kind):
    return [r for r in review_queue.list_proposals(conn) if r["kind"] == kind]


@pytest.fixture
def books(settings, tmp_path):
    def _build(statement=STATEMENT, booked=BOOKED):
        svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=lambda m, s: "{}")
        ws = svc.workspaces.create(f"Acme {len(svc.workspaces.list())}")
        conn = ws.connect()
        for b in booked:
            post(conn, *b)
        doc = tmp_path / "march.csv"
        doc.write_text(statement, encoding="utf-8")
        res = svc.ingest(ws.id, [(doc, doc.name)])[0]
        assert res.status == "indexed", res
        return svc, ws, conn, res.document_id
    return _build


# ------------------------------------------------------------ split matches
def test_split_matches_are_proposed_not_recorded(books):
    svc, ws, conn, doc_id = books()
    before = counts(conn)
    r = svc.reconcile(ws.id, doc_id, "1000")
    assert r.status == "completed" and counts(conn) == before
    assert r.exceptions == [] and r.outstanding == []
    splits = [p for p in r.proposals if p.get("split")]
    assert [(p["description"], p["split"]) for p in splits] == [
        ("Mobile deposit two checks", "1 statement line = 2 ledger lines"),
        ("Card payment part 1", "2 statement lines = 1 ledger line"),
        ("Card payment part 2", "2 statement lines = 1 ledger line")]
    assert "(2 split)" in r.message and "3 match proposal(s)" in r.message

    groups = pending(conn, "bank_match_group")
    assert len(groups) == 2 and len(pending(conn, "bank_match")) == 1
    deposit = json.loads(groups[0]["payload"])
    assert len(deposit["journal_line_ids"]) == 2 and [b["amount"] for b in deposit["bank_lines"]] == ["1500.00"]
    card = json.loads(groups[1]["payload"])
    assert len(card["journal_line_ids"]) == 1 and [b["amount"] for b in card["bank_lines"]] == ["-200.00", "-100.00"]
    for g in groups:
        assert g["source"] == "agent:reconciliation-matcher" and json.loads(g["validation"])["ok"]
        assert "only combination" in g["rationale"]
        assert {c["type"] for c in json.loads(g["citations"])} == {"document", "ledger"}


def test_approving_a_split_match_records_it_without_touching_the_ledger(books):
    svc, ws, conn, doc_id = books()
    svc.reconcile(ws.id, doc_id, "1000")
    gid = pending(conn, "bank_match_group")[0]["id"]
    with pytest.raises(review_queue.ReviewError):
        review_queue.approve(conn, gid, "")
    before = counts(conn)
    d = review_queue.approve(conn, gid, "RG", "deposit slip shows both checks")
    assert d.status == "approved" and d.group_id and d.journal_entry_id is None
    assert d.outcome() == f"split match #{d.group_id} recorded"
    after = counts(conn)
    assert after["bank_match_groups"] == 1 and after["bank_match_group_items"] == 3
    assert (after["journal_entries"], after["journal_lines"]) == (before["journal_entries"], before["journal_lines"])
    event = audit.recent(conn, 1)[0]
    assert event["action"] == "reconciliation.group_matched" and event["actor"] == "RG"
    assert json.loads(event["details"])["total_cents"] == 150000
    # Re-running does not propose those lines again; the workpaper shows them as matched (split).
    again = svc.reconcile(ws.id, doc_id, "1000")
    assert not any(p["description"] == "Mobile deposit two checks" for p in again.proposals)
    assert {a["status"] for a in again.already} >= {"matched (split match)", "pending review (split match)"}
    assert audit.verify_chain(conn).ok


def test_a_split_is_proposed_only_when_exactly_one_combination_fits(books):
    booked = BOOKED + [("2026-03-04", "Invoice 103 receipt", [("1000", "700.00", None), ("1100", None, "700.00")]),
                       ("2026-03-06", "Invoice 104 receipt", [("1000", "800.00", None), ("1100", None, "800.00")])]
    svc, ws, conn, doc_id = books(booked=booked)
    r = svc.reconcile(ws.id, doc_id, "1000")
    exc = {e["description"]: e["reason"] for e in r.exceptions}
    assert exc["Mobile deposit two checks"].startswith("ambiguous: several combinations")
    assert all(p["description"] != "Mobile deposit two checks" for p in r.proposals)


def test_find_split_matches_is_deterministic_and_bounded():
    line = rm.StatementLine("2026-03-05", "Deposit", 1500_00, None, "row 2", "")
    cash = [reconciliation.CashLine(i, i, "2026-03-04", "m", "", c, 0) for i, c in enumerate([1000_00, 500_00, 900_00], 1)]
    assert rm.find_split_matches([line], cash)[0][0][1] == cash[:2]
    far = [reconciliation.CashLine(9, 9, "2026-02-01", "m", "", 1000_00, 0), cash[1]]
    assert rm.find_split_matches([line], far) == ([], {})          # outside the date window


def _ctx(lines=None, chunks=None, active_lines=(), active_bank=()):
    return GroupContext("asset", lines or {}, chunks or {}, frozenset(active_lines), frozenset(active_bank))


def _bank(ref, amount, day="2026-03-05"):
    return {"document_id": 1, "chunk_id": "c1", "line_ref": ref, "date": day, "description": "x", "amount": amount}


LINES = {1: {"account_code": "1000", "debit_cents": 100000, "credit_cents": 0, "entry_date": "2026-03-03",
             "entry_status": "posted"},
         2: {"account_code": "1000", "debit_cents": 50000, "credit_cents": 0, "entry_date": "2026-03-04",
             "entry_status": "posted"},
         3: {"account_code": "1000", "debit_cents": 0, "credit_cents": 50000, "entry_date": "2026-03-04",
             "entry_status": "posted"}}
CHUNK = {"c1": {"document_id": 1, "text": "Row 2: 1500.00 Row 3: 1000.00 Row 4: 500.00 Row 5: -500.00"}}


@pytest.mark.parametrize("payload, code", [
    ({"account": "1000", "journal_line_ids": [1, 2], "bank_lines": [_bank("row 2", "1400.00")]}, "amount_not_in_source"),
    ({"account": "1000", "journal_line_ids": [1, 2], "bank_lines": [_bank("row 3", "1000.00")]}, "totals_differ"),
    ({"account": "1000", "journal_line_ids": [1, 3], "bank_lines": [_bank("row 4", "500.00")]}, "direction_mixed"),
    ({"account": "1000", "journal_line_ids": [1, 2], "bank_lines": [_bank("row 2", "1500.00", "2026-03-25")]},
     "date_window"),
    ({"account": "1000", "journal_line_ids": [1, 1], "bank_lines": [_bank("row 2", "1500.00")]}, "duplicate_line"),
    ({"account": "1000", "journal_line_ids": [1, 2], "bank_lines": [_bank("row 3", "1000.00"), _bank("row 4", "500.00")]},
     "many_to_many"),
    ({"account": "1000", "journal_line_ids": [], "bank_lines": [_bank("row 2", "1500.00")]}, "lines_missing"),
    ({"account": "1000", "journal_line_ids": [1, 2], "bank_lines": [_bank("row 2", 1500)]}, "amount_type"),
    ({"account": "1000", "journal_line_ids": [1, 2], "bank_lines": [_bank("row 2", "1500.00")], "x": 1},
     "unknown_field"),
])
def test_split_validator_rules(payload, code):
    v = validate_bank_match_group(payload, _ctx(LINES, CHUNK))
    assert not v.ok and code in {e["code"] for e in v.errors}, v.errors


def test_split_validator_refuses_lines_already_matched_and_accepts_a_good_group():
    good = {"account": "1000", "journal_line_ids": [1, 2], "bank_lines": [_bank("row 2", "1500.00")]}
    assert validate_bank_match_group(good, _ctx(LINES, CHUNK)).ok
    v = validate_bank_match_group(good, _ctx(LINES, CHUNK, active_lines={2}, active_bank={(1, "row 2")}))
    assert {"line_already_matched", "bank_line_already_matched"} <= {e["code"] for e in v.errors}


def test_database_refuses_split_matches_without_approval_or_with_wrong_facts(books):
    svc, ws, conn, doc_id = books()
    svc.reconcile(ws.id, doc_id, "1000")
    pid = pending(conn, "bank_match_group")[0]["id"]
    payload = json.loads(review_queue.get_proposal(conn, pid)["payload"])
    line_a, line_b = payload["journal_line_ids"]
    bank = payload["bank_lines"][0]
    ins_group = "INSERT INTO bank_match_groups (proposal_id, account_code, status, matched_by, matched_at) VALUES (?,?,?,?,?)"
    # Pending proposal: refused. Approved journal_entry proposal: refused. Born 'recorded': refused.
    with pytest.raises(sqlite3.IntegrityError, match="approved bank_match_group"):
        conn.execute(ins_group, (pid, "1000", "staging", "X", "t"))
    with pytest.raises(sqlite3.IntegrityError, match="approved bank_match_group"):
        conn.execute(ins_group, (1, "1000", "staging", "X", "t"))
    # Simulate code that marked the proposal approved without the queue: the item and total rules still hold.
    conn.execute("UPDATE proposals SET status='approved', decided_by='rogue', decided_at='t' WHERE id=?", (pid,))
    with pytest.raises(sqlite3.IntegrityError, match="approved bank_match_group"):
        conn.execute(ins_group, (pid, "1000", "recorded", "X", "t"))
    with pytest.raises(sqlite3.IntegrityError, match="approved bank_match_group"):
        conn.execute(ins_group, (pid, "6100", "staging", "X", "t"))    # not a cash account
    with db.transaction(conn):
        gid = conn.execute(ins_group, (pid, "1000", "staging", "X", "t")).lastrowid
        ins_line = "INSERT INTO bank_match_group_items (group_id, journal_line_id, amount_cents) VALUES (?,?,?)"
        with pytest.raises(sqlite3.IntegrityError, match="split match item"):
            conn.execute(ins_line, (gid, line_a, 999))                       # wrong amount
        conn.execute(ins_line, (gid, line_a, 100000))
        with pytest.raises(sqlite3.IntegrityError, match="split match item"):
            conn.execute(ins_line, (gid, line_a, 100000))                    # same line twice
        ins_bank = ("INSERT INTO bank_match_group_items (group_id, bank_document_id, bank_chunk_id, bank_line_ref, "
                    "bank_date, amount_cents) VALUES (?,?,?,?,?,?)")
        conn.execute(ins_bank, (gid, doc_id, bank["chunk_id"], bank["line_ref"], bank["date"], 150000))
        with pytest.raises(sqlite3.IntegrityError, match="both sides must total the same"):
            conn.execute("UPDATE bank_match_groups SET status='recorded' WHERE id=?", (gid,))   # 1000 vs 1500
        conn.execute(ins_line, (gid, line_b, 50000))
        conn.execute("UPDATE bank_match_groups SET status='recorded' WHERE id=?", (gid,))
    for sql in ("UPDATE bank_match_groups SET matched_by='Y'", "DELETE FROM bank_match_groups",
                "UPDATE bank_match_group_items SET amount_cents=1", "DELETE FROM bank_match_group_items"):
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(sql)
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"):
        conn.execute(ins_group, (pid, "1000", "staging", "X", "t"))         # one group per proposal


def test_one_to_one_trigger_refuses_lines_in_an_active_split(books):
    svc, ws, conn, doc_id = books()
    svc.reconcile(ws.id, doc_id, "1000")
    pid = pending(conn, "bank_match_group")[0]["id"]
    payload = json.loads(review_queue.get_proposal(conn, pid)["payload"])
    review_queue.approve(conn, pid, "RG")
    fee = pending(conn, "bank_match")[0]["id"]
    conn.execute("UPDATE proposals SET status='approved', decided_by='rogue', decided_at='t' WHERE id=?", (fee,))
    bank = payload["bank_lines"][0]
    with pytest.raises(sqlite3.IntegrityError, match="already part of a split match"):
        conn.execute("INSERT INTO bank_matches (proposal_id, journal_line_id, account_code, bank_document_id, "
                     "bank_chunk_id, bank_line_ref, bank_date, bank_amount_cents, matched_by, matched_at) "
                     "VALUES (?,?,?,?,?,?,?,?,?,?)",
                     (fee, payload["journal_line_ids"][0], "1000", doc_id, bank["chunk_id"], "row 99",
                      bank["date"], 100000, "X", "t"))


# ------------------------------------------------------------------ unmatch
def _approve_fee_match(svc, ws, conn, doc_id):
    svc.reconcile(ws.id, doc_id, "1000")
    d = review_queue.approve(conn, pending(conn, "bank_match")[0]["id"], "RG")
    assert d.bank_match_id
    return d.bank_match_id


def test_unmatch_is_a_proposal_and_keeps_history(books):
    svc, ws, conn, doc_id = books()
    match_id = _approve_fee_match(svc, ws, conn, doc_id)
    before = counts(conn)
    pid = propose_unmatch(conn, "single", match_id, "JD", "Fee was refunded; matched to the wrong statement")
    row = review_queue.get_proposal(conn, pid)
    assert row["kind"] == "bank_unmatch" and row["status"] == "pending" and row["source"] == "user:JD"
    assert counts(conn) == before                                   # nothing undone yet
    assert recorded_matches(conn, include_undone=False)[0]["id"] == match_id
    with pytest.raises(UnmatchError, match="already waiting for review"):
        propose_unmatch(conn, "single", match_id, "JD", "again please")

    d = review_queue.approve(conn, pid, "RG", "agreed")
    assert d.status == "approved" and d.void_id and d.outcome().startswith("match undone")
    after = counts(conn)
    assert after["bank_match_voids"] == 1 and after["bank_matches"] == before["bank_matches"]   # history kept
    m = recorded_matches(conn)[0]
    assert m["undone"]["voided_by"] == "RG" and "refunded" in m["undone"]["reason"]
    assert recorded_matches(conn, include_undone=False) == []
    event = audit.recent(conn, 1)[0]
    assert event["action"] == "reconciliation.unmatched" and event["target"] == f"bank_match:{match_id}"
    with pytest.raises(UnmatchError, match="already undone"):
        propose_unmatch(conn, "single", match_id, "JD", "once more")
    assert audit.verify_chain(conn).ok


def test_freed_lines_are_matched_again_through_the_queue(books):
    svc, ws, conn, doc_id = books()
    match_id = _approve_fee_match(svc, ws, conn, doc_id)
    review_queue.approve(conn, propose_unmatch(conn, "single", match_id, "JD", "wrong statement line"), "RG")
    r = svc.reconcile(ws.id, doc_id, "1000")
    rematch = [p for p in r.proposals if p["description"] == "Monthly service fee"]
    assert rematch and rematch[0]["split"] == "re-match after an undone match" and r.undone == 1
    row = review_queue.get_proposal(conn, rematch[0]["proposal_id"])
    assert row["kind"] == "bank_match_group" and "undone" in row["rationale"]
    # A plain one-to-one proposal for the same lines is refused with a clear reason.
    old = json.loads(review_queue.list_proposals(conn, "approved")[-2]["payload"])
    assert "journal_line_id" in old
    pid = review_queue.enqueue(conn, source="user:JD", kind="bank_match", payload=old)
    blocked = review_queue.approve(conn, pid, "RG")
    assert blocked.status == "pending" and "matched_before" in {e["code"] for e in blocked.validation.errors}
    assert review_queue.approve(conn, row["id"], "RG").group_id
    text = report.render_csv(r, "Acme", {}, "RG")
    assert "1 earlier match(es) on this statement were undone" in text


def test_unmatch_cannot_be_recorded_without_approval(books):
    svc, ws, conn, doc_id = books()
    match_id = _approve_fee_match(svc, ws, conn, doc_id)
    pid = propose_unmatch(conn, "single", match_id, "JD", "wrong statement line")
    ins = ("INSERT INTO bank_match_voids (proposal_id, bank_match_id, reason, voided_by, voided_at) "
           "VALUES (?,?,?,?,?)")
    with pytest.raises(sqlite3.IntegrityError, match="approved bank_unmatch"):
        conn.execute(ins, (pid, match_id, "wrong line", "X", "t"))           # still pending
    with pytest.raises(sqlite3.IntegrityError, match="approved bank_unmatch"):
        conn.execute(ins, (1, match_id, "wrong line", "X", "t"))             # approved journal proposal
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM bank_matches")                            # history cannot be removed
    review_queue.approve(conn, pid, "RG")
    for sql in ("UPDATE bank_match_voids SET reason='changed mind'", "DELETE FROM bank_match_voids"):
        with pytest.raises(sqlite3.IntegrityError, match="history"):
            conn.execute(sql)


def test_second_unmatch_of_the_same_match_is_blocked_at_approval(books):
    svc, ws, conn, doc_id = books()
    match_id = _approve_fee_match(svc, ws, conn, doc_id)
    payload = {"bank_match_id": match_id, "reason": "duplicate request"}
    a = review_queue.enqueue(conn, source="user:JD", kind="bank_unmatch", payload=payload)
    b = review_queue.enqueue(conn, source="user:AB", kind="bank_unmatch", payload=payload)
    assert review_queue.approve(conn, a, "RG").status == "approved"
    d = review_queue.approve(conn, b, "RG")
    assert d.status == "pending" and "already_undone" in {e["code"] for e in d.validation.errors}
    assert counts(conn)["bank_match_voids"] == 1


@pytest.mark.parametrize("payload, code", [
    ({"bank_match_id": 1}, "reason_missing"),
    ({"bank_match_id": 1, "group_id": 2, "reason": "valid reason"}, "target_missing"),
    ({"bank_match_id": "1", "reason": "valid reason"}, "target_missing"),
    ({"bank_match_id": 1, "reason": "valid reason", "delete": True}, "unknown_field"),
])
def test_unmatch_validator_rules(payload, code):
    v = validate_bank_unmatch(payload, UnmatchContext({"kind": "single", "id": 1, "status": "recorded"}, False))
    assert not v.ok and code in {e["code"] for e in v.errors}


def test_unmatch_of_a_split_match_frees_every_line(books):
    svc, ws, conn, doc_id = books()
    svc.reconcile(ws.id, doc_id, "1000")
    gid = review_queue.approve(conn, pending(conn, "bank_match_group")[0]["id"], "RG").group_id
    review_queue.approve(conn, propose_unmatch(conn, "group", gid, "JD", "deposit was two separate items"), "RG")
    assert audit.recent(conn, 1)[0]["target"] == f"bank_match_group:{gid}"
    lines, bank = reconciliation.active_keys(conn)
    assert not any(ref == "row 3" for _, ref in bank)
    assert counts(conn)["bank_match_group_items"] == 3                    # history kept


def test_agent_never_reaches_the_new_writers(books, monkeypatch):
    svc, ws, conn, doc_id = books()

    def forbidden(*a, **k):
        raise AssertionError("agent reached a decision/write function")

    for target, name in ((review_queue, "approve"), (reconciliation, "_record_approved_group"),
                         (reconciliation, "_record_approved_unmatch"), (review_queue, "_record_approved_group"),
                         (review_queue, "_record_approved_unmatch"), (ledger, "_post_approved_entry")):
        monkeypatch.setattr(target, name, forbidden)
    before = counts(conn)
    assert len(svc.reconcile(ws.id, doc_id, "1000").proposals) == 4
    assert counts(conn) == before


def test_batch_approval_reports_split_and_unmatch_outcomes(books):
    svc, ws, conn, doc_id = books()
    match_id = _approve_fee_match(svc, ws, conn, doc_id)
    un = propose_unmatch(conn, "single", match_id, "JD", "wrong statement line")
    ids = [r["id"] for r in pending(conn, "bank_match_group")] + [un]
    result = review_queue.approve_batch(conn, ids, "RG")
    assert [i.outcome for i in result.items] == ["approved"] * 3
    assert [i.detail.split(" #")[0] for i in result.items] == ["split match", "split match", "match undone (kept in the history)"]


# ---------------------------------------------------------------- migration
def test_v4_database_upgrades_to_v5_keeping_every_proposal_and_trigger(settings):
    v4 = (Path(__file__).parent / "fixtures" / "client_schema_v4.sql").read_text(encoding="utf-8")
    ws = WorkspaceManager(settings).create("V4 Co")
    ws.db_path.unlink()
    for suffix in ("-wal", "-shm"):
        Path(str(ws.db_path) + suffix).unlink(missing_ok=True)
    conn = db.connect(ws.db_path)
    conn.executescript(v4)
    conn.execute("PRAGMA user_version = 4")
    with db.transaction(conn):
        conn.execute("INSERT INTO meta VALUES ('client_id', ?)", (ws.id,))
        conn.execute("INSERT INTO accounts (code, name, type) VALUES ('1000','Cash','asset'), ('6100','Fees','expense')")
        audit.record(conn, "RG", "workspace.created", f"client:{ws.id}")
    fee = {"date": "2026-03-20", "memo": "fee", "lines": [{"account": "6100", "debit": "25.00"},
                                                          {"account": "1000", "credit": "25.00"}]}
    posted = review_queue.enqueue(conn, source="user:JD", kind="journal_entry", payload=fee)
    review_queue.approve(conn, posted, "RG")
    waiting = review_queue.enqueue(conn, source="user:JD", kind="journal_entry", payload=fee)
    norm = lambda c: {r[0]: re.sub(r"\s+", " ", r[1]) for r in  # noqa: E731
                      c.execute("SELECT name, sql FROM sqlite_master WHERE type='trigger'")}
    before, rows = norm(conn), [tuple(r) for r in conn.execute("SELECT * FROM proposals ORDER BY id")]
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO proposals (created_at, source, kind, payload) VALUES ('t','user:x','bank_unmatch','{}')")
    conn.close()

    conn = ws.connect()
    assert db.schema_version(conn) == db.SCHEMA_VERSION == 5
    assert [tuple(r) for r in conn.execute("SELECT * FROM proposals ORDER BY id")] == rows
    after = norm(conn)
    assert {k: after[k] for k in before} == before
    assert len(list(ws.root.glob("client.sqlite3.v4-backup-*"))) == 1
    assert audit.verify_chain(conn).ok and audit.recent(conn, 1)[0]["action"] == "schema.migrated"
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    for sql in ("UPDATE proposals SET payload='{}' WHERE id=1", "DELETE FROM proposals"):
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(sql)
    assert review_queue.approve(conn, waiting, "RG").status == "approved"
    pid = review_queue.enqueue(conn, source="user:JD", kind="bank_unmatch", payload={"bank_match_id": 1, "reason": "x"})
    assert review_queue.get_proposal(conn, pid)["kind"] == "bank_unmatch"


# ------------------------------------------------------------------ display
def test_queue_review_and_match_screens_describe_the_new_kinds(books):
    from private_ledger.entries.common import read_chart
    from private_ledger.ui import queries as q
    from private_ledger.ui.components import describe_event
    from private_ledger.ui.review_view import proposal_summary_md

    svc, ws, conn, doc_id = books()
    match_id = _approve_fee_match(svc, ws, conn, doc_id)
    rows = q.queue_rows(ws, "Pending", "Bank matches")
    assert [r[3] for r in rows] == ["Split match", "Split match"] and all(r[5] == "Passes" for r in rows)
    assert rows[0][7].startswith("Mobile deposit two checks ↔ journal entries #") and rows[0][8] == "1,500.00"
    group = dict(review_queue.get_proposal(conn, rows[0][0]))
    md = proposal_summary_md(group, read_chart(ws), None, q.live_validation(ws, group), q.review_context(ws, group))
    assert "Split match" in md and "the two sides agree" in md and "does not create or change any journal entry" in md

    un = propose_unmatch(conn, "single", match_id, "JD", "matched to the wrong statement")
    assert q.queue_rows(ws, "Pending", "Undo match")[0][7] == f"Undo match #{match_id}: matched to the wrong statement"
    assert q.match_rows(ws)[0][-1] == f"Undo pending (#{un})"
    row = dict(review_queue.get_proposal(conn, un))
    md = proposal_summary_md(row, read_chart(ws), None, q.live_validation(ws, row), q.review_context(ws, row))
    assert "Undo a recorded match" in md and "is not deleted" in md and "Monthly service fee" in md
    assert q.dashboard(ws).pending_matches == 3

    review_queue.approve(conn, un, "RG")
    assert q.match_rows(ws)[0][-1] == "Undone by RG" and q.match_rows(ws)[0][0] == f"M{match_id}"
    ev = audit.recent(conn, 1)[0]
    assert describe_event(ev["action"], ev["target"], ev["details"]).startswith(f"Undid bank match #{match_id}")
    gid = review_queue.approve(conn, rows[0][0], "RG").group_id
    ev = audit.recent(conn, 1)[0]
    assert describe_event(ev["action"], ev["target"], ev["details"]) == \
        f"Recorded split match #{gid}: 1 statement line = 2 ledger lines (1,500.00)"


def test_errors_are_described_in_plain_words():
    from private_ledger.entries.common import describe_errors
    v = validate_bank_match_group({"account": "1000", "journal_line_ids": [1, 2],
                                   "bank_lines": [_bank("row 2", "1400.00")]}, _ctx(LINES, CHUNK))
    text = describe_errors(v.errors)
    assert "statement line 1 amount: amount does not appear in the cited statement text" in text
    assert not any("bank_lines" in t or "journal_line_ids" in t or "bank_match_group" in t for t in text)
    assert describe_errors([{"where": "journal_line_ids[7]", "message": "m"}]) == ["ledger line 7: m"]
