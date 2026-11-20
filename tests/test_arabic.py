"""Arabic questions are put into English before the pipeline (src/arabic.py)."""

import datetime as dt
import json

import pytest

from src import arabic as ar
from src.structured_agent import StructuredPlanningAgent


@pytest.fixture(autouse=True)
def empty_cache():
    ar._cache.clear()
    yield
    ar._cache.clear()


def prep(question):
    text = ar.normalize(question)
    text, notes = ar.hijri_to_gregorian_text(text)
    text, terms = ar.apply_glossary(text)
    return text, notes, terms


# ---------------------------------------------------------------- normalize

def test_detects_arabic_only_when_there_are_arabic_letters():
    assert ar.has_arabic("كم المبيعات")
    assert ar.has_arabic("Net Sales في الرياض")
    assert not ar.has_arabic("Net Sales in Riyadh 2025?")
    assert not ar.has_arabic("")


def test_normalize_digits_punctuation_letters_and_diacritics():
    assert ar.normalize("مبيعاتُ ٢٠٢٥؟") == "مبيعات 2025?"
    assert ar.normalize("۱۴۴۶") == "1446"
    assert ar.normalize("نسبة ٥٠٪، أعلى") == "نسبه 50%, اعلي"
    assert ar.normalize("المبيـــعات") == "المبيعات"
    assert ar.normalize("عام 2025م") == "عام 2025"


# ------------------------------------------------------------------- Hijri

def test_hijri_dates_convert():
    assert ar.hijri_to_date(1446, 9) == dt.date(2025, 3, 1)
    assert ar.hijri_to_date(1445, 9) == dt.date(2024, 3, 11)
    start, end = ar.hijri_year_range(1445)
    assert start.year == 2023 and end.year == 2024
    assert (end - start).days in (353, 354)


def test_ramadan_hijri_year_becomes_ramadan_gregorian_year():
    text, notes, _ = prep("كم صافي المبيعات في رمضان ١٤٤٦؟")
    assert "Ramadan 2025" in text and "1446" not in text
    assert notes == ["Ramadan 1446 AH as Ramadan 2025"]


def test_eid_al_fitr_hijri_year():
    text, notes, _ = prep("المبيعات في عيد الفطر 1445")
    assert "Eid al-Fitr 2024" in text
    assert notes


def test_hijri_year_and_other_months_become_date_ranges():
    text, notes, _ = prep("المبيعات في عام 1445 هـ")
    assert "from 2023-07-1" in text and "to 2024-07-0" in text
    assert "1445" not in text and notes
    text, notes, _ = prep("هامش الربح لشهر شوال 1446")
    assert "from 2025-03-3" in text and "to 2025-04-2" in text


def test_eid_al_adha_with_a_gregorian_year_becomes_its_days():
    text, notes, _ = prep("مبيعات عيد الأضحى 2024")
    assert "from 2024-06-1" in text and "to 2024-06-" in text


def test_gregorian_years_and_amounts_are_not_read_as_hijri():
    text, notes, _ = prep("المبيعات في عام 2025 فوق 1400 ريال")
    assert "2025" in text and "1400" in text and notes == []
    # "صفر" is zero unless a Hijri year follows.
    text, notes, _ = prep("الفروع التي مبيعاتها صفر")
    assert notes == []


# ---------------------------------------------------------------- glossary

def test_glossary_uses_model_names_and_longest_terms_first():
    text, _, terms = prep("صافي المبيعات وإجمالي الربح في الرياض")
    assert "Net Sales" in text and "Gross Profit" in text and "Riyadh" in text
    assert "sales" not in text.replace("Net Sales", "")
    assert terms == ["Net Sales", "Gross Profit", "Riyadh"]


def test_glossary_handles_attached_prefixes():
    assert prep("بالرياض والدمام وللفروع")[0] == "in Riyadh and Dammam and for stores"
    assert prep("وبالرياض")[0] == "and in Riyadh"
    assert prep("للرياض")[0] == "for Riyadh"


def test_madinah_is_not_the_word_city():
    text, _, _ = prep("المبيعات في المدينة المنورة حسب المدينة")
    assert "Madinah" in text and text.endswith("city")


