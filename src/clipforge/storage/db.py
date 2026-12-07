"""SQLite connection management with WAL, foreign keys, and synchronous NORMAL.

Every connection is configured the same way so reads and writes across the
process agree on isolation and durability (RULE-22).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from clipforge.utils.paths import ensure_private_dir, ensure_private_file


def _connect(db_path: Path, *, durable: bool = False) -> sqlite3.Connection:
    """Open a SQLite connection with the project's mandatory pragmas.

    - WAL journal mode: readers don't block writers, writers don't block readers
    - foreign_keys=ON: referential integrity enforced by the database
    - synchronous=NORMAL: durable enough for WAL, not fsync-per-commit slow
    """
    ensure_private_dir(db_path.parent)
    conn = sqlite3.connect(str(db_path), timeout=30.0, isolation_level=None)
    try:
        ensure_private_file(db_path)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA synchronous=FULL" if durable else "PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA temp_store=MEMORY")
    except BaseException:
        conn.close()
        raise
    return conn


@contextmanager
def connect(db_path: Path, *, durable: bool = False) -> Generator[sqlite3.Connection, None, None]:
    """Context-managed SQLite connection that always closes and commits.

    Usage::

        with connect(db_path) as conn:
            conn.execute("INSERT ...")

    Commits on success, rolls back on exception. The underlying DBAPI
    isolation_level=None means autocommit; we manage explicit BEGIN/COMMIT.
    """
    conn = _connect(db_path, durable=durable)
    try:
        conn.execute("BEGIN")
        yield conn
        if conn.in_transaction:
            conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.close()


@contextmanager
def transaction(conn: sqlite3.Connection) -> Generator[None, None, None]:
    """Nested-style transaction block on an already-open connection.

    Commits on success, rolls back on exception. Safe to use inside `connect`.
    """
    try:
        conn.execute("BEGIN")
        yield
        if conn.in_transaction:
            conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
