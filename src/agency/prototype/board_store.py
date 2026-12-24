"""Shared SQLite immediate-transaction helper for owner and human board stores.

Extracted from ``ConversationStore._connect`` / ``_transaction`` so both the
legacy owner pilot database and the isolated durable workspace database share
one atomic transaction primitive without sharing database handles or
principals.
"""

from __future__ import annotations

import asyncio
import sqlite3
import time
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

from agency.admission.models import PilotError

_T = TypeVar("_T")

# Bounded retry for a transient write lock: a busy database is retried a few
# times, a real SQLite error is never retried.
_BUSY_RETRIES = 3
_BUSY_RETRY_DELAY = 0.05


def _is_readonly_error(exc: sqlite3.Error) -> bool:
    """True only for SQLITE_READONLY, never for a real write failure."""
    code = getattr(exc, "sqlite_errorcode", None)
    if isinstance(code, int):
        return (code & 0xFF) == sqlite3.SQLITE_READONLY
    text = str(exc).lower()
    return "readonly" in text or "read-only" in text


def connect_sqlite(db_path: str | Path, *, timeout: float = 5.0) -> sqlite3.Connection:
    """Open one isolated autocommit SQLite connection with pinned durability pragmas.

    Durability is never assumed: WAL lets readers and one writer proceed
    concurrently, ``synchronous=FULL`` keeps committed transactions crash-safe,
    and ``foreign_keys=ON`` enforces referential integrity per connection.
    A read-only database cannot switch journal mode; it keeps its existing mode
    so reads still work.
    """
    conn = sqlite3.connect(str(db_path), timeout=timeout, isolation_level=None)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout={int(timeout * 1000)}")
        try:
            conn.execute("PRAGMA journal_mode=WAL")
        except sqlite3.OperationalError as exc:
            if not _is_readonly_error(exc):
                raise
        conn.execute("PRAGMA synchronous=FULL")
        conn.execute("PRAGMA foreign_keys=ON")
    except sqlite3.Error:
        conn.close()
        raise
    return conn


def _rollback(conn: sqlite3.Connection | None, in_tx: bool) -> None:
    if conn is not None and in_tx:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass


def _is_busy_error(exc: sqlite3.Error) -> bool:
    """True only for SQLITE_BUSY / SQLITE_LOCKED, never for a real error."""
    code = getattr(exc, "sqlite_errorcode", None)
    if code is not None:
        return (code & 0xFF) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
    text = str(exc).lower()
    return "locked" in text or "busy" in text


def _begin(conn: sqlite3.Connection, begin: str, *, retries: int) -> None:
    """Start a transaction, retrying only transient lock contention."""
    while True:
        try:
            conn.execute(begin)
            return
        except sqlite3.OperationalError as exc:
            if retries <= 0 or not _is_busy_error(exc):
                raise
            retries -= 1
            time.sleep(_BUSY_RETRY_DELAY)


def _commit(conn: sqlite3.Connection, *, retries: int) -> None:
    """Commit the open transaction, retrying only transient lock contention.

    A busy COMMIT leaves the transaction open in SQLite, so retrying COMMIT is
    safe; the work function itself is never re-run. A real error is raised at
    once and the caller rolls back.
    """
    while True:
        try:
            conn.execute("COMMIT")
            return
        except sqlite3.OperationalError as exc:
            if retries <= 0 or not _is_busy_error(exc):
                raise
            retries -= 1
            time.sleep(_BUSY_RETRY_DELAY)


def _run_in_transaction(
    db_path: str | Path,
    work: Callable[[sqlite3.Connection], _T],
    *,
    begin: str,
    timeout: float,
    busy_retries: int,
) -> _T:
    conn: sqlite3.Connection | None = None
    in_tx = False
    try:
        conn = connect_sqlite(db_path, timeout=timeout)
        _begin(conn, begin, retries=busy_retries)
        in_tx = True
        result = work(conn)
        _commit(conn, retries=busy_retries)
        in_tx = False
        return result
    except PilotError:
        _rollback(conn, in_tx)
        raise
    except (sqlite3.Error, OSError, ValueError):
        _rollback(conn, in_tx)
        raise PilotError("store") from None
    finally:
        if conn is not None:
            conn.close()


def run_sqlite_transaction(
    db_path: str | Path,
    work: Callable[[sqlite3.Connection], _T],
    *,
    timeout: float = 5.0,
) -> _T:
    """Execute ``work`` inside one ``BEGIN IMMEDIATE`` / ``COMMIT`` transaction.

    A transient ``SQLITE_BUSY``/``SQLITE_LOCKED`` on the write lock is retried a
    bounded number of times; ``work`` itself is never re-run. Rolls back cleanly
    on any exception. ``PilotError`` propagates unchanged; SQLite/OS/value errors
    are mapped to ``PilotError('store')`` so raw driver details never leak.
    """
    return _run_in_transaction(
        db_path,
        work,
        begin="BEGIN IMMEDIATE",
        timeout=timeout,
        busy_retries=_BUSY_RETRIES,
    )


def run_sqlite_read(
    db_path: str | Path,
    work: Callable[[sqlite3.Connection], _T],
    *,
    timeout: float = 5.0,
) -> _T:
    """Execute read-only ``work`` inside one deferred ``BEGIN`` / ``COMMIT`` transaction.

    Deferred means no lock is taken until the first query and, in WAL mode, the
    reader gets a consistent snapshot without ever taking the write lock, so
    readers never serialize against writers. Error mapping matches the write path.
    """
    return _run_in_transaction(db_path, work, begin="BEGIN", timeout=timeout, busy_retries=0)


class SqliteBoardTx:
    """Reusable async transaction runner bound to one isolated SQLite file."""

    def __init__(self, db_path: str | Path) -> None:
        raw = str(db_path)
        if not raw.strip() or raw == ":memory:":
            raise PilotError("invalid_request")
        self._db_path = raw
        self._gate = asyncio.Lock()
        self._ready = False

    @property
    def db_path(self) -> str:
        return self._db_path

    def initialize_schema(self, schema: str) -> None:
        conn = connect_sqlite(self._db_path)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(schema)
            self._ready = True
        except sqlite3.Error:
            raise PilotError("store") from None
        finally:
            conn.close()

    async def initialize(self, schema: str) -> None:
        async with self._gate:
            if not self._ready:
                await asyncio.to_thread(self.initialize_schema, schema)

    def write_sync(self, work: Callable[[sqlite3.Connection], _T]) -> _T:
        if not self._ready:
            raise PilotError("store")
        return run_sqlite_transaction(self._db_path, work)

    async def write(self, work: Callable[[sqlite3.Connection], _T]) -> _T:
        async with self._gate:
            if not self._ready:
                raise PilotError("store")
            return await asyncio.to_thread(run_sqlite_transaction, self._db_path, work)


__all__ = [
    "SqliteBoardTx",
    "connect_sqlite",
    "run_sqlite_read",
    "run_sqlite_transaction",
]
