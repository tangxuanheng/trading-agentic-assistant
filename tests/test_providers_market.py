"""Offline tests for market data providers (no network access)."""

import builtins
import json
import sys
import time
import types
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pandas as pd
import pytest

from src.app.data.providers import (
    AkShareProvider,
    BaostockProvider,
    CircuitBreaker,
    EastmoneyProvider,
    ProviderError,
    SinaProvider,
    TencentProvider,
    TokenBucket,
    day_bar_ts,
    parse_timestamp,
)
from src.app.data.symbols import parse_symbol

SHANGHAI = ZoneInfo("Asia/Shanghai")

TENCENT_QUOTE_FIELDS = [
    "1",
    "贵州茅台",
    "600519",
    "1525.52",
    "1523.00",
    "1520.00",
    "28976",
    "14133",
    "14843",
    "1525.52",
    "1525.60",
    "1525.52",
    "1525.60",
    "14133",
    "14843",
    "0",
    "0",
    "0",
    "0",
    "0",
    "0",
    "0",
    "0",
    "0",
    "0",
    "0",
    "0",
    "0",
    "0",
    "0",
    "20261210161211",
    "2.52",
    "0.17",
    "1533.00",
    "1510.80",
    "1525.52/28976/4424914467",
    "28976",
    "442491",
    "0.23",
    "23.21",
    "1921.00",
    "1907.00",
    "0.00",
    "0.00",
    "0",
    "19070.24",
    "19070.24",
    "7.03",
    "1675.30",
]

TENCENT_DAILY_PAYLOAD = {
    "code": 0,
    "data": {
        "sh600519": {
            "qfqday": [
                ["2026-11-26", "1470.000", "1469.000", "1473.000", "1456.000", "32408.000"]
            ]
        }
    },
}

TENCENT_MINUTE_PAYLOAD = {
    "code": 0,
    "data": {
        "sh600519": {
            "m5": [
                [
                    "202612101455",
                    "1525.82",
                    "1525.99",
                    "1527.00",
                    "1525.48",
                    "571.00",
                    {},
                    "0.46",
                ]
            ]
        }
    },
}

SINA_QUOTE_FIELDS = [
    "贵州茅台",
    "1520.000",
    "1523.000",
    "1525.520",
    "1533.000",
    "1510.800",
    "1525.520",
    "1525.600",
    "2897585",
    "4424914467.000",
    *(["0"] * 20),
    "2026-12-10",
    "15:34:58",
    "00",
]

SINA_MINUTE_PAYLOAD = [
    {
        "day": "2026-12-10 14:55:00",
        "open": "1525.980",
        "high": "1527.000",
        "low": "1525.970",
        "close": "1526.630",
        "volume": "13200",
        "amount": "20148066.0000",
    }
]

EASTMONEY_MINUTE_PAYLOAD = {
    "data": {"klines": ["2026-12-10 14:55,1525.98,1526.63,1527.00,1525.97,132,20148066"]}
}


def _mock_client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def _ok_client() -> httpx.Client:
    return _mock_client(lambda request: httpx.Response(200))


class StubTencent(TencentProvider):
    def __init__(self, text: str = "", payload=None) -> None:
        super().__init__(client=_ok_client())
        self.text = text
        self.payload = payload
        self.last_url = None
        self.last_params = None
        self.last_headers = None

    def _get_text(self, url, params=None, headers=None, encoding=None):
        self.last_url, self.last_params, self.last_headers = url, params, headers
        return self.text

    def _get_json(self, url, params=None, headers=None, encoding=None):
        self.last_url, self.last_params, self.last_headers = url, params, headers
        return self.payload if self.payload is not None else json.loads(self.text)


class StubSina(SinaProvider):
    def __init__(self, text: str = "", payload=None) -> None:
        super().__init__(client=_ok_client())
        self.text = text
        self.payload = payload
        self.last_url = None
        self.last_params = None
        self.last_headers = None

    def _get_text(self, url, params=None, headers=None, encoding=None):
        self.last_url, self.last_params, self.last_headers = url, params, headers
        return self.text

    def _get_json(self, url, params=None, headers=None, encoding=None):
        self.last_url, self.last_params, self.last_headers = url, params, headers
        return self.payload if self.payload is not None else json.loads(self.text)


