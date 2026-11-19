"""Step 1: the AI reads the question as plain English (src/understand.py)."""

import datetime as dt
import json

import pytest

from src import understand as und
from src.structured_agent import StructuredPlanningAgent

pytestmark = pytest.mark.understand
TODAY = dt.date(2026, 11, 19)

PLAN = {"metrics": [{"alias": "Cost", "expression": {"kind": "measure", "name": "Cost"}}],
        "group_by": [{"table": "DimDate", "column": "Year"}],
        "filters": [{"type": "column", "table": "DimDate", "column": "Year",
                     "operator": "gte", "value": 2025}],
        "order_by": [], "limit": None}


def reading(**fields):
    base = {"request": "Cost by Year, for Year 2025 and 2026",
            "assumptions": [], "chart": None, "growth": None, "share": None,
            "holiday": None, "out_of_scope": False}
    return json.dumps({**base, **fields})


class FakePowerBI:
    def __init__(self):
        self.queries = []

    def execute_dax(self, dax):
        self.queries.append(dax)
        return {"columns": ["DimDate[Year]", "[Cost]"],
                "rows": [{"DimDate[Year]": 2025, "[Cost]": 1.0},
                         {"DimDate[Year]": 2026, "[Cost]": 2.0}],
                "row_count": 2}


def agent(read_reply, plan_replies, options=None):
    seen = {"planned": [], "read": []}
    replies = list(plan_replies)

    def generate(model, question, instructions):
        seen["planned"].append(question)
        return replies.pop(0)

    def chat(model, messages):
        if "first step of a business-intelligence" in messages[0]["content"]:
            seen["read"].append(messages[-1]["content"])
            return read_reply
        return replies.pop(0)

    a = StructuredPlanningAgent(powerbi=FakePowerBI(), generate=generate,
                                chat=chat, options=options)
    return a, seen


def test_prompt_gives_today_and_the_model_names():
    text = und.instructions(TODAY)
    assert "2026-11-19" in text and "Thursday" in text
    assert "Gross Profit" in text and "ProductName" in text
    assert "Never refuse" in text


def test_the_planner_gets_the_explicit_request_not_the_raw_wording():
    a, seen = agent(reading(assumptions=["the last two years as 2025 and 2026"]),
                    [json.dumps(PLAN)])
    answer = a.ask("cost by yr for the last two years")
    assert seen["read"] == ["cost by yr for the last two years"]
    assert seen["planned"] == ["Cost by Year, for Year 2025 and 2026"]
    assert "the last two years as 2025 and 2026" in answer
    assert a.last_result["kind"] == "answer"
    assert a.last_trace["stages"][:2] == ["understood", "planner"]


def test_planner_clarification_is_retried_as_a_plan():
    clar = json.dumps({"clarification": {"reason": "ambiguous",
                                         "message": "Which measure?"}})
    a, _ = agent(reading(), [clar, json.dumps(PLAN)])
    a.ask("how are we doing lately")
    assert a.last_result["kind"] == "answer"
    assert "plan_instead_of_clarification" in a.last_trace["stages"]


def test_unrelated_message_is_the_only_decline():
    a, seen = agent(reading(request="", out_of_scope=True), [])
    answer = a.ask("what's the weather tomorrow")
    assert a.last_result == {"kind": "declined", "reason": "out_of_scope"}
    assert seen["planned"] == [] and a.powerbi.queries == []
    assert "No query was executed" in answer


def test_requests_to_change_data_are_still_refused_before_reading():
    a, seen = agent(reading(), [])
    a.ask("Delete all sales for 2024")
    assert seen["read"] == [] and a.powerbi.queries == []
    assert a.last_result["kind"] == "declined"


def test_unreadable_reading_falls_back_to_planning_the_question():
    a, seen = agent("not json at all", [json.dumps(PLAN)])
    a.ask("Cost by year")
    assert "understand_failed" in a.last_trace["stages"]
    assert a.last_result["kind"] == "answer"


