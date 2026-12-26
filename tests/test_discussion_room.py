"""The Discussion Room: the analyst team as a group chat (src/dbchat/analyst/room.py
and src/discussion_page.py). Offline, on the SQLite demo shop."""

import json

import pytest

from src import settings as app_settings
from src.dbchat.analyst import room, semantic
from src.dbchat.analyst.team import AnalystTeam
from test_dbchat_analyst import ROOT, TODAY, engine, runner, shop_db  # noqa: F401 (fixtures)


@pytest.fixture(scope="module")
def finished(shop_db):  # noqa: F811
    """A rules-only team run on the recent drop: (events, answer)."""

    from test_dbchat_analyst import SqliteRunner
    from src.dbchat.analyst.engine import Engine

    team = AnalystTeam(Engine(SqliteRunner(shop_db), semantic.default_model(), "sqlite"),
                       chat=None, today=TODAY)
    events = list(team.run("Why was there a sudden drop in transactions recently?"))
    answer = next(e["answer"] for e in events if e["type"] == "done")
    return events, answer


def ctx_for(answer, messages=(), question="Why was there a sudden drop in transactions?"):
    return room.context(question if answer else "", answer, list(messages),
                        semantic.default_model())


class Scripted:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []

    def __call__(self, messages):
        self.calls.append(messages)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply if isinstance(reply, str) else json.dumps(reply)


# ------------------------------------------------------------ transcript

def test_transcript_reads_as_a_conversation(finished):
    events, answer = finished
    messages = room.transcript(events)
    speakers = [m["agent"] for m in messages]
    # Consecutive steps of one agent are one message; no agent speaks twice in a row.
    assert all(a != b for a, b in zip(speakers, speakers[1:]))
    assert speakers[0] == "Planner" and speakers[-2:] == ["Writer", "Critic"]
    investigator = messages[speakers.index("Investigator")]
    assert investigator["lines"][0].startswith("Thanks, Planner.")
    assert investigator["queries"], "the queries go with the agent that ran them"
    writer = messages[-2]
    assert writer["kind"] == "answer" and writer["markdown"] == answer["markdown"]
    assert messages[-1]["lines"][0].startswith("Writer, I checked your draft.")
    assert room.message_text(writer).startswith("Writer: ")


def test_errors_become_a_team_message():
    messages = room.transcript([{"type": "agent", "agent": "Planner", "text": "Reading"},
                                {"type": "error", "message": "A query failed: boom"}])
    assert messages[-1]["kind"] == "error" and messages[-1]["agent"] == "Team"


# ------------------------------------------------------------ opinions

@pytest.mark.parametrize("agent", list(room.AGENTS))
def test_every_agent_has_a_rules_opinion(agent, finished):
    _, answer = finished
    before = room.opinion(agent, ctx_for(None))
    after = room.opinion(agent, ctx_for(answer))
    for view in (before, after):
        assert view["text"] and view["source"] == "rules"
        if view["action"]:
            assert view["action"]["label"]
            assert view["action"]["target"] in ("team", "sql", None)
    assert before["text"] != after["text"]


def test_rules_opinions_name_the_planted_cause(finished):
    _, answer = finished
    lead = room.opinion("Lead analyst", ctx_for(answer))
    assert "Germany" in lead["text"] or "PayPal" in lead["text"]
    sql = room.opinion("SQL agent", ctx_for(answer))
    assert sql["action"]["target"] == "sql" and sql["action"]["question"]
    investigator = room.opinion("Investigator", ctx_for(answer))
    assert investigator["action"]["question"].startswith("Break down")


