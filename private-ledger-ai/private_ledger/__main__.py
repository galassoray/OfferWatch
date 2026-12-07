"""Entry point: ``python -m private_ledger``."""

from __future__ import annotations

import os
import sys

import private_ledger  # noqa: F401  (sets the no-telemetry environment first)
from private_ledger.config import ConfigError, load_settings
from private_ledger.privacy import install_network_guard


def main() -> int:
    try:
        settings = load_settings()
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    # Gradio stages uploads in a temp folder. Keep those copies of client files
    # inside the app's own data folder (not the shared system temp).
    try:
        settings.upload_tmp_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        print(f"Cannot write to the data folder {settings.data_dir}: {exc}\n"
              "Choose a folder you can write to (Command Prompt: set PLA_DATA_DIR=C:\\Users\\<you>\\PrivateLedgerData,"
              " then run.bat from that window), or ask IT to allow writing there.", file=sys.stderr)
        return 4
    os.environ["GRADIO_TEMP_DIR"] = str(settings.upload_tmp_dir)

    if settings.network_guard:
        install_network_guard()

    # Import the UI only after the environment and guard are in place.
    from private_ledger.services import Services
    from private_ledger.ui.app import build_app, launch_kwargs

    services = Services(settings)
    st = services.system_status()
    print("Private Ledger AI")
    print(f"  Data folder : {settings.data_dir}")
    if st.ollama_ok and st.chat_model_ok and st.embed_model_ok:
        print(f"  Local AI    : ready (Ollama {st.ollama_version})")
    elif st.ollama_ok:
        print("  Local AI    : Ollama is running but a model is missing. In Command Prompt run:")
        for model, ok in ((settings.chat_model, st.chat_model_ok), (settings.embed_model, st.embed_model_ok)):
            if not ok:
                print(f"                ollama pull {model}")
    else:
        from private_ledger.doctor import ollama_executable
        if ollama_executable():
            print("  Local AI    : Ollama is installed but NOT RUNNING. Start 'Ollama' from the Start menu.")
        else:
            print("  Local AI    : Ollama is NOT INSTALLED. Install it from https://ollama.com/download, then run")
            print(f"                ollama pull {settings.chat_model}  and  ollama pull {settings.embed_model}")
        print("                The app still opens: documents, entries and reviews work without it;")
        print("                search, Ask and the AI agents work once Ollama is running.")
    print(f"  Address     : http://{settings.host}:{settings.port} (this computer only). Ctrl+C to stop.")
    demo = build_app(services)
    try:
        demo.queue(default_concurrency_limit=1).launch(**launch_kwargs(services))
    except OSError as exc:
        if "port" in str(exc).lower():
            print(f"\nPort {settings.port} is already in use. Private Ledger AI is probably open in another "
                  f"window: use http://{settings.host}:{settings.port} in your browser, or start this copy on "
                  "another port (Command Prompt: set PLA_PORT=7861, then run.bat).", file=sys.stderr)
            return 3
        raise
    return 0


def _run() -> int:
    """main() with a last-resort handler: any unexpected crash is explained and saved to a log file."""
    try:
        return main()
    except KeyboardInterrupt:
        return 0
    except Exception:
        import traceback
        from datetime import datetime, timezone

        text = traceback.format_exc()
        log = None
        try:
            from private_ledger.config import load_settings
            logs = load_settings().data_dir / "logs"
            logs.mkdir(parents=True, exist_ok=True)
            log = logs / f"error-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}.txt"
            log.write_text(text, encoding="utf-8")
        except Exception:
            pass
        print("\nPrivate Ledger AI stopped because of an unexpected error. Your data is safe: every change is "
              "saved in a database transaction, so nothing is half-written.", file=sys.stderr)
        print(f"Details were saved to {log}" if log else text, file=sys.stderr)
        print("Try run.bat again. If you need help, run verify.bat and include its output plus the details "
              "file above.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(_run())
