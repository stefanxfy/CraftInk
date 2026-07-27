"""WebSocket router (T019 / US4 / US7 + Step 4 hardening).

Wire protocol (matches `contracts/websocket.md`):

* Client opens GET ``/ws/tasks/{task_id}?token=<WsToken>&since=<N>``
* Server verifies the HMAC token (4408 close on failure) then accepts.
* Server pushes a ``ws_connected`` envelope immediately so the client can
  confirm the channel is live.
* Server replays the DB backlog (``sequence > since``) via
  ``WSHub.subscribe(... since=N)``, then tails the in-process publisher
  for live events.
* Server emits a JSON ``{"op":"ping"}`` every ``HEARTBEAT_INTERVAL``
  (30s).  Client must respond with ``{"op":"pong"}`` within
  ``HEARTBEAT_DEADLINE_MS`` (5s). On missed reply, server sends
  ``{"op":"error","code":"HEARTBEAT_TIMEOUT",...}`` then closes.
* Client ops accepted: ``ping`` (server replies ``pong``),
  ``pong`` (resets heartbeat deadline), ``subscribe_since`` (ACK only;
  reconnect ``?since=N`` is the canonical way).
"""
from __future__ import annotations

import asyncio
import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any

import anyio
from fastapi import APIRouter, Depends, Query, WebSocket, WebSocketDisconnect, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.events.event_store import SQLEventStore
from app.adapters.events.ws_hub import WSHub
from app.domain.shared.errors import SecurityError, ValidationError
from app.infrastructure.db.session import get_session

logger = logging.getLogger(__name__)


router = APIRouter()

# Heartbeat: emit every 30s; client must PONG within 5s. SC-005 wants
# 30s disconnect/reconnect window so 30s heartbeat catches dead peers
# quickly without burning bandwidth.
HEARTBEAT_INTERVAL = 30.0
HEARTBEAT_DEADLINE_SEC = 5.0


async def _send(ws: WebSocket, payload: dict[str, Any]) -> None:
    """Best-effort frame send.

    A client that disconnects between its last ``receive_text`` on our side
    and our reply (common under the Starlette TestClient's single-threaded
    portal, and possible in production under flaky networks) surfaces as
    ``RuntimeError("Cannot call send once a close message has been sent")``
    or ``WebSocketDisconnect``. Swallowing here keeps the handler alive so
    the ``finally`` teardown runs cleanly — there is nothing useful to do
    with a frame the client can no longer read.
    """
    try:
        await ws.send_text(json.dumps(payload, ensure_ascii=False))
    except (RuntimeError, WebSocketDisconnect):
        pass


async def _error_then_close(
    ws: WebSocket, code: str, message: str, ws_close_code: int = 1011
) -> None:
    """Send an ERROR frame and close. The contract reserves specific
    close codes: 4408 policy violation, 1011 server error."""
    try:
        await _send(ws, {"op": "error", "code": code, "message": message})
    except Exception:  # noqa: BLE001
        pass
    try:
        await ws.close(code=ws_close_code)
    except Exception:  # noqa: BLE001
        pass


def _build_hub(session: AsyncSession) -> WSHub:
    """Per-connection WSHub bound to the request's DB session so the
    replay backlog shares the request's transaction semantics."""
    return WSHub(SQLEventStore(session))


