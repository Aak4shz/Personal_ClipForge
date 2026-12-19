"""SQLite connection management with WAL, foreign keys, and synchronous NORMAL.

Every connection is configured the same way so reads and writes across the
process agree on isolation and durability (RULE-22).
"""

from __future__ import annotations

import os
import sqlite3
import stat
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from clipforge.core.errors import UsageError
from clipforge.utils.paths import ensure_private_dir


def _connect(db_path: Path, *, durable: bool = False) -> sqlite3.Connection:
    """Open a SQLite connection with the project's mandatory pragmas.

    - WAL journal mode: readers don't block writers, writers don't block readers
    - foreign_keys=ON: referential integrity enforced by the database
    - synchronous=NORMAL: durable enough for WAL, not fsync-per-commit slow
    """
    ensure_private_dir(db_path.parent)
    try:
        # Opening and closing an existing database outside SQLite can drop its locks.
        for suffix in ("-journal", "-wal", "-shm", ""):
            path = db_path.with_name(db_path.name + suffix)
            try:
                info = path.lstat()
            except FileNotFoundError:
                if suffix:
                    continue
                try:
                    os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
                except FileExistsError:
                    info = path.lstat()
                else:
                    continue
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise UsageError(what=f"expected a regular database file with one link: {path}")
            if info.st_uid != os.geteuid():
                raise UsageError(what=f"database file is owned by another user: {path}")
            if info.st_mode & 0o077:
                os.chmod(path, 0o600, follow_symlinks=False)
    except OSError as exc:
        raise UsageError(what=f"cannot prepare database: {db_path}", meaning=str(exc)) from exc
    conn = sqlite3.connect(
        db_path.absolute().as_uri() + "?mode=rw", uri=True, timeout=30.0, isolation_level=None
    )
    try:
        conn.execute("PRAGMA trusted_schema=OFF")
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
