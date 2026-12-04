"""Minimal client for a local Ollama server (HTTP on loopback).

We talk to Ollama's REST API directly with httpx instead of an SDK, so there is
exactly one place where model traffic happens and it is easy to audit:
* only loopback URLs are accepted unless the user explicitly opted out;
* ``trust_env=False``: system proxy settings are ignored, so a corporate proxy
  never sees document text.
"""

from __future__ import annotations

import json
from collections.abc import Iterator

import httpx

from private_ledger.privacy import is_loopback_url


class OllamaError(RuntimeError):
    pass


class OllamaUnavailable(OllamaError):
    pass


class ModelMissing(OllamaError):
    pass


class OllamaClient:
    def __init__(self, base_url: str, timeout_s: float = 300, allow_remote: bool = False,
                 transport: httpx.BaseTransport | None = None):
        if not allow_remote and not is_loopback_url(base_url):
            raise OllamaError(f"refusing non-loopback Ollama URL {base_url}")
        self.base_url = base_url.rstrip("/")
        self._http = httpx.Client(
            base_url=self.base_url,
            timeout=httpx.Timeout(timeout_s, connect=5.0),
            trust_env=False,
            transport=transport,
        )

    # ------------------------------------------------------------------ helpers
    def _post(self, path: str, body: dict) -> dict:
        try:
            resp = self._http.post(path, json=body)
        except httpx.ConnectError as exc:
            raise OllamaUnavailable(
                f"Cannot reach Ollama at {self.base_url}. Start it (run `ollama serve` or open the Ollama app)."
            ) from exc
        except httpx.TimeoutException as exc:
            raise OllamaUnavailable("Ollama timed out. The model may still be loading; try again.") from exc
        self._raise_for(resp, body.get("model"))
        return resp.json()

    @staticmethod
    def _raise_for(resp: httpx.Response, model: str | None) -> None:
        if resp.status_code < 400:
            return
        try:
            message = resp.json().get("error", resp.text)
        except ValueError:
            message = resp.text
        text = str(message).lower()
        if resp.status_code == 404 and model and "model" in text and "not found" in text:
            raise ModelMissing(f"Model '{model}' is not installed. Run: ollama pull {model}")
        raise OllamaError(f"Ollama error {resp.status_code}: {message}")

    # ---------------------------------------------------------------- endpoints
    def version(self) -> str:
        try:
            return self._http.get("/api/version").json().get("version", "?")
        except httpx.HTTPError as exc:
            raise OllamaUnavailable(f"Cannot reach Ollama at {self.base_url}") from exc

    def installed_models(self) -> list[str]:
        try:
            data = self._http.get("/api/tags").json()
        except httpx.HTTPError as exc:
            raise OllamaUnavailable(f"Cannot reach Ollama at {self.base_url}") from exc
        return sorted(m.get("name", "") for m in data.get("models", []))

    def embed(self, model: str, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        try:
            data = self._post("/api/embed", {"model": model, "input": texts, "truncate": True})
            vectors = data.get("embeddings")
        except OllamaError as exc:
            # Ollama < 0.3 only has the single-input endpoint.
            if isinstance(exc, (ModelMissing, OllamaUnavailable)) or "404" not in str(exc):
                raise
            vectors = [self._post("/api/embeddings", {"model": model, "prompt": t})["embedding"] for t in texts]
        if not vectors or len(vectors) != len(texts):
            raise OllamaError("Ollama returned an unexpected number of embeddings")
        return vectors

    def chat_stream(self, model: str, messages: list[dict], temperature: float = 0.1,
                    format: dict | str | None = None) -> Iterator[str]:
        """Stream a chat reply. ``format`` = "json" or a JSON schema (Ollama structured outputs)."""
        body = {"model": model, "messages": messages, "stream": True, "options": {"temperature": temperature}}
        if format is not None:
            body["format"] = format
        try:
            with self._http.stream("POST", "/api/chat", json=body) as resp:
                if resp.status_code >= 400:
                    resp.read()
                    self._raise_for(resp, model)
                for line in resp.iter_lines():
                    if not line:
                        continue
                    event = json.loads(line)
                    if event.get("error"):
                        raise OllamaError(event["error"])
                    piece = (event.get("message") or {}).get("content", "")
                    if piece:
                        yield piece
                    if event.get("done"):
                        break
        except httpx.ConnectError as exc:
            raise OllamaUnavailable(
                f"Cannot reach Ollama at {self.base_url}. Start it (run `ollama serve` or open the Ollama app)."
            ) from exc
        except httpx.TimeoutException as exc:
            raise OllamaUnavailable("Ollama timed out while answering.") from exc

    def complete_json(self, model: str, messages: list[dict], schema: dict) -> str:
        """Non-streaming JSON completion at temperature 0, constrained to ``schema``.

        Ollama < 0.5 does not accept a schema; fall back to plain JSON mode there.
        """
        try:
            return "".join(self.chat_stream(model, messages, temperature=0, format=schema))
        except (ModelMissing, OllamaUnavailable):
            raise
        except OllamaError:
            return "".join(self.chat_stream(model, messages, temperature=0, format="json"))
