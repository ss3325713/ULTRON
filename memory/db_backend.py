"""Dual SQLite & PostgreSQL Backend Adapter for ULTRON.

Keeps SQLite (`sqlite3`) as the zero-configuration local default while seamlessly
supporting Render Managed PostgreSQL (`DATABASE_URL=postgresql://...`) via `psycopg`.

Design guarantees:
- Dialect-agnostic row objects (`CompatRow`) supporting key lookup, numeric indexing,
  `dict(row)`, `tuple(row)`, and `.get()`.
- Safe SQL `?` -> `%s` translation skipping quoted string literals and SQL comments.
- Shared DDL translation (`AUTOINCREMENT` -> `SERIAL`, `REAL` -> `DOUBLE PRECISION`,
  `BLOB` -> `BYTEA`) so schemas never drift between local SQLite and cloud Postgres.
- Lightweight thread-safe Postgres connection pool (max 4 connections) suited for
  modest single-instance cloud plans without exhausting DB connection limits.
"""

from collections.abc import Sequence
from contextlib import contextmanager
import queue
import re
import sqlite3
import threading
from typing import Any, Dict, Iterable, List, Optional, Tuple

try:
    import psycopg
    from psycopg.rows import tuple_row

    POSTGRES_AVAILABLE = True
    DBIntegrityError = (sqlite3.IntegrityError, psycopg.IntegrityError)
except ImportError:
    psycopg = None  # type: ignore[assignment]
    tuple_row = None  # type: ignore[assignment]
    POSTGRES_AVAILABLE = False
    DBIntegrityError = (sqlite3.IntegrityError,)


def normalize_database_url(raw_url: Optional[str]) -> str:
    cleaned = (raw_url or "").strip()
    if not cleaned:
        return ""
    if cleaned.startswith("postgres://"):
        cleaned = "postgresql://" + cleaned[len("postgres://"):]
    return cleaned


def is_postgres_url(raw_url: Optional[str]) -> bool:
    return normalize_database_url(raw_url).lower().startswith("postgresql://")


def is_postgres_conn(conn: Any) -> bool:
    return getattr(conn, "dialect", "sqlite") == "postgresql"


def translate_qmarks_to_pg(sql: str) -> str:
    """Translates SQLite `?` placeholders to `%s` while skipping string literals & comments."""
    out: List[str] = []
    n = len(sql)
    i = 0
    while i < n:
        ch = sql[i]
        # Single-quoted SQL string literal
        if ch == "'":
            out.append(ch)
            i += 1
            while i < n:
                c2 = sql[i]
                out.append(c2)
                i += 1
                if c2 == "'":
                    if i < n and sql[i] == "'":
                        out.append(sql[i])
                        i += 1
                    else:
                        break
            continue
        # Double-quoted identifier
        if ch == '"':
            out.append(ch)
            i += 1
            while i < n:
                c2 = sql[i]
                out.append(c2)
                i += 1
                if c2 == '"':
                    if i < n and sql[i] == '"':
                        out.append(sql[i])
                        i += 1
                    else:
                        break
            continue
        # Line comment `-- ...`
        if ch == "-" and i + 1 < n and sql[i + 1] == "-":
            while i < n and sql[i] != "\n":
                out.append(sql[i])
                i += 1
            continue
        # Block comment `/* ... */`
        if ch == "/" and i + 1 < n and sql[i + 1] == "*":
            out.append("/*")
            i += 2
            while i < n:
                if sql[i] == "*" and i + 1 < n and sql[i + 1] == "/":
                    out.append("*/")
                    i += 2
                    break
                out.append(sql[i])
                i += 1
            continue
        if ch == "?":
            out.append("%s")
            i += 1
            continue
        if ch == "%":
            out.append("%%")
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def split_sql_statements(script: str) -> List[str]:
    """Splits a SQL script on top-level `;` outside quotes and comments."""
    stmts: List[str] = []
    buf: List[str] = []
    n = len(script)
    i = 0
    while i < n:
        ch = script[i]
        if ch == "'":
            buf.append(ch)
            i += 1
            while i < n:
                c2 = script[i]
                buf.append(c2)
                i += 1
                if c2 == "'":
                    if i < n and script[i] == "'":
                        buf.append(script[i])
                        i += 1
                    else:
                        break
            continue
        if ch == '"':
            buf.append(ch)
            i += 1
            while i < n:
                c2 = script[i]
                buf.append(c2)
                i += 1
                if c2 == '"':
                    if i < n and script[i] == '"':
                        buf.append(script[i])
                        i += 1
                    else:
                        break
            continue
        if ch == "-" and i + 1 < n and script[i + 1] == "-":
            while i < n and script[i] != "\n":
                buf.append(script[i])
                i += 1
            continue
        if ch == "/" and i + 1 < n and script[i + 1] == "*":
            buf.append("/*")
            i += 2
            while i < n:
                if script[i] == "*" and i + 1 < n and script[i + 1] == "/":
                    buf.append("*/")
                    i += 2
                    break
                buf.append(script[i])
                i += 1
            continue
        if ch == ";":
            stmt = "".join(buf).strip()
            if stmt:
                stmts.append(stmt)
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        stmts.append(tail)
    return stmts


