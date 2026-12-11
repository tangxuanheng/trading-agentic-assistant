"""Offline tests for the market data orchestration service."""

import threading
import time
from datetime import date, datetime, time as dt_time, timedelta
from zoneinfo import ZoneInfo

import pytest

from src.app.config import Settings
from src.app.data.providers import (
    BarSnapshot,
    InstrumentSnapshot,
    NewsSnapshot,
    ProviderError,
    QuoteSnapshot,
    ReportSnapshot,
    TradeDaySnapshot,
)
from src.app.data.service import MarketDataService
from src.app.data.store import (
    BarRow,
    InstrumentRow,
    MarketStore,
    NewsRow,
    QuoteRow,
    ReportRow,
    TradeDayRow,
)
from src.app.models.tool_schemas import (
    CalendarQuery,
    HistoryQuery,
    InstrumentQuery,
    NewsQuery,
    ReportQuery,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")


class Clock:
    """Mutable clock injected through ``now_fn`` to avoid real sleeps."""

    def __init__(self, moment: datetime) -> None:
        self.moment = moment

    def __call__(self) -> datetime:
        return self.moment

    def advance(self, seconds: float) -> None:
        self.moment = self.moment + timedelta(seconds=seconds)


@pytest.fixture()
def store(tmp_path):
    market = MarketStore(tmp_path / "market.sqlite3")
    market.init_schema()
    try:
        yield market
    finally:
        market.close()


def _service(store, clock, **overrides) -> MarketDataService:
    kwargs = dict(
        quote_providers=[],
        daily_bar_providers=[],
        minute_bar_providers=[],
        news_providers=[],
        report_providers=[],
        instrument_providers=[],
        calendar_providers=[],
        now_fn=clock,
    )
    kwargs.update(overrides)
    return MarketDataService(settings=Settings(), store=store, **kwargs)


# -- snapshot / row helpers ------------------------------------------------


def _quote_snapshot(
    price: float,
    ts: datetime,
    *,
    symbol: str = "600519.SH",
    source: str = "tencent",
    priority: int = 80,
) -> QuoteSnapshot:
    return QuoteSnapshot(
        symbol=symbol,
        price=price,
        prev_close=price - 1,
        open=price - 0.5,
        high=price + 1,
        low=price - 2,
        volume=1000,
        amount=1_000_000.0,
        pct_chg=1.0,
        ts=ts,
        source=source,
        source_priority=priority,
    )


def _bar_snapshot(
    day: date,
    *,
    symbol: str = "600519.SH",
    interval: str = "1d",
    adjust: str = "none",
    close: float = 10.5,
    open_: float = 10.0,
    high: float = 11.0,
    low: float = 9.0,
    volume: int = 1000,
    source: str = "eastmoney",
    priority: int = 90,
) -> BarSnapshot:
    if interval == "1d":
        ts = datetime.combine(day, dt_time(15, 0), tzinfo=SHANGHAI)
    else:
        ts = datetime.combine(day, dt_time(9, 35), tzinfo=SHANGHAI)
    return BarSnapshot(
        symbol=symbol,
        interval=interval,
        adjust=adjust,
        ts=ts,
        trade_date=day,
        open=open_,
        high=high,
        low=low,
        close=close,
        volume=volume,
        amount=1_000_000.0,
        source=source,
        source_priority=priority,
    )


def _news_snapshot(
    news_id: str,
    title: str,
    published: datetime,
    *,
    symbol: str | None = "600519.SH",
    source: str = "eastmoney",
) -> NewsSnapshot:
    return NewsSnapshot(
        id=news_id,
        symbol=symbol,
        title=title,
        summary="summary",
        url=f"https://example.com/{news_id}",
        source=source,
        published_at=published,
        source_priority=90,
    )


def _report_snapshot(
    report_id: str,
    title: str,
    published: date,
    *,
    symbol: str = "600519.SH",
    source: str = "eastmoney",
) -> ReportSnapshot:
    return ReportSnapshot(
        id=report_id,
        symbol=symbol,
        title=title,
        org="中信证券",
        rating="增持",
        publish_date=published,
        eps_forecast="70.0",
        pe_forecast="30.0",
        url=f"https://example.com/{report_id}",
        source=source,
        source_priority=90,
    )


def _instrument_snapshot(
    symbol: str, code: str, exchange: str, name: str
) -> InstrumentSnapshot:
    return InstrumentSnapshot(
        symbol=symbol,
        code=code,
        exchange=exchange,
        name=name,
        board=None,
        status=None,
        source="akshare",
        source_priority=60,
    )


# -- fake providers --------------------------------------------------------


class FakeQuoteProvider:
    def __init__(self, name="tencent", priority=80, quotes=None, error=None, delay=0.0):
        self.name = name
        self.priority = priority
        self.quotes = list(quotes or [])
        self.error = error
        self.delay = delay
        self.calls = 0

    def get_quotes(self, symbols):
        self.calls += 1
        if self.delay:
            time.sleep(self.delay)
        if self.error is not None:
            raise self.error
        symbols_set = {item.symbol for item in symbols}
        return [quote for quote in self.quotes if quote.symbol in symbols_set]


class FakeBarProvider:
    def __init__(self, name="eastmoney", priority=90, bars=None, error=None):
        self.name = name
        self.priority = priority
        self.bars = list(bars or [])
        self.error = error
        self.calls = 0

    def get_bars(self, symbol, interval, start=None, end=None, limit=500, adjust="none"):
        self.calls += 1
        if self.error is not None:
            raise self.error
        rows = [
            bar
            for bar in self.bars
            if bar.interval == interval and bar.adjust == adjust
        ]
        if start is not None:
            rows = [bar for bar in rows if bar.trade_date >= start]
        if end is not None:
            rows = [bar for bar in rows if bar.trade_date <= end]
        rows.sort(key=lambda bar: bar.ts)
        if limit:
            rows = rows[-limit:]
        return rows


class FakeNewsProvider:
    def __init__(self, name="eastmoney", priority=90, items=None, error=None):
        self.name = name
        self.priority = priority
        self.items = list(items or [])
        self.error = error
        self.calls = 0

    def search_news(self, symbol, query, limit=10, since=None):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return list(self.items)[:limit]


class FakeReportProvider:
    def __init__(self, name="eastmoney", priority=90, items=None, error=None):
        self.name = name
        self.priority = priority
        self.items = list(items or [])
        self.error = error
        self.calls = 0

    def get_reports(self, symbol, limit=10, since=None):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return list(self.items)[:limit]


class FakeInstrumentProvider:
    def __init__(self, name="akshare", priority=60, items=None, error=None):
        self.name = name
        self.priority = priority
        self.items = list(items or [])
        self.error = error
        self.calls = 0

    def search_instruments(self, query, limit=10):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return list(self.items)[:limit]

    def list_instruments(self, limit=None):
        return list(self.items)


class FakeCalendarProvider:
    def __init__(self, name="akshare", priority=60, open_days=None, error=None):
        self.name = name
        self.priority = priority
        self.open_days = list(open_days or [])
        self.error = error
        self.calls = 0

    def get_trade_days(self, start=None, end=None):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return [
            TradeDaySnapshot(trade_date=day, is_open=True, source=self.name)
            for day in self.open_days
            if (start is None or day >= start) and (end is None or day <= end)
        ]


# -- quotes ----------------------------------------------------------------


def test_quote_primary_source_success_and_persists(store):
    now = datetime(2026, 12, 10, 10, 0, tzinfo=SHANGHAI)
    provider = FakeQuoteProvider(
        "tencent", 80, quotes=[_quote_snapshot(1520.0, now)]
    )
    service = _service(store, Clock(now), quote_providers=[provider])

    quote = service.get_quote("600519")

    assert quote.error is None
    assert quote.symbol == "600519.SH"
    assert quote.price == 1520.0
    assert quote.currency == "CNY"
    assert quote.source == "tencent"
    assert quote.is_stale is False
    assert quote.as_of == now
    stored = store.get_quote("600519.SH")
    assert stored is not None and stored.price == 1520.0


def test_quote_falls_back_to_secondary_provider(store):
    now = datetime(2026, 12, 10, 10, 0, tzinfo=SHANGHAI)
    primary = FakeQuoteProvider(
        "tencent", 80, error=ProviderError("timeout", "slow", provider="tencent")
    )
    secondary = FakeQuoteProvider(
        "sina", 70, quotes=[_quote_snapshot(1500.0, now, source="sina", priority=70)]
    )
    service = _service(
        store, Clock(now), quote_providers=[primary, secondary]
    )

    quote = service.get_quote("600519.SH")

    assert quote.error is None
    assert quote.source == "sina"
    assert primary.calls == 1 and secondary.calls == 1


def test_quote_cache_hit_makes_no_provider_call(store):
    now = datetime(2026, 12, 10, 10, 0, tzinfo=SHANGHAI)
    provider = FakeQuoteProvider(
        "tencent", 80, quotes=[_quote_snapshot(1520.0, now)]
    )
    service = _service(store, Clock(now), quote_providers=[provider])

    first = service.get_quote("600519")
    second = service.get_quote("600519")

    assert provider.calls == 1
    assert first.price == second.price == 1520.0


def test_quote_all_providers_fail_without_cache_returns_error(store):
    now = datetime(2026, 12, 10, 10, 0, tzinfo=SHANGHAI)
    provider = FakeQuoteProvider(
        "tencent", 80, error=ProviderError("timeout", "slow", provider="tencent")
    )
    service = _service(store, Clock(now), quote_providers=[provider])

    quote = service.get_quote("600519")

    assert quote.error is not None
    assert quote.error.code == "timeout"
    assert quote.error.provider == "tencent"
    assert quote.price is None


def test_quote_all_providers_fail_with_local_returns_stale(store):
    now = datetime(2026, 12, 10, 10, 0, tzinfo=SHANGHAI)
    yesterday = now - timedelta(days=1)
    store.upsert_quotes(
        [
            QuoteRow(
                symbol="600519.SH",
                price=1400.0,
                prev_close=1390.0,
                open=1395.0,
                high=1410.0,
                low=1380.0,
                volume=500,
                amount=700_000.0,
                pct_chg=0.7,
                ts=yesterday,
                source="tencent",
                source_priority=80,
                fetched_at=yesterday,
            )
        ]
    )
    provider = FakeQuoteProvider(
        "tencent", 80, error=ProviderError("network_error", "down", provider="tencent")
    )
    service = _service(store, Clock(now), quote_providers=[provider])

    quote = service.get_quote("600519.SH")

    assert quote.error is None
    assert quote.price == 1400.0
    assert quote.source == "tencent"
    assert quote.is_stale is True


def test_quote_invalid_symbol_returns_structured_error(store):
    now = datetime(2026, 12, 10, 10, 0, tzinfo=SHANGHAI)
    provider = FakeQuoteProvider("tencent", 80)
    service = _service(store, Clock(now), quote_providers=[provider])

    quote = service.get_quote("not-a-symbol")

    assert quote.error is not None
    assert quote.error.code == "invalid_symbol"
    assert provider.calls == 0


def test_quote_ttl_is_short_during_trading_hours(store):
    now = datetime(2026, 12, 10, 10, 0, tzinfo=SHANGHAI)
    clock = Clock(now)
    provider = FakeQuoteProvider(
        "tencent", 80, quotes=[_quote_snapshot(1520.0, now)]
    )
    service = _service(store, clock, quote_providers=[provider])

    service.get_quote("600519")
    clock.advance(2)
    service.get_quote("600519")
    assert provider.calls == 1

    clock.advance(2)
    service.get_quote("600519")
    assert provider.calls == 2


def test_quote_ttl_is_long_off_hours(store):
    now = datetime(2026, 12, 10, 20, 0, tzinfo=SHANGHAI)
    clock = Clock(now)
    provider = FakeQuoteProvider(
        "tencent", 80, quotes=[_quote_snapshot(1520.0, now)]
    )
    service = _service(store, clock, quote_providers=[provider])

    service.get_quote("600519")
    clock.advance(30)
    service.get_quote("600519")
    assert provider.calls == 1

    clock.advance(40)
    service.get_quote("600519")
    assert provider.calls == 2


def test_quote_single_flight_deduplicates_concurrent_requests(store):
    now = datetime(2026, 12, 10, 10, 0, tzinfo=SHANGHAI)
    provider = FakeQuoteProvider(
        "tencent", 80, quotes=[_quote_snapshot(1520.0, now)], delay=0.1
    )
    service = _service(store, Clock(now), quote_providers=[provider])

    barrier = threading.Barrier(4)
    results: list[float | None] = []
    lock = threading.Lock()

    def worker() -> None:
        barrier.wait()
        quote = service.get_quote("600519")
        with lock:
            results.append(quote.price)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=5)

    assert provider.calls == 1
    assert results == [1520.0, 1520.0, 1520.0, 1520.0]