def test_model_opinion_sees_the_chat_and_is_number_checked(finished):
    events, answer = finished
    messages = room.transcript(events)
    real = answer["findings"][0]["summary"]
    chat = Scripted({"message": f"I agree with the Lead analyst. {real} "
                                "We lost 4,321,987 orders everywhere.",
                     "action": {"label": "Check PayPal", "question": "How many PayPal orders "
                                "were cancelled per week?", "target": "sql"}})
    view = room.opinion("Critic", ctx_for(answer, messages), chat, request="Is it real?")
    assert view["source"] == "model" and view["removed"] == 1
    assert "4,321,987" not in view["text"] and "I agree" in view["text"]
    assert view["action"] == {"label": "Check PayPal", "question": "How many PayPal orders "
                              "were cancelled per week?", "target": "sql"}
    system, user = chat.calls[0]
    assert "You are the Critic" in system["content"]
    assert "Findings:" in user["content"] and "The chat so far:" in user["content"]
    assert "Writer: " in user["content"] and "Is it real?" in user["content"]


def test_model_actions_are_cleaned():
    assert room._clean_action({"label": "Cut prices", "question": None}, "Writer") == {
        "label": "Cut prices", "question": None, "target": None}
    assert room._clean_action({"question": "Orders per week?", "target": "x"},
                              "SQL agent")["target"] == "sql"
    assert room._clean_action({"label": "", "question": ""}, "Planner") is None
    assert room._clean_action("nonsense", "Planner") is None


def test_model_failure_falls_back_to_rules(finished):
    _, answer = finished
    view = room.opinion("Lead analyst", ctx_for(answer), Scripted(RuntimeError("offline")))
    assert view["source"] == "rules" and "offline" in view["note"]
    only_bad = Scripted({"message": "We lost 4,321,987 orders.", "action": None})
    view = room.opinion("Writer", ctx_for(answer), only_bad)
    assert view["source"] == "rules" and "do not support" in view["note"]
    with pytest.raises(ValueError):
        room.opinion("Translator", ctx_for(answer))


# ------------------------------------------------------------ page

@pytest.fixture
def room_app(tmp_path, monkeypatch, shop_db):  # noqa: F811
    import importlib.util

    if importlib.util.find_spec("powerbi_embed_component") is None:
        pytest.skip("powerbi_embed_component is not installed")
    from streamlit.testing.v1 import AppTest

    from conftest import sign_in
    from src import llm
    from src.dbchat import service

    settings_file = tmp_path / "settings.json"
    monkeypatch.setattr(app_settings, "SETTINGS_FILE", settings_file)
    monkeypatch.setattr(app_settings, "SECRETS_FILE", tmp_path / "secrets.bin")
    monkeypatch.setenv("INSIGHTPILOT_AGENT", "structured")
    monkeypatch.setattr(llm, "list_ollama_models", lambda *a, **k: ["qwen2.5:7b-instruct"])
    monkeypatch.setattr(service, "SERVER_LOG", tmp_path / "mcp.log")
    monkeypatch.setattr(service, "analyst_chat", lambda config, api_key="": None)
    asked = []
    monkeypatch.setattr(service, "sql_agent_for", lambda config, mcp: lambda q: (
        asked.append(q) or {"content": "12 orders.", "table": {"columns": ["n"],
                                                               "rows": [[12]]}, "error": ""}))
    settings = app_settings.defaults()
    settings["dbchat"]["database_url"] = f"sqlite:///{shop_db.as_posix()}"
    settings["dbchat"]["analyst_sql_check"] = False
    settings_file.write_text(json.dumps(settings), encoding="utf-8")

    def make():
        app = AppTest.from_file(str(ROOT / "src" / "main.py"), default_timeout=120)
        app.query_params["view"] = "discussion"
        return sign_in(app), asked

    yield make
    service.reset()


