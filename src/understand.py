"""Step 1 of answering a data question: understand it.

The language model reads the user's message as plain English, with as much
flexibility as it can: typos, synonyms, slang, abbreviations, other
languages, relative dates ("the last two years", "since the spring"),
vague or incomplete wording. It does not refuse and does not ask the user
to rephrase; where the meaning is unclear it takes the most likely reading
and says what it assumed.

What it writes back is a *business request*: one explicit sentence that
names the model's measures, breakdowns, exact filter values and explicit
dates, plus any growth / share / holiday-period calculation as structured
fields. Step 2 (the planner) turns that request into the strict query plan,
and step 3 (validation, semantic checks, read-only DAX) applies the model's
rules. No fixed wording rules are applied to the user's text here.
"""

import calendar
import datetime as dt
import json
import re

from evaluation.query_plan_validator import load_model

CHARTS = {"column": "clusteredColumnChart", "bar": "clusteredBarChart",
          "line": "lineChart", "pie": "pieChart", "donut": "donutChart"}
HOLIDAYS = ("ramadan", "eid", "national day", "white friday")


def _vocabulary():
    from evaluation.semantic_checks import describe_catalog

    lines = []
    for table in load_model()["Tables"]:
        measures = [m["Name"] for m in table.get("Measures", [])]
        columns = [c["Name"] for c in table.get("Columns", [])]
        if measures:
            lines.append(f"Measures in {table['Name']}: {', '.join(measures)}")
        lines.append(f"Columns of {table['Name']}: {', '.join(columns)}")
    return "\n".join(lines) + "\n\nVALUES OF TEXT COLUMNS:\n" + describe_catalog()


NAMED_PERIODS = ("this_week", "last_week", "this_month", "last_month",
                 "this_quarter", "last_quarter", "this_year", "last_year",
                 "year_to_date")
PERIOD_UNITS = ("days", "weeks", "months", "years")