class StubEastmoney(EastmoneyProvider):
    def __init__(self, payload=None) -> None:
        super().__init__(client=_ok_client())
        self.payload = payload
        self.last_params = None

    def _get_json(self, url, params=None, headers=None, encoding=None):
        self.last_params = params
        return self.payload


def test_provider_error_fields_and_str() -> None:
    error = ProviderError("timeout", "request timed out", provider="tencent")
    assert error.code == "timeout"
    assert error.retryable is True
    assert error.provider == "tencent"
    assert "tencent" in str(error)
    assert "timeout" in str(error)

    fatal = ProviderError("data_error", "bad payload")
    assert fatal.retryable is False


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("20261210161211", datetime(2026, 12, 10, 16, 12, 11)),
        ("202612101612", datetime(2026, 12, 10, 16, 12)),
        ("2026-12-10 15:34:58", datetime(2026, 12, 10, 15, 34, 58)),
        ("2026-12-10 15:34", datetime(2026, 12, 10, 15, 34)),
        ("2026-12-10", datetime(2026, 12, 10)),
        ("2026-12-10T15:34:58", datetime(2026, 12, 10, 15, 34, 58)),
    ],
)
def test_parse_timestamp(raw: str, expected: datetime) -> None:
    parsed = parse_timestamp(raw)
    assert parsed == expected.replace(tzinfo=SHANGHAI)
    assert parsed.utcoffset() == timedelta(hours=8)


def test_token_bucket() -> None:
    bucket = TokenBucket(rate_per_second=1, capacity=1)
    assert bucket.try_acquire() is True
    assert bucket.try_acquire() is False


def test_circuit_breaker() -> None:
    breaker = CircuitBreaker(failure_threshold=2, cooldown_seconds=0.01)
    assert breaker.allow() is True
    breaker.record_failure()
    assert breaker.allow() is True
    breaker.record_failure()
    assert breaker.allow() is False
    time.sleep(0.02)
    assert breaker.allow() is True


def test_tencent_quotes_parse_units_and_time() -> None:
    text = 'v_sh600519="' + "~".join(TENCENT_QUOTE_FIELDS) + '";'
    provider = StubTencent(text=text)

    quotes = provider.get_quotes([parse_symbol("600519")])

    assert len(quotes) == 1
    quote = quotes[0]
    assert quote.symbol == "600519.SH"
    assert quote.price == pytest.approx(1525.52)
    assert quote.prev_close == pytest.approx(1523.0)
    assert quote.open == pytest.approx(1520.0)
    assert quote.high == pytest.approx(1533.0)
    assert quote.low == pytest.approx(1510.8)
    assert quote.volume == 2_897_600
    assert quote.amount == pytest.approx(4_424_910_000)
    assert quote.pct_chg == pytest.approx(0.17)
    assert quote.ts == datetime(2026, 12, 10, 16, 12, 11, tzinfo=SHANGHAI)
    assert quote.source == "tencent"
    assert quote.source_priority == 80
    assert "sh600519" in provider.last_url


def test_tencent_quotes_empty_raises_no_data() -> None:
    provider = StubTencent(text='v_sh600519="";')
    with pytest.raises(ProviderError) as excinfo:
        provider.get_quotes([parse_symbol("600519")])
    assert excinfo.value.code == "no_data"


def test_tencent_daily_bars_ohlc_order() -> None:
    provider = StubTencent(payload=TENCENT_DAILY_PAYLOAD)

    bars = provider.get_bars(parse_symbol("600519"), "1d", adjust="qfq")

    assert len(bars) == 1
    bar = bars[0]
    assert bar.open == pytest.approx(1470.0)
    assert bar.close == pytest.approx(1469.0)
    assert bar.high == pytest.approx(1473.0)
    assert bar.low == pytest.approx(1456.0)
    assert bar.volume == 3_240_800
    assert bar.amount is None
    assert bar.ts == day_bar_ts(date(2026, 11, 26))
    assert bar.trade_date == date(2026, 11, 26)
    assert provider.last_params["param"] == "sh600519,day,,,800,qfq"


