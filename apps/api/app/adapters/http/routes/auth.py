"""Auth route — WS short-lived token issuance (T019 + T099).

The WebSocket transport requires an HMAC-signed ``WsToken`` issued by
the server. Browsers can't stash long-lived JWT secrets safely, so the
client asks for a short-lived token via this endpoint and passes it
through ``?token=`` on the WS handshake.

Single-user MVP: ``user_id`` defaults to ``"default"`` if not provided.
Authn is replaced when real auth lands (US7). The body is intentionally
loose to make local curl easy.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.adapters.events.auth_token import issue_ws_token


router = APIRouter()


class WsTokenBody(BaseModel):
    user_id: str = Field(default="default", min_length=1, max_length=64)
    ttl_seconds: int = Field(default=600, ge=10, le=24 * 60 * 60)
    scopes: list[str] = Field(default_factory=lambda: ["tasks:read", "tasks:write"])


class WsTokenResponse(BaseModel):
    token: str
    expires_at: str
    user_id: str
    ttl_seconds: int


@router.post("/auth/ws-token", response_model=WsTokenResponse, tags=["auth"])
async def post_ws_token(body: WsTokenBody | None = None) -> dict[str, Any]:
    """Issue a short-lived HMAC ``WsToken`` for the WebSocket transport.

    Example::

        curl -s -X POST http://localhost:8000/v1/auth/ws-token \\
             -H 'Content-Type: application/json' \\
             -d '{"user_id":"default","ttl_seconds":600}'

    Returns ``{token, expires_at, user_id, ttl_seconds}``. The token is
    opaque; clients pass it via ``?token=`` on ``/ws/tasks/{task_id}``.
    """
    body = body or WsTokenBody()
    token = issue_ws_token(
        body.user_id, ttl_seconds=body.ttl_seconds, scopes=body.scopes
    )
    expires_at = datetime.fromtimestamp(
        datetime.now(timezone.utc).timestamp() + body.ttl_seconds, tz=timezone.utc
    ).isoformat()
    return {
        "token": token,
        "expires_at": expires_at,
        "user_id": body.user_id,
        "ttl_seconds": body.ttl_seconds,
    }
