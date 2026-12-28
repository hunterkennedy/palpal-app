"""Tracked fire-and-forget background tasks."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging

logger = logging.getLogger(__name__)

BACKGROUND_TASK_SHUTDOWN_TIMEOUT = 10.0
_background_tasks: set[asyncio.Future] = set()


def _on_background_task_done(task: asyncio.Future) -> None:
    _background_tasks.discard(task)
    if task.cancelled():
        return
    try:
        exc = task.exception()
    except Exception as exc:  # pragma: no cover - defensive
        logger.error("Background task %s raised while retrieving result: %s", _task_name(task), exc)
        return
    if exc is not None:
        logger.error(
            "Background task %s failed: %s",
            _task_name(task),
            exc,
            exc_info=(type(exc), exc, exc.__traceback__),
        )


def _task_name(task) -> str:
    get_name = getattr(task, "get_name", None)
    if callable(get_name):
        with contextlib.suppress(Exception):
            return str(get_name())
    return repr(task)


def spawn_background_task(coro, *, name: str) -> asyncio.Task | None:
    """Create and track a named background task with strong references.

    The done callback removes the task from the registry and logs any unhandled
    exception so fire-and-forget tasks do not disappear silently.
    """
    task = asyncio.create_task(coro)
    if task is None:
        # Test doubles may monkeypatch asyncio.create_task to return None after
        # consuming/closing the coroutine.
        return None
    set_name = getattr(task, "set_name", None)
    if callable(set_name):
        set_name(name)
    if isinstance(task, asyncio.Future):
        _background_tasks.add(task)
        task.add_done_callback(_on_background_task_done)
    return task


async def shutdown_background_tasks(timeout: float | None = None) -> None:
    """Cancel and await all outstanding tracked background tasks."""
    limit = BACKGROUND_TASK_SHUTDOWN_TIMEOUT if timeout is None else timeout
    tasks = [
        task
        for task in list(_background_tasks)
        if isinstance(task, asyncio.Future) and not task.done()
    ]
    if not tasks:
        return
    for task in tasks:
        task.cancel()
    done, pending = await asyncio.wait(tasks, timeout=limit)
    _background_tasks.difference_update(done)
    for task in pending:
        logger.warning(
            "Background task %s did not finish within %.1fs of shutdown",
            _task_name(task),
            limit,
        )
    for task in done:
        if task.cancelled():
            continue
        with contextlib.suppress(Exception):
            task.exception()


def get_background_task_status() -> dict:
    active = [t for t in _background_tasks if isinstance(t, asyncio.Future) and not t.done()]
    return {"active": len(active), "names": sorted(_task_name(t) for t in active)}


async def _maybe_await(value) -> None:
    if inspect.isawaitable(value):
        await value
