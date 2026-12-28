from contextlib import asynccontextmanager
from collections import deque


class FakePool:
    """Small asyncpg-like test double with queued results and call capture."""

    def __init__(
        self,
        *,
        fetch_results=None,
        fetchrow_results=None,
        fetchval_results=None,
        execute_result="OK",
        fetch_error=None,
    ):
        self.fetch_results = deque(fetch_results or [])
        self.fetchrow_results = deque(fetchrow_results or [])
        self.fetchval_results = deque(fetchval_results or [])
        self.execute_result = execute_result
        self.fetch_error = fetch_error
        self.fetch_calls = []
        self.fetchrow_calls = []
        self.fetchval_calls = []
        self.execute_calls = []

    def _next(self, queue, default=None):
        if not queue:
            return default
        item = queue.popleft()
        if isinstance(item, BaseException):
            raise item
        if callable(item):
            return item()
        return item

    async def fetch(self, sql, *args):
        self.fetch_calls.append((sql, args))
        if self.fetch_error:
            raise self.fetch_error
        return self._next(self.fetch_results, [])

    async def fetchrow(self, sql, *args):
        self.fetchrow_calls.append((sql, args))
        if self.fetch_error:
            raise self.fetch_error
        return self._next(self.fetchrow_results, None)

    async def fetchval(self, sql, *args):
        self.fetchval_calls.append((sql, args))
        if self.fetch_error:
            raise self.fetch_error
        return self._next(self.fetchval_results, None)

    async def execute(self, sql, *args):
        self.execute_calls.append((sql, args))
        if callable(self.execute_result):
            return self.execute_result(sql, args)
        return self.execute_result

    @asynccontextmanager
    async def acquire(self):
        yield self

    @asynccontextmanager
    async def transaction(self):
        yield


class FakeConn:
    def __init__(self, *, fetchrow_results=None, fetchval_results=None, execute_result="OK"):
        self.fetchrow_results = deque(fetchrow_results or [])
        self.fetchval_results = deque(fetchval_results or [])
        self.execute_result = execute_result
        self.fetchrow_calls = []
        self.fetchval_calls = []
        self.execute_calls = []
        self.executemany_calls = []

    def _next(self, queue):
        if not queue:
            return None
        item = queue.popleft()
        if isinstance(item, BaseException):
            raise item
        return item

    async def fetchrow(self, sql, *args):
        self.fetchrow_calls.append((sql, args))
        return self._next(self.fetchrow_results)

    async def fetch(self, sql, *args):
        return []

    async def fetchval(self, sql, *args):
        self.fetchval_calls.append((sql, args))
        return self._next(self.fetchval_results)

    async def execute(self, sql, *args):
        self.execute_calls.append((sql, args))
        return self.execute_result

    async def executemany(self, sql, args):
        self.executemany_calls.append((sql, args))
        return "INSERT 0 0"

    @asynccontextmanager
    async def transaction(self):
        yield


class ConnectionPool:
    """Pool whose acquire() returns a single FakeConn."""

    def __init__(self, conn):
        self.conn = conn

    @asynccontextmanager
    async def acquire(self):
        yield self.conn
