"""DBChat: the read-only MCP server, the tool-calling loop, its settings and
the page. No Ollama needed: the model is scripted (``FakeLLM``) and the
database is a fresh copy of the SQLite sample (scripts/create_dbchat_sample_db.py)."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from src import settings as app_settings
from src.dbchat import service
from src.dbchat.agent import NUDGE, Agent
from src.dbchat.mcp_client import McpClient

from conftest import sign_in

ROOT = Path(__file__).resolve().parents[1]


class FakeLLM:
    """Plays back scripted replies; each reply is ``(text, [tool calls])``."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.seen = []

    def chat(self, model, messages, tools=None, options=None, stream=True):
        self.seen.append([dict(m) for m in messages])
        text, calls = self.replies.pop(0)
        if text:
            yield {"message": {"role": "assistant", "content": text}}
        if calls:
            yield {"message": {"role": "assistant", "content": "", "tool_calls": calls}}
        yield {"done": True}


def tool_call(name, **args):
    return {"function": {"name": name, "arguments": args}}


@pytest.fixture(scope="module")
def sample_db(tmp_path_factory):
    path = tmp_path_factory.mktemp("dbchat") / "shop.db"
    subprocess.run([sys.executable, str(ROOT / "scripts" / "create_dbchat_sample_db.py"),
                    str(path)], check=True, capture_output=True)
    return path


@pytest.fixture(scope="module")
def mcp(sample_db, tmp_path_factory):
    client = McpClient(f"sqlite:///{sample_db.as_posix()}",
                       tmp_path_factory.mktemp("logs") / "mcp.log",
                       max_rows=50, timeout_seconds=5)
    yield client
    client.close()


# ------------------------------------------------------------- MCP server

def test_server_lists_describes_and_queries(mcp):
    assert {t["function"]["name"] for t in mcp.ollama_tools()} == {
        "list_tables", "describe_table", "sample_rows", "run_query"}
    assert mcp.dialect == "sqlite"
    names = mcp.call("list_tables")
    assert "orders" in names["tables"] and "order_totals" in names["views"]
    orders = mcp.call("describe_table", {"table": "orders"})
    assert any(fk["references"] == "customers(id)" for fk in orders["foreign_keys"])
    result = mcp.call("run_query", {"sql": "SELECT COUNT(*) AS n FROM customers"})
    assert result["columns"] == ["n"] and result["rows"] == [[12573]]


def test_server_refuses_writes_and_reports_sql_errors(mcp):
    refused = mcp.call("run_query", {"sql": "DELETE FROM orders"})
    assert "Only SELECT" in refused["error"]
    two = mcp.call("run_query", {"sql": "SELECT 1; DROP TABLE orders"})
    assert "single statement" in two["error"]
    wrong = mcp.call("run_query", {"sql": "SELECT nope FROM orders"})
    assert wrong["error"].startswith("Database error:") and "nope" in wrong["error"]
    # The reason reaches the model (the SDK would hide a raised error's text).
    unknown = mcp.call("describe_table", {"table": "missing"})
    assert "Unknown table 'missing'" in unknown["error"] and "orders" in unknown["error"]
    assert "Unknown table" in mcp.call("sample_rows", {"table": "missing"})["error"]
    capped = mcp.call("run_query", {"sql": "SELECT * FROM orders", "limit": 1000})
    assert capped["row_count"] == 50 and capped["truncated"]   # max_rows of the client


# ------------------------------------------------------------- agent loop

def _events(agent, question="Top customer?"):
    messages = [Agent.system_message("sqlite", "notes"),
                {"role": "user", "content": question}]
    return list(agent.run("fake", messages)), messages


def test_agent_runs_tools_then_answers(mcp):
    llm = FakeLLM(("", [tool_call("list_tables")]),
                  ("", [tool_call("run_query", sql="SELECT COUNT(*) AS n FROM orders")]),
                  ("There are 38462 orders.\n```sql\nSELECT COUNT(*) AS n FROM orders\n```", []))
    agent = Agent(llm, mcp.call, mcp.ollama_tools())
    events, messages = _events(agent)
    kinds = [e["type"] for e in events if e["type"] != "token"]
    assert kinds == ["tool_call", "tool_result", "tool_call", "tool_result", "done"]
    assert events[-1]["content"].startswith("There are 38462 orders.")
    query = [e for e in events if e["type"] == "tool_result"][-1]
    assert query["ok"] and query["result"]["rows"] == [[38462]]
    assert [m["role"] for m in messages[2:]] == ["assistant", "tool", "assistant", "tool",
                                                  "assistant"]


