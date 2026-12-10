import sqlite3
from datetime import date, datetime, time, timedelta

import pytest

from src.app.data.store import (
    BarRow,
    InstrumentRow,
    MarketStore,
    NewsRow,
    QuoteRow,
    ReportRow,
    SyncStateRow,
    TradeDayRow,
)


@pytest.fixture()
def store(tmp_path):
    market = MarketStore(tmp_path / "market.sqlite3")
    market.init_schema()
    try:
        yield market
    finally:
        market.close()


def _bar(
    ts: datetime,
    *,
    interval: str = "1d",
    adjust: str = "none",
    close: float = 10.0,
    source: str = "tencent",
    source_priority: int = 0,
    fetched_at: datetime | None = None,
    trade_date: date | None = None,
) -> BarRow:
    return BarRow(
        symbol="600519.SH",
        interval=interval,
        adjust=adjust,
        ts=ts,
        trade_date=trade_date or ts.date(),
        open=9.0,
        high=11.0,
        low=8.0,
        close=close,
        volume=100,
        amount=1000.0,
        source=source,
        source_priority=source_priority,
        fetched_at=fetched_at or ts,
    )


def _quote(price: float, fetched_at: datetime, source: str = "tencent") -> QuoteRow:
    return QuoteRow(
        symbol="600519.SH",
        price=price,
        prev_close=9.5,
        open=10.0,
        high=10.5,
        low=9.8,
        volume=1000,
        amount=10_000.0,
        pct_chg=5.0,
        ts=fetched_at,
        source=source,
        source_priority=0,
        fetched_at=fetched_at,
    )


def test_init_schema_creates_tables_and_enables_wal(tmp_path) -> None:
    db_path = tmp_path / "nested" / "market.sqlite3"
    with MarketStore(db_path) as market:
        market.init_schema()

    connection = sqlite3.connect(db_path)
    try:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    finally:
        connection.close()

    assert {
        "instruments",
        "trade_calendar",
        "bars",
        "latest_quotes",
        "news",
        "reports",
        "sync_state",
    } <= tables


def test_upsert_bars_is_idempotent_and_priority_aware(store) -> None:
    ts = datetime(2026, 12, 9, 15, 0)
    first = _bar(
        ts, close=11.0, source="eastmoney", source_priority=10,
        fetched_at=datetime(2026, 12, 9, 16, 0),
    )
    assert store.upsert_bars([first]) == 1
    assert store.upsert_bars([first]) == 1

    # Newer fetch from a lower-priority source must not overwrite.
    low = _bar(
        ts, close=12.0, source="tencent", source_priority=0,
        fetched_at=datetime(2026, 12, 9, 17, 0),
    )
    store.upsert_bars([low])

    bars = store.get_bars("600519.SH", "1d", "none")
    assert len(bars) == 1
    assert bars[0].close == 11.0
    assert bars[0].source == "eastmoney"

    # Same priority with a newer fetch may overwrite.
    newer = _bar(
        ts, close=13.0, source="eastmoney", source_priority=10,
        fetched_at=datetime(2026, 12, 9, 18, 0),
    )
    store.upsert_bars([newer])
    bars = store.get_bars("600519.SH", "1d", "none")
    assert len(bars) == 1
    assert bars[0].close == 13.0
    assert bars[0].fetched_at == datetime(2026, 12, 9, 18, 0)

    # A higher-priority source can replace an existing lower-priority row.
    high = _bar(
        ts, close=14.0, source="akshare", source_priority=20,
        fetched_at=datetime(2026, 12, 9, 19, 0),
    )
    store.upsert_bars([high])
    assert store.get_bars("600519.SH", "1d", "none")[0].close == 14.0


