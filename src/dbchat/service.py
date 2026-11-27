"""Settings -> the shared MCP connection and the agent, for the DBChat page.

One MCP server process serves every browser session. It is replaced when
the database address, password or limits change in Admin -> DBChat.
"""

import threading
from pathlib import Path

from src.dbchat.agent import Agent
from src.dbchat.mcp_client import McpClient
from src.dbchat.ollama import OllamaChat

ROOT = Path(__file__).resolve().parents[2]
SERVER_LOG = ROOT / "logs" / "dbchat-mcp.log"

_lock = threading.Lock()
_current = {"key": None, "client": None}


def full_url(database_url, password=""):
    """The address with the saved password filled in, if it has none.
    Without a password, PostgreSQL reads it from pgpass.conf."""

    if not password:
        return database_url
    from sqlalchemy.engine import make_url

    url = make_url(database_url)
    if url.password:
        return database_url
    return url.set(password=password).render_as_string(hide_password=False)


def display_url(database_url):
    """The address with any password hidden, for the page and logs."""

    try:
        from sqlalchemy.engine import make_url

        return make_url(database_url).render_as_string(hide_password=True)
    except Exception:
        return "(invalid address)"


def url_problem(database_url):
    """"" when the address can be parsed, else what is wrong with it."""

    try:
        from sqlalchemy.engine import make_url

        url = make_url(database_url)
    except Exception:
        return ("The database address is not a valid SQLAlchemy URL, e.g. "
                "postgresql+psycopg://user@localhost:5432/shop or "
                "sqlite:///C:/data/app.db.")
    if url.get_backend_name() not in ("postgresql", "sqlite", "mysql", "mariadb", "mssql"):
        return f"Unsupported database type: {url.get_backend_name()}."
    return ""


def client(config, password=""):
    """The shared ``McpClient`` for these settings (started on first use)."""

    key = (full_url(config["database_url"], password), config["max_rows"],
           config["query_timeout"])
    with _lock:
        if _current["key"] != key:
            if _current["client"] is not None:
                _current["client"].close()
            _current["client"] = McpClient(key[0], SERVER_LOG, max_rows=key[1],
                                           timeout_seconds=key[2])
            _current["key"] = key
        return _current["client"]


def reset():
    """Stop the server; the next use starts a new one."""

    with _lock:
        if _current["client"] is not None:
            _current["client"].close()
        _current["client"], _current["key"] = None, None


def make_agent(config, mcp):
    llm = OllamaChat(config["ollama_url"], timeout=config["answer_timeout"],
                     keep_alive=config["keep_alive"])
    return Agent(llm, mcp.call, mcp.ollama_tools(), max_rounds=config["max_tool_rounds"],
                 options={"temperature": config["temperature"], "num_ctx": config["num_ctx"]},
                 rows_for_model=config["rows_for_model"])
