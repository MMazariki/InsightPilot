"""MCP server definition: tools, resources and prompts."""

from __future__ import annotations

import json
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from . import db

mcp = MCPServer(
    name="db-explorer",
    instructions=(
        "Read-only access to a SQL database. Start with list_tables, then describe_table "
        "for the tables you need, then run_query with a single SELECT. Results are capped "
        f"at {db.MAX_ROWS} rows and queries are cancelled after {db.timeout_seconds():g} seconds; "
        "aggregate and filter in SQL instead of fetching everything."
    ),
)

READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)


@mcp.tool(annotations=READ_ONLY)
def list_tables() -> dict[str, list[str]]:
    """List all tables and views in the connected database."""
    return db.list_tables()


@mcp.tool(annotations=READ_ONLY)
def describe_table(table: str) -> dict[str, Any]:
    """Show columns (name, type, nullability, primary key), foreign keys and indexes of a table."""
    try:
        return db.describe_table(table)
    except ValueError as e:  # unknown table: the message lists the known ones
        return {"error": str(e)}


@mcp.tool(annotations=READ_ONLY)
def sample_rows(table: str, limit: int = 5) -> dict[str, Any]:
    """Return the first few rows of a table to see what the data looks like."""
    try:
        db.describe_table(table)  # validates the table name exists
        result = db.run_read_only(f"SELECT * FROM {db.quote_identifier(table)}", limit=min(limit, 50))
    except (ValueError, db.QueryTimeout, db.QueryFailed) as e:
        return {"error": str(e)}
    return {"columns": result.columns, "rows": result.rows, "truncated": result.truncated}


@mcp.tool(annotations=READ_ONLY)
def run_query(sql: str, params: dict[str, Any] | None = None, limit: int = 100) -> dict[str, Any]:
    """Run a single read-only SQL query (SELECT / WITH / EXPLAIN).

    Use named parameters like :name in the SQL and pass values in `params`.
    Results are capped at `limit` rows (server max applies).
    """
    try:
        result = db.run_read_only(sql, params, limit)
    except (db.QueryRejected, db.QueryTimeout, db.QueryFailed) as e:
        return {"error": str(e)}
    return {
        "columns": result.columns,
        "rows": result.rows,
        "row_count": len(result.rows),
        "truncated": result.truncated,
    }


@mcp.resource("db://schema", name="schema", description="Full schema of every table", mime_type="application/json")
def schema_resource() -> str:
    names = db.list_tables()
    return json.dumps([db.describe_table(t) for t in names["tables"] + names["views"]], indent=2)


@mcp.prompt(description="Explore the database and summarize what it contains")
def explore_database() -> str:
    return (
        "Explore this database: list the tables, describe the important ones, look at a few sample "
        "rows, and explain in plain language what the data represents, how the tables relate, and "
        "three interesting questions it could answer (with the SQL for each)."
    )
