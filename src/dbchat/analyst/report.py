"""Numbers to words: formatting, the facts the writer may use, the answer text.

Everything here is deterministic. The writer agent gets the facts as short
sentences with the numbers already formatted, so the critic can check every
number in its reply against them; ``fallback()`` writes a plain answer from
the findings when no model answer is usable.
"""

import math

from src.dbchat.analyst import semantic


def money(value, currency="$"):
    if value is None:
        return "n/a"
    sign = "-" if value < 0 else ""
    value = abs(value)
    if value >= 1000:
        return f"{sign}{currency}{value:,.0f}"
    return f"{sign}{currency}{value:,.2f}"


def value(model, metric, number):
    if number is None or (isinstance(number, float) and math.isnan(number)):
        return "n/a"
    kind = semantic.fmt_kind(model, metric)
    if kind == "money":
        return money(number, model.get("currency", "$"))
    if kind == "percent":
        return f"{number * 100:.1f}%"
    if kind == "count":
        return f"{number:,.0f}"
    return f"{number:,.2f}"


def delta(model, metric, number):
    """A change in a metric's own unit, with its sign."""

    if number is None:
        return "n/a"
    kind = semantic.fmt_kind(model, metric)
    if kind == "percent":
        return f"{number * 100:+.1f} points"
    text = value(model, metric, abs(number))
    return ("+" if number >= 0 else "-") + text


def pct(number):
    return "n/a" if number is None else f"{number * 100:+.1f}%"


def share(number):
    return "n/a" if number is None else f"{number * 100:.0f}%"


def change_word(number):
    if number is None or abs(number) < 1e-12:
        return "was unchanged"
    return "rose" if number > 0 else "fell"


# ---------------------------------------------------------------- facts

def totals_fact(model, metric, current, baseline, cur_period, base_period):
    c, b = current.get(metric), baseline.get(metric)
    d = None if c is None or b is None else c - b
    p = None if not b or c is None else c / b - 1
    name = semantic.label(model, metric)
    return (f"{name} {change_word(d)} from {value(model, metric, b)} in {base_period.text()} "
            f"to {value(model, metric, c)} in {cur_period.text()} "
            f"({delta(model, metric, d)}, {pct(p)}).")


def driver_facts(model, comparison, top=3):
    """Short sentences about the segments that moved the most."""

    metric, dim = comparison["metric"], comparison["dimension"]
    dim_label = semantic.label(model, dim)
    facts = []
    total = comparison["delta"]
    expected = comparison.get("baseline_scale", 1.0) != 1.0
    for row in comparison["rows"][:top]:
        if comparison["kind"] == "ratio":
            if row["delta"] is None:
                continue
            facts.append(f"{dim_label} {row['segment']}: {semantic.label(model, metric)} "
                         f"{value(model, metric, row['baseline'])} -> "
                         f"{value(model, metric, row['current'])} "
                         f"({delta(model, metric, row['delta'])}).")
            continue
        if total and row["delta"] * total <= 0:
            break
        facts.append(_segment_fact(model, metric, dim_label, row, expected))
    if comparison["kind"] == "additive" and comparison["rows"]:
        # The segment that moved most against the overall change.
        against = min(comparison["rows"], key=lambda r: r["unexpected"] * (1 if total >= 0 else -1))
        if abs(against["unexpected"]) >= 0.3 and against not in comparison["rows"][:top]:
            facts.append("Against the trend: "
                         + _segment_fact(model, metric, dim_label, against, expected))
    return facts


def _segment_fact(model, metric, dim_label, row, expected=False):
    if expected:
        return (f"{dim_label} {row['segment']}: {value(model, metric, row['current'])} against "
                f"an expected {value(model, metric, row['baseline'])} "
                f"({delta(model, metric, row['delta'])}, {pct(row['pct'])}); "
                f"{share(row['share_of_change'])} of the gap, while it was "
                f"{share(row['base_share'])} of {semantic.label(model, metric).lower()} "
                f"a year earlier.")
    return (f"{dim_label} {row['segment']}: {value(model, metric, row['baseline'])} -> "
            f"{value(model, metric, row['current'])} ({delta(model, metric, row['delta'])}, "
            f"{pct(row['pct'])}); {share(row['share_of_change'])} of the total change, "
            f"while it was {share(row['base_share'])} of {semantic.label(model, metric).lower()} "
            f"before.")


