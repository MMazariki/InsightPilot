"""The Discussion Room: the DBChat analyst team as a group chat.

Opened with the Discussion Room tab or ``?view=discussion`` (needs the ``dbchat``
permission; same database, models and settings as DBChat, Admin -> DBChat).

The main section is the chat: a question goes to the analyst team and every
agent posts what it does as it works (planner, investigator, lead analyst,
SQL agent, writer, critic). The side panel has a button per agent: called
on, the agent gives its opinion on the investigation so far or suggests an
action; a suggested question runs with one click. "@Critic ..." in the chat
box asks one agent directly. The logic is in ``src/dbchat/analyst/room.py``.
"""

import json
import re

import streamlit as st

from src.dbchat import service
from src.dbchat.analyst import room
from src.dbchat.mcp_client import ToolError

# The first questions offered: a cash question (Liquidity leads), two about
# customers (Clients lead) and a payments drop that brings in everyone; each
# has a story planted in the demo data.
STARTERS = (
    "Why did we run short of cash and draw on the credit line since September 2026?",
    "Why did customers in Germany stop buying since September 2026, and what do they need "
    "from us?",
    "What are customers unhappy about since September 2026?",
    "Why did revenue from PayPal payments fall in November 2026?",
)

# "@Agent" anywhere in a message (the @ buttons insert it at the cursor).
MENTION = re.compile(r"@(" + "|".join(re.escape(a) for a in room.AGENTS) + r")\b[\s,:]*",
                     re.IGNORECASE)


def mentions(typed):
    """``(agents, request)``: the agents named with @ in ``typed``, in order and
    once each, and the message for them: the mentions it starts with are
    dropped ("@Critic: is this right?"), later ones keep the name ("why did
    @Writer say that?" -> "why did Writer say that?")."""

    def name(match):
        return next(a for a in room.AGENTS if a.lower() == match.group(1).lower())

    agents = []
    for match in MENTION.finditer(typed):
        if name(match) not in agents:
            agents.append(name(match))
    request = typed.strip()
    while (lead := MENTION.match(request)) is not None:
        request = request[lead.end():].lstrip(" ,:")
    request = MENTION.sub(lambda m: name(m) + m.group(0)[len(m.group(1)) + 1:], request)
    return agents, re.sub(r"\s+", " ", request).strip()


# The @ buttons work in the browser: they write "@Agent " where the cursor is
# in the chat box and keep what is written. The button's server callback
# (_mention) only runs where the script cannot (tests).
MENTION_SCRIPT = """<script>(function () {
  var names = %s;
  window.ipRoomNames = names;
  if (window.ipRoomMention) return;
  window.ipRoomMention = true;
  var caret = null;
  function box() { return document.querySelector('.st-key-room_chat_input textarea'); }
  function remember() {
    var t = box();
    if (t && document.activeElement === t) caret = [t.selectionStart, t.selectionEnd];
  }
  document.addEventListener('selectionchange', remember);
  document.addEventListener('keyup', remember, true);
  function holder(e) {
    var h = e.target.closest && e.target.closest('[class*="st-key-room_at_"]');
    if (!h) return null;
    var b = h.querySelector('button');
    return b && !b.disabled ? h : null;
  }
  // Keep the focus (and cursor) in the chat box when the @ is pressed.
  document.addEventListener('mousedown', function (e) {
    if (holder(e) && box()) e.preventDefault();
  }, true);
  document.addEventListener('click', function (e) {
    var h = holder(e), t = box();
    if (!h || !t) return;
    var key = Array.prototype.find.call(h.classList, function (c) {
      return c.indexOf('st-key-room_at_') === 0; });
    var agent = window.ipRoomNames[key.slice('st-key-room_at_'.length)];
    if (!agent) return;
    e.preventDefault(); e.stopPropagation(); e.stopImmediatePropagation();
    var value = t.value, start = value.length, end = value.length;
    if (caret && caret[0] <= value.length) { start = caret[0]; end = Math.min(caret[1], value.length); }
    var before = value.slice(0, start), after = value.slice(end);
    var text = (before && !/\\s$/.test(before) ? ' ' : '') + '@' + agent +
               (/^\\s/.test(after) ? '' : ' ');
    var setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set;
    setter.call(t, before + text + after);
    t.dispatchEvent(new Event('input', { bubbles: true }));
    var at = before.length + text.length;
    t.focus();
    t.setSelectionRange(at, at);
    caret = [at, at];
  }, true);
})();</script>"""


def _state():
    st.session_state.setdefault("room_messages", [])
    st.session_state.setdefault("room_answer", None)
    st.session_state.setdefault("room_question", "")
    st.session_state.setdefault("room_last_plan", None)
    return st.session_state.room_messages


