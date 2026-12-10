import json
import os
import stat

import pytest

from conftest import FakeChat, FakeEmbedder, make_pdf
from private_ledger.controls import audit
from private_ledger.ingest.pipeline import list_documents
from private_ledger.llm.ollama import OllamaUnavailable
from private_ledger.privacy import blocked_attempts
from private_ledger.rag.answer import check_citations
from private_ledger.services import Services

CSV = """Date,Description,Amount,Balance
2026-03-01,Opening balance,,5000.00
2026-03-03,ACH Payroll Gusto,-1250.00,3750.00
2026-03-15,Deposit customer Smith,600.00,4350.00
2026-03-28,Monthly service fee,-25.00,4325.00
2026-03-31,Interest earned,0.55,4325.55
"""


def upload(services, client_id, path):
    return services.ingest(client_id, [(path, path.name)])[0]


def test_pdf_and_csv_indexed_with_citations(services, tmp_path, fake_chat):
    ws = services.workspaces.create("Acme Plumbing")
    pdf = make_pdf(tmp_path / "march_statement.pdf", [
        "First National Bank statement for Acme Plumbing\nStatement period March 1 to March 31 2026",
        "Ending balance on March 31 2026 was 4,210.55\nService fee 25.00 charged March 28",
    ])
    csv_path = tmp_path / "bank_export.csv"
    csv_path.write_text(CSV, encoding="utf-8")

    r1, r2 = upload(services, ws.id, pdf), upload(services, ws.id, csv_path)
    assert (r1.status, r2.status) == ("indexed", "indexed"), (r1, r2)

    docs = {d["original_name"]: d for d in list_documents(ws)}
    assert docs["march_statement.pdf"]["units"] == 2
    assert docs["bank_export.csv"]["units"] == 5
    stored = ws.documents_dir / f"{docs['march_statement.pdf']['sha256']}.pdf"
    assert stored.exists() and not os.stat(stored).st_mode & stat.S_IWUSR  # read-only evidence copy

    *_, (text, final) = list(services.ask(ws.id, "What was the ending balance on March 31?"))
    assert final is not None and final.cited == ["S1"]
    top = final.sources[0]
    assert top.document == "march_statement.pdf" and top.label == "p. 2"
    # The model saw the sources, the system rules, and the question.
    sent = fake_chat.calls[-1]
    assert sent[0]["role"] == "system" and "[S1] march_statement.pdf (p. 2)" in sent[-1]["content"]

    *_, (_, final_csv) = list(services.ask(ws.id, "monthly service fee amount"))
    assert any(s.document == "bank_export.csv" and s.label.startswith("row") for s in final_csv.sources)

    conn = ws.connect()
    assert conn.execute("SELECT COUNT(*) FROM chat_log").fetchone()[0] == 2
    actions = [r["action"] for r in audit.recent(conn)]
    assert {"document.uploaded", "document.parsed", "document.indexed", "chat.answered"} <= set(actions)
    assert audit.verify_chain(conn).ok


def test_clients_are_isolated(services, tmp_path):
    a = services.workspaces.create("Alpha Co")
    b = services.workspaces.create("Beta Co")
    pa = tmp_path / "alpha.txt"
    pa.write_text("Alpha secret: payroll vendor is Gusto, invoice 1001 for 9,999.00")
    pb = tmp_path / "beta.txt"
    pb.write_text("Beta secret: payroll vendor is ADP, invoice 2002 for 1,234.00")
    assert upload(services, a.id, pa).status == "indexed"
    assert upload(services, b.id, pb).status == "indexed"

    *_, (_, fa) = list(services.ask(a.id, "who is the payroll vendor invoice"))
    *_, (_, fb) = list(services.ask(b.id, "who is the payroll vendor invoice"))
    assert fa.sources and all(s.document == "alpha.txt" for s in fa.sources)
    assert fb.sources and all(s.document == "beta.txt" for s in fb.sources)
    assert services.store(a).count() == services.store(b).count() == 1
    assert a.vectors_dir != b.vectors_dir


def test_duplicates_rejections_and_failures(services, tmp_path):
    ws = services.workspaces.create("Acme")
    p = tmp_path / "notes.txt"
    p.write_text("Accrual for March utilities 310.00")
    assert upload(services, ws.id, p).status == "indexed"
    assert upload(services, ws.id, p).status == "duplicate"

    exe = tmp_path / "tool.exe"
    exe.write_bytes(b"MZ")
    assert upload(services, ws.id, exe).status == "rejected"

    fake_pdf = tmp_path / "fake.pdf"
    fake_pdf.write_bytes(b"not a pdf at all")
    res = upload(services, ws.id, fake_pdf)
    assert res.status == "failed" and "PDF" in res.message

    blank = make_pdf(tmp_path / "scan.pdf", [""])
    res = upload(services, ws.id, blank)
    assert res.status == "failed" and "OCR" in res.message

    tricky = tmp_path / "x.txt"
    tricky.write_text("traversal attempt content")
    res = services.ingest(ws.id, [(tricky, "..\\..\\evil.txt")])[0]
    assert res.name == "evil.txt" and res.status == "indexed"


class DownEmbedder(FakeEmbedder):
    up = False

    def embed_documents(self, texts):
        if not self.up:
            raise OllamaUnavailable("Cannot reach Ollama")
        return super().embed_documents(texts)


def test_ollama_down_keeps_document_for_retry(settings, tmp_path):
    emb = DownEmbedder()
    svc = Services(settings, embedder=emb, chat_fn=FakeChat())
    ws = svc.workspaces.create("Acme")
    p = tmp_path / "a.csv"
    p.write_text(CSV)
    res = upload(svc, ws.id, p)
    assert res.status == "parsed" and "not yet searchable" in res.message
    emb.up = True
    assert [r.status for r in svc.index_pending(ws.id)] == ["indexed"]
    assert list_documents(ws)[0]["status"] == "indexed"


def test_no_sources_means_no_llm_call(services, fake_chat):
    ws = services.workspaces.create("Empty Co")
    *_, (text, final) = list(services.ask(ws.id, "anything?"))
    assert final.sources == [] and "could not find" in text
    assert fake_chat.calls == []


def test_embedding_model_change_requires_rebuild(settings, tmp_path):
    svc = Services(settings, embedder=FakeEmbedder(), chat_fn=FakeChat())
    ws = svc.workspaces.create("Acme")
    p = tmp_path / "a.txt"
    p.write_text("Rent paid 2,000.00 to Landlord LLC")
    upload(svc, ws.id, p)

    class OtherEmbedder(FakeEmbedder):
        model_id = "other-embed"

    svc2 = Services(settings, embedder=OtherEmbedder(), chat_fn=FakeChat())
    with pytest.raises(Exception, match="Rebuild the Search Index"):
        list(svc2.ask(ws.id, "rent"))
    results = svc2.rebuild_index(ws.id)
    assert [r.status for r in results] == ["indexed"]
    *_, (_, final) = list(svc2.ask(ws.id, "rent"))
    assert final.sources


def test_citation_checker_flags_invented_sources():
    from private_ledger.rag.answer import Source

    srcs = [Source("S1", "c1", "a.pdf", "p. 1", 0.9, "x"), Source("S2", "c2", "a.pdf", "p. 2", 0.8, "y")]
    assert check_citations("Fee was 25 [S2][S2] and 30 [S7].", srcs) == (["S2"], ["S7"])


def test_nothing_tried_to_reach_the_internet():
    assert blocked_attempts() == []
