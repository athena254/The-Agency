"""Shared SQLite immediate-transaction helper for owner and human board stores.

Extracted from ``ConversationStore._connect`` / ``_transaction`` so both the
legacy owner pilot database and the isolated durable workspace database share
one atomic transaction primitive without sharing database handles or
principals.
"""

from __future__ import annotations

import asyncio
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

from agency.admission.models import PilotError

_T = TypeVar("_T")


def connect_sqlite(db_path: str | Path, *, timeout: float = 5.0) -> sqlite3.Connection:
    """Open one isolated autocommit SQLite connection with row factory and busy timeout."""
    conn = sqlite3.connect(str(db_path), timeout=timeout, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout={int(timeout * 1000)}")
    return conn


def run_sqlite_transaction(
    db_path: str | Path,
    work: Callable[[sqlite3.Connection], _T],
    *,
    timeout: float = 5.0,
) -> _T:
    """Execute ``work`` inside one ``BEGIN IMMEDIATE`` / ``COMMIT`` transaction.

    Rolls back cleanly on any exception. ``PilotError`` propagates unchanged;
    SQLite/OS/value errors are mapped to ``PilotError('store')`` so raw driver
    details never leak.
    """
    conn: sqlite3.Connection | None = None
    in_tx = False
    try:
        conn = connect_sqlite(db_path, timeout=timeout)
        conn.execute("BEGIN IMMEDIATE")
        in_tx = True
        result = work(conn)
        conn.execute("COMMIT")
        in_tx = False
        return result
    except PilotError:
        if conn is not None and in_tx:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
        raise
    except (sqlite3.Error, OSError, ValueError):
        if conn is not None and in_tx:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
        raise PilotError("store") from None
    finally:
        if conn is not None:
            conn.close()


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
    "run_sqlite_transaction",
]
