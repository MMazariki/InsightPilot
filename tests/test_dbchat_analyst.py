"""DBChat analyst team: periods, rules, engine, critic, the team and the page.

Offline: the database is the SQLite demo shop (scripts/create_dbchat_sample_db.py,
with its planted events) and the analyst model is scripted (``FakeChat``).
"""

import json
import sqlite3
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

from src import settings as app_settings
from src.dbchat.analyst import agents, critic, periods, report, semantic
from src.dbchat.analyst.engine import Engine, EngineError
from src.dbchat.analyst.periods import Period
from src.dbchat.analyst.team import AnalystTeam

ROOT = Path(__file__).resolve().parents[1]
TODAY = date(2026, 12, 19)
DATA_END = date(2026, 12, 18)


@pytest.fixture(scope="module")
def shop_db(tmp_path_factory):
    path = tmp_path_factory.mktemp("analyst") / "shop.db"
    subprocess.run([sys.executable, str(ROOT / "scripts" / "create_dbchat_sample_db.py"),
                    str(path)], check=True, capture_output=True)
    return path


class SqliteRunner:
    """``run_query`` like the MCP tool, straight on SQLite (fast)."""

    def __init__(self, path):
        self.con = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True,
                                   check_same_thread=False)
        self.sql = []

    def __call__(self, sql, params, limit):
        self.sql.append(sql)
        try:
            cursor = self.con.execute(sql, params or {})
        except sqlite3.Error as exc:
            return {"error": str(exc)}
        rows = cursor.fetchmany(limit + 1)
        return {"columns": [d[0] for d in cursor.description], "rows": [list(r) for r in rows[:limit]],
                "truncated": len(rows) > limit}


@pytest.fixture(scope="module")
def runner(shop_db):
    return SqliteRunner(shop_db)


@pytest.fixture
def engine(runner):
    return Engine(runner, semantic.default_model(), "sqlite")


class FakeChat:
    """The analyst model, scripted per role (planner, lead analyst, writer)."""

    def __init__(self, planner=None, lead=None, writer=None):
        self.replies = {"planner": list(planner or []), "lead": list(lead or []),
                        "writer": list(writer or [])}
        self.calls = []

    def __call__(self, messages):
        system = messages[0]["content"]
        role = ("planner" if system.startswith("You plan") else
                "lead" if "lead analyst" in system else "writer")
        self.calls.append((role, messages))
        queue = self.replies[role]
        if not queue:
            raise RuntimeError(f"no scripted {role} reply")
        reply = queue.pop(0)
        if callable(reply):
            reply = reply(messages)
        return reply if isinstance(reply, str) else json.dumps(reply)


def roles(chat):
    return [role for role, _ in chat.calls]


# ------------------------------------------------------------------ periods

@pytest.mark.parametrize("question, current, baseline", [
    ("Why did revenue drop in November compared to October?", "November 2026", "October 2026"),
    ("why did revenue fall in the second quarter of 2026?", "Q2 2026", None),
    ("first half of 2025 vs first half of 2026", "H1 2026", "H1 2025"),
    ("Q2 2026 vs Q2 2025", "Q2 2026", "Q2 2025"),
    ("march of 2025 vs march 2026", "March 2026", "March 2025"),
    ("sales in 2025 compared to 2024", "2025", "2024"),
    ("what happened last week", "last week", None),
    ("revenue this month", "1-18 Dec 2026", None),
    ("why did sales drop year over year in november", "November 2026", "November 2025"),
    ("why did orders drop between 2026-11-09 and 2026-11-22", "9-22 Nov 2026", None),
    ("what may have caused the drop", None, None),
])
def test_periods_are_read_in_code(question, current, baseline):
    cur, base = periods.find(question, TODAY, DATA_END)
    assert (cur.text() if cur else None) == current
    assert (base.text() if base else None) == baseline


def test_partial_period_is_compared_on_the_same_days():
    cur, base = periods.find("this month vs last month", TODAY, DATA_END)
    assert (cur.start, cur.end) == (date(2026, 12, 1), date(2026, 12, 18))
    assert (base.start, base.end) == (date(2026, 11, 1), date(2026, 11, 18))


def test_previous_and_year_before():
    q2 = periods.quarter(2026, 2)
    assert periods.previous(q2) == Period(date(2026, 1, 1), date(2026, 3, 31))
    weeks = Period(date(2026, 11, 9), date(2026, 11, 22))
    assert periods.previous(weeks) == Period(date(2026, 10, 26), date(2026, 11, 8))
    assert periods.year_before(periods.month(2024, 2)) == periods.month(2023, 2)


# ------------------------------------------------------------------ rules