# -- history ---------------------------------------------------------------


def test_history_primary_source_stores_and_caches(store):
    now = datetime(2026, 12, 10, 16, 0, tzinfo=SHANGHAI)
    days = [date(2026, 12, 8), date(2026, 12, 9), date(2026, 12, 10)]
    provider = FakeBarProvider(
        "eastmoney", 90, bars=[_bar_snapshot(day) for day in days]
    )
    service = _service(store, Clock(now), daily_bar_providers=[provider])
    query = HistoryQuery(symbol="600519", interval="1d", limit=10)

    first = service.get_history(query)

    assert first.error is None
    assert [bar.date for bar in first.bars] == days
    assert first.source == "eastmoney"
    assert first.cache_hit is False
    assert len(store.get_bars("600519.SH", "1d", "none")) == 3

    second = service.get_history(query)

    assert provider.calls == 1
    assert second.cache_hit is True
    assert len(second.bars) == 3


def test_history_incremental_sync_does_not_duplicate(store):
    now = datetime(2026, 12, 10, 16, 0, tzinfo=SHANGHAI)
    clock = Clock(now)
    days = [date(2026, 12, 5), date(2026, 12, 8), date(2026, 12, 9)]
    provider = FakeBarProvider(
        "eastmoney", 90, bars=[_bar_snapshot(day) for day in days]
    )
    service = _service(store, clock, daily_bar_providers=[provider])
    query = HistoryQuery(symbol="600519", interval="1d", limit=10)

    service.get_history(query)
    clock.advance(120)
    provider.bars = [_bar_snapshot(day) for day in days + [date(2026, 12, 10)]]

    result = service.get_history(query)

    assert provider.calls == 2
    assert [bar.date for bar in result.bars] == days + [date(2026, 12, 10)]
    stored = store.get_bars("600519.SH", "1d", "none")
    assert len(stored) == 4
    assert len({bar.ts for bar in stored}) == 4


