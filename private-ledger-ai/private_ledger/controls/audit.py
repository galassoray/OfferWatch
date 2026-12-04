"""Append-only, hash-chained audit log.

Each row stores ``hash = sha256(prev_hash || canonical_json(row))``. SQLite
triggers forbid UPDATE/DELETE; the chain makes any out-of-band edit to the file
(e.g. with a SQLite editor) detectable by ``verify_chain``.

Call ``record`` inside the same ``transaction()`` as the change it describes,
so the change and its audit row commit or roll back together.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal

GENESIS = "0" * 64


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _json_default(obj):
    if isinstance(obj, Decimal):
        return str(obj)
    raise TypeError(f"not JSON serialisable: {type(obj).__name__}")


def canonical_json(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=_json_default)


def _row_hash(prev_hash: str, ts: str, actor: str, action: str, target: str, details: str) -> str:
    body = canonical_json({"ts": ts, "actor": actor, "action": action, "target": target, "details": details})
    return hashlib.sha256((prev_hash + body).encode("utf-8")).hexdigest()


def record(conn: sqlite3.Connection, actor: str, action: str, target: str = "", details: dict | None = None) -> str:
    """Append one event. Must run inside an open write transaction."""
    if not conn.in_transaction:
        raise RuntimeError("audit.record must be called inside db.transaction()")
    actor = (actor or "").strip() or "unknown"
    row = conn.execute("SELECT hash FROM audit_log ORDER BY seq DESC LIMIT 1").fetchone()
    prev_hash = row["hash"] if row else GENESIS
    ts = utc_now()
    details_json = canonical_json(details or {})
    digest = _row_hash(prev_hash, ts, actor, action, target, details_json)
    conn.execute(
        "INSERT INTO audit_log (ts, actor, action, target, details, prev_hash, hash) VALUES (?,?,?,?,?,?,?)",
        (ts, actor, action, target, details_json, prev_hash, digest),
    )
    return digest


@dataclass(frozen=True)
class ChainCheck:
    ok: bool
    events: int
    first_bad_seq: int | None = None
    reason: str = ""


def verify_chain(conn: sqlite3.Connection) -> ChainCheck:
    prev = GENESIS
    count = 0
    for r in conn.execute("SELECT * FROM audit_log ORDER BY seq"):
        count += 1
        if r["prev_hash"] != prev:
            return ChainCheck(False, count, r["seq"], "prev_hash does not match previous row (row removed or reordered)")
        expected = _row_hash(r["prev_hash"], r["ts"], r["actor"], r["action"], r["target"], r["details"])
        if expected != r["hash"]:
            return ChainCheck(False, count, r["seq"], "row content does not match its hash (row edited)")
        prev = r["hash"]
    return ChainCheck(True, count)


def recent(conn: sqlite3.Connection, limit: int = 200) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT seq, ts, actor, action, target, details FROM audit_log ORDER BY seq DESC LIMIT ?", (limit,)
    ).fetchall()
