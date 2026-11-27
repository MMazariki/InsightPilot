"""Database access layer: connection setup and read-only query execution."""

from __future__ import annotations

import os
import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import DBAPIError, StatementError

DEFAULT_SAMPLE_DB = Path(__file__).resolve().parents[3] / "data" / "dbchat_sample.db"
MAX_ROWS = int(os.environ.get("MCP_DB_MAX_ROWS", "200"))

# Only statements starting with one of these keywords are allowed.
_ALLOWED_PREFIXES = ("select", "with", "explain")
_COMMENT_RE = re.compile(r"--[^\n]*|/\*.*?\*/", re.DOTALL)


class QueryRejected(ValueError):
    """Raised when a query is not allowed by the read-only policy."""


class QueryFailed(RuntimeError):
    """The database rejected the query (syntax error, unknown column, ...); message is safe to show."""


class QueryTimeout(TimeoutError):
    """Raised when a query runs longer than the configured timeout."""


def timeout_seconds() -> float:
    """Per-query time limit, from MCP_DB_TIMEOUT_SECONDS (default 10s)."""
    value = float(os.environ.get("MCP_DB_TIMEOUT_SECONDS", "10"))
    if value <= 0:
        raise ValueError("MCP_DB_TIMEOUT_SECONDS must be greater than 0")
    return value


# Error text each database uses when it cancels a statement for running too long.
_TIMEOUT_MARKERS = (
    "statement timeout",  # PostgreSQL (SQLSTATE 57014)
    "maximum statement execution time exceeded",  # MySQL (error 3024)
    "max_statement_time exceeded",  # MariaDB (error 1969)
)


def _is_timeout_error(exc: DBAPIError) -> bool:
    message = str(exc.orig).lower()
    return any(marker in message for marker in _TIMEOUT_MARKERS)


@dataclass
class QueryResult:
    columns: list[str]
    rows: list[list[Any]]
    truncated: bool


def _build_engine(url_str: str) -> Engine:
    url = make_url(url_str)
    if url.get_backend_name() == "sqlite":
        db_path = url.database
        if not db_path or db_path == ":memory:":
            raise ValueError("Provide a SQLite file path, e.g. sqlite:///C:/data/app.db")
        if not Path(db_path).exists():
            raise FileNotFoundError(f"SQLite database not found: {db_path}")
        # Open the file in read-only mode at the driver level.
        uri = f"file:{Path(db_path).resolve().as_posix()}?mode=ro"
        return create_engine("sqlite://", creator=lambda: sqlite3.connect(uri, uri=True))
    return create_engine(url, pool_pre_ping=True)


def get_database_url() -> str:
    return os.environ.get("DATABASE_URL") or f"sqlite:///{DEFAULT_SAMPLE_DB.as_posix()}"


_engine: Engine | None = None


def engine() -> Engine:
    global _engine
    if _engine is None:
        _engine = _build_engine(get_database_url())
    return _engine


def validate_query(sql: str) -> str:
    """Allow a single SELECT / WITH / EXPLAIN statement only."""
    stripped = _COMMENT_RE.sub(" ", sql).strip().rstrip(";").strip()
    if not stripped:
        raise QueryRejected("Query is empty.")
    if ";" in stripped:
        raise QueryRejected("Only a single statement is allowed (found ';').")
    if not stripped.lower().startswith(_ALLOWED_PREFIXES):
        raise QueryRejected("Only SELECT, WITH or EXPLAIN queries are allowed (read-only server).")
    return stripped


def run_read_only(sql: str, params: dict[str, Any] | None = None, limit: int = MAX_ROWS) -> QueryResult:
    sql = validate_query(sql)
    limit = max(1, min(limit, MAX_ROWS))
    timeout = timeout_seconds()
    eng = engine()
    dialect = eng.dialect.name
    is_mariadb = dialect == "mariadb" or getattr(eng.dialect, "is_mariadb", False)
    sqlite_timed_out = False
    with eng.connect() as conn:
        raw = conn.connection.dbapi_connection
        trans = conn.begin()
        try:
            # Defense in depth: ask the database itself to refuse writes,
            # and to cancel the statement once the timeout is reached.
            if dialect == "postgresql":
                conn.execute(text("SET TRANSACTION READ ONLY"))
                conn.execute(text(f"SET LOCAL statement_timeout = {int(timeout * 1000)}"))
            elif dialect in ("mysql", "mariadb"):
                conn.execute(text("SET SESSION TRANSACTION READ ONLY"))
                if is_mariadb:
                    conn.execute(text(f"SET SESSION max_statement_time = {timeout:.3f}"))
                else:
                    conn.execute(text(f"SET SESSION MAX_EXECUTION_TIME = {int(timeout * 1000)}"))
            elif dialect == "sqlite":
                deadline = time.monotonic() + timeout

                def _abort_if_late() -> int:
                    nonlocal sqlite_timed_out
                    sqlite_timed_out = time.monotonic() > deadline
                    return 1 if sqlite_timed_out else 0  # non-zero interrupts the query

                raw.set_progress_handler(_abort_if_late, 10_000)
            try:
                result = conn.execute(text(sql), params or {})
                columns = list(result.keys())
                fetched = result.fetchmany(limit + 1)
            except StatementError as e:
                if isinstance(e, DBAPIError) and (sqlite_timed_out or _is_timeout_error(e)):
                    raise QueryTimeout(
                        f"Query cancelled after {timeout:g}s timeout. Narrow it down "
                        "(add WHERE filters, LIMIT, or aggregate) and try again."
                    ) from None
                # Hand the database's own message back so the caller can fix the SQL.
                raise QueryFailed(f"Database error: {str(e.orig or e).strip()}") from None
        finally:
            if dialect == "sqlite":
                raw.set_progress_handler(None, 0)
            trans.rollback()  # never commit anything
    truncated = len(fetched) > limit
    rows = [[_jsonable(v) for v in row] for row in fetched[:limit]]
    return QueryResult(columns=columns, rows=rows, truncated=truncated)


def _jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"<{len(bytes(value))} bytes>"
    return str(value)


def list_tables() -> dict[str, list[str]]:
    insp = inspect(engine())
    return {"tables": sorted(insp.get_table_names()), "views": sorted(insp.get_view_names())}


def describe_table(table: str) -> dict[str, Any]:
    insp = inspect(engine())
    known = set(insp.get_table_names()) | set(insp.get_view_names())
    if table not in known:
        raise ValueError(f"Unknown table '{table}'. Known: {', '.join(sorted(known))}")
    pk = insp.get_pk_constraint(table).get("constrained_columns", [])
    columns = [
        {
            "name": c["name"],
            "type": str(c["type"]),
            "nullable": c.get("nullable", True),
            "primary_key": c["name"] in pk,
            "default": None if c.get("default") is None else str(c["default"]),
        }
        for c in insp.get_columns(table)
    ]
    foreign_keys = [
        {
            "columns": fk["constrained_columns"],
            "references": f"{fk['referred_table']}({', '.join(fk['referred_columns'])})",
        }
        for fk in insp.get_foreign_keys(table)
    ]
    indexes = [
        {"name": ix["name"], "columns": ix["column_names"], "unique": bool(ix.get("unique"))}
        for ix in insp.get_indexes(table)
    ]
    return {"table": table, "columns": columns, "foreign_keys": foreign_keys, "indexes": indexes}


def quote_identifier(name: str) -> str:
    return engine().dialect.identifier_preparer.quote(name)
