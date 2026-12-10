-- Local market-data cache. Kept in a separate SQLite database (data/market.sqlite3)
-- from the business store (data/app.sqlite3).

CREATE TABLE IF NOT EXISTS instruments (
    symbol TEXT PRIMARY KEY,
    code TEXT NOT NULL,
    exchange TEXT NOT NULL,
    name TEXT NOT NULL,
    board TEXT,
    status TEXT,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_instruments_code ON instruments(code);
CREATE INDEX IF NOT EXISTS ix_instruments_name ON instruments(name);

CREATE TABLE IF NOT EXISTS trade_calendar (
    trade_date TEXT PRIMARY KEY,
    is_open INTEGER NOT NULL CHECK (is_open IN (0, 1))
);

CREATE TABLE IF NOT EXISTS bars (
    symbol TEXT NOT NULL,
    interval TEXT NOT NULL CHECK (interval IN ('1m', '5m', '30m', '1d', '1w', '1M')),
    adjust TEXT NOT NULL CHECK (adjust IN ('none', 'qfq', 'hfq')),
    ts TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    open REAL NOT NULL,
    high REAL NOT NULL,
    low REAL NOT NULL,
    close REAL NOT NULL,
    volume INTEGER NOT NULL DEFAULT 0,
    amount REAL,
    source TEXT NOT NULL,
    source_priority INTEGER NOT NULL DEFAULT 0,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (symbol, interval, adjust, ts)
) WITHOUT ROWID;

CREATE INDEX IF NOT EXISTS ix_bars_lookup ON bars(symbol, interval, adjust, ts DESC);

CREATE TABLE IF NOT EXISTS latest_quotes (
    symbol TEXT PRIMARY KEY,
    price REAL,
    prev_close REAL,
    open REAL,
    high REAL,
    low REAL,
    volume INTEGER,
    amount REAL,
    pct_chg REAL,
    ts TEXT,
    source TEXT,
    source_priority INTEGER NOT NULL DEFAULT 0,
    fetched_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS news (
    id TEXT PRIMARY KEY,
    symbol TEXT,
    title TEXT NOT NULL,
    summary TEXT,
    url TEXT,
    source TEXT NOT NULL,
    published_at TEXT,
    fetched_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_news_symbol_published ON news(symbol, published_at DESC);
CREATE INDEX IF NOT EXISTS ix_news_published ON news(published_at DESC);

CREATE TABLE IF NOT EXISTS reports (
    id TEXT PRIMARY KEY,
    symbol TEXT NOT NULL,
    title TEXT NOT NULL,
    org TEXT,
    rating TEXT,
    publish_date TEXT,
    eps_forecast TEXT,
    pe_forecast TEXT,
    url TEXT,
    source TEXT NOT NULL,
    fetched_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_reports_symbol_publish ON reports(symbol, publish_date DESC);

CREATE TABLE IF NOT EXISTS sync_state (
    symbol TEXT NOT NULL,
    interval TEXT NOT NULL,
    adjust TEXT NOT NULL,
    last_ts TEXT,
    last_success_at TEXT,
    last_error TEXT,
    provider TEXT,
    PRIMARY KEY (symbol, interval, adjust)
) WITHOUT ROWID;
