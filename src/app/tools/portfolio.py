import sqlite3
from contextlib import closing

from ..config import get_settings
from ..models.tool_schemas import (
    PortfolioQuery,
    PortfolioSnapshot,
    Position,
    ToolError,
)
from ..services.db import connect
from .registry import Permission, tool


@tool(
    name="get_portfolio",
    description="Read-only paper account positions from SQLite.",
    permission=Permission.READ,
    args_model=PortfolioQuery,
    result_model=PortfolioSnapshot,
)
def get_portfolio(args: PortfolioQuery) -> PortfolioSnapshot:
    try:
        with closing(connect(get_settings().db_path)) as connection:
            rows = connection.execute(
                """
                SELECT symbol, qty, avg_cost
                FROM paper_positions
                WHERE account_id = ?
                ORDER BY symbol
                """,
                (args.account_id,),
            ).fetchall()
    except sqlite3.Error as exc:
        return PortfolioSnapshot(
            account_id=args.account_id,
            error=ToolError(code="database_error", message=str(exc)),
        )

    return PortfolioSnapshot(
        account_id=args.account_id,
        positions=[
            Position(symbol=row["symbol"], qty=row["qty"], avg_cost=row["avg_cost"])
            for row in rows
        ],
    )
