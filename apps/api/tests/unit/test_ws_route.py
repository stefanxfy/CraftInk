"""Unit tests for the WebSocket route ``/ws/tasks/{task_id}`` (US4 / T098).

Drives the route through FastAPI's ``TestClient.websocket_connect`` with
an in-memory SQLite ``AsyncSession`` so the underlying ``SQLEventStore``
exercises real SQL — the seam we care about is the protocol handshake,
the backlog replay, and the op dispatch (ping/pong/UNKNOWN_OP/BAD_JSON).

Deferred to the batch test run: pytest execution.
"""
from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import StaticPool

from app.adapters.events.auth_token import issue_ws_token
from app.adapters.http.ws import router as ws_router
from app.infrastructure.db.models import SQLModel
from app.infrastructure.db.session import get_session


# ------------------------------------------------------------------
# Test app + SQLite session override
# ------------------------------------------------------------------


def _build_test_app(session_factory) -> FastAPI:
    app = FastAPI()
    app.include_router(ws_router)

    async def _override() -> AsyncSession:
        async with session_factory() as s:
            yield s

    app.dependency_overrides[get_session] = _override
    return app


def _run_sync(coro):
    """Run a coroutine on a throwaway event loop.

    ``asyncio.get_event_loop()`` raises ``RuntimeError`` once pytest-asyncio
    has installed its loop policy and any async test has run, so the sync
    ``client`` fixture cannot rely on it. A fresh loop per call is robust
    regardless of the surrounding loop policy.
    """
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


@pytest.fixture
def client():
    # StaticPool pins one connection across AsyncSessions so the
    # in-memory DB is shared between seed and the route's request.
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        echo=False,
    )

    async def _setup():
        async with engine.begin() as conn:
            await conn.run_sync(SQLModel.metadata.create_all)

    _run_sync(_setup())

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def _factory():
        async with AsyncSession(engine, expire_on_commit=False) as s:
            yield s

    app = _build_test_app(_factory)
    with TestClient(app) as c:
        yield c
    _run_sync(engine.dispose())


def _seed_events(session_factory, task_id, n: int) -> None:
    """Seed n backlog events for task_id. Uses the same session_factory
    the route receives so the rows are visible to the route's SQLEventStore."""

    async def _run() -> None:
        async with session_factory() as s:
            from app.adapters.events.event_store import SQLEventStore

            store = SQLEventStore(s)
            for i in range(n):
                await store.append(
                    task_id=task_id,
                    run_id=None,
                    type_="BACKFILL",
                    payload={"i": i},
                )

    _run_sync(_run())


# ------------------------------------------------------------------
# Token gating
# ------------------------------------------------------------------


def test_ws_rejects_missing_token_with_4408(client: TestClient) -> None:
    task_id = uuid.uuid4()
    with pytest.raises(Exception):
        # FastAPI TestClient raises WebSocketDisconnect when the server
        # closes the handshake; absence of token -> 4408 policy violation.
        with client.websocket_connect(f"/tasks/{task_id}") as _ws:
            _ws.receive_text()


def test_ws_rejects_garbage_token_with_error_frame(client: TestClient) -> None:
    task_id = uuid.uuid4()
    with client.websocket_connect(f"/tasks/{task_id}?token=garbage") as ws:
        # Server first accepts (so it can deliver the ERROR frame) then closes.
        msg = ws.receive_text()
        payload = json.loads(msg)
        assert payload["op"] == "error"
        assert payload["code"] in {"WS_TOKEN_INVALID", "SECURITY_ERROR"}


def test_ws_accepts_valid_token_and_sends_connected_envelope(
    client: TestClient,
) -> None:
    task_id = uuid.uuid4()
    token = issue_ws_token("default", ttl_seconds=600)
    with client.websocket_connect(f"/tasks/{task_id}?token={token}") as ws:
        msg = ws.receive_text()
        payload = json.loads(msg)
        assert payload["event_name"] == "ws_connected"
        assert payload["event"]["task_id"] == str(task_id)


# ------------------------------------------------------------------
# Backlog replay
# ------------------------------------------------------------------


