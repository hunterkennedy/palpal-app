"""
Shared bounded TTL cache.

Lives in its own module (rather than main.py) so admin podcast/source actions
can bust the cache from wherever config changes, without a circular import on
main.

The cache is process-local, but unlike the old plain dict it bounds both entry
count and estimated payload bytes with LRU eviction, enforces TTLs lazily,
invalidates safely (a bust during an in-flight load cannot repopulate stale
data), and supports async single-flight loading so concurrent cache misses for
the same key only hit the database once.

Cross-process invalidation: migration 040 emits ``pg_notify('palpal_admin', ...)``
on statements touching watched tables. Every conductor process runs the LISTEN
loop in ``admin_events`` (started from the FastAPI lifespan), so a remote
change calls :func:`invalidate_for_table` and clears this process's caches even
when no admin SSE clients are connected. Local mutations still call the bust
helpers directly for an immediate effect.
"""

from __future__ import annotations

import asyncio
import sys
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Hashable
from typing import Any

PODCASTS_TTL = 600.0
PODCASTS_MAX_ENTRIES = 8
PODCASTS_MAX_BYTES = 2 * 1024 * 1024
_PODCASTS_KEY = "podcasts"

_MISSING = object()
_MAX_SIZE_DEPTH = 8


def estimate_size(value: Any, *, _depth: int = 0, _seen: set[int] | None = None) -> int:
    """Estimate the in-memory byte footprint of a cached value.

    This is deliberately approximate: it walks common containers and Pydantic
    models so a large payload is accounted for, but caps recursion depth and
    guards against cycles. It is only used for eviction decisions.
    """
    if _seen is None:
        _seen = set()
    obj_id = id(value)
    if obj_id in _seen:
        return 64
    _seen.add(obj_id)
    try:
        if isinstance(value, (str, bytes, bytearray, int, float, bool, type(None))):
            return sys.getsizeof(value)

        if _depth >= _MAX_SIZE_DEPTH:
            return sys.getsizeof(value)

        if isinstance(value, dict):
            total = sys.getsizeof(value)
            for key, item in value.items():
                total += estimate_size(key, _depth=_depth + 1, _seen=_seen)
                total += estimate_size(item, _depth=_depth + 1, _seen=_seen)
            return total

        if isinstance(value, (list, tuple, set, frozenset)):
            total = sys.getsizeof(value)
            for item in value:
                total += estimate_size(item, _depth=_depth + 1, _seen=_seen)
            return total

        # Pydantic v2 models (e.g. PodcastResult) expose model_dump; Pydantic v1
        # exposes dict. Fall back to __dict__ for simple objects.
        model_dump = getattr(value, "model_dump", None)
        if callable(model_dump):
            try:
                dumped = model_dump()
            except Exception:
                dumped = None
            if dumped is not None:
                return sys.getsizeof(value) + estimate_size(dumped, _depth=_depth + 1, _seen=_seen)

        dict_method = getattr(value, "dict", None)
        if callable(dict_method) and hasattr(value, "__fields__"):
            try:
                dumped = dict_method()
            except Exception:
                dumped = None
            if dumped is not None:
                return sys.getsizeof(value) + estimate_size(dumped, _depth=_depth + 1, _seen=_seen)

        attrs = getattr(value, "__dict__", None)
        if isinstance(attrs, dict):
            return sys.getsizeof(value) + estimate_size(attrs, _depth=_depth + 1, _seen=_seen)

        return sys.getsizeof(value)
    finally:
        _seen.discard(obj_id)


class _Entry:
    __slots__ = ("value", "created_at", "ttl", "size")

    def __init__(self, value: Any, created_at: float, ttl: float, size: int):
        self.value = value
        self.created_at = created_at
        self.ttl = ttl
        self.size = size

    def expired(self, now: float, ttl_override: float | None = None) -> bool:
        ttl = self.ttl if ttl_override is None else ttl_override
        return ttl <= 0 or now - self.created_at >= ttl


class _InFlight:
    __slots__ = ("event", "generation", "value", "error")

    def __init__(self, generation: tuple[int, int]):
        self.event = asyncio.Event()
        self.generation = generation
        self.value: Any = _MISSING
        self.error: BaseException | None = None


