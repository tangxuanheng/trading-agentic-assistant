"""Market data providers for quotes and OHLCV bars.

Every provider normalises prices to CNY, volume to shares, amount to CNY and
timestamps to ``Asia/Shanghai``. Bar timestamps always mark the *end* of the
bar (daily bars are stamped at 15:00 local time).
"""

from __future__ import annotations

import hashlib
import html
import json
import math
import re
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime, time as dt_time, timedelta
from typing import Any, Protocol
from urllib.parse import quote

import httpx
from zoneinfo import ZoneInfo

from src.app.data.symbols import (
    CanonicalSymbol,
    infer_exchange,
    to_baostock,
    to_eastmoney_secid,
    to_sina,
    to_tencent,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

MINUTE_INTERVALS = frozenset({"1m", "5m", "30m"})
DAILY_INTERVALS = frozenset({"1d", "1w", "1M"})
SUPPORTED_INTERVALS = MINUTE_INTERVALS | DAILY_INTERVALS
SUPPORTED_ADJUSTS = frozenset({"none", "qfq", "hfq"})

_RETRYABLE_CODES = frozenset(
    {"timeout", "network_error", "rate_limited", "provider_unavailable"}
)

_TIMESTAMP_FORMATS = (
    "%Y%m%d%H%M%S",
    "%Y%m%d%H%M",
    "%Y%m%d",
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y-%m-%d",
    "%Y-%m-%dT%H:%M:%S",
)


class ProviderError(Exception):
    """Normalised provider failure with a machine-readable code."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool | None = None,
        provider: str = "",
    ) -> None:
        self.code = code
        self.message = message
        self.retryable = code in _RETRYABLE_CODES if retryable is None else retryable
        self.provider = provider
        super().__init__(message)

    def __str__(self) -> str:
        prefix = f"{self.provider}: " if self.provider else ""
        return f"{prefix}{self.code}: {self.message}"


@dataclass
class QuoteSnapshot:
    symbol: str
    price: float
    prev_close: float | None
    open: float | None
    high: float | None
    low: float | None
    volume: int | None
    amount: float | None
    pct_chg: float | None
    ts: datetime
    source: str
    source_priority: int


@dataclass
class BarSnapshot:
    symbol: str
    interval: str
    adjust: str
    ts: datetime
    trade_date: date
    open: float
    high: float
    low: float
    close: float
    volume: int
    amount: float | None
    source: str
    source_priority: int


@dataclass
class NewsSnapshot:
    id: str
    symbol: str | None
    title: str
    summary: str | None
    url: str | None
    source: str
    published_at: datetime | None
    source_priority: int


@dataclass
class ReportSnapshot:
    id: str
    symbol: str
    title: str
    org: str | None
    rating: str | None
    publish_date: date | None
    eps_forecast: str | None
    pe_forecast: str | None
    url: str | None
    source: str
    source_priority: int


@dataclass
class InstrumentSnapshot:
    symbol: str
    code: str
    exchange: str
    name: str
    board: str | None
    status: str | None
    source: str
    source_priority: int


@dataclass
class TradeDaySnapshot:
    trade_date: date
    is_open: bool
    source: str


class QuoteProvider(Protocol):
    name: str
    priority: int

    def get_quotes(self, symbols: list[CanonicalSymbol]) -> list[QuoteSnapshot]: ...


class BarProvider(Protocol):
    name: str
    priority: int

    def get_bars(
        self,
        symbol: CanonicalSymbol,
        interval: str,
        start: date | None = None,
        end: date | None = None,
        limit: int = 500,
        adjust: str = "none",
    ) -> list[BarSnapshot]: ...


class NewsProvider(Protocol):
    name: str
    priority: int

    def search_news(
        self,
        symbol: CanonicalSymbol | None,
        query: str | None,
        limit: int = 10,
        since: date | None = None,
    ) -> list[NewsSnapshot]: ...


class ReportProvider(Protocol):
    name: str
    priority: int

    def get_reports(
        self,
        symbol: CanonicalSymbol,
        limit: int = 10,
        since: date | None = None,
    ) -> list[ReportSnapshot]: ...


class InstrumentProvider(Protocol):
    name: str
    priority: int

    def search_instruments(
        self, query: str, limit: int = 10
    ) -> list[InstrumentSnapshot]: ...

    def list_instruments(
        self, limit: int | None = None
    ) -> list[InstrumentSnapshot]: ...


class CalendarProvider(Protocol):
    name: str
    priority: int

    def get_trade_days(
        self, start: date | None = None, end: date | None = None
    ) -> list[TradeDaySnapshot]: ...


def parse_timestamp(value: Any) -> datetime:
    """Parse common A-share timestamp formats into an aware Shanghai datetime."""
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, date):
        parsed = datetime(value.year, value.month, value.day)
    else:
        raw = str(value).strip()
        if not raw:
            raise ValueError("empty timestamp")
        parsed = None
        if raw.isdigit():
            # strptime accepts 1-2 digit numeric fields, so match by length first.
            fmt = {8: "%Y%m%d", 12: "%Y%m%d%H%M", 14: "%Y%m%d%H%M%S"}.get(len(raw))
            if fmt is not None:
                parsed = datetime.strptime(raw, fmt)
            else:
                raise ValueError(f"unsupported timestamp: {value!r}")
        else:
            for fmt in _TIMESTAMP_FORMATS:
                try:
                    parsed = datetime.strptime(raw, fmt)
                    break
                except ValueError:
                    continue
            if parsed is None:
                try:
                    parsed = datetime.fromisoformat(raw)
                except ValueError as exc:
                    raise ValueError(f"unsupported timestamp: {value!r}") from exc
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=SHANGHAI)
    return parsed.astimezone(SHANGHAI)


def day_bar_ts(day: date) -> datetime:
    """Stamp a daily bar at its 15:00 Asia/Shanghai close."""
    return datetime.combine(day, dt_time(15, 0), tzinfo=SHANGHAI)


def parse_bar_timestamp(value: Any, interval: str) -> datetime:
    ts = parse_timestamp(value)
    if interval in DAILY_INTERVALS:
        return day_bar_ts(ts.date())
    return ts


def _to_float(value: Any) -> float | None:
    if value is None:
        return None
    text = str(value).strip().replace(",", "")
    if text in {"", "-", "--", "None", "nan", "NaN"}:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _to_optional(value: Any) -> float | None:
    number = _to_float(value)
    if number is None or number == 0:
        return None
    return number


def _to_int(value: Any) -> int | None:
    number = _to_float(value)
    if number is None:
        return None
    return int(round(number))


def _scaled_int(value: Any, factor: int) -> int | None:
    number = _to_float(value)
    if number is None:
        return None
    return int(round(number * factor))


def _scaled_optional(value: Any, factor: float) -> float | None:
    number = _to_float(value)
    if number is None or number == 0:
        return None
    return number * factor


def _require_float(value: Any, field: str, provider: str) -> float:
    number = _to_float(value)
    if number is None or not math.isfinite(number):
        raise ProviderError(
            "data_error", f"invalid {field}: {value!r}", provider=provider
        )
    return number


def _finalize_bars(
    bars: list[BarSnapshot],
    start: date | None,
    end: date | None,
    limit: int | None,
) -> list[BarSnapshot]:
    filtered = [
        bar
        for bar in bars
        if (start is None or bar.trade_date >= start)
        and (end is None or bar.trade_date <= end)
    ]
    filtered.sort(key=lambda bar: bar.ts)
    if limit and limit > 0:
        filtered = filtered[-limit:]
    return filtered


_HTML_TAG_PATTERN = re.compile(r"<[^>]+>")
_EMPTY_TEXT_VALUES = frozenset({"", "-", "--", "None", "nan", "NaN", "NaT"})
_MIN_DATETIME = datetime.min.replace(tzinfo=SHANGHAI)


def _text_or_none(value: Any) -> str | None:
    """Strip HTML tags/entities and collapse whitespace; placeholders -> None."""
    if value is None:
        return None
    text = _HTML_TAG_PATTERN.sub("", html.unescape(str(value)))
    text = re.sub(r"\s+", " ", text).strip()
    if text in _EMPTY_TEXT_VALUES:
        return None
    return text or None


def _clip_text(value: Any, limit: int = 2000) -> str | None:
    text = _text_or_none(value)
    if text is not None and len(text) > limit:
        return text[:limit]
    return text


def _parse_datetime_or_none(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, float) and math.isnan(value):
        return None
    if str(value).strip() in _EMPTY_TEXT_VALUES:
        return None
    try:
        return parse_timestamp(value)
    except (ValueError, TypeError, OverflowError):
        return None


def _parse_date_or_none(value: Any) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if hasattr(value, "date") and not isinstance(value, str):
        try:
            return value.date()
        except (TypeError, ValueError):
            pass
    parsed = _parse_datetime_or_none(value)
    if parsed is not None:
        return parsed.date()
    text = str(value).strip()
    if len(text) >= 10:
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            return None
    return None


def _pick(record: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        if key not in record:
            continue
        value = record[key]
        if value is None:
            continue
        if str(value).strip() in _EMPTY_TEXT_VALUES:
            continue
        return value
    return None


def _hash_id(prefix: str, *parts: Any) -> str:
    payload = "|".join(
        "" if part is None else str(part) for part in parts
    ).encode("utf-8")
    return f"{prefix}{hashlib.md5(payload).hexdigest()[:16]}"


def _parse_jsonp(text: str, provider: str) -> Any:
    """Extract the JSON body from a ``cb({...})`` JSONP response."""
    raw = (text or "").strip()
    start = raw.find("(")
    end = raw.rfind(")")
    if start == -1 or end <= start:
        raise ProviderError("data_error", "invalid JSONP response", provider=provider)
    try:
        return json.loads(raw[start + 1 : end])
    except json.JSONDecodeError as exc:
        raise ProviderError(
            "data_error", "invalid JSONP payload", provider=provider
        ) from exc


def _decode_smartbox_text(body: str) -> str:
    """Decode ``\\uXXXX`` escapes used by Tencent smartbox responses."""
    if "\\" not in body:
        return body
    try:
        return json.loads('"' + body.replace('"', '\\"') + '"')
    except json.JSONDecodeError:
        try:
            return body.encode("utf-8").decode("unicode_escape")
        except (UnicodeDecodeError, UnicodeEncodeError):
            return body


def _news_sort_key(item: NewsSnapshot) -> tuple[bool, datetime]:
    return (item.published_at is not None, item.published_at or _MIN_DATETIME)


def _report_sort_key(item: ReportSnapshot) -> tuple[bool, date]:
    return (item.publish_date is not None, item.publish_date or date.min)


class TokenBucket:
    """Thread-safe token bucket used to throttle outbound provider calls."""

    def __init__(self, rate_per_second: float, capacity: float | None = None) -> None:
        if rate_per_second <= 0:
            raise ValueError("rate_per_second must be positive")
        self.rate = float(rate_per_second)
        self.capacity = float(
            capacity if capacity is not None else max(1.0, math.ceil(self.rate))
        )
        self._tokens = self.capacity
        self._updated = time.monotonic()
        self._lock = threading.Lock()

    def _refill(self) -> None:
        now = time.monotonic()
        elapsed = now - self._updated
        if elapsed > 0:
            self._tokens = min(self.capacity, self._tokens + elapsed * self.rate)
            self._updated = now

    def try_acquire(self, tokens: float = 1.0) -> bool:
        with self._lock:
            self._refill()
            if self._tokens >= tokens:
                self._tokens -= tokens
                return True
            return False

    def acquire(self, tokens: float = 1.0, timeout: float | None = None) -> bool:
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            with self._lock:
                self._refill()
                if self._tokens >= tokens:
                    self._tokens -= tokens
                    return True
                wait = (tokens - self._tokens) / self.rate
            if deadline is not None and time.monotonic() + wait > deadline:
                return False
            time.sleep(min(wait, 0.1))


class CircuitBreaker:
    """Thread-safe circuit breaker; ``allow()`` is False during the cooldown."""

    def __init__(self, failure_threshold: int = 3, cooldown_seconds: float = 60.0) -> None:
        self.failure_threshold = int(failure_threshold)
        self.cooldown_seconds = float(cooldown_seconds)
        self._failures = 0
        self._opened_at: float | None = None
        self._lock = threading.Lock()

    def allow(self) -> bool:
        with self._lock:
            if self._opened_at is None:
                return True
            if time.monotonic() - self._opened_at >= self.cooldown_seconds:
                self._opened_at = None
                self._failures = 0
                return True
            return False

    def record_success(self) -> None:
        with self._lock:
            self._failures = 0
            self._opened_at = None

    def record_failure(self) -> None:
        with self._lock:
            self._failures += 1
            if self._failures >= self.failure_threshold:
                self._opened_at = time.monotonic()


class HttpProviderBase:
    """Shared HTTP plumbing: timeouts, user agent, rate limiting and breaker."""

    name = "http"
    priority = 100

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        connect_timeout: float = 3.0,
        read_timeout: float = 5.0,
        token_bucket: TokenBucket | None = None,
        circuit_breaker: CircuitBreaker | None = None,
    ) -> None:
        self._owns_client = client is None
        self.client = client or httpx.Client(
            timeout=httpx.Timeout(read_timeout, connect=connect_timeout),
            headers={"User-Agent": DEFAULT_USER_AGENT},
            follow_redirects=True,
        )
        self.token_bucket = token_bucket
        self.circuit_breaker = circuit_breaker

    def close(self) -> None:
        if self._owns_client:
            self.client.close()

    def __enter__(self) -> "HttpProviderBase":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def _record_success(self) -> None:
        if self.circuit_breaker is not None:
            self.circuit_breaker.record_success()

    def _record_failure(self) -> None:
        if self.circuit_breaker is not None:
            self.circuit_breaker.record_failure()

    def _get(
        self,
        url: str,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        if self.circuit_breaker is not None and not self.circuit_breaker.allow():
            raise ProviderError(
                "provider_unavailable",
                "circuit breaker open",
                provider=self.name,
            )
        if self.token_bucket is not None and not self.token_bucket.try_acquire():
            raise ProviderError(
                "rate_limited", "local rate limit exceeded", provider=self.name
            )
        try:
            response = self.client.get(url, params=params, headers=headers)
        except httpx.TimeoutException as exc:
            self._record_failure()
            raise ProviderError(
                "timeout", f"request timed out: {url}", provider=self.name
            ) from exc
        except httpx.HTTPError as exc:
            self._record_failure()
            raise ProviderError(
                "network_error", f"request failed: {exc}", provider=self.name
            ) from exc
        if response.status_code in (403, 429):
            self._record_failure()
            raise ProviderError(
                "rate_limited", f"HTTP {response.status_code}", provider=self.name
            )
        if not response.is_success:
            self._record_failure()
            raise ProviderError(
                "network_error", f"HTTP {response.status_code}", provider=self.name
            )
        self._record_success()
        return response

    def _get_text(
        self,
        url: str,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        encoding: str | None = None,
    ) -> str:
        response = self._get(url, params=params, headers=headers)
        if encoding:
            response.encoding = encoding
        return response.text

    def _get_json(
        self,
        url: str,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        encoding: str | None = None,
    ) -> Any:
        text = self._get_text(url, params=params, headers=headers, encoding=encoding)
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise ProviderError(
                "data_error", "invalid JSON response", provider=self.name
            ) from exc


class TencentProvider(HttpProviderBase):
    name = "tencent"
    priority = 80

    _QUOTE_URL = "https://qt.gtimg.cn/q={codes}"
    _KLINE_URL = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
    _MKLINE_URL = "https://ifzq.gtimg.cn/appstock/app/kline/mkline"
    _PERIODS = {"1d": "day", "1w": "week", "1M": "month"}
    _MINUTE_PERIODS = {"1m": "m1", "5m": "m5", "30m": "m30"}

    def get_quotes(self, symbols: list[CanonicalSymbol]) -> list[QuoteSnapshot]:
        if not symbols:
            return []
        codes = ",".join(to_tencent(symbol) for symbol in symbols)
        text = self._get_text(self._QUOTE_URL.format(codes=codes), encoding="gbk")
        payloads = {
            match.group(1): match.group(2)
            for match in re.finditer(r'v_([A-Za-z0-9]+)="([^"]*)"', text)
        }
        quotes: list[QuoteSnapshot] = []
        for symbol in symbols:
            raw = payloads.get(to_tencent(symbol))
            if not raw:
                continue
            fields = raw.split("~")
            if len(fields) < 35:
                continue
            price = _to_optional(fields[3])
            if price is None:
                continue
            try:
                ts = parse_timestamp(fields[30])
            except ValueError as exc:
                raise ProviderError(
                    "data_error",
                    f"invalid quote timestamp for {symbol.symbol}",
                    provider=self.name,
                ) from exc
            quotes.append(
                QuoteSnapshot(
                    symbol=symbol.symbol,
                    price=price,
                    prev_close=_to_optional(fields[4]),
                    open=_to_optional(fields[5]),
                    high=_to_optional(fields[33]),
                    low=_to_optional(fields[34]),
                    volume=_scaled_int(fields[6], 100),
                    amount=_scaled_optional(fields[37], 10_000),
                    pct_chg=_to_optional(fields[32]),
                    ts=ts,
                    source=self.name,
                    source_priority=self.priority,
                )
            )
        if not quotes:
            raise ProviderError(
                "no_data", "tencent returned no quotes", provider=self.name
            )
        return quotes

    def get_bars(
        self,
        symbol: CanonicalSymbol,
        interval: str,
        start: date | None = None,
        end: date | None = None,
        limit: int = 500,
        adjust: str = "none",
    ) -> list[BarSnapshot]:
        self._validate(interval, adjust)
        if interval in self._MINUTE_PERIODS:
            bars = self._fetch_minute_bars(symbol, interval)
        else:
            bars = self._fetch_daily_bars(symbol, interval, limit, adjust)
        if not bars:
            raise ProviderError(
                "no_data", f"tencent returned no bars for {symbol.symbol}", provider=self.name
            )
        return _finalize_bars(bars, start, end, limit)

    def _validate(self, interval: str, adjust: str) -> None:
        if interval not in SUPPORTED_INTERVALS:
            raise ProviderError(
                "unsupported_interval", f"unsupported interval: {interval}", provider=self.name
            )
        if adjust not in SUPPORTED_ADJUSTS:
            raise ProviderError(
                "unsupported_adjust", f"unsupported adjust: {adjust}", provider=self.name
            )
        if interval in MINUTE_INTERVALS and adjust != "none":
            raise ProviderError(
                "unsupported_adjust",
                "tencent minute bars only support adjust=none",
                provider=self.name,
            )

    def _fetch_daily_bars(
        self, symbol: CanonicalSymbol, interval: str, limit: int, adjust: str
    ) -> list[BarSnapshot]:
        code = to_tencent(symbol)
        period = self._PERIODS[interval]
        fq = "" if adjust == "none" else adjust
        count = max(int(limit or 0), 800)
        payload = self._get_json(
            self._KLINE_URL, params={"param": f"{code},{period},,,{count},{fq}"}
        )
        node = ((payload or {}).get("data") or {}).get(code) or {}
        key = f"{fq}{period}" if fq else period
        rows = node.get(key) or []
        bars: list[BarSnapshot] = []
        for row in rows:
            if len(row) < 6:
                continue
            trade_day = parse_timestamp(row[0]).date()
            bars.append(
                BarSnapshot(
                    symbol=symbol.symbol,
                    interval=interval,
                    adjust=adjust,
                    ts=day_bar_ts(trade_day),
                    trade_date=trade_day,
                    open=_require_float(row[1], "open", self.name),
                    close=_require_float(row[2], "close", self.name),
                    high=_require_float(row[3], "high", self.name),
                    low=_require_float(row[4], "low", self.name),
                    volume=int(round(_require_float(row[5], "volume", self.name) * 100)),
                    amount=None,
                    source=self.name,
                    source_priority=self.priority,
                )
            )
        return bars

    def _fetch_minute_bars(
        self, symbol: CanonicalSymbol, interval: str
    ) -> list[BarSnapshot]:
        code = to_tencent(symbol)
        period = self._MINUTE_PERIODS[interval]
        payload = self._get_json(
            self._MKLINE_URL, params={"param": f"{code},{period},,800"}
        )
        rows = ((payload or {}).get("data") or {}).get(code, {}).get(period) or []
        bars: list[BarSnapshot] = []
        for row in rows:
            if len(row) < 6:
                continue
            ts = parse_timestamp(row[0])
            bars.append(
                BarSnapshot(
                    symbol=symbol.symbol,
                    interval=interval,
                    adjust="none",
                    ts=ts,
                    trade_date=ts.date(),
                    open=_require_float(row[1], "open", self.name),
                    close=_require_float(row[2], "close", self.name),
                    high=_require_float(row[3], "high", self.name),
                    low=_require_float(row[4], "low", self.name),
                    volume=int(round(_require_float(row[5], "volume", self.name) * 100)),
                    amount=None,
                    source=self.name,
                    source_priority=self.priority,
                )
            )
        return bars


class SinaProvider(HttpProviderBase):
    name = "sina"
    priority = 70

    _QUOTE_URL = "https://hq.sinajs.cn/list={codes}"
    _KLINE_URL = (
        "https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketDataService.getKLineData"
    )
    _HEADERS = {"Referer": "https://finance.sina.com.cn"}
    _SCALES = {"1m": "1", "5m": "5", "30m": "30", "1d": "240"}

    def get_quotes(self, symbols: list[CanonicalSymbol]) -> list[QuoteSnapshot]:
        if not symbols:
            return []
        codes = ",".join(to_sina(symbol) for symbol in symbols)
        text = self._get_text(
            self._QUOTE_URL.format(codes=codes), headers=self._HEADERS, encoding="gbk"
        )
        payloads = {
            match.group(1): match.group(2)
            for match in re.finditer(r'hq_str_([A-Za-z0-9]+)="([^"]*)"', text)
        }
        quotes: list[QuoteSnapshot] = []
        for symbol in symbols:
            raw = payloads.get(to_sina(symbol))
            if not raw:
                continue
            fields = raw.split(",")
            if len(fields) < 32:
                continue
            price = _to_optional(fields[3])
            if price is None:
                continue
            prev_close = _to_optional(fields[2])
            try:
                ts = parse_timestamp(f"{fields[30]} {fields[31]}")
            except ValueError as exc:
                raise ProviderError(
                    "data_error",
                    f"invalid quote timestamp for {symbol.symbol}",
                    provider=self.name,
                ) from exc
            pct_chg = None
            if prev_close:
                pct_chg = (price - prev_close) / prev_close * 100
            quotes.append(
                QuoteSnapshot(
                    symbol=symbol.symbol,
                    price=price,
                    prev_close=prev_close,
                    open=_to_optional(fields[1]),
                    high=_to_optional(fields[4]),
                    low=_to_optional(fields[5]),
                    volume=_to_int(fields[8]),
                    amount=_to_optional(fields[9]),
                    pct_chg=pct_chg,
                    ts=ts,
                    source=self.name,
                    source_priority=self.priority,
                )
            )
        if not quotes:
            raise ProviderError(
                "no_data", "sina returned no quotes", provider=self.name
            )
        return quotes

    def get_bars(
        self,
        symbol: CanonicalSymbol,
        interval: str,
        start: date | None = None,
        end: date | None = None,
        limit: int = 500,
        adjust: str = "none",
    ) -> list[BarSnapshot]:
        if interval not in SUPPORTED_INTERVALS:
            raise ProviderError(
                "unsupported_interval", f"unsupported interval: {interval}", provider=self.name
            )
        if adjust not in SUPPORTED_ADJUSTS:
            raise ProviderError(
                "unsupported_adjust", f"unsupported adjust: {adjust}", provider=self.name
            )
        if adjust != "none":
            raise ProviderError(
                "unsupported_adjust", "sina bars are unadjusted only", provider=self.name
            )
        if interval not in self._SCALES:
            raise ProviderError(
                "unsupported_interval",
                f"sina does not provide {interval} bars",
                provider=self.name,
            )
        payload = self._get_json(
            self._KLINE_URL,
            params={
                "symbol": to_sina(symbol),
                "scale": self._SCALES[interval],
                "ma": "no",
                "datalen": 1023,
            },
            headers=self._HEADERS,
        )
        rows = payload or []
        if isinstance(rows, dict):
            rows = rows.get("data") or []
        bars: list[BarSnapshot] = []
        for row in rows:
            raw_day = row.get("day")
            if not raw_day:
                continue
            ts = parse_bar_timestamp(raw_day, interval)
            bars.append(
                BarSnapshot(
                    symbol=symbol.symbol,
                    interval=interval,
                    adjust="none",
                    ts=ts,
                    trade_date=ts.date(),
                    open=_require_float(row.get("open"), "open", self.name),
                    close=_require_float(row.get("close"), "close", self.name),
                    high=_require_float(row.get("high"), "high", self.name),
                    low=_require_float(row.get("low"), "low", self.name),
                    volume=int(round(_require_float(row.get("volume"), "volume", self.name))),
                    amount=_to_float(row.get("amount")),
                    source=self.name,
                    source_priority=self.priority,
                )
            )
        if not bars:
            raise ProviderError(
                "no_data", f"sina returned no bars for {symbol.symbol}", provider=self.name
            )
        return _finalize_bars(bars, start, end, limit)


class EastmoneyProvider(HttpProviderBase):
    name = "eastmoney"
    priority = 90

    _KLINE_URL = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
    _KLT = {"1m": "1", "5m": "5", "30m": "30", "1d": "101", "1w": "102", "1M": "103"}
    _FQT = {"none": "0", "qfq": "1", "hfq": "2"}

    def get_bars(
        self,
        symbol: CanonicalSymbol,
        interval: str,
        start: date | None = None,
        end: date | None = None,
        limit: int = 500,
        adjust: str = "none",
    ) -> list[BarSnapshot]:
        if interval not in self._KLT:
            raise ProviderError(
                "unsupported_interval", f"unsupported interval: {interval}", provider=self.name
            )
        if adjust not in self._FQT:
            raise ProviderError(
                "unsupported_adjust", f"unsupported adjust: {adjust}", provider=self.name
            )
        params = {
            "secid": to_eastmoney_secid(symbol),
            "fields1": "f1,f2,f3,f4,f5,f6",
            "fields2": "f51,f52,f53,f54,f55,f56,f57",
            "klt": self._KLT[interval],
            "fqt": self._FQT[adjust],
            "beg": start.strftime("%Y%m%d") if start else "0",
            "end": end.strftime("%Y%m%d") if end else "20500101",
            "lmt": int(limit),
        }
        try:
            payload = self._get_json(self._KLINE_URL, params=params)
        except ProviderError as exc:
            if exc.code in {"network_error", "rate_limited"}:
                raise ProviderError(
                    "rate_limited",
                    f"eastmoney unavailable: {exc.message}",
                    provider=self.name,
                ) from exc
            raise
        klines = ((payload or {}).get("data") or {}).get("klines") or []
        if not klines:
            raise ProviderError(
                "no_data", f"eastmoney returned no bars for {symbol.symbol}", provider=self.name
            )
        bars: list[BarSnapshot] = []
        for line in klines:
            parts = str(line).split(",")
            if len(parts) < 7:
                continue
            ts = parse_bar_timestamp(parts[0], interval)
            bars.append(
                BarSnapshot(
                    symbol=symbol.symbol,
                    interval=interval,
                    adjust=adjust,
                    ts=ts,
                    trade_date=ts.date(),
                    open=_require_float(parts[1], "open", self.name),
                    close=_require_float(parts[2], "close", self.name),
                    high=_require_float(parts[3], "high", self.name),
                    low=_require_float(parts[4], "low", self.name),
                    volume=int(round(_require_float(parts[5], "volume", self.name) * 100)),
                    amount=_to_float(parts[6]),
                    source=self.name,
                    source_priority=self.priority,
                )
            )
        return _finalize_bars(bars, start, end, limit)

    _NEWS_URL = "https://search-api-web.eastmoney.com/search/jsonp"
    _REPORT_URL = "https://reportapi.eastmoney.com/report/list"

    def search_news(
        self,
        symbol: CanonicalSymbol | None,
        query: str | None,
        limit: int = 10,
        since: date | None = None,
    ) -> list[NewsSnapshot]:
        keyword = (query or "").strip() or (symbol.code if symbol else "")
        if not keyword:
            raise ProviderError(
                "data_error",
                "news search requires a symbol or query",
                provider=self.name,
            )
        size = max(int(limit or 0), 1)
        param = {
            "uid": "",
            "keyword": keyword,
            "type": ["cmsArticleWebOld"],
            "client": "web",
            "clientType": "web",
            "clientVersion": "curr",
            "param": {
                "cmsArticleWebOld": {
                    "searchScope": "default",
                    "sort": "default",
                    "pageIndex": 1,
                    "pageSize": size,
                }
            },
        }
        payload = _parse_jsonp(
            self._get_text(
                self._NEWS_URL,
                params={
                    "cb": "cb",
                    "param": json.dumps(param, ensure_ascii=False),
                },
            ),
            self.name,
        )
        rows = ((payload or {}).get("result") or {}).get("cmsArticleWebOld") or []
        items: list[NewsSnapshot] = []
        for row in rows:
            title = _text_or_none(row.get("title"))
            if not title:
                continue
            published = _parse_datetime_or_none(row.get("date"))
            if since is not None and (
                published is None or published.date() < since
            ):
                continue
            raw_code = _text_or_none(row.get("code"))
            items.append(
                NewsSnapshot(
                    id=(
                        f"em-news-{raw_code}"
                        if raw_code
                        else _hash_id("em-news-", title, row.get("date"))
                    ),
                    symbol=symbol.symbol if symbol else None,
                    title=title,
                    summary=_clip_text(row.get("content")),
                    url=_text_or_none(row.get("url")),
                    source=_text_or_none(row.get("mediaName")) or self.name,
                    published_at=published,
                    source_priority=self.priority,
                )
            )
        if not items:
            raise ProviderError(
                "no_data", f"eastmoney returned no news for {keyword!r}", provider=self.name
            )
        items.sort(key=_news_sort_key, reverse=True)
        return items[:size]

    def get_reports(
        self,
        symbol: CanonicalSymbol,
        limit: int = 10,
        since: date | None = None,
    ) -> list[ReportSnapshot]:
        size = max(int(limit or 0), 1)
        today = datetime.now(SHANGHAI).date()
        params = {
            "industryCode": "*",
            "pageSize": size,
            "industry": "*",
            "rating": "*",
            "ratingChange": "*",
            "beginTime": since.isoformat() if since else "2000-01-01",
            "endTime": today.isoformat(),
            "pageNo": 1,
            "fields": "",
            "qType": 0,
            "orgCode": "",
            "code": symbol.code,
            "rcode": "",
            "p": 1,
            "pageNum": 1,
        }
        payload = self._get_json(self._REPORT_URL, params=params)
        rows = (payload or {}).get("data") or []
        items: list[ReportSnapshot] = []
        for row in rows:
            title = _text_or_none(row.get("title"))
            if not title:
                continue
            stock_code = _text_or_none(row.get("stockCode"))
            if stock_code and stock_code != symbol.code:
                continue
            publish_date = _parse_date_or_none(row.get("publishDate"))
            if since is not None and (
                publish_date is None or publish_date < since
            ):
                continue
            org = _text_or_none(row.get("orgSName")) or _text_or_none(
                row.get("orgName")
            )
            info_code = _text_or_none(row.get("infoCode"))
            url = (
                f"https://data.eastmoney.com/report/info/{info_code}.html"
                if info_code
                else _text_or_none(row.get("url"))
            )
            items.append(
                ReportSnapshot(
                    id=(
                        f"em-report-{info_code}"
                        if info_code
                        else _hash_id("em-report-", title, publish_date, org)
                    ),
                    symbol=symbol.symbol,
                    title=title,
                    org=org,
                    rating=_text_or_none(row.get("emRatingName")),
                    publish_date=publish_date,
                    eps_forecast=_text_or_none(row.get("predictThisYearEps")),
                    pe_forecast=_text_or_none(row.get("predictThisYearPe")),
                    url=url,
                    source=self.name,
                    source_priority=self.priority,
                )
            )
        if not items:
            raise ProviderError(
                "no_data",
                f"eastmoney returned no reports for {symbol.symbol}",
                provider=self.name,
            )
        items.sort(key=_report_sort_key, reverse=True)
        return items[:size]


class AkShareProvider:
    name = "akshare"
    priority = 60

    def _import_akshare(self) -> Any:
        try:
            import akshare as ak
        except ImportError as exc:
            raise ProviderError(
                "provider_unavailable", "akshare is not installed", provider=self.name
            ) from exc
        return ak

    def get_bars(
        self,
        symbol: CanonicalSymbol,
        interval: str,
        start: date | None = None,
        end: date | None = None,
        limit: int = 500,
        adjust: str = "none",
    ) -> list[BarSnapshot]:
        if interval not in SUPPORTED_INTERVALS:
            raise ProviderError(
                "unsupported_interval", f"unsupported interval: {interval}", provider=self.name
            )
        if adjust not in SUPPORTED_ADJUSTS:
            raise ProviderError(
                "unsupported_adjust", f"unsupported adjust: {adjust}", provider=self.name
            )
        ak = self._import_akshare()
        adjust_flag = "" if adjust == "none" else adjust
        try:
            if interval in DAILY_INTERVALS:
                fn = getattr(ak, "stock_zh_a_hist_em", None) or getattr(
                    ak, "stock_zh_a_hist", None
                )
                if fn is None:
                    raise ProviderError(
                        "provider_unavailable",
                        "akshare history API is missing",
                        provider=self.name,
                    )
                frame = fn(
                    symbol=symbol.code,
                    period={"1d": "daily", "1w": "weekly", "1M": "monthly"}[interval],
                    start_date=(start or date(1990, 1, 1)).strftime("%Y%m%d"),
                    end_date=(end or date.today()).strftime("%Y%m%d"),
                    adjust=adjust_flag,
                )
            else:
                fn = getattr(ak, "stock_zh_a_hist_min_em", None) or getattr(
                    ak, "stock_zh_a_hist_min", None
                )
                if fn is None:
                    raise ProviderError(
                        "provider_unavailable",
                        "akshare minute history API is missing",
                        provider=self.name,
                    )
                frame = fn(
                    symbol=symbol.code,
                    start_date=f"{(start or date(1990, 1, 1)).strftime('%Y-%m-%d')} 09:30:00",
                    end_date=f"{(end or date.today()).strftime('%Y-%m-%d')} 15:00:00",
                    period={"1m": "1", "5m": "5", "30m": "30"}[interval],
                    adjust=adjust_flag,
                )
        except ProviderError:
            raise
        except Exception as exc:
            raise ProviderError(
                "data_error", f"akshare request failed: {exc}", provider=self.name
            ) from exc
        if frame is None or getattr(frame, "empty", True):
            raise ProviderError(
                "no_data", f"akshare returned no bars for {symbol.symbol}", provider=self.name
            )

        bars: list[BarSnapshot] = []
        for record in frame.to_dict("records"):
            raw_ts = record.get("日期") or record.get("时间")
            if raw_ts is None:
                continue
            ts = parse_bar_timestamp(raw_ts, interval)
            # AkShare's Eastmoney endpoints report volume in lots (手).
            volume_hands = _require_float(record.get("成交量"), "volume", self.name)
            bars.append(
                BarSnapshot(
                    symbol=symbol.symbol,
                    interval=interval,
                    adjust=adjust,
                    ts=ts,
                    trade_date=ts.date(),
                    open=_require_float(record.get("开盘"), "open", self.name),
                    close=_require_float(record.get("收盘"), "close", self.name),
                    high=_require_float(record.get("最高"), "high", self.name),
                    low=_require_float(record.get("最低"), "low", self.name),
                    volume=int(round(volume_hands * 100)),
                    amount=_to_float(record.get("成交额")),
                    source=self.name,
                    source_priority=self.priority,
                )
            )
        return _finalize_bars(bars, start, end, limit)

    def get_quotes(self, symbols: list[CanonicalSymbol]) -> list[QuoteSnapshot]:
        if not symbols:
            return []
        ak = self._import_akshare()
        fn = getattr(ak, "stock_bid_ask_em", None)
        if fn is None:
            raise ProviderError(
                "provider_unavailable", "akshare quote API is missing", provider=self.name
            )
        quotes: list[QuoteSnapshot] = []
        for symbol in symbols:
            try:
                frame = fn(symbol=symbol.code)
            except Exception as exc:
                raise ProviderError(
                    "provider_unavailable",
                    f"akshare quote failed: {exc}",
                    provider=self.name,
                ) from exc
            if frame is None or getattr(frame, "empty", True):
                continue
            values = {
                str(record.get("item")): record.get("value")
                for record in frame.to_dict("records")
            }
            price = _to_optional(values.get("最新"))
            if price is None:
                continue
            prev_close = _to_optional(values.get("昨收"))
            pct_chg = _to_optional(values.get("涨幅"))
            if pct_chg is None and prev_close:
                pct_chg = (price - prev_close) / prev_close * 100
            volume_hands = _to_float(values.get("总手"))
            quotes.append(
                QuoteSnapshot(
                    symbol=symbol.symbol,
                    price=price,
                    prev_close=prev_close,
                    open=_to_optional(values.get("今开")),
                    high=_to_optional(values.get("最高")),
                    low=_to_optional(values.get("最低")),
                    volume=None if volume_hands is None else int(round(volume_hands * 100)),
                    amount=_to_optional(values.get("金额")),
                    pct_chg=pct_chg,
                    ts=datetime.now(SHANGHAI),
                    source=self.name,
                    source_priority=self.priority,
                )
            )
        if not quotes:
            raise ProviderError(
                "no_data", "akshare returned no quotes", provider=self.name
            )
        return quotes


class BaostockProvider:
    name = "baostock"
    priority = 50

    _FREQ = {"1d": "d", "1w": "w", "1M": "m", "5m": "5", "30m": "30"}
    _ADJUST = {"none": "3", "qfq": "1", "hfq": "2"}

    def get_bars(
        self,
        symbol: CanonicalSymbol,
        interval: str,
        start: date | None = None,
        end: date | None = None,
        limit: int = 500,
        adjust: str = "none",
    ) -> list[BarSnapshot]:
        if interval not in self._FREQ:
            raise ProviderError(
                "unsupported_interval", f"unsupported interval: {interval}", provider=self.name
            )
        if adjust not in self._ADJUST:
            raise ProviderError(
                "unsupported_adjust", f"unsupported adjust: {adjust}", provider=self.name
            )
        try:
            import baostock as bs
        except ImportError as exc:
            raise ProviderError(
                "provider_unavailable", "baostock is not installed", provider=self.name
            ) from exc

        fields = "date,open,high,low,close,volume,amount"
        if interval in MINUTE_INTERVALS:
            fields = "date,time,open,high,low,close,volume,amount"
        login = None
        rows: list[dict[str, str]] = []
        try:
            login = bs.login()
            if getattr(login, "error_code", "0") != "0":
                raise ProviderError(
                    "provider_unavailable",
                    f"baostock login failed: {getattr(login, 'error_msg', '')}",
                    provider=self.name,
                )
            result = bs.query_history_k_data_plus(
                code=to_baostock(symbol),
                fields=fields,
                start_date=(start or date(1990, 1, 1)).strftime("%Y-%m-%d"),
                end_date=(end or date.today()).strftime("%Y-%m-%d"),
                frequency=self._FREQ[interval],
                adjustflag=self._ADJUST[adjust],
            )
            if getattr(result, "error_code", "0") != "0":
                raise ProviderError(
                    "data_error",
                    f"baostock query failed: {getattr(result, 'error_msg', '')}",
                    provider=self.name,
                )
            names = list(result.fields)
            while result.next():
                rows.append(dict(zip(names, result.get_row_data())))
        except ProviderError:
            raise
        except Exception as exc:
            raise ProviderError(
                "network_error", f"baostock request failed: {exc}", provider=self.name
            ) from exc
        finally:
            if login is not None:
                try:
                    bs.logout()
                except Exception:
                    pass

        if not rows:
            raise ProviderError(
                "no_data", f"baostock returned no bars for {symbol.symbol}", provider=self.name
            )
        bars: list[BarSnapshot] = []
        for row in rows:
            if interval in DAILY_INTERVALS:
                ts = day_bar_ts(parse_timestamp(row["date"]).date())
            else:
                clock = str(row.get("time", ""))[:6]
                day_raw = str(row["date"]).replace("-", "")
                ts = (
                    parse_timestamp(f"{day_raw}{clock}")
                    if clock
                    else day_bar_ts(parse_timestamp(row["date"]).date())
                )
            bars.append(
                BarSnapshot(
                    symbol=symbol.symbol,
                    interval=interval,
                    adjust=adjust,
                    ts=ts,
                    trade_date=ts.date(),
                    open=_require_float(row.get("open"), "open", self.name),
                    close=_require_float(row.get("close"), "close", self.name),
                    high=_require_float(row.get("high"), "high", self.name),
                    low=_require_float(row.get("low"), "low", self.name),
                    volume=int(round(_require_float(row.get("volume"), "volume", self.name))),
                    amount=_to_float(row.get("amount")),
                    source=self.name,
                    source_priority=self.priority,
                )
            )
        return _finalize_bars(bars, start, end, limit)


class TencentInstrumentProvider(HttpProviderBase):
    """Tencent smartbox name/code search (``sh~600519~贵州茅台~gzmt~GP-A``)."""

    name = "tencent"
    priority = 80

    _SEARCH_URL = "https://smartbox.gtimg.cn/s3/?v=2&q={query}&t=all"
    _HINT_PATTERN = re.compile(r'v_hint="([^"]*)"')

    def search_instruments(
        self, query: str, limit: int = 10
    ) -> list[InstrumentSnapshot]:
        term = (query or "").strip()
        if not term:
            raise ProviderError(
                "data_error", "instrument search requires a query", provider=self.name
            )
        text = self._get_text(self._SEARCH_URL.format(query=quote(term)))
        match = self._HINT_PATTERN.search(text or "")
        if match is None:
            raise ProviderError(
                "data_error", "invalid smartbox response", provider=self.name
            )
        body = _decode_smartbox_text(match.group(1))
        if not body.strip():
            raise ProviderError(
                "no_data", f"tencent returned no instruments for {term!r}", provider=self.name
            )
        size = max(int(limit or 0), 1)
        items: list[InstrumentSnapshot] = []
        for entry in body.split("^"):
            fields = entry.split("~")
            if len(fields) < 5:
                continue
            exchange = fields[0].strip().lower()
            code = fields[1].strip()
            name = _text_or_none(fields[2])
            kind = fields[4].strip().upper()
            if exchange not in {"sh", "sz", "bj"} or not code or not name:
                continue
            if kind and not kind.startswith("GP"):
                continue
            items.append(
                InstrumentSnapshot(
                    symbol=f"{code}.{exchange.upper()}",
                    code=code,
                    exchange=exchange.upper(),
                    name=name,
                    board=None,
                    status=None,
                    source=self.name,
                    source_priority=self.priority,
                )
            )
            if len(items) >= size:
                break
        if not items:
            raise ProviderError(
                "no_data", f"tencent returned no instruments for {term!r}", provider=self.name
            )
        return items

    def list_instruments(
        self, limit: int | None = None
    ) -> list[InstrumentSnapshot]:
        raise ProviderError(
            "provider_unavailable",
            "tencent smartbox only supports keyword search",
            provider=self.name,
        )


class AkShareInstrumentProvider(AkShareProvider):
    name = "akshare"
    priority = 60

    def list_instruments(
        self, limit: int | None = None
    ) -> list[InstrumentSnapshot]:
        ak = self._import_akshare()
        fn = getattr(ak, "stock_info_a_code_name", None)
        if fn is None:
            raise ProviderError(
                "provider_unavailable",
                "akshare instrument list API is missing",
                provider=self.name,
            )
        try:
            frame = fn()
        except ProviderError:
            raise
        except Exception as exc:
            raise ProviderError(
                "network_error",
                f"akshare instrument list failed: {exc}",
                provider=self.name,
            ) from exc
        if frame is None or getattr(frame, "empty", True):
            raise ProviderError(
                "no_data", "akshare returned no instruments", provider=self.name
            )
        items: list[InstrumentSnapshot] = []
        for record in frame.to_dict("records"):
            code = _text_or_none(_pick(record, "code", "代码", "证券代码"))
            name = _text_or_none(_pick(record, "name", "名称", "证券简称"))
            if not code or not name:
                continue
            try:
                exchange = infer_exchange(code)
            except ValueError:
                continue
            items.append(
                InstrumentSnapshot(
                    symbol=f"{code}.{exchange}",
                    code=code,
                    exchange=exchange,
                    name=name,
                    board=None,
                    status=None,
                    source=self.name,
                    source_priority=self.priority,
                )
            )
        if not items:
            raise ProviderError(
                "no_data", "akshare returned no instruments", provider=self.name
            )
        if limit and limit > 0:
            return items[:limit]
        return items

    def search_instruments(
        self, query: str, limit: int = 10
    ) -> list[InstrumentSnapshot]:
        term = (query or "").strip()
        if not term:
            raise ProviderError(
                "data_error", "instrument search requires a query", provider=self.name
            )
        items = self.list_instruments()
        lowered = term.lower()
        matched = [
            item
            for item in items
            if lowered in item.code.lower() or lowered in item.name.lower()
        ]
        if not matched:
            raise ProviderError(
                "no_data",
                f"akshare found no instruments for {term!r}",
                provider=self.name,
            )
        return matched[: max(int(limit or 0), 1)]


class AkShareCalendarProvider(AkShareProvider):
    name = "akshare"
    priority = 60

    def get_trade_days(
        self, start: date | None = None, end: date | None = None
    ) -> list[TradeDaySnapshot]:
        today = datetime.now(SHANGHAI).date()
        start = start or today - timedelta(days=30)
        end = end or today + timedelta(days=30)
        if start > end:
            raise ProviderError(
                "data_error", "calendar start is after end", provider=self.name
            )
        ak = self._import_akshare()
        fn = getattr(ak, "calendar_trade_date_hist_sina", None) or getattr(
            ak, "tool_trade_date_hist_sina", None
        )
        if fn is None:
            raise ProviderError(
                "provider_unavailable",
                "akshare calendar API is missing",
                provider=self.name,
            )
        try:
            frame = fn()
        except ProviderError:
            raise
        except Exception as exc:
            raise ProviderError(
                "network_error",
                f"akshare calendar failed: {exc}",
                provider=self.name,
            ) from exc
        if frame is None or getattr(frame, "empty", True):
            raise ProviderError(
                "no_data", "akshare returned no trade calendar", provider=self.name
            )
        columns = list(getattr(frame, "columns", []))
        column = "trade_date" if "trade_date" in columns else (
            columns[0] if columns else None
        )
        if column is None:
            raise ProviderError(
                "data_error", "akshare calendar has no date column", provider=self.name
            )
        open_dates = {
            parsed
            for parsed in (
                _parse_date_or_none(value) for value in frame[column].tolist()
            )
            if parsed is not None
        }
        if not open_dates:
            raise ProviderError(
                "no_data", "akshare returned no trade dates", provider=self.name
            )
        days: list[TradeDaySnapshot] = []
        cursor = start
        while cursor <= end:
            days.append(
                TradeDaySnapshot(
                    trade_date=cursor,
                    is_open=cursor in open_dates,
                    source=self.name,
                )
            )
            cursor += timedelta(days=1)
        return days


class AkShareNewsProvider(AkShareProvider):
    name = "akshare"
    priority = 60

    def search_news(
        self,
        symbol: CanonicalSymbol | None,
        query: str | None,
        limit: int = 10,
        since: date | None = None,
    ) -> list[NewsSnapshot]:
        size = max(int(limit or 0), 1)
        ak = self._import_akshare()
        frame = self._news_frame(ak, symbol)
        if frame is None or getattr(frame, "empty", True):
            raise ProviderError(
                "no_data", "akshare returned no news", provider=self.name
            )
        term = (query or "").strip().lower()
        items: list[NewsSnapshot] = []
        for record in frame.to_dict("records"):
            title = _text_or_none(
                _pick(record, "新闻标题", "标题", "title")
            )
            if not title:
                continue
            summary = _clip_text(
                _pick(record, "新闻内容", "内容", "摘要", "content", "summary")
            )
            published = _parse_datetime_or_none(
                _pick(record, "发布时间", "时间", "publish_time", "published_at")
            )
            if since is not None and (
                published is None or published.date() < since
            ):
                continue
            if term and term not in f"{title} {summary or ''}".lower():
                continue
            url = _text_or_none(_pick(record, "新闻链接", "链接", "url"))
            items.append(
                NewsSnapshot(
                    id=url or _hash_id("ak-news-", title, published),
                    symbol=symbol.symbol if symbol else None,
                    title=title,
                    summary=summary,
                    url=url,
                    source=_text_or_none(
                        _pick(record, "文章来源", "来源", "媒体名称", "source")
                    )
                    or self.name,
                    published_at=published,
                    source_priority=self.priority,
                )
            )
        if not items:
            raise ProviderError(
                "no_data", "akshare returned no matching news", provider=self.name
            )
        items.sort(key=_news_sort_key, reverse=True)
        return items[:size]

    def _news_frame(self, ak: Any, symbol: CanonicalSymbol | None) -> Any:
        if symbol is not None:
            fn = getattr(ak, "stock_news_em", None)
            if fn is None:
                raise ProviderError(
                    "provider_unavailable",
                    "akshare news API is missing",
                    provider=self.name,
                )
            try:
                return fn(symbol=symbol.code)
            except ProviderError:
                raise
            except Exception as exc:
                raise ProviderError(
                    "network_error",
                    f"akshare news failed: {exc}",
                    provider=self.name,
                ) from exc
        fn = getattr(ak, "stock_news_global_cls", None) or getattr(
            ak, "stock_news_global_sina", None
        )
        if fn is None:
            raise ProviderError(
                "provider_unavailable",
                "akshare global news API is missing",
                provider=self.name,
            )
        try:
            try:
                return fn()
            except TypeError:
                return fn(symbol="全部")
        except ProviderError:
            raise
        except Exception as exc:
            raise ProviderError(
                "network_error",
                f"akshare global news failed: {exc}",
                provider=self.name,
            ) from exc


class AkShareReportProvider(AkShareProvider):
    name = "akshare"
    priority = 60

    def get_reports(
        self,
        symbol: CanonicalSymbol,
        limit: int = 10,
        since: date | None = None,
    ) -> list[ReportSnapshot]:
        size = max(int(limit or 0), 1)
        ak = self._import_akshare()
        fn = getattr(ak, "stock_research_report_em", None) or getattr(
            ak, "stock_research_report", None
        )
        if fn is None:
            raise ProviderError(
                "provider_unavailable",
                "akshare research report API is missing",
                provider=self.name,
            )
        try:
            frame = fn(symbol=symbol.code)
        except ProviderError:
            raise
        except Exception as exc:
            raise ProviderError(
                "network_error",
                f"akshare research report failed: {exc}",
                provider=self.name,
            ) from exc
        if frame is None or getattr(frame, "empty", True):
            raise ProviderError(
                "no_data",
                f"akshare returned no reports for {symbol.symbol}",
                provider=self.name,
            )
        columns = list(getattr(frame, "columns", []))
        eps_column = next(
            (
                column
                for column in columns
                if "盈利预测" in str(column)
                and ("收益" in str(column) or "EPS" in str(column).upper())
            ),
            None,
        )
        pe_column = next(
            (
                column
                for column in columns
                if "盈利预测" in str(column)
                and ("市盈率" in str(column) or "PE" in str(column).upper())
            ),
            None,
        )
        items: list[ReportSnapshot] = []
        for record in frame.to_dict("records"):
            title = _text_or_none(
                _pick(record, "报告名称", "报告标题", "标题", "title")
            )
            if not title:
                continue
            publish_date = _parse_date_or_none(
                _pick(record, "日期", "发布时间", "报告日期", "publish_date", "date")
            )
            if since is not None and (
                publish_date is None or publish_date < since
            ):
                continue
            org = _text_or_none(_pick(record, "机构", "机构名称", "org"))
            info_code = _text_or_none(_pick(record, "infoCode", "信息代码"))
            url = _text_or_none(_pick(record, "报告链接", "链接", "url"))
            if not url and info_code:
                url = f"https://data.eastmoney.com/report/info/{info_code}.html"
            items.append(
                ReportSnapshot(
                    id=(
                        f"ak-report-{info_code}"
                        if info_code
                        else _hash_id("ak-report-", title, publish_date, org)
                    ),
                    symbol=symbol.symbol,
                    title=title,
                    org=org,
                    rating=_text_or_none(_pick(record, "东财评级", "评级", "rating")),
                    publish_date=publish_date,
                    eps_forecast=(
                        _text_or_none(record.get(eps_column))
                        if eps_column
                        else _text_or_none(_pick(record, "EPS", "每股收益"))
                    ),
                    pe_forecast=(
                        _text_or_none(record.get(pe_column))
                        if pe_column
                        else _text_or_none(_pick(record, "PE", "市盈率"))
                    ),
                    url=url,
                    source=self.name,
                    source_priority=self.priority,
                )
            )
        if not items:
            raise ProviderError(
                "no_data",
                f"akshare returned no reports for {symbol.symbol}",
                provider=self.name,
            )
        items.sort(key=_report_sort_key, reverse=True)
        return items[:size]