def _months_back(day, n):
    """The first day of the month ``n`` months before ``day``'s month."""

    index = day.year * 12 + day.month - 1 - n
    return dt.date(index // 12, index % 12 + 1, 1)


def resolve_period(period, today):
    """Dates for a period relative to today, worked out here rather than by
    the language model (it read "last month" as the current month).

    ``period`` is a name from ``NAMED_PERIODS`` or ``{"last": N, "unit":
    one of PERIOD_UNITS}`` (the last N units, the current one included;
    with ``"complete": true`` the N whole units before the current one).
    Returns ``{"date_from", "date_to"}`` or ``{"years"}``, or ``None``."""

    week = today - dt.timedelta(days=today.weekday())
    month = today.replace(day=1)
    quarter = _months_back(month, (today.month - 1) % 3)
    if isinstance(period, str):
        name = period.strip().lower().replace(" ", "_").replace("-", "_")
        if name == "this_year":
            return {"years": [today.year]}
        if name == "last_year":
            return {"years": [today.year - 1]}
        spans = {
            "this_week": (week, today),
            "last_week": (week - dt.timedelta(days=7), week - dt.timedelta(days=1)),
            "this_month": (month, today),
            "last_month": (_months_back(month, 1), month - dt.timedelta(days=1)),
            "this_quarter": (quarter, today),
            "last_quarter": (_months_back(quarter, 3), quarter - dt.timedelta(days=1)),
            "year_to_date": (dt.date(today.year, 1, 1), today),
        }
        if name not in spans:
            return None
        start, end = spans[name]
        return {"date_from": start.isoformat(), "date_to": end.isoformat()}
    if not isinstance(period, dict):
        return None
    try:
        count = int(period.get("last"))
    except (TypeError, ValueError):
        return None
    unit = str(period.get("unit") or "").strip().lower()
    unit = unit if unit.endswith("s") else unit + "s"
    if count < 1 or unit not in PERIOD_UNITS:
        return None
    # "complete": the N whole units before the current one.
    complete = period.get("complete") is True and unit != "days"
    if unit == "years":
        last = today.year - 1 if complete else today.year
        return {"years": list(range(last - count + 1, last + 1))}
    if complete:
        end = {"weeks": week, "months": month}[unit] - dt.timedelta(days=1)
        start = {"weeks": week - dt.timedelta(days=7 * count),
                 "months": _months_back(month, count)}[unit]
        return {"date_from": start.isoformat(), "date_to": end.isoformat()}
    start = {"days": today - dt.timedelta(days=count - 1),
             "weeks": week - dt.timedelta(days=7 * (count - 1)),
             "months": _months_back(month, count - 1)}[unit]
    return {"date_from": start.isoformat(), "date_to": today.isoformat()}


def instructions(today=None):
    today = today or dt.date.today()
    return f"""You are the first step of a business-intelligence assistant for a retail \
sales Power BI model. Read the user's message as plain English and work out \
what they want to know, as generously and flexibly as a smart analyst would.

- Understand typos, synonyms, slang, abbreviations, other languages, relative \
dates and vague or incomplete wording.
- Never refuse and never ask the user to rephrase. When something is unclear, \
choose the most likely meaning and record it in "assumptions".
- A word that is not in the model means the closest measure, column or value \
(for example revenue or sales means Net Sales, branch means store). Record the \
mapping in "assumptions".
- When no measure is implied at all, use Net Sales and say so.

DEFINITIONS (use them as written):
  average order value, AOV, basket value, sales per order -> "measures": \
["Net Sales / Orders"]
  basket size, units per order, items per order -> "measures": ["Units Sold / Orders"]
  average selling price, ASP -> "measures": ["Net Sales / Units Sold"]
  average unit price, unit price, average price -> "measures": ["Gross Sales / Units Sold"]
  profit (without net or gross) -> Gross Profit; profit margin, profitability -> \
Gross Margin %
  how many customers, number of customers -> "measures": ["distinct customers"]
  trend, over time -> "breakdowns": ["DimDate[YearMonth]"], "growth": null
  by period, per period, by periods (a period is a month) -> "breakdowns": \
["DimDate[YearMonth]"]
  revenue against target, sales vs target -> "measures": ["Net Sales", "Sales Target"]
  day of the week, weekday (which weekday, by weekday) -> "breakdowns": \
["DimDate[DayName]"]
  weekends vs weekdays, weekday and weekend -> "breakdowns": ["DimDate[IsWeekend]"]
  on weekends, at weekends -> "filters": [{{"column": "DimDate[IsWeekend]", \
"values": [true]}}]
  on weekdays (against weekends) -> "filters": [{{"column": "DimDate[IsWeekend]", \
"values": [false]}}]
  compare net sales in 2024 and 2025, orders in 2021 versus 2023 -> \
"breakdowns": ["DimDate[Year]"], "years": [2024, 2025], "growth": null \
(the values side by side; growth only when they ask how much it grew or changed)

TODAY: {today.isoformat()} ({calendar.day_name[today.weekday()]}). Never \
work out dates for a period relative to today: put it in "period" and leave \
"years", "date_from" and "date_to" empty; the dates are computed from it. \
Examples:
  last month, the previous month, prev month -> "period": "last_month"
  this month, month to date -> "period": "this_month"
  last quarter -> "last_quarter"; this year -> "this_year"; last year -> "last_year"
  year to date, YTD -> "period": "year_to_date"
  last week -> "last_week"; this week -> "this_week"
  the last 30 days, past 30 days -> "period": {{"last": 30, "unit": "days"}}
  the last 3 months -> "period": {{"last": 3, "unit": "months"}}
  the past two years -> "period": {{"last": 2, "unit": "years"}}
A period with a named month, date or year is not relative: leave "period" null:
  in June 2026 -> "date_from": "2026-06-01", "date_to": "2026-06-30"
  since 1 March 2025 -> "date_from": "2025-03-01" (no filter, no years)
  in 2024 -> "years": [2024]
A time breakdown (by month, monthly, by year, per week, each quarter) and a \
period are separate: the breakdown alone is not a period; with a period word \
(this, last, past, previous, ago, to date) set both. A number written as a \
word (two, three, twelve) is the same as the digit:
  net sales by month -> "breakdowns": ["DimDate[YearMonth]"], "period": null
  monthly units sold in 2025 -> "breakdowns": ["DimDate[YearMonth]"], "years": [2025]
  gross profit by year for the last two years -> "breakdowns": ["DimDate[Year]"], \
"period": {{"last": 2, "unit": "years"}}
  cost by year for the past three years -> "breakdowns": ["DimDate[Year]"], \
"period": {{"last": 3, "unit": "years"}}
  net sales by month this year -> "breakdowns": ["DimDate[YearMonth]"], \
"period": "this_year"
Never write such a period as a filter (a MonthName, WeekNumber, Quarter or \
Date filter would match that month or week in every year).

THE MODEL:
{_vocabulary()}

Reply with JSON only, every field present:
{{"period": null, "measures": [], "breakdowns": [], "filters": [],
  "years": [], "date_from": null, "date_to": null, "sort": null, "top": null,
  "growth": null, "share": null, "holiday": null, "chart": null,
  "assumptions": [], "out_of_scope": false}}

"measures": what to calculate, using measure names from the model (or a short \
description such as "Net Sales per distinct customer" when no single measure \
fits).
"breakdowns": every column the user wants the result broken down by (by, per, \
each, for every, which ..., including time such as Year or YearMonth), as \
Table[Column]. Keep a breakdown even when the same column is also limited to \
some years or values.
"filters": every non-date condition, as {{"column": "Table[Column]", "values": \
[exact values from VALUES OF TEXT COLUMNS]}}; a measure threshold as \
{{"measure": name, "operator": "gt|gte|lt|lte", "value": number}}.
"period": a period relative to today: one of {list(NAMED_PERIODS)} \
("last" or "previous" with one period is the complete period before the \
current one: last month, previous quarter), or {{"last": N, "unit": \
"days|weeks|months|years"}} for the last N units including the current one \
(the past 30 days, the last two years); add "complete": true only when they \
ask for complete or full periods (the last two complete years, the last 3 \
full months); else null.
"years": named calendar years to include, as numbers (2024, from 2022 to \
2025); "date_from" / "date_to": "YYYY-MM-DD" for named dates or months (since \
1 March 2025, in June 2026). Leave them empty when no period is asked or when \
"period" is set.
"sort": {{"by": measure or Table[Column], "direction": "asc|desc"}} or null; \
"top": N for a top/bottom N, else null.
"growth": only when they explicitly ask how something grew, changed, increased \
or declined: {{"mode": "range" (between two years) or "yoy" (each year against \
the year before), "years": [first, last] or null, "direction": "desc" when the \
highest growth comes first (most, fastest, best), "asc" when the lowest or \
biggest decline comes first}}; otherwise null. Do not repeat these years in \
"years".
"share": only when they ask for a share, percentage, mix or contribution of a \
total: {{"value": the exact value whose share is wanted (what % of sales came \
from X -> X), or null for the share of each group}}; that value's column goes \
in "breakdowns", not "filters". Otherwise null.
"holiday": only for Ramadan, Eid al-Fitr, Saudi National Day or White Friday: \
{{"name": one of {list(HOLIDAYS)}, "year": the year or null}}; otherwise null.
"chart": the chart type the user asked for (column, bar, line, pie or donut), \
else null.
"assumptions": short notes on every reading the user might not expect \
(mapped words, resolved dates, defaults).
"out_of_scope": true only when the message has nothing to do with this \
business data at all (for example the weather or a joke); false otherwise."""


def _parse(raw):
    text = str(raw or "").strip()
    match = re.search(r"\{.*\}", text, re.S)
    data = json.loads(match.group(0) if match else text)
    if not isinstance(data, dict):
        raise ValueError("not an object")
    return data


_OPERATORS = {"gt": "above", "gte": "at least", "lt": "below", "lte": "at most"}
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _names(items):
    """Plain names; an item written as {"column": ...} or {"name": ...} too."""

    names = []
    for item in items or []:
        if isinstance(item, dict):
            item = item.get("column") or item.get("measure") or item.get("name") or ""
        if str(item).strip():
            names.append(str(item).strip())
    return names


def _join(words):
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]


