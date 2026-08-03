"""Reproduce the celery-worker cross-loop redis singleton bug (2026-08-01).

celery prefork runs each task through ``asyncio.run()`` → a throwaway loop.
A module-level ``_CLIENT`` singleton bound to the first task's loop dies
when that loop closes; the next task reuses it → ``RuntimeError: Event loop
is closed`` (the wechat token-cache + event fan-out root cause in publish/
diagnose tasks). Fix: worker mode hands out a fresh client per call,
mirroring the DB layer's NullPool strategy.

Hermetic — no real Redis needed: ``from_url`` is lazy and opens no
connection until a command runs, so we only assert on client identity + loop
identity, never touch the network.
"""
from __future__ import annotations

import asyncio


def _set_worker_mode(monkeypatch, value: bool) -> None:
    if value:
        monkeypatch.setenv("CRAFTINK_CELERY_WORKER", "1")
    else:
        monkeypatch.delenv("CRAFTINK_CELERY_WORKER", raising=False)


async def _grab_client_and_loop():
    from app.infrastructure.redis.client import get_redis

    return get_redis(), asyncio.get_running_loop()


def test_worker_mode_returns_fresh_client_per_loop(monkeypatch):
    """Worker mode: two consecutive ``asyncio.run`` calls (two throwaway
    loops) must NOT return the same client — that reuse is exactly what bound
    the singleton to a closed loop and raised ``Event loop is closed``."""
    _set_worker_mode(monkeypatch, True)

    client_a, loop_a = asyncio.run(_grab_client_and_loop())
    client_b, loop_b = asyncio.run(_grab_client_and_loop())

    assert loop_a is not loop_b            # two throwaway loops
    assert loop_a.is_closed()              # first loop already closed (bug trigger)
    assert client_a is not client_b        # the fix: no cross-loop reuse


def test_web_mode_reuses_singleton_within_same_loop(monkeypatch):
    """Regression guard: web mode (one long-lived loop) must keep caching the
    singleton — don't regress connection efficiency in the web process."""
    _set_worker_mode(monkeypatch, False)
    import app.infrastructure.redis.client as mod

    mod._CLIENT = None  # clear any leak from a prior test

    async def _two_grabs():
        return mod.get_redis(), mod.get_redis()

    a, b = asyncio.run(_two_grabs())
    assert a is b
