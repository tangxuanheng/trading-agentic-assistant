from datetime import date, datetime, timezone
from types import SimpleNamespace

import pytest

from src.app.data.store import MarketStore, NewsRow, ReportRow
from src.app.services import rag as rag_service
from src.app.services import rag_pipeline
from src.app.services.rag import ChromaIndex


def _news_row() -> NewsRow:
    return NewsRow(
        id="em-news-1",
        symbol="600519.SH",
        title="贵州茅台发布分红公告",
        summary="公司拟每 10 股派发现金红利，渠道库存保持平稳。",
        url="https://example.com/news/1",
        source="eastmoney",
        published_at=datetime(2026, 12, 10, 9, 30, tzinfo=timezone.utc),
        fetched_at=datetime(2026, 12, 11, 8, 0, tzinfo=timezone.utc),
    )


def _report_row() -> ReportRow:
    return ReportRow(
        id="em-report-1",
        symbol="600519.SH",
        title="贵州茅台：维持买入评级",
        org="示例证券",
        rating="买入",
        publish_date=date(2026, 12, 9),
        eps_forecast="68.5",
        pe_forecast="22.1",
        url="https://example.com/report/1",
        source="eastmoney",
        fetched_at=datetime(2026, 12, 11, 8, 0, tzinfo=timezone.utc),
    )


class _RecordingIndex:
    def __init__(self, fail_names: set[str] | None = None) -> None:
        self.calls: list[dict] = []
        self._fail = fail_names or set()

    def ingest_text(self, document_name: str, text: str, **kwargs) -> int:
        if document_name in self._fail:
            raise RuntimeError("boom")
        self.calls.append(
            {"document_name": document_name, "text": text, **kwargs}
        )
        return 1


def test_ingest_news_document_metadata_roundtrip(tmp_path) -> None:
    index = ChromaIndex(tmp_path / "chroma", provider="none")
    row = _news_row()
    name, text = rag_pipeline.news_document(row)

    written = index.ingest_text(
        name,
        text,
        kind=rag_pipeline.NEWS_KIND,
        symbol=row.symbol,
        url=row.url,
        published_at=row.published_at,
    )

    assert written == 1
    hits = index.search("茅台 分红", top_k=3)
    assert hits
    hit = hits[0]
    assert hit.document_name == name
    assert hit.kind == rag_pipeline.NEWS_KIND
    assert hit.symbol == row.symbol
    assert hit.url == row.url
    assert hit.published_at == row.published_at


def test_ingest_same_content_is_skipped(tmp_path) -> None:
    index = ChromaIndex(tmp_path / "chroma", provider="none")
    name, text = rag_pipeline.news_document(_news_row())

    first = index.ingest_text(name, text, kind=rag_pipeline.NEWS_KIND)
    second = index.ingest_text(name, text, kind=rag_pipeline.NEWS_KIND)

    assert first == 1
    assert second == 0
    assert len(index._collection.get().get("ids") or []) == first


def test_ingest_changed_content_replaces_chunks(tmp_path) -> None:
    index = ChromaIndex(tmp_path / "chroma", provider="none")
    name, text = rag_pipeline.news_document(_news_row())
    index.ingest_text(name, text, kind=rag_pipeline.NEWS_KIND)

    written = index.ingest_text(
        name, text + "\n新增：公司上调全年营收指引。", kind=rag_pipeline.NEWS_KIND
    )

    assert written == 1
    hits = index.search("营收指引", top_k=3)
    assert hits and hits[0].document_name == name


