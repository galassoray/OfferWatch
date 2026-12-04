"""Period lock: no journal entry dated on or before the lock date can be queued
as valid, approved, or posted.

Enforced three times: the pure validator (``lock_date`` argument) when a
proposal is queued and again at approval, and SQLite triggers (schema v3) on
``journal_entries``. Posted entries were already immutable and stay so.
"""

from __future__ import annotations

import sqlite3
from datetime import date

from private_ledger.controls import audit
from private_ledger.db import transaction

LOCK_KEY = "period_lock"


class PeriodLockError(ValueError):
    pass


def get_period_lock(conn: sqlite3.Connection) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (LOCK_KEY,)).fetchone()
    return row["value"] if row else None


def set_period_lock(conn: sqlite3.Connection, lock_date: str | None, actor: str, reason: str = "") -> str | None:
    """Set (or with ``None`` clear) the lock date. Moving it earlier or clearing it needs a reason."""
    actor = " ".join((actor or "").split())
    if len(actor) < 2:
        raise PeriodLockError("Enter your name or initials to change the period lock.")
    new = None
    if lock_date:
        try:
            new = date.fromisoformat(str(lock_date).strip()[:10]).isoformat()
        except ValueError:
            raise PeriodLockError("Lock date must be YYYY-MM-DD.") from None
    with transaction(conn):
        old = get_period_lock(conn)
        if new == old:
            return old
        loosening = old is not None and (new is None or new < old)
        if loosening and len((reason or "").strip()) < 5:
            raise PeriodLockError("Unlocking or moving the lock earlier reopens closed periods; give a reason.")
        if new is None:
            conn.execute("DELETE FROM meta WHERE key = ?", (LOCK_KEY,))
        else:
            conn.execute("INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                         (LOCK_KEY, new))
        audit.record(conn, actor, "period_lock.changed", "books",
                     {"from": old, "to": new, "loosened": loosening, "reason": (reason or "").strip()[:500]})
    return new
