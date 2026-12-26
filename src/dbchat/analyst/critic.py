"""The critic: every number the writer uses must come from the findings.

Small models invent or mis-round figures. The check is done in code: each
number in the writer's text must match a number in the facts it was given
(allowing for rounding), and every driver it names must be a real finding.
Sentences that still fail after one rewrite are removed.
"""

import re

NUMBER = re.compile(r"(?<![\w.])[-+−]?[$€£]?\s?\d[\d,]*(?:\.\d+)?\s?(?:%|k\b|K\b|m\b|M\b|"
                    r"million\b|thousand\b|points?\b)?")
ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩٫٬", "0123456789.,")
SENTENCE = re.compile(r"(?<=[.!?؟])\s+")


def _parse(token):
    text = token.strip().replace("−", "-").replace(" ", "")
    scale = 1.0
    lowered = text.lower()
    for suffix, factor in (("million", 1e6), ("thousand", 1e3), ("k", 1e3), ("m", 1e6)):
        if lowered.endswith(suffix):
            scale, text = factor, text[: -len(suffix)]
            break
    percent = text.endswith("%") or lowered.endswith("points") or lowered.endswith("point")
    text = re.sub(r"(points?|%)$", "", text, flags=re.IGNORECASE)
    text = text.lstrip("+$€£").replace(",", "")
    text = text.replace("-$", "-").replace("$", "")
    try:
        number = float(text) * scale
    except ValueError:
        return None
    return abs(number), percent


def numbers(text):
    text = (text or "").translate(ARABIC_DIGITS)
    out = []
    for match in NUMBER.finditer(text):
        parsed = _parse(match.group(0))
        if parsed is not None:
            out.append((match.group(0).strip(), *parsed))
    return out


def allowed(facts):
    values = set()
    for fact in facts:
        for _, number, _percent in numbers(fact):
            values.add(number)
    return values


def _ignorable(number, percent, token):
    if percent:
        return False
    if 1990 <= number <= 2100 and float(number).is_integer() and "," not in token:
        return True                     # a year
    return number <= 31 and float(number).is_integer() and "$" not in token


def supported(number, percent, values):
    for known in values:
        if percent:
            if abs(number - known) <= 0.6:          # 22% for 22.4%, 1.2 points for 1.17
                return True
        elif known == 0:
            if number == 0:
                return True
        elif abs(number - known) / abs(known) <= 0.015:
            return True                             # $45k for $45,210
    return False


def unsupported(text, facts):
    """The numbers in ``text`` that no fact supports."""

    values = allowed(facts)
    bad = []
    for token, number, percent in numbers(text):
        if _ignorable(number, percent, token):
            continue
        if not supported(number, percent, values):
            bad.append(token)
    return bad


def review(reply, facts, finding_ids):
    """Problems with a writer reply, as short sentences for its rewrite."""

    problems = []
    texts = [reply.get("answer") or ""]
    texts += [d.get("explanation") or "" for d in reply.get("drivers") or []]
    texts += list(reply.get("caveats") or [])
    bad = sorted({token for text in texts for token in unsupported(text, facts)})
    if bad:
        problems.append("These numbers are not in the facts: " + ", ".join(bad)
                        + ". Use only numbers from the facts, as written there.")
    unknown = [d.get("finding") for d in reply.get("drivers") or []
               if d.get("finding") not in finding_ids]
    if unknown:
        problems.append("Unknown finding ids: " + ", ".join(map(str, unknown))
                        + ". Use the ids in the findings list (F1, F2, ...).")
    if not (reply.get("answer") or "").strip():
        problems.append("The answer is empty.")
    return problems


def strip_unsupported(reply, facts):
    """Remove the sentences whose numbers the facts do not support.
    Returns ``(reply, removed_count)``."""

    removed = 0

    def clean(text):
        nonlocal removed
        kept = []
        for sentence in SENTENCE.split(text or ""):
            if unsupported(sentence, facts):
                removed += 1
            else:
                kept.append(sentence)
        return " ".join(kept).strip()

    out = dict(reply)
    out["answer"] = clean(reply.get("answer"))
    out["drivers"] = [dict(d, explanation=clean(d.get("explanation")))
                      for d in reply.get("drivers") or []]
    out["caveats"] = [c for c in (clean(c) for c in reply.get("caveats") or []) if c]
    return out, removed
