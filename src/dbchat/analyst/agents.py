"""The model-driven agents (planner, lead analyst, writer) and the rules
that back them up.

Each agent is one JSON call to the analyst model (``src/llm.py``: local
Ollama by default, or Claude). The rules run first and win where they are
sure (dates, measures, named values); the model fills in what they cannot
decide. A model that fails or returns nonsense never stops an answer: the
rules' reading, the engine's default drill-downs and the plain report are
used instead.
"""

import json
import re

from src.dbchat.analyst import semantic

INTENTS = ("explain_change", "compare", "trend", "overview", "breakdown", "lookup")
ANALYST_INTENTS = INTENTS[:-1]

# ------------------------------------------------------------------ rules

WHY = re.compile(r"\b(why|cause[sd]?|caus\w*|reason\w*|explain\w*|driv\w*|root|what happened|"
                 r"behind|due to|account for|contribut\w*)\b")
DROP = re.compile(r"\b(drop\w*|declin\w*|decreas\w*|fall\w*|fell|down|dip\w*|lower|loss|lost|"
                  r"slump\w*|shrink\w*|shrank|weak\w*|worse|plunge\w*|crash\w*|slow\w*|"
                  r"underperform\w*|miss\w*)\b")
RISE = re.compile(r"\b(ris\w*|rose|increas\w*|grow\w*|grew|jump\w*|spik\w*|surg\w*|up|higher|"
                  r"boost\w*|improv\w*|better|soar\w*|peak\w*)\b")
COMPARE = re.compile(r"\b(compar\w*|vs\.?|versus|against|relative to|than)\b")
TREND = re.compile(r"\b(trend\w*|over time|evolv\w*|evolution|develop\w*|trajectory|month by month|"
                   r"week by week|each month|every month|monthly|weekly|seasonal\w*|history|"
                   r"over the (?:last|past) (?:year|\d+ months))\b")
OVERVIEW = re.compile(r"\b(how (?:are|is|did|were) (?:we|the business|the shop|sales|business|"
                      r"things)|overview|summary|summar\w*|insight\w*|health\w*|performance|"
                      r"kpis?|state of|what should i know|anything unusual|anomal\w*|"
                      r"business review)\b")
RANK = re.compile(r"\b(which|what|best|worst|top|bottom|strongest|weakest|underperform\w*|"
                  r"outperform\w*|lagging|leading|most|least|fastest|slowest)\b")
ARABIC_ANALYSIS = re.compile("(لماذا|ليش|سبب|أسباب|انخفاض|انخفض|تراجع|هبوط|نزول|ارتفاع|ارتفع|زيادة|"
                             "تحليل|مقارنة|قارن|اتجاه|نمو|أداء|ملخص)")

METRIC_WORDS = [  # (pattern, metric) - first match wins
    (r"\b(aov|average order value|average basket|basket size|average order size|"
     r"order value)\b", "aov"),
    (r"\b(cancell?ation rate|cancell?ed share|share of cancell?ed)\b", "cancellation_rate"),
    (r"\b(cancell?ations?|cancell?ed orders?|cancell?ed)\b", "cancelled_orders"),
    (r"\b(gross margin|margin)\b", "gross_margin"),
    (r"\b(gross profit|profit\w*)\b", "gross_profit"),
    (r"\b(units?|quantity|quantities|items sold|volume)\b", "units"),
    (r"\b(customers?|buyers?|shoppers?|clients?)\b", "customers"),
    (r"\b(average price|unit price|price per unit|prices?)\b", "avg_unit_price"),
    (r"\b(transactions?|orders?|purchases?|checkouts?|conversions?)\b", "orders"),
    (r"\b(revenue|sales|turnover|income|takings|gmv|money|earnings)\b", "revenue"),
]
ARABIC_METRICS = [("(المبيعات|الإيرادات|الايرادات|الدخل)", "revenue"),
                  ("(الطلبات|المعاملات|العمليات|الطلبيات)", "orders"),
                  ("(العملاء|الزبائن)", "customers")]


def metric_from_text(question, model):
    text = question.lower()
    names = set(semantic.metric_names(model))
    for pattern, metric in METRIC_WORDS:
        if metric in names and re.search(pattern, text):
            return metric
    for pattern, metric in ARABIC_METRICS:
        if metric in names and re.search(pattern, question):
            return metric
    for name in names:
        label = semantic.label(model, name).lower()
        if re.search(rf"\b{re.escape(label)}\b", text) or \
                re.search(rf"\b{re.escape(name.replace('_', ' '))}\b", text):
            return name
    return None


