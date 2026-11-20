"""Structured-planning BI agent (pipeline v11) for the Streamlit app.

Drop-in alternative to ``PowerBIAgent`` (same ``ask`` / ``pending_visual_request``
/ ``close`` interface) that runs locally and never executes model-written DAX:

    request guard -> local Ollama planner (plan or clarification)
    -> normalisation (grouped-column echoes, aliases) + semantic checks
       + schema/model validation
    -> at most one repair turn with the rejection message
    -> answerability gate (verifier only for out-of-vocabulary wording or
       questions that name no metric)
    -> deterministic DAX compiler -> read-only Power BI ExecuteQueries

Selected in ``src/main.py`` with ``INSIGHTPILOT_AGENT=structured``. The model
defaults to ``qwen2.5-coder:7b`` (``INSIGHTPILOT_PLANNER_MODEL`` overrides).
Logs carry a per-question trace ID and pipeline stages only -- no tokens,
credentials or result rows.
"""

import json
import logging
import os
import re
import uuid
from typing import Any, Callable

from evaluation.answerability import (
    clarification_message,
    gate,
    unmatched_measure_message,
    unmatched_measure_phrases,
)
from evaluation.ollama_query_plan_adapter import (
    build_instructions,
    generate_messages,
    generate_plan,
)
from evaluation.planner_response import parse_planner_response
from evaluation.query_plan_compiler import compile_query_plan
from evaluation.request_guard import screen_outside_data, screen_request
from evaluation.run_fresh_evaluation import REPAIR_INSTRUCTION_V6

LOGGER = logging.getLogger("insightpilot.structured_agent")

PIPELINE_VERSION = "v11"
DEFAULT_MODEL = "qwen2.5-coder:7b"
MAX_TABLE_ROWS = 50


# Whole-number columns that are labels, not amounts: no thousands separator.
PLAIN_NUMBER_COLUMNS = {"Year", "MonthNumber", "WeekNumber", "Day"}
_MIDNIGHT = re.compile(r"^(\d{4}-\d{2}-\d{2})T00:00:00(?:\.0+)?Z?$")


def _format_value(value: Any, column: str | None = None) -> str:
    if value is None:
        return ""
    label = _column_label(column) if column else ""
    if label in PLAIN_NUMBER_COLUMNS and isinstance(value, (int, float)) \
            and float(value).is_integer():
        return str(int(value))
    if isinstance(value, str):
        midnight = _MIDNIGHT.match(value)
        if midnight:
            day = midnight.group(1)
            return day[:7] if label == "YearMonth" else day
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    # Percentage measures ("Target Achievement %") are fractions.
    if label.endswith("%") and isinstance(value, (int, float)):
        return f"{value * 100:,.1f}%"
    if isinstance(value, float):
        return f"{value:,.4f}" if abs(value) < 1 else f"{value:,.2f}"
    if isinstance(value, int):
        return f"{value:,}"
    return str(value).replace("|", "\\|")


def _column_label(name: str) -> str:
    # "DimStore[Region]" -> "Region", "[Net Sales]" -> "Net Sales"
    if name.endswith("]") and "[" in name:
        return name[name.rindex("[") + 1:-1]
    return name


def format_result_table(columns: list[str], rows: list[dict],
                        max_rows: int = MAX_TABLE_ROWS) -> str:
    if not rows:
        return ("_No data matches this question (for example, a date after "
                "the last day in the data)._")

    header = "| " + " | ".join(_column_label(c) for c in columns) + " |"
    divider = "| " + " | ".join("---" for _ in columns) + " |"
    body = [
        "| " + " | ".join(_format_value(row.get(c), c) for c in columns) + " |"
        for row in rows[:max_rows]
    ]
    table = "\n".join([header, divider, *body])
    if len(rows) > max_rows:
        table += f"\n\n_Showing the first {max_rows} of {len(rows)} rows._"
    return table