def test_history_all_providers_fail_uses_local_stale(store):
    now = datetime(2026, 12, 10, 16, 0, tzinfo=SHANGHAI)
    day = date(2026, 12, 10)
    store.upsert_bars(
        [
            BarRow(
                symbol="600519.SH",
                interval="1d",
                adjust="none",
                ts=datetime.combine(day, dt_time(15, 0), tzinfo=SHANGHAI),
                trade_date=day,
                open=10.0,
                high=11.0,
                low=9.0,
                close=10.5,
                volume=1000,
                amount=1_000_000.0,
                source="tencent",
                source_priority=80,
                fetched_at=now - timedelta(hours=2),
            )
        ]
    )
    provider = FakeBarProvider(
        "eastmoney",
        90,
        error=ProviderError("timeout", "slow", provider="eastmoney"),
    )
    service = _service(store, Clock(now), daily_bar_providers=[provider])

    result = service.get_history(
        HistoryQuery(symbol="600519", interval="1d", limit=10)
    )

    assert result.error is None
    assert result.is_stale is True
    assert result.source == "cache"
    assert "provider_unavailable_using_cache" in result.warnings
    assert len(result.bars) == 1


def test_history_drops_invalid_bars_with_warning(store):
    now = datetime(2026, 12, 10, 16, 0, tzinfo=SHANGHAI)
    day = date(2026, 12, 10)
    bad_ohlc = _bar_snapshot(day, open_=10.0, high=8.0, low=9.0, close=10.0)
    bad_volume = _bar_snapshot(day - timedelta(days=1), volume=-5)
    good = _bar_snapshot(day)
    provider = FakeBarProvider("eastmoney", 90, bars=[bad_ohlc, bad_volume, good])
    service = _service(store, Clock(now), daily_bar_providers=[provider])

    result = service.get_history(
        HistoryQuery(symbol="600519", interval="1d", limit=10)
    )

    assert [bar.date for bar in result.bars] == [day]
    assert "invalid_bars_dropped" in result.warnings
    assert len(store.get_bars("600519.SH", "1d", "none")) == 1


