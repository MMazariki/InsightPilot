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
    a, _ = agent(reading(), [clar, json.dumps(PLAN),
                         json.dumps({"faithful": True, "reason": "ok"})])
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
                    [json.dumps(plan), json.dumps({"faithful": True, "reason": "ok"})])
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


# Corrections of readings from the user's own words (2026-11-19).

def corrected(question, **fields):
    data = {"measures": ["Net Sales"], "breakdowns": [], "filters": [],
            "years": [], "growth": None, "share": None, "holiday": None,
            "period": None, **fields}
    return und._correct(und._apply_period(
        und._holiday_from_words(data, question), TODAY), question, TODAY)


def test_compare_two_years_is_not_growth():
    data = corrected("Compare net sales in 2024 and 2025",
                     growth={"mode": "yoy", "years": [2024, 2025]})
    assert data["growth"] is None and data["years"] == [2024, 2025]
    assert "DimDate[Year]" in data["breakdowns"]


def test_trend_is_not_growth_but_growth_words_keep_it():
    assert corrected("Profit trend over time",
                     growth={"mode": "yoy"})["growth"] is None
    assert corrected("Net sales growth year over year",
                     growth={"mode": "yoy"})["growth"] == {"mode": "yoy"}


@pytest.mark.parametrize("question, value", [
    ("Gross profit at weekends in 2025", True),
    ("How many orders were placed on weekdays in 2024?", False),
])
def test_weekends_or_weekdays_alone_filter_the_weekend_flag(question, value):
    data = corrected(question, breakdowns=["DimDate[IsWeekend]"], years=[2025])
    assert data["breakdowns"] == []
    assert {"column": "DimDate[IsWeekend]", "values": [value]} in data["filters"]
    assert "DimDate[IsWeekend] is " + str(value).lower() in und.compose(data)


def test_weekend_versus_weekday_is_a_breakdown():
    data = corrected("Weekend versus weekday gross profit in 2025",
                     filters=[{"column": "DimDate[IsWeekend]", "values": [True]}])
    assert data["breakdowns"] == ["DimDate[IsWeekend]"] and data["filters"] == []


def test_by_weekdays_stays_the_day_names():
    data = corrected("Net sales by weekdays", breakdowns=["DimDate[DayName]"])
    assert data["breakdowns"] == ["DimDate[DayName]"] and data["filters"] == []


def test_one_named_year_is_not_a_breakdown_or_a_repeated_filter():
    data = corrected("How many customers bought something in 2025?",
                     breakdowns=["DimDate[Year]"], years=[2025],
                     filters=[{"column": "DimDate[Year]", "values": ["2025"]}])
    assert data["breakdowns"] == [] and data["filters"] == []
    assert corrected("Net sales by year in 2025", breakdowns=["DimDate[Year]"],
                     years=[2025])["breakdowns"] == ["DimDate[Year]"]


@pytest.mark.parametrize("question, measure", [
    ("What was the average selling price in 2024?", "Net Sales / Units Sold"),
    ("Average unit price by category", "Gross Sales / Units Sold"),
    ("Average order value by region", "Net Sales / Orders"),
    ("Units per order by channel", "Units Sold / Orders"),
])
def test_derived_measures_are_read_the_same_way_every_time(question, measure):
    assert corrected(question, measures=["Gross Sales"])["measures"] == [measure]


def test_share_value_and_measure_come_from_the_words():
    data = corrected("Delivery share of net sales by year",
                     breakdowns=["DimDate[Year]", "FactSales[Channel]"],
                     share={"value": "FactSales[Channel]"})
    assert data["share"]["value"] == "Delivery"
    data = corrected("In-Store share of orders by year",
                     measures=["Net Sales / Orders"], share={"value": None})
    assert data["measures"] == ["Orders"] and data["share"]["value"] == "In-Store"


def test_past_n_years_is_read_when_the_model_leaves_the_period_out():
    data = corrected("Gross profit in the past two years by year",
                     breakdowns=["DimDate[Year]"],
                     growth={"mode": "yoy", "years": [2025, 2026]})
    assert data["growth"] is None and data["years"] == [2025, 2026]
    assert corrected("Net sales for the last 3 full months")["date_to"] == "2026-10-31"


def test_holiday_named_in_the_words_and_its_month_breakdown_dropped():
    data = corrected("Units sold during Eid 2025",
                     breakdowns=["DimDate[YearMonth]"], years=[2025])
    assert data["holiday"] == {"name": "eid", "year": 2025}
    assert data["breakdowns"] == []