def test_agent_nudges_once_when_sql_was_not_run(mcp):
    llm = FakeLLM(("Use this:\n```sql\nSELECT 1\n```", []),
                  ("", [tool_call("run_query", sql="SELECT 1 AS one")]),
                  ("The result is 1.", []))
    events, messages = _events(Agent(llm, mcp.call, mcp.ollama_tools()))
    assert [e["type"] for e in events if e["type"] == "retry"] == ["retry"]
    assert events[-1] == {**events[-1], "type": "done", "content": "The result is 1."}
    assert {"role": "user", "content": NUDGE} in messages


def test_agent_nudges_when_the_last_query_failed(mcp):
    llm = FakeLLM(("", [tool_call("run_query", sql="SELECT nope FROM orders")]),
                  ("Answer:\n```sql\nSELECT nope FROM orders\n```", []),
                  ("Sorry, that column does not exist.", []))
    events, _ = _events(Agent(llm, mcp.call, mcp.ollama_tools()))
    assert any(e["type"] == "retry" for e in events)
    failed = next(e for e in events if e["type"] == "tool_result")
    assert not failed["ok"] and "Database error" in failed["result"]["error"]


def test_agent_gives_up_after_the_round_limit(mcp):
    llm = FakeLLM(*[("", [tool_call("list_tables")])] * 3)
    events, _ = _events(Agent(llm, mcp.call, mcp.ollama_tools(), max_rounds=3))
    assert events[-1]["type"] == "error" and "3 rounds" in events[-1]["message"]


def test_model_reads_only_the_first_rows(mcp):
    llm = FakeLLM(("", [tool_call("run_query", sql="SELECT id FROM orders", limit=40)]),
                  ("Done.", []))
    _, messages = _events(Agent(llm, mcp.call, mcp.ollama_tools(), rows_for_model=5))
    seen = json.loads(messages[3]["content"])
    assert len(seen["rows"]) == 5 and "Showing 5 of 40 rows" in seen["note"]


def test_only_arabic_questions_ask_for_an_arabic_answer():
    from src.dbchat.agent import ARABIC_NOTE, user_message

    assert user_message("Top customers?")["content"] == "Top customers?"
    arabic = user_message("ما هي الفئة الأعلى في الإيرادات؟")
    assert arabic["content"].endswith(ARABIC_NOTE) and arabic["question"]


# --------------------------------------------------------------- settings

def test_settings_defaults_and_validation():
    clean, errors = app_settings.validate({})
    assert not errors and clean["dbchat"] == app_settings.DEFAULTS["dbchat"]
    clean, errors = app_settings.validate({"dbchat": {
        "database_url": "not a url", "max_rows": 0, "model": "  ",
        "example_questions": [" a ", "", "b"]}})
    assert any("DBChat: The database address" in e for e in errors)
    assert any("DBChat: Maximum rows per query" in e for e in errors)
    assert clean["dbchat"]["model"] == "qwen2.5:7b-instruct"
    assert clean["dbchat"]["example_questions"] == ["a", "b"]
    # DBChat settings are not part of the measured Power BI assistant.
    changed = app_settings.defaults()
    changed["dbchat"]["model"] = "llama3.1:8b"
    assert app_settings.is_default(changed)


def test_password_is_filled_in_and_hidden():
    url = "postgresql+psycopg://reader@localhost:5432/shop"
    assert service.full_url(url) == url
    full = service.full_url(url, "s3cret")
    assert "s3cret" in full
    assert "s3cret" not in service.display_url(full)
    # A password already in the address wins.
    assert "other" in service.full_url("postgresql://u:other@h/db", "s3cret")


# ------------------------------------------------------------------- page

