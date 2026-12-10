"""Every reference on the screens is a link: linked tables, proposal details, cards, attention."""

import json

import pytest

from conftest import FakeChat, FakeEmbedder
from test_automation import RouterLLM
from private_ledger import navigation as nav
from private_ledger import practice
from private_ledger.agents import month_end
from private_ledger.controls import review_queue
from private_ledger.services import Services
from private_ledger.ui import components as ui
from private_ledger.ui import linked
from private_ledger.ui import queries as q
from private_ledger.ui.review_view import proposal_summary_md

NO_ENTRY = '{"decision": "no_entry", "reason": "unclear"}'


@pytest.fixture
def books(settings):
    def make(complete=None):
        svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat(), complete_fn=complete or RouterLLM())
        ws = svc.workspace(practice.create_practice_workspace(svc, "RG").client_id)
        conn = ws.connect()
        review_queue.approve_batch(conn, [p["id"] for p in review_queue.list_proposals(conn)], "RG")
        return svc, ws, conn, conn.execute("SELECT id FROM documents").fetchone()["id"]
    return make


def test_chart_trial_balance_and_journal_link_accounts(books):
    svc, ws, conn, doc = books()
    from private_ledger.controls import chart
    rows = linked.coa_rows([[r["code"], r["name"], r["type"], "yes", "yes" if r["used"] else ""]
                            for r in chart.chart_rows(conn)])
    cash = next(r for r in rows if "account:1000" in r[0])
    assert cash[4] == "[yes: view postings](#nav:account:1000)"
    unused = next(r for r in rows if r[4] == "")
    assert "#nav:" not in unused[0]                                   # no postings: nothing to open
    tb = linked.tb_rows(q.trial_balance_rows(ws))
    assert tb[0][0].startswith("[1000](#nav:account:1000)")
    entries = q.posted_journal(ws)
    jr = linked.journal_rows(entries, account="1000")
    assert "**[1000 Operating cash](#nav:account:1000)**" in jr[0][3]
    assert linked.journal_line_rows(entries[0])[0][1].startswith("[")


def test_activity_audit_and_reconciliation_tables_link_their_references(books):
    svc, ws, conn, doc = books()
    r = svc.prepare_period_close(ws.id, "2026-03-01", "2026-03-31")
    rows = linked.agent_rows(ws, r.batch_id)
    assert rows and all(r.batch_id in row[1] for row in rows)
    assert f"[{r.batch_id}](#nav:run:{r.batch_id})" in rows[0][1]
    assert any("#nav:proposal:" in row[5] for row in rows)
    audit = linked.audit_rows(ws)
    targets = " ".join(row[4] for row in audit)
    assert "(#nav:proposal:" in targets and "(#nav:document:" in targets and "(#nav:entry:" in targets
    pr = r.preparation.statements[0].result
    m = linked.match_rows(pr.recon.proposals)
    assert m[0][0].startswith("[\\#") and "#nav:entry:" in m[0][4]
    o = linked.outstanding_rows(pr.recon.outstanding)
    assert o[0][0].startswith("[\\#") and "#nav:entry:" in o[0][0]
    order = linked.order_rows(r.priority, with_origin=True)
    assert order[0][1].startswith("[\\#") and f"#nav:run:{r.batch_id}" in order[0][-1]


def test_proposal_details_link_everything_and_offer_note_actions(books):
    svc, ws, conn, doc = books(lambda m, s: NO_ENTRY)
    pr = svc.process_statement(ws.id, doc, "1000")
    from private_ledger import actions
    row = dict(review_queue.get_proposal(conn, pr.note_proposal_ids[0]))
    ctx = q.review_context(ws, row)
    ctx["accounts"], ctx["documents"] = nav.context(ws)
    ctx["actions"] = actions.for_proposal(ws, row)
    md = proposal_summary_md(row, {}, None, None, ctx)
    assert f"[practice\\_bank\\_statement.csv](#nav:document:{doc})" in md
    assert "**One click**" in md and "(#nav:act:draft_line:" in md and "(#nav:act:sketch_line:" in md
    match = dict(review_queue.get_proposal(conn, pr.match_proposal_ids[0]))
    md = proposal_summary_md(match, {}, None, None, {"ledger_line": None})
    assert "#nav:" in md                                              # ledger citation links the entry


def test_close_package_card_and_attention_carry_links_and_safe_fixes(books):
    svc, ws, conn, doc = books(lambda m, s: NO_ENTRY)
    svc.reconcile(ws.id, doc, "1000")
    from private_ledger.reports import close_package
    pkg = close_package.build_package(ws, "2026-03-01", "2026-03-31", q.priority_items(ws))
    html = ui.close_package_html(pkg, *nav.context(ws))
    assert 'href="#nav:act:draft_line:' in html and "Draft Entry for This Line" in html
    assert 'href="#nav:account:1000"' in html and f'href="#nav:recon:{doc}:1000"' in html
    a = q.attention(ws)
    card = ui.attention_card(a.high, a.lines, a.last_run, a.readiness, a.period, a.links, a.run_id)
    assert f'href="#nav:recon:{doc}:1000"' in card
    assert len(a.links) == len(a.lines)


def test_checklist_rows_and_messages_link(books):
    svc, ws, conn, doc = books()
    cl = month_end.build_checklist(ws, "2026-03")
    rows = linked.checklist_rows(ws, cl, {"done": "Done", "open": "Open", "attention": "Attention"})
    assert len(rows[0]) == 5 and all("#nav:" in r[3] for r in rows if r[3])
    banner = ui.banner("success", "Done", "Proposal #8 queued; recorded in the audit trail as event #3.")
    assert 'href="#nav:proposal:8"' in banner and 'href="#nav:screen:audit"' in banner
    d = nav.resolve(ws, "docname:practice_bank_statement.csv")
    assert d.ok and d.document == doc
    assert not nav.resolve(ws, "docname:missing.pdf").ok