def test_gulf_and_levantine_months_and_quarters():
    assert prep("مبيعات أغسطس")[0] == "sales August"
    assert prep("مبيعات تشرين الأول")[0] == "sales October"
    assert "Q1 2025" in prep("الربع الأول 2025")[0]


# ------------------------------------------------------------- translation

def fake_chat(*replies):
    calls = []
    queue = list(replies)

    def chat(model, messages):
        calls.append(messages)
        return queue.pop(0)
    return chat, calls


def test_fully_known_question_needs_no_model_call():
    chat, calls = fake_chat()
    english, notes = ar.to_english("صافي المبيعات بالرياض", chat, "m")
    assert english == "Net Sales in Riyadh" and calls == []


def test_translation_keeps_names_and_numbers():
    chat, calls = fake_chat('"Top 5 stores by Gross Profit last year"')
    english, _ = ar.to_english("أعطني أعلى ٥ فروع حسب إجمالي الربح في العام الماضي",
                               chat, "m")
    assert english == "Top 5 stores by Gross Profit last year"
    assert "Gross Profit" in calls[0][-1]["content"]
    assert "5" in calls[0][-1]["content"]


def test_a_lost_number_or_name_is_retried_then_rejected():
    chat, calls = fake_chat("Top stores by profit", "Top 5 stores by Gross Profit")
    english, _ = ar.to_english("أعلى ٥ فروع حسب إجمالي الربح يا ريت", chat, "m")
    assert english == "Top 5 stores by Gross Profit" and len(calls) == 2
    retry = calls[1][-1]["content"]
    assert "the number 5 is missing" in retry and '"Gross Profit"' in retry

    ar._cache.clear()           # the same question again, uncached
    chat, _ = fake_chat("Top stores", "Still top stores")
    with pytest.raises(ar.ArabicError):
        ar.to_english("أعلى ٥ فروع حسب إجمالي الربح يا ريت", chat, "m")


def test_reply_still_in_arabic_is_a_problem():
    assert ar.problems("x", "المبيعات", []) == ["the reply still contains Arabic words"]
    assert ar.problems("x", "", []) == ["the reply was empty"]


def test_lowercase_terms_may_be_reworded():
    assert ar.problems("sales by month", "monthly revenue", ["sales", "by month"]) == []


def test_reply_labels_and_extra_lines_are_dropped():
    assert ar._clean('Translation: "Net Sales in 2025"\nNote: kept names') \
        == "Net Sales in 2025"


# ------------------------------------------------------------------- agent

PLAN = {"metrics": [{"alias": "Net Sales",
                     "expression": {"kind": "measure", "name": "Net Sales"}}],
        "group_by": [], "filters": [], "order_by": [], "limit": None}


class FakePowerBI:
    def __init__(self):
        self.queries = []

    def execute_dax(self, dax):
        self.queries.append(dax)
        return {"columns": ["[Net Sales]"], "rows": [{"[Net Sales]": 1.0}],
                "row_count": 1}


def agent(translation, options=None):
    seen = {"translated": [], "planned": []}

    def generate(model, question, instructions):
        seen["planned"].append(question)
        return json.dumps(PLAN)

    def chat(model, messages):
        if messages[0]["content"] == ar.INSTRUCTIONS:
            seen["translated"].append(messages[-1]["content"])
            return translation
        return json.dumps({"faithful": True, "reason": "ok"})

    opts = {"understand": False, **(options or {})}
    return StructuredPlanningAgent(powerbi=FakePowerBI(), generate=generate,
                                   chat=chat, options=opts), seen


def test_agent_plans_the_english_and_says_how_it_read_the_arabic():
    a, seen = agent("What were Net Sales in Riyadh in 2025?", {"arabic_answers": False})
    answer = a.ask("كم كانت صافي المبيعات في الرياض في ٢٠٢٥؟")
    assert seen["translated"] == ["كم كانت Net Sales في Riyadh في 2025?"]
    assert a.last_trace["stages"][0] == "arabic_translated"
    assert a.last_trace["arabic_english"] == "What were Net Sales in Riyadh in 2025?"
    assert 'the Arabic question as "What were Net Sales in Riyadh in 2025?"' in answer
    assert a.last_result["kind"] == "answer"