@pytest.mark.parametrize("question, intent", [
    ("Why did revenue drop last month?", "explain_change"),
    ("What caused the sudden drop in transactions?", "explain_change"),
    ("There was a sudden drop in orders", "explain_change"),
    ("How are we doing?", "overview"),
    ("Show me the revenue trend over time", "trend"),
    ("Which country is underperforming?", "breakdown"),
    ("Top 5 customers by revenue", None),
    ("Revenue by product category", None),
])
def test_intent_rules(question, intent):
    assert agents.intent_from_text(question) == intent


def test_router_and_metric_rules():
    model = semantic.default_model()
    assert agents.wants_analysis("Why did revenue fall in Q2 2026?")
    assert agents.wants_analysis("لماذا انخفضت المبيعات في نوفمبر؟")
    assert not agents.wants_analysis("Which 5 customers spent the most?")
    assert not agents.wants_analysis("How many orders per status?")
    assert agents.metric_from_text("sudden drop in transactions", model) == "orders"
    assert agents.metric_from_text("why did sales fall", model) == "revenue"
    assert agents.metric_from_text("average order value is down", model) == "aov"
    assert agents.metric_from_text("cancellation rate went up", model) == "cancellation_rate"
    assert agents.direction_from_text("why did revenue drop") == "drop"
    assert agents.direction_from_text("why did revenue jump") == "rise"


def test_named_values_become_filters():
    catalog = {"country": ["Germany", "United Kingdom", "USA"],
               "channel": ["web", "mobile_app", "marketplace"],
               "category": ["Home", "Electronics"]}
    found = agents.filters_from_text("Why did mobile app sales in the United Kingdom fall?",
                                     catalog)
    assert found == {"country": "United Kingdom", "channel": "mobile_app"}
    assert agents.filters_from_text("why did revenue drop at home?", {"category": ["Home"]}) \
        == {"category": "Home"}
    assert agents.dimension_from_text("Which country is underperforming?",
                                      semantic.default_model()) == "country"


# ------------------------------------------------------------------ semantic model

def test_semantic_model_validation():
    assert semantic.parse("") == semantic.DEFAULT_MODEL
    with pytest.raises(semantic.ModelError, match="not valid JSON"):
        semantic.parse("{nope")
    broken = semantic.default_model()
    broken["ratios"]["aov"]["den"] = "missing"
    with pytest.raises(semantic.ModelError, match="Ratio 'aov'"):
        semantic.parse(broken)
    broken = semantic.default_model()
    broken["drivers"].append("planet")
    with pytest.raises(semantic.ModelError, match="planet"):
        semantic.parse(broken)


# ------------------------------------------------------------------ engine

def test_totals_match_plain_sql(engine, runner):
    nov = periods.month(2026, 11)
    totals = engine.totals(nov)
    plain = runner("SELECT SUM(oi.quantity * oi.unit_price) FROM order_items oi JOIN orders o "
                   "ON o.id = oi.order_id WHERE o.status <> 'cancelled' AND o.ordered_on "
                   "BETWEEN '2026-11-01' AND '2026-11-30'", {}, 5)["rows"][0][0]
    assert totals["revenue"] == pytest.approx(plain)
    assert totals["aov"] == pytest.approx(totals["revenue"] / totals["orders"])
    assert totals["cancellation_rate"] == pytest.approx(
        totals["cancelled_orders"] / totals["placed_orders"])
    assert engine.data_range() == (date(2024, 1, 1), DATA_END)


def test_compare_adds_up_and_decomposition_is_exact(engine):
    cur, base = periods.month(2026, 11), periods.month(2026, 10)
    comparison = engine.compare("country", "revenue", cur, base)
    assert sum(r["delta"] for r in comparison["rows"]) == pytest.approx(comparison["delta"])
    assert sum(r["share_of_change"] for r in comparison["rows"]) == pytest.approx(1.0)
    parts = engine.decompose(engine.totals(cur), engine.totals(base))
    assert sum(p["effect"] for p in parts["parts"]) == pytest.approx(parts["delta"])


def test_planted_causes_rank_first(engine):
    """Sep-Nov 2026 vs 2025: a competitor in Germany, Home prices up 18%."""

    cur = Period(date(2026, 9, 1), date(2026, 11, 30))
    base = periods.year_before(cur)
    country = engine.compare("country", "revenue", cur, base)
    category = engine.compare("category", "revenue", cur, base)
    assert country["rows"][0]["segment"] == "Germany"
    assert category["rows"][0]["segment"] == "Home"
    # PayPal failures, 9-22 Nov 2026: cancellations concentrate in PayPal.
    failures = Period(date(2026, 11, 9), date(2026, 11, 22))
    cancelled = engine.compare("payment_method", "cancelled_orders", failures,
                               periods.previous(failures))
    assert cancelled["rows"][0]["segment"] == "paypal"
    assert cancelled["delta"] > 0


