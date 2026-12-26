"""Periods: read the dates in a question in code, not by the model.

``find(question, today, data_end)`` returns ``(current, baseline)`` (either
may be None). The 7B models are unreliable with dates; these rules cover the
ways people name periods in business questions:

    yesterday, today, this/last week|month|quarter|year, year to date,
    last/past N days|weeks|months, March, March 2026, Q3 2025, H1 2026,
    2025, since March, March vs February, ... compared to last year,
    year over year, month over month

A period that runs past the last day with data is cut there, and its
baseline is the same days of the period before ("1-18 Dec" vs "1-18 Nov").
"""

import calendar
import re
from dataclasses import dataclass
from datetime import date, timedelta

MONTHS = {name.lower(): i for i, name in enumerate(calendar.month_name) if name}
MONTHS.update({name.lower(): i for i, name in enumerate(calendar.month_abbr) if name})
MONTHS["sept"] = 9
MONTH_RE = "|".join(sorted(MONTHS, key=len, reverse=True))


@dataclass(frozen=True)
class Period:
    start: date
    end: date
    label: str = ""

    @property
    def days(self):
        return (self.end - self.start).days + 1

    def to_dict(self):
        return {"start": self.start.isoformat(), "end": self.end.isoformat(),
                "label": self.text()}

    def text(self):
        return self.label or describe(self.start, self.end)

    @staticmethod
    def from_dict(value):
        if not isinstance(value, dict):
            return None
        try:
            start = date.fromisoformat(str(value["start"])[:10])
            end = date.fromisoformat(str(value["end"])[:10])
        except (KeyError, ValueError):
            return None
        if end < start:
            return None
        return Period(start, end, str(value.get("label") or ""))


def describe(start, end):
    """"November 2026", "Q3 2025", "2025", "1-18 Dec 2026", "3 Mar - 6 Apr 2025"."""

    last = calendar.monthrange(end.year, end.month)[1]
    if start.day == 1 and end.day == last:
        if start.year == end.year and start.month == end.month:
            return f"{calendar.month_name[start.month]} {start.year}"
        if start.year == end.year and start.month == 1 and end.month == 12:
            return str(start.year)
        if (start.year == end.year and start.month % 3 == 1
                and end.month == start.month + 2):
            return f"Q{(start.month - 1) // 3 + 1} {start.year}"
    if start == end:
        return f"{start.day} {calendar.month_abbr[start.month]} {start.year}"
    if start.year == end.year and start.month == end.month:
        return f"{start.day}-{end.day} {calendar.month_abbr[start.month]} {start.year}"
    if start.year == end.year:
        return (f"{start.day} {calendar.month_abbr[start.month]} - {end.day} "
                f"{calendar.month_abbr[end.month]} {end.year}")
    return (f"{start.day} {calendar.month_abbr[start.month]} {start.year} - {end.day} "
            f"{calendar.month_abbr[end.month]} {end.year}")


def month(year, number):
    return Period(date(year, number, 1),
                  date(year, number, calendar.monthrange(year, number)[1]))


def quarter(year, number):
    return Period(date(year, 3 * number - 2, 1),
                  month(year, 3 * number).end)


def year_period(year):
    return Period(date(year, 1, 1), date(year, 12, 31))


def shift_months(day, months):
    total = day.year * 12 + day.month - 1 + months
    year, number = divmod(total, 12)
    number += 1
    return date(year, number, min(day.day, calendar.monthrange(year, number)[1]))


def _is_month_aligned(period):
    return period.start.day == 1


def previous(period):
    """The period just before, of the same kind: the month before a month
    (same day numbers for a partial month), the quarter before a quarter,
    else the same number of days just before."""

    start, end = period.start, period.end
    if _is_month_aligned(period):
        months = (end.year - start.year) * 12 + end.month - start.month + 1
        full_end = calendar.monthrange(end.year, end.month)[1] == end.day
        new_start = shift_months(start, -months)
        if full_end:
            new_end = start - timedelta(days=1)
        else:
            new_end = shift_months(end, -months)
        return Period(new_start, new_end)
    return Period(start - timedelta(days=period.days), start - timedelta(days=1))


def year_before(period):
    def back(day):
        try:
            return day.replace(year=day.year - 1)
        except ValueError:            # 29 February
            return day.replace(year=day.year - 1, day=28)

    end = back(period.end)
    if period.end.month == 2 and period.end.day == calendar.monthrange(period.end.year, 2)[1]:
        end = date(end.year, 2, calendar.monthrange(end.year, 2)[1])
    return Period(back(period.start), end)