class BoundedTTLCache:
    """Thread-safe LRU cache with TTL, byte/entry bounds, and async single-flight."""

    def __init__(
        self,
        *,
        max_entries: int = 128,
        max_bytes: int = 1_000_000,
        ttl: float = 600.0,
        clock: Callable[[], float] | None = None,
        size_of: Callable[[Any], int] | None = None,
    ):
        if max_entries < 1:
            raise ValueError("max_entries must be >= 1")
        if max_bytes < 1:
            raise ValueError("max_bytes must be >= 1")
        if ttl < 0:
            raise ValueError("ttl must be >= 0")
        self.max_entries = max_entries
        self.max_bytes = max_bytes
        self.ttl = ttl
        self._clock = clock
        self._size_of = size_of or estimate_size
        self._entries: OrderedDict[Hashable, _Entry] = OrderedDict()
        self._total_bytes = 0
        self._epoch = 0
        self._key_generations: dict[Hashable, int] = {}
        self._inflight: dict[Hashable, _InFlight] = {}
        self._lock = threading.RLock()

    def _now(self) -> float:
        if self._clock is not None:
            return self._clock()
        # Look up time.monotonic dynamically so tests can monkeypatch it.
        return time.monotonic()

    def _generation_locked(self, key: Hashable) -> tuple[int, int]:
        return (self._epoch, self._key_generations.get(key, 0))

    def _remove_locked(self, key: Hashable) -> _Entry | None:
        entry = self._entries.pop(key, None)
        if entry is not None:
            self._total_bytes -= entry.size
        return entry

    def _purge_expired_locked(self, now: float) -> None:
        expired = [key for key, entry in self._entries.items() if entry.expired(now)]
        for key in expired:
            self._remove_locked(key)

    def _evict_locked(self, now: float) -> None:
        self._purge_expired_locked(now)
        while self._entries and (
            len(self._entries) > self.max_entries or self._total_bytes > self.max_bytes
        ):
            _, entry = self._entries.popitem(last=False)
            self._total_bytes -= entry.size

    def _get_locked(
        self,
        key: Hashable,
        default: Any,
        now: float,
        ttl: float | None = None,
    ) -> Any:
        entry = self._entries.get(key)
        if entry is None:
            return default
        if entry.expired(now, ttl):
            self._remove_locked(key)
            return default
        self._entries.move_to_end(key)
        return entry.value

    def get(self, key: Hashable, default: Any = None, *, ttl: float | None = None) -> Any:
        with self._lock:
            return self._get_locked(key, default, self._now(), ttl)

    def _store_locked(
        self,
        key: Hashable,
        value: Any,
        now: float,
        ttl: float | None,
        size: int | None = None,
    ) -> bool:
        effective_ttl = self.ttl if ttl is None else ttl
        if effective_ttl <= 0:
            self._remove_locked(key)
            return False
        if size is None:
            size = self._size_of(value)
        if size > self.max_bytes:
            # Too large to fit within the byte budget; never cache it.
            self._remove_locked(key)
            return False
        self._remove_locked(key)
        self._entries[key] = _Entry(value, now, effective_ttl, size)
        self._entries.move_to_end(key)
        self._total_bytes += size
        self._evict_locked(now)
        return True

    def set(self, key: Hashable, value: Any, *, ttl: float | None = None) -> bool:
        size = self._size_of(value)
        with self._lock:
            return self._store_locked(key, value, self._now(), ttl, size)

    def invalidate(self, key: Hashable | None = None) -> None:
        """Drop one key (or the whole cache) and block stale in-flight writes."""
        with self._lock:
            if key is None:
                self._entries.clear()
                self._total_bytes = 0
                self._epoch += 1
                self._inflight.clear()
                return
            self._remove_locked(key)
            self._key_generations[key] = self._key_generations.get(key, 0) + 1
            # Detach any in-flight load so callers after the bust start a fresh
            # load; the old leader will not cache its result (generation check).
            self._inflight.pop(key, None)

    def clear(self) -> None:
        self.invalidate(None)

    def purge_expired(self) -> None:
        with self._lock:
            self._purge_expired_locked(self._now())

    def __len__(self) -> int:
        with self._lock:
            self._purge_expired_locked(self._now())
            return len(self._entries)

    def stats(self) -> dict[str, int]:
        with self._lock:
            self._purge_expired_locked(self._now())
            return {
                "entries": len(self._entries),
                "bytes": self._total_bytes,
                "max_entries": self.max_entries,
                "max_bytes": self.max_bytes,
            }

    async def get_or_load(
        self,
        key: Hashable,
        loader: Callable[[], Any],
        *,
        ttl: float | None = None,
    ) -> Any:
        """Return the cached value, or run `loader` once per key concurrently.

        Concurrent misses for the same key wait on the leader instead of issuing
        duplicate work (stampede protection). If the key is invalidated while a
        load is running, the leader still returns its result to current waiters
        but does not cache it, and new callers start a fresh load.
        """
        with self._lock:
            now = self._now()
            value = self._get_locked(key, _MISSING, now, ttl)
            if value is not _MISSING:
                return value
            generation = self._generation_locked(key)
            inflight = self._inflight.get(key)
            if inflight is None:
                inflight = _InFlight(generation)
                self._inflight[key] = inflight
                is_leader = True
            else:
                is_leader = False

        if not is_leader:
            await inflight.event.wait()
            if inflight.error is not None:
                raise inflight.error
            return inflight.value

        try:
            loaded = await loader()
        except BaseException as exc:
            with self._lock:
                inflight.error = exc
                if self._inflight.get(key) is inflight:
                    del self._inflight[key]
                inflight.event.set()
            raise

        with self._lock:
            if self._generation_locked(key) == inflight.generation:
                self._store_locked(key, loaded, self._now(), ttl)
            inflight.value = loaded
            if self._inflight.get(key) is inflight:
                del self._inflight[key]
            inflight.event.set()
        return loaded