def test_unusual_periods_are_found(engine):
    outage = engine.find_changes("orders", "week", end=date(2025, 9, 30), lookback=16)
    assert any(r["start"] <= date(2025, 7, 20) <= r["end"] for r in outage["runs"])
    recent = engine.find_changes("revenue", "week", lookback=26)
    assert any(r["start"] <= date(2026, 11, 15) <= r["end"] for r in recent["runs"])


def test_expected_baseline_scaling(engine):
    cur = periods.month(2026, 10)
    base = periods.year_before(cur)
    plain = engine.compare("country", "orders", cur, base)
    scaled = engine.compare("country", "orders", cur, base, baseline_scale=1.1)
    assert scaled["baseline"] == pytest.approx(plain["baseline"] * 1.1)
    assert scaled["baseline_scale"] == 1.1


def test_failed_query_raises(runner):
    model = semantic.default_model()
    model["measures"]["revenue"]["sql"] = "SUM(nope)"
    engine = Engine(runner, model, "sqlite")
    with pytest.raises(EngineError, match="nope"):
        engine.totals(periods.month(2026, 11))


# ------------------------------------------------------------------ critic

def test_critic_checks_every_number():
    facts = ["Revenue fell from $287,148 in October 2026 to $250,000 in November 2026 "
             "(-$37,148, -12.9%).", "Country Germany: 79% of the total change."]
    assert critic.unsupported("Revenue fell 12.9% (about $37k), 79% of it in Germany.",
                              facts) == []
    assert critic.unsupported("Revenue fell 13% in 2026 over 3 weeks.", facts) == []
    assert critic.unsupported("Revenue fell 25% to $199,000.", facts) == ["25%", "$199,000"]
    reply = {"answer": "Revenue fell 12.9%. It fell 40% in Spain.",
             "drivers": [{"finding": "F9", "explanation": ""}], "caveats": []}
    problems = critic.review(reply, facts, {"F1"})
    assert "40%" in problems[0] and "F9" in problems[1]
    cleaned, removed = critic.strip_unsupported(reply, facts)
    assert cleaned["answer"] == "Revenue fell 12.9%." and removed == 1


def test_report_formats():
    model = semantic.default_model()
    assert report.value(model, "revenue", 1234.5) == "$1,234"
    assert report.value(model, "aov", 99.456) == "$99.46"
    assert report.value(model, "cancellation_rate", 0.0871) == "8.7%"
    assert report.delta(model, "cancellation_rate", 0.04) == "+4.0 points"
    assert report.delta(model, "revenue", -3000) == "-$3,000"


# ------------------------------------------------------------------ team

def run_team(team, question, **kwargs):
    events = list(team.run(question, **kwargs))
    done = [e for e in events if e["type"] == "done"]
    return events, done[0]["answer"] if done else None


def test_rules_only_team_finds_the_recent_drop(engine):
    team = AnalystTeam(engine, chat=None, today=TODAY)
    events, answer = run_team(team, "Why was there a sudden drop in transactions recently?")
    agents_seen = [e["agent"] for e in events if e["type"] == "agent"]
    assert agents_seen[:2] == ["Planner", "Planner"]
    assert {"Investigator", "Writer", "Critic"} <= set(agents_seen)
    assert answer["plan"]["intent"] == "explain_change" and answer["plan"]["metric"] == "orders"
    drivers = [f for f in answer["findings"] if f["kind"] == "driver"]
    top = {f["segment"] for f in sorted(drivers, key=lambda f: -f["strength"])[:3]}
    assert "Germany" in top
    assert "**Main drivers**" in answer["markdown"]
    assert "**How the change splits**" in answer["markdown"]
    assert any(e["type"] == "query" for e in events)


def test_lookup_is_handed_to_the_sql_agent(engine):
    team = AnalystTeam(engine, chat=None, today=TODAY)
    events, answer = run_team(team, "Top 5 customers by revenue")
    assert answer is None and events[-1]["type"] == "handoff"
    # Forced (Analyst mode) it is analysed anyway.
    _, forced = run_team(AnalystTeam(engine, chat=None, today=TODAY),
                         "Top 5 customers by revenue", force=True)
    assert forced is not None