def test_history_range_too_large_returns_error(store):
    now = datetime(2026, 12, 10, 16, 0, tzinfo=SHANGHAI)
    provider = FakeBarProvider("tencent", 80)
    service = _service(store, Clock(now), minute_bar_providers=[provider])
    query = HistoryQuery(
        symbol="600519",
        interval="1m",
        start=date(2026, 12, 1),
        end=date(2026, 12, 10),
        limit=10,
    )

    result = service.get_history(query)

    assert result.error is not None
    assert result.error.code == "range_too_large"
    assert provider.calls == 0


def test_history_marks_data_truncated_when_start_not_covered(store):
    now = datetime(2026, 12, 10, 16, 0, tzinfo=SHANGHAI)
    days = [date(2026, 12, 8), date(2026, 12, 9), date(2026, 12, 10)]
    provider = FakeBarProvider(
        "eastmoney", 90, bars=[_bar_snapshot(day) for day in days]
    )
    service = _service(store, Clock(now), daily_bar_providers=[provider])
    query = HistoryQuery(
        symbol="600519",
        interval="1d",
        start=date(2026, 12, 1),
        end=date(2026, 12, 10),
        limit=10,
    )

    result = service.get_history(query)

    assert result.error is None
    assert "data_truncated" in result.warnings


def test_history_runs_retention_cleanup_once_per_day(store, monkeypatch):
    now = datetime(2026, 12, 10, 16, 0, tzinfo=SHANGHAI)
    calls = {"count": 0}

    def fake_cleanup(*args, **kwargs):
        calls["count"] += 1
        return {}

    monkeypatch.setattr(store, "cleanup", fake_cleanup)
    service = _service(store, Clock(now))
    query = HistoryQuery(symbol="600519", interval="1d", limit=10)

    service.get_history(query)
    service.get_history(query)

    assert calls["count"] == 1


