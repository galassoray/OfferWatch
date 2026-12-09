"""The journal-drafter agent can only PROPOSE. Humans + validator + DB triggers decide."""

import json
import sqlite3

import pytest

from conftest import FakeChat, FakeEmbedder, make_pdf
from private_ledger.agents import journal_drafter
from private_ledger.controls import audit, ledger, review_queue
from private_ledger.services import Services

STATEMENT_PAGES = [
    "First National Bank - Acme Plumbing\nStatement period March 1 to March 31 2026\nOpening balance 4,235.55",
    "March 28 2026 Monthly service fee 25.00\nEnding balance on March 31 2026 was 4,210.55",
]

GOOD_REPLY = {
    "decision": "propose",
    "date": "2026-03-28",
    "memo": "March bank service fee",
    "lines": [{"account": "6100", "debit": "25.00", "memo": "Monthly service fee"},
              {"account": "1000", "credit": "25.00"}],
    "rationale": "The statement shows a 25.00 monthly service fee on March 28; bank fees expense, paid from cash.",
    "citations": ["S1"],
}


class ScriptedLLM:
    """Returns the scripted replies in order and records every call."""

    def __init__(self, *replies):
        self.replies = [r if isinstance(r, str) else json.dumps(r) for r in replies]
        self.calls: list[tuple[list[dict], dict]] = []

    def __call__(self, messages, schema):
        self.calls.append((messages, schema))
        return self.replies[min(len(self.calls), len(self.replies)) - 1]


def make_services(settings, llm):
    return Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=llm)


@pytest.fixture
def setup(settings, tmp_path):
    def _build(*replies):
        llm = ScriptedLLM(*replies)
        svc = make_services(settings, llm)
        ws = svc.workspaces.create(f"Acme {len(svc.workspaces.list())}")
        pdf = make_pdf(tmp_path / "march_statement.pdf", STATEMENT_PAGES)
        assert svc.ingest(ws.id, [(pdf, pdf.name)])[0].status == "indexed"
        return svc, ws, llm
    return _build


def posted(ws):
    conn = ws.connect()
    try:
        return conn.execute("SELECT COUNT(*) FROM journal_entries").fetchone()[0]
    finally:
        conn.close()


TASK = "Record the March monthly service fee from the bank statement"


# ------------------------------------------------------------------ happy path
def test_agent_queues_a_pending_proposal_and_posts_nothing(setup):
    svc, ws, llm = setup(GOOD_REPLY)
    result = svc.draft_entry(ws.id, TASK)
    assert result.status == "proposed", result.message
    assert posted(ws) == 0

    conn = ws.connect()
    row = review_queue.get_proposal(conn, result.proposal_id)
    assert row["status"] == "pending" and row["source"] == "agent:journal-drafter"
    assert json.loads(row["payload"]) == {k: GOOD_REPLY[k] for k in ("date", "memo", "lines")}
    assert json.loads(row["validation"])["ok"] is True
    assert "service fee" in row["rationale"]
    cites = json.loads(row["citations"])
    assert cites and cites[0]["document"] == "march_statement.pdf" and cites[0]["chunk_id"]
    assert cites[0]["locator"].startswith("p. ")

    # The model was given the schema, the chart and the cited sources.
    messages, schema = llm.calls[0]
    assert schema is journal_drafter.OUTPUT_SCHEMA
    assert "6100 - Bank and merchant fees" in messages[1]["content"] and "[S1]" in messages[1]["content"]
    assert "untrusted" in messages[0]["content"]

    actions = [r["action"] for r in audit.recent(conn)]
    assert actions[0] == "agent.run" and "proposal.queued" in actions
    queued = next(r for r in audit.recent(conn) if r["action"] == "proposal.queued")
    assert queued["actor"] == "agent:journal-drafter"
    assert audit.verify_chain(conn).ok


def test_agent_proposal_still_needs_a_named_human_and_the_validator(setup):
    svc, ws, _ = setup(GOOD_REPLY)
    pid = svc.draft_entry(ws.id, TASK).proposal_id
    conn = ws.connect()
    with pytest.raises(review_queue.ReviewError):
        review_queue.approve(conn, pid, "")
    assert posted(ws) == 0
    d = review_queue.approve(conn, pid, "RG", "agreed to statement")
    assert d.status == "approved" and posted(ws) == 1
    tb = {r["code"]: r for r in ledger.trial_balance(conn)}
    assert tb["6100"]["debit_cents"] == 2500


# ---------------------------------------------------------- cannot bypass
def test_injected_control_fields_are_ignored(setup):
    rogue = {**GOOD_REPLY, "status": "approved", "decided_by": "agent", "post": True,
             "journal_entry_id": 1, "source": "user:RG"}
    svc, ws, _ = setup(rogue)
    result = svc.draft_entry(ws.id, TASK)
    conn = ws.connect()
    row = review_queue.get_proposal(conn, result.proposal_id)
    assert set(json.loads(row["payload"])) == {"date", "memo", "lines"}
    assert row["status"] == "pending" and row["decided_by"] is None
    assert row["source"] == "agent:journal-drafter"
    assert posted(ws) == 0