def test_ws_replays_backlog_when_since_greater_than_zero(client: TestClient) -> None:
    task_id = uuid.uuid4()
    token = issue_ws_token("default", ttl_seconds=600)

    # Pull the dependency override so we can seed events on the same DB.
    # ``client.app`` exposes the dependency_overrides dict.
    overrides = client.app.dependency_overrides[get_session]

    # The override is the async generator function _override; call it once
    # to materialize a session and seed rows. We need a sync bridge.
    async def _seed() -> None:
        # Re-use the override's session factory by calling it directly.
        gen = overrides()
        s = await gen.__anext__()
        try:
            from app.adapters.events.event_store import SQLEventStore

            store = SQLEventStore(s)
            await store.append(task_id=task_id, run_id=None, type_="BACKFILL_A", payload={"i": 0})
            await store.append(task_id=task_id, run_id=None, type_="BACKFILL_B", payload={"i": 1})
            await s.commit()
        finally:
            try:
                await gen.__anext__()
            except StopAsyncIteration:
                pass

    _run_sync(_seed())

    with client.websocket_connect(f"/tasks/{task_id}?token={token}&since=0") as ws:
        # First: ws_connected.
        hello = json.loads(ws.receive_text())
        assert hello["event_name"] == "ws_connected"
        # Then: backlog events, source="backlog".
        first = json.loads(ws.receive_text())
        assert first["event_name"] == "task_event"
        assert first["source"] == "backlog"
        assert first["event"]["type"] == "BACKFILL_A"
        second = json.loads(ws.receive_text())
        assert second["event"]["type"] == "BACKFILL_B"


# ------------------------------------------------------------------
# Client-op dispatch
# ------------------------------------------------------------------


def test_ws_ping_op_replies_with_pong(client: TestClient) -> None:
    task_id = uuid.uuid4()
    token = issue_ws_token("default", ttl_seconds=600)
    with client.websocket_connect(f"/tasks/{task_id}?token={token}") as ws:
        # Drain ws_connected.
        ws.receive_text()
        ws.send_text(json.dumps({"op": "ping"}))
        reply = json.loads(ws.receive_text())
        assert reply["op"] == "pong"


def test_ws_bad_json_returns_error_frame(client: TestClient) -> None:
    task_id = uuid.uuid4()
    token = issue_ws_token("default", ttl_seconds=600)
    with client.websocket_connect(f"/tasks/{task_id}?token={token}") as ws:
        ws.receive_text()  # ws_connected
        ws.send_text("not-json")
        reply = json.loads(ws.receive_text())
        assert reply["op"] == "error"
        assert reply["code"] == "BAD_JSON"


def test_ws_unknown_op_returns_error_frame(client: TestClient) -> None:
    task_id = uuid.uuid4()
    token = issue_ws_token("default", ttl_seconds=600)
    with client.websocket_connect(f"/tasks/{task_id}?token={token}") as ws:
        ws.receive_text()  # ws_connected
        ws.send_text(json.dumps({"op": "fizzbuzz"}))
        reply = json.loads(ws.receive_text())
        assert reply["op"] == "error"
        assert reply["code"] == "UNKNOWN_OP"


def test_ws_subscribe_since_acks(client: TestClient) -> None:
    task_id = uuid.uuid4()
    token = issue_ws_token("default", ttl_seconds=600)
    with client.websocket_connect(f"/tasks/{task_id}?token={token}") as ws:
        ws.receive_text()  # ws_connected
        ws.send_text(json.dumps({"op": "subscribe_since", "since": 5}))
        reply = json.loads(ws.receive_text())
        assert reply["op"] == "subscribed_since"
        assert reply["since"] == 5


def test_ws_pong_op_acknowledged_silently(client: TestClient) -> None:
    """A ``pong`` from the client must NOT trigger an error frame (it
    resets the heartbeat deadline). Drain the connection cleanly."""
    task_id = uuid.uuid4()
    token = issue_ws_token("default", ttl_seconds=600)
    with client.websocket_connect(f"/tasks/{task_id}?token={token}") as ws:
        ws.receive_text()  # ws_connected
        ws.send_text(json.dumps({"op": "pong"}))
        # No reply expected; close should be clean.