def test_model_team_with_rewrite_and_drilldowns(engine):
    def writer_first(messages):
        return {"answer": "Revenue fell 99% because of Mars.",
                "drivers": [{"finding": "F7", "explanation": "x"}], "caveats": [],
                "next_questions": ["Revenue by month?"]}

    def writer_fixed(messages):
        assert "99%" in messages[-1]["content"]          # the critic's feedback
        facts = messages[1]["content"]
        number = next(t for t, _n, p in critic.numbers(facts) if p)
        return {"answer": f"Revenue moved {number}.",
                "drivers": [{"finding": "F2", "explanation": ""}], "caveats": [],
                "next_questions": ["How did Germany develop by month?"]}

    chat = FakeChat(lead=[{"hypotheses": [{"finding": "F3", "why": "x"}],
                           "drilldowns": [{"dimension": "country", "value": "germany",
                                           "by": "category"},
                                          {"dimension": "planet", "value": "Mars",
                                           "by": "category"}],
                           "sql_check": ""}],
                    writer=[writer_first, writer_fixed])
    team = AnalystTeam(engine, chat=chat, today=TODAY)
    events, answer = run_team(team, "Why did revenue fall in Q4 2026 compared to Q4 2025?")
    assert roles(chat) == ["lead", "writer", "writer"]        # rules planned it
    lead_text = [e["text"] for e in events if e["type"] == "agent"
                 and e["agent"] == "Lead analyst"]
    assert lead_text == ["Digging into Germany by category"]  # the invalid one dropped
    assert "after one rewrite" in answer["review"]
    assert "Mars" not in answer["markdown"]
    assert answer["next_questions"] == ["How did Germany develop by month?"]


def test_unfixable_writer_sentences_are_removed(engine):
    bad = {"answer": "Revenue changed a lot. It fell by 77.7% in Atlantis.",
           "drivers": [], "caveats": [], "next_questions": []}
    chat = FakeChat(lead=[{}], writer=[bad, bad])
    team = AnalystTeam(engine, chat=chat, today=TODAY)
    _, answer = run_team(team, "Why did revenue drop in November 2026 vs October 2026?")
    assert "77.7%" not in answer["markdown"]
    assert "removed 1 sentence" in answer["review"]
    assert "**Main drivers**" in answer["markdown"]          # filled from the findings


def test_model_failures_fall_back_to_rules_and_report(engine):
    chat = FakeChat()                                        # every call fails
    team = AnalystTeam(engine, chat=chat, today=TODAY)
    _, answer = run_team(team, "Show me how things went", force=True)
    assert answer is not None
    assert "plain report used" in answer["review"]
    assert any("planner model failed" in n for n in answer["notes"])


def test_planner_model_fills_gaps(engine):
    chat = FakeChat(planner=[{"intent": "breakdown", "metric": "revenue",
                              "dimension": "channel", "filters": {"country": "germany"},
                              "current": {"start": "2026-09-01", "end": "2026-11-30"}}],
                    writer=[{"answer": "", "drivers": [], "caveats": [], "next_questions": []}])
    team = AnalystTeam(engine, chat=chat, today=TODAY)
    _, answer = run_team(team, "Tell me about the sales channels there")
    plan = answer["plan"]
    assert plan["intent"] == "breakdown" and plan["dimension"] == "channel"
    assert plan["filters"] == {"country": "Germany"}
    assert plan["current"]["start"] == "2026-09-01"


def test_follow_up_keeps_the_previous_periods(engine):
    team = AnalystTeam(engine, chat=None, today=TODAY)
    _, first = run_team(team, "Why did revenue drop in November 2026 vs October 2026?")
    _, second = run_team(AnalystTeam(engine, chat=None, today=TODAY, catalog=team.catalog),
                         "Why did that happen in Germany?", previous=first["plan"])
    assert second["plan"]["current"] == first["plan"]["current"]
    assert second["plan"]["filters"] == {"country": "Germany"}


def test_sql_agent_check_and_arabic(engine):
    asked = []

    def sql_agent(question):
        asked.append(question)
        return {"content": "Paid search spend fell to 1,500.", "table": None}

    chat = FakeChat(lead=[{"drilldowns": [], "sql_check": "How did marketing spend change?"}],
                    writer=[{"answer": "تراجعت الطلبات.", "drivers": [], "caveats": [],
                             "next_questions": []}])
    team = AnalystTeam(engine, chat=chat, today=TODAY, sql_agent=sql_agent,
                       translate=lambda q: "Why did orders drop in November 2026?")
    events, answer = run_team(team, "لماذا انخفضت الطلبات في نوفمبر 2026؟")
    assert asked and asked[0].startswith("How did marketing spend change?")
    assert any(f["kind"] == "sql" for f in answer["findings"])
    assert answer["plan"]["metric"] == "orders"
    assert "Write the text fields in Arabic" in chat.calls[-1][1][0]["content"]
    assert "**أهم الأسباب**" in answer["markdown"]


def test_trend_overview_breakdown(engine):
    for question, kind in (("Show the revenue trend", "trend"), ("How are we doing?", "overview"),
                           ("Which country is underperforming?", "breakdown")):
        team = AnalystTeam(engine, chat=None, today=TODAY)
        _, answer = run_team(team, question)
        assert answer["plan"]["intent"] == kind, question
        assert answer["markdown"]
    team = AnalystTeam(engine, chat=None, today=TODAY)
    _, answer = run_team(team, "Which country is underperforming?")
    segments = [f for f in answer["findings"] if f["kind"] == "segment"]
    assert segments and segments[0]["segment"] == "Germany"


# ------------------------------------------------------------------ settings