def ddl_sqlite_to_postgres(ddl_sql: str) -> str:
    """Translates portable ULTRON SQLite DDL syntax cleanly to PostgreSQL DDL."""
    out = re.sub(
        r"\bINTEGER\s+PRIMARY\s+KEY\s+AUTOINCREMENT\b",
        "SERIAL PRIMARY KEY",
        ddl_sql,
        flags=re.IGNORECASE,
    )
    out = re.sub(r"\bREAL\b", "DOUBLE PRECISION", out, flags=re.IGNORECASE)
    out = re.sub(r"\bBLOB\b", "BYTEA", out, flags=re.IGNORECASE)
    return out


class CompatRow:
    """sqlite3.Row-compatible wrapper supporting dict(row), tuple(row), row['col'], and row[0]."""

    __slots__ = ("_cols", "_vals", "_index_map")

    def __init__(self, cols: Sequence[str], vals: Sequence[Any]):
        self._cols = tuple(cols)
        self._vals = tuple(bytes(v) if isinstance(v, memoryview) else v for v in vals)
        self._index_map = {col: idx for idx, col in enumerate(self._cols)}

    def keys(self) -> Tuple[str, ...]:
        return self._cols

    def get(self, key: str, default: Any = None) -> Any:
        idx = self._index_map.get(key)
        return self._vals[idx] if idx is not None else default

    def __getitem__(self, key: Any) -> Any:
        if isinstance(key, (int, slice)):
            return self._vals[key]
        idx = self._index_map.get(key)
        if idx is None:
            raise KeyError(key)
        return self._vals[idx]

    def __iter__(self):
        return iter(self._vals)

    def __len__(self) -> int:
        return len(self._vals)

    def __repr__(self) -> str:
        return repr(dict(self))


class PostgresCompatCursor:
    """Cursor adapter translating `?` -> `%s` and returning CompatRow instances."""

    def __init__(self, raw_cursor):
        self._cur = raw_cursor
        self.lastrowid: Optional[int] = None

    @property
    def rowcount(self) -> int:
        return int(self._cur.rowcount)

    @property
    def description(self):
        return self._cur.description

    def execute(self, sql: str, params: Iterable[Any] = ()) -> "PostgresCompatCursor":
        pg_sql = translate_qmarks_to_pg(sql)
        param_tuple = tuple(params) if params is not None else ()
        if param_tuple:
            self._cur.execute(pg_sql, param_tuple)
        else:
            self._cur.execute(pg_sql)
        return self

    def executemany(self, sql: str, seq_of_params: Iterable[Iterable[Any]]) -> "PostgresCompatCursor":
        pg_sql = translate_qmarks_to_pg(sql)
        self._cur.executemany(pg_sql, [tuple(p) for p in seq_of_params])
        return self

    def executescript(self, script: str) -> "PostgresCompatCursor":
        for stmt in split_sql_statements(script):
            self._cur.execute(stmt)
        return self

    def _wrap(self, row: Optional[Tuple[Any, ...]]) -> Optional[CompatRow]:
        if row is None:
            return None
        cols = [d.name for d in (self._cur.description or ())]
        return CompatRow(cols, row)

    def fetchone(self) -> Optional[CompatRow]:
        return self._wrap(self._cur.fetchone())

    def fetchall(self) -> List[CompatRow]:
        rows = self._cur.fetchall()
        if not rows:
            return []
        cols = [d.name for d in (self._cur.description or ())]
        return [CompatRow(cols, r) for r in rows]

    def fetchmany(self, size: int = 1) -> List[CompatRow]:
        rows = self._cur.fetchmany(size)
        if not rows:
            return []
        cols = [d.name for d in (self._cur.description or ())]
        return [CompatRow(cols, r) for r in rows]

    def close(self):
        try:
            self._cur.close()
        except Exception:
            pass