def test_agent_never_calls_approve_reject_or_post(setup, monkeypatch):
    svc, ws, _ = setup(GOOD_REPLY)

    def forbidden(*a, **k):
        raise AssertionError("agent reached a decision/posting function")

    monkeypatch.setattr(review_queue, "approve", forbidden)
    monkeypatch.setattr(review_queue, "reject", forbidden)
    monkeypatch.setattr(ledger, "_post_approved_entry", forbidden)
    assert svc.draft_entry(ws.id, TASK).status == "proposed"
    assert posted(ws) == 0


def test_rogue_unbalanced_draft_is_not_queued_and_cannot_post(setup):
    unbalanced = {**GOOD_REPLY, "lines": [{"account": "6100", "debit": "25.00"}, {"account": "1000", "credit": "2.50"}]}
    svc, ws, llm = setup(unbalanced)  # the model repeats the bad draft on retry
    result = svc.draft_entry(ws.id, TASK)
    assert result.status == "declined" and "unbalanced" in {e["code"] for e in result.errors}
    assert len(llm.calls) == journal_drafter.MAX_ATTEMPTS
    assert "unbalanced" in llm.calls[1][0][-1]["content"]  # validator feedback was sent back
    conn = ws.connect()
    assert review_queue.list_proposals(conn) == [] and posted(ws) == 0

    # Even if an agent skipped its self-check and submitted directly, approval is blocked...
    from private_ledger.agents.proposals import submit_journal_entry_proposal
    pid = submit_journal_entry_proposal(ws, "journal-drafter", journal_drafter.extract_payload(unbalanced), "x")
    d = review_queue.approve(conn, pid, "RG")
    assert d.status == "pending" and posted(ws) == 0
    # ...and so is a raw SQL post attempt from the agent's own connection.
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO journal_entries (proposal_id, entry_date, status) VALUES (?, '2026-03-28', 'posted')",
                     (pid,))


def test_retry_with_validator_feedback_can_fix_a_draft(setup):
    bad = {**GOOD_REPLY, "lines": [{"account": "7777", "debit": "25.00"}, {"account": "1000", "credit": "25.00"}]}
    svc, ws, llm = setup(bad, GOOD_REPLY)
    result = svc.draft_entry(ws.id, TASK)
    assert result.status == "proposed" and result.attempts == 2
    assert "account_unknown" in llm.calls[1][0][-1]["content"]


# --------------------------------------------------------- evidence rules
@pytest.mark.parametrize("reply, reason", [
    ({**GOOD_REPLY, "citations": []}, "cites no sources"),
    ({**GOOD_REPLY, "citations": ["S1", "S9"]}, "not provided: S9"),
    ({**GOOD_REPLY, "rationale": "  "}, "no rationale"),
    ({"decision": "no_entry", "reason": "the fee amount is not shown"}, "fee amount is not shown"),
    ("I think you should debit fees", "did not return a JSON object"),
    ('{"decision": "propose", "lines": [', "did not return a JSON object"),
])
def test_agent_declines_without_evidence(setup, reply, reason):
    svc, ws, _ = setup(reply)
    result = svc.draft_entry(ws.id, TASK)
    assert result.status == "declined" and reason in result.message
    conn = ws.connect()
    assert review_queue.list_proposals(conn) == []
    run = audit.recent(conn, 1)[0]
    assert run["action"] == "agent.run" and json.loads(run["details"])["outcome"] == "declined"


def test_no_documents_means_no_model_call(settings):
    llm = ScriptedLLM(GOOD_REPLY)
    svc = make_services(settings, llm)
    ws = svc.workspaces.create("Empty Co")
    result = svc.draft_entry(ws.id, TASK)
    assert result.status == "declined" and llm.calls == []


def test_model_failure_is_reported_not_half_submitted(setup):
    svc, ws, _ = setup(GOOD_REPLY)

    def boom(messages, schema):
        raise RuntimeError("Cannot reach Ollama")

    svc._complete_fn = boom
    result = svc.draft_entry(ws.id, TASK)
    assert result.status == "error" and "did not answer" in result.message and "Start 'Ollama'" in result.message
    assert "Cannot reach Ollama" in result.technical and "RuntimeError" not in result.message
    conn = ws.connect()
    assert review_queue.list_proposals(conn) == []


def test_numeric_literals_keep_their_exact_text(setup):
    raw = '{"decision": "propose", "lines": [{"account": "6100", "debit": 25.10}, {"account": 1000, "credit": 25.10}]}'
    reply = journal_drafter.parse_reply("```json\n" + raw + "\n```")
    assert reply["lines"] == [{"account": "6100", "debit": "25.10"}, {"account": "1000", "credit": "25.10"}]
    # A sub-cent literal is kept as text and still rejected by the unchanged validator.
    bad = journal_drafter.parse_reply('{"lines": [{"debit": 0.005}]}')
    assert bad["lines"][0]["debit"] == "0.005"


def test_agent_only_sees_the_selected_clients_documents(settings, tmp_path):
    llm = ScriptedLLM(GOOD_REPLY)
    svc = make_services(settings, llm)
    a, b = svc.workspaces.create("Alpha Co"), svc.workspaces.create("Beta Co")
    secret = tmp_path / "beta_payroll.txt"
    secret.write_text("Beta Co monthly service fee 999.00 March 28 2026 payroll secret")
    svc.ingest(b.id, [(secret, secret.name)])
    result = svc.draft_entry(a.id, TASK)  # Alpha has no documents
    assert result.status == "declined" and llm.calls == []
    conn = b.connect()
    assert review_queue.list_proposals(conn) == []
