"""One plain-language answer for any unexpected error on a screen.

``guarded(what)`` wraps a screen handler. Expected problems are already shown by the handlers
themselves; this catches everything else, saves the technical details to
``<data folder>/logs/error-<time>.txt`` and shows a message that says what failed, that nothing
was half-saved (every write runs in one database transaction), and what to do next. The screen
is never left in a silent, ambiguous state.
"""

from __future__ import annotations

import functools
import inspect
import traceback
from datetime import datetime, timezone
from pathlib import Path

import gradio as gr

from private_ledger.plain import explain  # noqa: F401  (re-exported: one wording everywhere)

_LOG_DIR: Path | None = None


def set_log_dir(path: Path) -> None:
    global _LOG_DIR
    _LOG_DIR = path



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
            + (f" Technical details were saved to {log}. If you need help, send that file together with the result "
               "of System → Run the installation check." if log else
               " If you need help, send the result of System → Run the installation check."))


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