def _new_chat():
    st.session_state.room_messages = []
    st.session_state.room_answer = None
    st.session_state.room_question = ""
    st.session_state.room_last_plan = None


def _call(agent):
    st.session_state.room_call = {"agent": agent, "request": ""}


def _mention(agent):
    """Without the browser script (tests): put "@Agent " in the chat box,
    ready for the user's question (not sent)."""

    st.session_state.room_chat_input = f"@{agent} "


def _queue(question, target="team"):
    st.session_state.room_queued = {"question": question, "target": target or "team"}


# ------------------------------------------------------------ rendering

def _render_queries(queries):
    if not queries:
        return
    total = sum(q.get("ms") or 0 for q in queries) / 1000
    with st.popover(f"{len(queries)} queries ({total:.1f} s)", icon=":material/code:"):
        for number, query in enumerate(queries):
            failed = "failed · " if query.get("error") else ""
            st.caption(f"{number + 1}. {query.get('purpose', '')} · {failed}"
                       f"{query.get('rows', 0)} row(s) · {query.get('ms', 0)} ms")
            st.code(query.get("sql", ""), language="sql", wrap_lines=True)
            if query.get("error"):
                st.error(query["error"])


def _render_table(table):
    import pandas as pd

    if table and table.get("columns"):
        frame = pd.DataFrame(table["rows"], columns=[str(c) for c in table["columns"]])
        st.dataframe(frame, hide_index=True, width="stretch",
                     height=min(38 + 35 * len(frame), 280))


def _render_action(action, key, live):
    if not action:
        return
    if action.get("question"):
        who = "the SQL agent" if action.get("target") == "sql" else "the team"
        st.button(f"Ask {who}: {action['question']}", key=f"room_act_{key}",
                  icon=":material/play_arrow:", disabled=live,
                  on_click=_queue, args=(action["question"], action.get("target")))
    else:
        st.info(f"**Suggested action:** {action['label']}", icon=":material/lightbulb:")


def _render(message, key, live=False):
    from src.dbchat.analyst import view

    if message["role"] == "user":
        with st.chat_message("user", avatar=":material/person:"):
            to = message.get("to")
            st.markdown((f"**To {to}** · " if to else "") + message["content"])
        return
    agent = message["agent"]
    with st.chat_message("assistant", avatar=room.ICONS.get(agent, ":material/smart_toy:")):
        tag = {"opinion": " · opinion", "answer": " · answer", "error": ""}.get(
            message["kind"], "")
        if agent == "Conclusion" and message["kind"] == "opinion":
            tag = " · final word"
        st.markdown(f"**{agent}**{tag}")
        if message["kind"] == "error":
            st.error(" ".join(message["lines"]), icon=":material/error:")
            return
        if message["kind"] == "answer":
            st.markdown(message["markdown"])
            if message.get("charts"):
                view.render_charts(message["charts"], key)
        else:
            st.markdown("  \n".join(message["lines"]))
        _render_table(message.get("table"))
        _render_queries(message.get("queries"))
        _render_action(message.get("action"), key, live)
        if message.get("note"):
            st.caption(message["note"])
        if message["kind"] == "answer" and not live:
            for number, question in enumerate(message.get("next_questions") or []):
                st.button(question, key=f"room_next_{key}_{number}",
                          icon=":material/subdirectory_arrow_right:",
                          on_click=_queue, args=(question,))


# ------------------------------------------------------------ actions

def _team_run(question, config, mcp, schema, history):
    from src import dbchat_page
    from src import settings as app_settings
    from src.dbchat.analyst.semantic import ModelError

    messages = st.session_state.room_messages
    api_key = app_settings.load_secrets().get("dbchat_analyst_api_key", "")
    catalog = dbchat_page._catalog(config)
    try:
        team = service.make_team(config, mcp, catalog, api_key,
                                 tables=(schema or {}).get("tables", []),
                                 translate=dbchat_page._translator(config, api_key, catalog))
    except ModelError as exc:
        return None, f"the semantic model is not usable: {exc}"
    slots = {}
    answer = None
    with history:
        for event in team.run(question, previous=st.session_state.room_last_plan, force=True):
            if event["type"] == "done":
                answer = event["answer"]
            changed = room.add_event(messages, event)
            if changed is None:
                continue
            slot = slots.get(id(changed))
            if slot is None:
                slot = slots[id(changed)] = st.empty()
            with slot.container():
                _render(changed, f"live{len(slots)}", live=True)
    if answer:
        st.session_state.room_answer = answer
        st.session_state.room_question = question
        st.session_state.room_last_plan = answer["plan"]
        return answer, ""
    errors = [m for m in messages if m.get("kind") == "error"]
    return None, (errors[-1]["lines"][0] if errors else "the team gave no answer")


