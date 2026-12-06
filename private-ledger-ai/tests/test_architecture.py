"""Layering rules, checked statically.

* The control layer (validation, review queue, ledger, audit) never imports the
  LLM, RAG or agent code: the LLM cannot reach inside the validator.
* Nothing outside controls/ imports the ledger write path or calls approve().
* Agents may only use review_queue.enqueue (via agents/proposals.py).
"""

import ast
from pathlib import Path

PKG = Path(__file__).resolve().parents[1] / "private_ledger"


def modules(sub: str):
    for path in (PKG / sub).rglob("*.py"):
        yield path, ast.parse(path.read_text(encoding="utf-8"))


def imported_names(tree) -> set[str]:
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
            names.update(f"{node.module}.{a.name}" for a in node.names)
    return names


def test_controls_do_not_import_llm_rag_or_agents():
    for path, tree in modules("controls"):
        bad = [n for n in imported_names(tree)
               if n.startswith(("private_ledger.llm", "private_ledger.rag", "private_ledger.agents",
                                "private_ledger.ingest", "httpx", "chromadb", "gradio"))]
        assert not bad, f"{path.name} imports {bad}"


def test_only_review_queue_touches_the_ledger_write_path():
    for path in PKG.rglob("*.py"):
        if path.name in {"ledger.py", "review_queue.py", "reconciliation.py"} and path.parent.name == "controls":
            continue
        text = path.read_text(encoding="utf-8")
        for writer in ("_post_approved_entry", "_record_approved_match", "_record_approved_group",
                       "_record_approved_unmatch"):
            assert writer not in text, (path, writer)


def test_agents_reach_the_queue_only_through_proposals_py():
    for path, tree in modules("agents"):
        if path.name == "proposals.py":
            continue
        # Other agent modules may not import the queue at all (only proposals.submit_*).
        bad = [n for n in imported_names(tree) if "review_queue" in n]
        assert not bad, f"{path.name} imports {bad}"


def test_ai_side_cannot_approve_or_write_ledger_tables():
    for sub in ("agents", "rag", "llm", "ingest", "entries", "reports"):
        for path, tree in modules(sub):
            text = path.read_text(encoding="utf-8")
            assert "review_queue.approve" not in text and "review_queue.reject" not in text, path
            for table in ("journal_entries", "journal_lines", "UPDATE proposals", "bank_matches",
                          "bank_match_groups", "bank_match_group_items", "bank_match_voids"):
                assert table not in text, f"{path} references {table}"
            assert "private_ledger.controls.ledger" not in imported_names(tree), path


def test_entry_paths_only_enqueue():
    """Form, quick entry and bulk CSV may call review_queue.enqueue and nothing else of it."""
    for path, tree in modules("entries"):
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "review_queue":
                assert node.attr == "enqueue", f"{path.name} uses review_queue.{node.attr}"
            if isinstance(node, ast.ImportFrom) and node.module == "private_ledger.controls.review_queue":
                raise AssertionError(f"{path.name} imports names from review_queue directly")

