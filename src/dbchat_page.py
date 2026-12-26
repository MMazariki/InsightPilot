"""The DBChat page: ask questions answered from a SQL database.

Opened with the DBChat tab in the navigation bar or ``?view=dbchat``. A local
Ollama model reads the schema, writes SQL and runs it through the read-only
MCP server (``src/dbchat/mcp_server``); every step is shown. Settings are in
Admin -> DBChat (``settings["dbchat"]``). Has its own chat history,
separate from the other pages.
"""

import re
import time

import streamlit as st

from src.dbchat import service
from src.dbchat.agent import Agent, user_message
from src.dbchat.mcp_client import ToolError
from src.dbchat.ollama import capabilities

# Questions kept in the model's memory (older turns are dropped so the
# conversation fits the context window).
MEMORY_QUESTIONS = 4
SQL_BLOCK = re.compile(r"```sql\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)
MAX_SCHEMA_TABLES = 80


# ------------------------------------------------------------------ helpers

@st.cache_data(ttl=30, show_spinner=False)
def _capabilities(base_url, model):
    return capabilities(base_url, model)


def _frame(result):
    """A tool result with ``columns``/``rows`` as a DataFrame (or None)."""

    import pandas as pd

    if not (isinstance(result, dict) and isinstance(result.get("rows"), list)):
        return None
    columns, seen = [], {}
    for name in result.get("columns") or []:
        name = str(name)
        seen[name] = seen.get(name, 0) + 1
        columns.append(name if seen[name] == 1 else f"{name}_{seen[name]}")
    rows = result["rows"]
    if not columns and rows:
        columns = [f"col{i + 1}" for i in range(len(rows[0]))]
    return pd.DataFrame(rows, columns=columns)


def _download(frame, key, label="CSV"):
    st.download_button(label, frame.to_csv(index=False).encode("utf-8-sig"),
                       file_name=f"dbchat-{key}.csv", mime="text/csv",
                       key=f"dbchat_dl_{key}", icon=":material/download:")


def _step_label(step):
    args = step.get("args") or {}
    name = step["name"]
    if name in ("describe_table", "sample_rows") and args.get("table"):
        name = f"{name} · {args['table']}"
    status = "" if step.get("ok", True) else " · failed"
    ms = step.get("ms")
    return f"{name}{status}" + (f" ({ms / 1000:.1f} s)" if ms is not None else "")


def _render_step(step, key):
    args = step.get("args") or {}
    result = step.get("result")
    icon = ":material/check_circle:" if step.get("ok", True) else ":material/error:"
    st.markdown(f"{icon} **{_step_label(step)}**")
    if step["name"] == "run_query" and args.get("sql"):
        st.code(args["sql"], language="sql", wrap_lines=True)
    if isinstance(result, dict) and result.get("error"):
        st.error(result["error"], icon=":material/error:")
    elif step["name"] == "list_tables" and isinstance(result, dict):
        names = (result.get("tables") or []) + (result.get("views") or [])
        st.caption(", ".join(names) or "No tables.")
    elif step["name"] == "describe_table" and isinstance(result, dict):
        columns = result.get("columns") or []
        st.caption(", ".join(f"{c['name']} ({c['type']})" for c in columns))
    else:
        frame = _frame(result)
        if frame is not None:
            st.dataframe(frame, hide_index=True, width="stretch",
                         height=min(38 + 35 * len(frame), 250))
            if result.get("truncated"):
                st.caption(f"Only the first {len(frame)} rows were returned.")


def _last_result(steps):
    """The rows of the last successful query, shown under the answer."""

    for step in reversed(steps):
        if step["name"] == "run_query" and step.get("ok"):
            return step.get("result")
    return None


def _open_in_editor(sql):
    st.session_state.dbchat_sql = sql.strip()
    st.session_state.dbchat_tab_hint = True


def _render_answer(message, index, config):
    steps = message.get("steps") or []
    if steps and config["show_steps"]:
        seconds = (message.get("ms") or 0) / 1000
        with st.expander(f"{len(steps)} step(s) · {seconds:.1f} s", icon=":material/build:"):
            for number, step in enumerate(steps):
                _render_step(step, f"{index}_{number}")
    if message.get("error"):
        st.error(message["error"], icon=":material/error:")
    if message.get("content"):
        st.markdown(message["content"])
    result = _last_result(steps)
    frame = _frame(result)
    if frame is not None and len(frame.columns) and len(frame):
        with st.expander(f"Result · {len(frame)} row(s)", icon=":material/table:",
                         expanded=len(frame) > 10):
            st.dataframe(frame, hide_index=True, width="stretch",
                         height=min(38 + 35 * len(frame), 320))
            _download(frame, f"answer_{index}")
    if config["sql_editor"]:
        for number, sql in enumerate(SQL_BLOCK.findall(message.get("content") or "")):
            st.button("Open in SQL editor", key=f"dbchat_open_{index}_{number}",
                      icon=":material/edit_note:", on_click=_open_in_editor, args=(sql,))


def _trim(model_messages):
    """Keep the system message and the last ``MEMORY_QUESTIONS`` questions."""

    starts = [i for i, m in enumerate(model_messages)
              if m["role"] == "user" and m.get("question")]
    if len(starts) <= MEMORY_QUESTIONS:
        return model_messages
    return model_messages[:1] + model_messages[starts[-MEMORY_QUESTIONS]:]


def _for_ollama(model_messages):
    return [{k: v for k, v in m.items() if k != "question"} for m in model_messages]


def _schema(mcp, refresh=False):
    """Tables and views with their columns, cached for the session."""

    key = (mcp.database_url, mcp.max_rows)
    cached = st.session_state.get("dbchat_schema")
    if cached and cached["key"] == key and not refresh:
        return cached
    names = mcp.call("list_tables")
    described = {}
    for table in (names.get("tables") or []) + (names.get("views") or []):
        if len(described) >= MAX_SCHEMA_TABLES:
            break
        try:
            info = mcp.call("describe_table", {"table": table})
        except ToolError:
            info = None
        described[table] = info if isinstance(info, dict) and "columns" in info else None
    cached = {"key": key, "tables": names.get("tables") or [],
              "views": names.get("views") or [], "described": described}
    st.session_state.dbchat_schema = cached
    return cached


def _new_chat():
    st.session_state.dbchat_messages = []
    st.session_state.dbchat_model = []
    st.session_state.dbchat_last_plan = None


# ------------------------------------------------------------------ panels

def _schema_panel(mcp, schema):
    total = len(schema["tables"]) + len(schema["views"])
    head, button = st.columns([3, 1], vertical_alignment="center")
    head.caption(f"{len(schema['tables'])} table(s), {len(schema['views'])} view(s)")
    if button.button("", key="dbchat_refresh", icon=":material/refresh:",
                     help="Read the schema again"):
        _schema(mcp, refresh=True)
        st.rerun()
    previews = st.session_state.setdefault("dbchat_previews", {})
    for table in schema["tables"] + schema["views"]:
        info = schema["described"].get(table)
        kind = "view" if table in schema["views"] else "table"
        with st.expander(f"{table}", icon=":material/visibility:" if kind == "view"
                         else ":material/table_chart:"):
            if info:
                foreign = {}
                for fk in info.get("foreign_keys") or []:
                    for column in fk["columns"]:
                        foreign[column] = fk["references"]
                lines = []
                for column in info["columns"]:
                    marks = ("PK " if column["primary_key"] else "") + \
                        (f"→ {foreign[column['name']]}" if column["name"] in foreign else "")
                    lines.append(f"- `{column['name']}` {column['type'].lower()}"
                                 + (f" · {marks.strip()}" if marks else ""))
                st.markdown("\n".join(lines))
            elif total > MAX_SCHEMA_TABLES:
                st.caption("Not described (too many tables).")
            one, two = st.columns(2)
            if one.button("Preview rows", key=f"dbchat_preview_{table}",
                          icon=":material/preview:", width="stretch"):
                try:
                    previews[table] = mcp.call("sample_rows", {"table": table, "limit": 10})
                except ToolError as exc:
                    previews[table] = {"error": str(exc)}
            if two.button("Ask about it", key=f"dbchat_ask_{table}",
                          icon=":material/chat:", width="stretch"):
                st.session_state.dbchat_queued = (
                    f"What does the {table} {kind} contain? Summarise it in a few lines.")
                st.rerun()
            if table in previews:
                frame = _frame(previews[table])
                if previews[table].get("error"):
                    st.error(previews[table]["error"])
                elif frame is not None:
                    st.dataframe(frame, hide_index=True, width="stretch",
                                 height=min(38 + 35 * len(frame), 300))


def _editor_panel(mcp, config):
    if st.session_state.pop("dbchat_tab_hint", False):
        st.toast("The query is in the SQL editor.", icon=":material/edit_note:")
    st.caption("One read-only query (SELECT, WITH or EXPLAIN). "
               f"At most {config['max_rows']} rows; cancelled after "
               f"{config['query_timeout']} s.")
    sql = st.text_area("SQL", key="dbchat_sql", height=160,
                       placeholder="SELECT * FROM orders LIMIT 10",
                       label_visibility="collapsed")
    if st.button("Run", key="dbchat_run", type="primary", icon=":material/play_arrow:",
                 disabled=not (sql or "").strip()):
        started = time.monotonic()
        try:
            result = mcp.call("run_query", {"sql": sql, "limit": config["max_rows"]})
        except ToolError as exc:
            result = {"error": str(exc)}
        st.session_state.dbchat_editor_result = {
            "result": result, "ms": int((time.monotonic() - started) * 1000)}
    run = st.session_state.get("dbchat_editor_result")
    if run:
        result = run["result"]
        if isinstance(result, dict) and result.get("error"):
            st.error(result["error"], icon=":material/error:")
        else:
            frame = _frame(result)
            if frame is not None:
                st.caption(f"{len(frame)} row(s) in {run['ms'] / 1000:.2f} s"
                           + (" · more rows exist" if result.get("truncated") else ""))
                st.dataframe(frame, hide_index=True, width="stretch",
                             height=min(38 + 35 * len(frame), 360))
                _download(frame, "editor")


# --------------------------------------------------------------------- page

MODES = {"auto": "Auto", "analyst": "Analyst", "sql": "SQL"}
MODE_HELP = ("Auto: the analyst team takes \"why\" and business-analysis questions, the "
             "SQL agent the rest. Analyst: every question goes to the analyst team. "
             "SQL: only the SQL agent.")


def _mode(config):
    if config["analyst_mode"] == "off":
        return "sql"
    default = "analyst" if config["analyst_mode"] == "always" else "auto"
    return st.session_state.get("dbchat_mode") or default


def _catalog(config):
    """Dimension values, kept per database and semantic model."""

    key = (config["database_url"], config["semantic_model"])
    cached = st.session_state.get("dbchat_catalog")
    if not cached or cached["key"] != key:
        cached = {"key": key, "values": {}}
        st.session_state.dbchat_catalog = cached
    return cached["values"]


def _translator(config, api_key, catalog):
    from src import arabic, llm

    block = dict(config["analyst"])
    block["max_output_tokens"] = block.get("max_output_tokens") or service.ANALYST_MAX_TOKENS
    _generate, chat = llm.build_callables(block, api_key)
    names = [v for values in catalog.values() for v in values
             if isinstance(v, str) and not v.isdigit()][:60]

    def translate(question):
        english, _notes = arabic.to_english(question, chat, block["model"], "documents",
                                            names=names)
        return english

    return translate


def _queue(question):
    st.session_state.dbchat_queued = question


def _analysis(question, config, mcp, history, schema, force):
    """Run the analyst team; returns ``(message, handoff)``."""

    from src import settings as app_settings
    from src.dbchat.analyst import view
    from src.dbchat.analyst.semantic import ModelError

    api_key = app_settings.load_secrets().get("dbchat_analyst_api_key", "")
    catalog = _catalog(config)
    try:
        team = service.make_team(config, mcp, catalog, api_key,
                                 tables=(schema or {}).get("tables", []),
                                 translate=_translator(config, api_key, catalog))
    except ModelError as exc:
        return {"role": "assistant", "kind": "analysis", "content": "", "steps": [],
                "answer": None, "error": f"The semantic model is not usable: {exc}"}, False
    with history:
        with st.chat_message("user", avatar=":material/person:"):
            st.markdown(question)
        with st.chat_message("assistant", avatar=":material/groups:"):
            status = st.status("The analyst team is working...", expanded=config["show_steps"])
            message = view.run_live(team, question, st.session_state.get("dbchat_last_plan"),
                                    force, status, st.empty())
            if message["handoff"]:
                status.update(label="A plain lookup: passed to the SQL agent", state="complete",
                              expanded=False)
                return message, True
            if message["error"]:
                status.update(label="Stopped", state="error")
            else:
                status.update(label=f"Done in {(message.get('ms') or 0) / 1000:.0f} s",
                              state="complete", expanded=False)
    if message.get("answer"):
        st.session_state.dbchat_last_plan = message["answer"]["plan"]
    return message, False


def _answer(question, config, mcp, history, schema=None):
    """Route the question to the analyst team or the SQL agent; returns the
    message to keep."""

    from src.dbchat.analyst import agents

    mode = _mode(config)
    follow_up = bool(st.session_state.get("dbchat_last_plan")) and bool(
        re.search(r"\b(that|this|it|same|those|deeper|drill|break (?:it|that) down|"
                  r"what about)\b", question.lower()))
    if mode == "analyst" or (mode == "auto" and (agents.wants_analysis(question) or follow_up)):
        message, handoff = _analysis(question, config, mcp, history, schema,
                                     force=mode == "analyst")
        if not handoff:
            return message
        return _sql_answer(question, config, mcp, history, show_question=False)
    return _sql_answer(question, config, mcp, history)


def _sql_answer(question, config, mcp, history, show_question=True):
    """Run the SQL agent with live steps; returns the message to keep."""

    model_messages = list(st.session_state.dbchat_model)
    if not model_messages:
        model_messages.append(Agent.system_message(mcp.dialect, mcp.instructions,
                                                   config["database_notes"]))
    model_messages.append(user_message(question))
    model_messages = _trim(model_messages)
    conversation = _for_ollama(model_messages)

    message = {"role": "assistant", "content": "", "steps": [], "error": ""}
    with history:
        if show_question:
            with st.chat_message("user", avatar=":material/person:"):
                st.markdown(question)
        with st.chat_message("assistant", avatar=":material/database:"):
            status = st.status("Reading the schema...", expanded=config["show_steps"])
            text_slot = st.empty()
            draft = ""
            try:
                agent = service.make_agent(config, mcp)
                for event in agent.run(config["model"], conversation):
                    kind = event["type"]
                    if kind == "token":
                        draft += event["text"]
                        text_slot.markdown(draft + " ▌")
                    elif kind == "retry":
                        draft = ""
                        text_slot.empty()
                        status.write(f":material/replay: {event['reason']}")
                    elif kind == "tool_call":
                        status.update(label=f"Running {event['name']}...")
                        message["steps"].append({**event, "ok": True, "result": None})
                    elif kind == "tool_result":
                        step = next(s for s in message["steps"] if s["id"] == event["id"])
                        step.update(ok=event["ok"], result=event["result"], ms=event["ms"])
                        with status:
                            _render_step(step, f"live_{step['id']}")
                    elif kind == "done":
                        message["content"], message["ms"] = event["content"], event["ms"]
                    elif kind == "error":
                        message["error"] = event["message"]
            except ToolError as exc:
                message["error"] = f"The database tools failed: {exc}"
            if message["error"]:
                status.update(label="Stopped", state="error")
                message["content"] = message["content"] or draft
            else:
                status.update(label=f"Done in {(message.get('ms') or 0) / 1000:.1f} s",
                              state="complete", expanded=False)
    if not message["error"]:
        # Only a finished answer joins the model's memory.
        kept = [m for m in model_messages]
        kept.extend(conversation[len(model_messages):])
        st.session_state.dbchat_model = kept
    return message


def render(settings, user):
    """``user``: the signed-in user; ``main.py`` opens this page only with
    the ``dbchat`` permission."""

    from src import settings as app_settings

    config = {**app_settings.DEFAULTS["dbchat"], **settings["dbchat"]}
    password = app_settings.load_secrets().get("dbchat_db_password", "")
    st.session_state.setdefault("dbchat_messages", [])
    st.session_state.setdefault("dbchat_model", [])
    messages = st.session_state.dbchat_messages

    # ------------------------------------------------------------ header
    title, mode_column, new_chat = st.columns([4.4, 1.6, 1], vertical_alignment="bottom")
    with mode_column:
        if config["analyst_mode"] != "off":
            st.segmented_control("Answered by", list(MODES), format_func=MODES.get,
                                 default=_mode(config), key="dbchat_mode",
                                 label_visibility="collapsed", help=MODE_HELP)
    with title:
        label = config["database_label"] or service.display_url(config["database_url"])
        st.html('<div class="ip-card-title" style="font-size:1.25rem">Ask your '
                'database</div><div class="ip-card-sub">A local model looks up the '
                'tables, writes SQL and runs it read-only. Every query and its rows '
                'are shown. Database: <b>' + _escape(label) + '</b></div>')
    with new_chat:
        st.button("New chat", key="dbchat_new_chat", icon=":material/add_comment:",
                  disabled=not messages, width="stretch", on_click=_new_chat)

    caps = _capabilities(config["ollama_url"], config["model"])
    ready = True
    if caps is None:
        ready = False
        st.warning(f"Ollama does not answer at {config['ollama_url']}, or the model "
                   f"{config['model']} is not installed (`ollama pull {config['model']}`).",
                   icon=":material/cloud_off:")
    elif "tools" not in caps:
        ready = False
        st.warning(f"The model {config['model']} cannot call tools, so it cannot query "
                   "the database. Choose another one in Admin → DBChat, for example "
                   "qwen2.5:7b-instruct.", icon=":material/build:")

    mcp = service.client(config, password)
    schema, db_error = None, ""
    try:
        with st.spinner("Connecting to the database..."):
            mcp.start()
            schema = _schema(mcp)
    except ToolError as exc:
        db_error = str(exc)
    except Exception as exc:
        db_error = f"{type(exc).__name__}: {exc}"
        service.reset()
    if db_error:
        ready = False
        st.error("The database cannot be reached: " + db_error + "  \nCheck the "
                 "address in Admin → DBChat and that the database service is running. "
                 "Details in logs\\dbchat-mcp.log.", icon=":material/database_off:")

    chat_column, side_column = st.columns([5, 3], gap="medium")

    # -------------------------------------------------------- side panel
    with side_column, st.container(border=True, key="dbchat_side"):
        if schema is None:
            st.caption("The schema shows here once the database is reachable.")
        else:
            names = ["Schema", "SQL editor"] if config["sql_editor"] else ["Schema"]
            tabs = st.tabs(names)
            with tabs[0]:
                _schema_panel(mcp, schema)
            if config["sql_editor"]:
                with tabs[1]:
                    _editor_panel(mcp, config)

    # -------------------------------------------------------------- chat
    with chat_column, st.container(border=True, key="dbchat_chat_card"):
        history = st.container(height=settings["interface"]["chat_height"] - 60,
                               border=False, key="dbchat_chat_scroll")
        with history:
            if not messages:
                st.html('<div class="ip-welcome"><h3>Ask about your data</h3>'
                        + ('<p>Try one of these:</p>' if config["example_questions"]
                           else '') + '</div>')
                for number, example in enumerate(config["example_questions"]):
                    if st.button(example, key=f"dbchat_example_{number}",
                                 width="stretch", disabled=not ready):
                        st.session_state.dbchat_queued = example
                        st.rerun()
            for index, message in enumerate(messages):
                if message["role"] == "user":
                    with st.chat_message("user", avatar=":material/person:"):
                        st.markdown(message["content"])
                elif message.get("kind") == "analysis":
                    from src.dbchat.analyst import view

                    with st.chat_message("assistant", avatar=":material/groups:"):
                        view.render_answer(message, index, config["show_steps"], _queue)
                else:
                    with st.chat_message("assistant", avatar=":material/database:"):
                        _render_answer(message, index, config)

        question = st.chat_input("Ask about the database..." if ready
                                 else "The database or the model is not ready",
                                 key="dbchat_chat_input", disabled=not ready)
        queued = st.session_state.pop("dbchat_queued", None)
        if queued and not question:
            question = queued

        if question and ready:
            messages.append({"role": "user", "content": question})
            messages.append(_answer(question, config, mcp, history, schema))
            st.rerun()


def _escape(text):
    import html

    return html.escape(str(text))