class PostgresCompatConnection:
    """sqlite3.Connection-like pooled wrapper around a psycopg Connection."""

    dialect = "postgresql"

    def __init__(self, pool: "PostgresConnectionPool", raw_conn):
        self._pool = pool
        self._raw = raw_conn
        self._returned = False

    def cursor(self) -> PostgresCompatCursor:
        return PostgresCompatCursor(self._raw.cursor())

    def execute(self, sql: str, params: Iterable[Any] = ()) -> PostgresCompatCursor:
        cur = self.cursor()
        return cur.execute(sql, params)

    def executescript(self, script: str) -> None:
        cur = self.cursor()
        try:
            cur.executescript(script)
        finally:
            cur.close()

    def commit(self) -> None:
        self._raw.commit()

    def rollback(self) -> None:
        self._raw.rollback()

    def close(self) -> None:
        if self._returned:
            return
        self._returned = True
        self._pool.release(self._raw)

    def __enter__(self) -> "PostgresCompatConnection":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        try:
            if exc_type is None:
                self._raw.commit()
            else:
                self._raw.rollback()
        finally:
            self.close()


class PostgresConnectionPool:
    """Thread-safe bounded pool of psycopg connections for a single MemoryDB."""

    def __init__(self, dsn: str, max_size: int = 4, connect_timeout: int = 10):
        if not POSTGRES_AVAILABLE or psycopg is None:
            raise RuntimeError(
                "PostgreSQL DATABASE_URL configured, but `psycopg[binary]` is not installed."
            )
        self.dsn = normalize_database_url(dsn)
        self.connect_timeout = connect_timeout
        self._pool: "queue.LifoQueue[Any]" = queue.LifoQueue(maxsize=max_size)
        self._lock = threading.Lock()
        self._closed = False

    def _open_raw(self):
        return psycopg.connect(
            self.dsn,
            connect_timeout=self.connect_timeout,
            row_factory=tuple_row,
            autocommit=False,
        )

    def borrow(self) -> PostgresCompatConnection:
        while True:
            try:
                raw = self._pool.get_nowait()
            except queue.Empty:
                raw = self._open_raw()
                return PostgresCompatConnection(self, raw)

            # Health-check recycled connection cleanly before handing to caller
            try:
                if getattr(raw, "closed", False) or getattr(raw, "broken", False):
                    try:
                        raw.close()
                    except Exception:
                        pass
                    continue
                raw.rollback()
                with raw.cursor() as chk:
                    chk.execute("SELECT 1")
                raw.rollback()
                return PostgresCompatConnection(self, raw)
            except Exception:
                try:
                    raw.close()
                except Exception:
                    pass

    def release(self, raw) -> None:
        if self._closed or getattr(raw, "closed", False) or getattr(raw, "broken", False):
            try:
                raw.close()
            except Exception:
                pass
            return
        try:
            raw.rollback()
            self._pool.put_nowait(raw)
        except Exception:
            try:
                raw.close()
            except Exception:
                pass

    def close_all(self) -> None:
        with self._lock:
            self._closed = True
            while True:
                try:
                    raw = self._pool.get_nowait()
                except queue.Empty:
                    break
                try:
                    raw.close()
                except Exception:
                    pass


def insert_returning_id(conn: Any, sql: str, params: Iterable[Any] = ()) -> int:
    """Executes an INSERT and returns the integer primary key id cleanly across SQLite & PostgreSQL."""
    if is_postgres_conn(conn):
        trimmed = sql.strip().rstrip(";")
        if "returning " not in trimmed.lower():
            trimmed = f"{trimmed} RETURNING id"
        cur = conn.execute(trimmed, params)
        row = cur.fetchone()
        return int(row[0])
    cur = conn.execute(sql, params)
    return int(cur.lastrowid)


def get_table_columns(conn: Any, table: str) -> set[str]:
    """Lists existing column names on a table cleanly across SQLite & PostgreSQL."""
    if is_postgres_conn(conn):
        rows = conn.execute(
            """SELECT column_name
               FROM information_schema.columns
               WHERE table_schema = current_schema() AND table_name = ?""",
            (table,),
        ).fetchall()
        return {str(r[0]) for r in rows}
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    return {str(r["name"]) for r in rows}


def ensure_table_column(conn: Any, table: str, column: str, sqlite_definition: str) -> None:
    """Idempotently adds a column without aborting open PostgreSQL transactions."""
    cols = get_table_columns(conn, table)
    if column in cols:
        return
    definition = ddl_sqlite_to_postgres(sqlite_definition) if is_postgres_conn(conn) else sqlite_definition
    conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
