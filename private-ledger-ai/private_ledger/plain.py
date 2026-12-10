"""Plain-language wording for unexpected failures, shared by the screens and the agents.

A bookkeeper reads these: they say what happened and the next step, never a Python class name, a
module name or a stack trace (those go to the log file).
"""

from __future__ import annotations

import errno
import sqlite3


def explain(exc: BaseException) -> str:
    """Plain-language cause and fix for common failures."""
    text = str(exc)
    low = text.lower()
    if isinstance(exc, sqlite3.OperationalError) and ("locked" in low or "busy" in low):
        return ("Another operation was still saving to this client. Wait a few seconds and try again "
                "(if it keeps happening, close other windows of the app).")
    if isinstance(exc, sqlite3.IntegrityError):
        return ("The database refused this change because it would break one of its safety rules (for example, "
                "posted entries and the audit trail can never be edited). Nothing was changed.")
    if isinstance(exc, sqlite3.DatabaseError):
        return ("This client's database could not be read or written. Next step: System → Run the Installation "
                "Check, which says what is wrong and how to restore from a backup if needed.")
    if type(exc).__name__ in ("OllamaError", "ConnectError", "ConnectTimeout", "ReadTimeout") or "ollama" in low:
        return ("The local AI (Ollama) did not answer. Start 'Ollama' from the Start menu, check the System tab, "
                "then try again. Documents, entries and reviews keep working without it.")
    if isinstance(exc, OSError) and exc.errno == errno.ENOSPC:
        return "The disk is full. Free some space, then try again."
    if isinstance(exc, PermissionError):
        return ("A file could not be opened (another program, such as Excel or antivirus, may be using it, or "
                "the folder is not writable). Close it and try again; if it persists, " + _check() + ".")
    if isinstance(exc, MemoryError):
        return "The computer ran out of memory. Close other programs or use a smaller file, then try again."
    if isinstance(exc, FileNotFoundError):
        return ("A file it needed is no longer where it was (it may have been moved or deleted). Upload it again, "
                "or run the installation check on the System tab.")
    if isinstance(exc, TimeoutError):
        return "It took too long and was stopped. Try again; with large files, try one at a time."
    return ("It stopped because of an unexpected problem. Try once more; if it happens again, run System → Run "
            "the Installation Check.")


def technical(exc: BaseException) -> str:
    """The raw cause, for the audit record and support only (never shown as the message)."""
    return f"{type(exc).__name__}: {exc}"[:300]


def _check() -> str:
    from private_ledger import install
    return install.check_hint()