def test_room_page_chat_opinions_and_actions(room_app):
    app, asked = room_app()
    app.run()
    assert not app.exception
    assert app.button(key="nav_discussion").proto.type == "primary"
    # An agent called on before any question explains how it can help.
    app.button(key="room_agent_critic").click().run()
    assert not app.exception
    assert app.session_state.room_messages[-1]["agent"] == "Critic"

    app.chat_input(key="room_chat_input").set_value(
        "Why was there a sudden drop in transactions recently?").run()
    assert not app.exception
    messages = app.session_state.room_messages
    speakers = [m.get("agent") for m in messages if m["role"] == "agent"]
    assert {"Planner", "Investigator", "Writer", "Critic"} <= set(speakers)
    assert app.session_state.room_answer["plan"]["metric"] == "orders"
    # The Planner calls on the agents with something to say; the Conclusion closes.
    closing = [m for m in messages if m["role"] == "agent"]
    assert closing[-1]["agent"] == "Conclusion" and closing[-1]["kind"] == "opinion"
    assert any(m["agent"] == "Planner" and "final word" in " ".join(m["lines"])
               for m in closing)

    # The SQL agent suggests a check; its button runs it.
    app.button(key="room_agent_sql_agent").click().run()
    assert not app.exception
    index = len(app.session_state.room_messages) - 1
    opinion = app.session_state.room_messages[index]
    assert opinion["kind"] == "opinion" and opinion["action"]["target"] == "sql"
    app.button(key=f"room_act_{index}").click().run()
    assert not app.exception
    assert asked == [opinion["action"]["question"]]
    assert app.session_state.room_messages[-1]["agent"] == "SQL agent"

    # The @ button next to an agent writes "@Agent " in the chat box (not sent).
    count = len(app.session_state.room_messages)
    app.button(key="room_at_lead_analyst").click().run()
    assert not app.exception
    assert app.chat_input(key="room_chat_input").proto.value == "@Lead analyst "
    assert len(app.session_state.room_messages) == count

    # "@Lead analyst ..." asks one agent directly.
    app.chat_input(key="room_chat_input").set_value("@lead analyst what do you think?").run()
    assert not app.exception
    user, reply = app.session_state.room_messages[-2:]
    assert user["to"] == "Lead analyst" and reply["agent"] == "Lead analyst"
    # A mention inside the message works too; each named agent answers.
    app.chat_input(key="room_chat_input").set_value(
        "do you agree with @Writer, @critic?").run()
    assert not app.exception
    user, first, second = app.session_state.room_messages[-3:]
    assert user["to"] == "Writer, Critic" and user["content"] == "do you agree with Writer, Critic?"
    assert (first["agent"], second["agent"]) == ("Writer", "Critic")

    app.button(key="room_agent_compliance").click().run()
    assert app.session_state.room_messages[-1]["agent"] == "Compliance"
    app.button(key="room_agent_liquidity").click().run()
    assert app.session_state.room_messages[-1]["agent"] == "Liquidity"
    app.button(key="room_agent_clients").click().run()
    assert app.session_state.room_messages[-1]["agent"] == "Clients"
    app.button(key="room_agent_conclusion").click().run()
    assert app.session_state.room_messages[-1]["agent"] == "Conclusion"

    app.button(key="room_new_chat").click().run()
    assert app.session_state.room_messages == [] and app.session_state.room_answer is None


# ------------------------------------------------------------ compliance + prompts

def test_compliance_flags_personal_data_and_gdpr(finished):
    events, answer = finished
    messages = room.transcript(events)
    suggestion = room.new_message("SQL agent", "Let me look.", kind="opinion")
    suggestion["action"] = {"label": "List the top customers with their emails",
                            "question": "Which customers in Germany stopped ordering?",
                            "target": "sql"}
    messages.append(suggestion)
    view = room.opinion("Compliance", ctx_for(answer, messages))
    assert "individual customers" in view["text"]
    assert "GDPR" in view["text"] and view["action"]["question"] is None
    before = room.opinion("Compliance", ctx_for(None))
    assert "privacy" in before["text"]


def test_custom_prompt_replaces_the_built_in_one(finished):
    _, answer = finished
    chat = Scripted({"message": "Act now.", "action": None})
    prompts = {"Lead analyst": "Be bold: commit to the most likely cause and push for fast "
                               "action."}
    room.opinion("Lead analyst", ctx_for(answer), chat, prompts=prompts)
    system = chat.calls[0][0]["content"]
    assert "Be bold" in system and room.AGENTS["Lead analyst"]["focus"] not in system
    assert "Use only numbers that appear in the findings" in system   # fixed rules stay
    assert room.instructions("Critic", prompts) == room.AGENTS["Critic"]["focus"]