_podcasts_cache = BoundedTTLCache(
    max_entries=PODCASTS_MAX_ENTRIES,
    max_bytes=PODCASTS_MAX_BYTES,
    ttl=PODCASTS_TTL,
)

_runtime_cache_lock = threading.RLock()

# Tables watched by the admin NOTIFY triggers whose changes can influence any
# cached public/admin payload. Unknown or unrelated tables (jobs,
# worker_heartbeats, job_events, admin_audit) are ignored.
CACHE_INVALIDATION_TABLES = frozenset({"podcasts", "sources", "episodes", "settings"})


def get_podcasts():
    return _podcasts_cache.get(_PODCASTS_KEY, None, ttl=PODCASTS_TTL)


def set_podcasts(data) -> None:
    _podcasts_cache.set(_PODCASTS_KEY, data, ttl=PODCASTS_TTL)


def bust_podcasts_cache() -> None:
    _podcasts_cache.invalidate(_PODCASTS_KEY)


def bust_placeholders_cache() -> None:
    """Clear the search-placeholder cache owned by ``main`` (if loaded)."""
    with _runtime_cache_lock:
        main_module: Any = sys.modules.get("main")
        if main_module is not None and hasattr(main_module, "_placeholders_cache"):
            main_module._placeholders_cache = None


def bust_pipeline_settings_caches() -> None:
    """Clear ``pipeline_settings``' in-memory copies (if the module is loaded)."""
    with _runtime_cache_lock:
        settings_module = sys.modules.get("pipeline_settings")
        if settings_module is None:
            return
        for attr in ("_cache", "_int_cache", "_string_cache"):
            if hasattr(settings_module, attr):
                setattr(settings_module, attr, None)


def bust_all_caches() -> None:
    """Clear every process-local TTL/dict cache.

    Safe to call from the Postgres LISTEN callback or any request thread, and
    idempotent: repeated busts simply leave the caches empty.
    """
    with _runtime_cache_lock:
        _podcasts_cache.clear()
        bust_placeholders_cache()
        bust_pipeline_settings_caches()


def invalidate_for_table(table: str | None) -> bool:
    """Invalidate cached data affected by a watched database table change.

    Called from ``admin_events._on_notify`` in every conductor process. Returns
    True when the table was relevant (and caches were busted), False otherwise.
    """
    if not isinstance(table, str):
        return False
    normalized = table.strip().lower()
    if normalized == "*" or normalized in CACHE_INVALIDATION_TABLES:
        bust_all_caches()
        return True
    return False


async def get_or_load_podcasts(loader):
    return await _podcasts_cache.get_or_load(_PODCASTS_KEY, loader, ttl=PODCASTS_TTL)