def test_ingest_documents_dispatches_and_isolates_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recording = _RecordingIndex(fail_names={"news:em-news-1"})
    monkeypatch.setattr(rag_pipeline.rag, "get_index", lambda: recording)

    rows = [
        _news_row(),
        NewsRow(
            id="em-news-2",
            symbol=None,
            title="白酒行业渠道跟踪",
            summary="渠道库存环比下降。",
            url=None,
            source="akshare",
            published_at=None,
            fetched_at=datetime(2026, 12, 11, 8, 0, tzinfo=timezone.utc),
        ),
    ]

    written = rag_pipeline.ingest_documents(rag_pipeline.NEWS_KIND, rows)

    assert written == 1
    assert [call["document_name"] for call in recording.calls] == ["news:em-news-2"]


def test_ingest_documents_respects_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    recording = _RecordingIndex()
    monkeypatch.setattr(rag_pipeline.rag, "get_index", lambda: recording)
    monkeypatch.setattr(
        rag_pipeline,
        "get_settings",
        lambda: SimpleNamespace(rag_auto_ingest=False),
    )

    assert rag_pipeline.ingest_documents(rag_pipeline.NEWS_KIND, [_news_row()]) == 0
    assert recording.calls == []


def test_backfill_documents_feeds_recent_rows(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "market.sqlite3"
    store = MarketStore(db_path)
    store.init_schema()
    store.upsert_news([_news_row()])
    store.upsert_reports([_report_row()])
    store.close()

    recording = _RecordingIndex()
    monkeypatch.setattr(rag_pipeline.rag, "get_index", lambda: recording)
    monkeypatch.setattr(
        rag_pipeline,
        "get_settings",
        lambda: SimpleNamespace(
            rag_auto_ingest=True,
            rag_backfill_limit=10,
            market_db_path=db_path,
        ),
    )

    result = rag_pipeline.backfill_documents()

    assert result == {rag_pipeline.NEWS_KIND: 1, rag_pipeline.REPORT_KIND: 1}
    names = {call["document_name"] for call in recording.calls}
    assert names == {"news:em-news-1", "report:em-report-1"}
    report_call = next(
        call for call in recording.calls if call["document_name"].startswith("report:")
    )
    assert report_call["published_at"] == datetime(2026, 12, 9, 0, 0)

    # 重复回填不报错（内容哈希判重由索引层负责）。
    rag_pipeline.backfill_documents()


def test_news_document_contains_source_fields() -> None:
    name, text = rag_pipeline.news_document(_news_row())
    assert name == "news:em-news-1"
    assert "贵州茅台发布分红公告" in text
    assert "eastmoney" in text
    assert "600519.SH" in text


def test_report_document_contains_rating_and_forecast() -> None:
    name, text = rag_pipeline.report_document(_report_row())
    assert name == "report:em-report-1"
    assert "示例证券" in text
    assert "买入" in text
    assert "68.5" in text


def test_manual_ingest_defaults_to_manual_kind(tmp_path) -> None:
    index = ChromaIndex(tmp_path / "chroma", provider="none")
    index.ingest_text("industry.md", "白酒行业渠道库存需要持续跟踪。")

    hits = index.search("渠道库存", top_k=1)

    assert hits and hits[0].kind == "manual"
    assert hits[0].symbol is None
    assert hits[0].url is None
    assert hits[0].published_at is None


def test_index_metadata_includes_content_hash(tmp_path) -> None:
    index = ChromaIndex(tmp_path / "chroma", provider="none")
    name, text = rag_pipeline.news_document(_news_row())
    index.ingest_text(name, text, kind=rag_pipeline.NEWS_KIND)

    stored = index._collection.get(where={"document_name": name})
    metadatas = stored.get("metadatas") or []

    assert metadatas and all(meta.get("content_hash") for meta in metadatas)


def test_rag_service_search_still_returns_hits(tmp_path, monkeypatch) -> None:
    index = ChromaIndex(tmp_path / "chroma", provider="none")
    index.ingest_text("company.md", "贵州茅台披露年度分红方案。")

    monkeypatch.setattr(rag_service, "get_index", lambda: index)
    hits = rag_service.search("茅台 分红", top_k=1)

    assert hits and hits[0].document_name == "company.md"