def clip(period, data_end):
    """Cut a period at the last day with data (None if it starts after it)."""

    if period is None or period.start > data_end:
        return None
    if period.end <= data_end:
        return period
    return Period(period.start, data_end)


def _latest_month(number, today):
    year = today.year if number <= today.month else today.year - 1
    return month(year, number)


def _mentions(text, today):
    """Every period named in ``text``, as ``(position, Period, kind)``."""

    found = []

    def add(match, period, kind="period"):
        found.append((match.start(), period, kind))

    for m in re.finditer(r"\byesterday\b", text):
        day = today - timedelta(days=1)
        add(m, Period(day, day, "yesterday"))
    for m in re.finditer(r"\btoday\b", text):
        add(m, Period(today, today, "today"))
    for m in re.finditer(r"\b(?:last|past|previous|the last|the past)\s+(\d{1,3})\s+"
                         r"(day|week|month)s?\b", text):
        n, unit = int(m.group(1)), m.group(2)
        end = today - timedelta(days=1)
        days = n * {"day": 1, "week": 7, "month": 30}[unit]
        if unit == "month":
            start = shift_months(today, -n)
        else:
            start = today - timedelta(days=days)
        add(m, Period(start, end, f"last {n} {unit}s"))
    for m in re.finditer(r"\b(this|last|previous|past)\s+(week|month|quarter|year)\b", text):
        which, unit = m.group(1), m.group(2)
        back = 0 if which == "this" else 1
        if unit == "week":
            monday = today - timedelta(days=today.weekday()) - timedelta(days=7 * back)
            add(m, Period(monday, monday + timedelta(days=6),
                          "this week" if back == 0 else "last week"))
        elif unit == "month":
            first = shift_months(today.replace(day=1), -back)
            add(m, month(first.year, first.month))
        elif unit == "quarter":
            q = (today.month - 1) // 3 + 1 - back
            year = today.year
            if q == 0:
                q, year = 4, year - 1
            add(m, quarter(year, q))
        else:
            add(m, year_period(today.year - back))
    for m in re.finditer(r"\b(?:year to date|ytd)\b", text):
        add(m, Period(date(today.year, 1, 1), today, f"{today.year} to date"))
    for m in re.finditer(r"\bq([1-4])\s*(?:of\s+)?(20\d\d)\b", text):
        add(m, quarter(int(m.group(2)), int(m.group(1))))
    for m in re.finditer(r"\b(20\d\d)\s*q([1-4])\b", text):
        add(m, quarter(int(m.group(1)), int(m.group(2))))
    ordinal = {"first": 1, "1st": 1, "second": 2, "2nd": 2, "third": 3, "3rd": 3,
               "fourth": 4, "4th": 4, "last": 4}
    for m in re.finditer(r"\b(first|1st|second|2nd|third|3rd|fourth|4th|last)\s+quarter\s+"
                         r"(?:of\s+)?(20\d\d)\b", text):
        add(m, quarter(int(m.group(2)), ordinal[m.group(1)]))
    for m in re.finditer(r"\b(first|1st|second|2nd)\s+half\s+(?:of\s+)?(20\d\d)\b", text):
        year, half = int(m.group(2)), ordinal[m.group(1)]
        add(m, Period(date(year, 1 if half == 1 else 7, 1),
                      date(year, 6, 30) if half == 1 else date(year, 12, 31), f"H{half} {year}"))
    for m in re.finditer(r"\bh([12])\s*(?:of\s+)?(20\d\d)\b", text):
        year, half = int(m.group(2)), int(m.group(1))
        add(m, Period(date(year, 1 if half == 1 else 7, 1),
                      date(year, 6, 30) if half == 1 else date(year, 12, 31), f"H{half} {year}"))
    for m in re.finditer(rf"\bsince\s+(?:the\s+start\s+of\s+)?({MONTH_RE})\.?(?:\s+(20\d\d))?\b",
                         text):
        number = MONTHS[m.group(1)]
        start = (month(int(m.group(2)), number) if m.group(2)
                 else _latest_month(number, today)).start
        add(m, Period(start, today, f"since {calendar.month_name[number]} {start.year}"),
            "since")
    taken = [(pos, pos + 30) for pos, _, kind in found if kind == "since"]
    # Day ranges: "9 and 22 november 2026", "9-22 nov", "november 9 to 22, 2026".
    day = r"(\d{1,2})(?:st|nd|rd|th)?"
    joiner = r"\s*(?:and|to|until|through|-|–)\s*"
    for pattern, order in ((rf"\b{day}{joiner}{day}\s+(?:of\s+)?({MONTH_RE})\.?"
                            rf"(?:,?\s+(20\d\d))?\b", (0, 1, 2, 3)),
                           (rf"\b({MONTH_RE})\.?\s+{day}{joiner}{day}(?:,?\s+(20\d\d))?\b",
                            (1, 2, 0, 3))):
        for m in re.finditer(pattern, text):
            groups = m.groups()
            first_day, last_day, name, year = (groups[i] for i in order)
            number = MONTHS[name]
            whole = month(int(year), number) if year else _latest_month(number, today)
            try:
                period = Period(whole.start.replace(day=int(first_day)),
                                whole.start.replace(day=int(last_day)))
            except ValueError:
                continue
            if any(a <= m.start() < b for a, b in taken):
                continue
            add(m, period, "range")
            taken.append((m.start(), m.end()))
    for m in re.finditer(rf"\b({MONTH_RE})\.?(?:\s+(?:of\s+)?(20\d\d))?\b", text):
        if any(a <= m.start() < b for a, b in taken):
            continue
        if m.group(1) in ("may",) and not m.group(2) and not re.search(
                r"\b(in|of|for|during|from|to|vs|versus|and|than|since)\s+may\b", text):
            continue                  # "may" the verb
        number = MONTHS[m.group(1)]
        add(m, month(int(m.group(2)), number) if m.group(2) else _latest_month(number, today))
    for m in re.finditer(r"(?<![\w-])(20\d\d)(?![\w-])", text):
        if any(a <= m.start() < b for a, b in taken):
            continue
        if re.search(rf"({MONTH_RE}|q[1-4]|h[12]|quarter|half)\.?(\s+of)?$",
                     text[:m.start()].rstrip()) \
                or re.match(r"\s*q[1-4]", text[m.end():]):
            continue
        add(m, year_period(int(m.group(1))))
    for m in re.finditer(r"\b(20\d\d-\d\d-\d\d)\s*(?:to|until|-|and|through)\s*(20\d\d-\d\d-\d\d)\b",
                         text):
        try:
            add(m, Period(date.fromisoformat(m.group(1)), date.fromisoformat(m.group(2))))
        except ValueError:
            pass
    found.sort(key=lambda item: item[0])
    unique, seen = [], set()
    for pos, period, kind in found:
        key = (period.start, period.end)
        if key not in seen:
            seen.add(key)
            unique.append((pos, period, kind))
    return unique