def test_get_bars_range_latest_limit_and_trade_date(store) -> None:
    days = [date(2026, 12, 1) + timedelta(days=offset) for offset in range(6)]
    rows = [
        _bar(datetime.combine(day, time(15, 0)), close=10.0 + index)
        for index, day in enumerate(days)
    ]
    store.upsert_bars(rows)

    ranged = store.get_bars(
        "600519.SH", "1d", "none", start=days[1], end=days[3]
    )
    assert [bar.trade_date for bar in ranged] == days[1:4]
    assert [bar.close for bar in ranged] == [11.0, 12.0, 13.0]

    latest = store.get_bars("600519.SH", "1d", "none", limit=2)
    assert [bar.trade_date for bar in latest] == days[-2:]
    assert latest[0].ts < latest[1].ts

    combined = store.get_bars(
        "600519.SH", "1d", "none", start=days[2], end=days[4], limit=2
    )
    assert [bar.trade_date for bar in combined] == days[3:5]

    assert store.get_latest_bar("600519.SH", "1d", "none") == rows[-1]
    assert store.get_latest_bar("600519.SH", "1m", "none") is None


def test_quote_upsert_keeps_the_newest_fetch(store) -> None:
    store.upsert_quotes([_quote(10.0, datetime(2026, 12, 10, 9, 30))])
    store.upsert_quotes([_quote(11.0, datetime(2026, 12, 10, 9, 31))])
    store.upsert_quotes([_quote(9.0, datetime(2026, 12, 10, 9, 29))])

    quote = store.get_quote("600519.SH")
    assert quote is not None
    assert quote.price == 11.0
    assert quote.fetched_at == datetime(2026, 12, 10, 9, 31)
    assert store.get_quote("000001.SZ") is None


def test_instrument_search_prefers_code_then_name_then_code_substring(store) -> None:
    updated_at = datetime(2026, 12, 10, 8, 0)
    store.upsert_instruments(
        [
            InstrumentRow(
                "600519.SH", "600519", "SH", "贵州茅台", "主板", "normal", updated_at
            ),
            InstrumentRow(
                "000001.SZ", "000001", "SZ", "平安银行", "主板", "normal", updated_at
            ),
            InstrumentRow(
                "600000.SH", "600000", "SH", "浦发银行", "主板", "normal", updated_at
            ),
        ]
    )

    assert [item.symbol for item in store.search_instruments("600519")] == [
        "600519.SH"
    ]
    assert [item.name for item in store.search_instruments("茅台")] == ["贵州茅台"]

    banks = store.search_instruments("银行", limit=2)
    assert [item.name for item in banks] == ["平安银行", "浦发银行"]

    by_symbol = store.search_instruments("600519.sh")
    assert by_symbol[0].symbol == "600519.SH"

    assert store.search_instruments("  ") == []


def test_trade_calendar_upsert_and_range_query(store) -> None:
    store.upsert_trade_days(
        [
            TradeDayRow(date(2026, 12, 9), True),
            TradeDayRow(date(2026, 12, 10), True),
            TradeDayRow(date(2026, 12, 12), False),
        ]
    )
    store.upsert_trade_days([TradeDayRow(date(2026, 12, 12), True)])

    days = store.get_trade_days(date(2026, 12, 9), date(2026, 12, 12))
    assert [(day.trade_date, day.is_open) for day in days] == [
        (date(2026, 12, 9), True),
        (date(2026, 12, 10), True),
        (date(2026, 12, 12), True),
    ]
    assert len(store.get_trade_days()) == 3


def test_news_deduplicates_and_sorts_by_published_at(store) -> None:
    published = datetime(2026, 12, 9, 20, 0)
    fetched_at = datetime(2026, 12, 9, 21, 0)
    older = NewsRow(
        "news-1", "600519.SH", "茅台发布公告", "摘要", "https://a",
        "eastmoney", published, fetched_at,
    )
    newer = NewsRow(
        "news-2", "600519.SH", "白酒板块走强", None, None,
        "eastmoney", published + timedelta(hours=1), fetched_at,
    )
    store.upsert_news([older, newer])
    store.upsert_news([older])

    items = store.query_news(symbol="600519.SH")
    assert [item.id for item in items] == ["news-2", "news-1"]

    assert [item.id for item in store.query_news(keyword="公告")] == ["news-1"]
    assert len(store.query_news(since=date(2026, 12, 9))) == 2
    assert store.query_news(symbol="000001.SZ") == []
    assert len(store.query_news(limit=1)) == 1


