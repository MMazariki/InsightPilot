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

ANALYST_MAX_TOKENS = 1500
SQL_MAX_TOKENS = 2048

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
        stuck = _current["client"] is not None and _current["client"].broken
        if _current["key"] != key or stuck:
            if _current["client"] is not None:
                old = _current["client"]
                if stuck:   # it may take a while to close: do not wait for it
                    threading.Thread(target=old.close, daemon=True).start()
                else:
                    old.close()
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
                 # num_predict: without a cap a 7B model can loop for many minutes.
                 options={"temperature": config["temperature"], "num_ctx": config["num_ctx"],
                          "num_predict": SQL_MAX_TOKENS},
                 rows_for_model=config["rows_for_model"])


# ------------------------------------------------------------ analyst team

def analyst_chat(config, api_key=""):
    """``chat(messages) -> str`` for the analyst model (JSON replies)."""

    from src import llm

    block = dict(config["analyst"])
    # Without a cap a small model can loop inside a JSON reply for many
    # minutes (seen with qwen2.5:7b: 14,000 tokens of a writer reply).
    block["max_output_tokens"] = block.get("max_output_tokens") or ANALYST_MAX_TOKENS
    return lambda messages: llm.chat_once(block, messages, api_key)


def semantic_model(config):
    from src.dbchat.analyst import semantic

    return semantic.parse(config.get("semantic_model") or "")


def sql_agent_for(config, mcp):
    """The SQL agent as one blocking call, for the lead analyst's extra
    question: ``ask(question) -> {"content", "table"}``."""

    from src.dbchat.agent import Agent, user_message

    def ask(question):
        agent = make_agent(dict(config, max_tool_rounds=min(config["max_tool_rounds"], 8)), mcp)
        conversation = [Agent.system_message(mcp.dialect, mcp.instructions,
                                             config["database_notes"]),
                        {k: v for k, v in user_message(question).items() if k != "question"}]
        content, table, error = "", None, ""
        for event in agent.run(config["model"], conversation):
            if event["type"] == "done":
                content = event["content"]
            elif event["type"] == "error":
                error = event["message"]
            elif event["type"] == "tool_result" and event["name"] == "run_query" and event["ok"]:
                result = event["result"]
                if isinstance(result, dict) and result.get("columns"):
                    table = {"columns": result["columns"], "rows": result["rows"][:30]}
        return {"content": content, "table": table, "error": error}

    return ask


def make_team(config, mcp, catalog, api_key="", tables=(), translate=None, today=None):
    """An ``AnalystTeam`` over the shared MCP connection."""

    from src.dbchat.analyst.engine import Engine
    from src.dbchat.analyst.team import AnalystTeam

    def run(sql, params, limit):
        return mcp.call("run_query", {"sql": sql, "params": params, "limit": limit})

    engine = Engine(run, semantic_model(config), mcp.dialect, max_rows=config["max_rows"])
    return AnalystTeam(engine, chat=analyst_chat(config, api_key), today=today,
                       sql_agent=sql_agent_for(config, mcp) if config["analyst_sql_check"]
                       else None,
                       max_drill=config["analyst_drilldowns"],
                       sql_checks=1 if config["analyst_sql_check"] else 0,
                       tables=tables, translate=translate, catalog=catalog)