def decomposition_facts(model, parts):
    if not parts:
        return []
    measure = parts["measure"]
    facts = []
    for part in parts["parts"]:
        facts.append(f"{semantic.label(model, part['factor'])}: "
                     f"{value(model, part['factor'], part['baseline'])} -> "
                     f"{value(model, part['factor'], part['current'])} ({pct(part['pct'])}), "
                     f"worth {delta(model, measure, part['effect'])} of "
                     f"{semantic.label(model, measure).lower()}.")
    return facts


# ---------------------------------------------------------------- answer

def compose(model, plan, findings, writer, headline_rows):
    """The answer in Markdown. ``writer``: the checked writer reply
    (``answer``, ``drivers``, ``caveats``, ``next_questions``)."""

    lines = []
    if writer.get("answer"):
        lines.append(writer["answer"].strip())
    if headline_rows:
        lines.append("")
        lines.append("| | " + " | ".join(h for h in headline_rows[0][1:]) + " |")
        lines.append("|---" * len(headline_rows[0]) + "|")
        for row in headline_rows[1:]:
            lines.append("| " + " | ".join(str(c) for c in row) + " |")
    by_id = {f["id"]: f for f in findings}
    drivers = [d for d in writer.get("drivers") or [] if d.get("finding") in by_id]
    if drivers:
        lines.append("")
        lines.append("**Main drivers**")
        for number, item in enumerate(drivers, 1):
            finding = by_id[item["finding"]]
            explanation = (item.get("explanation") or "").strip()
            lines.append(f"{number}. **{finding['title']}**: {finding['summary']}"
                         + (f"  \n   {explanation}" if explanation else ""))
    split = [f for f in findings if f.get("kind") == "decomposition" and f.get("parts")]
    if split:
        parts = split[0]["parts"]
        measure = parts["measure"]
        lines.append("")
        lines.append("**How the change splits**")
        for part in sorted(parts["parts"], key=lambda p: -abs(p["effect"])):
            lines.append(f"- {semantic.label(model, part['factor'])}: "
                         f"{value(model, part['factor'], part['baseline'])} → "
                         f"{value(model, part['factor'], part['current'])} "
                         f"({pct(part['pct'])}), worth {delta(model, measure, part['effect'])}")
    caveats = [c for c in writer.get("caveats") or [] if c.strip()]
    if caveats:
        lines.append("")
        lines.append("**Caveats**")
        lines.extend(f"- {c.strip()}" for c in caveats)
    return "\n".join(lines).strip()


def headline_table(model, metrics, columns):
    """Rows for the metrics table: ``columns`` = [(title, totals), ...]."""

    header = ["Measure"] + [title for title, _ in columns]
    if len(columns) >= 2:
        header.append("Change")
        if len(columns) >= 3:
            header.append(f"vs {columns[2][0]}")
    rows = [header]
    for metric in metrics:
        row = [semantic.label(model, metric)]
        row += [value(model, metric, totals.get(metric)) for _, totals in columns]
        if len(columns) >= 2:
            c, b = columns[0][1].get(metric), columns[1][1].get(metric)
            row.append(_change(model, metric, c, b))
            if len(columns) >= 3:
                row.append(_change(model, metric, c, columns[2][1].get(metric)))
        rows.append(row)
    return rows


def _change(model, metric, current, baseline):
    if current is None or baseline is None:
        return "n/a"
    if semantic.fmt_kind(model, metric) == "percent":
        return delta(model, metric, current - baseline)
    return pct(current / baseline - 1) if baseline else "n/a"


def fallback(plan, findings):
    """A plain writer reply from the findings alone (no model)."""

    lead = [f for f in findings if f.get("kind") == "headline"]
    answer = lead[0]["summary"] if lead else ""
    drivers = [f for f in findings if f.get("kind") in ("driver", "drill", "segment")]
    drivers.sort(key=lambda f: -f.get("strength", 0))
    return {"answer": answer,
            "drivers": [{"finding": f["id"], "explanation": ""} for f in drivers[:3]],
            "caveats": [], "next_questions": []}


# ------------------------------------------------------------ service signals

def _num_or_none(value):
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def signal_value(spec, value):
    kind = spec.get("format", "count")
    if kind == "percent":
        return f"{value * 100:.1f}%"
    if kind == "money":
        return f"{'-' if value < 0 else ''}${abs(value):,.0f}"
    if kind == "count":
        return f"{value:,.0f}"
    return f"{value:,.{spec.get('decimals', 1)}f}"


def _day_text(value):
    from datetime import date

    try:
        day = date.fromisoformat(str(value)[:10])
    except ValueError:
        return str(value)
    return f"{day.day} {day:%b %Y}"


def _segment(text):
    return str(text).replace("_", " ")