def test_structured_fields_become_the_analysis_spec():
    spec, notes = und.to_spec({
        "growth": {"mode": "range", "years": ["2021", 2026], "direction": "asc"},
        "holiday": {"name": "Ramadan", "year": 2024}}, TODAY)
    assert spec["growth"] == {"mode": "range", "years": [2021, 2026],
                              "direction": "asc"}
    assert spec["period"]["start"] == "2024-03-11"
    assert any("Ramadan 2024" in n for n in notes)


def test_share_value_is_matched_to_its_column():
    spec, _ = und.to_spec({"share": {"value": "delivery"}}, TODAY)
    assert spec["share"]["column"] == "Channel"
    assert spec["share"]["value"] == "Delivery"


def test_chart_word_maps_to_a_visual_type():
    reply = und.understand("x", lambda m, msgs: reading(chart="Line"), "m", TODAY)
    assert reply["chart"] == "lineChart"


def test_compose_writes_explicit_years_dates_filters_and_top():
    text = und.compose({
        "measures": ["Cost", "Gross Profit"],
        "breakdowns": ["DimProduct[ProductName]", "DimDate[Year]"],
        "filters": [{"column": "FactSales[Channel]", "values": ["Delivery"]}],
        "years": [2026, 2025], "sort": {"by": "Cost", "direction": "desc"},
        "top": 5})
    assert text == ('Cost and Gross Profit by DimProduct[ProductName] and '
                    'DimDate[Year], where FactSales[Channel] is "Delivery" and '
                    'DimDate[Year] from 2025 to 2026, top 5 by Cost (descending)')
    assert und.readable(text).startswith("Cost and Gross Profit by product name and year")


def test_compose_leaves_ranking_of_growth_to_the_analysis():
    text = und.compose({"measures": ["Net Sales"], "breakdowns": ["DimStore[StoreName]"],
                        "sort": {"by": {"x": 1}}, "top": 3,
                        "growth": {"mode": "range", "years": [2023, 2025]}})
    assert text == "Net Sales by DimStore[StoreName]"


@pytest.mark.parametrize("period,today,expected", [
    # "last month" was read as the current month (2026-11-19).
    ("last_month", (2026, 11, 19), ("2026-10-01", "2026-10-31")),
    ("last_month", (2026, 1, 5), ("2025-12-01", "2025-12-31")),
    ("this_month", (2026, 11, 19), ("2026-11-01", "2026-11-19")),
    ("last_quarter", (2026, 11, 19), ("2026-07-01", "2026-09-30")),
    ("last_quarter", (2026, 2, 10), ("2025-10-01", "2025-12-31")),
    ("this_quarter", (2026, 11, 19), ("2026-10-01", "2026-11-19")),
    ("last_week", (2026, 11, 19), ("2026-11-09", "2026-11-15")),
    ("year_to_date", (2026, 11, 19), ("2026-01-01", "2026-11-19")),
    ({"last": 30, "unit": "days"}, (2026, 11, 19), ("2026-10-21", "2026-11-19")),
    ({"last": 3, "unit": "months"}, (2026, 1, 5), ("2025-11-01", "2026-01-05")),
    ({"last": 2, "unit": "week"}, (2026, 11, 19), ("2026-11-09", "2026-11-19")),
])
def test_relative_periods_are_computed_not_guessed(period, today, expected):
    resolved = und.resolve_period(period, dt.date(*today))
    assert (resolved["date_from"], resolved["date_to"]) == expected


def test_relative_years_and_unknown_periods():
    today = dt.date(2026, 11, 19)
    assert und.resolve_period("last_year", today) == {"years": [2025]}
    assert und.resolve_period({"last": 2, "unit": "years"}, today) == {"years": [2025, 2026]}
    assert und.resolve_period("someday", today) is None
    assert und.resolve_period({"last": 0, "unit": "days"}, today) is None


