"""SQLite-backed local cache for market data.

The database is separate from the business store. Timestamps are persisted as
ISO-8601 strings (``datetime.isoformat()``) and parsed back with
``datetime.fromisoformat``; all callers must use a single timezone convention so
that lexical comparisons in SQLite stay correct.
"""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Iterable, Iterator, Sequence

SCHEMA_FILE = Path(__file__).resolve().parent.parent / "persistence" / "market_tables.sql"

_BAR_COLUMNS = (
    "symbol, interval, adjust, ts, trade_date, open, high, low, close, "
    "volume, amount, source, source_priority, fetched_at"
)
_QUOTE_COLUMNS = (
    "symbol, price, prev_close, open, high, low, volume, amount, pct_chg, "
    "ts, source, source_priority, fetched_at"
)
_INSTRUMENT_COLUMNS = "symbol, code, exchange, name, board, status, updated_at"
_NEWS_COLUMNS = (
    "id, symbol, title, summary, url, source, published_at, fetched_at"
)
_REPORT_COLUMNS = (
    "id, symbol, title, org, rating, publish_date, eps_forecast, pe_forecast, "
    "url, source, fetched_at"
)
_SYNC_COLUMNS = (
    "symbol, interval, adjust, last_ts, last_success_at, last_error, provider"
)


@dataclass(frozen=True)
class BarRow:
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
    fetched_at: datetime


@dataclass(frozen=True)
class QuoteRow:
    symbol: str
    price: float | None
    prev_close: float | None
    open: float | None
    high: float | None
    low: float | None
    volume: int | None
    amount: float | None
    pct_chg: float | None
    ts: datetime | None
    source: str | None
    source_priority: int
    fetched_at: datetime


@dataclass(frozen=True)
class InstrumentRow:
    symbol: str
    code: str
    exchange: str
    name: str
    board: str | None
    status: str | None
    updated_at: datetime


@dataclass(frozen=True)
class TradeDayRow:
    trade_date: date
    is_open: bool


@dataclass(frozen=True)
class NewsRow:
    id: str
    symbol: str | None
    title: str
    summary: str | None
    url: str | None
    source: str
    published_at: datetime | None
    fetched_at: datetime


@dataclass(frozen=True)
class ReportRow:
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
    fetched_at: datetime


@dataclass(frozen=True)
class SyncStateRow:
    symbol: str
    interval: str
    adjust: str
    last_ts: datetime | None
    last_success_at: datetime | None
    last_error: str | None
    provider: str | None