def test_missed_target_most_is_lowest_achievement():
    data = corrected("Which category missed its target the most in 2026?",
                     measures=["FactTarget[Variance]"])
    assert data["measures"] == ["Target Achievement %"]
    assert data["sort"] == {"by": "Target Achievement %", "direction": "asc"}


def test_top_n_ranks_by_a_measure_not_a_column():
    text = und.compose({"measures": ["Gross Profit"], "breakdowns": ["DimDate[DayName]"],
                        "top": 1, "sort": {"by": "DimDate[DayName]", "direction": "desc"}})
    assert text.endswith("top 1 by Gross Profit (descending)")


def test_the_checks_read_the_users_words_with_the_understanding_step():
    # A forecast read as next year's sales is declined by the verifier.
    a, seen = agent(reading(), [json.dumps(PLAN), json.dumps(
        {"faithful": False, "reason": "a forecast"})])
    a.ask("What will cost be next year?")
    assert a.last_result["kind"] == "declined" and a.powerbi.queries == []
    assert "answerability:blocked" in a.last_trace["stages"]


def test_net_profit_is_declined_with_the_understanding_step():
    a, seen = agent(reading(), [])
    a.ask("What is the net profit by year?")
    assert "measure_name:missing" in a.last_trace["stages"]
    assert seen["planned"] == [] and a.powerbi.queries == []


def test_a_share_left_out_by_the_model_is_read_from_the_words():
    data = corrected("Click & Collect share of orders by region",
                     measures=["Orders"], breakdowns=["DimStore[Region]"],
                     filters=[{"column": "FactSales[Channel]",
                               "values": ["Click & Collect"]}])
    assert data["share"]["value"] == "Click & Collect" and data["filters"] == []
    assert corrected("Net sales by channel")["share"] is None


@pytest.mark.parametrize("question", [
    "Units sold on weekdays and weekends", "Weekday versus weekend units sold"])
def test_a_ratio_the_question_does_not_ask_for_is_replaced(question):
    data = corrected(question, measures=["Units Sold / Orders"])
    assert data["measures"] == ["Units Sold"]
    assert data["breakdowns"] == ["DimDate[IsWeekend]"]


def test_a_ratio_without_a_named_measure_keeps_its_first_measure():
    assert corrected("How did we do at weekends?",
                     measures=["Net Sales / Orders"])["measures"] == ["Net Sales"]


def test_net_profit_margin_is_declined_although_the_wording_fixes_rename_it():
    a, seen = agent(reading(), [])
    a.ask("Show the net profit margin by region")
    assert "measure_name:missing" in a.last_trace["stages"]
    assert seen["planned"] == [] and a.powerbi.queries == []


def test_a_relative_period_without_relative_words_is_the_named_year():
    data = corrected("Which region had the lowest net sales in 2024?",
                     breakdowns=["DimStore[Region]"], period="this_year")
    assert data["period"] is None and data["years"] == [2024]
    assert "DimDate[Year] 2024" in und.compose(data)
    assert corrected("Net sales this year", period="this_year")["years"] == [2026]


def test_which_column_is_kept_and_growth_without_a_quantity_is_net_sales():
    data = corrected("Which brand grew the most between 2025 and 2026?",
                     measures=["Gross Margin %"],
                     growth={"mode": "range", "years": [2025, 2026]})
    assert data["breakdowns"] == ["DimProduct[Brand]"]
    assert data["measures"] == ["Net Sales"]
    assert corrected("Which store grew the most in units sold?",
                     measures=["Units Sold"], breakdowns=["DimStore[StoreName]"],
                     growth={"mode": "range"})["measures"] == ["Units Sold"]


def test_which_month_keeps_a_month_name_breakdown():
    data = corrected("Which month had the highest net sales in 2025?",
                     breakdowns=["DimDate[MonthName]"], years=[2025])
    assert data["breakdowns"] == ["DimDate[MonthName]"]


def test_most_orders_is_orders_not_a_ratio():
    data = corrected("Which day of the week has the most orders?",
                     measures=["Net Sales / Orders"], breakdowns=["DimDate[DayName]"],
                     top=1, sort={"by": "Net Sales / Orders", "direction": "desc"})
    assert data["measures"] == ["Orders"]
    assert und.compose(data).endswith("top 1 by Orders (descending)")


@pytest.mark.parametrize("question, start, end", [
    ("Units sold by store type in January 2026", "2026-01-01", "2026-01-31"),
    ("Cost by category in Q2 2025", "2025-04-01", "2025-06-30"),
    ("Net sales in the second quarter of 2024", "2024-04-01", "2024-06-30"),
    ("Net sales in Feb 2024", "2024-02-01", "2024-02-29"),
])
def test_a_named_month_or_quarter_is_its_exact_dates(question, start, end):
    data = corrected(question, period="this_month", years=[2025],
                     filters=[{"column": "DimDate[Quarter]", "values": ["Q2"]}])
    assert (data["date_from"], data["date_to"]) == (start, end)
    assert data["years"] == [] and data["filters"] == [] and data["period"] is None