def signal_facts(spec, current_rows, baseline_rows, current, baseline, limit=3):
    """Facts for one service signal, most notable first (empty: nothing to say)."""

    kind = spec.get("kind", "change")
    if kind == "log":
        facts = []
        for row in current_rows:
            end = f" to {_day_text(row['ends_on'])}" if row.get("ends_on") else " (still in force)"
            facts.append(f"Business log, {row['kind']} ({_segment(row['area'])}): {row['segment']}, "
                         f"from {_day_text(row['starts_on'])}{end}. {row.get('details') or ''}"
                         .strip())
        return facts
    if kind == "quotes":
        quotes = [f'"{row["segment"]}" ({int(_num_or_none(row["value"]) or 0)})'
                  for row in current_rows if row.get("segment")][:limit]
        return [f"{spec['label']} in {current.text()}: " + "; ".join(quotes) + "."] if quotes \
            else []
    min_n = spec.get("min_n", 0)

    def n_of(row):
        n = _num_or_none(row.get("n"))
        return n if n is not None else (_num_or_none(row.get("value")) or 0)

    if kind == "level":
        rows = [r for r in current_rows if _num_or_none(r.get("value")) is not None
                and n_of(r) >= min_n]
        if "report_below" in spec:
            rows = [r for r in rows if float(r["value"]) <= spec["report_below"]]
        if "report_above" in spec:
            rows = [r for r in rows if float(r["value"]) >= spec["report_above"]]
        rows.sort(key=lambda r: float(r["value"]), reverse=spec.get("order") == "desc")
        rows = rows[:spec.get("limit", limit)]
        if not rows:
            return []
        when = (f" in the 30 days after {_day_text(current.end)}"
                if spec.get("window") == "next 30 days" else f" in {current.text()}")
        return [f"{spec['label']}{when}: " + ", ".join(
            f"{_segment(r['segment'])} {signal_value(spec, float(r['value']))}" for r in rows)
            + "."]
    base = {str(r["segment"]): r for r in baseline_rows or []}
    # Counts and money flows add up (a missing segment is zero); rates,
    # averages and balances do not.
    additive = spec.get("additive", spec.get("format", "count") == "count")
    out = []
    for row in current_rows:
        now = _num_or_none(row.get("value"))
        before_row = base.get(str(row["segment"]))
        before = _num_or_none(before_row.get("value")) if before_row else None
        if additive:
            now, before = now or 0.0, before or 0.0
            if max(now, before) < min_n:
                continue
        elif now is None or before is None or n_of(row) < min_n or n_of(before_row) < min_n:
            continue
        change = now - before
        if abs(change) < spec.get("min_change", 0):
            continue
        rel = change / before if before else None
        if before and before > 0 and abs(rel) < spec.get("min_rel", 0):
            continue
        out.append((abs(rel) if rel is not None else 10.0, row["segment"], now, before, change,
                    rel))
    for row in baseline_rows or []:        # gone completely in the current period
        if additive and str(row["segment"]) not in {
                str(r["segment"]) for r in current_rows}:
            before = _num_or_none(row.get("value")) or 0.0
            if before >= max(min_n, spec.get("min_change", 0)):
                out.append((1.0, row["segment"], 0.0, before, -before, -1.0))
    if not additive:
        # Rates, scores and balances: rank by the size of the move, not its ratio.
        out = [(abs(change), *rest) for _score, *rest in out
               for change in [rest[3]]]
    out.sort(key=lambda t: -t[0])
    facts, seen = [], set()
    what = spec.get("what")
    for _score, segment, now, before, change, rel in out:
        if (round(now, 6), round(before, 6)) in seen:
            continue                        # "all countries" when the question is one country
        seen.add((round(now, 6), round(before, 6)))
        if len(facts) >= limit:
            break
        kind = spec.get("format", "count")
        if kind == "percent":
            delta = f"{change * 100:+.1f} points"
        elif kind == "money" and not additive:
            delta = f"{'+' if change >= 0 else '-'}${abs(change):,.0f}"
        elif not additive:
            delta = f"{change:+,.{spec.get('decimals', 1)}f}{spec.get('delta_unit', '')}"
        elif rel is None:
            delta = "none before"
        else:
            delta = pct(rel)
        name = f"{what} {_segment(segment)}" if what else _segment(segment)
        facts.append(f"{spec['label']}, {name}: "
                     f"{signal_value(spec, now)} in {current.text()} vs "
                     f"{signal_value(spec, before)} in {baseline.text()} ({delta}).")
    return facts
