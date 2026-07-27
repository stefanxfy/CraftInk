"""Autouse fixtures scoped to unit tests only.

The prompt cache (``app.infrastructure.prompts.cache.cache``) is a
process-global module singleton. Integration tests under
``tests/integration/`` exercise the ``/v1/prompts`` write path, which
mutates that cache (write-through: PUT → ``cache.set_text``). Without
isolation, the cached rubric text a unit test sees depends on whether
an integration test ran first in the same session — e.g. an integration
PUT overwrites the rubric, and ``test_role_instruction`` then fails its
``"自评维度" in reflector_msg`` assertion.

This fixture resets the cache before AND after every unit test so they
run against the clean registry defaults, independent of execution order.

It lives here (not in ``tests/conftest.py``) on purpose: applying it to
integration tests would wipe the very write-through state those tests
assert against.
"""
from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _isolate_prompt_cache():
    from app.infrastructure.prompts.cache import cache

    cache._entries.clear()
    cache._missed.clear()
    yield
    cache._entries.clear()
    cache._missed.clear()
