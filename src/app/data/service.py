"""Orchestration layer for market data.

The service combines provider fallback chains with an in-memory TTL/LRU cache, a
SQLite cache (:class:`~src.app.data.store.MarketStore`) and per-key single-flight
locks. Every public method returns a Pydantic model and never raises: provider
failures are converted into structured ``ToolError`` entries (or a stale local
fallback when data is available).
"""

from __future__ import annotations

import hashlib
import logging
import math
import threading
import time
from collections import OrderedDict
from contextlib import contextmanager
from datetime import date, datetime, time as dt_time, timedelta
from typing import Any, Callable, Iterator

from src.app.config import Settings, get_settings
from src.app.data.providers import (
    DAILY_INTERVALS,
    MINUTE_INTERVALS,
    SHANGHAI,
    AkShareCalendarProvider,
    AkShareInstrumentProvider,
    AkShareNewsProvider,
    AkShareProvider,
    AkShareReportProvider,
    BarSnapshot,
    BaostockProvider,
    CircuitBreaker,
    EastmoneyProvider,
    HttpProviderBase,
    InstrumentSnapshot,
    NewsSnapshot,
    ProviderError,
    QuoteSnapshot,
    ReportSnapshot,
    SinaProvider,
    TencentInstrumentProvider,
    TencentProvider,
    TokenBucket,
    TradeDaySnapshot,
)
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
from src.app.data.symbols import CanonicalSymbol, parse_symbol
from src.app.models.tool_schemas import (
    Bar,
    CalendarQuery,
    CalendarResult,
    HistoryQuery,
    HistoryResult,
    InstrumentInfo,
    InstrumentQuery,
    InstrumentResult,
    NewsItem,
    NewsQuery,
    NewsResult,
    Quote,
    ReportItem,
    ReportQuery,
    ReportResult,
    ToolError,
    TradeDay,
)

_MISSING = object()
_RETRYABLE_CODES = frozenset(
    {"timeout", "network_error", "rate_limited", "provider_unavailable"}
)
logger = logging.getLogger(__name__)

# 数据层抓取成功后把行数据交给 RAG 管线（kind, rows）-> 写入 chunk 数。
DocumentIngestor = Callable[[str, list[Any]], int]

# Trading sessions are inclusive window boundaries, local time.
_MORNING_OPEN = (9, 15)
_MORNING_CLOSE = (11, 30)
_AFTERNOON_OPEN = (13, 0)
_AFTERNOON_CLOSE = (15, 0)


class _TTLCache:
    """Thread-safe TTL + LRU cache keyed by strings."""

    def __init__(
        self,
        maxsize: int = 512,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._maxsize = max(int(maxsize), 1)
        self._clock = clock or time.monotonic
        self._data: OrderedDict[str, tuple[float, Any]] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: str) -> Any:
        with self._lock:
            entry = self._data.get(key)
            if entry is None:
                return _MISSING
            expires_at, value = entry
            if self._clock() >= expires_at:
                self._data.pop(key, None)
                return _MISSING
            self._data.move_to_end(key)
            return value

    def set(self, key: str, value: Any, ttl: float) -> None:
        with self._lock:
            self._data[key] = (self._clock() + max(float(ttl), 0.0), value)
            self._data.move_to_end(key)
            while len(self._data) > self._maxsize:
                self._data.popitem(last=False)

    def delete(self, key: str) -> None:
        with self._lock:
            self._data.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()


class _KeyedLocks:
    """Per-key mutexes with reference counting so the map stays bounded."""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._entries: dict[str, list[Any]] = {}

    @contextmanager
    def lock(self, key: str) -> Iterator[None]:
        with self._guard:
            entry = self._entries.get(key)
            if entry is None:
                entry = [threading.Lock(), 0]
                self._entries[key] = entry
            entry[1] += 1
        try:
            with entry[0]:
                yield
        finally:
            with self._guard:
                entry[1] -= 1
                if entry[1] <= 0 and self._entries.get(key) is entry:
                    self._entries.pop(key, None)


def _as_aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=SHANGHAI)
    return value.astimezone(SHANGHAI)


def _stable_id(prefix: str, *parts: Any) -> str:
    payload = "|".join("" if part is None else str(part) for part in parts)
    return f"{prefix}{hashlib.md5(payload.encode('utf-8')).hexdigest()[:16]}"