# -- news ------------------------------------------------------------------


def test_news_fetches_then_serves_from_cache(store):
    now = datetime(2026, 12, 10, 10, 0, tzinfo=SHANGHAI)
    provider = FakeNewsProvider(
        "eastmoney",
        90,
        items=[
            _news_snapshot("n1", "茅台获增持", now - timedelta(minutes=10)),
            _news_snapshot("n2", "白酒板块走强", now - timedelta(minutes=5)),
        ],
    )
    service = _service(store, Clock(now), news_providers=[provider])
    query = NewsQuery(symbol="600519", limit=5)

    first = service.get_news(query)

    assert first.error is None
    assert [item.id for item in first.items] == ["n2", "n1"]
    assert first.source == "eastmoney"
    assert first.cache_hit is False

    second = service.get_news(query)

    assert provider.calls == 1
    assert second.cache_hit is True
    assert second.source == "cache"
    assert [item.id for item in second.items] == ["n2", "n1"]


def test_news_deduplicates_by_id(store):
    now = datetime(2026, 12, 10, 10, 0, tzinfo=SHANGHAI)
    duplicate = _news_snapshot("n1", "同一标题", now)
    provider = FakeNewsProvider(
        "eastmoney", 90, items=[duplicate, duplicate, _news_snapshot("n2", "另一条", now)]
    )
    service = _service(store, Clock(now), news_providers=[provider])

    result = service.get_news(NewsQuery(symbol="600519", limit=10))

    assert sorted(item.id for item in result.items) == ["n1", "n2"]


