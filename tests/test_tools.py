from types import SimpleNamespace

import pytest

import src.app.tools  # noqa: F401  registers all tools on import
from src.app.models.tool_schemas import (
    CalendarResult,
    HistoryResult,
    IndicatorResult,
    InstrumentResult,
    NewsResult,
    PortfolioSnapshot,
    Quote,
    QuoteQuery,
    ReportResult,
    ToolError,
)
from src.app.services.db import init_db
from src.app.tools import market, portfolio
from src.app.tools.registry import (
    Permission,
    get,
    get_tool,
    invoke,
    list_by_permission,
    list_tools,
)
from tests.fake_market_service import FakeMarketService

EXPECTED_TOOLS = {
    "get_quote",
    "get_history",
    "compute_indicator",
    "get_news",
    "search_reports",
    "search_instrument",
    "get_trading_calendar",
    "get_portfolio",
    "search_docs",
    "propose_trade",
    "execute_paper_trade",
    "write_memory",
    "retrieve_memory",
}


@pytest.fixture(autouse=True)
def fake_market() -> FakeMarketService:
    service = FakeMarketService()
    market.set_service(service)
    yield service
    market.set_service(None)


def test_registry_contains_expected_tools() -> None:
    assert EXPECTED_TOOLS <= {spec.name for spec in list_tools()}


def test_every_tool_has_schema_and_permission() -> None:
    for spec in list_tools():
        schema = spec.json_schema()
        assert schema["type"] == "object"
        assert schema["title"] == spec.name
        assert spec.description
        assert isinstance(spec.permission, Permission)


def test_get_and_list_by_permission() -> None:
    spec = get("get_quote")
    assert spec.params_schema is QuoteQuery
    read_tools = list_by_permission("read")
    assert {
        "get_quote",
        "get_history",
        "compute_indicator",
        "get_news",
        "search_reports",
        "search_instrument",
        "get_trading_calendar",
        "get_portfolio",
    } <= {item.name for item in read_tools}
    assert all(item.permission == Permission.READ for item in read_tools)


@pytest.mark.parametrize(
    ("name", "payload", "expected_type"),
    [
        ("get_quote", {"symbol": "000001"}, Quote),
        ("get_history", {"symbol": "000001", "limit": 5}, HistoryResult),
        (
            "compute_indicator",
            {"symbol": "000001", "indicator": "sma", "window": 3},
            IndicatorResult,
        ),
        (
            "compute_indicator",
            {"symbol": "000001", "indicator": "rsi", "window": 3},
            IndicatorResult,
        ),
    ],
)
def test_market_tools_are_invocable_through_registry(
    name: str,
    payload: dict,
    expected_type: type,
) -> None:
    result = invoke(name, payload)
    assert isinstance(result, expected_type)
    expected_type.model_validate(result.model_dump())
    assert result.error is None


def test_market_values_and_symbol_normalization() -> None:
    quote = invoke("get_quote", {"symbol": "sz000001"})
    assert quote.symbol == "000001.SZ"
    assert quote.price == 100.0
    assert quote.currency == "CNY"
    assert quote.source == "fake"

    history = invoke("get_history", {"symbol": "000001", "limit": 5})
    assert history.symbol == "000001.SZ"
    assert history.interval == "1d"
    assert len(history.bars) == 5

    # compute_indicator requests window * 3 bars: closes 100..108, last 3 = 106..108.
    indicator = invoke(
        "compute_indicator",
        {"symbol": "000001", "indicator": "sma", "window": 3},
    )
    assert indicator.value == pytest.approx(107.0)

    rsi = invoke(
        "compute_indicator",
        {"symbol": "000001", "indicator": "rsi", "window": 3},
    )
    assert rsi.value == 100.0