def test_agent_declines_an_untranslatable_arabic_question_without_a_query():
    a, seen = agent("المبيعات")
    answer = a.ask("كم كانت صافي المبيعات في ٢٠٢٥؟")
    assert a.last_result == {"kind": "declined", "reason": "arabic_unreadable"}
    assert a.powerbi.queries == [] and seen["planned"] == []
    assert "rephrase" in answer


def test_english_questions_skip_the_translation():
    a, seen = agent("unused")
    a.ask("Net Sales in 2025")
    assert seen["translated"] == []
    assert "arabic_translated" not in a.last_trace["stages"]


def test_arabic_input_can_be_switched_off():
    a, seen = agent("unused", {"arabic_input": False})
    a.ask("صافي المبيعات بالرياض")
    assert seen["translated"] == []


def test_json_replies_are_read():
    assert ar._clean('{"english": "Net Sales in 2025"}') == "Net Sales in 2025"
    # A one-field object under another name still gives its text.
    assert ar._clean('{"question": "Net Sales in 2025"}') == "Net Sales in 2025"
    assert ar._clean('{"a": "x", "b": "y"}') == ""


def test_missing_the_target_is_read_in_code_not_by_the_model():
    assert prep("أي فرع ما حقق الهدف أكثر شي في 2025؟")[0] \
        == "اي store missed its target the most في 2025?"
    assert prep("الفروع اللي ما وصلت للهدف")[0] == "stores اللي missed its target"
    assert prep("المبيعات تحت الهدف")[0] == "sales below target"


def test_translations_are_cached_so_the_preview_is_what_is_answered():
    ar._cache.clear()
    chat, calls = fake_chat('{"english": "Top 5 stores by Gross Profit"}')
    first = ar.to_english("أعلى ٥ فروع حسب إجمالي الربح يا ريت", chat, "m")
    again = ar.to_english("أعلى  5 فروع حسب إجمالي الربح يا ريت", chat, "m")
    assert first == again and len(calls) == 1
    # Failures are not cached; another model is another entry.
    chat, calls = fake_chat('{"english": "x"}', '{"english": "x"}')
    with pytest.raises(ar.ArabicError):
        ar.to_english("أعلى ٧ فروع حسب إجمالي الربح يا ريت", chat, "m")
    chat, calls = fake_chat('{"english": "Top 7 stores by Gross Profit"}')
    ar.to_english("أعلى ٧ فروع حسب إجمالي الربح يا ريت", chat, "m")
    assert len(calls) == 1


def test_the_cache_is_bounded():
    ar._cache.clear()
    chat, _ = fake_chat()
    for n in range(ar.CACHE_SIZE + 5):
        ar.to_english(f"صافي المبيعات {n}", chat, "m")
    assert len(ar._cache) == ar.CACHE_SIZE


# --------------------------------------------------------- Arabic answers

ANSWER = (
    '_Read the Arabic question as "Net Sales by city in 2025"; Ramadan 1446 AH '
    'as Ramadan 2025; the question as "Net Sales by city, where year 2025"; '
    'Net Sales is used for revenue._\n\n'
    "_Note: each month as YearMonth._\n\n"
    "| City | Net Sales | Net Sales per Order |\n| --- | --- | --- |\n"
    "| Riyadh | 1,250.50 | 98.10 |\n| Riyadh Mall 1 | 2 | 3 |\n\n"
    "_Showing the first 50 of 120 rows._\n\n"
    "_A chart of this answer replaced the one in the Power BI report (sign in "
    "on the right to see it)._\n\n"
    "**Query plan and DAX**\n\n```dax\nEVALUATE ...\n```\n\n_Trace: `abc123`_")


def test_answer_table_headers_and_known_values_in_arabic():
    out = ar.localize_answer(ANSWER)
    assert "| المدينة | صافي المبيعات | صافي المبيعات لكل طلب |" in out
    assert "| الرياض | 1,250.50 | 98.10 |" in out
    assert "| Riyadh Mall 1 | 2 | 3 |" in out          # store names as in the data


