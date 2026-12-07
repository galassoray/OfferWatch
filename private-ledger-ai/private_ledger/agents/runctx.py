"""Automated runs: which proposals came from which run, and a cooperative "stop".

* ``batch(kind)`` opens an automated run (document batch, end-to-end statement, month-end pack,
  hands-off preparation). Every agent run inside it records ``batch_id`` and ``batch_kind`` in its
  ``agent.run`` audit event (``tag()``), so the Agent activity log and the Review Queue can show
  exactly which run produced each proposal.
* ``request_stop(client_id)`` asks the automated run of that client to stop after the item it is
  working on. Runs check ``should_stop`` between documents or steps; whatever was already queued
  stays in the Review Queue, and the run's summary says where it stopped. (A Gradio-level cancel
  could leave the worker thread running in the background, so the stop is cooperative instead.)

Nothing here writes to a database.
"""

from __future__ import annotations

import contextvars
import secrets
import threading
from contextlib import contextmanager

_current: contextvars.ContextVar[dict | None] = contextvars.ContextVar("pla_automated_run", default=None)
_stops: set[str] = set()
_lock = threading.Lock()

BATCH_KINDS = {"document-batch": "Document batch", "statement-processor": "End-to-end statement",
               "close-pack": "Month-end pack", "hands-off": "Hands-off preparation",
              "period-close": "Period close"}


@contextmanager
def batch(kind: str):
    """Open an automated run. Nested runs keep the outermost run's id (one run, one id)."""
    outer = _current.get()
    if outer is not None:
        yield outer
        return
    run = {"batch_id": secrets.token_hex(5), "batch_kind": kind}
    token = _current.set(run)
    try:
        yield run
    finally:
        _current.reset(token)


def tag() -> dict:
    """Fields every agent.run event carries while an automated run is open."""
    return dict(_current.get() or {})


def request_stop(client_id: str) -> None:
    with _lock:
        _stops.add(client_id)


def clear_stop(client_id: str) -> None:
    with _lock:
        _stops.discard(client_id)


def stop_requested(client_id: str) -> bool:
    with _lock:
        return client_id in _stops