def test_market_tools_delegate_once_to_service(fake_market: FakeMarketService) -> None:
    invoke("get_quote", {"symbol": "000001"})
    invoke("get_history", {"symbol": "000001", "limit": 5})
    invoke("compute_indicator", {"symbol": "000001", "indicator": "sma", "window": 3})

    assert [name for name, _ in fake_market.calls] == [
        "get_quote",
        "get_history",
        "get_history",
    ]


def test_market_history_respects_interval_and_limit(fake_market: FakeMarketService) -> None:
    history = invoke("get_history", {"symbol": "600519", "interval": "30m", "limit": 30})
    assert history.interval == "30m"
    assert len(history.bars) == 30
    assert fake_market.calls[-1][1].interval == "30m"


def test_insufficient_data_returns_structured_error(fake_market: FakeMarketService) -> None:
    fake_market.bars = []
    result = invoke(
        "compute_indicator",
        {"symbol": "600519", "indicator": "sma", "window": 20},
    )
    assert result.value is None
    assert result.error is not None
    assert result.error.code == "insufficient_data"


@pytest.mark.parametrize("code", ["timeout", "network_error"])
def test_service_errors_return_structured_errors(
    fake_market: FakeMarketService,
    code: str,
) -> None:
    fake_market.error = ToolError(code=code, message="provider unavailable", retryable=True)

    result = invoke("get_quote", {"symbol": "000001"})
    assert isinstance(result, Quote)
    assert result.price is None
    assert result.error is not None
    assert result.error.code == code

    history = invoke("get_history", {"symbol": "000001", "limit": 5})
    assert history.error is not None
    assert history.error.code == code


@pytest.mark.parametrize(
    ("name", "payload", "expected_type"),
    [
        ("get_news", {"symbol": "600519", "limit": 5}, NewsResult),
        ("get_news", {"query": "白酒", "limit": 5}, NewsResult),
        ("search_reports", {"symbol": "600519", "limit": 5}, ReportResult),
        ("search_instrument", {"query": "600519"}, InstrumentResult),
        ("get_trading_calendar", {}, CalendarResult),
    ],
)
def test_news_tools_are_invocable_and_read_only(
    name: str,
    payload: dict,
    expected_type: type,
) -> None:
    spec = get(name)
    assert spec.permission is Permission.READ

    result = invoke(name, payload)
    assert isinstance(result, expected_type)
    expected_type.model_validate(result.model_dump())
    assert result.error is None


def test_news_tools_return_fixture_items() -> None:
    news = invoke("get_news", {"symbol": "600519", "limit": 5})
    assert news.items and news.items[0].title
    assert news.source == "fake"

    reports = invoke("search_reports", {"symbol": "600519", "limit": 5})
    assert reports.items and reports.items[0].rating == "买入"

    instruments = invoke("search_instrument", {"query": "茅台"})
    assert instruments.items and instruments.items[0].symbol == "600519.SH"


def test_get_portfolio_is_invocable_through_registry(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "paper.sqlite3"
    init_db(db_path).close()
    monkeypatch.setattr(
        portfolio,
        "get_settings",
        lambda: SimpleNamespace(db_path=db_path),
    )

    result = invoke("get_portfolio", {"account_id": "paper"})

    assert isinstance(result, PortfolioSnapshot)
    PortfolioSnapshot.model_validate(result.model_dump())
    assert result.error is None
    assert [(position.symbol, position.qty) for position in result.positions] == [
        ("AAPL", 10),
        ("MSFT", 5),
        ("SPY", 20),
    ]
    assert result.positions[0].avg_cost == 185.50


def test_execute_tool_rejects_invalid_token(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    spec = get_tool("execute_paper_trade")
    assert spec.permission is Permission.EXECUTE

    db_path = tmp_path / "paper.sqlite3"
    monkeypatch.setenv("DB_PATH", str(db_path))
    init_db(db_path).close()

    result = spec.func(
        spec.params_schema(proposal_id="p-1", approval_token="t-1")
    )
    assert result.status == "rejected"
    assert result.filled_qty == 0
