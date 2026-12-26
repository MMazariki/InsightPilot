"""The analyst team: router -> planner -> investigators -> lead analyst ->
(drill-downs, SQL agent) -> writer -> critic.

``AnalystTeam.run(question)`` is a generator of events, so the page can
show each agent at work:

    {"type": "agent", "agent", "text"}      an agent starts or reports
    {"type": "query", ...record}            a query the engine ran
    {"type": "handoff"}                     a plain lookup: use the SQL agent
    {"type": "done", "answer"}              the finished answer (dict)
    {"type": "error", "message"}

Who does what:
    Planner        reads the question (rules first, the model for the rest)
    Investigators  code: totals, decomposition, one per driver dimension,
                   seasonality, unusual-period detection
    Lead analyst   the model ranks the findings and picks drill-downs (and
                   at most one question for the SQL agent)
    Writer         the model explains the findings in plain words
    Critic         code: every number must come from the findings
"""

import re
import time
from datetime import date, timedelta

from src.dbchat.analyst import agents, critic, periods, report, semantic
from src.dbchat.analyst.engine import EngineError
from src.dbchat.analyst.periods import Period

ARABIC = re.compile(r"[؀-ۿ]")
FOLLOW_UP = re.compile(r"\b(that|this|it|same|those|these|there|then|further|deeper|drill|"
                       r"more detail|break (?:it|that) down|what about)\b")
KEY_METRICS = ["revenue", "orders", "aov", "units_per_order", "avg_unit_price",
               "cancellation_rate", "customers"]
OVERVIEW_METRICS = ["revenue", "orders", "aov", "customers", "cancellation_rate", "gross_margin"]
DRIVER_KINDS = ("driver", "drill", "segment", "sql", "seasonality", "unusual", "metric",
                "signal", "log")
HEADINGS_AR = {"**Main drivers**": "**أهم الأسباب**", "**Caveats**": "**ملاحظات**"}



def _plain(rows):
    """Signal rows as plain JSON values: numbers as floats (PostgreSQL through
    the MCP tools gives them as text or Decimal), dates as text."""

    out = []
    for row in rows or []:
        item = {}
        for key, value in row.items():
            if key in ("value", "n") and value is not None:
                try:
                    item[key] = float(value)
                except (TypeError, ValueError):
                    item[key] = None
            elif isinstance(value, (int, float, str)) or value is None:
                item[key] = value
            else:
                try:
                    item[key] = float(value)
                except (TypeError, ValueError):
                    item[key] = str(value)
        out.append(item)
    return out