def _move_date_filters(data):
    """Put a period the model wrote into "filters" as
    ``{"date": "date_from", "value": "YYYY-MM-DD"}`` where it belongs (it
    was dropped, so "... for last month" lost its dates)."""

    kept = []
    for item in data.get("filters") or []:
        key = item.get("date") if isinstance(item, dict) else None
        value = str(item.get("value") or "").strip() if key else ""
        if key in ("date_from", "date_to") and _DAY.match(value):
            if not str(data.get(key) or "").strip():
                data[key] = value
            continue
        kept.append(item)
    # A Date filter on the range's own ends repeats the range as single days
    # ("since 1 March 2025" also came with Date = 2025-03-01).
    ends = {str(data.get(k) or "").strip() for k in ("date_from", "date_to")} - {""}
    kept = [item for item in kept
            if not (ends and isinstance(item, dict)
                    and item.get("column") == "DimDate[Date]"
                    and set(_names(item.get("values"))) <= ends)]
    if isinstance(data.get("filters"), list):
        data["filters"] = kept
    return data


def _apply_period(data, today):
    """Replace the period's years or dates with the computed ones."""

    holiday = data.get("holiday")
    if isinstance(holiday, dict) and holiday.get("name"):
        # The holiday's own dates are applied later (src/analysis.py); a
        # month the model also wrote for it would cut it ("Orders in Ramadan
        # 2024" came with YearMonth = 2024-04, losing Ramadan's March days).
        data["period"] = None
        data["filters"] = [
            item for item in data.get("filters") or []
            if not (isinstance(item, dict)
                    and str(item.get("column") or "").startswith("DimDate[")
                    and item.get("column") != "DimDate[Year]")]
        return data
    resolved = resolve_period(data.get("period"), today)
    if resolved is None:
        return data
    data["years"] = resolved.get("years", [])
    data["date_from"] = resolved.get("date_from")
    data["date_to"] = resolved.get("date_to")
    # A date filter the model also wrote for the period would contradict it.
    data["filters"] = [
        item for item in data.get("filters") or []
        if not (isinstance(item, dict)
                and str(item.get("column") or "").startswith("DimDate["))]
    return data


_GROWTH_WORDS = re.compile(
    r"\b(?:grow|grows|grew|grown|growth|growing|chang(?:e|es|ed|ing)|"
    r"increas(?:e|es|ed|ing)|decreas(?:e|es|ed|ing)|declin(?:e|es|ed|ing)|"
    r"rose|risen|rise|rises|fell|fall|falls|drop(?:s|ped)?|yoy|"
    r"year[- ](?:over|on)[- ]year|improv(?:e|ed|ement))\b", re.I)
