"""T-CELERY-1: every ``@celery_app.task`` in ``app.worker.tasks.*`` must
be in the Celery ``include`` list.

Why: if a task module isn't in ``include``, the worker boots fine but
the task name isn't registered. ``celery_app.send_task("…")`` from the
HTTP layer still publishes, but the worker logs::

    Received unregistered task of type '…'
    KeyError: '…'

…and discards the message. We hit this exactly once when
``import_material`` was added without updating ``celery/app.py``.
This test pins the contract so the regression can't sneak back.

If you add a new ``@celery_app.task`` in a new file under
``app/worker/tasks/``, the test will fail and tell you to update
``include`` in ``app/infrastructure/celery/app.py``.
"""
from __future__ import annotations

import importlib
import inspect
import pkgutil
from pathlib import Path

from app.infrastructure.celery.app import create_celery


def _decorated_tasks_in_module(module) -> list[str]:
    """Return names of every function in ``module`` decorated with
    ``@celery_app.task(...)``.

    Detection: the function's ``.name`` attribute (set by Celery) is
    the dotted task path. If it's set, we treat the function as a
    registered task.
    """
    out: list[str] = []
    for _, obj in inspect.getmembers(module, inspect.isfunction):
        name = getattr(obj, "name", None)
        if isinstance(name, str) and name.startswith("app."):
            out.append(name)
    return out


def _all_task_modules():
    """Walk ``app.worker.tasks`` and import each submodule."""
    import app.worker.tasks as pkg

    for mod_info in pkgutil.iter_modules(pkg.__path__):
        full = f"{pkg.__name__}.{mod_info.name}"
        # ``__init__`` itself doesn't define tasks; skip explicitly.
        if mod_info.name in {"__init__"}:
            continue
        yield importlib.import_module(full)


def test_celery_includes_every_task_decorated_in_worker_tasks() -> None:
    """Discovery: every @celery_app.task in worker.tasks/* must be in ``include``."""
    celery = create_celery()
    registered = set(celery.tasks.keys())

    # Filter out the built-in Celery tasks (celery.*, celery.app.*).
    ours = {n for n in registered if n.startswith("app.")}

    discovered: set[str] = set()
    for mod in _all_task_modules():
        discovered.update(_decorated_tasks_in_module(mod))

    missing = discovered - ours
    assert not missing, (
        "These tasks are decorated with @celery_app.task but the worker "
        "won't see them because their module isn't in Celery's `include` "
        "list (app/infrastructure/celery/app.py):\n  - "
        + "\n  - ".join(sorted(missing))
        + "\n\nAdd the module path to `include=[...]` in create_celery()."
    )


def test_celery_include_paths_resolve_to_real_modules() -> None:
    """Sanity: each include path is an importable module (typo guard)."""
    celery = create_celery()
    for path in celery.conf.include:
        assert path.startswith("app."), f"include path {path!r} not under app.*"
        importlib.import_module(path)