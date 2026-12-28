"""
Shared TTL cache for the public /podcasts endpoint.

Lives in its own module (rather than main.py) so admin podcast/source actions
can bust the cache from wherever config changes, without a circular import on
main.
"""

import time

PODCASTS_TTL = 600.0
_podcasts_cache: dict = {"data": None, "fetched_at": 0.0}


def get_podcasts():
    if (
        _podcasts_cache["data"] is not None
        and time.monotonic() - _podcasts_cache["fetched_at"] < PODCASTS_TTL
    ):
        return _podcasts_cache["data"]
    return None


def set_podcasts(data) -> None:
    _podcasts_cache["data"] = data
    _podcasts_cache["fetched_at"] = time.monotonic()


def bust_podcasts_cache() -> None:
    _podcasts_cache["data"] = None
    _podcasts_cache["fetched_at"] = 0.0