def direction_from_text(question):
    text = question.lower()
    drop, rise = bool(DROP.search(text)), bool(RISE.search(text))
    if re.search("(انخفاض|انخفض|تراجع|هبوط|نزول)", question):
        drop = True
    if re.search("(ارتفاع|ارتفع|زيادة|نمو)", question):
        rise = True
    if drop and not rise:
        return "drop"
    if rise and not drop:
        return "rise"
    return "any"


def intent_from_text(question, has_two_periods=False):
    """The intent the rules are sure of, or None."""

    text = question.lower()
    if WHY.search(text) or (re.search("(لماذا|ليش|سبب|أسباب)", question)):
        return "explain_change"
    if (DROP.search(text) or RISE.search(text)) and re.search(
            r"\b(sudden\w*|sharp\w*|big|large|significant|unusual|so much|a lot)\b", text):
        return "explain_change"
    if OVERVIEW.search(text):
        return "overview"
    if TREND.search(text):
        return "trend"
    if COMPARE.search(text) and has_two_periods:
        return "compare"
    if RANK.search(text) and re.search(r"\b(perform\w*|grow\w*|grew|declin\w*|underperform\w*|"
                                       r"outperform\w*|lagging|improv\w*|strongest|weakest)\b",
                                       text):
        return "breakdown"
    return None


def wants_analysis(question):
    """The router's quick check: does this look like an analysis question?
    (A plain lookup such as "top 5 customers" goes to the SQL agent.)"""

    if ARABIC_ANALYSIS.search(question):
        return True
    return intent_from_text(question, has_two_periods=bool(COMPARE.search(question.lower()))) \
        is not None


def _value_pattern(value):
    words = re.escape(value.lower()).replace("_", "[ _-]?").replace(r"\ ", r"[ _-]?")
    return re.compile(rf"(?<![\w]){words}(?![\w])")


def filters_from_text(question, catalog, skip=()):
    """Values of dimensions named in the question (``{"country": "Germany"}``).

    ``catalog``: ``{dimension: [values]}``. Longer values win ("United
    Kingdom" over "United"); a value found for two dimensions is used once."""

    text = question.lower()
    found, used = {}, []
    candidates = sorted(((dim, v) for dim, values in catalog.items() if dim not in skip
                         for v in values if isinstance(v, str) and len(v) >= 2),
                        key=lambda item: -len(item[1]))
    for dim, value in candidates:
        if dim in found:
            continue
        match = _value_pattern(value).search(text)
        if not match or any(a <= match.start() < b for a, b in used):
            continue
        if value.lower() in ("none", "new", "returning", "web", "card") and dim not in (
                "customer_type", "channel", "payment_method"):
            continue
        found[dim] = value
        used.append((match.start(), match.end()))
    return found


def dimension_from_text(question, model):
    """A dimension asked for with "by X" / "per X" / "which X"."""

    text = question.lower()
    for name, spec in model["dimensions"].items():
        words = {name.replace("_", " "), spec.get("label", "").lower()}
        if name.endswith("y"):
            words.add(name[:-1] + "ies")
        words |= {w + "s" for w in list(words) if w}
        for word in filter(None, words):
            if re.search(rf"\b(by|per|across|each|which|what|every|between)\s+(the\s+)?"
                         rf"{re.escape(word)}\b", text):
                return name
    return None


# ------------------------------------------------------------------ model calls

class AgentError(RuntimeError):
    pass


def call_json(chat, messages):
    """One model call that must return a JSON object."""

    try:
        reply = chat(messages)
    except Exception as exc:   # ModelError and network problems: the caller falls back
        raise AgentError(str(exc)) from None
    text = (reply or "").strip()
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise AgentError("The model did not return JSON.")
    try:
        data = json.loads(text[start:end + 1])
    except ValueError as exc:
        raise AgentError(f"The model returned malformed JSON ({exc}).") from None
    if not isinstance(data, dict):
        raise AgentError("The model's JSON is not an object.")
    return data


def _catalog_text(model, catalog):
    lines = []
    for dim, values in catalog.items():
        sample = ", ".join(values[:12]) + (", ..." if len(values) > 12 else "")
        lines.append(f"- {dim} ({semantic.label(model, dim)}): {sample}")
    return "\n".join(lines)


PLANNER = """You plan a business data analysis for an online shop's database.
Read the question and reply with one JSON object only:
{{"intent": "...", "metric": "...", "direction": "drop|rise|any", "dimension": null,
  "filters": {{}}, "current": null, "baseline": null}}

intent, one of:
- explain_change: why a measure went down or up, what caused a drop, a spike, a decline, root cause
- compare: compare two periods (how did X compare with Y)
- trend: how a measure developed over time
- overview: how the business is doing, a summary, insights, anything unusual
- breakdown: which segments of one dimension perform best or worst, or grow or decline
- lookup: a simple fact or list (top customers, a count, a total) that needs no analysis

metric, one of: {metrics}
"transactions" and "purchases" mean orders; "sales" means revenue.
dimension: the dimension for a breakdown, else null. One of: {dimensions}
filters: values the question limits the analysis to, as {{"dimension": "value"}}, using these values:
{catalog}
current / baseline: {{"start": "YYYY-MM-DD", "end": "YYYY-MM-DD"}} only when the question names
the period, else null. Today is {today}; the data runs from {first} to {last}.
{previous}"""


