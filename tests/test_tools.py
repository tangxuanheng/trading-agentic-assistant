from types import SimpleNamespace

import pandas as pd
import pytest

import src.app.tools  # noqa: F401  registers all tools on import
from src.app.models.tool_schemas import (
    HistoryResult,
    IndicatorResult,
    PortfolioSnapshot,
    Quote,
    QuoteQuery,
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

REAL_DOWNLOAD_HISTORY = market._download_history

EXPECTED_TOOLS = {
    "get_quote",
    "get_history",
    "compute_indicator",
    "get_portfolio",
    "search_docs",
    "propose_trade",
    "execute_paper_trade",
    "write_memory",
    "retrieve_memory",
}


@pytest.fixture
def history_frame() -> pd.DataFrame:
    closes = [100.0 + index for index in range(120)]
    return pd.DataFrame(
        {
            "日期": pd.date_range("2025-01-01", periods=120, freq="B"),
            "开盘": [close - 0.5 for close in closes],
            "收盘": closes,
            "最高": [close + 1.0 for close in closes],
            "最低": [close - 1.0 for close in closes],
            "成交量": [1000 + index for index in range(120)],
        }
    )


@pytest.fixture(autouse=True)
def mock_market_provider(
    monkeypatch: pytest.MonkeyPatch,
    history_frame: pd.DataFrame,
):
    market._CACHE.clear()

    def fake_download(symbol: str, days: int, timeout_seconds: float) -> pd.DataFrame:
        assert symbol
        assert timeout_seconds > 0
        return history_frame.tail(days).copy()

    monkeypatch.setattr(market, "_download_history", fake_download)
    yield
    market._CACHE.clear()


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
    assert {"get_quote", "get_history", "compute_indicator", "get_portfolio"} <= {
        item.name for item in read_tools
    }
    assert all(item.permission == Permission.READ for item in read_tools)


@pytest.mark.parametrize(
    ("name", "payload", "expected_type"),
    [
        ("get_quote", {"symbol": "000001"}, Quote),
        ("get_history", {"symbol": "000001", "days": 5}, HistoryResult),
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


def test_market_values_and_symbol_normalization(history_frame: pd.DataFrame) -> None:
    quote = invoke("get_quote", {"symbol": "sz000001"})
    assert quote.symbol == "000001"
    assert quote.price == float(history_frame["收盘"].iloc[-1])
    assert quote.currency == "CNY"

    history = invoke("get_history", {"symbol": "000001", "days": 5})
    assert len(history.bars) == 5

    indicator = invoke(
        "compute_indicator",
        {"symbol": "000001", "indicator": "sma", "window": 3},
    )
    assert indicator.value == pytest.approx(history_frame["收盘"].tail(3).mean())

    rsi = invoke(
        "compute_indicator",
        {"symbol": "000001", "indicator": "rsi", "window": 3},
    )
    assert rsi.value == 100.0


def test_market_cache_avoids_repeated_requests(
    monkeypatch: pytest.MonkeyPatch,
    history_frame: pd.DataFrame,
) -> None:
    calls = []

    def fake_download(symbol: str, days: int, timeout_seconds: float) -> pd.DataFrame:
        calls.append((symbol, days))
        return history_frame.tail(days).copy()

    monkeypatch.setattr(market, "_download_history", fake_download)
    invoke("get_quote", {"symbol": "000001"})
    invoke("get_quote", {"symbol": "000001"})
    assert calls == [("000001", 10)]


def test_akshare_provider_uses_current_history_interface(
    monkeypatch: pytest.MonkeyPatch,
    history_frame: pd.DataFrame,
) -> None:
    import akshare as ak

    captured = {}

    def fake_history(**kwargs):
        captured.update(kwargs)
        return history_frame

    monkeypatch.setattr(ak, "stock_zh_a_hist_em", fake_history)
    result = REAL_DOWNLOAD_HISTORY("000001", days=5, timeout_seconds=1.0)

    assert result is history_frame
    assert captured["symbol"] == "000001"
    assert captured["period"] == "daily"
    assert captured["adjust"] == ""
    assert len(captured["start_date"]) == 8
    assert len(captured["end_date"]) == 8


@pytest.mark.parametrize(
    ("exception", "code"),
    [
        (TimeoutError("slow provider"), "timeout"),
        (ConnectionError("provider unavailable"), "network_error"),
    ],
)
def test_network_failures_return_structured_errors(
    monkeypatch: pytest.MonkeyPatch,
    exception: Exception,
    code: str,
) -> None:
    def fail_download(symbol: str, days: int, timeout_seconds: float):
        raise exception

    monkeypatch.setattr(market, "_download_history", fail_download)
    result = invoke("get_quote", {"symbol": "000001"})
    assert isinstance(result, Quote)
    assert result.price is None
    assert result.error is not None
    assert result.error.code == code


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