def test_news_falls_back_to_local_when_providers_fail(store):
    now = datetime(2026, 12, 10, 10, 0, tzinfo=SHANGHAI)
    store.upsert_news(
        [
            NewsRow(
                "cached",
                "600519.SH",
                "缓存新闻",
                None,
                None,
                "eastmoney",
                now - timedelta(hours=1),
                now - timedelta(hours=1),
            )
        ]
    )
    provider = FakeNewsProvider(
        "eastmoney",
        90,
        error=ProviderError("network_error", "down", provider="eastmoney"),
    )
    service = _service(store, Clock(now), news_providers=[provider])

    result = service.get_news(NewsQuery(symbol="600519", limit=5))

    assert result.error is None
    assert result.cache_hit is True
    assert result.source == "cache"
    assert [item.id for item in result.items] == ["cached"]


def test_news_no_data_and_no_cache_returns_error(store):
    now = datetime(2026, 12, 10, 10, 0, tzinfo=SHANGHAI)
    provider = FakeNewsProvider(
        "eastmoney",
        90,
        error=ProviderError("rate_limited", "limited", provider="eastmoney"),
    )
    service = _service(store, Clock(now), news_providers=[provider])

    result = service.get_news(NewsQuery(query="茅台", limit=5))

    assert result.error is not None
    assert result.error.code == "rate_limited"
    assert result.items == []


# -- reports ---------------------------------------------------------------


def test_reports_fetch_and_cache(store):
    now = datetime(2026, 12, 10, 10, 0, tzinfo=SHANGHAI)
    provider = FakeReportProvider(
        "eastmoney",
        90,
        items=[
            _report_snapshot("r1", "维持增持", date(2026, 12, 1)),
            _report_snapshot("r2", "目标价上调", date(2026, 12, 5)),
        ],
    )
    service = _service(store, Clock(now), report_providers=[provider])
    query = ReportQuery(symbol="600519", limit=5)

    first = service.search_reports(query)

    assert first.error is None
    assert [item.id for item in first.items] == ["r2", "r1"]
    assert first.source == "eastmoney"

    second = service.search_reports(query)

    assert provider.calls == 1
    assert second.cache_hit is True
    assert [item.id for item in second.items] == ["r2", "r1"]


def test_reports_deduplicate_by_id(store):
    now = datetime(2026, 12, 10, 10, 0, tzinfo=SHANGHAI)
    duplicate = _report_snapshot("r1", "同一份研报", date(2026, 12, 1))
    provider = FakeReportProvider(
        "eastmoney",
        90,
        items=[duplicate, duplicate, _report_snapshot("r2", "另一份研报", date(2026, 12, 2))],
    )
    service = _service(store, Clock(now), report_providers=[provider])

    result = service.search_reports(ReportQuery(symbol="600519", limit=10))

    assert sorted(item.id for item in result.items) == ["r1", "r2"]