def test_agent_prompt_settings_validate():
    long = "x" * (app_settings.AGENT_PROMPT_MAX + 5)
    clean, errors = app_settings.validate({"dbchat": {"agent_prompts": {
        "Lead analyst": "  Be conservative.  ", "Critic": room.AGENTS["Critic"]["focus"],
        "Writer": "", "Nobody": "hi", "Planner": long}}})
    prompts = clean["dbchat"]["agent_prompts"]
    assert prompts["Lead analyst"] == "Be conservative."
    assert "Critic" not in prompts and "Writer" not in prompts and "Nobody" not in prompts
    assert len(prompts["Planner"]) == app_settings.AGENT_PROMPT_MAX
    assert any("unknown agent 'Nobody'" in e for e in errors)
    assert any("Planner prompt is longer" in e for e in errors)
    clean, errors = app_settings.validate({})
    assert clean["dbchat"]["agent_prompts"] == {} and not errors


def test_conclusion_has_the_final_word(finished):
    events, answer = finished
    messages = room.transcript(events)
    assert "There is nothing to conclude" in room.opinion("Conclusion", ctx_for(None))["text"]
    for agent in ("Critic", "Compliance"):
        message = room.new_message(agent, room.opinion(agent, ctx_for(answer, messages))["text"],
                                   kind="opinion")
        messages.append(message)
    critic_action = {"label": "Compare with last year", "question": "Did orders fall a year "
                     "earlier too?", "target": "team"}
    messages[-2]["action"] = critic_action
    view = room.opinion("Conclusion", ctx_for(answer, messages))
    assert view["text"].startswith("Final word: the most likely root cause is")
    assert "Compliance, Critic" in view["text"] and "concerns stand" in view["text"]
    assert view["action"] == critic_action
    # With a model it sees the whole discussion, not just the last turns.
    chat = Scripted({"message": "I agree with the Critic.", "action": None})
    long = messages + [room.new_message("Writer", f"note {i}", kind="opinion") for i in range(15)]
    room.opinion("Conclusion", ctx_for(answer, long), chat)
    assert "Compliance: " in chat.calls[0][1]["content"]


def test_clients_suggest_a_service(finished):
    _, answer = finished
    before = room.opinion("Clients", ctx_for(None))
    assert "clients" in before["text"] and before["action"] is None
    view = room.opinion("Clients", ctx_for(answer))
    assert view["text"].startswith("Speaking for the clients:")
    assert view["action"]["question"] is None and view["action"]["label"]
    # The service idea follows the driver: a payment problem -> fix payments.
    fake = dict(answer, findings=[{"id": "F1", "kind": "driver", "title": "Payment: PayPal",
                                   "summary": "PayPal orders fell.", "facts": [],
                                   "strength": 0.9, "dimension": "payment_method",
                                   "segment": "PayPal"}])
    paypal = room.opinion("Clients", ctx_for(fake))
    assert "Fix PayPal payments" in paypal["action"]["label"]


def test_clients_actions_are_always_service_advice(finished):
    _, answer = finished
    chat = Scripted({"message": "We gave up when paying failed.",
                     "action": {"label": "Offer a second way to pay", "question":
                                "Why did payments fail?", "target": "team"}})
    view = room.opinion("Clients", ctx_for(answer), chat)
    assert view["action"] == {"label": "Offer a second way to pay", "question": None,
                              "target": None}


