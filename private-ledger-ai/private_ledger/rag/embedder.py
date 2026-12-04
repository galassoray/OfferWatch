"""Embedding adapters. The real one calls local Ollama; tests use a fake."""

from __future__ import annotations

from typing import Protocol

from private_ledger.llm.ollama import OllamaClient

# Some embedding models are trained with task prefixes and retrieve much better with them.
_PREFIXES = {
    "nomic-embed-text": ("search_document: ", "search_query: "),
    "mxbai-embed-large": ("", "Represent this sentence for searching relevant passages: "),
    "snowflake-arctic-embed": ("", "Represent this sentence for searching relevant passages: "),
}


def _prefixes(model: str) -> tuple[str, str]:
    base = model.split(":")[0]
    return _PREFIXES.get(base, ("", ""))


class Embedder(Protocol):
    model_id: str

    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


class OllamaEmbedder:
    def __init__(self, client: OllamaClient, model: str, batch_size: int = 32):
        self.client = client
        self.model_id = model
        self.batch_size = batch_size
        self._doc_prefix, self._query_prefix = _prefixes(model)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for i in range(0, len(texts), self.batch_size):
            batch = [self._doc_prefix + t for t in texts[i : i + self.batch_size]]
            out.extend(self.client.embed(self.model_id, batch))
        return out

    def embed_query(self, text: str) -> list[float]:
        return self.client.embed(self.model_id, [self._query_prefix + text])[0]