def _say(agent, text, history):
    """Post one message from ``agent`` and show it at once."""

    message = room.new_message(agent, text)
    st.session_state.room_messages.append(message)
    with history:
        _render(message, f"say{len(st.session_state.room_messages)}", live=True)


def _answer(question, config, mcp, schema, history):
    """The whole discussion of one question; it always ends with an answer.
    The team works; the Planner calls on the business agents with something
    to say and then the Conclusion. If the analysis fails, the SQL agent
    tries; if that fails too, the Planner says why and how to ask again."""

    answer, problem = _team_run(question, config, mcp, schema, history)
    if answer:
        ctx = room.context(question, answer, st.session_state.room_messages, None)
        text, agents = room.wrap_up(ctx)
        _say("Planner", text, history)
        for agent in agents:
            _opinion(agent, "", config, history)
        return
    _say("Planner", room.rescue(problem), history)
    problem = _sql_run(question, config, mcp, history)
    if problem:
        _say("Planner", room.give_up(problem), history)


def _sql_run(question, config, mcp, history):
    """Returns "" when the SQL agent answered, else what went wrong."""

    messages = st.session_state.room_messages
    slot = history.empty()
    with slot.container(), st.chat_message("assistant", avatar=room.ICONS["SQL agent"]):
        st.markdown("**SQL agent**")
        with st.spinner("Writing and running SQL..."):
            try:
                result = service.sql_agent_for(config, mcp)(question)
            except ToolError as exc:
                result = {"content": "", "table": None, "error": str(exc)}
            except Exception as exc:
                result = {"content": "", "table": None,
                          "error": f"{type(exc).__name__}: {exc}"}
    if result.get("error") and not result.get("content"):
        message = room.new_message("Team", f"The SQL agent stopped: {result['error']}",
                                   kind="error")
        problem = f"the SQL agent stopped: {result['error']}"
    elif not result.get("content") and not result.get("table"):
        message = room.new_message("Team", "The SQL agent found no answer.", kind="error")
        problem = "the SQL agent found no answer"
    else:
        message = room.new_message("SQL agent", result.get("content") or "", kind="sql")
        message["table"] = result.get("table")
        problem = ""
    messages.append(message)
    with slot.container():
        _render(message, f"sql{len(messages)}", live=True)
    return problem


def _opinion(agent, request, config, history):
    from src import settings as app_settings
    from src.dbchat.analyst.semantic import ModelError

    messages = st.session_state.room_messages
    try:
        model = service.semantic_model(config)
    except ModelError as exc:
        messages.append(room.new_message("Team", f"The semantic model is not usable: {exc}",
                                         kind="error"))
        return
    api_key = app_settings.load_secrets().get("dbchat_analyst_api_key", "")
    chat = service.analyst_chat(config, api_key) if config["analyst"].get("model") else None
    ctx = room.context(st.session_state.room_question, st.session_state.room_answer,
                       messages, model)
    slot = history.empty()
    with slot.container(), st.chat_message("assistant", avatar=room.ICONS[agent]):
        st.markdown(f"**{agent}**")
        with st.spinner("Thinking..."):
            view = room.opinion(agent, ctx, chat, request=request,
                                prompts=config.get("agent_prompts"))
    message = room.new_message(agent, view["text"], kind="opinion")
    message["action"] = view["action"]
    notes = []
    if view["source"] == "rules":
        notes.append(view["note"] or "Answered from the findings (no analyst model).")
    if view.get("unheard"):
        notes.append(f"Removed {view['unheard']} sentence(s) about agents who have not "
                     "spoken.")
    if view["removed"]:
        notes.append(f"The critic removed {view['removed']} sentence(s) with numbers the "
                     "findings do not support.")
    message["note"] = " ".join(notes)
    messages.append(message)
    with slot.container():
        _render(message, f"opinion{len(messages)}", live=True)


# ------------------------------------------------------------ page