def test_reports_deduplicate_and_sort_by_publish_date(store) -> None:
    fetched_at = datetime(2026, 12, 10, 8, 0)
    first = ReportRow(
        "report-1", "600519.SH", "维持增持评级", "中信证券", "增持",
        date(2026, 12, 1), "70.0", "30.0", "https://r1", "eastmoney", fetched_at,
    )
    second = ReportRow(
        "report-2", "600519.SH", "目标价上调", "华泰证券", "买入",
        date(2026, 12, 5), "72.0", "31.0", "https://r2", "eastmoney", fetched_at,
    )
    store.upsert_reports([first, second, first])

    items = store.query_reports("600519.SH")
    assert [item.id for item in items] == ["report-2", "report-1"]

    since = store.query_reports("600519.SH", since=date(2026, 12, 3))
    assert [item.id for item in since] == ["report-2"]
    assert store.query_reports("000001.SZ") == []


def test_sync_state_read_write_and_error_update(store) -> None:
    assert store.get_sync_state("600519.SH", "1d", "none") is None

    state = SyncStateRow(
        "600519.SH", "1d", "none",
        last_ts=datetime(2026, 12, 9, 15, 0),
        last_success_at=datetime(2026, 12, 9, 16, 0),
        last_error=None,
        provider="tencent",
    )
    store.set_sync_state(state)
    assert store.get_sync_state("600519.SH", "1d", "none") == state

    store.set_sync_error("600519.SH", "1d", "none", "timeout")
    failed = store.get_sync_state("600519.SH", "1d", "none")
    assert failed is not None
    assert failed.last_error == "timeout"
    assert failed.provider == "tencent"
    assert failed.last_success_at == datetime(2026, 12, 9, 16, 0)

    store.set_sync_error("600519.SH", "1d", "none", "rate_limited", provider="sina")
    assert store.get_sync_state("600519.SH", "1d", "none").provider == "sina"

    store.set_sync_error("000001.SZ", "5m", "qfq", "network_error")
    created = store.get_sync_state("000001.SZ", "5m", "qfq")
    assert created is not None
    assert created.last_error == "network_error"
    assert created.last_ts is None


def test_cleanup_expires_minute_news_and_reports_but_keeps_daily(store) -> None:
    now = datetime(2026, 12, 10, 12, 0)
    moment = lambda days_ago: now - timedelta(days=days_ago)  # noqa: E731

    old_1m = _bar(
        moment(70), interval="1m", trade_date=moment(70).date()
    )
    fresh_1m = _bar(
        moment(1), interval="1m", trade_date=moment(1).date()
    )
    fresh_5m = _bar(
        moment(70), interval="5m", trade_date=moment(70).date()
    )
    old_5m = _bar(
        moment(400), interval="5m", trade_date=moment(400).date()
    )
    old_30m = _bar(
        moment(800), interval="30m", trade_date=moment(800).date()
    )
    old_1d = _bar(
        moment(2000), interval="1d", trade_date=moment(2000).date()
    )
    store.upsert_bars([old_1m, fresh_1m, fresh_5m, old_5m, old_30m, old_1d])

    store.upsert_news(
        [
            NewsRow(
                "old-news", "600519.SH", "旧新闻", None, None, "eastmoney",
                moment(200), moment(200),
            ),
            NewsRow(
                "new-news", "600519.SH", "新新闻", None, None, "eastmoney",
                moment(10), moment(10),
            ),
        ]
    )
    store.upsert_reports(
        [
            ReportRow(
                "old-report", "600519.SH", "旧研报", None, None,
                moment(800).date(), None, None, None, "eastmoney", moment(1),
            ),
            ReportRow(
                "new-report", "600519.SH", "新研报", None, None,
                moment(100).date(), None, None, None, "eastmoney", moment(1),
            ),
        ]
    )

    removed = store.cleanup(now=now)

    assert removed == {
        "bars_1m": 1,
        "bars_5m": 1,
        "bars_30m": 1,
        "news": 1,
        "reports": 1,
    }
    assert [bar.interval for bar in store.get_bars("600519.SH", "1m", "none")] == [
        "1m"
    ]
    assert len(store.get_bars("600519.SH", "30m", "none")) == 0
    assert len(store.get_bars("600519.SH", "1d", "none")) == 1
    assert [item.id for item in store.query_news()] == ["new-news"]
    assert [item.id for item in store.query_reports("600519.SH")] == ["new-report"]