def test_conclusion_mentions_only_agents_who_spoke(finished):
    events, answer = finished
    messages = room.transcript(events)          # Planner, Investigator, ..., Writer, Critic
    assert "Compliance" not in room.spoke(ctx_for(answer, messages))
    chat = Scripted({"message": "Germany is the main cause. I agree with the Critic. "
                                "Compliance concerns are valid. The clients will notice.",
                     "action": None})
    view = room.opinion("Conclusion", ctx_for(answer, messages), chat)
    assert view["source"] == "model" and view["unheard"] == 1
    assert "Compliance" not in view["text"]
    assert "I agree with the Critic." in view["text"] and "The clients will notice." in view["text"]
    prompt = chat.calls[0][1]["content"]
    assert "Agents who have spoken: Planner, Investigator" in prompt
    assert "Compliance" not in prompt.split("Agents who have spoken:")[1].split(".")[0]
    # Once Compliance has spoken it may be named.
    messages.append(room.new_message("Compliance", "Keep to totals.", kind="opinion"))
    chat = Scripted({"message": "Compliance concerns are valid.", "action": None})
    assert room.opinion("Conclusion", ctx_for(answer, messages), chat)["unheard"] == 0
    # A reply that only speaks for silent agents falls back to the rules.
    chat = Scripted({"message": "The Clients agent wants refunds.", "action": None})
    view = room.opinion("Conclusion", ctx_for(answer, room.transcript(events)), chat)
    assert view["source"] == "rules" and "have not spoken" in view["note"]
    assert "Clients" not in view["text"]


def test_compliance_finds_the_consent_breach_and_late_refunds(engine):  # noqa: F811
    germany = list(AnalystTeam(engine, today=TODAY).run(
        "Why did revenue fall in Germany since September 2026?"))
    answer = next(e["answer"] for e in germany if e["type"] == "done")
    view = room.opinion("Compliance", ctx_for(answer, room.transcript(germany)))
    assert "Germany win-back" in view["text"] and "breach" in view["text"]
    assert "data processing agreement" in view["text"]
    assert view["action"]["label"].startswith("Stop sending to customers without consent")
    paypal = list(AnalystTeam(engine, today=TODAY).run(
        "Why did orders drop between 9 and 22 November 2026 compared to the same days last "
        "year?"))
    answer = next(e["answer"] for e in paypal if e["type"] == "done")
    assert answer["plan"]["baseline"]["label"] == "9-22 Nov 2025"
    view = room.opinion("Compliance", ctx_for(answer, room.transcript(paypal)))
    assert "Refunds later than 14 days" in view["text"]
    assert view["action"]["label"].startswith("Clear the refund backlog")


def test_agents_get_their_evidence_first(engine):  # noqa: F811
    events = list(AnalystTeam(engine, today=TODAY).run(
        "Why did revenue fall in Germany since September 2026?"))
    answer = next(e["answer"] for e in events if e["type"] == "done")
    chat = Scripted({"message": "Consent is missing.", "action": None})
    room.opinion("Compliance", ctx_for(answer, room.transcript(events)), chat)
    prompt = chat.calls[0][1]["content"]
    evidence = prompt.split("The evidence most relevant to you:")[1].split("Findings:")[0]
    assert "Germany win-back" in evidence and "Privacy requests" in evidence
    chat = Scripted({"message": "Deliveries were late.", "action": None})
    room.opinion("Clients", ctx_for(answer, room.transcript(events)), chat)
    evidence = chat.calls[0][1]["content"].split("The evidence most relevant to you:")[1]
    assert "What unhappy customers say" in evidence.split("Findings:")[0]


def test_liquidity_reads_the_cash_story(engine):  # noqa: F811
    events = list(AnalystTeam(engine, today=TODAY).run(
        "Why did revenue fall in Germany since September 2026?"))
    answer = next(e["answer"] for e in events if e["type"] == "done")
    view = room.opinion("Liquidity", ctx_for(answer, room.transcript(events)))
    assert view["text"].startswith("Cash is under pressure.")
    assert "credit line drawn: $121,000" in view["text"]
    assert "Dividend of $250,000" in view["text"]
    assert view["action"]["question"] is None and "trade-off" in view["action"]["label"]
    chat = Scripted({"message": "Cash is tight.", "action": None})
    room.opinion("Liquidity", ctx_for(answer, room.transcript(events)), chat)
    evidence = chat.calls[0][1]["content"].split("The evidence most relevant to you:")[1]
    assert "Company cash position" in evidence.split("Findings:")[0]
    stockout = list(AnalystTeam(engine, today=TODAY).run(
        "What happened to electronics sales in March 2025?"))
    answer = next(e["answer"] for e in stockout if e["type"] == "done")
    assert "not the issue" in room.opinion("Liquidity", ctx_for(answer))["text"]