def plan_with_model(chat, question, model, catalog, today, data_range, previous=None):
    """The planner agent. Returns the raw dict (validated by the caller)."""

    metrics = ", ".join(f"{m} ({semantic.label(model, m)})" for m in semantic.metric_names(model))
    previous_text = ""
    if previous:
        previous_text = ("The previous question in this conversation was analysed as: "
                         + json.dumps(previous) + ". Follow-up questions may refer to it.")
    system = PLANNER.format(metrics=metrics, dimensions=", ".join(model["dimensions"]),
                            catalog=_catalog_text(model, catalog), today=today.isoformat(),
                            first=data_range[0].isoformat(), last=data_range[1].isoformat(),
                            previous=previous_text)
    return call_json(chat, [{"role": "system", "content": system},
                            {"role": "user", "content": question}])


LEAD = """You are the lead analyst. Investigators measured what changed; decide where to dig deeper.
Reply with one JSON object only:
{{"hypotheses": [{{"finding": "F2", "why": "one short sentence"}}],
  "drilldowns": [{{"dimension": "country", "value": "Germany", "by": "category"}}],
  "sql_check": ""}}

- hypotheses: up to 3 findings that most likely explain the change, strongest first.
- drilldowns: up to {max_drill} segments to split further, to find where inside them the change is.
  "dimension" and "value" name the segment, "by" is the dimension to split it by. Dimensions: {dimensions}
- sql_check: optional. One plain-English question (not SQL) for the SQL agent about data the investigators did not cover
  (other tables: {tables}), e.g. marketing spend in the same weeks. Else "".
Use only finding ids, dimensions and values that appear below."""


def lead_with_model(chat, question, model, summary, max_drill, tables):
    system = LEAD.format(max_drill=max_drill, dimensions=", ".join(model["dimensions"]),
                         tables=", ".join(tables) or "none")
    return call_json(chat, [{"role": "system", "content": system},
                            {"role": "user", "content": f"Question: {question}\n\n{summary}"}])


WRITER = """You are the writer. Explain the analysis to a business reader, from the facts below only.
Reply with one JSON object only:
{{"answer": "2-4 sentences that answer the question directly",
  "drivers": [{{"finding": "F2", "explanation": "one or two sentences: what happened and why it matters"}}],
  "caveats": ["..."], "next_questions": ["...", "..."]}}

Rules:
- Every number you write must appear in the facts, written the same way. Do not calculate new numbers.
- drivers: the findings that explain the result, most important first (at most 4). Use their ids.
  Not the headline or decomposition findings: they are shown separately.
- A finding with a small share of the change is not a main driver.
- caveats: limits of the analysis (short periods, seasonality, partial data); [] if none.
- next_questions: 2 or 3 short follow-up questions this data can answer (about the measures,
  periods and segments in the facts), e.g. "How did revenue in Germany develop by month?".
- {language}"""


def write_with_model(chat, question, facts_text, language="English", feedback=None,
                     draft=None):
    note = (f"Write the text fields in {language}; keep numbers in Western digits."
            if language != "English" else "Write in English.")
    messages = [{"role": "system", "content": WRITER.format(language=note)},
                {"role": "user", "content": f"Question: {question}\n\n{facts_text}"}]
    if feedback and draft is not None:
        messages.append({"role": "assistant", "content": json.dumps(draft, ensure_ascii=False)})
        messages.append({"role": "user", "content": "Fix these problems and reply with the "
                                                    "whole JSON again:\n- " + "\n- ".join(feedback)})
    return call_json(chat, messages)


def clean_writer(reply):
    """The writer's reply in the expected shape (wrong types dropped)."""

    out = {"answer": reply.get("answer") if isinstance(reply.get("answer"), str) else "",
           "drivers": [], "caveats": [], "next_questions": []}
    for item in reply.get("drivers") or []:
        if isinstance(item, dict) and isinstance(item.get("finding"), str):
            out["drivers"].append({"finding": item["finding"].strip(),
                                   "explanation": str(item.get("explanation") or "")})
    for key in ("caveats", "next_questions"):
        out[key] = [str(x).strip() for x in reply.get(key) or [] if isinstance(x, str)
                    and x.strip()][:4]
    return out
