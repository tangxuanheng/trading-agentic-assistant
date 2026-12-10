"""Offline unit tests for query/research market routing and interval detection."""

import sys
from datetime import date

import pytest

import src.app.nodes  # noqa: F401  imports the query/research modules
from src.app.models.tool_schemas import (
    Bar,
    DocSearchResult,
    HistoryResult,
    IndicatorResult,
    NewsItem,
    NewsResult,
    PortfolioSnapshot,
    Quote,
    ReportItem,
    ReportResult,
)
from src.app.nodes.query import _detect_interval

query_module = sys.modules["src.app.nodes.query"]
research_module = sys.modules["src.app.nodes.research"]


def _make_invoke(calls: list[tuple[str, dict]]):
    """Record calls and return typed fixtures; unknown tools never raise."""

    def fake_invoke(name: str, payload: dict):
        calls.append((name, payload))
        symbol = payload.get("symbol") or "600519.SH"
        if name == "get_quote":
            return Quote(
                symbol=symbol,
                price=1688.0,
                currency="CNY",
                as_of=date(2026, 12, 9),
            )
        if name == "get_history":
            return HistoryResult(
                symbol=symbol,
                interval=payload.get("interval", "1d"),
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
                symbol=symbol,
                indicator=payload.get("indicator", "sma"),
                window=payload.get("window", 20),
                value=1650.5,
            )
        if name == "get_news":
            return NewsResult(
                items=[
                    NewsItem(
                        id="news-1",
                        title="测试新闻：公司披露年度经营数据",
                        summary="fake 新闻摘要。",
                        source="fake",
                        symbol=payload.get("symbol"),
                    )
                ]
            )
        if name == "search_reports":
            return ReportResult(
                items=[
                    ReportItem(
                        id="report-1",
                        symbol=symbol,
                        title="测试研报：维持买入评级",
                        org="测试证券",
                        rating="买入",
                    )
                ]
            )
        if name == "search_docs":
            return DocSearchResult()
        if name == "get_portfolio":
            return PortfolioSnapshot(account_id="paper")
        # Unexpected tools must not crash the node under test.
        return PortfolioSnapshot(account_id="paper")

    return fake_invoke


class _LocalSummaryLLM:
    """No API key: return an empty summary so the node keeps local evidence."""

    def summarize_research(self, user_input: str, evidence: list) -> str:
        return ""


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("600519 行情怎么样", "1d"),
        ("600519 1分钟线", "1m"),
        ("600519 1m", "1m"),
        ("600519 5分钟", "5m"),
        ("600519 5m", "5m"),
        ("600519 30分钟线", "30m"),
        ("600519 30m", "30m"),
        ("600519 周线", "1w"),
        ("600519 weekly", "1w"),
        ("600519 月线", "1M"),
        ("600519 月k", "1M"),
        ("600519 1M", "1M"),
        ("600519 1m", "1m"),
    ],
)
def test_detect_interval(text: str, expected: str) -> None:
    assert _detect_interval(text) == expected


def test_query_routes_intraday_history_interval_and_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, dict]] = []
    monkeypatch.setattr(query_module, "invoke", _make_invoke(calls))

    query_module.query({"user_input": "600519 30分钟线"})

    history_payloads = [payload for name, payload in calls if name == "get_history"]
    assert history_payloads
    assert history_payloads[0]["interval"] == "30m"
    assert history_payloads[0]["limit"] == 30


def test_query_routes_weekly_history_interval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, dict]] = []
    monkeypatch.setattr(query_module, "invoke", _make_invoke(calls))

    query_module.query({"user_input": "600519 周线"})

    history_payloads = [payload for name, payload in calls if name == "get_history"]
    assert history_payloads
    assert history_payloads[0]["interval"] == "1w"


def test_query_routes_news_to_get_news(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, dict]] = []
    monkeypatch.setattr(query_module, "invoke", _make_invoke(calls))

    query_module.query({"user_input": "600519 最新新闻"})

    news_payloads = [payload for name, payload in calls if name == "get_news"]
    assert news_payloads
    assert news_payloads[0]["symbol"] == "600519"


def test_query_routes_reports_to_search_reports(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, dict]] = []
    monkeypatch.setattr(query_module, "invoke", _make_invoke(calls))

    query_module.query({"user_input": "600519 研报"})

    report_payloads = [
        payload for name, payload in calls if name == "search_reports"
    ]
    assert report_payloads
    assert report_payloads[0]["symbol"] == "600519"


def test_research_routes_news_to_get_news(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, dict]] = []
    monkeypatch.setattr(research_module, "invoke", _make_invoke(calls))
    monkeypatch.setattr(
        research_module, "get_llm_client", lambda: _LocalSummaryLLM()
    )

    research_module.research({"user_input": "研究 600519 最新新闻"})

    news_payloads = [payload for name, payload in calls if name == "get_news"]
    assert news_payloads
    assert news_payloads[0]["symbol"] == "600519"


def test_research_routes_reports_to_search_reports(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, dict]] = []
    monkeypatch.setattr(research_module, "invoke", _make_invoke(calls))
    monkeypatch.setattr(
        research_module, "get_llm_client", lambda: _LocalSummaryLLM()
    )

    research_module.research({"user_input": "分析 600519 研报"})

    report_payloads = [
        payload for name, payload in calls if name == "search_reports"
    ]
    assert report_payloads
    assert report_payloads[0]["symbol"] == "600519"