_CALENDAR = {
    "MonthName": ["January", "February", "March", "April", "May", "June",
                  "July", "August", "September", "October", "November",
                  "December"],
    "DayName": ["Saturday", "Sunday", "Monday", "Tuesday", "Wednesday",
                "Thursday", "Friday"],
}


_TIMELINE = {"Year", "Quarter", "YearMonth", "Date"}


def _calendar_order(result, plan):
    """Month and day names sort alphabetically in DAX; when the plan asks
    for no order, show them in calendar order (other columns first)."""

    if not result.get("rows"):
        return result
    # Sorting by the month or day name itself means calendar order too.
    if any(_column_label(item["field"]) not in _CALENDAR
           for item in plan.get("order_by") or []):
        return result
    columns = result["columns"]
    named = [(c, _CALENDAR[_column_label(c)]) for c in columns
             if _column_label(c) in _CALENDAR]
    # Years, quarters, year-months and dates in time order too.
    timeline = [c for c in columns if _column_label(c) in _TIMELINE]
    if not named and not timeline:
        return result
    if not named and plan.get("order_by"):
        return result
    others = [c for c in columns if not c.startswith("[")
              and _column_label(c) not in _CALENDAR
              and _column_label(c) not in _TIMELINE]

    def key(row):
        return (tuple(str(row.get(c)) for c in others)
                + tuple(str(row.get(c)) for c in timeline)
                + tuple(order.index(row.get(c)) if row.get(c) in order else 99
                        for c, order in named))

    return {**result, "rows": sorted(result["rows"], key=key)}


# Switches the Admin page can change. The defaults are pipeline v11 exactly
# as measured in docs/EVALUATION.md.
DEFAULT_OPTIONS = {
    "request_guard": True,
    "repair_turn": True,
    "answerability_check": True,
    "no_metric_trigger": True,
    "strict_metric_words": False,
    "verifier_fail_closed": False,
    # Added after v11 was measured (2026-11-17): decline "net profit"-style
    # phrases that name no measure instead of substituting another measure.
    "measure_name_check": True,
    # Read everyday wording, relative dates and typos into model terms
    # before planning (src/interpret.py), merge "compare A and B" filters
    # into a breakdown, and offer a rephrased question when declining.
    "interpret_wording": True,
    # Step 1 (added 2026-11-19, not yet measured): the model reads the
    # question as plain English into an explicit business request before
    # planning (src/understand.py). Declines only requests to change data
    # and messages unrelated to the data; replaces the wording rules, the
    # measure-name check and the answerability gate while on.
    "understand": True,
    # A general language model reads plain English better than the coding
    # planner model (live check 2026-11-19); empty = the planner model.
    "understand_model": "qwen2.5:7b-instruct",
    # Arabic questions are translated to English before anything else
    # (src/arabic.py), with the understanding model.
    "arabic_input": True,
    # The answer to an Arabic question is shown in Arabic: notes, table
    # headers and well-known values (src/arabic.py). Plan and DAX stay in
    # English.
    "arabic_answers": True,
    "max_table_rows": MAX_TABLE_ROWS,
    # Add a chart of the answer to the embedded report (off unless the app
    # asks for it; the query path is identical either way).
    "create_visuals": False,
}


