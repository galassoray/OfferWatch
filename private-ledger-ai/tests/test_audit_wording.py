"""Every audit action the code can write has a specific, human-readable description."""

import ast
from pathlib import Path

from private_ledger.ui.components import describe_event

PKG = Path(__file__).resolve().parents[1] / "private_ledger"


def audit_actions() -> set[str]:
    """String literals used as the action of audit.record(...) or save_audited(action=...)."""
    found = set()
    for path in PKG.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
            if name == "record" and len(node.args) >= 3 and isinstance(node.args[2], ast.Constant):
                found.add(node.args[2].value)
            for kw in node.keywords:
                if kw.arg == "action" and isinstance(kw.value, ast.Constant) and name == "save_audited":
                    found.add(kw.value.value)
    return found


def test_every_audit_action_is_described():
    actions = audit_actions()
    assert {"proposal.approved", "reconciliation.unmatched", "trial_balance.exported", "practice.loaded",
            "accounts.imported", "reconciliation.group_matched"} <= actions
    for action in sorted(actions):
        for details in ("{}", '{"outcome": "completed", "proposal_ids": [1, 2], "exceptions": []}'):
            text = describe_event(action, "x:7", details)
            assert text and text != action and "_" not in text.split(":")[0], (action, text)
