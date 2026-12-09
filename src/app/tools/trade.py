import uuid
from contextlib import closing

from ..config import get_settings
from ..models.proposal import TradeProposal
from ..models.tool_schemas import ExecuteTradeInput, ExecuteTradeResult, TradeProposalInput
from ..services.db import connect
from .registry import Permission, tool

PAPER_ACCOUNT_ID = "paper"


def _rejected(proposal_id: str, reason: str) -> ExecuteTradeResult:
    return ExecuteTradeResult(
        order_id="",
        proposal_id=proposal_id,
        status="rejected",
        reason=reason,
    )


@tool(
    name="propose_trade",
    description="Create a paper trade proposal; never executes an order.",
    permission=Permission.PROPOSE,
    args_model=TradeProposalInput,
    result_model=TradeProposal,
)
def propose_trade(args: TradeProposalInput) -> TradeProposal:
    return TradeProposal(
        symbol=args.symbol.upper(),
        side=args.side,
        quantity=args.qty,
        reason=args.rationale,
    )


@tool(
    name="execute_paper_trade",
    description="Paper execution requiring a one-time approval token.",
    permission=Permission.EXECUTE,
    args_model=ExecuteTradeInput,
    result_model=ExecuteTradeResult,
)
def execute_paper_trade(args: ExecuteTradeInput) -> ExecuteTradeResult:
    """Fill a paper order exactly once for a valid, approved, unused token.

    Token consumption, order insert and position update happen in one SQLite
    transaction, so a crash or a duplicate resume can never fill twice.
    """
    with closing(connect(get_settings().db_path)) as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            existing = connection.execute(
                "SELECT order_id FROM paper_orders WHERE proposal_id = ?",
                (args.proposal_id,),
            ).fetchone()
            if existing is not None:
                connection.rollback()
                return _rejected(args.proposal_id, "proposal already executed")

            consumed = connection.execute(
                """
                UPDATE approvals
                SET used_at = datetime('now')
                WHERE approval_token = ?
                  AND proposal_id = ?
                  AND decision = 'approved'
                  AND used_at IS NULL
                """,
                (args.approval_token, args.proposal_id),
            )
            if consumed.rowcount != 1:
                connection.rollback()
                return _rejected(
                    args.proposal_id,
                    "approval token is invalid, rejected, or already used",
                )

            row = connection.execute(
                "SELECT payload FROM proposals WHERE proposal_id = ?",
                (args.proposal_id,),
            ).fetchone()
            if row is None:
                connection.rollback()
                return _rejected(args.proposal_id, "proposal not found")
            proposal = TradeProposal.model_validate_json(row["payload"])

            price = args.price if args.price is not None else proposal.limit_price
            if price is None or price <= 0:
                connection.rollback()
                return _rejected(args.proposal_id, "missing execution price")

            position = connection.execute(
                """
                SELECT qty, avg_cost
                FROM paper_positions
                WHERE account_id = ? AND symbol = ?
                """,
                (PAPER_ACCOUNT_ID, proposal.symbol),
            ).fetchone()
            held_qty = int(position["qty"]) if position is not None else 0
            avg_cost = float(position["avg_cost"]) if position is not None else 0.0

            if proposal.side == "sell" and proposal.quantity > held_qty:
                connection.rollback()
                return _rejected(args.proposal_id, "short selling is forbidden")

            order_id = f"ord-{uuid.uuid4().hex[:12]}"
            connection.execute(
                """
                INSERT INTO paper_orders (order_id, proposal_id, symbol, qty, price)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    order_id,
                    args.proposal_id,
                    proposal.symbol,
                    proposal.quantity,
                    float(price),
                ),
            )

            if proposal.side == "buy":
                new_qty = held_qty + proposal.quantity
                new_cost = (
                    avg_cost * held_qty + float(price) * proposal.quantity
                ) / new_qty
                connection.execute(
                    """
                    INSERT INTO paper_positions (account_id, symbol, qty, avg_cost)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(account_id, symbol) DO UPDATE SET
                        qty = excluded.qty,
                        avg_cost = excluded.avg_cost,
                        updated_at = datetime('now')
                    """,
                    (PAPER_ACCOUNT_ID, proposal.symbol, new_qty, new_cost),
                )
            else:
                remaining = held_qty - proposal.quantity
                if remaining > 0:
                    connection.execute(
                        """
                        UPDATE paper_positions
                        SET qty = ?, updated_at = datetime('now')
                        WHERE account_id = ? AND symbol = ?
                        """,
                        (remaining, PAPER_ACCOUNT_ID, proposal.symbol),
                    )
                else:
                    connection.execute(
                        "DELETE FROM paper_positions WHERE account_id = ? AND symbol = ?",
                        (PAPER_ACCOUNT_ID, proposal.symbol),
                    )

            connection.execute(
                "UPDATE proposals SET status = 'executed' WHERE proposal_id = ?",
                (args.proposal_id,),
            )
            connection.commit()

            return ExecuteTradeResult(
                order_id=order_id,
                proposal_id=args.proposal_id,
                status="filled",
                filled_qty=proposal.quantity,
                price=round(float(price), 4),
            )
        except Exception:
            connection.rollback()
            raise
