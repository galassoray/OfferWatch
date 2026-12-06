"""Independent audit checkpoints detect a consistent rewrite of a client's whole audit chain,
which the hash chain alone cannot."""

import hashlib
import json
import sqlite3

import pytest

from private_ledger.controls import audit, checkpoints, review_queue
from private_ledger.reports import trial_balance as tb_report
from private_ledger.ui import queries as q

FEE = {"date": "2026-04-28", "memo": "Bank fee", "lines": [{"account": "6100", "debit": "25.00"},
                                                           {"account": "1000", "credit": "25.00"}]}


@pytest.fixture
def ws(services):
    w = services.workspaces.create("Acme Plumbing")
    conn = w.connect()
    review_queue.approve(conn, review_queue.enqueue(conn, source="user:JD", kind="journal_entry", payload=FEE), "RG")
    return w


def rewrite_whole_chain(conn, change):
    """What an attacker with file access could do: drop the guards, edit history, re-hash everything."""
    conn.execute("DROP TRIGGER audit_no_update")
    rows = [dict(r) for r in conn.execute("SELECT * FROM audit_log ORDER BY seq")]
    change(rows)
    prev = audit.GENESIS
    for r in rows:
        r["prev_hash"] = prev
        r["hash"] = audit._row_hash(prev, r["ts"], r["actor"], r["action"], r["target"], r["details"])
        conn.execute("UPDATE audit_log SET actor=?, details=?, prev_hash=?, hash=? WHERE seq=?",
                     (r["actor"], r["details"], r["prev_hash"], r["hash"], r["seq"]))
        prev = r["hash"]


def test_exports_record_a_checkpoint_in_the_separate_registry_and_print_it(services, ws, tmp_path):
    out = tb_report.export_csv(ws, q.trial_balance(ws), "RG", tmp_path, audit.utc_now())
    cps = services.workspaces.checkpoints(ws.id)
    conn = ws.connect()
    assert len(cps) == 1 and cps[0] == {**checkpoints.head(conn), "reason": f"trial_balance.exported {out.saved.name}",
                                        "ts": cps[0]["ts"], "reg_seq": cps[0]["reg_seq"]}
    printed = [ln for ln in out.saved.read_text(encoding="utf-8-sig").splitlines() if ln.startswith("Audit checkpoint")]
    assert printed and "event #" in printed[0] and "hash " in printed[0]
    assert services.workspaces.registry_audit_ok().ok
    assert checkpoints.check(conn, cps).ok


def test_a_consistent_rewrite_passes_the_hash_chain_but_fails_the_checkpoints(services, ws):
    cp = services.workspaces.anchor(ws, "RG", "test")
    conn = ws.connect()

    def blame_someone_else(rows):
        for r in rows:
            if r["action"] == "proposal.approved":
                r["actor"] = "XX"
    rewrite_whole_chain(conn, blame_someone_else)
    assert audit.verify_chain(conn).ok                                # the chain alone is fooled
    result = checkpoints.check(conn, services.workspaces.checkpoints(ws.id))
    assert not result.ok and f"event #{cp['seq']} no longer has the recorded hash" in result.problems[0]


def test_truncated_history_fails_the_checkpoints(services, ws):
    services.workspaces.anchor(ws, "RG", "before truncation")
    conn = ws.connect()
    conn.execute("DROP TRIGGER audit_no_delete")
    conn.execute("DELETE FROM audit_log WHERE seq = (SELECT MAX(seq) FROM audit_log)")
    assert audit.verify_chain(conn).ok                                # removing the tail leaves a valid chain
    result = checkpoints.check(conn, services.workspaces.checkpoints(ws.id))
    assert not result.ok and "is missing" in result.problems[0]


def test_checkpoints_are_per_client_and_honest_on_an_untouched_chain(services, ws):
    other = services.workspaces.create("Other Co")
    services.workspaces.anchor(ws, "RG", "a")
    services.workspaces.anchor(other, "RG", "b")
    review_queue.enqueue(ws.connect(), source="user:JD", kind="journal_entry", payload=FEE)   # chain grows: fine
    for w in (ws, other):
        cps = services.workspaces.checkpoints(w.id)
        assert len(cps) == 1 and checkpoints.check(w.connect(), cps).ok
    assert checkpoints.label(None) == "no events yet"
    # The registry entry itself is protected by the registry's own append-only chain.
    reg = sqlite3.connect(services.settings.registry_path)
    with pytest.raises(sqlite3.IntegrityError):
        reg.execute("UPDATE audit_log SET details = '{}' WHERE action = 'audit.anchored'")
    row = reg.execute("SELECT details FROM audit_log WHERE action='audit.anchored' ORDER BY seq LIMIT 1").fetchone()
    assert len(json.loads(row[0])["hash"]) == len(hashlib.sha256().hexdigest())