def _dt(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _date(value: date | None) -> str | None:
    return value.isoformat() if value is not None else None


def _parse_dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def _parse_date(value: str | None) -> date | None:
    return date.fromisoformat(value) if value else None


def _bar_from_row(row: sqlite3.Row) -> BarRow:
    return BarRow(
        symbol=row["symbol"],
        interval=row["interval"],
        adjust=row["adjust"],
        ts=datetime.fromisoformat(row["ts"]),
        trade_date=date.fromisoformat(row["trade_date"]),
        open=row["open"],
        high=row["high"],
        low=row["low"],
        close=row["close"],
        volume=row["volume"],
        amount=row["amount"],
        source=row["source"],
        source_priority=row["source_priority"],
        fetched_at=datetime.fromisoformat(row["fetched_at"]),
    )


def _quote_from_row(row: sqlite3.Row) -> QuoteRow:
    return QuoteRow(
        symbol=row["symbol"],
        price=row["price"],
        prev_close=row["prev_close"],
        open=row["open"],
        high=row["high"],
        low=row["low"],
        volume=row["volume"],
        amount=row["amount"],
        pct_chg=row["pct_chg"],
        ts=_parse_dt(row["ts"]),
        source=row["source"],
        source_priority=row["source_priority"],
        fetched_at=datetime.fromisoformat(row["fetched_at"]),
    )


def _instrument_from_row(row: sqlite3.Row) -> InstrumentRow:
    return InstrumentRow(
        symbol=row["symbol"],
        code=row["code"],
        exchange=row["exchange"],
        name=row["name"],
        board=row["board"],
        status=row["status"],
        updated_at=datetime.fromisoformat(row["updated_at"]),
    )


def _trade_day_from_row(row: sqlite3.Row) -> TradeDayRow:
    return TradeDayRow(
        trade_date=date.fromisoformat(row["trade_date"]),
        is_open=bool(row["is_open"]),
    )


def _news_from_row(row: sqlite3.Row) -> NewsRow:
    return NewsRow(
        id=row["id"],
        symbol=row["symbol"],
        title=row["title"],
        summary=row["summary"],
        url=row["url"],
        source=row["source"],
        published_at=_parse_dt(row["published_at"]),
        fetched_at=datetime.fromisoformat(row["fetched_at"]),
    )


def _report_from_row(row: sqlite3.Row) -> ReportRow:
    return ReportRow(
        id=row["id"],
        symbol=row["symbol"],
        title=row["title"],
        org=row["org"],
        rating=row["rating"],
        publish_date=_parse_date(row["publish_date"]),
        eps_forecast=row["eps_forecast"],
        pe_forecast=row["pe_forecast"],
        url=row["url"],
        source=row["source"],
        fetched_at=datetime.fromisoformat(row["fetched_at"]),
    )


def _sync_from_row(row: sqlite3.Row) -> SyncStateRow:
    return SyncStateRow(
        symbol=row["symbol"],
        interval=row["interval"],
        adjust=row["adjust"],
        last_ts=_parse_dt(row["last_ts"]),
        last_success_at=_parse_dt(row["last_success_at"]),
        last_error=row["last_error"],
        provider=row["provider"],
    )


class MarketStore:
    """Thread-safe SQLite store for quotes, bars, news, reports and sync state."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.execute("PRAGMA temp_store=MEMORY")
        self._conn.execute("PRAGMA cache_size=-32000")
        self._conn.execute("PRAGMA mmap_size=268435456")

    def init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(SCHEMA_FILE.read_text(encoding="utf-8"))
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def __enter__(self) -> "MarketStore":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            try:
                yield self._conn
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def _fetchall(
        self, sql: str, params: Sequence[object] = ()
    ) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    # -- bars -------------------------------------------------------------

    def upsert_bars(self, rows: Iterable[BarRow], chunk_size: int = 500) -> int:
        """Insert or merge bars; higher source priority wins, ties need newer fetch."""
        sql = (
            f"INSERT INTO bars ({_BAR_COLUMNS}) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(symbol, interval, adjust, ts) DO UPDATE SET "
            "trade_date = excluded.trade_date, "
            "open = excluded.open, high = excluded.high, "
            "low = excluded.low, close = excluded.close, "
            "volume = excluded.volume, amount = excluded.amount, "
            "source = excluded.source, "
            "source_priority = excluded.source_priority, "
            "fetched_at = excluded.fetched_at "
            "WHERE excluded.source_priority >= bars.source_priority "
            "AND excluded.fetched_at > bars.fetched_at"
        )
        params = [
            (
                row.symbol,
                row.interval,
                row.adjust,
                row.ts.isoformat(),
                row.trade_date.isoformat(),
                row.open,
                row.high,
                row.low,
                row.close,
                row.volume,
                row.amount,
                row.source,
                row.source_priority,
                row.fetched_at.isoformat(),
            )
            for row in rows
        ]
        with self._transaction() as conn:
            for start in range(0, len(params), chunk_size):
                conn.executemany(sql, params[start : start + chunk_size])
        return len(params)

    def get_bars(
        self,
        symbol: str,
        interval: str,
        adjust: str,
        start: date | None = None,
        end: date | None = None,
        limit: int | None = None,
    ) -> list[BarRow]:
        """Return bars in ascending timestamp order; ``limit`` keeps the latest N."""
        clauses = ["symbol = ?", "interval = ?", "adjust = ?"]
        params: list[object] = [symbol, interval, adjust]
        if start is not None:
            clauses.append("trade_date >= ?")
            params.append(start.isoformat())
        if end is not None:
            clauses.append("trade_date <= ?")
            params.append(end.isoformat())

        order = "DESC" if limit else "ASC"
        sql = (
            f"SELECT {_BAR_COLUMNS} FROM bars WHERE {' AND '.join(clauses)} "
            f"ORDER BY ts {order}"
        )
        if limit:
            sql += " LIMIT ?"
            params.append(limit)

        rows = [_bar_from_row(row) for row in self._fetchall(sql, params)]
        if limit:
            rows.reverse()
        return rows

    def get_latest_bar(
        self, symbol: str, interval: str, adjust: str
    ) -> BarRow | None:
        rows = self._fetchall(
            f"SELECT {_BAR_COLUMNS} FROM bars "
            "WHERE symbol = ? AND interval = ? AND adjust = ? "
            "ORDER BY ts DESC LIMIT 1",
            (symbol, interval, adjust),
        )
        return _bar_from_row(rows[0]) if rows else None

    # -- quotes -----------------------------------------------------------

    def upsert_quotes(self, rows: Iterable[QuoteRow]) -> int:
        sql = (
            f"INSERT INTO latest_quotes ({_QUOTE_COLUMNS}) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(symbol) DO UPDATE SET "
            "price = excluded.price, prev_close = excluded.prev_close, "
            "open = excluded.open, high = excluded.high, low = excluded.low, "
            "volume = excluded.volume, amount = excluded.amount, "
            "pct_chg = excluded.pct_chg, ts = excluded.ts, "
            "source = excluded.source, "
            "source_priority = excluded.source_priority, "
            "fetched_at = excluded.fetched_at "
            "WHERE excluded.fetched_at > latest_quotes.fetched_at"
        )
        params = [
            (
                row.symbol,
                row.price,
                row.prev_close,
                row.open,
                row.high,
                row.low,
                row.volume,
                row.amount,
                row.pct_chg,
                _dt(row.ts),
                row.source,
                row.source_priority,
                row.fetched_at.isoformat(),
            )
            for row in rows
        ]
        with self._transaction() as conn:
            conn.executemany(sql, params)
        return len(params)

    def get_quote(self, symbol: str) -> QuoteRow | None:
        rows = self._fetchall(
            f"SELECT {_QUOTE_COLUMNS} FROM latest_quotes WHERE symbol = ?",
            (symbol,),
        )
        return _quote_from_row(rows[0]) if rows else None

    # -- instruments ------------------------------------------------------

    def upsert_instruments(self, rows: Iterable[InstrumentRow]) -> int:
        sql = (
            f"INSERT INTO instruments ({_INSTRUMENT_COLUMNS}) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(symbol) DO UPDATE SET "
            "code = excluded.code, exchange = excluded.exchange, "
            "name = excluded.name, board = excluded.board, "
            "status = excluded.status, updated_at = excluded.updated_at"
        )
        params = [
            (
                row.symbol,
                row.code,
                row.exchange,
                row.name,
                row.board,
                row.status,
                row.updated_at.isoformat(),
            )
            for row in rows
        ]
        with self._transaction() as conn:
            conn.executemany(sql, params)
        return len(params)

    def search_instruments(self, query: str, limit: int = 10) -> list[InstrumentRow]:
        """Exact code/symbol first, then name substring, then code substring."""
        raw = query.strip()
        if not raw:
            return []
        rows = self._fetchall(
            f"SELECT {_INSTRUMENT_COLUMNS} FROM instruments "
            "WHERE code = ? OR upper(symbol) = ? OR name LIKE ? OR code LIKE ?",
            (raw, raw.upper(), f"%{raw}%", f"%{raw}%"),
        )

        def rank(row: sqlite3.Row) -> tuple[int, str]:
            name = row["name"] or ""
            code = row["code"] or ""
            if code == raw or (row["symbol"] or "").upper() == raw.upper():
                return (0, name)
            if raw in name:
                return (1, name)
            if raw in code:
                return (2, name)
            return (3, name)

        ordered = sorted(rows, key=rank)
        return [_instrument_from_row(row) for row in ordered[:limit]]

    # -- trading calendar -------------------------------------------------

    def upsert_trade_days(self, rows: Iterable[TradeDayRow]) -> int:
        sql = (
            "INSERT INTO trade_calendar (trade_date, is_open) VALUES (?, ?) "
            "ON CONFLICT(trade_date) DO UPDATE SET is_open = excluded.is_open"
        )
        params = [(row.trade_date.isoformat(), int(row.is_open)) for row in rows]
        with self._transaction() as conn:
            conn.executemany(sql, params)
        return len(params)

    def get_trade_days(
        self, start: date | None = None, end: date | None = None
    ) -> list[TradeDayRow]:
        clauses: list[str] = []
        params: list[object] = []
        if start is not None:
            clauses.append("trade_date >= ?")
            params.append(start.isoformat())
        if end is not None:
            clauses.append("trade_date <= ?")
            params.append(end.isoformat())
        sql = "SELECT trade_date, is_open FROM trade_calendar"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY trade_date ASC"
        return [_trade_day_from_row(row) for row in self._fetchall(sql, params)]

    # -- news -------------------------------------------------------------

    def upsert_news(self, rows: Iterable[NewsRow]) -> int:
        sql = (
            f"INSERT INTO news ({_NEWS_COLUMNS}) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET "
            "symbol = excluded.symbol, title = excluded.title, "
            "summary = excluded.summary, url = excluded.url, "
            "source = excluded.source, published_at = excluded.published_at, "
            "fetched_at = excluded.fetched_at "
            "WHERE excluded.fetched_at >= news.fetched_at"
        )
        params = [
            (
                row.id,
                row.symbol,
                row.title,
                row.summary,
                row.url,
                row.source,
                _dt(row.published_at),
                row.fetched_at.isoformat(),
            )
            for row in rows
        ]
        with self._transaction() as conn:
            conn.executemany(sql, params)
        return len(params)

    def query_news(
        self,
        symbol: str | None = None,
        keyword: str | None = None,
        since: date | None = None,
        limit: int = 10,
    ) -> list[NewsRow]:
        clauses: list[str] = []
        params: list[object] = []
        if symbol:
            clauses.append("symbol = ?")
            params.append(symbol)
        if keyword:
            clauses.append("(title LIKE ? OR summary LIKE ?)")
            params.extend([f"%{keyword}%", f"%{keyword}%"])
        if since is not None:
            clauses.append("published_at >= ?")
            params.append(since.isoformat())
        sql = f"SELECT {_NEWS_COLUMNS} FROM news"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY published_at DESC LIMIT ?"
        params.append(limit)
        return [_news_from_row(row) for row in self._fetchall(sql, params)]

    # -- reports ----------------------------------------------------------

    def upsert_reports(self, rows: Iterable[ReportRow]) -> int:
        sql = (
            f"INSERT INTO reports ({_REPORT_COLUMNS}) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET "
            "symbol = excluded.symbol, title = excluded.title, "
            "org = excluded.org, rating = excluded.rating, "
            "publish_date = excluded.publish_date, "
            "eps_forecast = excluded.eps_forecast, "
            "pe_forecast = excluded.pe_forecast, url = excluded.url, "
            "source = excluded.source, fetched_at = excluded.fetched_at "
            "WHERE excluded.fetched_at >= reports.fetched_at"
        )
        params = [
            (
                row.id,
                row.symbol,
                row.title,
                row.org,
                row.rating,
                _date(row.publish_date),
                row.eps_forecast,
                row.pe_forecast,
                row.url,
                row.source,
                row.fetched_at.isoformat(),
            )
            for row in rows
        ]
        with self._transaction() as conn:
            conn.executemany(sql, params)
        return len(params)

    def query_reports(
        self, symbol: str, since: date | None = None, limit: int = 10
    ) -> list[ReportRow]:
        clauses = ["symbol = ?"]
        params: list[object] = [symbol]
        if since is not None:
            clauses.append("publish_date >= ?")
            params.append(since.isoformat())
        sql = (
            f"SELECT {_REPORT_COLUMNS} FROM reports "
            f"WHERE {' AND '.join(clauses)} "
            "ORDER BY publish_date DESC LIMIT ?"
        )
        params.append(limit)
        return [_report_from_row(row) for row in self._fetchall(sql, params)]

    def query_recent_reports(self, limit: int = 500) -> list[ReportRow]:
        """跨标的读取最近研报，供 RAG 启动回填使用。"""
        sql = (
            f"SELECT {_REPORT_COLUMNS} FROM reports "
            "ORDER BY publish_date DESC LIMIT ?"
        )
        return [_report_from_row(row) for row in self._fetchall(sql, (limit,))]

    # -- sync state -------------------------------------------------------

    def get_sync_state(
        self, symbol: str, interval: str, adjust: str
    ) -> SyncStateRow | None:
        rows = self._fetchall(
            f"SELECT {_SYNC_COLUMNS} FROM sync_state "
            "WHERE symbol = ? AND interval = ? AND adjust = ?",
            (symbol, interval, adjust),
        )
        return _sync_from_row(rows[0]) if rows else None

    def set_sync_state(self, row: SyncStateRow) -> None:
        sql = (
            f"INSERT INTO sync_state ({_SYNC_COLUMNS}) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(symbol, interval, adjust) DO UPDATE SET "
            "last_ts = excluded.last_ts, "
            "last_success_at = excluded.last_success_at, "
            "last_error = excluded.last_error, "
            "provider = excluded.provider"
        )
        params = (
            row.symbol,
            row.interval,
            row.adjust,
            _dt(row.last_ts),
            _dt(row.last_success_at),
            row.last_error,
            row.provider,
        )
        with self._transaction() as conn:
            conn.execute(sql, params)

    def set_sync_error(
        self,
        symbol: str,
        interval: str,
        adjust: str,
        error: str,
        provider: str | None = None,
    ) -> None:
        sql = (
            f"INSERT INTO sync_state ({_SYNC_COLUMNS}) "
            "VALUES (?, ?, ?, NULL, NULL, ?, ?) "
            "ON CONFLICT(symbol, interval, adjust) DO UPDATE SET "
            "last_error = excluded.last_error, "
            "provider = COALESCE(excluded.provider, sync_state.provider)"
        )
        with self._transaction() as conn:
            conn.execute(sql, (symbol, interval, adjust, error, provider))

    # -- retention --------------------------------------------------------

    def cleanup(
        self,
        retention_1m_days: int = 30,
        retention_5m_days: int = 180,
        retention_30m_days: int = 730,
        retention_news_days: int = 180,
        retention_reports_days: int = 730,
        now: datetime | None = None,
    ) -> dict[str, int]:
        """Delete expired minute bars, news and reports; daily+ bars are kept."""
        moment = now or datetime.now()
        today = moment.date()
        removed: dict[str, int] = {}

        with self._transaction() as conn:
            for interval, days in (
                ("1m", retention_1m_days),
                ("5m", retention_5m_days),
                ("30m", retention_30m_days),
            ):
                cutoff = (today - timedelta(days=days)).isoformat()
                cursor = conn.execute(
                    "DELETE FROM bars WHERE interval = ? AND trade_date < ?",
                    (interval, cutoff),
                )
                removed[f"bars_{interval}"] = cursor.rowcount

            news_cutoff = (moment - timedelta(days=retention_news_days)).isoformat()
            cursor = conn.execute(
                "DELETE FROM news WHERE published_at < ?", (news_cutoff,)
            )
            removed["news"] = cursor.rowcount

            report_cutoff = (today - timedelta(days=retention_reports_days)).isoformat()
            cursor = conn.execute(
                "DELETE FROM reports WHERE publish_date < ?", (report_cutoff,)
            )
            removed["reports"] = cursor.rowcount

        return removed