def test_answer_sentences_in_arabic_with_the_english_reading_kept():
    out = ar.localize_answer(ANSWER)
    assert ('_فُهم السؤال العربي على أنه "Net Sales by city in 2025"؛ '
            'رمضان 1446 هـ على أنه رمضان 2025م؛ '
            'وصيغ للاستعلام على أنه "Net Sales by city, where year 2025". '
            'افتراضات (بالإنجليزية): Net Sales is used for revenue._') in out
    assert "_ملاحظة: each month as YearMonth._" in out
    assert "_عرض أول 50 من 120 صفًا._" in out
    assert "_أُضيف رسم بياني لهذه الإجابة في تقرير Power BI" in out
    # Plan, DAX and trace untouched.
    assert out.endswith(ANSWER[ANSWER.index("**Query plan and DAX**"):])


def test_declines_errors_and_code_blocks():
    out = ar.localize_answer(
        "This doesn't seem to be about the sales data, so I didn't run a query."
        "\n\n_No query was executed. Trace: `abc`_")
    assert out.startswith("يبدو أن هذا السؤال لا يتعلق ببيانات المبيعات")
    assert out.endswith("_لم يُنفَّذ أي استعلام. رقم التتبع: `abc`_")
    error = ("The query was valid but Power BI returned an error: reset\n\n"
             "```dax\nEVALUATE\nNote: x\n```\n\n_Trace: `t1`_")
    out = ar.localize_answer(error)
    assert out.startswith("الاستعلام صحيح لكن Power BI أعاد خطأ: reset")
    assert "```dax\nEVALUATE\nNote: x\n```" in out       # code untouched
    assert out.endswith("_رقم التتبع: `t1`_")


def test_unknown_lines_stay_as_they_are():
    assert ar.localize_answer("Something new.") == "Something new."
    assert ar.localize_answer("| Year |\n| --- |\n| 2025 |") \
        == "| السنة |\n| --- |\n| 2025 |"


def test_agent_answers_an_arabic_question_in_arabic():
    a, _ = agent("What were Net Sales in Riyadh in 2025?")
    answer = a.ask("كم كانت صافي المبيعات في الرياض في ٢٠٢٥؟")
    assert "| صافي المبيعات |" in answer
    assert '_فُهم السؤال العربي على أنه "What were Net Sales in Riyadh in 2025?"' in answer
    assert a.last_trace["stages"][-1] == "arabic_answer"
    assert "**Query plan and DAX**" in answer


def test_english_answers_and_the_switch_off_stay_english():
    a, _ = agent("unused")
    assert "| Net Sales |" in a.ask("Net Sales in 2025")
    a, _ = agent("What were Net Sales in 2025?", {"arabic_answers": False})
    answer = a.ask("كم كانت صافي المبيعات في ٢٠٢٥؟")
    assert "| Net Sales |" in answer
    assert "arabic_answer" not in a.last_trace["stages"]


def test_analysis_notes_and_growth_headers_in_arabic():
    out = ar.localize_answer(
        "_Read the question as \"x\"; Ramadan 2025 is 01 Mar to 29 Mar 2025; "
        "Delivery's share of each total; growth from 2024 to 2026 (year to date)._"
        "\n\n_Note: ranked by change %._\n\n_Note: something else._\n\n"
        "| Brand | Net Sales 2024 | Net Sales 2026 | Change % |\n| --- | --- | --- | --- |")
    assert ('_فُهم وصيغ للاستعلام على أنه "x"؛ رمضان 2025 من 1 مارس إلى 29 مارس 2025؛ '
            'حصة التوصيل من كل إجمالي؛ النمو من 2024 إلى 2026 (حتى تاريخه)._') in out
    assert "_ملاحظة: مرتبة حسب نسبة التغير._" in out
    assert "_ملاحظة: something else._" in out
    assert ("| العلامة التجارية | صافي المبيعات 2024 | صافي المبيعات 2026 | "
            "نسبة التغير % |") in out
