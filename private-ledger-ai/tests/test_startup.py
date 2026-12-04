"""The real web server starts and serves the app, with every telemetry switch off.

A dependency update once broke start-up (FastAPI's built-in OpenTelemetry instrumentation against a new
OpenTelemetry release) while every unit test still passed; this test launches the actual server."""

import os
import socket

import httpx

from private_ledger.privacy import OFFLINE_ENV
from private_ledger.ui.app import build_app, launch_kwargs


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_server_starts_and_serves_the_app(services):
    port = _free_port()
    kwargs = launch_kwargs(services)
    kwargs.update(server_port=port, inbrowser=False, prevent_thread_lock=True, quiet=True)
    demo = build_app(services)
    demo.queue(default_concurrency_limit=1).launch(**kwargs)   # raises if Gradio's start-up check fails
    try:
        with httpx.Client(trust_env=False, timeout=20) as http:
            page = http.get(f"http://127.0.0.1:{port}/")
            assert page.status_code == 200 and "Private Ledger AI" in page.text
            config = http.get(f"http://127.0.0.1:{port}/config")
            assert config.status_code == 200
    finally:
        demo.close()


def test_telemetry_is_off_everywhere(services):
    for key in ("GRADIO_ANALYTICS_ENABLED", "ANONYMIZED_TELEMETRY", "HF_HUB_OFFLINE", "OTEL_SDK_DISABLED",
                "OTEL_TRACES_EXPORTER", "OTEL_METRICS_EXPORTER", "OTEL_LOGS_EXPORTER", "FASTAPI_OTEL_AUTO_CONFIGURE"):
        assert os.environ.get(key) == OFFLINE_ENV[key], key
    telemetry = launch_kwargs(services)["app_kwargs"]["telemetry"]
    assert not any(telemetry[k] for k in ("tracing", "metrics", "logs", "operation_spans", "auto_configure"))
    kwargs = launch_kwargs(services)
    assert kwargs["server_name"] == "127.0.0.1" and kwargs["share"] is False and kwargs["mcp_server"] is False