def test_reports_fall_back_to_local_when_providers_fail(store):
    now = datetime(2026, 12, 10, 10, 0, tzinfo=SHANGHAI)
    store.upsert_reports(
        [
            ReportRow(
                "cached",
                "600519.SH",
                "缓存研报",
                None,
                None,
                date(2026, 12, 1),
                None,
                None,
                None,
                "eastmoney",
                now - timedelta(hours=2),
            )
        ]
    )
    provider = FakeReportProvider(
        "eastmoney",
        90,
        error=ProviderError("timeout", "slow", provider="eastmoney"),
    )
    service = _service(store, Clock(now), report_providers=[provider])

    result = service.search_reports(ReportQuery(symbol="600519", limit=5))

    assert result.error is None
    assert result.cache_hit is True
    assert result.source == "cache"
    assert [item.id for item in result.items] == ["cached"]


def test_reports_no_data_and_no_cache_returns_error(store):
    now = datetime(2026, 12, 10, 10, 0, tzinfo=SHANGHAI)
    provider = FakeReportProvider(
        "eastmoney",
        90,
        error=ProviderError("timeout", "slow", provider="eastmoney"),
    )
    service = _service(store, Clock(now), report_providers=[provider])

    result = service.search_reports(ReportQuery(symbol="600519", limit=5))

    assert result.error is not None
    assert result.error.code == "timeout"
    assert result.items == []


# -- instruments -----------------------------------------------------------


def test_instruments_prefers_local_cache(store):
    now = datetime(2026, 12, 10, 10, 0, tzinfo=SHANGHAI)
    store.upsert_instruments(
        [
            InstrumentRow(
                "600519.SH", "600519", "SH", "贵州茅台", "主板", "normal", now
            )
        ]
    )
    provider = FakeInstrumentProvider("akshare", 60, items=[])
    service = _service(store, Clock(now), instrument_providers=[provider])

    result = service.search_instruments(InstrumentQuery(query="600519", limit=10))

    assert result.error is None
    assert result.cache_hit is True
    assert result.source == "cache"
    assert [item.symbol for item in result.items] == ["600519.SH"]
    assert provider.calls == 0


def test_instruments_fetches_and_persists_when_missing(store):
    now = datetime(2026, 12, 10, 10, 0, tzinfo=SHANGHAI)
    provider = FakeInstrumentProvider(
        "akshare",
        60,
        items=[_instrument_snapshot("600519.SH", "600519", "SH", "贵州茅台")],
    )
    service = _service(store, Clock(now), instrument_providers=[provider])

    result = service.search_instruments(InstrumentQuery(query="茅台", limit=10))

    assert result.error is None
    assert result.source == "akshare"
    assert [item.name for item in result.items] == ["贵州茅台"]
    assert store.search_instruments("茅台")


def test_instruments_failure_without_local_returns_error(store):
    now = datetime(2026, 12, 10, 10, 0, tzinfo=SHANGHAI)
    provider = FakeInstrumentProvider(
        "akshare",
        60,
        error=ProviderError("network_error", "down", provider="akshare"),
    )
    service = _service(store, Clock(now), instrument_providers=[provider])

    result = service.search_instruments(InstrumentQuery(query="茅台", limit=10))

    assert result.error is not None
    assert result.error.code == "network_error"
    assert result.items == []


def test_instruments_failure_with_partial_local_returns_local(store):
    now = datetime(2026, 12, 10, 10, 0, tzinfo=SHANGHAI)
    store.upsert_instruments(
        [
            InstrumentRow(
                "000001.SZ", "000001", "SZ", "平安银行", "主板", "normal", now
            )
        ]
    )
    provider = FakeInstrumentProvider(
        "akshare",
        60,
        error=ProviderError("timeout", "slow", provider="akshare"),
    )
    service = _service(store, Clock(now), instrument_providers=[provider])

    result = service.search_instruments(InstrumentQuery(query="银行", limit=5))

    assert result.error is None
    assert result.cache_hit is True
    assert [item.symbol for item in result.items] == ["000001.SZ"]


# -- trading calendar ------------------------------------------------------