def test_tencent_minute_bars() -> None:
    provider = StubTencent(payload=TENCENT_MINUTE_PAYLOAD)

    bars = provider.get_bars(parse_symbol("600519"), "5m")

    assert len(bars) == 1
    bar = bars[0]
    assert bar.open == pytest.approx(1525.82)
    assert bar.close == pytest.approx(1525.99)
    assert bar.high == pytest.approx(1527.0)
    assert bar.low == pytest.approx(1525.48)
    assert bar.volume == 57_100
    assert bar.ts == datetime(2026, 12, 10, 14, 55, tzinfo=SHANGHAI)
    assert provider.last_params["param"] == "sh600519,m5,,800"


def test_tencent_bars_filter_and_limit() -> None:
    payload = {
        "data": {
            "sh600519": {
                "day": [
                    ["2026-11-25", "1", "2", "3", "0.5", "10"],
                    ["2026-11-26", "2", "3", "4", "1.5", "20"],
                    ["2026-11-27", "3", "4", "5", "2.5", "30"],
                ]
            }
        }
    }
    provider = StubTencent(payload=payload)

    bars = provider.get_bars(
        parse_symbol("600519"), "1d", start=date(2026, 11, 26), limit=1
    )

    assert [bar.trade_date for bar in bars] == [date(2026, 11, 27)]


def test_tencent_unsupported_requests() -> None:
    provider = StubTencent(payload={})
    with pytest.raises(ProviderError) as excinfo:
        provider.get_bars(parse_symbol("600519"), "15m")
    assert excinfo.value.code == "unsupported_interval"

    with pytest.raises(ProviderError) as excinfo:
        provider.get_bars(parse_symbol("600519"), "1m", adjust="qfq")
    assert excinfo.value.code == "unsupported_adjust"

    with pytest.raises(ProviderError) as excinfo:
        provider.get_bars(parse_symbol("600519"), "1d", adjust="invalid")
    assert excinfo.value.code == "unsupported_adjust"


def test_tencent_bars_no_data() -> None:
    provider = StubTencent(payload={"data": {}})
    with pytest.raises(ProviderError) as excinfo:
        provider.get_bars(parse_symbol("600519"), "1d")
    assert excinfo.value.code == "no_data"


def test_sina_quotes_parse_units_and_time() -> None:
    text = 'var hq_str_sh600519="' + ",".join(SINA_QUOTE_FIELDS) + '";'
    provider = StubSina(text=text)

    quotes = provider.get_quotes([parse_symbol("600519")])

    assert len(quotes) == 1
    quote = quotes[0]
    assert quote.symbol == "600519.SH"
    assert quote.price == pytest.approx(1525.52)
    assert quote.prev_close == pytest.approx(1523.0)
    assert quote.open == pytest.approx(1520.0)
    assert quote.high == pytest.approx(1533.0)
    assert quote.low == pytest.approx(1510.8)
    assert quote.volume == 2_897_585
    assert quote.amount == pytest.approx(4_424_914_467)
    assert quote.pct_chg == pytest.approx((1525.52 - 1523.0) / 1523.0 * 100)
    assert quote.ts == datetime(2026, 12, 10, 15, 34, 58, tzinfo=SHANGHAI)
    assert quote.source == "sina"
    assert provider.last_headers["Referer"] == "https://finance.sina.com.cn"


def test_sina_quotes_empty_raises_no_data() -> None:
    provider = StubSina(text='var hq_str_sh600519="";')
    with pytest.raises(ProviderError) as excinfo:
        provider.get_quotes([parse_symbol("600519")])
    assert excinfo.value.code == "no_data"


def test_sina_minute_bars_do_not_scale_volume() -> None:
    provider = StubSina(payload=SINA_MINUTE_PAYLOAD)

    bars = provider.get_bars(parse_symbol("600519"), "5m")

    assert len(bars) == 1
    bar = bars[0]
    assert bar.open == pytest.approx(1525.98)
    assert bar.close == pytest.approx(1526.63)
    assert bar.high == pytest.approx(1527.0)
    assert bar.low == pytest.approx(1525.97)
    assert bar.volume == 13_200
    assert bar.amount == pytest.approx(20_148_066)
    assert bar.ts == datetime(2026, 12, 10, 14, 55, tzinfo=SHANGHAI)
    assert provider.last_params["scale"] == "5"
    assert provider.last_params["symbol"] == "sh600519"
    assert provider.last_params["datalen"] == 1023


