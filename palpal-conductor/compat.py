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

_ORIGINALS: dict[str, Any] = {}


def register_originals(mapping: dict[str, Any]) -> None:
    """Remember the original callables re-exported by ``main``."""
    _ORIGINALS.update(mapping)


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


async def acall_b2(name: str, /, *args, **kwargs) -> Any:
    """Call a B2 activity, honoring patches on either ``main`` or ``activities.b2``."""
    module = main_module()
    attr = getattr(module, name, None)
    original = _ORIGINALS.get(name)
    if attr is not None and attr is not original:
        result = attr(*args, **kwargs)
    else:
        import activities.b2 as b2

        result = getattr(b2, name.removeprefix("b2_"))(*args, **kwargs)
    if inspect.isawaitable(result):
        return await result
    return result
