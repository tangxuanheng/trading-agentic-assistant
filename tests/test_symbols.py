from datetime import date, datetime

import pytest
from pydantic import ValidationError

from src.app.data.symbols import (
    CanonicalSymbol,
    infer_exchange,
    normalize_symbol,
    parse_symbol,
    to_baostock,
    to_eastmoney_secid,
    to_sina,
    to_tencent,
)
from src.app.models.tool_schemas import Bar, HistoryQuery, NewsQuery, Quote


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("600519", "600519.SH"),
        ("sh600519", "600519.SH"),
        ("SH600519", "600519.SH"),
        ("600519.SH", "600519.SH"),
        ("SH.600519", "600519.SH"),
        ("600519.sh", "600519.SH"),
        ("  600519.SH  ", "600519.SH"),
        ("000001.SZ", "000001.SZ"),
        ("sz000001", "000001.SZ"),
        ("300750", "300750.SZ"),
        ("688981", "688981.SH"),
        ("430047", "430047.BJ"),
        ("bj430047", "430047.BJ"),
        ("830799.BJ", "830799.BJ"),
        ("920001", "920001.BJ"),
        ("200011", "200011.SZ"),
        ("900901", "900901.SH"),
    ],
)
def test_normalize_symbol(raw: str, expected: str) -> None:
    assert normalize_symbol(raw) == expected


@pytest.mark.parametrize(
    ("raw", "code", "exchange"),
    [
        ("600519", "600519", "SH"),
        ("000001", "000001", "SZ"),
        ("000001.SH", "000001", "SH"),
        ("SH.000001", "000001", "SH"),
        ("bj430047", "430047", "BJ"),
    ],
)
def test_parse_symbol_fields(raw: str, code: str, exchange: str) -> None:
    parsed = parse_symbol(raw)
    assert parsed == CanonicalSymbol(
        symbol=f"{code}.{exchange}", code=code, exchange=exchange
    )


@pytest.mark.parametrize(
    ("code", "exchange"),
    [
        ("600519", "SH"),
        ("601318", "SH"),
        ("000001", "SZ"),
        ("002594", "SZ"),
        ("300750", "SZ"),
        ("301236", "SZ"),
        ("430047", "BJ"),
        ("830799", "BJ"),
        ("920001", "BJ"),
        ("200011", "SZ"),
        ("900901", "SH"),
    ],
)
def test_infer_exchange(code: str, exchange: str) -> None:
    assert infer_exchange(code) == exchange


def test_unqualified_000001_is_ping_an_bank_but_explicit_suffix_is_an_index() -> None:
    stock = parse_symbol("000001")
    assert stock.symbol == "000001.SZ"
    assert stock.exchange == "SZ"
    assert to_eastmoney_secid(stock) == "0.000001"

    index = parse_symbol("000001.SH")
    assert index.symbol == "000001.SH"
    assert index.exchange == "SH"
    assert to_eastmoney_secid(index) == "1.000001"


@pytest.mark.parametrize(
    ("raw", "tencent", "sina", "secid", "baostock"),
    [
        ("600519", "sh600519", "sh600519", "1.600519", "sh.600519"),
        ("000001.SZ", "sz000001", "sz000001", "0.000001", "sz.000001"),
        ("000001.SH", "sh000001", "sh000001", "1.000001", "sh.000001"),
        ("430047", "bj430047", "bj430047", "0.430047", "bj.430047"),
    ],
)
def test_provider_formats(
    raw: str, tencent: str, sina: str, secid: str, baostock: str
) -> None:
    symbol = parse_symbol(raw)
    assert to_tencent(symbol) == tencent
    assert to_tencent(raw) == tencent
    assert to_sina(symbol) == sina
    assert to_eastmoney_secid(symbol) == secid
    assert to_baostock(symbol) == baostock


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "60051",
        "6005190",
        "abc123",
        "600519.XX",
        "600519.SH.SH",
        "sh6005190",
        "US.AAPL",
    ],
)
def test_invalid_symbols_raise_with_raw_value(raw: str) -> None:
    with pytest.raises(ValueError) as excinfo:
        parse_symbol(raw)
    assert repr(raw) in str(excinfo.value) or raw in str(excinfo.value)


def test_infer_exchange_rejects_bad_code() -> None:
    with pytest.raises(ValueError):
        infer_exchange("12345")


def test_history_query_defaults_and_validation() -> None:
    query = HistoryQuery(symbol="600519")
    assert query.interval == "1d"
    assert query.limit == 500
    assert query.adjust == "none"
    assert query.refresh is False
    assert query.start is None
    assert query.end is None
    assert "days" not in HistoryQuery.model_fields

    assert HistoryQuery(symbol="600519", limit=30).limit == 30

    with pytest.raises(ValidationError):
        HistoryQuery(symbol="600519", limit=0)
    with pytest.raises(ValidationError):
        HistoryQuery(symbol="600519", limit=5001)
    with pytest.raises(ValidationError):
        HistoryQuery(symbol="600519", interval="2h")
    with pytest.raises(ValidationError):
        HistoryQuery(symbol="600519", adjust="split")


def test_news_query_allows_empty_filters() -> None:
    query = NewsQuery()
    assert query.symbol is None
    assert query.query is None
    assert query.limit == 10
    assert query.since is None

    assert NewsQuery(symbol="600519").symbol == "600519"
    assert NewsQuery(query="茅台").query == "茅台"


def test_bar_and_quote_stay_backward_compatible() -> None:
    bar = Bar(
        date=date(2026, 12, 9),
        open=1.0,
        high=2.0,
        low=0.5,
        close=1.5,
        volume=100,
    )
    assert bar.ts is None
    assert bar.amount is None
    assert bar.model_dump()["date"] == date(2026, 12, 9)

    quote = Quote(symbol="600519", price=1688.0, currency="CNY", as_of=date(2026, 12, 9))
    assert quote.as_of == date(2026, 12, 9)
    assert quote.is_stale is False
    assert quote.source is None

    intraday = Quote(
        symbol="600519",
        price=1688.0,
        as_of=datetime(2026, 12, 9, 10, 30),
        source="tencent",
    )
    assert intraday.as_of == datetime(2026, 12, 9, 10, 30)