def test_buttons_follow_the_work_then_business_then_final_word():
    assert list(room.AGENTS) == ["Planner", "Investigator", "Lead analyst", "SQL agent",
                                 "Writer", "Critic", "Clients", "Compliance", "Liquidity",
                                 "Conclusion"]
    groups = [spec["group"] for spec in room.AGENTS.values()]
    assert groups == sorted(groups, key=["analysis", "business", "final"].index)
    assert set(groups) == set(room.GROUPS)



def test_planner_calls_the_relevant_agents_then_the_conclusion(engine):  # noqa: F811
    def wrap(question):
        events = list(AnalystTeam(engine, today=TODAY).run(question, force=True))
        answer = next(e["answer"] for e in events if e["type"] == "done")
        return room.wrap_up(ctx_for(answer, room.transcript(events)))

    text, agents = wrap("Why did revenue fall in Germany since September 2026?")
    assert agents == ["Clients", "Compliance", "Liquidity", "Conclusion"]
    assert text.startswith("The analysis is done. Clients, Compliance and Liquidity:")
    text, agents = wrap("What was revenue by month in 2024?")
    assert agents[-1] == "Conclusion"


def test_conclusion_always_answers_once_the_team_has(finished):
    finished = finished[1]
    quiet = dict(finished, findings=[{"id": "F1", "kind": "headline", "title": "Revenue",
                                      "summary": "Revenue was $1,000 in 2024.", "facts": [],
                                      "strength": 1.0}])
    view = room.opinion("Conclusion", ctx_for(quiet))
    assert view["text"].startswith("Final word: Revenue was $1,000 in 2024.")
    view = room.opinion("Conclusion", ctx_for(dict(finished, findings=[])))
    assert view["text"].startswith("Final word: the team found no data")
    assert "nothing to conclude yet" in room.opinion("Conclusion", ctx_for(None))["text"]


def test_planner_hands_over_when_the_analysis_fails(room_app, monkeypatch):
    from src.dbchat import service

    class Broken:
        def run(self, question, previous=None, force=False):
            yield {"type": "agent", "agent": "Planner", "text": "Reading the question"}
            yield {"type": "error", "message": "A query failed: no such table"}

    monkeypatch.setattr(service, "make_team", lambda *a, **k: Broken())
    app, asked = room_app()
    app.run()
    app.chat_input(key="room_chat_input").set_value("How many orders?").run()
    assert not app.exception
    messages = app.session_state.room_messages
    planner = [m for m in messages if m.get("agent") == "Planner"][-1]
    assert "giving the question to the SQL agent" in planner["lines"][0]
    assert asked == ["How many orders?"] and messages[-1]["agent"] == "SQL agent"

    # The SQL agent fails too: the Planner still ends the conversation.
    monkeypatch.setattr(service, "sql_agent_for", lambda config, mcp: lambda q: {
        "content": "", "table": None, "error": "database is locked"})
    app.chat_input(key="room_chat_input").set_value("How many orders?").run()
    assert not app.exception
    last = app.session_state.room_messages[-1]
    assert last["agent"] == "Planner" and "database is locked" in last["lines"][0]
    assert "Ask again with a measure" in last["lines"][0]