def _side_panel(ready):
    st.html('<div class="ip-card-title">The team</div>'
            '<div class="ip-card-sub">Call on an agent for its opinion or a '
            'suggested action.</div>')
    has_answer = bool(st.session_state.room_answer)
    group = None
    for agent, spec in room.AGENTS.items():
        if spec["group"] != group:
            group = spec["group"]
            st.caption(f"**{room.GROUPS[group]}**")
        name = agent.replace(' ', '_').lower()
        # One row: the agent's button with a small @ drawn inside its right end
        # (main.py CSS: .st-key-room_row_*), so the @ looks part of the button.
        with st.container(key=f"room_row_{name}"):
            st.button(agent, key=f"room_agent_{name}",
                      icon=spec["icon"], width="stretch", disabled=not ready,
                      type="primary" if agent == "Conclusion" else "secondary",
                      help=f"The {agent.lower()} {spec['role']}. Ask: {spec['ask']}",
                      on_click=_call, args=(agent,))
            st.button("", key=f"room_at_{name}", icon=":material/alternate_email:",
                      type="tertiary", disabled=not ready,
                      help=f"Write @{agent} in the chat box, to ask the {agent.lower()} "
                           "your own question",
                      on_click=_mention, args=(agent,))
    st.caption("They talk about the last question the team answered."
               if has_answer else "No question yet: they will tell you how they can help.")
    st.caption("Tip: the @ in an agent's button writes \"@Agent\" where the cursor is "
               "in the chat box; the agents you name answer your message.")
    st.html(MENTION_SCRIPT % json.dumps(
        {agent.replace(" ", "_").lower(): agent for agent in room.AGENTS}),
        unsafe_allow_javascript=True)


def render(settings, user):
    """``user``: the signed-in user; ``main.py`` opens this page only with
    the ``dbchat`` permission."""

    from src import dbchat_page
    from src import settings as app_settings

    config = {**app_settings.DEFAULTS["dbchat"], **settings["dbchat"]}
    password = app_settings.load_secrets().get("dbchat_db_password", "")
    messages = _state()

    title, new_chat = st.columns([6, 1], vertical_alignment="bottom")
    with title:
        label = config["database_label"] or service.display_url(config["database_url"])
        st.html('<div class="ip-card-title" style="font-size:1.25rem">Discussion Room</div>'
                '<div class="ip-card-sub">The analyst team works on your question in the '
                'open: each agent posts what it does. Call on any agent for its view. '
                'Database: <b>' + dbchat_page._escape(label) + '</b></div>')
    with new_chat:
        st.button("New chat", key="room_new_chat", icon=":material/add_comment:",
                  disabled=not messages, width="stretch", on_click=_new_chat)

    mcp = service.client(config, password)
    schema, db_error = None, ""
    try:
        with st.spinner("Connecting to the database..."):
            mcp.start()
            schema = dbchat_page._schema(mcp)
    except ToolError as exc:
        db_error = str(exc)
    except Exception as exc:
        db_error = f"{type(exc).__name__}: {exc}"
        service.reset()
    ready = not db_error
    if db_error:
        st.error("The database cannot be reached: " + db_error + "  \nCheck the address in "
                 "Admin → DBChat and that the database service is running.",
                 icon=":material/database_off:")

    chat_column, side_column = st.columns([5, 1.9], gap="medium")
    with side_column, st.container(border=True, key="room_side"):
        _side_panel(ready)

    with chat_column, st.container(border=True, key="room_chat_card"):
        history = st.container(height=settings["interface"]["chat_height"] - 60,
                               border=False, key="room_chat_scroll")
        with history:
            if not messages:
                st.html('<div class="ip-welcome"><h3>Ask the team</h3><p>Ask a business '
                        'question and watch the agents work it out, or call on an agent '
                        'from the side.</p></div>')
                for number, example in enumerate(STARTERS):
                    st.button(example, key=f"room_example_{number}", width="stretch",
                              disabled=not ready, on_click=_queue, args=(example,))
            for index, message in enumerate(messages):
                _render(message, str(index))

        typed = st.chat_input("Ask the team, or @Agent to ask one agent..." if ready
                              else "The database is not ready", key="room_chat_input",
                              disabled=not ready)
        queued = st.session_state.pop("room_queued", None)
        called = st.session_state.pop("room_call", None)
        if not ready:
            return
        if typed:
            agents, request = mentions(typed)
            if agents:
                messages.append({"role": "user", "content": request or typed,
                                 "to": ", ".join(agents)})
                with history:
                    _render(messages[-1], "typed", live=True)
                called = [{"agent": agent, "request": request} for agent in agents]
            else:
                queued = {"question": typed, "target": "team"}
        if called:
            for call in called if isinstance(called, list) else [called]:
                _opinion(call["agent"], call.get("request") or "", config, history)
            st.rerun()
        if queued:
            to = "SQL agent" if queued["target"] == "sql" else None
            messages.append({"role": "user", "content": queued["question"], "to": to})
            with history:
                _render(messages[-1], "queued", live=True)
            if queued["target"] == "sql":
                problem = _sql_run(queued["question"], config, mcp, history)
                if problem:
                    _say("Planner", room.give_up(problem), history)
            else:
                _answer(queued["question"], config, mcp, schema, history)
            st.rerun()