def test_analyst_settings_validate():
    clean, errors = app_settings.validate({"dbchat": {"analyst_mode": "sometimes",
                                                      "semantic_model": "{broken",
                                                      "analyst_drilldowns": 9}})
    assert clean["dbchat"]["analyst_mode"] == "auto"
    assert clean["dbchat"]["semantic_model"] == ""
    assert clean["dbchat"]["analyst_drilldowns"] == 2
    assert len([e for e in errors if e.startswith("DBChat")]) == 3
    clean, errors = app_settings.validate({"dbchat": {
        "analyst_mode": "always", "analyst": {"provider": "anthropic",
                                              "model": "claude-opus-5-5"}}})
    assert not errors and clean["dbchat"]["analyst"]["provider"] == "anthropic"


# ------------------------------------------------------------------ page

@pytest.fixture
def analyst_app(tmp_path, monkeypatch, shop_db):
    import importlib.util

    if importlib.util.find_spec("powerbi_embed_component") is None:
        pytest.skip("powerbi_embed_component is not installed")
    from streamlit.testing.v1 import AppTest

    from conftest import sign_in
    from src import dbchat_page, llm
    from src.dbchat import service

    settings_file = tmp_path / "settings.json"
    monkeypatch.setattr(app_settings, "SETTINGS_FILE", settings_file)
    monkeypatch.setattr(app_settings, "SECRETS_FILE", tmp_path / "secrets.bin")
    monkeypatch.setenv("INSIGHTPILOT_AGENT", "structured")
    monkeypatch.setattr(llm, "list_ollama_models", lambda *a, **k: ["qwen2.5:7b-instruct"])
    monkeypatch.setattr(dbchat_page, "capabilities", lambda *a: ["completion", "tools"])
    monkeypatch.setattr(service, "SERVER_LOG", tmp_path / "mcp.log")
    settings = app_settings.defaults()
    settings["dbchat"]["database_url"] = f"sqlite:///{shop_db.as_posix()}"
    settings["dbchat"]["analyst_sql_check"] = False
    settings_file.write_text(json.dumps(settings), encoding="utf-8")
    dbchat_page._capabilities.clear()
    chats = []

    def make(chat=None):
        chats.append(chat)
        monkeypatch.setattr(service, "analyst_chat", lambda config, api_key="": chat)
        app = AppTest.from_file(str(ROOT / "src" / "main.py"), default_timeout=90)
        app.query_params["view"] = "dbchat"
        return sign_in(app)

    yield make
    service.reset()


def test_page_routes_analysis_questions_to_the_team(analyst_app):
    chat = FakeChat(lead=[{}], writer=[lambda m: {
        "answer": "Revenue fell in Q2 2026.", "drivers": [], "caveats": [],
        "next_questions": ["How did Home develop by month?"]}])
    app = analyst_app(chat)
    app.run()
    assert not app.exception
    app.chat_input(key="dbchat_chat_input").set_value("Why did revenue fall in Q2 2026?").run()
    assert not app.exception
    message = app.session_state.dbchat_messages[-1]
    assert message["kind"] == "analysis" and not message["error"]
    assert message["answer"]["markdown"].startswith("Revenue fell in Q2 2026.")
    assert app.session_state.dbchat_last_plan["current"]["start"] == "2026-04-01"
    assert any("Analyst team" in e.label for e in app.expander)
    # A follow-up button asks the next question.
    app.button(key="dbchat_next_1_0").click().run()
    assert not app.exception
    assert app.session_state.dbchat_messages[-2]["content"] == "How did Home develop by month?"


def test_sql_mode_skips_the_team(analyst_app, monkeypatch):
    from src.dbchat import service
    from src.dbchat.agent import Agent

    from test_dbchat import FakeLLM

    fake = FakeLLM(("Done.", []))
    monkeypatch.setattr(service, "make_agent", lambda config, mcp: Agent(
        fake, mcp.call, mcp.ollama_tools()))
    app = analyst_app(FakeChat())
    app.run()
    app.segmented_control(key="dbchat_mode").set_value("sql").run()
    app.chat_input(key="dbchat_chat_input").set_value("Why did revenue fall in Q2 2026?").run()
    assert not app.exception
    message = app.session_state.dbchat_messages[-1]
    assert message.get("kind") != "analysis" and message["content"] == "Done."


def test_analyst_model_output_is_capped(monkeypatch):
    """A 7B model once looped 14,000 tokens inside a JSON reply."""

    from src import llm
    from src.dbchat import service

    seen = []
    monkeypatch.setattr(llm, "chat_once", lambda config, messages, api_key="": seen.append(
        config) or "{}")
    config = app_settings.defaults()["dbchat"]
    assert config["analyst"]["max_output_tokens"] == 1500
    config["analyst"]["max_output_tokens"] = None
    service.analyst_chat(config)([{"role": "user", "content": "x"}])
    assert seen[0]["max_output_tokens"] == service.ANALYST_MAX_TOKENS


