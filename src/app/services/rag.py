import hashlib
import logging
import re
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from openai import OpenAI

from ..config import get_settings
from ..models.tool_schemas import DocHit

logger = logging.getLogger(__name__)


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


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


class LocalEmbedder:
    """fastembed 包装：首次使用时加载模型，失败后退回关键词检索。"""

    def __init__(self, model_name: str) -> None:
        self.model_name = model_name
        self._model: Any | None = None
        self._failed = False
        self._lock = threading.Lock()

    def _load(self) -> Any | None:
        if self._model is not None or self._failed:
            return self._model
        with self._lock:
            if self._model is None and not self._failed:
                try:
                    from fastembed import TextEmbedding

                    self._model = TextEmbedding(model_name=self.model_name)
                except Exception:
                    # 未安装 fastembed 或首次下载模型失败时降级为关键词检索。
                    logger.warning(
                        "local embedding unavailable, falling back to keyword search",
                        exc_info=True,
                    )
                    self._failed = True
        return self._model

    def embed(self, texts: list[str]) -> list[list[float]] | None:
        if not texts:
            return []
        model = self._load()
        if model is None:
            return None
        try:
            return [[float(value) for value in vector] for vector in model.embed(texts)]
        except Exception:
            logger.warning("local embedding failed", exc_info=True)
            return None


class ChromaIndex:
    """Persistent Chroma index with local/OpenAI embeddings and keyword fallback."""

    def __init__(
        self,
        persist_dir: str | Path,
        *,
        provider: str | None = None,
        embedding_model: str | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
    ) -> None:
        import chromadb

        settings = get_settings()
        self.persist_dir = Path(persist_dir)
        self.persist_dir.mkdir(parents=True, exist_ok=True)
        self._client = chromadb.PersistentClient(path=str(self.persist_dir))
        self._provider = (provider or settings.embedding_provider).strip().lower()
        self._embedding_model = embedding_model or settings.embedding_model
        # 集合按「后端 + 模型」隔离，避免不同维度的向量写入同一集合。
        raw_name = f"research_docs_{_slug(self._provider)}_{_slug(self._embedding_model)}"
        self._collection_name = raw_name[:63].rstrip("_")
        self._collection = self._get_collection()
        self._write_lock = threading.Lock()
        self._local_embedder = (
            LocalEmbedder(self._embedding_model) if self._provider == "local" else None
        )
        resolved_api_key = settings.llm_api_key if api_key is None else api_key
        resolved_base_url = settings.llm_base_url if base_url is None else base_url
        self._openai_client = (
            OpenAI(api_key=resolved_api_key, base_url=resolved_base_url or None)
            if self._provider == "openai" and resolved_api_key
            else None
        )

    def _get_collection(self) -> Any:
        return self._client.get_or_create_collection(
            name=self._collection_name,
            metadata={"hnsw:space": "cosine"},
        )

    def _embed(self, texts: list[str]) -> list[list[float]] | None:
        if not texts:
            return []
        if self._local_embedder is not None:
            return self._local_embedder.embed(texts)
        if self._openai_client is None:
            return None
        try:
            response = self._openai_client.embeddings.create(
                model=self._embedding_model,
                input=texts,
                timeout=15,
            )
            return [item.embedding for item in response.data]
        except Exception:
            return None

    def _matches_collection_dim(self, vector: list[float]) -> bool:
        """集合为空或向量维度一致时返回 True。"""
        try:
            sample = self._collection.get(limit=1, include=["embeddings"])
            existing = sample.get("embeddings")
            return existing is None or len(existing) == 0 or len(existing[0]) == len(vector)
        except Exception:
            return False

    def _is_unchanged(self, document_name: str, digest: str) -> bool:
        """同一文档内容哈希未变化时返回 True，避免重复 embedding。"""
        try:
            existing = self._collection.get(
                where={"document_name": document_name},
                include=["metadatas"],
            )
        except Exception:
            return False
        metadatas = existing.get("metadatas") or []
        return bool(metadatas) and all(
            (metadata or {}).get("content_hash") == digest
            for metadata in metadatas
        )

    def ingest_text(
        self,
        document_name: str,
        text: str,
        *,
        kind: str = "manual",
        symbol: str | None = None,
        url: str | None = None,
        published_at: datetime | None = None,
        chunk_size: int = 500,
        overlap: int = 50,
    ) -> int:
        document_name = document_name.strip()
        if not document_name:
            raise ValueError("document_name must not be empty")
        chunks = _chunks(text, chunk_size, overlap)
        if not chunks:
            return 0
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()

        # Chroma metadata 不接受 None，缺失字段直接省略。
        base_metadata: dict[str, Any] = {
            "document_name": document_name,
            "kind": kind,
            "content_hash": digest,
        }
        if symbol:
            base_metadata["symbol"] = symbol
        if url:
            base_metadata["url"] = url
        if published_at is not None:
            base_metadata["published_at"] = published_at.isoformat()

        with self._write_lock:
            if self._is_unchanged(document_name, digest):
                return 0
            self._collection.delete(where={"document_name": document_name})
            embeddings = self._embed(chunks)
            if embeddings is None:
                # Chroma still persists the chunks; retrieval will use keyword scores.
                embeddings = [[0.0] for _ in chunks]
            elif not self._matches_collection_dim(embeddings[0]):
                # 旧集合存的是模型不可用时的占位向量，重建后按新维度写入。
                logger.warning(
                    "embedding dimension changed, rebuilding collection %s",
                    self._collection_name,
                )
                self._client.delete_collection(self._collection_name)
                self._collection = self._get_collection()
            ids = [
                hashlib.sha256(f"{document_name}:{index}:{chunk}".encode()).hexdigest()
                for index, chunk in enumerate(chunks)
            ]
            self._collection.add(
                ids=ids,
                documents=chunks,
                embeddings=embeddings,
                metadatas=[
                    {**base_metadata, "chunk_index": index}
                    for index in range(len(chunks))
                ],
            )
        return len(chunks)

    def add_documents(self, docs: list[dict[str, Any]]) -> int:
        return sum(
            self.ingest_text(str(doc["document_name"]), str(doc["text"]))
            for doc in docs
        )

    @staticmethod
    def _hit_from(metadata: Any, chunk: str, score: float) -> DocHit:
        meta = metadata or {}
        published_at: datetime | None = None
        raw_published = meta.get("published_at")
        if raw_published:
            try:
                published_at = datetime.fromisoformat(str(raw_published))
            except ValueError:
                published_at = None
        return DocHit(
            document_name=str(meta.get("document_name", "unknown")),
            chunk=chunk,
            score=score,
            kind=meta.get("kind"),
            symbol=meta.get("symbol"),
            url=meta.get("url"),
            published_at=published_at,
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
            scored.append(self._hit_from(metadata, chunk, score))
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
            hits.append(self._hit_from(metadata, document or "", score))
        return hits


_default_index: ChromaIndex | None = None
_index_lock = threading.Lock()


def get_index() -> ChromaIndex:
    global _default_index
    persist_dir = get_settings().chroma_dir
    with _index_lock:
        if _default_index is None or _default_index.persist_dir != persist_dir:
            _default_index = ChromaIndex(persist_dir)
        return _default_index


def ingest_text(document_name: str, text: str) -> int:
    return get_index().ingest_text(document_name, text)


def search(query: str, top_k: int = 3) -> list[DocHit]:
    return get_index().search(query, top_k)
