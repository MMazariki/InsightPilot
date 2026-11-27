"""Read-only MCP server for exploring SQL databases (tools: list_tables, describe_table, sample_rows, run_query)."""

from __future__ import annotations

import argparse
import os


def main() -> None:
    parser = argparse.ArgumentParser(description="Read-only MCP server for SQL databases.")
    parser.add_argument(
        "--database-url",
        help="SQLAlchemy URL, e.g. sqlite:///C:/data/app.db or postgresql+psycopg://user:pw@host/db "
        "(defaults to $DATABASE_URL, then data/dbchat_sample.db)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        help="Per-query timeout in seconds (defaults to $MCP_DB_TIMEOUT_SECONDS, then 10)",
    )
    parser.add_argument(
        "--transport", choices=["stdio", "streamable-http"], default="stdio", help="MCP transport (default: stdio)"
    )
    args = parser.parse_args()
    if args.database_url:
        os.environ["DATABASE_URL"] = args.database_url
    if args.timeout is not None:
        if args.timeout <= 0:
            parser.error("--timeout must be greater than 0")
        os.environ["MCP_DB_TIMEOUT_SECONDS"] = str(args.timeout)

    from .server import mcp

    mcp.run(transport=args.transport)