def test_sql_agent_output_is_capped():
    from src.dbchat import service

    class FakeMcp:
        call = None

        def ollama_tools(self):
            return []

    agent = service.make_agent(app_settings.defaults()["dbchat"], FakeMcp())
    assert agent.options["num_predict"] == service.SQL_MAX_TOKENS


def test_headline_is_not_listed_as_a_driver(engine):
    chat = FakeChat(lead=[{}], writer=[lambda m: {
        "answer": "Orders changed.", "drivers": [{"finding": "F1", "explanation": ""},
                                                 {"finding": "F2", "explanation": ""}],
        "caveats": [], "next_questions": []}])
    _, answer = run_team(AnalystTeam(engine, chat=chat, today=TODAY),
                         "Why did orders drop in November 2026 vs October 2026?")
    kinds = {f["id"]: f["kind"] for f in answer["findings"]}
    assert kinds["F1"] == "headline" and kinds["F2"] == "decomposition"
    drivers_section = answer["markdown"].split("**Main drivers**")[1].split("**How")[0]
    assert "How the change splits" not in drivers_section


def test_chosen_baseline_follows_the_question_direction(engine):
    """"Drop since September" against May-Aug is a rise (the season): the
    team compares with the same period last year instead."""

    team = AnalystTeam(engine, chat=None, today=TODAY)
    events, answer = run_team(team, "Why did revenue drop since September 2026?")
    assert answer["plan"]["baseline"]["start"] == "2025-09-01"
    assert answer["markdown"].startswith("Revenue fell")
    assert any("the opposite of the question" in n for n in answer["notes"])
    assert any(e["type"] == "agent" and "the opposite of the question" in e["text"]
               for e in events)
    top = {f["segment"] for f in sorted([f for f in answer["findings"] if f["kind"] == "driver"],
                                        key=lambda f: -f["strength"])[:3]}
    assert top & {"Germany", "Home"}
    # A rise question keeps the months just before; a named baseline is kept.
    _, rise = run_team(AnalystTeam(engine, today=TODAY),
                       "Why did revenue grow since September 2026?")
    assert rise["plan"]["baseline"]["start"] == "2026-05-01"
    _, named = run_team(AnalystTeam(engine, today=TODAY),
                        "Why did revenue drop in November compared to October?")
    assert named["plan"]["baseline"]["start"] == "2026-10-01" and not named["notes"]


# ------------------------------------------------------------ service data

def test_service_data_tells_the_planted_stories(runner):
    def one(sql):
        return runner(sql, {}, 5)["rows"][0]

    # The sales tables are the same as before the service data was added.
    assert one("SELECT COUNT(*) FROM orders")[0] == 38462
    late = one("SELECT 1.0 * SUM(s.delivered_on > s.promised_on) / COUNT(*) FROM shipments s "
               "JOIN orders o ON o.id = s.order_id JOIN customers c ON c.id = o.customer_id "
               "WHERE c.country = 'Germany' AND s.carrier = 'ParcelOne'")[0]
    before = one("SELECT 1.0 * SUM(s.delivered_on > s.promised_on) / COUNT(*) FROM shipments s "
                 "JOIN orders o ON o.id = s.order_id WHERE s.carrier = 'Rheinpost'")[0]
    assert late > 0.2 and before < 0.1
    failed = one("SELECT COUNT(*) FROM payment_attempts WHERE error_code IN ('PP-TIMEOUT', "
                 "'PP-5XX') AND attempted_on NOT BETWEEN '2026-11-09' AND '2026-11-22'")[0]
    assert failed == 0
    assert one("SELECT COUNT(*) FROM support_tickets WHERE topic = 'app_problem' AND "
               "opened_on BETWEEN '2025-07-14' AND '2025-07-27'")[0] > 400
    assert one("SELECT COUNT(*) FROM business_log")[0] == 27


def test_signals_explain_the_paypal_and_germany_stories(engine):
    team = AnalystTeam(engine, chat=None, today=TODAY)
    events, answer = run_team(team, "Why did revenue fall in Germany since September 2026?")
    signals = {f["signal"]: f for f in answer["findings"] if f["kind"] in ("signal", "log")}
    assert "late deliveries in Germany" in signals["late_deliveries"]["summary"]
    assert "ParcelOne" in signals["carriers"]["summary"]
    assert any("Nordkauf launched" in fact for fact in signals["business_log"]["facts"])
    assert "Nordkauf" in signals["competitors"]["summary"]
    assert any(e["type"] == "agent" and e["text"].startswith("Checking the service data")
               for e in events)
    # A signal that cannot apply the question's filter is left out, not run unfiltered.
    assert "stock" not in signals
    _, paypal = run_team(AnalystTeam(engine, chat=None, today=TODAY),
                         "Why did orders drop between 9 and 22 November 2026 compared to the "
                         "same days last year?")
    facts = " ".join(f for x in paypal["findings"] if x["kind"] == "signal" for f in x["facts"])
    assert "failure rate for paypal" in facts and "PP-TIMEOUT" in facts


