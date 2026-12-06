"""Every agent run leaves a detailed audit event, shown in plain language on the Agent activity log;
no agent module can reach a decision, posting or matching writer (static check)."""

import ast
import json
from pathlib import Path

from conftest import FakeChat, FakeEmbedder
from private_ledger import practice
from private_ledger.controls import audit, review_queue
from private_ledger.services import Services
from private_ledger.ui import queries as q

REQUIRED = {"instruction", "outcome", "proposal_ids", "sources"}
AGENTS = Path(__file__).resolve().parents[1] / "private_ledger" / "agents"


def test_every_agent_records_instruction_sources_outcome_and_proposals(settings, tmp_path):
    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(),
                   complete_fn=lambda m, s: '{"decision": "no_entry", "reason": "not enough evidence"}')
    res = practice.create_practice_workspace(svc, "RG")
    ws = svc.workspace(res.client_id)
    conn = ws.connect()
    review_queue.approve_batch(conn, [p["id"] for p in review_queue.list_proposals(conn)], "RG")
    doc = conn.execute("SELECT id FROM documents").fetchone()["id"]
    r = svc.reconcile(ws.id, doc, "1000")
    svc.suggest_exception_entries(ws.id, r.exceptions, "1000")
    svc.draft_entry(ws.id, "Record the March interest earned")
    svc.summarize_document(ws.id, doc)
    svc.review_anomalies(ws.id)
    svc.month_end_checklist(ws.id, "2026-03")
    runs = conn.execute("SELECT target, details FROM audit_log WHERE action = 'agent.run'").fetchall()
    agents = {r["target"] for r in runs}
    assert agents >= {"agent:reconciliation-matcher", "agent:exception-drafter", "agent:journal-drafter",
                      "agent:document-summarizer", "agent:anomaly-reviewer", "agent:month-end-checklist"}
    for r in runs:
        missing = REQUIRED - set(json.loads(r["details"]))
        assert not missing, (r["target"], missing)

    rows = q.agent_activity_rows(ws)
    by_agent = {row[1]: row for row in rows}
    assert {"Journal drafter", "Reconciliation matcher", "Exception drafter", "Anomaly reviewer",
            "Document summarizer", "Month-end checklist"} <= set(by_agent)
    declined = next(row for row in rows if row[1] == "Journal drafter")
    assert declined[4] == "Declined" and declined[6].startswith("No proposal made:")
    matcher = by_agent["Reconciliation matcher"]
    assert matcher[3].startswith("Match statement 'practice_bank_statement.csv'") and matcher[5]
    assert audit.verify_chain(conn).ok


def test_no_agent_module_names_a_decision_posting_or_matching_writer():
    forbidden = {"approve", "reject", "approve_batch", "_post_approved_entry", "_record_approved_match",
                 "_record_approved_group", "_record_approved_unmatch", "set_period_lock", "import_chart",
                 "propose_unmatch", "anchor_checkpoint"}
    for path in AGENTS.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            name = node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name) else None
            if isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    assert alias.name not in forbidden, (path.name, alias.name)
            assert name not in forbidden, (path.name, name)
        text = path.read_text(encoding="utf-8")
        for table in ("INSERT INTO", "UPDATE ", "DELETE FROM", "DROP "):
            assert table not in text, (path.name, table)
