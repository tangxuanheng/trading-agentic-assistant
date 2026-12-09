import hashlib
import re
from pathlib import Path
from typing import Any

from openai import OpenAI

from ..config import get_settings
from ..models.tool_schemas import DocHit


def _chunks(text: str, chunk_size: int, overlap: int) -> list[str]:
    text = text.strip()
    if not text:
        return []
    if chunk_size < 1 or overlap < 0 or overlap >= chunk_size:
        raise ValueError("chunk_size must be positive and overlap must be smaller")

    chunks: list[str] = []
    start = 0
    while start < len(text):
        chunk = text[start : start + chunk_size].strip()
        if chunk:
            chunks.append(chunk)
        start += chunk_size - overlap
    return chunks


def _keyword_terms(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]", text.lower()))


class ChromaIndex:
    """Persistent Chroma index with OpenAI embeddings and keyword fallback."""

    def __init__(
        self,
        persist_dir: str | Path,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        embedding_model: str | None = None,
    ) -> None:
        import chromadb

        settings = get_settings()
        self.persist_dir = Path(persist_dir)
        self.persist_dir.mkdir(parents=True, exist_ok=True)
        self._client = chromadb.PersistentClient(path=str(self.persist_dir))
        self._collection = self._client.get_or_create_collection(
            name="research_docs",
            metadata={"hnsw:space": "cosine"},
        )
        self._embedding_model = embedding_model or settings.embedding_model
        resolved_api_key = settings.llm_api_key if api_key is None else api_key
        resolved_base_url = base_url or settings.llm_base_url
        self._embedding_client = (
            OpenAI(api_key=resolved_api_key, base_url=resolved_base_url or None)
            if resolved_api_key
            else None
        )

    def _embed(self, texts: list[str]) -> list[list[float]] | None:
        if self._embedding_client is None:
            return None
        try:
            response = self._embedding_client.embeddings.create(
                model=self._embedding_model,
                input=texts,
                timeout=15,
            )
            return [item.embedding for item in response.data]
        except Exception:
            return None

    def ingest_text(
        self,
        document_name: str,
        text: str,
        *,
        chunk_size: int = 500,
        overlap: int = 50,
    ) -> int:
        document_name = document_name.strip()
        if not document_name:
            raise ValueError("document_name must not be empty")
        chunks = _chunks(text, chunk_size, overlap)
        if not chunks:
            return 0

        self._collection.delete(where={"document_name": document_name})
        embeddings = self._embed(chunks)
        if embeddings is None:
            # Chroma still persists the chunks; retrieval will use keyword scores.
            embeddings = [[0.0] for _ in chunks]
        ids = [
            hashlib.sha256(f"{document_name}:{index}:{chunk}".encode()).hexdigest()
            for index, chunk in enumerate(chunks)
        ]
        self._collection.add(
            ids=ids,
            documents=chunks,
            embeddings=embeddings,
            metadatas=[
                {"document_name": document_name, "chunk_index": index}
                for index in range(len(chunks))
            ],
        )
        return len(chunks)

    def add_documents(self, docs: list[dict[str, Any]]) -> int:
        return sum(
            self.ingest_text(str(doc["document_name"]), str(doc["text"]))
            for doc in docs
        )

    def _keyword_search(self, query: str, top_k: int) -> list[DocHit]:
        result = self._collection.get(include=["documents", "metadatas"])
        terms = _keyword_terms(query)
        if not terms:
            return []

        normalized_query = " ".join(query.lower().split())
        scored: list[DocHit] = []
        for document, metadata in zip(
            result.get("documents") or [],
            result.get("metadatas") or [],
            strict=False,
        ):
            chunk = document or ""
            normalized_chunk = chunk.lower()
            matched = sum(term in normalized_chunk for term in terms)
            if not matched:
                continue
            score = matched / len(terms)
            if normalized_query and normalized_query in normalized_chunk:
                score = min(1.0, score + 0.5)
            scored.append(
                DocHit(
                    document_name=str((metadata or {}).get("document_name", "unknown")),
                    chunk=chunk,
                    score=score,
                )
            )
        return sorted(scored, key=lambda hit: hit.score, reverse=True)[:top_k]

    def search(self, query: str, top_k: int = 3) -> list[DocHit]:
        query = query.strip()
        if not query:
            return []
        embeddings = self._embed([query])
        if embeddings is None:
            return self._keyword_search(query, top_k)

        try:
            result = self._collection.query(
                query_embeddings=embeddings,
                n_results=top_k,
                include=["documents", "metadatas", "distances"],
            )
        except Exception:
            return self._keyword_search(query, top_k)

        hits: list[DocHit] = []
        documents = (result.get("documents") or [[]])[0]
        metadatas = (result.get("metadatas") or [[]])[0]
        distances = (result.get("distances") or [[]])[0]
        for document, metadata, distance in zip(
            documents, metadatas, distances, strict=False
        ):
            score = 1.0 / (1.0 + max(float(distance), 0.0))
            hits.append(
                DocHit(
                    document_name=str((metadata or {}).get("document_name", "unknown")),
                    chunk=document or "",
                    score=score,
                )
            )
        return hits


_default_index: ChromaIndex | None = None


def get_index() -> ChromaIndex:
    global _default_index
    persist_dir = get_settings().chroma_dir
    if _default_index is None or _default_index.persist_dir != persist_dir:
        _default_index = ChromaIndex(persist_dir)
    return _default_index


def ingest_text(document_name: str, text: str) -> int:
    return get_index().ingest_text(document_name, text)


def search(query: str, top_k: int = 3) -> list[DocHit]:
    return get_index().search(query, top_k)
