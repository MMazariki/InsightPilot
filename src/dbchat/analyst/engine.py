"""The analysis engine: every number the analyst agents use comes from here.

Queries are built from the semantic model (``semantic.py``) and run through
the read-only MCP tool ``run_query``, so the guarantees of the DBChat server
(one SELECT, row cap, timeout) still hold. The agents only choose what to
compute.

    Engine(run_query, model, dialect, max_rows=200, on_query=None)

``run_query(sql, params, limit)`` returns the tool's JSON (``columns`` and
``rows``, or ``error``). ``on_query(record)`` is told about every query, for
the page's step list.
"""

import math
import re
import statistics
import time
from datetime import date, timedelta

from src.dbchat.analyst import semantic
from src.dbchat.analyst.periods import Period, year_before

GRAINS = ("day", "week", "month", "year")
NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class EngineError(RuntimeError):
    """A query failed; the message is safe to show."""


def _num(value):
    if value is None or value == "":
        return 0.0
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _day(value):
    return date.fromisoformat(str(value)[:10])


def safe_div(a, b):
    return a / b if b else None


def _log_mean(a, b):
    if a <= 0 or b <= 0:
        return None
    if math.isclose(a, b):
        return a
    return (a - b) / (math.log(a) - math.log(b))


class Engine:
    def __init__(self, run_query, model, dialect, max_rows=200, on_query=None):
        self.run_query = run_query
        self.model = semantic.validate(model)
        for name in list(model["measures"]) + list(model.get("ratios") or {}):
            if not NAME.match(name):
                raise semantic.ModelError(f"'{name}' is not a valid measure name "
                                          "(letters, digits and _ only).")
        self.dialect = (dialect or "").lower()
        self.max_rows = max_rows
        self.on_query = on_query
        self.queries = 0
        self._range = None

    # ------------------------------------------------------------ SQL parts

    def _date(self, param):
        return param if self.dialect == "sqlite" else f"CAST({param} AS DATE)"

    def _bucket(self, grain):
        e = self.model["date"]
        d = self.dialect
        if d == "sqlite":
            return {"day": f"date({e})",
                    "week": f"date({e}, '-' || ((CAST(strftime('%w', {e}) AS INTEGER) + 6) % 7)"
                            " || ' days')",
                    "month": f"strftime('%Y-%m-01', {e})",
                    "year": f"strftime('%Y-01-01', {e})"}[grain]
        if d in ("mysql", "mariadb"):
            return {"day": f"DATE_FORMAT({e}, '%Y-%m-%d')",
                    "week": f"DATE_FORMAT(DATE_SUB({e}, INTERVAL WEEKDAY({e}) DAY), '%Y-%m-%d')",
                    "month": f"DATE_FORMAT({e}, '%Y-%m-01')",
                    "year": f"DATE_FORMAT({e}, '%Y-01-01')"}[grain]
        if d == "mssql":
            return {"day": f"CONVERT(varchar(10), CAST({e} AS date), 23)",
                    "week": f"CONVERT(varchar(10), DATEADD(day, -((DATEPART(weekday, {e}) + "
                            f"@@DATEFIRST - 2) % 7), CAST({e} AS date)), 23)",
                    "month": f"CONVERT(varchar(10), DATEFROMPARTS(YEAR({e}), MONTH({e}), 1), 23)",
                    "year": f"CONVERT(varchar(10), DATEFROMPARTS(YEAR({e}), 1, 1), 23)"}[grain]
        if grain == "day":
            return f"to_char({e}, 'YYYY-MM-DD')"
        return f"to_char(date_trunc('{grain}', {e}), 'YYYY-MM-DD')"

    def _dimension(self, name):
        spec = self.model["dimensions"].get(name)
        if spec is None:
            raise EngineError(f"Unknown dimension '{name}'.")
        return spec["sql"].replace("{period_start}", self._date(":start"))

    def _measures(self):
        return ", ".join(f"{spec['sql']} AS {name}"
                         for name, spec in self.model["measures"].items())

    def _where(self, period, filters, params):
        params["start"] = period.start.isoformat()
        params["end_next"] = (period.end + timedelta(days=1)).isoformat()
        date_col = self.model["date"]
        parts = [f"{date_col} >= {self._date(':start')}",
                 f"{date_col} < {self._date(':end_next')}"]
        for i, (name, value) in enumerate(sorted((filters or {}).items())):
            params[f"f{i}"] = str(value)
            parts.append(f"{self._dimension(name)} = :f{i}")
        return " AND ".join(parts)

    def _run(self, sql, params, purpose):
        started = time.monotonic()
        result = self.run_query(sql, params, self.max_rows)
        ms = int((time.monotonic() - started) * 1000)
        self.queries += 1
        error = result.get("error") if isinstance(result, dict) else "No result"
        record = {"purpose": purpose, "sql": sql, "params": dict(params), "ms": ms,
                  "rows": 0 if error else len(result.get("rows") or []), "error": error or ""}
        if self.on_query:
            self.on_query(record)
        if error:
            raise EngineError(f"{purpose}: {error}")
        columns = [str(c).lower() for c in result.get("columns") or []]
        return [dict(zip(columns, row)) for row in result.get("rows") or []], \
            bool(result.get("truncated"))

    def signal(self, spec, period, filters=None):
        """Rows of one service signal (semantic model "signals") over
        ``period``: dicts with ``segment``, ``value`` and the other columns.
        None when the signal cannot apply the question's filters."""

        params = {"start": period.start.isoformat(),
                  "end_next": (period.end + timedelta(days=1)).isoformat(),
                  "log_from": (period.start - timedelta(days=270)).isoformat(),
                  "due_until": (period.end + timedelta(days=31)).isoformat()}
        conditions = []
        for i, (name, value) in enumerate(sorted((filters or {}).items())):
            condition = (spec.get("filters") or {}).get(name)
            if condition is None:
                if spec.get("any_filter"):
                    continue
                return None
            params[f"sf{i}"] = str(value)
            conditions.append(condition.replace("{value}", f":sf{i}"))
        sql = (spec["sql"].replace("{start}", self._date(":start"))
               .replace("{end_next}", self._date(":end_next"))
               .replace("{log_from}", self._date(":log_from"))
               .replace("{due_until}", self._date(":due_until"))
               .replace("{filters}", "".join(f" AND {c}" for c in conditions)))
        used = {k: v for k, v in params.items() if f":{k}" in sql}
        rows, _ = self._run(sql, used, f"Signal: {spec.get('label', spec['name'])}")
        return rows

    # ------------------------------------------------------------- metrics

    def metrics(self, row):
        """All measures and ratios of one result row, as floats (None for a
        ratio with a zero denominator)."""

        values = {name: _num(row.get(name)) for name in self.model["measures"]}
        for name, spec in (self.model.get("ratios") or {}).items():
            values[name] = safe_div(values[spec["num"]], values[spec["den"]])
        return values

    def is_ratio(self, metric):
        return metric in (self.model.get("ratios") or {})

    def check_metric(self, metric):
        if metric not in semantic.metric_names(self.model):
            raise EngineError(f"Unknown measure '{metric}'.")
        return metric

    # ------------------------------------------------------------- queries

    def data_range(self):
        if self._range is None:
            date_col = self.model["date"]
            rows, _ = self._run(f"SELECT MIN({date_col}) AS first_day, MAX({date_col}) AS "
                                f"last_day FROM {self.model['from']}", {}, "Data range")
            if not rows or rows[0].get("first_day") is None:
                raise EngineError("The data has no rows.")
            self._range = (_day(rows[0]["first_day"]), _day(rows[0]["last_day"]))
        return self._range

    def totals(self, period, filters=None):
        params = {}
        sql = (f"SELECT {self._measures()} FROM {self.model['from']} "
               f"WHERE {self._where(period, filters, params)}")
        rows, _ = self._run(sql, params, f"Totals {period.text()}")
        return self.metrics(rows[0] if rows else {})

    def breakdown(self, dimension, period, filters=None, order_by=None):
        """``{value: metrics}`` for one dimension in one period, largest first."""

        params = {}
        expr = self._dimension(dimension)
        first = order_by if order_by in self.model["measures"] else next(iter(self.model["measures"]))
        sql = (f"SELECT {expr} AS segment, {self._measures()} FROM {self.model['from']} "
               f"WHERE {self._where(period, filters, params)} GROUP BY {expr} "
               f"ORDER BY {self.model['measures'][first]['sql']} DESC")
        rows, truncated = self._run(sql, params, f"{semantic.label(self.model, dimension)}, "
                                                 f"{period.text()}")
        result = {}
        for row in rows:
            key = "(blank)" if row.get("segment") is None else str(row["segment"])
            result[key] = self.metrics(row)
        return result, truncated

    def values(self, dimension, limit=40):
        """The most common values of a dimension over all the data."""

        first, last = self.data_range()
        data, _ = self.breakdown(dimension, Period(first, last))
        return list(data)[:limit]

    def series(self, period, grain="week", filters=None, dimension=None):
        """``[(bucket_start, metrics)]`` (with ``dimension``: ``{segment:
        [(bucket_start, metrics)]}``). The grain gets coarser when the rows
        would not fit the row cap."""

        grain = self.fit_grain(period, grain, 1)
        params = {}
        bucket = self._bucket(grain)
        select = f"{bucket} AS bucket"
        group = bucket
        if dimension:
            expr = self._dimension(dimension)
            select += f", {expr} AS segment"
            group += f", {expr}"
        sql = (f"SELECT {select}, {self._measures()} FROM {self.model['from']} "
               f"WHERE {self._where(period, filters, params)} GROUP BY {group} ORDER BY 1")
        rows, _ = self._run(sql, params, f"Trend by {grain}, {period.text()}")
        if not dimension:
            return grain, [(_day(r["bucket"]), self.metrics(r)) for r in rows]
        out = {}
        for r in rows:
            out.setdefault(str(r.get("segment")), []).append((_day(r["bucket"]), self.metrics(r)))
        return grain, out

    def fit_grain(self, period, grain, segments):
        order = list(GRAINS)
        index = order.index(grain if grain in order else "week")
        while index < len(order) - 1:
            size = {"day": 1, "week": 7, "month": 30, "year": 365}[order[index]]
            if (period.days / size + 1) * segments <= self.max_rows:
                break
            index += 1
        return order[index]

    # ------------------------------------------------------------- analyses

    def compare(self, dimension, metric, current, baseline, filters=None, baseline_scale=1.0):
        """How each value of ``dimension`` contributed to the change in
        ``metric`` between ``baseline`` and ``current``.

        ``baseline_scale`` multiplies the baseline's additive measures: with
        last year as the baseline and this year's growth as the scale, the
        change is the gap to what was expected."""

        self.check_metric(metric)
        cur, cut1 = self.breakdown(dimension, current, filters)
        base, cut2 = self.breakdown(dimension, baseline, filters)
        if baseline_scale != 1.0:
            base = {k: self._scaled(v, baseline_scale) for k, v in base.items()}
        keys = list(dict.fromkeys(list(cur) + list(base)))
        if self.is_ratio(metric):
            return self._compare_ratio(dimension, metric, cur, base, keys, cut1 or cut2)
        total_cur = sum(cur.get(k, {}).get(metric) or 0 for k in keys)
        total_base = sum(base.get(k, {}).get(metric) or 0 for k in keys)
        delta = total_cur - total_base
        scale = max(abs(delta), 0.02 * abs(total_base), 1e-9)
        rows = []
        for key in keys:
            c = (cur.get(key) or {}).get(metric) or 0.0
            b = (base.get(key) or {}).get(metric) or 0.0
            share = safe_div(b, total_base) or 0.0
            d = c - b
            rows.append({"segment": key, "current": c, "baseline": b, "delta": d,
                         "pct": safe_div(d, b), "base_share": share,
                         "share_of_change": safe_div(d, delta) if delta else None,
                         "unexpected": (d - share * delta) / scale})
        direction = -1 if delta < 0 else 1
        rows.sort(key=lambda r: -direction * r["delta"])
        score = max((abs(r["unexpected"]) for r in rows), default=0.0)
        return {"dimension": dimension, "metric": metric, "kind": "additive",
                "current": total_cur, "baseline": total_base, "delta": delta,
                "pct": safe_div(delta, total_base), "rows": rows, "score": score,
                "truncated": cut1 or cut2, "baseline_scale": baseline_scale}

    def _scaled(self, metrics, factor):
        values = {name: (metrics.get(name) or 0.0) * factor for name in self.model["measures"]}
        for name, spec in (self.model.get("ratios") or {}).items():
            values[name] = safe_div(values[spec["num"]], values[spec["den"]])
        return values

    def _compare_ratio(self, dimension, metric, cur, base, keys, truncated):
        spec = self.model["ratios"][metric]
        den = spec["den"]
        cur_den = sum((cur.get(k) or {}).get(den) or 0 for k in keys)
        base_den = sum((base.get(k) or {}).get(den) or 0 for k in keys)
        num = spec["num"]
        total_cur = safe_div(sum((cur.get(k) or {}).get(num) or 0 for k in keys), cur_den)
        total_base = safe_div(sum((base.get(k) or {}).get(num) or 0 for k in keys), base_den)
        delta = (total_cur or 0) - (total_base or 0)
        rows = []
        for key in keys:
            c, b = cur.get(key) or {}, base.get(key) or {}
            w0 = safe_div(b.get(den) or 0, base_den) or 0.0
            w1 = safe_div(c.get(den) or 0, cur_den) or 0.0
            r0, r1 = b.get(metric), c.get(metric)
            rate = w0 * ((r1 or 0) - (r0 or 0)) if r0 is not None and r1 is not None else 0.0
            mix = (w1 - w0) * ((r1 if r1 is not None else r0) or 0)
            rows.append({"segment": key, "current": r1, "baseline": r0,
                         "delta": None if r0 is None or r1 is None else r1 - r0,
                         "weight": w0, "rate_effect": rate, "mix_effect": mix,
                         "share_of_change": safe_div(rate, delta) if delta else None})
        direction = -1 if delta < 0 else 1
        rows.sort(key=lambda r: -direction * r["rate_effect"])
        scale = max(abs(delta), 1e-9)
        score = max((abs(r["rate_effect"]) / scale for r in rows), default=0.0)
        return {"dimension": dimension, "metric": metric, "kind": "ratio",
                "current": total_cur, "baseline": total_base, "delta": delta,
                "pct": safe_div(delta, total_base), "rows": rows, "score": score,
                "truncated": truncated}

    def decompose(self, current_totals, baseline_totals):
        """Split the change of ``factors.measure`` over the factor chain
        (log-mean split: the parts add up to the change exactly)."""

        factors = self.model.get("factors") or {}
        measure, chain = factors.get("measure"), factors.get("chain") or []
        if not measure or not chain:
            return None
        r1, r0 = current_totals.get(measure) or 0, baseline_totals.get(measure) or 0
        weight = _log_mean(r1, r0)
        parts = []
        for name in chain:
            a, b = current_totals.get(name), baseline_totals.get(name)
            if weight is None or not a or not b or a <= 0 or b <= 0:
                return None
            parts.append({"factor": name, "current": a, "baseline": b,
                          "pct": a / b - 1, "effect": weight * math.log(a / b)})
        return {"measure": measure, "current": r1, "baseline": r0, "delta": r1 - r0,
                "parts": parts}

    def find_changes(self, metric, grain="week", end=None, lookback=26, direction="drop",
                     filters=None, threshold=None):
        """Unusual runs in a metric's recent history.

        Each bucket is compared with what was expected: the same bucket last
        year times the recent year-on-year growth (seasons, Black Friday), or
        without last year's data the median of the buckets just before; for
        days, the same weekday of the 4 weeks before. Returns ``{"grain", "series", "runs"}``; each run has
        ``start``, ``end``, ``actual``, ``expected``, ``gap``, ``gap_pct``."""

        self.check_metric(metric)
        first, last = self.data_range()
        end = min(end or last, last)
        size = {"day": 1, "week": 7, "month": 30}.get(grain, 7)
        window = 4 if grain == "day" else (13 if grain == "week" else 4)
        start = end - timedelta(days=size * (lookback + window + 1))
        seasonal = grain in ("week", "month")
        fetch_start = max(first, year_before(Period(start, end)).start if seasonal else start)
        grain, rows = self.series(Period(fetch_start, end), grain, filters)
        values = {day: (m.get(metric) or 0.0) for day, m in rows}
        buckets = sorted(values)
        if grain == "week":
            buckets = [b for b in buckets if b + timedelta(days=6) <= last]
        elif grain == "month":
            buckets = [b for b in buckets if _month_end(b) <= last]
        if threshold is None:
            threshold = {"day": 0.25, "week": 0.10, "month": 0.08}.get(grain, 0.10)
        analysed = []
        for i, b in enumerate(buckets):
            if b < start:
                continue
            if grain == "day":
                history = [values.get(b - timedelta(days=7 * k)) for k in range(1, 5)]
                history = [h for h in history if h is not None]
                expected = statistics.mean(history) if len(history) >= 2 else None
                used_last_year = False
            else:
                previous = buckets[max(0, i - window):i]
                expected = None
                if seasonal:
                    expected = self._seasonal_expectation(values, b, previous, grain)
                used_last_year = expected is not None
                if expected is None and len(previous) >= max(2, window // 2):
                    expected = statistics.median(values[x] for x in previous)
            if not expected:
                continue
            actual = values[b]
            analysed.append({"bucket": b, "actual": actual, "expected": expected,
                             "ratio": actual / expected, "seasonal": used_last_year})
        runs = []
        sign = -1 if direction == "drop" else 1

        def unusual(point):
            if direction == "any":
                return abs(point["ratio"] - 1) > threshold
            return sign * (point["ratio"] - 1) > threshold

        current = []
        for point in analysed + [None]:
            if point is not None and unusual(point) and (
                    not current or direction != "any"
                    or (point["ratio"] > 1) == (current[0]["ratio"] > 1)):
                current.append(point)
                continue
            if current:
                actual = sum(p["actual"] for p in current)
                expected = sum(p["expected"] for p in current)
                stop = current[-1]["bucket"]
                stop_day = (stop + timedelta(days=size - 1) if grain == "week" else
                            _month_end(stop) if grain == "month" else stop)
                runs.append({"start": current[0]["bucket"], "end": min(stop_day, last),
                             "buckets": len(current), "actual": actual, "expected": expected,
                             "gap": actual - expected, "gap_pct": actual / expected - 1,
                             "seasonal": all(p["seasonal"] for p in current)})
            current = [point] if point is not None and unusual(point) else []
        runs.sort(key=lambda r: (-abs(r["gap"]), -r["start"].toordinal()))
        return {"grain": grain, "series": analysed, "runs": runs[:5]}

    @staticmethod
    def _seasonal_expectation(values, bucket, previous, grain):
        """Last year's value for this bucket times this year's growth.

        Growth is the median of (bucket / same bucket last year) over the
        buckets just before, so seasons and Black Friday are expected, and a
        few unusual buckets in either year barely move it. None without last
        year's data."""

        def back(day):
            if grain == "week":
                return day - timedelta(days=364)
            try:
                return day.replace(year=day.year - 1)
            except ValueError:
                return day.replace(year=day.year - 1, day=28)

        then = values.get(back(bucket))
        if not then:
            return None
        ratios = [values[x] / values[back(x)] for x in previous
                  if values.get(back(x)) and values.get(x) is not None]
        if len(ratios) < max(2, len(previous) // 2):
            return None
        return then * statistics.median(ratios)


def _month_end(day):
    nxt = date(day.year + (day.month == 12), day.month % 12 + 1, 1)
    return nxt - timedelta(days=1)