def test_two_named_months_are_left_to_the_reading():
    data = corrected("Net sales in March 2025 and March 2026", years=[2025, 2026])
    assert data.get("date_from") is None and data["years"] == [2025, 2026]


def test_a_measure_named_by_its_model_name_replaces_another():
    assert corrected("Target achievement by year", measures=["FactTarget[Variance]"],
                     breakdowns=["DimDate[Year]"])["measures"] == ["Target Achievement %"]
    # Kept when the question names the reading's own measure.
    assert corrected("Sales variance by store", measures=["Sales Variance"])["measures"] == [
        "Sales Variance"]
    assert corrected("Gross margin by category",
                     measures=["Gross Margin %"])["measures"] == ["Gross Margin %"]


@pytest.mark.parametrize("question", [
    "Give me revenue against Target for the last three years by periods",
    "Net sales per period in 2025", "Gross profit period by period"])
def test_by_periods_means_by_month(question):
    data = corrected(question, breakdowns=["DimDate[Year]"])
    assert data["breakdowns"] == ["DimDate[YearMonth]"]


def test_a_named_period_is_not_a_breakdown():
    assert corrected("Net sales for the period 2024 to 2025",
                     breakdowns=[])["breakdowns"] == []


def test_variance_named_by_the_question_replaces_sales_variance():
    assert corrected("Variance by store in March 2025",
                     measures=["Sales Variance"])["measures"] == ["Variance"]
    assert corrected("Sales variance by store",
                     measures=["Sales Variance"])["measures"] == ["Sales Variance"]
    assert corrected("Profit margin by region",
                     measures=["Gross Margin %"])["measures"] == ["Gross Margin %"]


def test_plain_profit_is_gross_profit_not_a_margin():
    assert corrected("Profit trend over time", measures=["Gross Margin %"],
                     breakdowns=["DimDate[YearMonth]"])["measures"] == ["Gross Profit"]
    assert corrected("Profit margin trend", measures=["Gross Margin %"])["measures"] == [
        "Gross Margin %"]


def test_a_named_value_kept_only_as_a_breakdown_becomes_a_filter():
    data = und._correct({"measures": ["Net Sales"],
                         "breakdowns": ["DimCustomer[CustomerSegment]"],
                         "filters": []},
                        "How much Net Sales in Q1 2025 for Corporate?", TODAY)
    assert {"column": "DimCustomer[CustomerSegment]", "values": ["Corporate"]} \
        in data["filters"]
    data = und._correct({"measures": ["Net Sales"], "breakdowns": ["DimStore[City]"],
                         "filters": []},
                        "Net Sales in Riyadh and Jeddah", TODAY)
    assert data["filters"] == [{"column": "DimStore[City]",
                                "values": ["Riyadh", "Jeddah"]}]


def test_named_values_are_not_added_without_their_breakdown_or_twice():
    # No breakdown on the column: a value word may be an ordinary word.
    data = und._correct({"measures": ["Net Sales"], "breakdowns": [], "filters": []},
                        "Daily net sales for Riyadh", TODAY)
    assert data["filters"] == []
    # Already filtered (in the other table's City column).
    kept = [{"column": "DimCustomer[City]", "values": ["Riyadh"]}]
    data = und._correct({"measures": ["Net Sales"], "breakdowns": ["DimStore[City]"],
                         "filters": list(kept)}, "Net Sales in Riyadh", TODAY)
    assert data["filters"] == kept
    # "Dammam" inside a store name is not the city.
    data = und._correct({"measures": ["Orders"], "breakdowns": ["DimStore[City]"],
                         "filters": []}, "Orders at Dammam Mall 1 by city", TODAY)
    assert data["filters"] == []


def test_missed_target_drops_a_measure_comparison_filter():
    data = und._correct(
        {"measures": ["Target Achievement %"], "breakdowns": ["DimStore[StoreName]"],
         "filters": [{"column": "Sales Target", "values": ["Gross Profit"]},
                     {"column": "DimStore[Region]", "values": ["Central"]}]},
        "Which store missed its target the most in 2025?", TODAY)
    assert data["filters"] == [{"column": "DimStore[Region]", "values": ["Central"]}]
    assert data["sort"] == {"by": "Target Achievement %", "direction": "asc"}
