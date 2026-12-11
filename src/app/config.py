from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration loaded from environment variables and `.env`."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "trading-agentic-assistant"
    llm_api_key: str = ""
    llm_base_url: str = "https://api.openai.com/v1"
    llm_model: str = "gpt-4o-mini"
    # Embedding 后端：local（本地开源模型，无需 API key）/ openai / none（仅关键词检索）
    embedding_provider: str = "local"
    embedding_model: str = "BAAI/bge-small-zh-v1.5"
    langsmith_tracing: bool = False
    langsmith_project: str = "trading-agentic-assistant"
    db_path: Path = Path("data/app.sqlite3")
    chroma_dir: Path = Path("data/chroma")
    trace_log_path: Path = Path("data/traces.jsonl")
    # 抓取到的资讯/研报自动写入 RAG；关闭后仅保留手工导入。
    rag_auto_ingest: bool = True
    # 启动回填时每类（新闻/研报）最多回填条数。
    rag_backfill_limit: int = 500
    # Equity baseline used by the total-position risk rule (cash + holdings, demo only).
    paper_account_equity: float = 100_000.0

    # Market data cache (separate SQLite database from the business store).
    market_db_path: Path = Path("data/market.sqlite3")
    market_quote_ttl_seconds: float = 3.0
    market_offhours_quote_ttl_seconds: float = 60.0
    market_history_ttl_seconds: float = 60.0
    market_news_ttl_seconds: float = 300.0
    market_report_ttl_seconds: float = 3600.0
    market_instrument_ttl_seconds: float = 86400.0
    market_calendar_ttl_seconds: float = 2592000.0
    market_http_connect_timeout_seconds: float = 3.0
    market_http_read_timeout_seconds: float = 5.0
    market_rate_limit_per_second: float = 5.0
    market_circuit_failures: int = 3
    market_circuit_cooldown_seconds: float = 60.0
    market_max_workers: int = 8
    market_batch_size: int = 500
    # Retention windows (days) and per-interval request span limits.
    market_retention_1m_days: int = 30
    market_retention_5m_days: int = 180
    market_retention_30m_days: int = 730
    market_retention_news_days: int = 180
    market_retention_reports_days: int = 730
    market_max_1m_span_days: int = 5
    market_max_5m_span_days: int = 60
    market_max_30m_span_days: int = 730


def get_settings() -> Settings:
    return Settings()
