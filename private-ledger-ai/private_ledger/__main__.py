"""Entry point: ``python -m private_ledger``."""

from __future__ import annotations

import os
import sys

import private_ledger  # noqa: F401  (sets the no-telemetry environment first)
from private_ledger.config import ConfigError, load_settings
from private_ledger.privacy import install_network_guard


class Console:
    """How start-up talks to the person: the console (run.bat). The installed app passes a reporter
    with message boxes instead (private_ledger/desktop.py); the steps are the same."""

    def info(self, text: str) -> None:
        print(text)

    def problem(self, text: str) -> None:
        print(text, file=sys.stderr)

    def already_running(self, url: str, message: str) -> None:
        print("\n" + message, file=sys.stderr)
        import webbrowser
        webbrowser.open(url)


def main(reporter=None, open_ui=None) -> int:
    """Start the app. ``reporter``: where messages go (default: the console). ``open_ui(demo, services)``:
    how the interface is shown (default: Gradio opens the browser and serves until stopped)."""
    out = reporter or Console()
    try:
        settings = load_settings()
    except ConfigError as exc:
        out.problem(f"Configuration error: {exc}")
        return 2

    # Gradio stages uploads in a temp folder. Keep those copies of client files
    # inside the app's own data folder (not the shared system temp).
    from private_ledger import startup
    problem = startup.data_folder_problem(settings.data_dir)
    if not problem:
        try:
            settings.upload_tmp_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            problem = startup.data_folder_problem(settings.upload_tmp_dir)
    if problem:
        out.problem(problem)
        return 4
    os.environ["GRADIO_TEMP_DIR"] = str(settings.upload_tmp_dir)

    if settings.network_guard:
        install_network_guard()

    # Import the UI only after the environment and guard are in place.
    from private_ledger.services import Services
    from private_ledger.ui.app import build_app, launch_kwargs

    services = Services(settings)
    st = services.system_status()
    out.info("Private Ledger AI")
    out.info(f"  Data folder : {settings.data_dir}")
    if st.ollama_ok and st.chat_model_ok and st.embed_model_ok:
        out.info(f"  Local AI    : ready (Ollama {st.ollama_version})")
    elif st.ollama_ok:
        out.info("  Local AI    : Ollama is running but a model is missing. In Command Prompt run:")
        for model, ok in ((settings.chat_model, st.chat_model_ok), (settings.embed_model, st.embed_model_ok)):
            if not ok:
                out.info(f"                ollama pull {model}")
    else:
        from private_ledger.doctor import ollama_executable
        out.info("  Local AI    : " + startup.ollama_hint(bool(ollama_executable()), settings.chat_model,
                                                          settings.embed_model))
    # Port: if this app already runs there, open it; if another program uses it, take the next free one.
    choice = startup.choose_port(settings.host, settings.port)
    if choice.port is None:
        if choice.already_running:
            out.already_running(f"http://{settings.host}:{settings.port}", choice.message)
            return 0
        out.problem("\n" + choice.message)
        return 3
    if choice.port != settings.port:
        out.info("  Note        : " + choice.message)
        import dataclasses
        settings = dataclasses.replace(settings, port=choice.port)
        services.settings = settings
    out.info(f"  Address     : http://{settings.host}:{settings.port} (this computer only). Ctrl+C to stop.")
    demo = build_app(services)
    try:
        if open_ui is not None:
            open_ui(demo, services)
        else:
            demo.queue(default_concurrency_limit=1).launch(**launch_kwargs(services))
    except OSError as exc:
        if "port" in str(exc).lower():
            from private_ledger import install
            out.problem(f"\nPort {settings.port} was taken while starting. Next step: {install.start_hint()} again "
                        "(it picks a free port), or close the other program using it.")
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
        from private_ledger import install
        print(f"Next step: {install.start_hint()} again. If you need help, {install.check_hint()} and include its "
              "output plus the details file above.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(_run())