YOY = re.compile(r"\b(year over year|year-over-year|yoy|(?:the )?same (?:period|time|month|week|"
                 r"quarter|days?|dates|weeks) (?:last year|a year (?:earlier|before|ago)|"
                 r"(?:of|in) the previous year)|vs\.? last year|versus last year|"
                 r"compared (?:to|with) last year|than last year)\b")
MOM = re.compile(r"\b(month over month|month-over-month|mom|week over week|wow|"
                 r"previous period|prior period)\b")


def find(question, today, data_end=None):
    """``(current, baseline)`` named in the question (None when not named).

    ``today``: the real date (the demo's "today"); ``data_end``: the last day
    with data. Periods past ``data_end`` are cut there."""

    text = " " + question.lower() + " "
    yoy = bool(YOY.search(text))
    text_wo = YOY.sub(" ", text)
    mentions = _mentions(text_wo, today)
    current = baseline = None
    if len(mentions) >= 2:
        first, second = mentions[0][1], mentions[1][1]
        # The later period is the one being explained.
        current, baseline = (first, second) if first.start >= second.start else (second, first)
    elif mentions:
        current = mentions[0][1]
    if data_end is not None:
        current = clip(current, data_end)
        if baseline is not None and current is not None and baseline.end > data_end:
            baseline = clip(baseline, data_end)
    if current is not None and baseline is None and yoy:
        baseline = year_before(current)
    # Without a named baseline the caller compares with the previous period.
    if current is not None and baseline is not None and current.end != current.start \
            and data_end is not None and current.end == data_end:
        # A partial current period: compare the same days of the baseline.
        full = baseline
        length = current.days
        if _is_month_aligned(current) and _is_month_aligned(full):
            cut = shift_months(current.end, -_months_between(full.start, current.start))
            baseline = Period(full.start, min(full.end, cut))
        else:
            baseline = Period(full.start, min(full.end, full.start + timedelta(days=length - 1)))
    return current, baseline


def wants_yoy(question):
    return bool(YOY.search(" " + question.lower() + " "))


def _months_between(earlier, later):
    return (later.year - earlier.year) * 12 + later.month - earlier.month