def test_calendar_fills_missing_days_and_caches(store):
    now = datetime(2026, 12, 10, 10, 0, tzinfo=SHANGHAI)
    open_days = [date(2026, 12, 7) + timedelta(days=offset) for offset in range(5)]
    provider = FakeCalendarProvider("akshare", 60, open_days=open_days)
    service = _service(store, Clock(now), calendar_providers=[provider])
    query = CalendarQuery(start=date(2026, 12, 7), end=date(2026, 12, 13))

    first = service.get_trading_calendar(query)

    assert first.error is None
    assert first.source == "akshare"
    assert len(first.days) == 7
    assert [day.is_open for day in first.days] == [
        True,
        True,
        True,
        True,
        True,
        False,
        False,
    ]

    second = service.get_trading_calendar(query)

    assert provider.calls == 1
    assert second.cache_hit is True
    assert len(second.days) == 7


def test_calendar_falls_back_to_local_when_providers_fail(store):
    now = datetime(2026, 12, 10, 10, 0, tzinfo=SHANGHAI)
    start, end = date(2026, 12, 7), date(2026, 12, 13)
    rows = []
    cursor = start
    while cursor <= end:
        rows.append(TradeDayRow(cursor, cursor.weekday() < 5))
        cursor += timedelta(days=1)
    store.upsert_trade_days(rows)
    provider = FakeCalendarProvider(
        "akshare", 60, error=ProviderError("timeout", "slow", provider="akshare")
    )
    service = _service(store, Clock(now), calendar_providers=[provider])

    result = service.get_trading_calendar(CalendarQuery(start=start, end=end))

    assert result.error is None
    assert result.cache_hit is True
    assert result.source == "cache"
    assert len(result.days) == 7


def test_calendar_failure_without_local_returns_error(store):
    now = datetime(2026, 12, 10, 10, 0, tzinfo=SHANGHAI)
    provider = FakeCalendarProvider(
        "akshare", 60, error=ProviderError("network_error", "down", provider="akshare")
    )
    service = _service(store, Clock(now), calendar_providers=[provider])

    result = service.get_trading_calendar(
        CalendarQuery(start=date(2026, 12, 7), end=date(2026, 12, 13))
    )

    assert result.error is not None
    assert result.error.code == "network_error"
    assert result.days == []


# -- automatic RAG ingestion -----------------------------------------------


def test_news_and_reports_call_document_ingestor_once_per_fetch(store):
    now = datetime(2026, 12, 10, 10, 0, tzinfo=SHANGHAI)
    calls: list[tuple[str, list]] = []

    def ingestor(kind: str, rows: list) -> int:
        calls.append((kind, list(rows)))
        return len(rows)

    news_provider = FakeNewsProvider(
        items=[_news_snapshot("n1", "茅台获增持", now - timedelta(minutes=5))]
    )
    report_provider = FakeReportProvider(
        items=[_report_snapshot("r1", "维持增持", date(2026, 12, 1))]
    )
    service = _service(
        store,
        Clock(now),
        news_providers=[news_provider],
        report_providers=[report_provider],
        document_ingestor=ingestor,
    )

    service.get_news(NewsQuery(symbol="600519", limit=5))
    service.get_news(NewsQuery(symbol="600519", limit=5))  # 命中缓存，不重复入库
    service.search_reports(ReportQuery(symbol="600519", limit=5))

    assert [kind for kind, _ in calls] == ["news", "reports"]
    assert calls[0][1][0].id == "n1"
    assert calls[1][1][0].id == "r1"


def test_ingestor_failure_does_not_break_news_result(store):
    now = datetime(2026, 12, 10, 10, 0, tzinfo=SHANGHAI)

    def ingestor(kind: str, rows: list) -> int:
        raise RuntimeError("chroma down")

    provider = FakeNewsProvider(items=[_news_snapshot("n1", "茅台获增持", now)])
    service = _service(
        store, Clock(now), news_providers=[provider], document_ingestor=ingestor
    )

    result = service.get_news(NewsQuery(symbol="600519", limit=5))

    assert result.error is None
    assert [item.id for item in result.items] == ["n1"]