class AnalystTeam:
    def __init__(self, engine, chat=None, today=None, sql_agent=None, max_drill=2,
                 sql_checks=1, tables=(), translate=None, catalog=None):
        """``chat(messages) -> str``: the analyst model (None: rules and
        templates only). ``sql_agent(question) -> {"content", "result"}``:
        the DBChat SQL agent, for the lead analyst's extra check.
        ``translate(question) -> english``: for Arabic questions.
        ``catalog``: a dict reused across questions (dimension values)."""

        self.engine = engine
        self.model = engine.model
        self.chat = chat
        self.today = today or date.today()
        self.sql_agent = sql_agent
        self.max_drill = max_drill
        self.sql_checks = sql_checks
        self.tables = list(tables)
        self.translate = translate
        self.catalog = catalog if catalog is not None else {}
        self._queries = []
        engine.on_query = self._queries.append

    # ------------------------------------------------------------ helpers

    def _flush(self):
        while self._queries:
            yield {"type": "query", **self._queries.pop(0)}

    def _values(self):
        if not self.catalog:
            for dim in self.model["dimensions"]:
                try:
                    self.catalog[dim] = self.engine.values(dim)
                except EngineError:
                    self.catalog[dim] = []
        return self.catalog

    def _canonical(self, dim, value):
        for known in self.catalog.get(dim) or []:
            if str(known).lower() == str(value).lower().replace(" ", "_") or \
                    str(known).lower() == str(value).lower():
                return known
        return None

    # ------------------------------------------------------------ run

    def run(self, question, previous=None, force=False):
        started = time.monotonic()
        try:
            yield from self._run(question, previous, force, started)
        except EngineError as exc:
            yield from self._flush()
            yield {"type": "error", "message": f"A query failed: {exc}"}

    def _run(self, question, previous, force, started):
        language = "Arabic" if ARABIC.search(question) else "English"
        english = question
        if language == "Arabic" and self.translate:
            yield {"type": "agent", "agent": "Translator", "text": "Reading the Arabic question"}
            try:
                english = self.translate(question) or question
            except Exception as exc:   # translation is a help, not a requirement
                yield {"type": "agent", "agent": "Translator",
                       "text": f"Could not translate ({exc}); using the question as it is"}
            else:
                yield {"type": "agent", "agent": "Translator", "text": f"English: {english}"}

        yield {"type": "agent", "agent": "Planner", "text": "Reading the question"}
        first, last = self.engine.data_range()
        self._values()
        yield from self._flush()
        plan = self._plan(english, previous, force, (first, last))
        yield {"type": "agent", "agent": "Planner", "text": self._plan_text(plan)}
        if plan["intent"] == "lookup" and not force:
            yield {"type": "handoff"}
            return

        investigate = {"explain_change": self._explain, "compare": self._explain,
                       "trend": self._trend, "overview": self._overview,
                       "breakdown": self._breakdown}[plan["intent"]]
        state = {"findings": [], "charts": [], "headline": [], "notes": list(plan["notes"])}
        for event in investigate(plan, state):
            yield from self._flush()
            yield event
        yield from self._flush()

        findings = state["findings"]
        facts = self._facts(findings, state["headline"])
        yield {"type": "agent", "agent": "Writer", "text": "Explaining the findings"}
        reply, review = self._write(question, findings, facts, language)
        yield {"type": "agent", "agent": "Critic", "text": review}

        markdown = report.compose(self.model, plan, findings, reply, state["headline"])
        if language == "Arabic":
            for english_heading, arabic_heading in HEADINGS_AR.items():
                markdown = markdown.replace(english_heading, arabic_heading)
        answer = {"kind": "analysis", "markdown": markdown, "plan": self._plan_json(plan),
                  "findings": findings, "charts": state["charts"],
                  "next_questions": reply.get("next_questions") or self._next(plan, findings),
                  "notes": state["notes"], "review": review, "queries": self.engine.queries,
                  "ms": int((time.monotonic() - started) * 1000)}
        yield {"type": "done", "answer": answer}

    # ------------------------------------------------------------ planner

    def _plan(self, question, previous, force, data_range):
        first, last = data_range
        anchor = min(self.today, last + timedelta(days=1))
        current, baseline = periods.find(question, anchor, last)
        notes = []
        if current is not None and current.end < first:
            notes.append(f"There is no data for {current.text()}; the data starts on {first}.")
            current = baseline = None
        has_two = baseline is not None
        intent = agents.intent_from_text(question, has_two)
        metric = agents.metric_from_text(question, self.model)
        direction = agents.direction_from_text(question)
        dimension = agents.dimension_from_text(question, self.model)
        filters = agents.filters_from_text(question, self.catalog)
        if dimension in filters:
            filters.pop(dimension)
        follow = bool(previous) and bool(FOLLOW_UP.search(question.lower()))
        used_model = False

        if self.chat and (intent is None or metric is None):
            try:
                raw = agents.plan_with_model(self.chat, question, self.model, self.catalog,
                                             anchor, data_range,
                                             previous if follow or not intent else None)
                used_model = True
            except agents.AgentError as exc:
                raw = {}
                notes.append(f"The planner model failed ({exc}); the rules decided.")
            if intent is None and raw.get("intent") in agents.INTENTS:
                intent = raw["intent"]
            if metric is None and raw.get("metric") in semantic.metric_names(self.model):
                metric = raw["metric"]
            if direction == "any" and raw.get("direction") in ("drop", "rise"):
                direction = raw["direction"]
            if dimension is None and raw.get("dimension") in self.model["dimensions"]:
                dimension = raw["dimension"]
            for dim, value in (raw.get("filters") or {}).items() if isinstance(
                    raw.get("filters"), dict) else []:
                known = self._canonical(dim, value) if dim in self.model["dimensions"] else None
                if known is not None and dim not in filters and dim != dimension:
                    filters[dim] = known
            if current is None:
                current = periods.clip(Period.from_dict(raw.get("current")), last)
                baseline = periods.clip(Period.from_dict(raw.get("baseline")), last) \
                    if current else None
                if current is not None and current.end < first:
                    current = baseline = None

        if follow:
            intent = intent or previous.get("intent")
            metric = metric or previous.get("metric")
            if current is None and previous.get("current"):
                current = Period.from_dict(previous["current"])
                baseline = Period.from_dict(previous.get("baseline"))
                notes.append("Same periods as the previous question.")
            for dim, value in (previous.get("filters") or {}).items():
                filters.setdefault(dim, value)
        if intent is None:
            if force or direction != "any":
                intent = "explain_change" if direction != "any" else "overview"
            else:
                intent = "lookup"
        if intent == "breakdown" and dimension is None:
            dimension = semantic.drivers(self.model)[0]
        metric = metric or next(iter(self.model["measures"]))
        return {"question": question, "intent": intent, "metric": metric,
                "direction": direction, "dimension": dimension, "filters": filters,
                "current": current, "baseline": baseline, "notes": notes,
                "used_model": used_model, "data_range": data_range}

    def _plan_text(self, plan):
        parts = [plan["intent"].replace("_", " "), semantic.label(self.model, plan["metric"])]
        if plan["current"]:
            parts.append(plan["current"].text()
                         + (f" vs {plan['baseline'].text()}" if plan["baseline"] else ""))
        else:
            parts.append("period: found in the data")
        if plan["filters"]:
            parts.append(", ".join(f"{k} = {v}" for k, v in plan["filters"].items()))
        if plan["dimension"] and plan["intent"] == "breakdown":
            parts.append(f"by {plan['dimension']}")
        return " · ".join(parts) + (" (model + rules)" if plan["used_model"] else " (rules)")

    @staticmethod
    def _plan_json(plan):
        out = {k: v for k, v in plan.items() if k not in ("current", "baseline", "data_range",
                                                          "notes")}
        out["current"] = plan["current"].to_dict() if plan["current"] else None
        out["baseline"] = plan["baseline"].to_dict() if plan["baseline"] else None
        return out

    # ------------------------------------------------------------ findings

    def _add(self, state, kind, title, summary, facts=(), strength=0.0, **extra):
        finding = {"id": f"F{len(state['findings']) + 1}", "kind": kind, "title": title,
                   "summary": summary, "facts": [f for f in facts if f], "strength": strength,
                   **extra}
        state["findings"].append(finding)
        return finding

    def _metrics_for(self, metric, pool):
        names = set(semantic.metric_names(self.model))
        out = [metric] + [m for m in pool if m != metric and m in names]
        return out

    def _comparison_table(self, comparison, limit=10):
        m = comparison["metric"]
        rows = []
        for row in comparison["rows"][:limit]:
            if comparison["kind"] == "ratio":
                rows.append([row["segment"], report.value(self.model, m, row["baseline"]),
                             report.value(self.model, m, row["current"]),
                             report.delta(self.model, m, row["delta"]),
                             report.share(row["weight"])])
            else:
                rows.append([row["segment"], report.value(self.model, m, row["baseline"]),
                             report.value(self.model, m, row["current"]),
                             report.delta(self.model, m, row["delta"]), report.pct(row["pct"]),
                             report.share(row["share_of_change"])])
        columns = (["Segment", "Before", "After", "Change", "Weight"]
                   if comparison["kind"] == "ratio"
                   else ["Segment", "Before", "After", "Change", "Change %", "Share of change"])
        return {"columns": columns, "rows": rows}

    def _chain(self, metric):
        factors = self.model.get("factors") or {}
        if factors.get("measure") == metric:
            return factors.get("chain")
        for name, spec in (self.model.get("ratios") or {}).items():
            if spec["num"] == metric:
                return [spec["den"], name]
        return None

    def _decompose(self, metric, cur_totals, base_totals):
        chain = self._chain(metric)
        if not chain:
            return None
        saved = self.model.get("factors")
        self.model["factors"] = {"measure": metric, "chain": chain}
        try:
            return self.engine.decompose(cur_totals, base_totals)
        finally:
            if saved is None:
                self.model.pop("factors", None)
            else:
                self.model["factors"] = saved

    def _detect(self, plan, state):
        """Find the period to explain when the question does not name one."""

        m, last = plan["metric"], plan["data_range"][1]
        q = plan["question"].lower()
        grain = "day" if re.search(r"\b(day|days|daily|yesterday)\b", q) else "week"
        direction = plan["direction"] if plan["direction"] != "any" else "any"
        changes = self.engine.find_changes(m, grain, lookback=60 if grain == "day" else 26,
                                           direction=direction, filters=plan["filters"])
        runs = changes["runs"]
        series = changes["series"]
        if series:
            state["charts"].append({
                "kind": "line", "title": f"{semantic.label(self.model, m)} by {changes['grain']}"
                                         ": actual vs expected",
                "x": [p["bucket"].isoformat() for p in series],
                "series": {"Actual": [p["actual"] for p in series],
                           "Expected": [round(p["expected"], 2) for p in series]}})
        if not runs:
            month_end = date(last.year, last.month, 1) - timedelta(days=1)
            current = periods.month(month_end.year, month_end.month)
            state["notes"].append(
                f"No unusual {'drop' if direction == 'drop' else 'change'} in "
                f"{semantic.label(self.model, m).lower()} in the recent data; "
                f"compared the last full month with the month before.")
            return current, periods.previous(current), None
        biggest = abs(runs[0]["gap"])
        candidates = [r for r in runs if abs(r["gap"]) >= 0.5 * biggest]
        run = max(candidates, key=lambda r: r["start"])
        current = Period(run["start"], run["end"])
        return current, periods.previous(current), run

    def _explain(self, plan, state):
        m = plan["metric"]
        model = self.model
        first = plan["data_range"][0]
        run = None
        yield {"type": "agent", "agent": "Investigator", "text": "Measuring the change"}
        # The user did not say what to compare with: the team chose.
        chosen = plan["baseline"] is None
        if plan["current"] is None:
            current, baseline, run = self._detect(plan, state)
            plan["current"], plan["baseline"] = current, baseline
            if run:
                yield {"type": "agent", "agent": "Investigator",
                       "text": f"Found an unusual period: {current.text()} "
                               f"({report.pct(run['gap_pct'])} against what was expected)"}
        current = plan["current"]
        baseline = plan["baseline"] or periods.previous(current)
        filters = plan["filters"]
        yoy = periods.year_before(current)
        cur_t = self.engine.totals(current, filters)
        yoy_t = self.engine.totals(yoy, filters) if yoy.start >= first else None
        scale = 1.0
        expected_fact = None
        if run and run.get("seasonal") and yoy_t and yoy_t.get(m):
            # A detected period is explained against what was expected: last
            # year's same weeks grown at this year's rate (seasons included).
            baseline, scale = yoy, run["expected"] / yoy_t[m]
            expected_fact = (
                f"In {current.text()} {semantic.label(model, m).lower()} was "
                f"{report.value(model, m, run['actual'])} against an expected "
                f"{report.value(model, m, run['expected'])} ({report.pct(run['gap_pct'])}), "
                f"based on the same weeks last year ({yoy.text()}) and this year's growth "
                f"({report.pct(scale - 1)}).")
            state["notes"].append(f"Segments are compared with {yoy.text()} grown by "
                                  f"{report.pct(scale - 1)}, the expected level.")
        base_t = yoy_t if baseline == yoy and yoy_t else self.engine.totals(baseline, filters)
        if chosen and not expected_fact and yoy_t and baseline != yoy and \
                plan["direction"] in ("drop", "rise"):
            # "Why did revenue drop since September?" against the months just
            # before can show a rise (Sep-Dec has the holidays, May-Aug not);
            # last year's same period is the fair comparison then.
            def against(totals):
                return (cur_t.get(m) or 0) - (totals.get(m) or 0)

            wanted = -1 if plan["direction"] == "drop" else 1
            if against(base_t) * wanted <= 0 < against(yoy_t) * wanted:
                verb = "rose" if wanted < 0 else "fell"
                change = report.pct(cur_t[m] / base_t[m] - 1) if base_t.get(m) else ""
                note = (f"Against {baseline.text()} {semantic.label(model, m).lower()} {verb}"
                        + (f" ({change})" if change else "")
                        + f", the opposite of the question (often the season); compared "
                          f"with the same period last year, {yoy.text()}, instead.")
                state["notes"].append(note)
                yield {"type": "agent", "agent": "Investigator", "text": note}
                baseline, base_t = yoy, yoy_t
        plan["baseline"] = baseline
        plan["baseline_scale"] = scale

        scope = (" (" + ", ".join(f"{k} {v}" for k, v in filters.items()) + ")") if filters else ""
        headline_facts = [expected_fact] if expected_fact else []
        headline_facts.append(report.totals_fact(model, m, cur_t, base_t, current, baseline))
        if yoy_t and baseline != yoy:
            headline_facts.append(report.totals_fact(model, m, cur_t, yoy_t, current, yoy))
        elif run and not expected_fact:
            headline_facts.append(
                f"In {current.text()} {semantic.label(model, m).lower()} was "
                f"{report.value(model, m, run['actual'])} against an expected "
                f"{report.value(model, m, run['expected'])} ({report.pct(run['gap_pct'])}), "
                f"based on the weeks just before.")
        moved = (cur_t.get(m) or 0) - (base_t.get(m) or 0) * scale
        if plan["direction"] == "drop" and moved > 0 or plan["direction"] == "rise" and moved < 0:
            headline_facts.append(f"Note: {semantic.label(model, m).lower()} did not "
                                  f"{'fall' if plan['direction'] == 'drop' else 'rise'} against "
                                  f"{baseline.text()}.")
        self._add(state, "headline", f"{semantic.label(model, m)}{scope}",
                  headline_facts[0], headline_facts, strength=1.0)
        columns = [(current.text(), cur_t), (baseline.text(), base_t)]
        if yoy_t and baseline != yoy:
            columns.append((yoy.text(), yoy_t))
        state["headline"] = report.headline_table(model, self._metrics_for(m, KEY_METRICS),
                                                  columns)

        parts = self._decompose(m, cur_t, base_t)
        if parts:
            ranked = sorted(parts["parts"], key=lambda p: -abs(p["effect"]))
            top = ranked[0]
            self._add(state, "decomposition", "How the change splits",
                      f"The biggest part came from {semantic.label(model, top['factor']).lower()} "
                      f"({report.pct(top['pct'])}).",
                      report.decomposition_facts(model, parts),
                      strength=abs(top["effect"]) / max(abs(parts["delta"]), 1e-9) * 0.5,
                      parts=parts)

        if yoy_t and baseline != yoy:
            prior = periods.year_before(baseline)
            if prior.start >= first:
                prior_t = self.engine.totals(prior, filters)
                last_year = None
                if prior_t.get(m) and yoy_t.get(m) is not None:
                    last_year = yoy_t[m] / prior_t[m] - 1
                this_year = (cur_t.get(m) / base_t[m] - 1) if base_t.get(m) else None
                if last_year is not None and this_year is not None:
                    seasonal = this_year * last_year > 0 and abs(last_year) >= 0.5 * abs(this_year)
                    self._add(state, "seasonality", "Seasonality check",
                              (f"A year earlier the same periods changed by {report.pct(last_year)}"
                               f", so part of this is the usual season."
                               if seasonal else
                               f"A year earlier the same periods changed by "
                               f"{report.pct(last_year)}, so this is not the usual season."),
                              [f"Between the same periods a year earlier ({prior.text()} -> "
                               f"{yoy.text()}) {semantic.label(model, m).lower()} changed by "
                               f"{report.pct(last_year)}; this year by {report.pct(this_year)}."],
                              strength=0.6 if seasonal else 0.1)

        dims = [d for d in semantic.drivers(model) if d not in filters]
        yield {"type": "agent", "agent": "Investigator",
               "text": f"Checking {len(dims)} possible drivers: " + ", ".join(dims)}
        comparisons = []
        for dim in dims:
            comparison = self.engine.compare(dim, m, current, baseline, filters, scale)
            comparisons.append(comparison)
        comparisons.sort(key=lambda c: -c["score"])
        by_dim = {}
        for comparison in comparisons:
            rows = comparison["rows"]
            if not rows:
                continue
            lead = rows[0]
            dim_label = semantic.label(model, comparison["dimension"])
            facts = report.driver_facts(model, comparison)
            summary = facts[0] if facts else f"No single {dim_label.lower()} stands out."
            finding = self._add(
                state, "driver", f"{dim_label}: {lead['segment']}", summary, facts,
                strength=comparison["score"], dimension=comparison["dimension"],
                segment=lead["segment"], table=self._comparison_table(comparison))
            by_dim[comparison["dimension"]] = (finding, comparison)
        if comparisons and comparisons[0]["rows"] and comparisons[0]["kind"] == "additive":
            top = comparisons[0]
            state["charts"].append({
                "kind": "bar", "title": f"Change in {semantic.label(model, m).lower()} by "
                                        f"{semantic.label(model, top['dimension']).lower()}",
                "data": [(r["segment"], round(r["delta"], 2)) for r in top["rows"][:12]]})
        yield {"type": "agent", "agent": "Investigator",
               "text": "Strongest signals: " + ", ".join(
                   f"{semantic.label(model, c['dimension'])} ({c['score']:.2f})"
                   for c in comparisons[:3])}
        yield from self._signals(state, current, baseline, filters)

        drills, sql_question = self._lead(plan, state, comparisons)
        if drills:
            yield {"type": "agent", "agent": "Lead analyst",
                   "text": "Digging into " + "; ".join(f"{v} by {b}" for _, v, b in drills)}
        for dim, value, by in drills:
            inner = dict(filters, **{dim: value})
            comparison = self.engine.compare(by, m, current, baseline, inner, scale)
            seg_cur = self.engine.totals(current, inner)
            seg_base = self.engine.totals(baseline, inner)
            seg_parts = self._decompose(m, seg_cur, seg_base)
            facts = [report.totals_fact(model, m, seg_cur, seg_base, current, baseline)
                     .replace(semantic.label(model, m), f"{semantic.label(model, m)} in {value}",
                              1)]
            facts += report.decomposition_facts(model, seg_parts)[:4]
            inner_facts = report.driver_facts(model, comparison)
            spread = comparison["score"] < 0.35
            if spread:
                facts.append(f"Inside {value} the change is spread across "
                             f"{semantic.label(model, by).lower()} values, not concentrated in "
                             f"one.")
            facts += inner_facts
            title = f"Inside {value}: by {semantic.label(model, by).lower()}"
            summary = facts[len(facts) - len(inner_facts) - 1] if spread else (
                inner_facts[0] if inner_facts else facts[0])
            parent = by_dim.get(dim, (None, None))[0]
            parent_strength = parent["strength"] if parent else 0.5
            self._add(state, "drill", title, summary, facts, spread=spread,
                      strength=parent_strength * (0.4 if spread else 0.9),
                      dimension=by, segment=value, parent=parent["id"] if parent else None,
                      table=self._comparison_table(comparison))

        if sql_question and self.sql_agent and self.sql_checks > 0:
            yield {"type": "agent", "agent": "SQL agent", "text": sql_question}
            try:
                result = self.sql_agent(f"{sql_question} (Period: {current.start} to "
                                        f"{current.end}, compared with {baseline.start} to "
                                        f"{baseline.end}.)")
            except Exception as exc:
                result = {"content": "", "error": str(exc)}
            content = (result.get("content") or "").strip()
            if content:
                content = re.sub(r"```.*?```", "", content, flags=re.DOTALL).strip()
                facts = [line.strip(" -*|") for line in content.splitlines()
                         if line.strip(" -*|")][:12]
                self._add(state, "sql", f"Extra check: {sql_question}", facts[0] if facts else
                          content[:200], facts, strength=0.4,
                          table=result.get("table"))
                yield {"type": "agent", "agent": "SQL agent", "text": "Answered"}
            else:
                yield {"type": "agent", "agent": "SQL agent",
                       "text": f"No answer ({result.get('error') or 'empty'})"}

    def _signals(self, state, current, baseline, filters):
        """The service data (tickets, payments, deliveries, reviews, NPS,
        competitors, the business log) over the same periods: what changed."""

        specs = self.model.get("signals") or []
        if not specs:
            return
        yield {"type": "agent", "agent": "Investigator",
               "text": "Checking the service data: " + ", ".join(
                   s.get("label", s["name"]).lower() for s in specs[:6])
                       + (", ..." if len(specs) > 6 else "")}
        found, skipped = [], []
        for spec in specs:
            try:
                now = self.engine.signal(spec, current, filters)
                if now is None:
                    continue
                before = self.engine.signal(spec, baseline, filters) \
                    if spec.get("kind", "change") == "change" else []
            except EngineError:
                skipped.append(spec.get("label", spec["name"]))
                continue
            facts = report.signal_facts(spec, now, before, current, baseline)
            if not facts:
                continue
            kind = "log" if spec.get("kind") == "log" else "signal"
            self._add(state, kind, spec.get("label", spec["name"]), facts[0], facts,
                      strength=0.55 if kind == "log" else 0.5, signal=spec["name"],
                      rows=_plain(now), before=_plain(before))
            found.append(spec.get("label", spec["name"]))
        if skipped:
            state["notes"].append("Service data not available: " + ", ".join(skipped) + ".")
        yield {"type": "agent", "agent": "Investigator",
               "text": ("Service data that moved: " + ", ".join(found)) if found
               else "Nothing unusual in the service data"}

    def _lead(self, plan, state, comparisons):
        """Drill-downs and an optional SQL question: from the lead analyst
        model when it gives valid ones, else the default."""

        valid, sql_question = [], ""
        if self.chat and comparisons:
            summary = "Findings:\n" + "\n".join(
                f"{f['id']} [{f['kind']}] {f['title']}: {f['summary']}"
                for f in state["findings"][:30])
            summary += "\n\nSegments by dimension (most changed first):\n" + "\n".join(
                f"- {c['dimension']}: " + ", ".join(r["segment"] for r in c["rows"][:4])
                for c in comparisons[:5])
            try:
                reply = agents.lead_with_model(self.chat, plan["question"], self.model, summary,
                                               self.max_drill, self.tables)
            except agents.AgentError as exc:
                reply = {}
                state["notes"].append(f"The lead analyst model failed ({exc}); "
                                      "default drill-downs were used.")
            for item in reply.get("drilldowns") or []:
                if not isinstance(item, dict):
                    continue
                dim, by = item.get("dimension"), item.get("by")
                if dim not in self.model["dimensions"] or by not in self.model["dimensions"] \
                        or dim == by or dim in plan["filters"] or by in plan["filters"]:
                    continue
                value = self._canonical(dim, item.get("value"))
                if value is None or (dim, value, by) in valid:
                    continue
                valid.append((dim, value, by))
            ranked = [h.get("finding") for h in reply.get("hypotheses") or []
                      if isinstance(h, dict)]
            for finding in state["findings"]:
                if finding["id"] in ranked:
                    finding["strength"] += 0.3 * (len(ranked) - ranked.index(finding["id"]))
            if isinstance(reply.get("sql_check"), str):
                sql_question = reply["sql_check"].strip()
        if not valid:
            valid = self._default_drills(plan, comparisons)
        return valid[: self.max_drill], sql_question

    def _default_drills(self, plan, comparisons):
        drills = []
        strong = [c for c in comparisons if c["score"] >= 0.3 and c["rows"]
                  and c["kind"] == "additive"]
        for comparison in strong[: self.max_drill]:
            dim, value = comparison["dimension"], comparison["rows"][0]["segment"]
            if dim == "category" and "product" in self.model["dimensions"]:
                by = "product"
            else:
                others = [c["dimension"] for c in comparisons
                          if c["dimension"] not in (dim, "product", "city")]
                if not others:
                    continue
                by = others[0]
            drills.append((dim, value, by))
        return drills

    def _trend(self, plan, state):
        m = plan["metric"]
        model = self.model
        first, last = plan["data_range"]
        current = plan["current"]
        if current is None:
            start = periods.shift_months(date(last.year, last.month, 1), -12)
            current = Period(max(first, start), last)
            plan["current"] = current
        grain = "month" if current.days > 120 else ("week" if current.days > 21 else "day")
        yield {"type": "agent", "agent": "Investigator",
               "text": f"Building the {grain}ly trend of {semantic.label(model, m).lower()}"}
        grain, rows = self.engine.series(current, grain, plan["filters"])
        full = [(d, v) for d, v in rows if self._complete(d, grain, last)]
        if len(full) < 2:
            self._add(state, "headline", semantic.label(model, m),
                      "Not enough data for a trend in this period.", strength=1.0)
            return
        values = [(d, v.get(m) or 0.0) for d, v in full]
        start_v, end_v = values[0][1], values[-1][1]
        best = max(values, key=lambda x: x[1])
        worst = min(values, key=lambda x: x[1])
        label = semantic.label(model, m)

        def name(day):
            return periods.describe(day, self._bucket_end(day, grain))

        facts = [f"{label} went from {report.value(model, m, start_v)} in {name(values[0][0])} "
                 f"to {report.value(model, m, end_v)} in {name(values[-1][0])} "
                 f"({report.pct(end_v / start_v - 1 if start_v else None)}).",
                 f"Highest: {name(best[0])} with {report.value(model, m, best[1])}; lowest: "
                 f"{name(worst[0])} with {report.value(model, m, worst[1])}."]
        if not self.engine.is_ratio(m):
            average = sum(v for _, v in values) / len(values)
            facts.append(f"Average per {grain}: {report.value(model, m, average)}.")
        self._add(state, "headline", f"{label} trend", facts[0], facts, strength=1.0)
        state["charts"].append({"kind": "line", "title": f"{label} by {grain}",
                                "x": [d.isoformat() for d, _ in values],
                                "series": {label: [v for _, v in values]}})
        recent = Period(values[-min(3, len(values))][0], self._bucket_end(values[-1][0], grain))
        yoy = periods.year_before(recent)
        if yoy.start >= first:
            cur_t, yoy_t = self.engine.totals(recent, plan["filters"]), \
                self.engine.totals(yoy, plan["filters"])
            self._add(state, "yoy", "Against last year",
                      report.totals_fact(model, m, cur_t, yoy_t, recent, yoy),
                      [report.totals_fact(model, m, cur_t, yoy_t, recent, yoy)], strength=0.7)
            state["headline"] = report.headline_table(
                model, self._metrics_for(m, KEY_METRICS), [(recent.text(), cur_t),
                                                           (yoy.text(), yoy_t)])
            base = yoy
        else:
            base = periods.previous(recent)
        if self.engine.is_ratio(m) is False and grain != "day":
            yield {"type": "agent", "agent": "Investigator", "text": "Looking for unusual periods"}
            changes = self.engine.find_changes(m, "week" if grain == "month" else grain,
                                               end=current.end,
                                               lookback=max(8, current.days // 7),
                                               direction="any", filters=plan["filters"])
            runs = [r for r in changes["runs"] if r["start"] >= current.start][:3]
            if runs:
                facts = [f"{periods.describe(r['start'], r['end'])}: "
                         f"{report.value(model, m, r['actual'])} against an expected "
                         f"{report.value(model, m, r['expected'])} ({report.pct(r['gap_pct'])})."
                         for r in runs]
                self._add(state, "unusual", "Unusual periods", facts[0], facts, strength=0.8)
        yield {"type": "agent", "agent": "Investigator",
               "text": f"What grew and what shrank: {recent.text()} vs {base.text()}"}
        comparisons = [self.engine.compare(d, m, recent, base, plan["filters"])
                       for d in semantic.drivers(model) if d not in plan["filters"]]
        comparisons.sort(key=lambda c: -c["score"])
        for comparison in comparisons[:3]:
            if not comparison["rows"]:
                continue
            facts = report.driver_facts(model, comparison)
            dim_label = semantic.label(model, comparison["dimension"])
            self._add(state, "driver", f"{dim_label}: {comparison['rows'][0]['segment']}",
                      facts[0] if facts else f"No single {dim_label.lower()} stands out.", facts,
                      strength=comparison["score"] * 0.6, dimension=comparison["dimension"],
                      segment=comparison["rows"][0]["segment"],
                      table=self._comparison_table(comparison))

    def _overview(self, plan, state):
        model = self.model
        first, last = plan["data_range"]
        current = plan["current"]
        if current is None:
            month_end = date(last.year, last.month, 1) - timedelta(days=1)
            current = periods.month(month_end.year, month_end.month)
            plan["current"] = current
        baseline = plan["baseline"] or periods.previous(current)
        plan["baseline"] = baseline
        yoy = periods.year_before(current)
        yield {"type": "agent", "agent": "Investigator",
               "text": f"Key measures for {current.text()} vs {baseline.text()}"}
        cur_t = self.engine.totals(current, plan["filters"])
        base_t = self.engine.totals(baseline, plan["filters"])
        yoy_t = self.engine.totals(yoy, plan["filters"]) if yoy.start >= first else None
        metrics = self._metrics_for("revenue" if "revenue" in model["measures"] else plan["metric"],
                                    OVERVIEW_METRICS)
        columns = [(current.text(), cur_t), (baseline.text(), base_t)]
        if yoy_t:
            columns.append((yoy.text(), yoy_t))
        state["headline"] = report.headline_table(model, metrics, columns)
        head = metrics[0]
        facts = [report.totals_fact(model, head, cur_t, base_t, current, baseline)]
        if yoy_t:
            facts.append(report.totals_fact(model, head, cur_t, yoy_t, current, yoy))
        self._add(state, "headline", f"{semantic.label(model, head)} in {current.text()}",
                  facts[0], facts, strength=1.0)
        for metric in metrics[1:]:
            c, b = cur_t.get(metric), base_t.get(metric)
            if c is None or not b:
                continue
            moved = abs(c - b) if semantic.fmt_kind(model, metric) == "percent" else abs(c / b - 1)
            limit = 0.01 if semantic.fmt_kind(model, metric) == "percent" else 0.05
            if moved >= limit:
                fact = report.totals_fact(model, metric, cur_t, base_t, current, baseline)
                self._add(state, "metric", semantic.label(model, metric), fact, [fact],
                          strength=min(1.0, moved * 4))
        yield {"type": "agent", "agent": "Investigator", "text": "Biggest movers by segment"}
        comparisons = [self.engine.compare(d, head, current, baseline, plan["filters"])
                       for d in semantic.drivers(model) if d not in plan["filters"]]
        comparisons.sort(key=lambda c: -c["score"])
        for comparison in comparisons[:3]:
            if not comparison["rows"]:
                continue
            facts = report.driver_facts(model, comparison)
            dim_label = semantic.label(model, comparison["dimension"])
            self._add(state, "driver", f"{dim_label}: {comparison['rows'][0]['segment']}",
                      facts[0] if facts else f"No single {dim_label.lower()} stands out.", facts,
                      strength=comparison["score"] * 0.7, dimension=comparison["dimension"],
                      segment=comparison["rows"][0]["segment"],
                      table=self._comparison_table(comparison))
        yield {"type": "agent", "agent": "Investigator", "text": "Looking for unusual weeks"}
        changes = self.engine.find_changes(head, "week", lookback=12, direction="any",
                                           filters=plan["filters"])
        if changes["series"]:
            series = changes["series"]
            state["charts"].append({
                "kind": "line", "title": f"{semantic.label(model, head)} by week: actual vs "
                                         "expected",
                "x": [p["bucket"].isoformat() for p in series],
                "series": {"Actual": [p["actual"] for p in series],
                           "Expected": [round(p["expected"], 2) for p in series]}})
        runs = changes["runs"][:3]
        if runs:
            facts = [f"{periods.describe(r['start'], r['end'])}: "
                     f"{report.value(model, head, r['actual'])} against an expected "
                     f"{report.value(model, head, r['expected'])} ({report.pct(r['gap_pct'])})."
                     for r in runs]
            self._add(state, "unusual", "Unusual weeks", facts[0], facts, strength=0.8)
        # What customers say, compliance and cash over the same periods.
        yield from self._signals(state, current, baseline, plan["filters"])

    def _breakdown(self, plan, state):
        model = self.model
        m, dim = plan["metric"], plan["dimension"]
        first, last = plan["data_range"]
        current = plan["current"]
        if current is None:
            month_end = date(last.year, last.month, 1) - timedelta(days=1)
            start = periods.shift_months(date(month_end.year, month_end.month, 1), -2)
            current = Period(start, month_end)
            plan["current"] = current
        baseline = plan["baseline"] or periods.previous(current)
        plan["baseline"] = baseline
        label, dim_label = semantic.label(model, m), semantic.label(model, dim)
        yield {"type": "agent", "agent": "Investigator",
               "text": f"{label} by {dim_label.lower()}: {current.text()} vs {baseline.text()}"}
        comparison = self.engine.compare(dim, m, current, baseline, plan["filters"])
        cur_t = self.engine.totals(current, plan["filters"])
        base_t = self.engine.totals(baseline, plan["filters"])
        state["headline"] = report.headline_table(model, self._metrics_for(m, ["orders", "aov"]),
                                                  [(current.text(), cur_t),
                                                   (baseline.text(), base_t)])
        fact = report.totals_fact(model, m, cur_t, base_t, current, baseline)
        self._add(state, "headline", f"{label} by {dim_label.lower()}", fact, [fact],
                  strength=1.0, table=self._comparison_table(comparison, limit=30))
        rows = [r for r in comparison["rows"] if r.get("baseline")]
        if comparison["kind"] == "additive" and rows:
            largest = max(comparison["rows"], key=lambda r: r["current"] or 0)
            growth = [r for r in rows if r["pct"] is not None and r["baseline"] >=
                      0.02 * (comparison["baseline"] or 1)]
            facts = [f"Largest: {largest['segment']} with "
                     f"{report.value(model, m, largest['current'])} "
                     f"({report.share((largest['current'] or 0) / comparison['current'] if comparison['current'] else None)} "
                     f"of the total)."]
            if growth:
                best = max(growth, key=lambda r: r["pct"])
                worst = min(growth, key=lambda r: r["pct"])
                facts.append(f"Fastest growing: {best['segment']} ({report.pct(best['pct'])}, "
                             f"{report.delta(model, m, best['delta'])}).")
                facts.append(f"Weakest: {worst['segment']} ({report.pct(worst['pct'])}, "
                             f"{report.delta(model, m, worst['delta'])}).")
                self._add(state, "segment", f"{dim_label}: {worst['segment']}",
                          facts[-1], facts, strength=0.9, dimension=dim, segment=worst["segment"])
                self._add(state, "segment", f"{dim_label}: {best['segment']}", facts[1],
                          facts[:2], strength=0.8, dimension=dim, segment=best["segment"])
        state["charts"].append({
            "kind": "bar", "title": f"{label} by {dim_label.lower()}, {current.text()}",
            "data": [(r["segment"], round(r["current"] or 0, 2))
                     for r in comparison["rows"][:15]]})

    @staticmethod
    def _bucket_end(day, grain):
        if grain == "day":
            return day
        if grain == "week":
            return day + timedelta(days=6)
        if grain == "year":
            return date(day.year, 12, 31)
        return periods.month(day.year, day.month).end

    def _complete(self, day, grain, last):
        return self._bucket_end(day, grain) <= last

    # ------------------------------------------------------------ writer + critic

    def _facts(self, findings, headline):
        facts = []
        for finding in findings:
            facts.append(finding["summary"])
            facts.extend(finding["facts"])
        for row in headline[1:] if headline else []:
            facts.append(" ".join(str(c) for c in row))
        return facts

    def _facts_text(self, findings, headline):
        lines = ["Findings (strongest first within each kind):"]
        for finding in sorted(findings, key=lambda f: -f["strength"]):
            lines.append(f"{finding['id']} [{finding['kind']}] {finding['title']} "
                         f"(strength {finding['strength']:.2f}):")
            lines.extend(f"  - {fact}" for fact in (finding["facts"] or [finding["summary"]]))
        if headline:
            lines.append("Measures table:")
            lines.extend("  " + " | ".join(str(c) for c in row) for row in headline)
        return "\n".join(lines)

    def _write(self, question, findings, facts, language):
        ids = {f["id"] for f in findings}
        plain = report.fallback(None, findings)
        if not self.chat:
            return plain, "Plain report (no analyst model)"
        text = self._facts_text(findings, None)
        try:
            draft = agents.clean_writer(agents.write_with_model(self.chat, question, text,
                                                                language))
        except agents.AgentError as exc:
            return plain, f"The writer model failed ({exc}); plain report used"
        problems = critic.review(draft, facts, ids)
        rewrites = 0
        if problems:
            rewrites = 1
            try:
                draft = agents.clean_writer(agents.write_with_model(
                    self.chat, question, text, language, feedback=problems, draft=draft))
            except agents.AgentError:
                pass
            problems = critic.review(draft, facts, ids)
        draft, removed = critic.strip_unsupported(draft, facts)
        # A drill-down that found no concentration supports its parent; it is
        # not a driver of its own.
        # The headline and the split are shown on their own, so only
        # segment-level findings count as drivers.
        drivers = {f["id"] for f in findings if f["kind"] in DRIVER_KINDS and not f.get("spread")}
        draft["drivers"] = [d for d in draft["drivers"] if d["finding"] in drivers]
        if not draft["drivers"]:
            draft["drivers"] = plain["drivers"]
        if not draft["answer"]:
            draft["answer"] = plain["answer"]
        verdict = "All numbers checked against the findings"
        if rewrites:
            verdict += " after one rewrite"
        if removed:
            verdict += f"; removed {removed} sentence(s) with numbers the data does not support"
        return draft, verdict

    def _next(self, plan, findings):
        m = semantic.label(self.model, plan["metric"]).lower()
        drivers = [f for f in findings if f["kind"] in ("driver", "drill") and f.get("segment")]
        out = []
        if drivers:
            top = max(drivers, key=lambda f: f["strength"])
            out.append(f"How has {m} in {top['segment']} developed over the last 12 months?")
        out.append(f"Show the {m} trend by month")
        return out