_YEAR = re.compile(r"\b(?:19|20)\d\d\b")
_NUMBER_WORDS = {w: i for i, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve".split())}
_LAST_N = re.compile(
    r"\b(?:last|past|previous|prior)\s+(\d{1,3}|" + "|".join(_NUMBER_WORDS)
    + r")\s+((?:complete|full|whole)\s+)?(days?|weeks?|months?|years?)\b", re.I)
_PROFIT_MARGIN = re.compile(r"\bprofit margins?\b|\bprofitability\b", re.I)
_PLAIN_PROFIT = re.compile(r"(?<!net )(?<!gross )\bprofits?\b", re.I)
_BY_PERIOD = re.compile(
    r"\b(?:by|per|each|every|for each|across|over the)\s+(?:the\s+)?(?:accounting\s+)?"
    r"periods?\b|\bperiod by period\b|\bperiod[- ]wise\b|\bperiodic(?:ally)?\b",
    re.I)
_RELATIVE_WORDS = re.compile(
    r"\b(?:this|last|past|previous|prev|prior|current|ago|to date|ytd|mtd|qtd|"
    r"recent|recently|lately|so far|yesterday|today|latest)\b", re.I)
# "Which brand ...": the column the question asks about (APP3-018 came back
# with no breakdown). Longer names first.
_WHICH_COLUMNS = [
    (r"store types?", "DimStore[StoreType]"), (r"stores?|branch(?:es)?|shops?",
                                               "DimStore[StoreName]"),
    (r"regions?", "DimStore[Region]"), (r"cit(?:y|ies)", "DimStore[City]"),
    (r"sub-?categor(?:y|ies)", "DimProduct[Subcategory]"),
    (r"categor(?:y|ies)", "DimProduct[Category]"), (r"brands?", "DimProduct[Brand]"),
    (r"products?|items?|skus?", "DimProduct[ProductName]"),
    (r"(?:sales )?channels?", "FactSales[Channel]"),
    (r"payment methods?", "FactSales[PaymentMethod]"),
    (r"customer segments?|segments?", "DimCustomer[CustomerSegment]"),
    (r"genders?", "DimCustomer[Gender]"), (r"age bands?|age groups?", "DimCustomer[AgeBand]"),
    (r"day of (?:the )?week|weekday|day", "DimDate[DayName]"),
    (r"months?", "DimDate[YearMonth]"), (r"quarters?", "DimDate[Quarter]"),
    (r"years?", "DimDate[Year]"),
]
_WHICH = re.compile(
    r"\b(?:which|what)\s+(?:(?:one|ones)\s+of\s+(?:the|our)\s+)?("
    + "|".join(p for p, _ in _WHICH_COLUMNS) + r")\b", re.I)
_WEEKEND = re.compile(r"\bweek[- ]?ends?\b", re.I)
# Plural "weekdays" (not "by weekdays", the day names) or "on a weekday".
_WEEKDAYS = re.compile(r"(?<!by )(?<!per )(?<!each )\bweek[- ]?days\b|"
                       r"\b(?:on|at|during) (?:a )?weekday\b", re.I)
_BY_YEAR = re.compile(r"\b(?:by|per|each|every|which) years?\b|\byearly\b|"
                      r"\bannual(?:ly)?\b|\byear by year\b", re.I)
# Derived measures the model has no measure for, read the same way every
# time (the understanding model wrote Gross Sales / Units Sold for "average
# selling price", and Net Sales for "average order value").
DERIVED = [
    (re.compile(r"\b(?:average|avg\.?) selling prices?\b|\basp\b|"
                r"\bnet (?:unit )?prices? per unit\b", re.I), "Net Sales / Units Sold"),
    (re.compile(r"\b(?:average |avg\.? )?unit prices?\b|\baverage (?:item )?prices?\b|"
                r"\bprices? per (?:unit|item|piece)\b", re.I), "Gross Sales / Units Sold"),
    (re.compile(r"\b(?:average|avg\.?) order values?\b|\baov\b|\bbasket value\b|"
                r"\b(?:net sales|sales|revenue) per order\b|\baverage ticket\b", re.I),
     "Net Sales / Orders"),
    (re.compile(r"\bbasket size\b|\b(?:units|items) per order\b", re.I),
     "Units Sold / Orders"),
]


_TARGET_RANK = re.compile(
    r"\b(?:(missed|fell short of|was furthest below|under-?performed)|"
    r"(?:beat|exceeded|was furthest above|outperformed))"
    r" (?:its |their |the )?targets?", re.I)
_HOLIDAY_WORDS = [
    (re.compile(r"\bramadh?an\b", re.I), "ramadan"),
    (re.compile(r"\beid\b", re.I), "eid"),
    (re.compile(r"\b(?:saudi )?national day\b", re.I), "national day"),
    (re.compile(r"\bwhite friday\b", re.I), "white friday"),
]


def _holiday_from_words(data, question):
    """The holiday named in the question when the model left it out
    ("Units sold during Eid 2025" came back as all of 2025 by month)."""

    holiday = data.get("holiday")
    if isinstance(holiday, dict) and holiday.get("name"):
        return data
    text = str(question or "")
    for pattern, name in _HOLIDAY_WORDS:
        if pattern.search(text):
            years = _YEAR.findall(text)
            data["holiday"] = {"name": name, "year": int(years[0]) if years else None}
            break
    return data


_SHARE_OF = re.compile(
    r"\b(?:share|percentage|percent|proportion|portion|contribution|mix) of "
    r"(?:the )?(?:total )?([a-z% ]+?)(?=\s+(?:by|in|for|per|across|from|during)\b|"
    r"[?.!]|$)", re.I)


def _measure_named(words):
    """The model measure written as ``words`` ("orders" -> "Orders")."""

    wanted = re.sub(r"\s+", " ", str(words or "")).strip().lower()
    for table in load_model()["Tables"]:
        for measure in table.get("Measures", []):
            if measure["Name"].lower() in (wanted, wanted.rstrip("s")):
                return measure["Name"]
    return None


_MONTHS = {name.lower(): i for i, name in enumerate(calendar.month_name) if name}
_MONTHS.update({name.lower(): i for i, name in enumerate(calendar.month_abbr) if name})
_MONTHS["sept"] = 9
_MONTH_YEAR = re.compile(
    r"\b(" + "|".join(sorted(_MONTHS, key=len, reverse=True))
    + r")\.?,?\s+((?:19|20)\d\d)\b", re.I)
_QUARTER_YEAR = re.compile(
    r"\bq([1-4])\s*,?\s*((?:19|20)\d\d)\b|\b((?:19|20)\d\d)\s*q([1-4])\b|"
    r"\b(first|second|third|fourth)\s+quarter\s+(?:of\s+)?((?:19|20)\d\d)\b", re.I)
_ORDINALS = {"first": 1, "second": 2, "third": 3, "fourth": 4}


def _named_spans(text):
    """``(start, end)`` dates of every "<month> <year>" and "Q<n> <year>" in
    ``text``."""

    spans = []
    for match in _MONTH_YEAR.finditer(text):
        month, year = _MONTHS[match.group(1).lower()], int(match.group(2))
        spans.append((dt.date(year, month, 1),
                      dt.date(year, month, calendar.monthrange(year, month)[1])))
    for match in _QUARTER_YEAR.finditer(text):
        if match.group(1):
            quarter, year = int(match.group(1)), int(match.group(2))
        elif match.group(3):
            quarter, year = int(match.group(4)), int(match.group(3))
        else:
            quarter, year = _ORDINALS[match.group(5).lower()], int(match.group(6))
        last = quarter * 3
        spans.append((dt.date(year, last - 2, 1),
                      dt.date(year, last, calendar.monthrange(year, last)[1])))
    return spans


def _measures_in_text(text):
    """Model measures named in ``text``, longest names first, in the order
    they appear ("units sold" -> ["Units Sold"])."""

    names = sorted((m["Name"] for t in load_model()["Tables"]
                    for m in t.get("Measures", [])), key=len, reverse=True)
    found, rest = [], str(text or "")
    for name in names:
        # "target achievement" names "Target Achievement %".
        words = re.escape(name[:-2] if name.endswith(" %") else name)
        match = re.search(r"(?<!\w)" + words + r"s?(?:\s*%)?(?![\w%])", rest, re.I)
        if match:
            found.append((match.start(), name))
            rest = rest[:match.start()] + " " * len(match.group(0)) + rest[match.end():]
    return [name for _, name in sorted(found)]


def _is_column(name, column):
    return str(name).replace("'", "").replace(" ", "").lower() == column.lower()


def _name(item):
    """The column of a breakdown or filter item ("" for a measure filter)."""

    if isinstance(item, dict):
        return str(item.get("column") or "")
    return str(item or "")


def _named_value_filters(text, breakdowns, filters, share):
    """Add a filter for catalog values the question names but the reading
    dropped while keeping their column as a breakdown ("Net Sales in Q1
    2025 for Corporate" came back by CustomerSegment with no filter, so all
    four segments; "Net Sales in Riyadh during Ramadan" by City, all ten).

    Only for a column already in the breakdowns: a value word on its own
    ("Daily", "Online", "Regular") can be an ordinary word. Values inside
    a longer named value ("Dammam" in "Dammam Mall 1") are not counted.
    """

    from src.analysis import SHARE_COLUMNS
    from evaluation.semantic_checks import load_catalog

    columns = [f"{t}[{c}]" for t, c in SHARE_COLUMNS] + ["DimStore[StoreName]"]
    wanted = [c for c in columns if any(_is_column(_name(b), c) for b in breakdowns)]
    if not wanted:
        return filters
    catalog = load_catalog()
    skip = str((share or {}).get("value") or "").lower() if isinstance(share, dict) else ""
    found = []                  # (start, end, column, value)
    for column in columns:
        for value in catalog.get(column, []):
            for match in re.finditer(
                    rf"(?<![\w&]){re.escape(str(value))}(?![\w&])", text, re.I):
                found.append((match.start(), match.end(), column, str(value)))
    found = [f for f in found if not any(
        o[0] <= f[0] and f[1] <= o[1] and (o[1] - o[0]) > (f[1] - f[0])
        for o in found)]
    added = {}
    for _, _, column, value in sorted(found):     # in the question's order
        if column not in wanted or value.lower() == skip:
            continue
        # The same column name in another table ("City" of stores and of
        # customers) counts as already filtered.
        short = column.split("[")[1].rstrip("]").lower()
        if any(_name(f).split("[")[-1].rstrip("]").replace(" ", "").lower() == short
               for f in filters):
            continue
        added.setdefault(column, [])
        if value not in added[column]:
            added[column].append(value)
    return filters + [{"column": c, "values": v} for c, v in added.items()]


def _correct(data, question, today=None):
    """Fix readings the language model gets wrong from time to time, from
    the user's own words (live checks 2026-11-19)."""

    text = str(question or "")
    breakdowns = data.get("breakdowns") if isinstance(data.get("breakdowns"), list) else []
    filters = data.get("filters") if isinstance(data.get("filters"), list) else []

    # "Compare net sales in 2024 and 2025" and "Profit trend over time" were
    # read as growth: without a growth word, the values are shown as asked.
    growth = data.get("growth")
    if isinstance(growth, dict) and not _GROWTH_WORDS.search(text):
        data["growth"] = None
        named = sorted({int(y) for y in _YEAR.findall(text)})
        if len(named) >= 2:
            data["years"] = named
            if not any(_is_column(b, "DimDate[Year]") for b in _names(breakdowns)):
                breakdowns = breakdowns + ["DimDate[Year]"]

    # A relative period with no relative word in the question ("Which
    # region had the lowest net sales in 2024?" came back as this_year, so
    # 2026): the years named in the question instead.
    if data.get("period") and not _RELATIVE_WORDS.search(text):
        data["period"] = None
        data["years"] = sorted({int(y) for y in _YEAR.findall(text)})
        data["date_from"] = data["date_to"] = None

    # A named month or quarter of a year ("Units sold by store type in
    # January 2026" came back as this month; "Cost by category in Q2 2025"
    # lost the quarter): its exact dates.
    spans = _named_spans(text)
    if len(spans) == 1 and not _RELATIVE_WORDS.search(text):
        start, end = spans[0]
        data["period"] = None
        data["years"] = []
        data["date_from"], data["date_to"] = start.isoformat(), end.isoformat()
        filters = [f for f in filters if not _name(f).startswith("DimDate[")
                   or _is_column(_name(f), "DimDate[IsWeekend]")]

    # "Gross profit in the past two years by year" came back with no period
    # (its years were written as growth): "the last/past N units" is read
    # from the words when the model left the period out.
    relative = _LAST_N.search(text)
    if relative and today is not None and not data.get("period") \
            and not isinstance(data.get("growth"), dict):
        count = relative.group(1).lower()
        count = int(count) if count.isdigit() else _NUMBER_WORDS[count]
        period = {"last": count, "unit": relative.group(3).lower(),
                  "complete": bool(relative.group(2))}
        resolved = resolve_period(period, today)
        if resolved:
            data["period"] = period
            data["years"] = resolved.get("years", [])
            data["date_from"] = resolved.get("date_from")
            data["date_to"] = resolved.get("date_to")
            filters = [f for f in filters if not _name(f).startswith("DimDate[")]

    # "at weekends" / "on weekdays" alone is a filter on the weekend flag;
    # weekends against weekdays is a breakdown by it.
    def drop(items, *columns):
        return [item for item in items
                if not any(_is_column(_name(item), c) for c in columns)]

    weekend = bool(_WEEKEND.search(text))
    if weekend and re.search(r"\bweek[- ]?days?\b", text, re.I):
        filters = drop(filters, "DimDate[IsWeekend]", "DimDate[DayName]")
        breakdowns = drop(breakdowns, "DimDate[IsWeekend]", "DimDate[DayName]")
        breakdowns.append("DimDate[IsWeekend]")
    elif weekend or _WEEKDAYS.search(text):
        breakdowns = drop(breakdowns, "DimDate[IsWeekend]",
                          *([] if weekend else ["DimDate[DayName]"]))
        filters = drop(filters, "DimDate[IsWeekend]", "DimDate[DayName]")
        filters.append({"column": "DimDate[IsWeekend]", "values": [weekend]})

    # One named year is a filter, not a breakdown ("... in 2025" came back
    # broken down by Year as well), and a Year filter repeating "years".
    years = {y for y in (_year(v) for v in data.get("years") or []) if y}
    if len(years) == 1 and not _BY_YEAR.search(text):
        breakdowns = drop(breakdowns, "DimDate[Year]")
    filters = [f for f in filters
               if not (years and _is_column(_name(f), "DimDate[Year]")
                       and {_year(v) for v in f.get("values") or []} <= years)]

    # "Delivery share of net sales by year": the named value (left out, so
    # every channel's share was shown) and the measure named after "share of"
    # ("In-Store share of orders" came back as Net Sales / Orders).
    share = data.get("share")
    if not isinstance(share, dict) and not isinstance(data.get("growth"), dict) \
            and _SHARE_OF.search(text):
        # "Click & Collect share of orders by region" came back without the
        # share, as the order counts only.
        share = data["share"] = {"value": None}
    if isinstance(share, dict):
        from src.analysis import SHARE_COLUMNS, _named_value
        from evaluation.semantic_checks import load_catalog

        catalog = load_catalog()
        known = {v.lower() for t, c in SHARE_COLUMNS
                 for v in catalog.get(f"{t}[{c}]", [])}
        # The model also wrote a column ("FactSales[Channel]") or an
        # expression ("DimProduct[Category] = 'Snacks'") as the value.
        if str(share.get("value") or "").strip().lower() not in known:
            named = _named_value(text)
            share["value"] = named[2] if named else None
            if named:
                filters = drop(filters, f"{named[0]}[{named[1]}]")
        after = _SHARE_OF.search(text)
        measure = _measure_named(after.group(1)) if after else None
        if measure:
            data["measures"] = [measure]

    filters = _named_value_filters(text, breakdowns, filters, data.get("share"))

    derived = [measure for pattern, measure in DERIVED if pattern.search(text)]
    if len(derived) == 1 and len(_names(data.get("measures"))) <= 1:
        data["measures"] = derived
    elif not derived:
        # A ratio from DEFINITIONS the question does not ask for ("Units sold
        # on weekdays and weekends" came back as Units Sold / Orders): the
        # measures the question names, else the ratio's first measure.
        ratios = {measure for _, measure in DERIVED}
        if any(m in ratios for m in _names(data.get("measures"))):
            named = _measures_in_text(text)
            data["measures"] = named or list(dict.fromkeys(
                m.split(" / ")[0] if m in ratios else m
                for m in _names(data.get("measures"))))
            sort = data.get("sort")
            if isinstance(sort, dict) and sort.get("by") in ratios:
                # "the most orders" was still ranked by Net Sales / Orders.
                data["sort"] = {**sort, "by": data["measures"][0]}
        else:
            # A measure the question names by its model name, replaced by
            # another ("Target achievement by year" came back as Variance,
            # APP1-024; "Variance by store" as Sales Variance, APP1-027).
            # Kept when the question names the reading's own measure, and
            # for "profit margin" (Gross Margin % by the definitions).
            named = _measures_in_text(text)
            if named and not isinstance(data.get("share"), dict) \
                    and not any(m in named for m in _names(data.get("measures"))) \
                    and not _PROFIT_MARGIN.search(text):
                data["measures"] = named
    # "Profit trend over time" came back as Gross Margin %: plain "profit"
    # is Gross Profit (APP1-011).
    if _PLAIN_PROFIT.search(text) and not re.search(r"\bmargins?\b|%", text, re.I):
        data["measures"] = ["Gross Profit" if "margin" in m.lower() else m
                            for m in _names(data.get("measures"))] or ["Gross Profit"]

    # "by periods" means by month ("revenue against target for the last
    # three years by periods" came back by Year; user, 2026-11-20).
    if _BY_PERIOD.search(text):
        breakdowns = [b for b in breakdowns if not _name(b).startswith("DimDate[")
                      or _is_column(_name(b), "DimDate[IsWeekend]")]
        breakdowns.append("DimDate[YearMonth]")

    # "Which brand grew the most between 2025 and 2026?" came back as Gross
    # Margin % with no breakdown: the column asked about is kept, and a
    # question naming no quantity is about Net Sales (as the prompt says).
    which = _WHICH.search(text)
    if which:
        column = next(c for p, c in _WHICH_COLUMNS
                      if re.fullmatch(p, which.group(1), re.I))
        names = [_name(b).replace(" ", "") for b in breakdowns]
        # Any time column answers "which month/year/day" (MonthName, Year ...).
        present = column in names or (column.startswith("DimDate[") and any(
            n.startswith("DimDate[") and n != "DimDate[IsWeekend]" for n in names))
        if not present:
            breakdowns = breakdowns + [column]
    if isinstance(data.get("growth"), dict):
        from evaluation.answerability import names_a_metric

        if not names_a_metric(text, strict=True) and not derived:
            data["measures"] = ["Net Sales"]

    # "Which category missed its target the most" is the lowest target
    # achievement (it came back as Variance, highest first).
    target = _TARGET_RANK.search(text)
    if target:
        data["measures"] = ["Target Achievement %"]
        data["sort"] = {"by": "Target Achievement %",
                        "direction": "asc" if target.group(1) else "desc"}
        # "missed its target" also came back as a filter comparing two
        # measures ("Sales Target below Gross Profit"), which the planner
        # cannot express: the ranking alone answers it.
        filters = [f for f in filters
                   if "[" in _name(f) and not _measure_named(_name(f))]

    # A holiday with a time breakdown the question does not ask for ("Units
    # sold during Eid 2025" came back by YearMonth). Only for holidays: a
    # typo ("per mnth") hides the time word from the check.
    from src.interpret import _ASKS_FOR_TIME

    holiday = data.get("holiday")
    if isinstance(holiday, dict) and holiday.get("name") \
            and not _ASKS_FOR_TIME.search(text):
        breakdowns = drop(breakdowns, *(f"DimDate[{c}]" for c in (
            "Date", "Quarter", "MonthNumber", "MonthName", "YearMonth",
            "WeekNumber", "DayName")))

    data["breakdowns"] = breakdowns
    data["filters"] = filters
    return data


def compose(data):
    """The planner's request, written from the reading's explicit fields
    (a plain "request" sentence is used as it is)."""

    if str(data.get("request") or "").strip():
        return str(data["request"]).strip()
    measures = _names(data.get("measures")) or ["Net Sales"]
    text = _join(measures)
    breakdowns = _names(data.get("breakdowns"))
    if breakdowns:
        text += " by " + _join(breakdowns)
    conditions = []
    for item in data.get("filters") or []:
        if not isinstance(item, dict):
            continue
        flags = item.get("values") if isinstance(item.get("values"), list) else []
        if item.get("column") and flags and all(isinstance(v, bool) for v in flags):
            # A true/false column (IsWeekend), written unquoted.
            conditions.append(f"{item['column']} is "
                              + " or ".join(str(v).lower() for v in flags))
        elif item.get("column") and _names(item.get("values")):
            values = _names(item["values"])
            conditions.append(f"{item['column']} is "
                              + " or ".join(f'"{v}"' for v in values))
        elif item.get("measure") and item.get("operator") in _OPERATORS:
            conditions.append(f"{item['measure']} {_OPERATORS[item['operator']]} "
                              f"{item.get('value')}")
    years = sorted({y for y in (_year(v) for v in data.get("years") or []) if y})
    if any(_DAY.match(str(data.get(k) or "").strip()) for k in ("date_from", "date_to")):
        years = []  # the date range is the more exact period
    if isinstance(data.get("growth"), dict):
        years = []  # the growth calculation sets its own years
    if len(years) > 1 and years == list(range(years[0], years[-1] + 1)):
        conditions.append(f"DimDate[Year] from {years[0]} to {years[-1]}")
    elif years:
        conditions.append("DimDate[Year] " + " or ".join(map(str, years)))
    start, end = (str(data.get(k) or "").strip() for k in ("date_from", "date_to"))
    if _DAY.match(start) and _DAY.match(end):
        conditions.append(f"DimDate[Date] from {start} to {end}")
    elif _DAY.match(start):
        conditions.append(f"DimDate[Date] from {start}")
    elif _DAY.match(end):
        conditions.append(f"DimDate[Date] up to {end}")
    if conditions:
        text += ", where " + " and ".join(conditions)
    sort = data.get("sort") if isinstance(data.get("sort"), dict) else {}
    if not isinstance(sort.get("by"), str):
        sort = {}
    top = data.get("top")
    if isinstance(top, int) and "[" in str(sort.get("by")):
        # A top N ranks by a measure ("which weekday had the highest gross
        # profit" came back as top 1 by DimDate[DayName]).
        sort = {**sort, "by": measures[0]}
    if isinstance(data.get("growth"), dict) or isinstance(data.get("share"), dict):
        # Ranking a change or a share happens after the query.
        sort, top = {}, None
    direction = "descending" if str(sort.get("direction")).lower() != "asc" else "ascending"
    if isinstance(top, int) and not isinstance(top, bool) and top > 0:
        text += (f", top {top} by {sort.get('by') or measures[0]} "
                 f"({direction})")
    elif sort.get("by"):
        text += f", sorted by {sort['by']} {direction}"
    return text


def readable(request):
    """The request for people: "DimProduct[ProductName]" -> "product name"."""

    def words(match):
        return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", match.group(1)).lower()

    return re.sub(r"\b\w+\[([^\]]+)\]", words, request)


def understand(question, chat, model, today=None):
    """Return the reading of ``question``:
    ``{"request", "assumptions", "chart", "spec", "breakdowns", "out_of_scope"}``.
    ``spec`` is the growth / share / holiday-period dict for
    ``src.analysis.adjust_plan`` (or ``None``). Raises ``ValueError`` when
    the model's reply cannot be read (the caller then plans the question as
    written)."""

    today = today or dt.date.today()
    messages = [{"role": "system", "content": instructions(today)},
                {"role": "user", "content": str(question)}]
    try:
        data = _move_date_filters(_parse(chat(model, messages)))
        data = _apply_period(_holiday_from_words(data, question), today)
        data = _correct(data, question, today)
    except (ValueError, TypeError) as exc:
        raise ValueError(f"unreadable understanding reply: {exc}") from exc
    if data.get("out_of_scope"):
        request = ""
    elif not (data.get("request") or _names(data.get("measures"))
              or _names(data.get("breakdowns")) or data.get("filters")):
        raise ValueError("the understanding reply names nothing to query")
    else:
        request = compose(data)
    assumptions = [str(a).strip().rstrip(".") for a in data.get("assumptions") or []
                   if str(a).strip().rstrip(".")]
    chart = CHARTS.get(str(data.get("chart") or "").strip().lower())
    spec, notes = to_spec(data, today)
    return {"request": request, "assumptions": assumptions + notes,
            "chart": chart, "spec": spec,
            "breakdowns": _names(data.get("breakdowns")),
            "out_of_scope": bool(data.get("out_of_scope"))}


def _year(value):
    try:
        year = int(str(value).strip()[:4])
    except (TypeError, ValueError):
        return None
    return year if 1900 < year < 2200 else None


def to_spec(data, today):
    """The structured growth / share / holiday fields as the spec used by
    ``src.analysis``. Returns ``(spec or None, notes)``."""

    from src.analysis import RAMADAN, SHARE_COLUMNS, period_range
    from evaluation.semantic_checks import load_catalog

    spec, notes = {}, []

    holiday = data.get("holiday")
    if isinstance(holiday, dict) and holiday.get("name"):
        name = str(holiday["name"]).lower()
        name = next((h for h in HOLIDAYS if h.split()[0] in name), name)
        year = _year(holiday.get("year"))
        if year is None:
            past = [y for y in sorted(RAMADAN, reverse=True)
                    if period_range(name, y) and period_range(name, y)[1] <= today]
            year = past[0] if past else None
        span = period_range(name, year) if year else None
        if span:
            spec["period"] = {"name": name, "year": year,
                              "start": span[0].isoformat(),
                              "end": span[1].isoformat()}
            label = "Eid al-Fitr" if name == "eid" else name.title()
            notes.append(f"{label} {year} is {span[0]:%d %b} to {span[1]:%d %b %Y}")
        else:
            notes.append(f"no dates are known for {name} {year or ''}".strip())

    growth = data.get("growth")
    if isinstance(growth, dict):
        years = [y for y in (_year(v) for v in growth.get("years") or []) if y]
        mode = "yoy" if str(growth.get("mode")).lower() == "yoy" else "range"
        spec["growth"] = {
            "mode": mode,
            "years": sorted(years)[:1] + sorted(years)[-1:] if len(years) >= 2 else None,
            "direction": "asc" if str(growth.get("direction")).lower() == "asc" else "desc"}
        years = spec["growth"]["years"]
        notes.append("growth against the year before" if mode == "yoy" else
                     f"growth from {years[0]} to {years[1]}" if years else
                     "growth from the first to the last year in the data")

    share = data.get("share")
    if isinstance(share, dict) and "growth" not in spec:
        entry = {"value": None, "table": None, "column": None}
        wanted = str(share.get("value") or "").strip().lower()
        if wanted:
            catalog = load_catalog()
            for table, column in SHARE_COLUMNS:
                match = next((v for v in catalog.get(f"{table}[{column}]", [])
                              if v.lower() == wanted), None)
                if match:
                    entry.update(table=table, column=column, value=match)
                    break
        spec["share"] = entry
        notes.append(f"{entry['value']}'s share of each total" if entry["value"]
                     else "each group's share of the total")

    return (spec or None), notes
