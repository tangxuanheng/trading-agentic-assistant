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
    embedding_model: str = "text-embedding-3-small"
    langsmith_tracing: bool = False
    langsmith_project: str = "trading-agentic-assistant"
    db_path: Path = Path("data/app.sqlite3")
    chroma_dir: Path = Path("data/chroma")
    trace_log_path: Path = Path("data/traces.jsonl")
    # Equity baseline used by the total-position risk rule (cash + holdings, demo only).
    paper_account_equity: float = 100_000.0


def get_settings() -> Settings:
    return Settings()
