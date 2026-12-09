from contextlib import closing

from ..config import get_settings
from ..models.tool_schemas import (
    MemoryItem,
    MemoryQueryInput,
    MemoryQueryResult,
    MemoryWriteInput,
    MemoryWriteResult,
)
from ..services.db import init_db
from .registry import Permission, tool


@tool(
    name="write_memory",
    description="Persist a user preference or session summary in SQLite.",
    permission=Permission.PROPOSE,
    args_model=MemoryWriteInput,
    result_model=MemoryWriteResult,
)
def write_memory(args: MemoryWriteInput) -> MemoryWriteResult:
    with closing(init_db(get_settings().db_path)) as connection:
        if args.memory_type == "user_preferences":
            connection.execute(
                """
                INSERT INTO user_preferences (user_id, preference_key, preference_value)
                VALUES (?, ?, ?)
                ON CONFLICT(user_id, preference_key) DO UPDATE SET
                    preference_value = excluded.preference_value,
                    updated_at = datetime('now')
                """,
                (args.user_id, args.key, args.text),
            )
        else:
            connection.execute(
                """
                INSERT INTO session_summaries (user_id, session_id, summary)
                VALUES (?, ?, ?)
                ON CONFLICT(user_id, session_id) DO UPDATE SET
                    summary = excluded.summary,
                    updated_at = datetime('now')
                """,
                (args.user_id, args.key, args.text),
            )
        connection.commit()
    return MemoryWriteResult(stored=True)


@tool(
    name="retrieve_memory",
    description="Retrieve user preferences or session summaries from SQLite.",
    permission=Permission.READ,
    args_model=MemoryQueryInput,
    result_model=MemoryQueryResult,
)
def retrieve_memory(args: MemoryQueryInput) -> MemoryQueryResult:
    pattern = f"%{args.query.strip()}%"
    items: list[MemoryItem] = []
    with closing(init_db(get_settings().db_path)) as connection:
        if args.memory_type in (None, "user_preferences"):
            rows = connection.execute(
                """
                SELECT preference_key, preference_value
                FROM user_preferences
                WHERE user_id = ?
                  AND (preference_key LIKE ? OR preference_value LIKE ?)
                ORDER BY updated_at DESC, preference_key
                LIMIT ?
                """,
                (args.user_id, pattern, pattern, args.top_k),
            ).fetchall()
            items.extend(
                MemoryItem(
                    key=row["preference_key"],
                    text=row["preference_value"],
                    memory_type="user_preferences",
                )
                for row in rows
            )
        if args.memory_type in (None, "session_summaries") and len(items) < args.top_k:
            rows = connection.execute(
                """
                SELECT session_id, summary
                FROM session_summaries
                WHERE user_id = ? AND (session_id LIKE ? OR summary LIKE ?)
                ORDER BY updated_at DESC, session_id
                LIMIT ?
                """,
                (args.user_id, pattern, pattern, args.top_k - len(items)),
            ).fetchall()
            items.extend(
                MemoryItem(
                    key=row["session_id"],
                    text=row["summary"],
                    memory_type="session_summaries",
                )
                for row in rows
            )
    return MemoryQueryResult(items=items)