def test_signal_facts_format_and_thresholds():
    current, baseline = Period(date(2026, 11, 1), date(2026, 11, 30)), \
        Period(date(2025, 11, 1), date(2025, 11, 30))
    spec = {"label": "Support tickets", "kind": "change", "format": "count",
            "what": "tickets about", "min_n": 10, "min_change": 5, "min_rel": 0.3}
    facts = report.signal_facts(spec, [{"segment": "payment_problem", "value": 51},
                                       {"segment": "account", "value": 60}],
                                [{"segment": "payment_problem", "value": 5},
                                 {"segment": "account", "value": 55},
                                 {"segment": "gone", "value": 40}], current, baseline)
    assert facts[0].startswith("Support tickets, tickets about payment problem: 51 in")
    assert "(+920.0%)" in facts[0] and not any("account" in f for f in facts)
    assert any("gone: 0 in" in f for f in facts)
    nps = {"label": "Net Promoter Score", "kind": "change", "format": "number", "decimals": 0,
           "what": "NPS in", "min_n": 15, "min_change": 15, "delta_unit": " points"}
    facts = report.signal_facts(nps, [{"segment": "Germany", "value": -45, "n": 29},
                                      {"segment": "all", "value": -45, "n": 29},
                                      {"segment": "Japan", "value": 10, "n": 3}],
                                [{"segment": "Germany", "value": 15, "n": 70},
                                 {"segment": "all", "value": 15, "n": 70},
                                 {"segment": "Japan", "value": 60, "n": 4}], current, baseline)
    assert facts == ["Net Promoter Score, NPS in Germany: -45 in November 2026 vs 15 in "
                     "November 2025 (-60 points)."]
    for fact in facts:
        assert not critic.unsupported(fact, facts)


def test_missing_service_tables_are_skipped(runner):
    model = semantic.default_model()
    model["signals"] = [{"name": "nothing", "label": "No such table", "kind": "change",
                         "sql": "SELECT a AS segment, b AS value FROM no_such_table "
                                "WHERE x >= {start}{filters}"}]
    team = AnalystTeam(Engine(runner, model, "sqlite"), chat=None, today=TODAY)
    _, answer = run_team(team, "Why did revenue fall in Q2 2026?")
    assert answer and any("Service data not available: No such table" in n
                          for n in answer["notes"])
    with pytest.raises(semantic.ModelError):
        semantic.parse({**model, "signals": [{"name": "x", "sql": "s", "kind": "odd"}]})


@pytest.mark.parametrize("question, current, baseline", [
    ("Why did orders drop between 9 and 22 November 2026 compared to the same days last year?",
     "9-22 Nov 2026", "9-22 Nov 2025"),
    ("orders 9-22 nov 2026 vs 9-22 nov 2025", "9-22 Nov 2026", "9-22 Nov 2025"),
    ("Why did sales fall on November 9 to 22, 2026?", "9-22 Nov 2026", None),
    ("what happened 14-27 july 2025", "14-27 Jul 2025", None),
])
def test_day_ranges_are_read(question, current, baseline):
    cur, base = periods.find(question, TODAY, DATA_END)
    assert cur.text() == current
    assert (base.text() if base else None) == baseline


def test_compliance_records_tell_their_stories(runner):
    def one(sql):
        return runner(sql, {}, 5)["rows"][0]

    no_consent, sent = one("SELECT SUM(CASE WHEN had_consent THEN 0 ELSE 1 END), COUNT(*) FROM "
                           "marketing_sends WHERE campaign = 'Germany win-back'")
    assert sent > 1000 and 0.4 < no_consent / sent < 0.7
    assert one("SELECT COUNT(*) FROM marketing_sends WHERE campaign <> 'Germany win-back' "
               "AND NOT had_consent")[0] == 0
    late, total = one("SELECT SUM(refunded_on IS NULL OR refunded_on > due_on), COUNT(*) FROM "
                      "refunds WHERE reason = 'failed_checkout'")
    assert total > 10 and late == total
    assert one("SELECT SUM(refunded_on > due_on) FROM refunds WHERE reason = "
               "'order_cancelled'")[0] == 0
    october = one("SELECT COUNT(*) FROM privacy_requests WHERE received_on BETWEEN "
                  "'2026-10-01' AND '2026-10-31'")[0]
    assert october > 4 * one("SELECT COUNT(*) FROM privacy_requests WHERE received_on BETWEEN "
                             "'2026-08-01' AND '2026-08-31'")[0]


