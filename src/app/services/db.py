import sqlite3
from pathlib import Path

SCHEMA_FILE = Path(__file__).resolve().parent.parent / "persistence" / "tables.sql"


def connect(db_path: str | Path) -> sqlite3.Connection:
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db(db_path: str | Path) -> sqlite3.Connection:
    conn = connect(db_path)
    conn.executescript(SCHEMA_FILE.read_text(encoding="utf-8"))
    conn.commit()
    return conn