@router.websocket("/tasks/{task_id}")
async def task_ws(
    ws: WebSocket,
    task_id: uuid.UUID,
    token: str = Query(..., description="HMAC WsToken from POST /v1/auth/ws-token"),
    since: int | None = Query(default=None, ge=0, description="Replay from sequence > since"),
    session: AsyncSession = Depends(get_session),
):
    # ---- AUTH ----
    hub = _build_hub(session)
    try:
        await hub.authenticate_token(token)
    except (SecurityError, ValidationError) as exc:
        await ws.accept()
        await _error_then_close(
            ws,
            code=getattr(exc, "code", None) or "WS_TOKEN_INVALID",
            message=str(exc),
            ws_close_code=status.WS_1008_POLICY_VIOLATION,
        )
        return
    except Exception as exc:  # noqa: BLE001
        await ws.accept()
        await _error_then_close(
            ws,
            code="WS_TOKEN_INVALID",
            message=str(exc),
            ws_close_code=status.WS_1008_POLICY_VIOLATION,
        )
        return

    await ws.accept()

    stop_event = asyncio.Event()
    pong_event = asyncio.Event()

    async def _emit_backlog_or_live() -> None:
        try:
            async for item in hub.subscribe(task_id, since=since):
                if stop_event.is_set():
                    return
                await _send(
                    ws,
                    {
                        "event_name": "task_event",
                        "event": item.envelope.to_dict(),
                        "source": item.source,
                    },
                )
        except anyio.get_cancelled_exc_class():
            raise
        except Exception as exc:  # noqa: BLE001
            await _error_then_close(
                ws, code="INTERNAL", message=f"hub subscribe failed: {exc}", ws_close_code=1011
            )

    async def _heartbeat() -> None:
        """Server-driven keep-alive. Emits PING, waits for the receiver
        to clear ``pong_event`` (set by client ``pong`` op)."""
        try:
            while not stop_event.is_set():
                await asyncio.sleep(HEARTBEAT_INTERVAL)
                if stop_event.is_set():
                    return
                pong_event.clear()
                await _send(ws, {"op": "ping"})
                try:
                    await asyncio.wait_for(pong_event.wait(), timeout=HEARTBEAT_DEADLINE_SEC)
                except asyncio.TimeoutError:
                    await _error_then_close(
                        ws,
                        code="HEARTBEAT_TIMEOUT",
                        message="client missed PONG deadline",
                        ws_close_code=1011,
                    )
                    return
        except anyio.get_cancelled_exc_class():
            raise

    try:
        # 1. Greet the client so it knows the channel is live.
        await _send(
            ws,
            {
                "event_name": "ws_connected",
                "event": {
                    "event_id": str(uuid.uuid4()),
                    "task_id": str(task_id),
                    "run_id": None,
                    "type": "ws_connected",
                    "sequence": 0,
                    "occurred_at": datetime.now(timezone.utc).isoformat(),
                    "payload": {"since": since},
                },
            },
        )

        # 2. Run the background workers + the receive loop inside one
        # anyio task group so they share the connection's lifetime. When
        # the receive loop exits (client disconnect), the group tears the
        # workers down — no orphan tasks, and Starlette's TestClient portal
        # stays consistent (the previous ``asyncio.create_task`` approach
        # leaked tasks outside the connection scope and broke WS tests).
        async with anyio.create_task_group() as tg:
            tg.start_soon(_emit_backlog_or_live)
            tg.start_soon(_heartbeat)

            # 3. Receive loop — handle client ops.
            while True:
                try:
                    raw = await ws.receive_text()
                except WebSocketDisconnect:
                    break
                except RuntimeError:
                    break
                if not raw:
                    continue
                try:
                    msg = json.loads(raw)
                except json.JSONDecodeError:
                    await _send(ws, {"op": "error", "code": "BAD_JSON", "message": "expected JSON"})
                    continue
                op = msg.get("op")
                if op == "ping":
                    await _send(ws, {"op": "pong"})
                elif op == "pong":
                    pong_event.set()
                elif op == "subscribe_since":
                    # ACK only; canonical catch-up is reconnect ?since=N.
                    await _send(ws, {"op": "subscribed_since", "since": msg.get("since", 0)})
                else:
                    await _send(ws, {"op": "error", "code": "UNKNOWN_OP", "message": str(op)})

            # Signal cooperative shutdown so the workers stop touching the
            # socket before the task group cancels them.
            stop_event.set()
    finally:
        # Best-effort close; the client may already be gone (WebSocketDisconnect).
        try:
            await ws.close()
        except Exception:  # noqa: BLE001
            pass
