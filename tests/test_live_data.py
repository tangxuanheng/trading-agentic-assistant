"""Live network smoke tests for the market data layer.

Skipped by default. Enable explicitly with ``RUN_LIVE_DATA_TESTS=1``:

    RUN_LIVE_DATA_TESTS=1 pytest tests/test_live_data.py -q
"""

import os

import pytest

from src.app.config import Settings
from src.app.data.providers import EastmoneyProvider, ProviderError, SinaProvider
from src.app.data.service import MarketDataService
from src.app.data.symbols import parse_symbol
from src.app.models.tool_schemas import HistoryQuery

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(
        os.getenv("RUN_LIVE_DATA_TESTS") != "1",
        reason="set RUN_LIVE_DATA_TESTS=1 to run network live data tests",
    ),
]


@pytest.fixture
def service(tmp_path):
    settings = Settings(market_db_path=tmp_path / "market.sqlite3")
    market_service = MarketDataService(settings=settings)
    try:
        yield market_service
    finally:
        market_service.close()


def test_live_quote(service):
    quote = service.get_quote("600519")
    assert quote.price is not None and quote.price > 0, quote.error
    assert quote.source


def test_live_daily_history(service):
    result = service.get_history(HistoryQuery(symbol="600519", interval="1d", limit=5))
    assert result.error is None, result.error
    assert len(result.bars) >= 1


def test_live_five_minute_history(service):
    result = service.get_history(HistoryQuery(symbol="600519", interval="5m", limit=5))
    assert result.error is None, result.error
    assert len(result.bars) >= 1


def test_live_sina_quote():
    with SinaProvider() as provider:
        try:
            quotes = provider.get_quotes([parse_symbol("600519")])
        except ProviderError as exc:
            pytest.skip(f"sina quote unavailable: {exc}")
    assert quotes
    assert quotes[0].price > 0


def test_live_eastmoney_news():
    with EastmoneyProvider() as provider:
        try:
            items = provider.search_news(
                parse_symbol("600519"), "600519", limit=3
            )
        except ProviderError as exc:
            if exc.code in {"rate_limited", "network_error", "timeout"}:
                pytest.skip(f"eastmoney news temporarily unavailable: {exc}")
            raise
    assert items
    assert items[0].title