@pytest.fixture
def dbchat_app(tmp_path, monkeypatch, sample_db):
    import importlib.util

    if importlib.util.find_spec("powerbi_embed_component") is None:
        pytest.skip("powerbi_embed_component is not installed")
    from streamlit.testing.v1 import AppTest

    from src import dbchat_page, llm

    settings_file = tmp_path / "settings.json"
    monkeypatch.setattr(app_settings, "SETTINGS_FILE", settings_file)
    monkeypatch.setattr(app_settings, "SECRETS_FILE", tmp_path / "secrets.bin")
    monkeypatch.setenv("INSIGHTPILOT_AGENT", "structured")
    monkeypatch.setattr(llm, "list_ollama_models", lambda *a, **k: ["qwen2.5:7b-instruct"])
    monkeypatch.setattr(dbchat_page, "capabilities", lambda *a: ["completion", "tools"])
    monkeypatch.setattr(service, "SERVER_LOG", tmp_path / "mcp.log")
    settings = app_settings.defaults()
    settings["dbchat"]["database_url"] = f"sqlite:///{sample_db.as_posix()}"
    settings["dbchat"]["database_label"] = "sample shop"
    settings_file.write_text(json.dumps(settings), encoding="utf-8")
    dbchat_page._capabilities.clear()

    def make(llm_replies=()):
        fake = FakeLLM(*llm_replies)
        monkeypatch.setattr(service, "make_agent", lambda config, mcp: Agent(
            fake, mcp.call, mcp.ollama_tools()))
        app = AppTest.from_file(str(ROOT / "src" / "main.py"), default_timeout=60)
        app.query_params["view"] = "dbchat"
        return sign_in(app)

    yield make
    service.reset()


def test_page_shows_schema_and_answers(dbchat_app):
    app = dbchat_app([
        ("", [tool_call("run_query", sql="SELECT status, COUNT(*) AS n FROM orders "
                                         "GROUP BY status ORDER BY status")]),
        ("Orders per status.\n```sql\nSELECT status, COUNT(*) AS n FROM orders "
         "GROUP BY status ORDER BY status\n```", [])])
    app.run()
    assert not app.exception and app.session_state.view == "dbchat"
    assert app.button(key="nav_dbchat").proto.type == "primary"
    assert [t.label for t in app.tabs] == ["Schema", "SQL editor"]
    assert "orders" in [e.label for e in app.expander]
    app.chat_input(key="dbchat_chat_input").set_value("How many orders per status?").run()
    assert not app.exception
    answer = app.session_state.dbchat_messages[-1]
    assert answer["content"].startswith("Orders per status.") and not answer["error"]
    assert answer["steps"][0]["ok"] and len(answer["steps"][0]["result"]["rows"]) == 4
    # The model remembers the turn for follow-up questions.
    assert [m["role"] for m in app.session_state.dbchat_model] == [
        "system", "user", "assistant", "tool", "assistant"]
    # The SQL of the answer opens in the editor, and runs there.
    app.button(key="dbchat_open_1_0").click().run()
    assert app.text_area(key="dbchat_sql").value.startswith("SELECT status")
    app.button(key="dbchat_run").click().run()
    assert not app.exception
    run = app.session_state.dbchat_editor_result
    assert run["result"]["row_count"] == 4
    app.button(key="dbchat_new_chat").click().run()
    assert app.session_state.dbchat_messages == []


def test_page_needs_its_permission(dbchat_app, isolated_users):
    from conftest import user_record
    from src.security import users

    data = users.load()
    data["users"]["ana"] = users._normal_user(user_record(permissions=["power_bi"]))
    users.save(data)
    app = dbchat_app()
    app.session_state["auth_user"] = "ana"
    app.run()
    assert not app.exception
    assert app.session_state.view == "chat"            # sent back to a page they may use
    assert "nav_dbchat" not in {b.key for b in app.button}


def test_unreachable_database_is_explained(dbchat_app, tmp_path):
    settings = app_settings.load()
    settings["dbchat"]["database_url"] = f"sqlite:///{(tmp_path / 'missing.db').as_posix()}"
    app_settings.save(settings)
    app = dbchat_app()
    app.run()
    assert not app.exception
    assert any("cannot be reached" in e.value for e in app.error)
    assert app.chat_input(key="dbchat_chat_input").proto.disabled


def test_a_timed_out_client_is_replaced(sample_db, tmp_path, monkeypatch):
    """After a call times out the connection may be stuck: the next page
    load gets a new client instead of the same error until a restart."""

    import asyncio

    from src.dbchat import service
    from src.dbchat.mcp_client import ToolError

    monkeypatch.setattr(service, "SERVER_LOG", tmp_path / "mcp.log")
    config = {"database_url": f"sqlite:///{sample_db.as_posix()}", "max_rows": 50,
              "query_timeout": 5}
    service.reset()
    try:
        first = service.client(config)
        assert service.client(config) is first
        with pytest.raises(ToolError, match="did not answer in time"):
            first._run(asyncio.sleep(5), timeout=0.2)
        assert first.broken
        second = service.client(config)
        assert second is not first and not second.broken
        second.start()
        assert "orders" in second.call("list_tables")["tables"]
    finally:
        service.reset()