def test_the_period_replaces_dates_the_model_wrote():
    data = {"measures": ["Net Sales"], "period": "last_month",
            "date_from": "2026-11-01", "date_to": "2026-11-30",
            "filters": [{"column": "DimDate[MonthName]", "values": ["October"]},
                        {"column": "DimStore[Region]", "values": ["Central"]}]}
    data = und._apply_period(data, dt.date(2026, 11, 19))
    assert und.compose(data) == ('Net Sales, where DimStore[Region] is "Central" and '
                                 'DimDate[Date] from 2026-10-01 to 2026-10-31')


def test_dates_written_as_filters_are_moved():
    data = und._move_date_filters({"filters": [
        {"date": "date_from", "value": "2026-10-01"},
        {"date": "date_to", "value": "2026-10-31"}]})
    assert data == {"filters": [], "date_from": "2026-10-01", "date_to": "2026-10-31"}


@pytest.mark.parametrize("period,expected", [
    ({"last": 2, "unit": "years", "complete": True}, {"years": [2024, 2025]}),
    ({"last": 3, "unit": "months", "complete": True},
     {"date_from": "2026-08-01", "date_to": "2026-10-31"}),
    ({"last": 2, "unit": "weeks", "complete": True},
     {"date_from": "2026-11-02", "date_to": "2026-11-15"}),
    # Days have no partial "current" day to leave out.
    ({"last": 7, "unit": "days", "complete": True},
     {"date_from": "2026-11-13", "date_to": "2026-11-19"}),
])
def test_complete_periods_leave_out_the_current_one(period, expected):
    assert und.resolve_period(period, dt.date(2026, 11, 19)) == expected


def test_prompt_keeps_the_period_beside_a_time_breakdown():
    # "Gross profit in the past two years by year" lost its years.
    text = und.instructions(TODAY)
    assert "the breakdown alone is not a period" in text
    assert "same as the digit" in text


def test_a_date_filter_repeating_the_range_end_is_dropped():
    data = und._move_date_filters({
        "date_from": "2025-03-01",
        "filters": [{"column": "DimDate[Date]", "values": ["2025-03-01"]},
                    {"column": "DimDate[Date]", "values": ["2025-12-25"]}]})
    assert data["filters"] == [{"column": "DimDate[Date]", "values": ["2025-12-25"]}]


def test_a_month_breakdown_read_by_the_understanding_step_is_kept():
    # "Net sales by month" was answered as one total: the composed request
    # names DimDate[MonthName], which the unasked-time check did not see.
    plan = {"metrics": [{"alias": "Net Sales",
                         "expression": {"kind": "measure", "name": "Net Sales"}}],
            "group_by": [{"table": "DimDate", "column": "MonthName"}],
            "filters": [{"type": "column", "table": "DimDate", "column": "Year",
                         "operator": "eq", "value": 2026}],
            "order_by": [], "limit": None}
    a, seen = agent(reading(request=None, measures=["Net Sales"],
                            breakdowns=["DimDate[MonthName]"], years=[2026]),
                    [json.dumps(plan)])
    a.ask("Revenue per mnth this yr")
    assert a.last_result["kind"] == "answer"
    assert "'DimDate'[MonthName]" in a.powerbi.queries[-1]


def test_a_holiday_drops_the_month_the_model_wrote_for_it():
    data = und._apply_period({
        "holiday": {"name": "ramadan", "year": 2024}, "period": "this_month",
        "filters": [{"column": "DimDate[YearMonth]", "values": ["2024-04-01"]},
                    {"column": "DimDate[Year]", "values": ["2024"]},
                    {"column": "DimStore[Region]", "values": ["Central"]}]},
        dt.date(2026, 11, 19))
    assert data["period"] is None
    assert [f["column"] for f in data["filters"]] == ["DimDate[Year]", "DimStore[Region]"]
