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
