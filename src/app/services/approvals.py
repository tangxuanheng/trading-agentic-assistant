"""Approval-token persistence for the human-in-the-loop paper flow."""

import json
import secrets
from collections.abc import Mapping
from contextlib import closing
from typing import Any

from ..config import get_settings
from ..services.db import connect

TOKEN_PREFIX = "apr_"


def persist_proposal(proposal: Mapping[str, Any], run_id: str | None = None) -> None:
    """Store the exact proposal an approval token will be bound to."""
    payload = json.dumps(dict(proposal), ensure_ascii=False, default=str)
    with closing(connect(get_settings().db_path)) as connection:
        connection.execute(
            """
            INSERT INTO proposals (proposal_id, run_id, symbol, side, qty, status, payload)
            VALUES (?, ?, ?, ?, ?, 'proposed', ?)
            ON CONFLICT(proposal_id) DO UPDATE SET payload = excluded.payload
            """,
            (
                proposal["proposal_id"],
                run_id,
                proposal["symbol"],
                proposal["side"],
                int(proposal["quantity"]),
                payload,
            ),
        )
        connection.commit()


def get_or_create_pending_token(proposal_id: str) -> str:
    """Return the proposal's token, creating a pending one only if none exists.

    The lookup makes the approval node idempotent: ``interrupt()`` re-executes
    the node from the start when resumed, so the token must stay stable.
    """
    with closing(connect(get_settings().db_path)) as connection:
        row = connection.execute(
            """
            SELECT approval_token
            FROM approvals
            WHERE proposal_id = ?
            ORDER BY rowid DESC
            LIMIT 1
            """,
            (proposal_id,),
        ).fetchone()
        if row is not None:
            return str(row["approval_token"])

        token = TOKEN_PREFIX + secrets.token_urlsafe(24)
        connection.execute(
            """
            INSERT INTO approvals (approval_token, proposal_id, decision)
            VALUES (?, ?, 'pending')
            """,
            (token, proposal_id),
        )
        connection.commit()
        return token


def claim_decision(proposal_id: str, token: str, approved: bool) -> bool:
    """Atomically move a pending token to approved/rejected.

    Returns ``True`` only for the caller that actually claimed the pending row,
    so a token can never be decided twice.
    """
    decision = "approved" if approved else "rejected"
    with closing(connect(get_settings().db_path)) as connection:
        cursor = connection.execute(
            """
            UPDATE approvals
            SET decision = ?
            WHERE approval_token = ?
              AND proposal_id = ?
              AND decision = 'pending'
              AND used_at IS NULL
            """,
            (decision, token, proposal_id),
        )
        connection.commit()
        return cursor.rowcount == 1