class MarketDataService:
    """Coordinates providers, caches and the local store for all market tools."""

    def __init__(
        self,
        settings: Settings | None = None,
        store: MarketStore | None = None,
        *,
        quote_providers: list | None = None,
        bar_providers: list | None = None,
        daily_bar_providers: list | None = None,
        minute_bar_providers: list | None = None,
        news_providers: list | None = None,
        report_providers: list | None = None,
        instrument_providers: list | None = None,
        calendar_providers: list | None = None,
        now_fn: Callable[[], datetime] | None = None,
        document_ingestor: DocumentIngestor | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self._now_fn = now_fn or (lambda: datetime.now(SHANGHAI))
        self._document_ingestor = document_ingestor

        if store is None:
            self.store = MarketStore(self.settings.market_db_path)
            self.store.init_schema()
            self._owns_store = True
        else:
            self.store = store
            self._owns_store = False
            try:
                self.store.init_schema()
            except Exception:  # pragma: no cover - defensive for injected stores
                pass

        self._clock = lambda: self._now().timestamp()
        self._quote_cache = _TTLCache(clock=self._clock)
        self._history_cache = _TTLCache(clock=self._clock)
        self._locks = _KeyedLocks()

        self._cleanup_lock = threading.Lock()
        self._cleanup_date: date | None = None
        self._calendar_fetched_at: datetime | None = None

        self._bucket: TokenBucket | None = None
        self._breakers: dict[str, CircuitBreaker] = {}
        self._provider_cache: dict[type, Any] = {}
        self._owned_providers: list[Any] = []

        if quote_providers is None:
            quote_providers = [
                self._build_provider(TencentProvider),
                self._build_provider(SinaProvider),
                self._build_provider(AkShareProvider),
            ]
        if daily_bar_providers is None:
            daily_bar_providers = (
                list(bar_providers)
                if bar_providers is not None
                else [
                    self._build_provider(EastmoneyProvider),
                    self._build_provider(TencentProvider),
                    self._build_provider(SinaProvider),
                    self._build_provider(BaostockProvider),
                    self._build_provider(AkShareProvider),
                ]
            )
        if minute_bar_providers is None:
            minute_bar_providers = (
                list(bar_providers)
                if bar_providers is not None
                else [
                    self._build_provider(TencentProvider),
                    self._build_provider(SinaProvider),
                    self._build_provider(EastmoneyProvider),
                    self._build_provider(BaostockProvider),
                ]
            )
        if news_providers is None:
            news_providers = [
                self._build_provider(EastmoneyProvider),
                self._build_provider(AkShareNewsProvider),
            ]
        if report_providers is None:
            report_providers = [
                self._build_provider(EastmoneyProvider),
                self._build_provider(AkShareReportProvider),
            ]
        if instrument_providers is None:
            instrument_providers = [
                self._build_provider(AkShareInstrumentProvider),
                self._build_provider(TencentInstrumentProvider),
            ]
        if calendar_providers is None:
            calendar_providers = [self._build_provider(AkShareCalendarProvider)]

        self.quote_providers = list(quote_providers)
        self.daily_bar_providers = list(daily_bar_providers)
        self.minute_bar_providers = list(minute_bar_providers)
        self.news_providers = list(news_providers)
        self.report_providers = list(report_providers)
        self.instrument_providers = list(instrument_providers)
        self.calendar_providers = list(calendar_providers)

    # -- construction helpers --------------------------------------------

    def _build_provider(self, provider_cls: type) -> Any:
        cached = self._provider_cache.get(provider_cls)
        if cached is not None:
            return cached
        if issubclass(provider_cls, HttpProviderBase):
            provider = provider_cls(
                connect_timeout=self.settings.market_http_connect_timeout_seconds,
                read_timeout=self.settings.market_http_read_timeout_seconds,
                token_bucket=self._default_bucket(),
                circuit_breaker=self._breaker(provider_cls.name),
            )
        else:
            provider = provider_cls()
        self._provider_cache[provider_cls] = provider
        self._owned_providers.append(provider)
        return provider

    def _default_bucket(self) -> TokenBucket:
        if self._bucket is None:
            self._bucket = TokenBucket(self.settings.market_rate_limit_per_second)
        return self._bucket

    def _breaker(self, name: str) -> CircuitBreaker:
        breaker = self._breakers.get(name)
        if breaker is None:
            breaker = CircuitBreaker(
                self.settings.market_circuit_failures,
                self.settings.market_circuit_cooldown_seconds,
            )
            self._breakers[name] = breaker
        return breaker

    def _bar_chain(self, interval: str) -> list:
        if interval in MINUTE_INTERVALS:
            return self.minute_bar_providers
        return self.daily_bar_providers

    # -- clock / helpers --------------------------------------------------

    def _now(self) -> datetime:
        moment = self._now_fn()
        if not isinstance(moment, datetime):  # pragma: no cover - defensive
            moment = datetime.now(SHANGHAI)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=SHANGHAI)
        return moment.astimezone(SHANGHAI)

    def _provider_name(self, provider: Any) -> str:
        return getattr(provider, "name", None) or type(provider).__name__.lower()

    def _ingest_documents(self, kind: str, rows: list[Any]) -> None:
        """把刚抓取到的资讯/研报交给 RAG；失败只记录日志，不影响数据返回。"""
        if self._document_ingestor is None or not rows:
            return
        try:
            self._document_ingestor(kind, rows)
        except Exception:  # pragma: no cover - 入库失败不影响主流程
            logger.warning("rag ingestion failed for %s", kind, exc_info=True)

    @staticmethod
    def _provider_priority(provider: Any) -> int:
        return int(getattr(provider, "priority", 0) or 0)

    def _error_entry(self, provider: Any, exc: Exception) -> tuple[str, str, str]:
        name = self._provider_name(provider)
        if isinstance(exc, ProviderError):
            return (name, exc.code or "provider_error", exc.message)
        return (name, "provider_error", f"{type(exc).__name__}: {exc}")

    def _tool_error(self, errors: list[tuple[str, str, str]]) -> ToolError:
        if not errors:
            return ToolError(code="provider_unavailable", message="no providers available")
        code = errors[-1][1]
        parts: list[str] = []
        for name, error_code, detail in errors:
            label = name or "unknown"
            if error_code == "provider_error" and detail:
                parts.append(f"{label}: provider_error ({detail})")
            else:
                parts.append(f"{label}: {error_code}")
        return ToolError(
            code=code,
            message="; ".join(parts),
            retryable=code in _RETRYABLE_CODES,
            provider=errors[-1][0] or None,
        )

    def _is_trading_session(self, moment: datetime) -> bool:
        if moment.weekday() >= 5:
            return False
        try:
            rows = self.store.get_trade_days(moment.date(), moment.date())
        except Exception:
            rows = []
        if rows and not rows[0].is_open:
            return False
        clock = (moment.hour, moment.minute)
        return (
            _MORNING_OPEN <= clock <= _MORNING_CLOSE
            or _AFTERNOON_OPEN <= clock <= _AFTERNOON_CLOSE
        )

    def _quote_ttl(self, moment: datetime) -> float:
        if self._is_trading_session(moment):
            return float(self.settings.market_quote_ttl_seconds)
        return float(self.settings.market_offhours_quote_ttl_seconds)

    @staticmethod
    def _last_weekday(day: date) -> date:
        cursor = day
        while cursor.weekday() >= 5:
            cursor -= timedelta(days=1)
        return cursor

    # -- quote ------------------------------------------------------------

    @staticmethod
    def _valid_quote(snapshot: QuoteSnapshot) -> bool:
        return isinstance(snapshot.price, (int, float)) and math.isfinite(
            snapshot.price
        ) and snapshot.price > 0

    def _quote_stale(
        self, ts: datetime | date | None, now: datetime, *, fallback: bool
    ) -> bool:
        if fallback:
            return True
        if ts is None:
            return True
        ts_date = ts.date() if isinstance(ts, datetime) else ts
        if not self._is_trading_session(now) and ts_date < now.date():
            return True
        return False

    def _quote_from_snapshot(self, snapshot: QuoteSnapshot, now: datetime) -> Quote:
        return Quote(
            symbol=snapshot.symbol,
            price=snapshot.price,
            currency="CNY",
            as_of=snapshot.ts,
            prev_close=snapshot.prev_close,
            open=snapshot.open,
            high=snapshot.high,
            low=snapshot.low,
            volume=snapshot.volume,
            amount=snapshot.amount,
            pct_chg=snapshot.pct_chg,
            source=snapshot.source,
            is_stale=self._quote_stale(snapshot.ts, now, fallback=False),
        )

    def _quote_from_row(self, row: QuoteRow) -> Quote:
        return Quote(
            symbol=row.symbol,
            price=row.price,
            currency="CNY",
            as_of=row.ts or row.fetched_at,
            prev_close=row.prev_close,
            open=row.open,
            high=row.high,
            low=row.low,
            volume=row.volume,
            amount=row.amount,
            pct_chg=row.pct_chg,
            source=row.source,
            is_stale=True,
        )

    def get_quote(self, symbol: str, refresh: bool = False) -> Quote:
        try:
            parsed = parse_symbol(symbol)
        except (ValueError, TypeError) as exc:
            return Quote(
                symbol=str(symbol),
                currency="CNY",
                error=ToolError(code="invalid_symbol", message=str(exc) or "invalid symbol"),
            )

        cache_key = f"quote:{parsed.symbol}"
        if not refresh:
            cached = self._quote_cache.get(cache_key)
            if cached is not _MISSING:
                return cached

        with self._locks.lock(cache_key):
            if not refresh:
                cached = self._quote_cache.get(cache_key)
                if cached is not _MISSING:
                    return cached

            now = self._now()
            errors: list[tuple[str, str, str]] = []
            for provider in self.quote_providers:
                try:
                    snapshots = provider.get_quotes([parsed]) or []
                except Exception as exc:
                    errors.append(self._error_entry(provider, exc))
                    continue
                snapshot = next(
                    (item for item in snapshots if item.symbol == parsed.symbol), None
                )
                if snapshot is None or not self._valid_quote(snapshot):
                    errors.append(
                        (
                            self._provider_name(provider),
                            "no_data",
                            "provider returned no usable quote",
                        )
                    )
                    continue

                quote = self._quote_from_snapshot(snapshot, now)
                try:
                    self.store.upsert_quotes(
                        [self._quote_row(snapshot, provider, now)]
                    )
                except Exception:  # pragma: no cover - storage must not break reads
                    pass
                self._quote_cache.set(cache_key, quote, self._quote_ttl(now))
                return quote

            local = self._local_quote(parsed.symbol)
            if local is not None and local.price is not None:
                return self._quote_from_row(local)
            return Quote(
                symbol=parsed.symbol,
                currency="CNY",
                error=self._tool_error(errors),
            )

    def _quote_row(
        self, snapshot: QuoteSnapshot, provider: Any, now: datetime
    ) -> QuoteRow:
        return QuoteRow(
            symbol=snapshot.symbol,
            price=snapshot.price,
            prev_close=snapshot.prev_close,
            open=snapshot.open,
            high=snapshot.high,
            low=snapshot.low,
            volume=snapshot.volume,
            amount=snapshot.amount,
            pct_chg=snapshot.pct_chg,
            ts=snapshot.ts,
            source=snapshot.source or self._provider_name(provider),
            source_priority=self._provider_priority(provider),
            fetched_at=now,
        )

    def _local_quote(self, symbol: str) -> QuoteRow | None:
        try:
            return self.store.get_quote(symbol)
        except Exception:
            return None

    # -- history ----------------------------------------------------------

    def _validate_span(self, query: HistoryQuery) -> ToolError | None:
        if query.start is None or query.end is None:
            return None
        if query.start > query.end:
            return ToolError(code="invalid_range", message="start must not be after end")
        limits = {
            "1m": self.settings.market_max_1m_span_days,
            "5m": self.settings.market_max_5m_span_days,
            "30m": self.settings.market_max_30m_span_days,
        }
        limit = limits.get(query.interval)
        if limit is not None and (query.end - query.start).days > limit:
            return ToolError(
                code="range_too_large",
                message=(
                    f"{query.interval} span {(query.end - query.start).days} days "
                    f"exceeds the {limit}-day limit"
                ),
            )
        return None

    @staticmethod
    def _valid_bar(snapshot: BarSnapshot) -> bool:
        values = (snapshot.open, snapshot.high, snapshot.low, snapshot.close)
        if any(
            not isinstance(value, (int, float)) or not math.isfinite(value)
            for value in values
        ):
            return False
        if any(value <= 0 for value in values):
            return False
        if snapshot.high < max(snapshot.open, snapshot.close):
            return False
        if snapshot.low > min(snapshot.open, snapshot.close):
            return False
        if snapshot.high < snapshot.low:
            return False
        volume = snapshot.volume
        if not isinstance(volume, (int, float)) or volume < 0:
            return False
        return True

    def _needs_fetch(
        self, query: HistoryQuery, local: list[BarRow], now: datetime
    ) -> bool:
        if query.refresh or not local:
            return True
        ttl = timedelta(seconds=float(self.settings.market_history_ttl_seconds))
        latest_fetch = max(
            (_as_aware(row.fetched_at) for row in local if row.fetched_at is not None),
            default=None,
        )
        if latest_fetch is None or latest_fetch < now - ttl:
            return True
        if query.interval in MINUTE_INTERVALS:
            latest_bar = max(local, key=lambda row: _as_aware(row.ts))
            if _as_aware(latest_bar.ts) < now - timedelta(seconds=60):
                return True
        if query.start is not None and local[0].trade_date > query.start:
            return True
        if query.interval in DAILY_INTERVALS:
            if local[-1].trade_date < self._last_weekday(now.date()):
                return True
        return False

    def get_history(self, query: HistoryQuery) -> HistoryResult:
        try:
            parsed = parse_symbol(query.symbol)
        except (ValueError, TypeError) as exc:
            return HistoryResult(
                symbol=query.symbol,
                interval=query.interval,
                adjust=query.adjust,
                error=ToolError(code="invalid_symbol", message=str(exc) or "invalid symbol"),
            )

        self._maybe_cleanup()

        span_error = self._validate_span(query)
        if span_error is not None:
            return HistoryResult(
                symbol=parsed.symbol,
                interval=query.interval,
                adjust=query.adjust,
                error=span_error,
            )

        mem_key = (
            f"bars:{parsed.symbol}:{query.interval}:{query.adjust}:"
            f"{query.start}:{query.end}:{query.limit}"
        )
        if not query.refresh:
            cached = self._history_cache.get(mem_key)
            if cached is not _MISSING:
                return cached.model_copy(update={"cache_hit": True})

        lock_key = f"bars:{parsed.symbol}:{query.interval}:{query.adjust}"
        with self._locks.lock(lock_key):
            if not query.refresh:
                cached = self._history_cache.get(mem_key)
                if cached is not _MISSING:
                    return cached.model_copy(update={"cache_hit": True})

            now = self._now()
            local = self._local_bars(parsed.symbol, query)
            if not self._needs_fetch(query, local, now):
                result = self._history_from_rows(
                    parsed.symbol,
                    query,
                    local,
                    source=local[-1].source if local else None,
                    cache_hit=True,
                    is_stale=False,
                    warnings=[],
                )
                self._history_cache.set(
                    mem_key, result, self.settings.market_history_ttl_seconds
                )
                return result

            errors: list[tuple[str, str, str]] = []
            fetched_rows, source, warnings, invalid = self._fetch_bars(
                parsed, query, now, errors
            )
            if fetched_rows:
                stored = self._local_bars(parsed.symbol, query)
                result = self._history_from_rows(
                    parsed.symbol,
                    query,
                    stored or fetched_rows,
                    source=source,
                    cache_hit=False,
                    is_stale=False,
                    warnings=warnings,
                )
                self._history_cache.set(
                    mem_key, result, self.settings.market_history_ttl_seconds
                )
                return result

            local = self._local_bars(parsed.symbol, query)
            if local:
                result = self._history_from_rows(
                    parsed.symbol,
                    query,
                    local,
                    source="cache",
                    cache_hit=True,
                    is_stale=True,
                    warnings=["provider_unavailable_using_cache"],
                )
                return result

            if invalid and not errors:
                errors.append(("", "data_error", "provider returned only invalid bars"))
            return HistoryResult(
                symbol=parsed.symbol,
                interval=query.interval,
                adjust=query.adjust,
                error=self._tool_error(errors),
            )

    def _local_bars(self, symbol: str, query: HistoryQuery) -> list[BarRow]:
        try:
            return self.store.get_bars(
                symbol,
                query.interval,
                query.adjust,
                query.start,
                query.end,
                query.limit,
            )
        except Exception:
            return []

    def _fetch_bars(
        self,
        parsed: CanonicalSymbol,
        query: HistoryQuery,
        now: datetime,
        errors: list[tuple[str, str, str]],
    ) -> tuple[list[BarRow], str | None, list[str], int]:
        warnings: list[str] = []
        invalid_total = 0
        for provider in self._bar_chain(query.interval):
            try:
                snapshots = provider.get_bars(
                    parsed,
                    query.interval,
                    query.start,
                    query.end,
                    limit=max(int(query.limit), 800),
                    adjust=query.adjust,
                ) or []
            except Exception as exc:
                errors.append(self._error_entry(provider, exc))
                continue

            rows: list[BarRow] = []
            for snapshot in snapshots:
                if not self._valid_bar(snapshot):
                    invalid_total += 1
                    continue
                rows.append(self._bar_row(snapshot, provider, now))
            if not rows:
                errors.append(
                    (
                        self._provider_name(provider),
                        "no_data",
                        "provider returned no usable bars",
                    )
                )
                continue

            try:
                self.store.upsert_bars(rows)
            except Exception:  # pragma: no cover - storage must not break reads
                pass
            name = self._provider_name(provider)
            self._record_sync_success(parsed.symbol, query, rows, name, now)
            if invalid_total:
                warnings.append("invalid_bars_dropped")
            return rows, name, warnings, invalid_total

        if errors:
            self._record_sync_error(parsed.symbol, query, errors)
        return [], None, warnings, invalid_total

    def _bar_row(
        self, snapshot: BarSnapshot, provider: Any, now: datetime
    ) -> BarRow:
        return BarRow(
            symbol=snapshot.symbol,
            interval=snapshot.interval,
            adjust=snapshot.adjust,
            ts=snapshot.ts,
            trade_date=snapshot.trade_date,
            open=snapshot.open,
            high=snapshot.high,
            low=snapshot.low,
            close=snapshot.close,
            volume=int(snapshot.volume),
            amount=snapshot.amount,
            source=snapshot.source or self._provider_name(provider),
            source_priority=self._provider_priority(provider),
            fetched_at=now,
        )

    def _record_sync_success(
        self,
        symbol: str,
        query: HistoryQuery,
        rows: list[BarRow],
        provider: str,
        now: datetime,
    ) -> None:
        try:
            latest = max(rows, key=lambda row: _as_aware(row.ts))
            self.store.set_sync_state(
                SyncStateRow(
                    symbol=symbol,
                    interval=query.interval,
                    adjust=query.adjust,
                    last_ts=latest.ts,
                    last_success_at=now,
                    last_error=None,
                    provider=provider,
                )
            )
        except Exception:  # pragma: no cover - sync state is best-effort
            pass

    def _record_sync_error(
        self, symbol: str, query: HistoryQuery, errors: list[tuple[str, str, str]]
    ) -> None:
        try:
            _, code, _ = errors[-1]
            self.store.set_sync_error(
                symbol,
                query.interval,
                query.adjust,
                code,
                provider=errors[-1][0] or None,
            )
        except Exception:  # pragma: no cover - sync state is best-effort
            pass

    def _history_from_rows(
        self,
        symbol: str,
        query: HistoryQuery,
        rows: list[BarRow],
        *,
        source: str | None,
        cache_hit: bool,
        is_stale: bool,
        warnings: list[str],
    ) -> HistoryResult:
        ordered = sorted(rows, key=lambda row: _as_aware(row.ts))
        if query.start is not None:
            ordered = [row for row in ordered if row.trade_date >= query.start]
        if query.end is not None:
            ordered = [row for row in ordered if row.trade_date <= query.end]

        truncated = bool(
            query.start is not None and ordered and ordered[0].trade_date > query.start
        )
        result_warnings = list(warnings)
        if truncated and "data_truncated" not in result_warnings:
            result_warnings.append("data_truncated")

        ordered = ordered[-query.limit :]
        bars = [
            Bar(
                date=row.trade_date,
                open=row.open,
                high=row.high,
                low=row.low,
                close=row.close,
                volume=row.volume,
                ts=row.ts,
                amount=row.amount,
            )
            for row in ordered
        ]
        fetched_at = max(
            (_as_aware(row.fetched_at) for row in ordered), default=None
        )
        return HistoryResult(
            symbol=symbol,
            bars=bars,
            interval=query.interval,
            adjust=query.adjust,
            source=source,
            fetched_at=fetched_at,
            cache_hit=cache_hit,
            is_stale=is_stale,
            warnings=result_warnings,
        )

    # -- news -------------------------------------------------------------

    def _news_items(self, rows: list[NewsRow], limit: int) -> list[NewsItem]:
        return [
            NewsItem(
                id=row.id,
                title=row.title,
                summary=row.summary,
                url=row.url,
                source=row.source,
                published_at=row.published_at,
                symbol=row.symbol,
            )
            for row in rows[:limit]
        ]

    def _local_news(
        self,
        symbol: CanonicalSymbol | None,
        keyword: str | None,
        query: NewsQuery,
    ) -> list[NewsRow]:
        try:
            return self.store.query_news(
                symbol=symbol.symbol if symbol else None,
                keyword=keyword,
                since=query.since,
                limit=query.limit,
            )
        except Exception:
            return []

    def _news_is_fresh(self, rows: list[NewsRow], now: datetime) -> tuple[bool, datetime | None]:
        if not rows:
            return False, None
        newest = max(
            (_as_aware(row.fetched_at) for row in rows if row.fetched_at is not None),
            default=None,
        )
        if newest is None:
            return False, None
        ttl = timedelta(seconds=float(self.settings.market_news_ttl_seconds))
        return newest >= now - ttl, newest

    def get_news(self, query: NewsQuery) -> NewsResult:
        symbol_obj: CanonicalSymbol | None = None
        if query.symbol:
            try:
                symbol_obj = parse_symbol(query.symbol)
            except (ValueError, TypeError) as exc:
                return NewsResult(
                    error=ToolError(
                        code="invalid_symbol", message=str(exc) or "invalid symbol"
                    )
                )

        local_keyword = (query.query or "").strip() or None
        # When no explicit keyword is supplied, fall back to the code for the
        # provider search while still looking up local rows by symbol only.
        provider_keyword = local_keyword or (
            symbol_obj.code if symbol_obj else None
        )
        now = self._now()
        cache_key = (
            f"news:{symbol_obj.symbol if symbol_obj else ''}:{local_keyword}:"
            f"{query.since}:{query.limit}"
        )

        local = self._local_news(symbol_obj, local_keyword, query)
        fresh, newest = self._news_is_fresh(local, now)
        if fresh:
            return NewsResult(
                items=self._news_items(local, query.limit),
                source="cache",
                fetched_at=newest,
                cache_hit=True,
            )

        with self._locks.lock(cache_key):
            local = self._local_news(symbol_obj, local_keyword, query)
            fresh, newest = self._news_is_fresh(local, now)
            if fresh:
                return NewsResult(
                    items=self._news_items(local, query.limit),
                    source="cache",
                    fetched_at=newest,
                    cache_hit=True,
                )

            errors: list[tuple[str, str, str]] = []
            for provider in self.news_providers:
                try:
                    snapshots = provider.search_news(
                        symbol_obj,
                        provider_keyword,
                        limit=query.limit,
                        since=query.since,
                    ) or []
                except Exception as exc:
                    errors.append(self._error_entry(provider, exc))
                    continue
                rows = self._news_rows(snapshots, symbol_obj, now)
                if not rows:
                    errors.append(
                        (
                            self._provider_name(provider),
                            "no_data",
                            "provider returned no usable news",
                        )
                    )
                    continue
                try:
                    self.store.upsert_news(rows)
                except Exception:  # pragma: no cover
                    pass
                self._ingest_documents("news", rows)
                stored = self._local_news(symbol_obj, local_keyword, query)
                source = self._provider_name(provider)
                items = self._news_items(stored or rows, query.limit)
                return NewsResult(items=items, source=source, fetched_at=now)

            if local:
                return NewsResult(
                    items=self._news_items(local, query.limit),
                    source="cache",
                    fetched_at=newest,
                    cache_hit=True,
                )
            return NewsResult(error=self._tool_error(errors))

    def _news_rows(
        self,
        snapshots: list[NewsSnapshot],
        symbol: CanonicalSymbol | None,
        now: datetime,
    ) -> list[NewsRow]:
        deduped: dict[str, NewsRow] = {}
        for snapshot in snapshots:
            title = (snapshot.title or "").strip()
            if not title:
                continue
            news_id = snapshot.id or _stable_id(
                "news-", title, snapshot.url, snapshot.published_at
            )
            deduped.setdefault(
                news_id,
                NewsRow(
                    id=news_id,
                    symbol=snapshot.symbol or (symbol.symbol if symbol else None),
                    title=title,
                    summary=(
                        snapshot.summary[:2000] if snapshot.summary else None
                    ),
                    url=snapshot.url,
                    source=snapshot.source or "unknown",
                    published_at=snapshot.published_at,
                    fetched_at=now,
                ),
            )
        return list(deduped.values())

    # -- reports ----------------------------------------------------------

    def _report_items(self, rows: list[ReportRow], limit: int) -> list[ReportItem]:
        return [
            ReportItem(
                id=row.id,
                symbol=row.symbol,
                title=row.title,
                org=row.org,
                rating=row.rating,
                publish_date=row.publish_date,
                eps_forecast=row.eps_forecast,
                pe_forecast=row.pe_forecast,
                url=row.url,
            )
            for row in rows[:limit]
        ]

    def _local_reports(self, symbol: str, query: ReportQuery) -> list[ReportRow]:
        try:
            return self.store.query_reports(
                symbol, since=query.since, limit=query.limit
            )
        except Exception:
            return []

    def _reports_fresh(
        self, rows: list[ReportRow], now: datetime
    ) -> tuple[bool, datetime | None]:
        if not rows:
            return False, None
        newest = max(
            (_as_aware(row.fetched_at) for row in rows if row.fetched_at is not None),
            default=None,
        )
        if newest is None:
            return False, None
        ttl = timedelta(seconds=float(self.settings.market_report_ttl_seconds))
        return newest >= now - ttl, newest

    def search_reports(self, query: ReportQuery) -> ReportResult:
        try:
            parsed = parse_symbol(query.symbol)
        except (ValueError, TypeError) as exc:
            return ReportResult(
                error=ToolError(
                    code="invalid_symbol", message=str(exc) or "invalid symbol"
                )
            )

        now = self._now()
        cache_key = f"reports:{parsed.symbol}:{query.since}:{query.limit}"

        local = self._local_reports(parsed.symbol, query)
        fresh, newest = self._reports_fresh(local, now)
        if fresh:
            return ReportResult(
                items=self._report_items(local, query.limit),
                source="cache",
                fetched_at=newest,
                cache_hit=True,
            )

        with self._locks.lock(cache_key):
            local = self._local_reports(parsed.symbol, query)
            fresh, newest = self._reports_fresh(local, now)
            if fresh:
                return ReportResult(
                    items=self._report_items(local, query.limit),
                    source="cache",
                    fetched_at=newest,
                    cache_hit=True,
                )

            errors: list[tuple[str, str, str]] = []
            for provider in self.report_providers:
                try:
                    snapshots = provider.get_reports(
                        parsed, limit=query.limit, since=query.since
                    ) or []
                except Exception as exc:
                    errors.append(self._error_entry(provider, exc))
                    continue
                rows = self._report_rows(snapshots, now)
                if not rows:
                    errors.append(
                        (
                            self._provider_name(provider),
                            "no_data",
                            "provider returned no usable reports",
                        )
                    )
                    continue
                try:
                    self.store.upsert_reports(rows)
                except Exception:  # pragma: no cover
                    pass
                self._ingest_documents("reports", rows)
                stored = self._local_reports(parsed.symbol, query)
                return ReportResult(
                    items=self._report_items(stored or rows, query.limit),
                    source=self._provider_name(provider),
                    fetched_at=now,
                )

            if local:
                return ReportResult(
                    items=self._report_items(local, query.limit),
                    source="cache",
                    fetched_at=newest,
                    cache_hit=True,
                )
            return ReportResult(error=self._tool_error(errors))

    def _report_rows(
        self, snapshots: list[ReportSnapshot], now: datetime
    ) -> list[ReportRow]:
        deduped: dict[str, ReportRow] = {}
        for snapshot in snapshots:
            title = (snapshot.title or "").strip()
            if not title:
                continue
            report_id = snapshot.id or _stable_id(
                "report-", title, snapshot.publish_date, snapshot.org
            )
            deduped.setdefault(
                report_id,
                ReportRow(
                    id=report_id,
                    symbol=snapshot.symbol,
                    title=title,
                    org=snapshot.org,
                    rating=snapshot.rating,
                    publish_date=snapshot.publish_date,
                    eps_forecast=snapshot.eps_forecast,
                    pe_forecast=snapshot.pe_forecast,
                    url=snapshot.url,
                    source=snapshot.source or "unknown",
                    fetched_at=now,
                ),
            )
        return list(deduped.values())

    # -- instruments ------------------------------------------------------

    def _instrument_items(
        self, rows: list[InstrumentRow], now: datetime
    ) -> list[InstrumentInfo]:
        return [
            InstrumentInfo(
                symbol=row.symbol,
                code=row.code,
                name=row.name,
                exchange=row.exchange,
                board=row.board,
                status=row.status,
                updated_at=now,
            )
            for row in rows
        ]

    def _local_instruments(self, term: str, limit: int) -> list[InstrumentRow]:
        try:
            return self.store.search_instruments(term, limit)
        except Exception:
            return []

    @staticmethod
    def _instrument_complete(rows: list[InstrumentRow], term: str, limit: int) -> bool:
        if not rows:
            return False
        if len(rows) >= limit:
            return True
        upper = term.upper()
        return any(
            row.code == term or (row.symbol or "").upper() == upper for row in rows
        )

    def search_instruments(self, query: InstrumentQuery) -> InstrumentResult:
        term = (query.query or "").strip()
        if not term:
            return InstrumentResult(
                error=ToolError(code="invalid_query", message="query must not be empty")
            )

        now = self._now()
        local = self._local_instruments(term, query.limit)
        if self._instrument_complete(local, term, query.limit):
            return InstrumentResult(
                items=self._instrument_items(local, now),
                source="cache",
                cache_hit=True,
            )

        cache_key = f"instruments:{term}:{query.limit}"
        with self._locks.lock(cache_key):
            local = self._local_instruments(term, query.limit)
            if self._instrument_complete(local, term, query.limit):
                return InstrumentResult(
                    items=self._instrument_items(local, now),
                    source="cache",
                    cache_hit=True,
                )

            errors: list[tuple[str, str, str]] = []
            for provider in self.instrument_providers:
                try:
                    snapshots = provider.search_instruments(term, query.limit) or []
                except Exception as exc:
                    errors.append(self._error_entry(provider, exc))
                    continue
                rows = self._instrument_rows(snapshots, now)
                if not rows:
                    errors.append(
                        (
                            self._provider_name(provider),
                            "no_data",
                            "provider returned no usable instruments",
                        )
                    )
                    continue
                try:
                    self.store.upsert_instruments(rows)
                except Exception:  # pragma: no cover
                    pass
                stored = self._local_instruments(term, query.limit)
                return InstrumentResult(
                    items=self._instrument_items(stored or rows, now),
                    source=self._provider_name(provider),
                )

            if local:
                return InstrumentResult(
                    items=self._instrument_items(local, now),
                    source="cache",
                    cache_hit=True,
                )
            return InstrumentResult(error=self._tool_error(errors))

    def _instrument_rows(
        self, snapshots: list[InstrumentSnapshot], now: datetime
    ) -> list[InstrumentRow]:
        deduped: dict[str, InstrumentRow] = {}
        for snapshot in snapshots:
            symbol = snapshot.symbol or (
                f"{snapshot.code}.{snapshot.exchange}" if snapshot.code else ""
            )
            if not symbol or not snapshot.name:
                continue
            deduped.setdefault(
                symbol,
                InstrumentRow(
                    symbol=symbol,
                    code=snapshot.code,
                    exchange=snapshot.exchange,
                    name=snapshot.name,
                    board=snapshot.board,
                    status=snapshot.status,
                    updated_at=now,
                ),
            )
        return list(deduped.values())

    # -- trading calendar -------------------------------------------------

    def _local_trade_days(self, start: date, end: date) -> list[TradeDayRow]:
        try:
            return self.store.get_trade_days(start, end)
        except Exception:
            return []

    def get_trading_calendar(self, query: CalendarQuery) -> CalendarResult:
        now = self._now()
        start = query.start or (now.date() - timedelta(days=30))
        end = query.end or (now.date() + timedelta(days=30))
        if start > end:
            return CalendarResult(
                error=ToolError(code="invalid_range", message="start must not be after end")
            )

        expected = (end - start).days + 1
        ttl = timedelta(seconds=float(self.settings.market_calendar_ttl_seconds))

        def covered(rows: list[TradeDayRow]) -> bool:
            return bool(
                rows
                and rows[0].trade_date <= start
                and rows[-1].trade_date >= end
                and len(rows) >= expected
            )

        def stale() -> bool:
            return self._calendar_fetched_at is not None and (
                now - self._calendar_fetched_at >= ttl
            )

        cache_key = f"calendar:{start}:{end}"
        with self._locks.lock(cache_key):
            local = self._local_trade_days(start, end)
            if covered(local) and not stale():
                return CalendarResult(
                    days=self._trade_days(local),
                    source="cache",
                    fetched_at=self._calendar_fetched_at or now,
                    cache_hit=True,
                )

            errors: list[tuple[str, str, str]] = []
            for provider in self.calendar_providers:
                try:
                    snapshots = provider.get_trade_days(start, end) or []
                except Exception as exc:
                    errors.append(self._error_entry(provider, exc))
                    continue
                rows = self._calendar_rows(snapshots, start, end)
                if not rows:
                    errors.append(
                        (
                            self._provider_name(provider),
                            "no_data",
                            "provider returned no trade calendar",
                        )
                    )
                    continue
                try:
                    self.store.upsert_trade_days(rows)
                except Exception:  # pragma: no cover
                    pass
                self._calendar_fetched_at = now
                stored = self._local_trade_days(start, end)
                return CalendarResult(
                    days=self._trade_days(stored or rows),
                    source=self._provider_name(provider),
                    fetched_at=now,
                )

            if local:
                return CalendarResult(
                    days=self._trade_days(local),
                    source="cache",
                    fetched_at=self._calendar_fetched_at or now,
                    cache_hit=True,
                )
            return CalendarResult(error=self._tool_error(errors))

    def _calendar_rows(
        self, snapshots: list[TradeDaySnapshot], start: date, end: date
    ) -> list[TradeDayRow]:
        open_map = {
            snapshot.trade_date: snapshot.is_open
            for snapshot in snapshots
            if start <= snapshot.trade_date <= end
        }
        if not open_map:
            return []
        rows: list[TradeDayRow] = []
        cursor = start
        while cursor <= end:
            rows.append(
                TradeDayRow(trade_date=cursor, is_open=open_map.get(cursor, False))
            )
            cursor += timedelta(days=1)
        return rows

    def _trade_days(self, rows: list[TradeDayRow]) -> list[TradeDay]:
        return [TradeDay(date=row.trade_date, is_open=row.is_open) for row in rows]

    # -- retention --------------------------------------------------------

    def _maybe_cleanup(self) -> None:
        with self._cleanup_lock:
            today = self._now().date()
            if self._cleanup_date == today:
                return
            self._cleanup_date = today
            try:
                self.store.cleanup(
                    retention_1m_days=self.settings.market_retention_1m_days,
                    retention_5m_days=self.settings.market_retention_5m_days,
                    retention_30m_days=self.settings.market_retention_30m_days,
                    retention_news_days=self.settings.market_retention_news_days,
                    retention_reports_days=self.settings.market_retention_reports_days,
                    now=self._now(),
                )
            except Exception:  # pragma: no cover - cleanup must never break reads
                pass

    # -- lifecycle --------------------------------------------------------

    def close(self) -> None:
        for provider in self._owned_providers:
            close = getattr(provider, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:  # pragma: no cover - best-effort shutdown
                    pass
        self._owned_providers = []
        self._provider_cache = {}
        self._quote_cache.clear()
        self._history_cache.clear()
        if self._owns_store:
            try:
                self.store.close()
            except Exception:  # pragma: no cover - best-effort shutdown
                pass


_service_lock = threading.Lock()
_market_service: MarketDataService | None = None


def get_market_service() -> MarketDataService:
    """Return the process-wide service singleton, creating it on first use."""
    global _market_service
    with _service_lock:
        if _market_service is None:
            # 局部导入避免数据层与 RAG 服务在模块加载期互相依赖。
            from src.app.services.rag_pipeline import ingest_documents

            _market_service = MarketDataService(document_ingestor=ingest_documents)
        return _market_service


def reset_market_service() -> None:
    """Close and drop the singleton (used by tests and offline evaluation)."""
    global _market_service
    with _service_lock:
        service = _market_service
        _market_service = None
    if service is not None:
        service.close()
