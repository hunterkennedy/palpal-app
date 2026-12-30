"""Dynamic lookups against the ``main`` module for monkeypatch compatibility.

Route handlers live in ``routers/*`` modules, but existing tests (and the
conductor's own startup/lifespan code) patch collaborators on the ``main``
module (``main.run_discovery``, ``main.db``, ``main.MAX_WORKER_COMPLETE_BYTES``
and so on).  Resolving those names at call time keeps both worlds working:
production uses the real imports, while tests can replace either the ``main``
attribute or the owning module attribute.
"""

from __future__ import annotations

import inspect
import sys
from typing import Any


def main_module():
    module = sys.modules.get("main")
    if module is None:  # pragma: no cover - defensive for direct imports
        import main as module
    return module


def value(name: str) -> Any:
    return getattr(main_module(), name)


def set_value(name: str, value_to_set: Any) -> None:
    setattr(main_module(), name, value_to_set)


def call(name: str, /, *args, **kwargs) -> Any:
    return value(name)(*args, **kwargs)


async def acall(name: str, /, *args, **kwargs) -> Any:
    result = value(name)(*args, **kwargs)
    if inspect.isawaitable(result):
        return await result
    return result