def test_mentions_anywhere_in_the_message():
    from src.discussion_page import MENTION_SCRIPT, mentions

    assert mentions("@Critic: is this right?") == (["Critic"], "is this right?")
    assert mentions("why did @lead analyst and @Critic say that?") == (
        ["Lead analyst", "Critic"], "why did Lead analyst and Critic say that?")
    assert mentions("@Critic @Writer @critic agree?") == (["Critic", "Writer"], "agree?")
    assert mentions("revenue in Germany") == ([], "revenue in Germany")
    # The browser script inserts at the cursor and keeps the text around it.
    assert "selectionStart" in MENTION_SCRIPT and "before + text + after" in MENTION_SCRIPT



def test_starter_questions_bring_in_the_business_agents(engine):  # noqa: F811
    from src.discussion_page import STARTERS

    for question in STARTERS:
        events = list(AnalystTeam(engine, today=TODAY).run(question, force=True))
        answer = next(e["answer"] for e in events if e["type"] == "done")
        _, agents = room.wrap_up(ctx_for(answer, room.transcript(events), question))
        assert "Clients" in agents and agents[-1] == "Conclusion", question


def test_topic_of_a_question():
    assert room.topic("Why did we run short of cash since September?") == ("cash", "Liquidity")
    assert room.topic("Can we afford the Black Friday stock?") == ("cash", "Liquidity")
    assert room.topic("What are customers unhappy about?") == ("customers", "Clients")
    assert room.topic("What do German customers need from us?") == ("customers", "Clients")
    assert room.topic("Why did revenue fall in Q2 2026?") == (None, None)


def _run(engine, question):  # noqa: F811
    events = list(AnalystTeam(engine, today=TODAY).run(question, force=True))
    answer = next(e["answer"] for e in events if e["type"] == "done")
    return answer, room.transcript(events)


def test_cash_question_gets_a_cash_answer(engine):  # noqa: F811
    question = "Why did we run short of cash and draw on the credit line since September 2026?"
    answer, messages = _run(engine, question)
    text, agents = room.wrap_up(ctx_for(answer, messages, question))
    assert agents[0] == "Liquidity" and agents[-1] == "Conclusion"
    assert "question about cash, so Liquidity speaks first" in text
    final = room.opinion("Conclusion", ctx_for(answer, messages, question))["text"]
    assert final.startswith("Final word: cash got tight because more money goes out than "
                            "comes in")
    assert "Dividend of $250,000" in final and "dividend $250,000 (none before)" in final
    assert "VoltSupply now gives us" in final and "credit line covers the gap" in final
    assert "fall due in the next 30 days" in final and "left on the credit line" in final
    # The model is told what the question is about and gets the cash evidence.
    chat = Scripted({"message": "Cash is tight.", "action": None})
    room.opinion("Conclusion", ctx_for(answer, messages, question), chat)
    prompt = chat.calls[0][1]["content"]
    assert "This is a question about cash" in prompt
    assert "Company cash flows" in prompt.split("Findings:")[0]


def test_customer_question_gets_complaints_and_requests(engine):  # noqa: F811
    question = ("Why did customers in Germany stop buying since September 2026, and what do "
                "they need from us?")
    answer, messages = _run(engine, question)
    _, agents = room.wrap_up(ctx_for(answer, messages, question))
    assert agents[0] == "Clients"
    clients = room.opinion("Clients", ctx_for(answer, messages, question))["text"]
    assert clients.startswith("Speaking for the clients: what bothers us most is late "
                              "deliveries in Germany")
    assert "delivery tracking (" in clients and "free next-day delivery (" in clients
    final = room.opinion("Conclusion", ctx_for(answer, messages, question))["text"]
    assert final.startswith("Final word: customers are unhappy about")
    assert "The NPS in Germany fell" in final and "What they ask for and need:" in final


def test_overview_questions_read_the_service_data(engine):  # noqa: F811
    question = "What are customers unhappy about since September 2026?"
    answer, messages = _run(engine, question)
    assert answer["plan"]["intent"] == "overview"
    assert {"customer_requests", "late_deliveries"} <= {f.get("signal")
                                                         for f in answer["findings"]}
