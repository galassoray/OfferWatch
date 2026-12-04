import json
import socket

import httpx
import pytest

from private_ledger.llm.ollama import ModelMissing, OllamaClient, OllamaError, OllamaUnavailable
from private_ledger.privacy import OfflineViolation, is_loopback_url


def client(handler):
    return OllamaClient("http://127.0.0.1:11434", transport=httpx.MockTransport(handler))


def test_embed_batch_and_model_missing():
    def handler(req):
        body = json.loads(req.content)
        if body["model"] == "missing":
            return httpx.Response(404, json={"error": 'model "missing" not found, try pulling it first'})
        return httpx.Response(200, json={"embeddings": [[0.1, 0.2]] * len(body["input"])})

    c = client(handler)
    assert c.embed("nomic-embed-text", ["a", "b"]) == [[0.1, 0.2], [0.1, 0.2]]
    with pytest.raises(ModelMissing, match="ollama pull missing"):
        c.embed("missing", ["a"])


def test_embed_falls_back_to_legacy_endpoint():
    def handler(req):
        if req.url.path == "/api/embed":
            return httpx.Response(404, text="404 page not found")
        return httpx.Response(200, json={"embedding": [1.0, 0.0]})

    assert client(handler).embed("m", ["a", "b"]) == [[1.0, 0.0], [1.0, 0.0]]


def test_chat_stream():
    lines = [{"message": {"content": "Hello "}}, {"message": {"content": "[S1]"}}, {"done": True}]

    def handler(req):
        return httpx.Response(200, content="\n".join(json.dumps(x) for x in lines).encode())

    assert "".join(client(handler).chat_stream("m", [])) == "Hello [S1]"


def test_unreachable_ollama_gives_friendly_error():
    def handler(req):
        raise httpx.ConnectError("refused")

    with pytest.raises(OllamaUnavailable, match="ollama serve"):
        client(handler).embed("m", ["a"])


def test_remote_ollama_refused():
    with pytest.raises(OllamaError):
        OllamaClient("http://ollama.example.com:11434")


def test_loopback_detection():
    assert is_loopback_url("http://127.0.0.1:11434") and is_loopback_url("http://[::1]:1")
    assert is_loopback_url("http://localhost:7860")
    assert not is_loopback_url("http://192.168.1.10:11434") and not is_loopback_url("http://localhost.evil.com")


def test_guard_blocks_outbound_but_allows_loopback():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        with pytest.raises(OfflineViolation):
            s.connect(("93.184.216.34", 443))
    finally:
        s.close()
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    c = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        c.connect(server.getsockname())
    finally:
        c.close()
        server.close()
    # Clear the deliberate test violation so the "nothing reached out" test stays meaningful.
    from private_ledger.privacy import GUARD
    with GUARD.lock:
        GUARD.blocked.clear()
