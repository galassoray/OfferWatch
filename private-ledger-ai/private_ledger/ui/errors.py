"""One plain-language answer for any unexpected error on a screen.

``guarded(what)`` wraps a screen handler. Expected problems are already shown by the handlers
themselves; this catches everything else, saves the technical details to
``<data folder>/logs/error-<time>.txt`` and shows a message that says what failed, that nothing
was half-saved (every write runs in one database transaction), and what to do next. The screen
is never left in a silent, ambiguous state.
"""

from __future__ import annotations

import errno
import functools
import inspect
import sqlite3
import traceback
from datetime import datetime, timezone
from pathlib import Path

import gradio as gr

_LOG_DIR: Path | None = None


def set_log_dir(path: Path) -> None:
    global _LOG_DIR
    _LOG_DIR = path


def explain(exc: BaseException) -> str:
    """Plain-language cause and fix for common failures."""
    text = str(exc)
    low = text.lower()
    if isinstance(exc, sqlite3.OperationalError) and ("locked" in low or "busy" in low):
        return ("Another operation was still saving to this client. Wait a few seconds and try again "
                "(if it keeps happening, close other windows of the app).")
    if isinstance(exc, sqlite3.IntegrityError):
        return f"The database refused this change because it would break a safety rule ({text})."
    if isinstance(exc, sqlite3.DatabaseError):
        return f"The client's database reported a problem ({text}). Run verify.bat to check it."
    if type(exc).__name__ in ("OllamaError", "ConnectError", "ConnectTimeout", "ReadTimeout") or "ollama" in low:
        return ("The local AI (Ollama) did not answer. Start 'Ollama' from the Start menu, check the System tab, "
                "then try again. Documents, entries and reviews keep working without it.")
    if isinstance(exc, OSError) and exc.errno == errno.ENOSPC:
        return "The disk is full. Free some space, then try again."
    if isinstance(exc, PermissionError):
        return ("A file could not be opened (another program, such as Excel or antivirus, may be using it, or "
                "the folder is not writable). Close it and try again; run verify.bat if it persists.")
    if isinstance(exc, MemoryError):
        return "The computer ran out of memory. Close other programs or use a smaller file, then try again."
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


def _log(exc: BaseException) -> Path | None:
    if _LOG_DIR is None:
        return None
    try:
        _LOG_DIR.mkdir(parents=True, exist_ok=True)
        path = _LOG_DIR / f"error-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')}.txt"
        path.write_text("".join(traceback.format_exception(exc)), encoding="utf-8")
        return path
    except OSError:
        return None


def message(what: str, exc: BaseException) -> str:
    log = _log(exc)
    return (f"Something went wrong while {what}. {explain(exc)} Nothing was half-saved: every change is written "
            "in one database transaction, so it either happened completely or not at all."
            + (f" Details were saved to {log}. If you need help, run verify.bat and include its output plus "
               "that file." if log else " If you need help, run verify.bat and include its output."))


def guarded(what: str):
    """Decorator for screen handlers (plain functions and generators). Keeps the signature, so
    Gradio still injects progress bars and selection events."""
    def wrap(fn):
        if inspect.isgeneratorfunction(fn):
            @functools.wraps(fn)
            def gen(*args, **kwargs):
                try:
                    yield from fn(*args, **kwargs)
                except gr.Error:
                    raise
                except Exception as exc:
                    raise gr.Error(message(what, exc), duration=None) from exc
            return gen

        @functools.wraps(fn)
        def inner(*args, **kwargs):
            try:
                return fn(*args, **kwargs)
            except gr.Error:
                raise
            except Exception as exc:
                raise gr.Error(message(what, exc), duration=None) from exc
        return inner
    return wrap
