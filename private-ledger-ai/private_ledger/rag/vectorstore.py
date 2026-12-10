"""Per-client Chroma vector store.

One Chroma database per client folder: there is no shared collection, so a
query physically cannot return another client's chunks. Chunk text lives in
the client's SQLite (the source of truth); Chroma holds only ids, vectors and a
little metadata, and can be rebuilt from SQLite at any time.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path

COLLECTION = "chunks"


class EmbeddingModelMismatch(RuntimeError):
    pass


class IsolationError(RuntimeError):
    pass


@dataclass(frozen=True)
class Hit:
    chunk_id: str
    score: float  # cosine similarity, 1.0 = identical


_clients: dict[str, object] = {}
_clients_lock = threading.Lock()


def _chroma_client(path: Path):
    import chromadb
    from chromadb.config import Settings as ChromaSettings

    key = str(path.resolve())
    with _clients_lock:
        if key not in _clients:
            _clients[key] = chromadb.PersistentClient(
                path=key, settings=ChromaSettings(anonymized_telemetry=False, allow_reset=False)
            )
        return _clients[key]


def release(path: Path) -> None:
    """Close and forget the cached Chroma client of a vectors folder, so no file handle stays open on
    it (a folder with open files cannot be moved on Windows). It is reopened on next use."""
    key = str(Path(path).resolve())
    with _clients_lock:
        client = _clients.pop(key, None)
    close = getattr(client, "close", None)
    if close is not None:
        try:
            close()
        except Exception:  # pragma: no cover - closing is best effort; the move reports any real problem
            pass


class ClientVectorStore:
    def __init__(self, vectors_dir: Path, client_id: str, embed_model: str):
        self.client_id = client_id
        self.embed_model = embed_model
        self._chroma = _chroma_client(vectors_dir)
        self._col = self._chroma.get_or_create_collection(
            COLLECTION,
            embedding_function=None,  # we always pass vectors; never let Chroma download a model
            metadata={"client_id": client_id, "embed_model": embed_model},
            configuration={"hnsw": {"space": "cosine"}},
        )
        meta = self._col.metadata or {}
        if meta.get("client_id") != client_id:
            raise IsolationError(f"vector store at {vectors_dir} belongs to {meta.get('client_id')!r}, not {client_id!r}")

    @property
    def indexed_model(self) -> str | None:
        return (self._col.metadata or {}).get("embed_model")

    def check_model(self) -> None:
        if self.count() and self.indexed_model != self.embed_model:
            raise EmbeddingModelMismatch(
                f"This client's index was built with '{self.indexed_model}' but the app is set to "
                f"'{self.embed_model}'. Use Documents → Maintenance → Rebuild the Search Index."
            )

    def count(self) -> int:
        return self._col.count()

    def upsert(self, chunk_ids: list[str], vectors: list[list[float]], document_ids: list[int]) -> None:
        if not chunk_ids:
            return
        self.check_model()
        self._col.upsert(
            ids=chunk_ids,
            embeddings=vectors,
            metadatas=[{"client_id": self.client_id, "document_id": d} for d in document_ids],
        )

    def query(self, vector: list[float], k: int) -> list[Hit]:
        if self.count() == 0:
            return []
        self.check_model()
        res = self._col.query(query_embeddings=[vector], n_results=min(k, self.count()),
                              include=["metadatas", "distances"])
        hits = []
        for cid, meta, dist in zip(res["ids"][0], res["metadatas"][0], res["distances"][0]):
            if (meta or {}).get("client_id") != self.client_id:
                raise IsolationError("vector store returned a chunk tagged for another client")
            hits.append(Hit(cid, 1.0 - float(dist)))
        return hits

    def reset(self) -> None:
        """Drop and recreate the collection (used by 'Rebuild index')."""
        self._chroma.delete_collection(COLLECTION)
        self._col = self._chroma.get_or_create_collection(
            COLLECTION, embedding_function=None,
            metadata={"client_id": self.client_id, "embed_model": self.embed_model},
            configuration={"hnsw": {"space": "cosine"}},
        )
