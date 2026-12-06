"""Independent audit checkpoints: detect a rewrite of a client's whole audit chain.

The per-client hash chain (``controls.audit``) detects an edited, removed or reordered event. It
cannot, on its own, detect someone with file access who rewrites the ENTIRE chain consistently
(drop the triggers, change history, recompute every hash). A checkpoint closes that gap: the
chain head (event number + hash) is copied, at meaningful moments, into a SEPARATE database (the
client list, ``registry.sqlite3``, which has its own hash chain), and is printed on exported
reports. Later verification checks that every recorded checkpoint is still present, unchanged,
in the client's chain. A consistent rewrite now has to forge two databases and every report
already handed out.

This module is pure (no I/O beyond the connection it is given); the registry side lives in
``workspaces.WorkspaceManager``.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field


def head(conn: sqlite3.Connection) -> dict | None:
    """{"seq", "hash"} of the latest audit event, or None for an empty chain."""
    row = conn.execute("SELECT seq, hash FROM audit_log ORDER BY seq DESC LIMIT 1").fetchone()
    return {"seq": int(row["seq"]), "hash": row["hash"]} if row else None


def label(checkpoint: dict | None) -> str:
    """Short form printed on reports: 'event #42, hash 3f9a1c2b7d10e6aa'."""
    if not checkpoint:
        return "no events yet"
    return f"event #{checkpoint['seq']}, hash {checkpoint['hash'][:16]}"


@dataclass
class CheckpointCheck:
    ok: bool
    checked: int
    problems: list[str] = field(default_factory=list)


def check(conn: sqlite3.Connection, checkpoints: list[dict]) -> CheckpointCheck:
    """Every checkpoint {"seq", "hash", "ts"?, "reason"?} must still match the client's chain."""
    problems = []
    for cp in checkpoints:
        row = conn.execute("SELECT hash FROM audit_log WHERE seq = ?", (cp.get("seq"),)).fetchone()
        when = f" (checkpoint of {str(cp.get('ts', ''))[:16].replace('T', ' ')} UTC" + \
               (f", {cp['reason']})" if cp.get("reason") else ")")
        if row is None:
            problems.append(f"event #{cp.get('seq')} is missing: history after it was cut or replaced{when}")
        elif row["hash"] != cp.get("hash"):
            problems.append(f"event #{cp.get('seq')} no longer has the recorded hash: the history was "
                            f"rewritten{when}")
    return CheckpointCheck(not problems, len(checkpoints), problems)


def effective(anchors: list[dict], restores: list[dict]) -> list[dict]:
    """Checkpoints that must still match after any restores.

    ``anchors`` and ``restores`` carry the client list's event number as ``reg_seq`` (oldest first).
    A restore (recorded, by name, in the client list's own hash chain) puts back the history up to
    the backup's audit head; checkpoints recorded before that restore and beyond that head describe
    history that is knowingly gone, so they no longer apply. Everything else must still match.
    """
    out = []
    for a in anchors:
        later = [r for r in restores if r["reg_seq"] > a["reg_seq"]]
        if any((r.get("audit_head") or {}).get("seq", 0) < a.get("seq", 0) for r in later):
            continue
        out.append(a)
    return out