class StructuredPlanningAgent:
    """Local structured-planning agent with the ``PowerBIAgent`` interface."""

    def __init__(
        self,
        model: str | None = None,
        powerbi: Any | None = None,
        generate: Callable[[str, str, str], str] | None = None,
        chat: Callable[[str, list[dict]], str] | None = None,
        options: dict[str, Any] | None = None,
        verifier_chat: Callable[[str, list[dict]], str] | None = None,
        verifier_model: str | None = None,
    ):
        self.options = {**DEFAULT_OPTIONS, **(options or {})}
        self.model = model or os.environ.get(
            "INSIGHTPILOT_PLANNER_MODEL", DEFAULT_MODEL)
        if powerbi is None:
            from src.powerbi_query_service import PowerBIQueryService

            powerbi = PowerBIQueryService()
        self.powerbi = powerbi
        self.generate = generate or generate_plan
        self.chat = chat or generate_messages
        # The answerability verifier may use a different model.
        self.verifier_chat = verifier_chat or self.chat
        self.verifier_model = verifier_model or self.model
        self.instructions = build_instructions(PIPELINE_VERSION)
        # Set after a successful answer when options["create_visuals"] is on
        # and a chart fits the plan (src/visual_builder.py).
        self.pending_visual_request: dict[str, Any] | None = None
        # Questions offered after a decline ("Did you mean ...").
        self.suggestions: list[str] = []
        self._vocabulary = None
        self.last_trace: dict[str, Any] | None = None
        self.last_result: dict[str, Any] | None = None

    # -------------------------------------------------------------
    # Planning
    # -------------------------------------------------------------

    def _parse(self, raw: str) -> dict:
        return parse_planner_response(raw, semantic_checks=PIPELINE_VERSION)

    def plan(self, question: str, trace: dict, original: str | None = None) -> dict:
        """Return a parsed response: plan or clarification. Raises
        ``ValueError`` if no valid response is obtained after one repair.
        ``original``: the user's own wording, screened too (the wording
        fixes once turned "Update ..." into "date ...", APP2-027)."""

        understood = self.options["understand"]
        # The question the checks below read. With the understanding step,
        # ``question`` is its composed request, which always names measures
        # and columns, so the checks read the user's own wording instead
        # (with the wording fixes, as without the step): with them off, it
        # answered forecasts, "net profit" and data the model lacks
        # (APP1-028, -030 to -033).
        screened = question
        if understood and original:
            screened = original
            if self.options["interpret_wording"]:
                from src.analysis import detect
                from src.interpret import interpret

                # Holiday, growth and share words are computed around the
                # plan, so they are taken out, as without the step ("Eid"
                # sent "Units sold during Eid 2025" to the verifier).
                screened = interpret(original)[0] or original
                screened = detect(screened)[0] or screened
        blocked = None
        if self.options["request_guard"]:
            # Requests to change data are always refused (read-only).
            blocked = (screen_request(original or question) or screen_request(question)
                       or screen_outside_data(original or question))
        if blocked is not None:
            trace["stages"].append("request_guard:blocked")
            detail = blocked["clarification"]
            return {"kind": "clarification", "reason": detail["reason"],
                    "message": detail["message"]}

        if self.options["measure_name_check"]:
            # The user's own words too: the wording fixes turned "net profit
            # margin" into "net gross margin %" (APP2-029).
            checked = screened
            missing = unmatched_measure_phrases(screened)
            if not missing and original and original != screened:
                checked = original
                missing = unmatched_measure_phrases(original)
            if missing:
                trace["stages"].append("measure_name:missing")
                suggestions = []
                for phrase, closest in missing:
                    for name in closest[:3]:
                        suggestions.append(re.sub(
                            re.escape(phrase), name.lower(), checked,
                            count=1, flags=re.I))
                return {"kind": "clarification", "reason": "undefined_metric",
                        "message": unmatched_measure_message(missing),
                        "suggestions": suggestions}

        instructions = self.instructions
        if self.options["interpret_wording"]:
            from src.interpret import planner_context

            instructions += planner_context()
        raw = self.generate(self.model, question, instructions)
        trace["stages"].append("planner")
        raw = self._fix_column_measures(raw, trace)
        try:
            response = self._parse(raw)
        except ValueError as first_error:
            trace["stages"].append("rejected")
            trace["first_error"] = str(first_error)
            if not self.options["repair_turn"]:
                raise
            LOGGER.info("[%s] plan rejected, repairing: %s",
                        trace["trace_id"], first_error)
            messages = [
                {"role": "system", "content": instructions},
                {"role": "user", "content": question},
                {"role": "assistant", "content": raw},
                {"role": "user", "content": REPAIR_INSTRUCTION_V6.format(
                    error=trace["first_error"])},
            ]
            repaired = self.chat(self.model, messages)
            trace["stages"].append("repair")
            response = self._parse(self._fix_column_measures(repaired, trace))

        if understood and response["kind"] == "clarification":
            # The request was already read and made explicit: plan it with
            # the closest measures and columns instead of declining.
            messages = [
                {"role": "system", "content": instructions},
                {"role": "user", "content": question},
                {"role": "assistant", "content": json.dumps(
                    {"clarification": {"reason": response["reason"],
                                       "message": response["message"]}})},
                {"role": "user", "content": (
                    "Do not ask for clarification. This request was already "
                    "interpreted; return a query plan for it, using the "
                    "closest measures, columns and values in the model.")},
            ]
            try:
                retried = self._parse(self._fix_column_measures(
                    self.chat(self.model, messages), trace))
                if retried["kind"] == "plan":
                    response = retried
                    trace["stages"].append("plan_instead_of_clarification")
            except ValueError as exc:
                trace["stages"].append("plan_retry_invalid")
                trace["retry_error"] = str(exc)[:300]

        if response["kind"] == "plan" and self.options["answerability_check"]:
            result = gate(
                screened, response["plan"], self.verifier_chat,
                self.verifier_model, vocabulary=self._gate_vocabulary(),
                require_metric_reference=self.options["no_metric_trigger"],
                strict_metric_words=self.options["strict_metric_words"])
            unusable = bool((result["verdict"] or {}).get("verifier_error"))
            if unusable and self.options["verifier_fail_closed"]:
                trace["stages"].append("answerability:unverified")
                return {"kind": "clarification", "reason": "undefined_metric",
                        "message": (
                            "I couldn't confirm that my query answers this "
                            "question, so I did not run it. Please rephrase, "
                            "naming the measure and the breakdown you want.")}
            if result["verdict"] is not None:
                trace["stages"].append(
                    "answerability:" + ("pass" if result["passed"] else "blocked"))
                trace["answerability"] = {
                    "unknown_terms": result["unknown_terms"],
                    "no_metric_reference": result.get(
                        "no_metric_reference", False),
                    "reason": (result["verdict"] or {}).get("reason"),
                }
            if not result["passed"]:
                return {"kind": "clarification", "reason": "undefined_metric",
                        "message": clarification_message(result),
                        "plan": response["plan"],
                        "no_metric": bool(result.get("no_metric_reference"))}
        return response

    def _fix_column_measures(self, raw, trace):
        """A fact column named as a measure ("SalesTargetSAR") becomes the
        measure ("Sales Target") before the plan is checked."""

        if not self.options["interpret_wording"]:
            return raw
        from src.interpret import (fix_column_measures, fix_single_value_groups,
                                   split_in_filters)

        raw, replaced = fix_column_measures(raw)
        if replaced:
            trace["stages"].append("column_measure:" + ",".join(replaced))
        raw, split = split_in_filters(raw)
        if split:
            trace["stages"].append("in_filter_split:" + ",".join(split))
        raw, dropped = fix_single_value_groups(raw)
        if dropped:
            trace["stages"].append("single_value_group:" + ",".join(dropped))
        return raw

    def _gate_vocabulary(self):
        """Model words, plus neutral verbs when wording is interpreted."""

        if not self.options["interpret_wording"]:
            return None
        if self._vocabulary is None:
            from evaluation.answerability import build_vocabulary
            from src.interpret import NEUTRAL_WORDS

            self._vocabulary = build_vocabulary() | NEUTRAL_WORDS
        return self._vocabulary

    def _suggest(self, response, question=None):
        """Questions to offer with a decline."""

        if response.get("suggestions"):
            return response["suggestions"]
        if not self.options["interpret_wording"]:
            return []
        if response.get("no_metric") and question:
            # The question names no measure: offer the common ones.
            base = question.strip().rstrip("?.!")
            return [f"{base}: {name}" for name in ("net sales", "gross profit",
                                                   "units sold")]
        if response.get("plan"):
            from src.interpret import plan_to_question

            text = plan_to_question(response["plan"])
            return [text] if text else []
        return []

    # -------------------------------------------------------------
    # Public interface (matches PowerBIAgent)
    # -------------------------------------------------------------

    def ask(self, question: str) -> str:
        answer = self._ask(question)
        trace = self.last_trace or {}
        if "arabic_translated" in trace.get("stages", []) \
                and self.options.get("arabic_answers", True):
            from src import arabic

            try:
                answer = arabic.localize_answer(answer)
                trace["stages"].append("arabic_answer")
            except Exception as exc:  # the English answer is still right
                trace["stages"].append("arabic_answer_failed")
                LOGGER.info("[%s] Arabic answer failed: %s",
                            trace.get("trace_id"), type(exc).__name__)
        return answer

    def _ask(self, question: str) -> str:
        self.pending_visual_request = None
        self.suggestions = []
        trace = {"trace_id": uuid.uuid4().hex[:12], "stages": [],
                 "pipeline": PIPELINE_VERSION, "model": self.model}
        self.last_trace = trace
        # What the answer showed, for the app-level evaluation:
        # {"kind": "answer" | "declined" | "failed" | "error", columns, rows}.
        self.last_result = {"kind": "failed"}
        LOGGER.info("[%s] question received", trace["trace_id"])

        # An Arabic question is put into English first: everything after
        # this reads English and the model's names are English.
        arabic_notes = []
        if self.options.get("arabic_input", True):
            from src import arabic

            if arabic.has_arabic(question):
                try:
                    english, hijri_notes = arabic.to_english(
                        question, self.chat,
                        self.options.get("understand_model") or self.model)
                except Exception as exc:
                    trace["stages"].append("arabic_failed")
                    trace["arabic_error"] = str(exc)[:300]
                    self.last_result = {"kind": "declined",
                                        "reason": "arabic_unreadable"}
                    return (f"{arabic.UNREADABLE_MESSAGE}\n\n_No query was "
                            f"executed. Trace: `{trace['trace_id']}`_")
                trace["stages"].append("arabic_translated")
                trace["arabic_english"] = english
                question = english
                arabic_notes = [f'the Arabic question as "{english}"',
                                *hijri_notes]

        # A chart type named in the question ("... as a pie chart") is taken
        # out before planning: it is about the picture, not the data.
        preferred_chart = None
        planning_question = question
        read_as = []
        spec = None
        understood = None
        if self.options["understand"] and not (
                self.options["request_guard"] and screen_request(question)):
            # Step 1: the model reads the question as plain English and
            # writes an explicit business request (src/understand.py).
            from src.understand import readable, understand

            try:
                understood = understand(
                    question, self.chat,
                    self.options.get("understand_model") or self.model)
            except Exception as exc:  # the question is planned as written
                trace["stages"].append("understand_failed")
                trace["understand_error"] = str(exc)[:300]
                LOGGER.info("[%s] understanding failed: %s",
                            trace["trace_id"], exc)
            if understood is not None:
                trace["stages"].append("understood")
                trace["understood"] = understood["request"]
                if understood["out_of_scope"]:
                    trace["stages"].append("out_of_scope")
                    self.last_result = {"kind": "declined",
                                        "reason": "out_of_scope"}
                    return ("This doesn't seem to be about the sales data, so "
                            "I didn't run a query. Ask about sales, profit, "
                            "stores, products, customers or dates.\n\n"
                            f"_No query was executed. Trace: "
                            f"`{trace['trace_id']}`_")
                planning_question = understood["request"]
                spec = understood["spec"]
                if spec:
                    trace["analysis"] = sorted(spec)
                if self.options["create_visuals"] and understood["chart"]:
                    preferred_chart = understood["chart"]
                    trace["chart_requested"] = preferred_chart
                read_as = [f'the question as "{readable(planning_question)}"',
                           *understood["assumptions"]]

        if self.options["create_visuals"] and understood is None:
            from src.visual_builder import chart_preference

            preferred_chart, planning_question = chart_preference(question)
            if preferred_chart:
                trace["chart_requested"] = preferred_chart

        if self.options["interpret_wording"] and understood is None:
            from src.interpret import interpret

            planning_question, read_as = interpret(planning_question)
        # Growth, share and holiday periods are computed around the plan
        # (src/analysis.py), so their words are taken out before planning.
        if self.options["interpret_wording"] and understood is None and not (
                self.options["request_guard"] and screen_request(question)):
            from src.analysis import detect

            planning_question, spec, analysis_notes = detect(planning_question)
            read_as = read_as + analysis_notes
            if spec:
                trace["analysis"] = sorted(spec)
        read_as = arabic_notes + read_as
        if read_as:
            trace["interpreted"] = read_as
        read_note = ("_Read " + "; ".join(read_as) + "._\n\n") if read_as else ""

        try:
            response = self.plan(planning_question, trace, original=question)
        except ValueError as exc:
            trace["stages"].append("failed_validation")
            trace["error"] = str(exc)
            LOGGER.info("[%s] no valid plan: %s", trace["trace_id"], exc)
            self.last_result = {"kind": "failed", "error": str(exc)}
            return (
                "I couldn't turn that question into a valid query against"
                "the semantic model, so nothing was executed. Try naming "
                "the measure and the breakdown you want (for example "
                "*net sales by store region*).\n\n"
                f"_Reason: {exc}_\n\n_Trace: `{trace['trace_id']}`_"
            )

        if response["kind"] == "clarification":
            trace["stages"].append(f"clarification:{response['reason']}")
            LOGGER.info("[%s] clarification (%s)", trace["trace_id"],
                        response["reason"])
            self.suggestions = [s for s in self._suggest(response, planning_question)
                                if s.strip().lower() != question.strip().lower()]
            offer = ""
            if self.suggestions:
                offer = ("Did you mean: " + " or ".join(
                    f"**{s}**" for s in self.suggestions) + "?\n\n")
            self.last_result = {"kind": "declined", "reason": response["reason"]}
            # A request refused before planning was not read as a question:
            # no "Read ... as ..." line.
            if "request_guard:blocked" in trace["stages"]:
                read_note = ""
            return (
                f"{read_note}{response['message']}\n\n{offer}"
                f"_No query was executed. Trace: `{trace['trace_id']}`_"
            )

        plan = response["plan"]
        plan_notes = []
        if self.options["interpret_wording"]:
            from evaluation.query_plan_validator import validate_query_plan
            from src.interpret import normalize_plan

            # The user's own wording, plus the breakdowns the understanding
            # step read (the composed request names "DimDate[MonthName]",
            # which the time-word checks do not see as "month": "Net sales
            # by month" lost its breakdown).
            fixed, plan_notes = normalize_plan(
                plan, question,
                asked_breakdowns=understood.get("breakdowns") if understood else None)
            if spec and (spec.get("period") or spec.get("growth")):
                # Their own date handling replaces the month rules.
                plan_notes = [n for n in plan_notes
                              if not n.startswith(("each month", "all years"))]
            if fixed != plan:
                try:
                    validate_query_plan(fixed, allow_in=True)
                    plan = fixed
                    trace["stages"].append("plan_adjusted")
                except ValueError:
                    plan_notes = []  # keep the checked plan unchanged
        if spec:
            from evaluation.query_plan_validator import validate_query_plan
            from src.analysis import adjust_plan

            adjusted, _ = adjust_plan(plan, spec)
            try:
                validate_query_plan(adjusted, allow_in=True)
            except ValueError as exc:
                trace["stages"].append("analysis_invalid")
                self.last_result = {"kind": "failed", "error": str(exc)}
                return (
                    f"{read_note}I understood the question but could not build "
                    f"the comparison from the planned query ({exc}). Try "
                    "naming the measure and the breakdown, for example "
                    "*net sales by store, growth from 2021 to 2026*.\n\n"
                    f"_No query was executed. Trace: `{trace['trace_id']}`_")
            plan = adjusted
            trace["stages"].append("analysis_plan")
        dax = compile_query_plan(plan)
        trace["stages"].append("compiled")
        if response.get("normalizations"):
            trace["normalizations"] = response["normalizations"]

        try:
            result = self.powerbi.execute_dax(dax)
        except Exception as exc:  # surfaced to the user, logged without data
            trace["stages"].append("execution_error")
            LOGGER.warning("[%s] execution failed: %s", trace["trace_id"],
                           type(exc).__name__)
            self.last_result = {"kind": "error", "error": str(exc)}
            return (
                f"The query was valid but Power BI returned an error: {exc}\n\n"
                f"```dax\n{dax}\n```\n\n_Trace: `{trace['trace_id']}`_"
            )

        trace["stages"].append("executed")
        # A total over no data comes back as one row of blanks.
        if result["rows"] and all(
                value is None for row in result["rows"] for value in row.values()):
            result = dict(result, rows=[], row_count=0)
        trace["row_count"] = result["row_count"]
        LOGGER.info("[%s] executed, %d rows", trace["trace_id"],
                    result["row_count"])

        table_result = _calendar_order(result, plan)
        if spec and result["row_count"] > 0:
            from src import analysis

            totals = None
            if spec.get("share") and analysis.needs_counted_totals(plan):
                # Distinct counts and ratios: the total is its own read-only
                # query, not the sum of the parts.
                outer = analysis.totals_plan(plan, spec)
                totals = analysis.totals_from(
                    self.powerbi.execute_dax(compile_query_plan(outer)), outer)
                trace["stages"].append("share_totals")
            table_result, analysis_notes = analysis.finish(result, plan, spec, totals)
            plan_notes = plan_notes + analysis_notes
            trace["stages"].append("analysis")
            if spec.get("share") and not preferred_chart:
                preferred_chart = ("hundredPercentStackedColumnChart"
                                   if len(plan["group_by"]) >= 2 else "pieChart")

        chart_note = None
        if self.options["create_visuals"] and result["row_count"] > 0:
            from src.visual_builder import build_visual_request

            request, notes = build_visual_request(
                plan, planning_question, preferred_type=preferred_chart,
                row_count=result["row_count"],
                explain_type=preferred_chart == trace.get("chart_requested"))
            if request is not None and spec and spec.get("share") \
                    and request["visualType"] == "clusteredColumnChart":
                request["visualType"] = "hundredPercentStackedColumnChart"
            if request is not None:
                self.pending_visual_request = request
                trace["stages"].append("chart")
                chart_note = ("_A chart of this answer replaced the one in the "
                              "Power BI report (sign in on the right to see "
                              "it)._")
                if notes:
                    chart_note = (chart_note[:-1] + " Note: "
                                  + "; ".join(notes) + "._")
            else:
                chart_note = f"_No chart was added: {'; '.join(notes)}._"
            trace["chart"] = "created" if request is not None else notes

        for note in plan_notes:
            read_note += f"_Note: {note}._\n\n"
        self.last_result = {"kind": "answer", "columns": table_result["columns"],
                            "rows": table_result["rows"], "dax": dax}
        return read_note + "\n\n".join([
            format_result_table(table_result["columns"], table_result["rows"],
                                self.options["max_table_rows"])
            + (f"\n\n{chart_note}" if chart_note else ""),
            "**Query plan and DAX**\n\n"
            f"```json\n{json.dumps(plan, indent=2)}\n```\n\n"
            f"```dax\n{dax}\n```",
            f"_Structured pipeline {PIPELINE_VERSION} · {self.model} · "
            f"{' → '.join(trace['stages'])} · Trace: `{trace['trace_id']}`_",
        ])

    def close(self):
        self.powerbi.close()