def test_sina_unsupported_requests() -> None:
    provider = StubSina(payload=[])
    with pytest.raises(ProviderError) as excinfo:
        provider.get_bars(parse_symbol("600519"), "5m", adjust="qfq")
    assert excinfo.value.code == "unsupported_adjust"

    with pytest.raises(ProviderError) as excinfo:
        provider.get_bars(parse_symbol("600519"), "1w")
    assert excinfo.value.code == "unsupported_interval"

    with pytest.raises(ProviderError) as excinfo:
        provider.get_bars(parse_symbol("600519"), "1d", adjust="hfq")
    assert excinfo.value.code == "unsupported_adjust"


def test_sina_bars_no_data() -> None:
    provider = StubSina(payload=[])
    with pytest.raises(ProviderError) as excinfo:
        provider.get_bars(parse_symbol("600519"), "1d")
    assert excinfo.value.code == "no_data"


def test_eastmoney_minute_bars_parse() -> None:
    provider = StubEastmoney(payload=EASTMONEY_MINUTE_PAYLOAD)

    bars = provider.get_bars(parse_symbol("600519"), "1m")

    assert len(bars) == 1
    bar = bars[0]
    assert bar.open == pytest.approx(1525.98)
    assert bar.close == pytest.approx(1526.63)
    assert bar.high == pytest.approx(1527.0)
    assert bar.low == pytest.approx(1525.97)
    assert bar.volume == 13_200
    assert bar.amount == pytest.approx(20_148_066)
    assert bar.ts == datetime(2026, 12, 10, 14, 55, tzinfo=SHANGHAI)
    assert provider.last_params["secid"] == "1.600519"
    assert provider.last_params["klt"] == "1"
    assert provider.last_params["fqt"] == "0"


def test_eastmoney_daily_mapping_and_no_data() -> None:
    payload = {
        "data": {
            "klines": [
                "2026-12-10,1520.00,1525.52,1533.00,1510.80,28976,4424914467"
            ]
        }
    }
    provider = StubEastmoney(payload=payload)

    bars = provider.get_bars(parse_symbol("600519"), "1d", adjust="hfq")

    assert bars[0].volume == 2_897_600
    assert bars[0].amount == pytest.approx(4_424_914_467)
    assert bars[0].ts == day_bar_ts(date(2026, 12, 10))
    assert provider.last_params["klt"] == "101"
    assert provider.last_params["fqt"] == "2"
    assert provider.last_params["beg"] == "0"
    assert provider.last_params["end"] == "20500101"

    empty = StubEastmoney(payload={"data": None})
    with pytest.raises(ProviderError) as excinfo:
        empty.get_bars(parse_symbol("600519"), "1d")
    assert excinfo.value.code == "no_data"


def test_eastmoney_network_error_becomes_rate_limited() -> None:
    class FailingEastmoney(EastmoneyProvider):
        def __init__(self) -> None:
            super().__init__(client=_ok_client())

        def _get_json(self, url, params=None, headers=None, encoding=None):
            raise ProviderError("network_error", "boom", provider="eastmoney")

    with pytest.raises(ProviderError) as excinfo:
        FailingEastmoney().get_bars(parse_symbol("600519"), "1d")
    assert excinfo.value.code == "rate_limited"


def test_eastmoney_unsupported_requests() -> None:
    provider = StubEastmoney(payload={})
    with pytest.raises(ProviderError) as excinfo:
        provider.get_bars(parse_symbol("600519"), "15m")
    assert excinfo.value.code == "unsupported_interval"

    with pytest.raises(ProviderError) as excinfo:
        provider.get_bars(parse_symbol("600519"), "1d", adjust="bad")
    assert excinfo.value.code == "unsupported_adjust"


