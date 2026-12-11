import sys
from datetime import date

import pytest

import src.app.nodes  # noqa: F401  imports the research module
from src.app.models.state_models import ResearchSummary
from src.app.models.tool_schemas import (
    Bar,
    DocHit,
    DocQuery,
    DocSearchResult,
    HistoryResult,
    IndicatorResult,
    Quote,
)
from src.app.services import rag as rag_service
from src.app.services.rag import ChromaIndex
from src.app.tools.rag import search_docs

research_module = sys.modules["src.app.nodes.research"]


def test_research_summary_contains_at_least_two_evidence_items(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_invoke(name: str, payload: dict):
        if name == "search_docs":
            return DocSearchResult(
                hits=[
                    DocHit(
                        document_name="600519-research.md",
                        chunk="贵州茅台披露年度分红方案。",
                        score=0.92,
                    ),
                    DocHit(
                        document_name="industry.md",
                        chunk="白酒行业销量数据来自已披露报告。",
                        score=0.75,
                    ),
                ]
            )
        if name == "get_quote":
            return Quote(
                symbol=payload["symbol"],
                price=1688.0,
                currency="CNY",
                as_of=date(2026, 12, 9),
            )
        if name == "get_history":
            return HistoryResult(
                symbol=payload["symbol"],
                bars=[
                    Bar(
                        date=date(2026, 12, 9),
                        open=1670.0,
                        high=1690.0,
                        low=1660.0,
                        close=1688.0,
                        volume=10000,
                    )
                ],
            )
        if name == "compute_indicator":
            return IndicatorResult(
                symbol=payload["symbol"],
                indicator="sma",
                window=payload["window"],
                value=1650.5,
            )
        raise AssertionError(f"unexpected tool: {name}")

    class FakeLLM:
        def summarize_research(self, user_input: str, evidence: list) -> str:
            assert user_input == "研究 600519"
            assert len(evidence) >= 2
            return "摘要仅基于 mock 证据。"

    monkeypatch.setattr(research_module, "invoke", fake_invoke)
    monkeypatch.setattr(research_module, "get_llm_client", lambda: FakeLLM())

    output = research_module.research({"user_input": "研究 600519"})
    summary = ResearchSummary.model_validate(output["research_summary"])

    assert len(summary.evidence) >= 2
    assert summary.summary == "摘要仅基于 mock 证据。"
    assert summary.insufficient_evidence is False
    assert all(item.source and item.fetched_at and item.snippet for item in summary.evidence)
    assert all(0.0 <= item.confidence <= 1.0 for item in summary.evidence)


def test_research_marks_insufficient_evidence_without_calling_llm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        research_module,
        "invoke",
        lambda name, payload: DocSearchResult(),
    )

    def fail_if_called():
        raise AssertionError("LLM must not be called without enough evidence")

    monkeypatch.setattr(research_module, "get_llm_client", fail_if_called)
    output = research_module.research({"user_input": "研究一下"})
    summary = ResearchSummary.model_validate(output["research_summary"])

    assert summary.evidence == []
    assert summary.insufficient_evidence is True
    assert "证据不足" in summary.summary


def test_chroma_keyword_fallback_and_search_docs_schema(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    index = ChromaIndex(tmp_path / "chroma", provider="none")
    assert index.ingest_text(
        "company.md", "贵州茅台披露年度分红方案，股票代码为 600519。"
    ) == 1
    index.ingest_text("industry.md", "白酒行业渠道库存需要持续跟踪。")

    monkeypatch.setattr(rag_service, "get_index", lambda: index)
    result = search_docs(DocQuery(query="茅台 分红", top_k=2))

    assert result.hits
    assert result.hits[0].document_name == "company.md"
    assert "分红" in result.hits[0].chunk
    assert result.hits[0].score > 0
    assert set(result.hits[0].model_dump()) == {"document_name", "chunk", "score"}


def test_chroma_local_embedding_path(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FakeEmbedder:
        def __init__(self, model_name: str) -> None:
            self.model_name = model_name

        def embed(self, texts: list[str]) -> list[list[float]]:
            # 用确定性向量替代真实模型，避免测试下载权重。
            return [[1.0, 0.0] if "茅台" in text else [0.0, 1.0] for text in texts]

    monkeypatch.setattr(rag_service, "LocalEmbedder", FakeEmbedder)
    index = ChromaIndex(tmp_path / "chroma", provider="local")
    index.ingest_text("company.md", "贵州茅台披露年度分红方案。")
    index.ingest_text("industry.md", "白酒行业渠道库存需要持续跟踪。")

    hits = index.search("茅台", top_k=2)

    assert [hit.document_name for hit in hits][0] == "company.md"
    assert hits[0].score > hits[1].score