def test_cash_data_tells_the_liquidity_story(runner):
    def rows(sql):
        return runner(sql, {}, 50)["rows"]

    draws = rows("SELECT day, amount FROM cash_movements WHERE category = 'credit line drawn' "
                 "ORDER BY day")
    assert draws[0][0] == "2026-10-02"                   # the day after the dividend
    assert all(day >= "2026-03-01" for day, _ in draws)  # never before the line existed
    assert rows("SELECT MIN(cash_on_hand) FROM cash_balance")[0][0] > 0
    assert rows("SELECT MAX(paypal_reserve_held) FROM cash_balance WHERE day < '2026-11-12'"
                )[0][0] == 0
    assert rows("SELECT MAX(paypal_reserve_held) FROM cash_balance")[0][0] > 10000
    terms = dict(rows("SELECT invoice_on >= '2026-10-01', AVG(terms_days) FROM "
                      "supplier_invoices WHERE supplier = 'VoltSupply' AND note = 'weekly stock' "
                      "GROUP BY 1"))
    assert terms == {0: 60, 1: 30}
    # The movements add up to the balance.
    total = rows("SELECT SUM(amount) FROM cash_movements")[0][0]
    last = rows("SELECT cash_on_hand FROM cash_balance ORDER BY day DESC LIMIT 1")[0][0]
    assert abs(140000 + total - last) < 1


def test_money_signal_facts():
    current, baseline = Period(date(2026, 9, 1), date(2026, 12, 18)), \
        Period(date(2026, 5, 1), date(2026, 8, 18))
    position = {"label": "Company cash position", "kind": "change", "format": "money",
                "min_n": 1, "min_change": 25000}
    facts = report.signal_facts(position, [{"segment": "lowest cash balance", "value": 68755.4,
                                            "n": 109}],
                                [{"segment": "lowest cash balance", "value": 341036, "n": 110}],
                                current, baseline)
    assert facts == ["Company cash position, lowest cash balance: $68,755 in 1 Sep - 18 Dec "
                     "2026 vs $341,036 in 1 May - 18 Aug 2026 (-$272,281)."]
    flows = {"label": "Company cash flows", "kind": "change", "format": "money",
             "additive": True, "min_n": 10000, "min_change": 15000, "min_rel": 0.25}
    facts = report.signal_facts(flows, [{"segment": "dividend", "value": 250000}],
                                [{"segment": "payroll", "value": 100000}], current, baseline)
    assert facts[0].endswith("dividend: $250,000 in 1 Sep - 18 Dec 2026 vs $0 in 1 May - 18 "
                             "Aug 2026 (none before).")
    assert any("payroll: $0" in f for f in facts)


def test_customer_requests_tell_what_customers_need(runner):
    def count(where):
        return runner("SELECT COUNT(*) FROM customer_requests WHERE " + where, {}, 5)["rows"][0][0]

    # Germany asks for tracking after the carrier change, next-day delivery after the competitor.
    assert count("country = 'Germany' AND request = 'delivery tracking' AND requested_on "
                 ">= '2026-09-01'") > 3 * max(1, count(
                     "country = 'Germany' AND request = 'delivery tracking' AND requested_on "
                     "BETWEEN '2026-05-01' AND '2026-08-14'"))
    assert count("request = 'free next-day delivery' AND country = 'Germany' AND "
                 "requested_on >= '2026-09-01'") > 5
    assert count("request = 'support in Arabic' AND country NOT IN ('UAE', 'Saudi Arabia', "
                 "'Morocco')") == 0
    # Home price match requests per Home order, before and after the 18% price rise.

    def per_order(start, end):
        asked = count(f"category = 'Home' AND request = 'price match' AND requested_on >= "
                      f"'{start}' AND requested_on < '{end}'")
        orders = runner("SELECT COUNT(DISTINCT o.id) FROM orders o JOIN order_items oi ON "
                        "oi.order_id = o.id JOIN products p ON p.id = oi.product_id WHERE "
                        f"p.category = 'Home' AND o.ordered_on >= '{start}' AND o.ordered_on "
                        f"< '{end}'", {}, 5)["rows"][0][0]
        return asked / orders

    assert per_order("2026-02-01", "2026-12-19") > 2 * per_order("2025-02-01", "2026-02-01")


def test_signal_rows_are_numbers_even_from_text():
    """PostgreSQL through the MCP tools gives numbers as text."""
    from decimal import Decimal

    from src.dbchat.analyst.team import _plain

    rows = _plain([{"segment": "Germany", "value": "32.8", "n": "61"},
                   {"segment": "USA", "value": Decimal("4.5"), "n": None, "day": date(2026, 9, 1)},
                   {"segment": "x", "value": "n/a"}])
    assert rows == [{"segment": "Germany", "value": 32.8, "n": 61.0},
                    {"segment": "USA", "value": 4.5, "n": None, "day": "2026-09-01"},
                    {"segment": "x", "value": None}]