def test_http_timeout_mapping() -> None:
    def handler(request):
        raise httpx.ReadTimeout("slow", request=request)

    provider = TencentProvider(client=_mock_client(handler))
    with pytest.raises(ProviderError) as excinfo:
        provider._get_text("https://example.test")
    assert excinfo.value.code == "timeout"
    assert excinfo.value.retryable is True


def test_http_network_error_mapping() -> None:
    def handler(request):
        raise httpx.ConnectError("boom", request=request)

    provider = TencentProvider(client=_mock_client(handler))
    with pytest.raises(ProviderError) as excinfo:
        provider._get_text("https://example.test")
    assert excinfo.value.code == "network_error"


@pytest.mark.parametrize("status", [403, 429])
def test_http_rate_limited_mapping(status: int) -> None:
    provider = TencentProvider(
        client=_mock_client(lambda request: httpx.Response(status))
    )
    with pytest.raises(ProviderError) as excinfo:
        provider._get_text("https://example.test")
    assert excinfo.value.code == "rate_limited"


def test_http_server_error_mapping() -> None:
    provider = TencentProvider(
        client=_mock_client(lambda request: httpx.Response(500))
    )
    with pytest.raises(ProviderError) as excinfo:
        provider._get_text("https://example.test")
    assert excinfo.value.code == "network_error"


def test_http_token_bucket_limits_calls() -> None:
    bucket = TokenBucket(rate_per_second=0.001, capacity=1)
    provider = TencentProvider(
        client=_mock_client(lambda request: httpx.Response(200, text="ok")),
        token_bucket=bucket,
    )

    assert provider._get_text("https://example.test") == "ok"
    with pytest.raises(ProviderError) as excinfo:
        provider._get_text("https://example.test")
    assert excinfo.value.code == "rate_limited"


def test_http_circuit_breaker_skips_calls() -> None:
    calls = []

    def handler(request):
        calls.append(request.url)
        return httpx.Response(500)

    breaker = CircuitBreaker(failure_threshold=1, cooldown_seconds=60)
    provider = TencentProvider(
        client=_mock_client(handler), circuit_breaker=breaker
    )

    with pytest.raises(ProviderError) as excinfo:
        provider._get_text("https://example.test")
    assert excinfo.value.code == "network_error"

    with pytest.raises(ProviderError) as excinfo:
        provider._get_text("https://example.test")
    assert excinfo.value.code == "provider_unavailable"
    assert len(calls) == 1


def test_akshare_missing_api_is_provider_unavailable(monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, "akshare", types.SimpleNamespace())
    with pytest.raises(ProviderError) as excinfo:
        AkShareProvider().get_bars(parse_symbol("600519"), "1d")
    assert excinfo.value.code == "provider_unavailable"


def test_akshare_daily_bars_scale_volume(monkeypatch) -> None:
    frame = pd.DataFrame(
        [
            {
                "日期": "2026-12-10",
                "开盘": 1520.0,
                "收盘": 1525.52,
                "最高": 1533.0,
                "最低": 1510.8,
                "成交量": 28976,
                "成交额": 4424914467.0,
            }
        ]
    )
    fake = types.SimpleNamespace(stock_zh_a_hist_em=lambda **kwargs: frame)
    monkeypatch.setitem(sys.modules, "akshare", fake)

    bars = AkShareProvider().get_bars(parse_symbol("600519"), "1d")

    assert len(bars) == 1
    assert bars[0].volume == 2_897_600
    assert bars[0].amount == pytest.approx(4_424_914_467)
    assert bars[0].ts == day_bar_ts(date(2026, 12, 10))


def test_baostock_missing_is_provider_unavailable(monkeypatch) -> None:
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "baostock":
            raise ImportError("baostock is not installed")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    with pytest.raises(ProviderError) as excinfo:
        BaostockProvider().get_bars(parse_symbol("600519"), "1d")
    assert excinfo.value.code == "provider_unavailable"


def test_baostock_one_minute_unsupported() -> None:
    with pytest.raises(ProviderError) as excinfo:
        BaostockProvider().get_bars(parse_symbol("600519"), "1m")
    assert excinfo.value.code == "unsupported_interval"
