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
    settings.upload_tmp_dir.mkdir(parents=True, exist_ok=True)
    os.environ["GRADIO_TEMP_DIR"] = str(settings.upload_tmp_dir)

    if settings.network_guard:
        install_network_guard()

    # Import the UI only after the environment and guard are in place.
    from private_ledger.services import Services
    from private_ledger.ui.app import build_app, launch_kwargs

    services = Services(settings)
    print(f"Private Ledger AI - data folder: {settings.data_dir}")
    print(f"Open http://{settings.host}:{settings.port} (local only). Ctrl+C to stop.")
    demo = build_app(services)
    demo.queue(default_concurrency_limit=1).launch(**launch_kwargs(services))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
