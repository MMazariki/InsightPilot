"""Arabic questions -> English questions, before the English pipeline.

The understanding step, the wording rules and the planner all read English,
and the model's names (measures, cities, channels) are English. So an Arabic
question (typed, or heard by the voice input) is turned into English first:

1. ``normalize``: Arabic-Indic digits to 0-9, Arabic punctuation, letter
   variants (alef forms, final yeh/teh marbuta), diacritics and tatweel.
2. ``hijri_to_gregorian_text``: Hijri dates ("رمضان 1446", "عام 1445 هـ")
   become Gregorian ones in code. The model has no Hijri calendar and a
   translation model guesses these badly.
3. ``apply_glossary``: model terms and values (صافي المبيعات -> Net Sales,
   الرياض -> Riyadh, ...) are replaced in code, so the model's own names
   reach the pipeline whatever the translation model does.
4. ``translate``: the rest (word order, dialect, relative dates) goes to a
   general language model with an instruction to keep numbers and the
   English names as they are; the reply is checked for both, retried once
   with the problem named, and rejected if still wrong.

Nothing here logs what was asked.
"""

import datetime as dt
import json
import math
import re

# ------------------------------------------------------------------
# Detection and normalization
# ------------------------------------------------------------------

_ARABIC_LETTER = re.compile(r"[ء-يٱ-ۓۺ-ۿ]")
_DIACRITICS = re.compile(r"[ؐ-ًؚ-ٰٟۖ-ۭـ]")
_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_PUNCTUATION = str.maketrans({"،": ",", "؟": "?", "؛": ";", "٪": "%",
                              "٫": ".", "٬": ","})
_LETTERS = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا",
                          "ى": "ي", "ة": "ه", "ؤ": "و", "ئ": "ي"})
_SPACES = re.compile(r"\s+")


class ArabicError(Exception):
    """The Arabic question could not be turned into English reliably."""


def has_arabic(text):
    """True if the text contains any Arabic letter."""

    return bool(_ARABIC_LETTER.search(text or ""))


def normalize(text):
    """One spelling for each Arabic letter variant, Western digits and
    punctuation, no diacritics. English parts are left as they are."""

    text = _DIACRITICS.sub("", str(text or ""))
    text = text.translate(_DIGITS).translate(_PUNCTUATION).translate(_LETTERS)
    # "٢٠٢٥م" / "2025م": the Gregorian era letter glued to a year.
    text = re.sub(r"(?<=\d)\s*م(?![\w])", "", text)
    return _SPACES.sub(" ", text).strip()


# ------------------------------------------------------------------
# Hijri dates (tabular Islamic calendar)
# ------------------------------------------------------------------
# Without ``hijridate`` the tabular calendar is used; it can differ from the
# official Umm al-Qura calendar by a day at a month boundary, so the note
# shown to the user gives the dates used.

_JDN_ORDINAL_OFFSET = 1721425          # JDN of 0001-01-01 is 1721426


def hijri_to_date(year, month, day=1):
    """Gregorian date of a Hijri date: Umm al-Qura when the optional
    ``hijridate`` package is installed, else the tabular calendar."""

    try:
        from hijridate import Hijri

        g = Hijri(year, month, day).to_gregorian()
        return dt.date(g.year, g.month, g.day)
    except Exception:       # not installed, or outside its range
        pass
    jdn = (day + math.ceil(29.5 * (month - 1)) + (year - 1) * 354
           + (3 + 11 * year) // 30 + 1948439)
    return dt.date.fromordinal(jdn - _JDN_ORDINAL_OFFSET)


def hijri_month_range(year, month):
    start = hijri_to_date(year, month)
    following = hijri_to_date(year + 1, 1) if month == 12 else hijri_to_date(year, month + 1)
    return start, following - dt.timedelta(days=1)


def hijri_year_range(year):
    return hijri_to_date(year, 1), hijri_to_date(year + 1, 1) - dt.timedelta(days=1)


# Normalized spellings (see ``normalize``), longest first where they overlap.
_HIJRI_MONTHS = [
    (r"ربيع (?:الاول|اول)", 3), (r"ربيع (?:الثاني|الاخر|ثاني)", 4),
    (r"جمادي (?:الاولي|الاول|اولي)", 5), (r"جمادي (?:الثانيه|الاخره|الاخر|ثانيه)", 6),
    (r"ذو القعده|ذي القعده", 11), (r"ذو الحجه|ذي الحجه", 12),
    (r"محرم", 1), (r"صفر", 2), (r"رجب", 7), (r"شعبان", 8), (r"رمضان", 9),
    (r"شوال", 10),
]
_HIJRI_MONTH = "|".join(f"(?:{p})" for p, _ in _HIJRI_MONTHS)
_HIJRI_MARK = r"(?:\s*(?:هـ|ه|هجري|هجريه|للهجره)(?![\w]))"
_HIJRI_YEAR = r"(1[34]\d\d)"
_PRE = r"(?<![\w])(?:و|ف)?(?:ب|ل)?"

_EID_FITR_HIJRI = re.compile(
    _PRE + r"(?:ال)?عيد (?:ال)?فطر(?: المبارك)?(?: (?:لعام|عام|سنه|لسنه))? "
    + _HIJRI_YEAR + _HIJRI_MARK + "?")
_EID_ADHA = re.compile(
    _PRE + r"(?:ال)?عيد (?:ال)?اضحي(?: المبارك)?(?: (?:لعام|عام|سنه|لسنه))? (\d{4})"
    + _HIJRI_MARK + "?")
_MONTH_HIJRI = re.compile(
    _PRE + r"(?:شهر )?(" + _HIJRI_MONTH + r")(?: (?:لعام|عام|سنه|لسنه|من عام))? "
    + _HIJRI_YEAR + _HIJRI_MARK + "?")
_YEAR_HIJRI = re.compile(
    r"(?:(?<![\w])(?:ل)?(?:ال)?(?:عام|سنه) )?" + _HIJRI_YEAR + _HIJRI_MARK
    + r"|(?<![\w])(?:ل)?(?:ال)?(?:عام|سنه) " + _HIJRI_YEAR + r"(?![\d])")


def _month_number(name):
    for pattern, number in _HIJRI_MONTHS:
        if re.fullmatch(pattern, name):
            return number
    return None


def _span(start, end):
    return f" from {start.isoformat()} to {end.isoformat()} "


def _adha_range(year):
    """10-13 Dhu al-Hijjah of the Hijri year whose Eid al-Adha falls in
    Gregorian ``year`` (Hijri ``year`` is used as it is when 13xx/14xx)."""

    if 1300 <= year < 1500:
        hijri = year
    else:
        hijri = next(h for h in range(1440, 1460)
                     if hijri_to_date(h, 12, 10).year == year)
    return hijri_to_date(hijri, 12, 10), hijri_to_date(hijri, 12, 13)


def hijri_to_gregorian_text(text):
    """Replace Hijri dates in normalized text with Gregorian wording.

    Returns ``(text, notes)``; each note says what a Hijri date was read as.
    Ramadan and Eid al-Fitr keep their names with the Gregorian year (the
    pipeline knows their dates); other Hijri months and years become date
    ranges. Eid al-Adha, which the pipeline does not know, becomes the
    range 10-13 Dhu al-Hijjah.
    """

    notes = []

    def eid_fitr(match):
        year = int(match.group(1))
        gregorian = hijri_to_date(year, 10).year
        notes.append(f"Eid al-Fitr {year} AH as Eid al-Fitr {gregorian}")
        return f" Eid al-Fitr {gregorian} "

    def eid_adha(match):
        year = int(match.group(1))
        try:
            start, end = _adha_range(year)
        except StopIteration:
            return match.group(0)
        notes.append(f"Eid al-Adha {year} as {start.isoformat()} to {end.isoformat()}")
        return _span(start, end)

    def month(match):
        number, year = _month_number(match.group(1)), int(match.group(2))
        if number == 9:
            gregorian = hijri_to_date(year, 9).year
            notes.append(f"Ramadan {year} AH as Ramadan {gregorian}")
            return f" Ramadan {gregorian} "
        start, end = hijri_month_range(year, number)
        notes.append(f"Hijri month {number}/{year} AH as "
                     f"{start.isoformat()} to {end.isoformat()}")
        return _span(start, end)

    def year(match):
        value = int(match.group(1) or match.group(2))
        start, end = hijri_year_range(value)
        notes.append(f"the Hijri year {value} AH as "
                     f"{start.isoformat()} to {end.isoformat()}")
        return _span(start, end)

    text = _EID_FITR_HIJRI.sub(eid_fitr, text)
    text = _EID_ADHA.sub(eid_adha, text)
    text = _MONTH_HIJRI.sub(month, text)
    text = _YEAR_HIJRI.sub(year, text)
    return _SPACES.sub(" ", text).strip(), notes


# ------------------------------------------------------------------
# Glossary: model terms and values
# ------------------------------------------------------------------
# Written in normalized spelling (no hamza on alef, final ه for ة, ي for ى).
# A leading "ال" also matches "بال", "وال", "لل", ...; a term without it
# also matches with a one-letter prefix (و, ب, ل, ك, ف).

GLOSSARY = {
    # Measures
    "صافي المبيعات": "Net Sales", "صافي مبيعات": "Net Sales",
    "اجمالي المبيعات": "Gross Sales", "المبيعات الاجماليه": "Gross Sales",
    "المبيعات": "sales", "مبيعات": "sales",
    "الايرادات": "revenue", "ايرادات": "revenue", "الايراد": "revenue",
    "مجمل الربح": "Gross Profit", "اجمالي الربح": "Gross Profit",
    "الربح الاجمالي": "Gross Profit", "الارباح الاجماليه": "Gross Profit",
    "هامش الربح الاجمالي": "Gross Margin %", "هامش مجمل الربح": "Gross Margin %",
    "هامش الربح": "profit margin", "صافي الربح": "net profit",
    "الارباح": "profit", "الربح": "profit", "ارباح": "profit",
    "نسبه تحقيق الهدف": "Target Achievement %",
    "نسبه تحقيق المستهدف": "Target Achievement %",
    "نسبه الانجاز": "Target Achievement %",
    "الانحراف عن الهدف": "Sales Variance", "الفرق عن الهدف": "Sales Variance",
    # Missing / meeting the target ("ما" is the dialect negation).
    **{f"{neg} {verb} {obj}": "missed its target"
       for neg in ("ما", "لم")
       for verb in ("حقق", "حققت", "يحقق", "تحقق", "وصل", "وصلت", "يوصل",
                    "توصل")
       for obj in ("الهدف", "المستهدف", "التارجت", "للهدف", "للمستهدف",
                   "للتارجت")},
    "تحت الهدف": "below target", "اقل من الهدف": "below target",
    "دون الهدف": "below target", "فوق الهدف": "above target",
    "حقق الهدف": "met its target", "حققت الهدف": "met its target",
    "اكثر شي": "the most", "اكثر شيء": "the most", "اكثر واحد": "the most",
    "المستهدفات": "targets", "المستهدف": "target", "الاهداف": "targets",
    "الهدف": "target", "التارجت": "target",
    "عدد الطلبات": "number of orders", "الطلبات": "orders",
    "الطلبيات": "orders", "طلبات": "orders",
    "الوحدات المباعه": "Units Sold", "عدد الوحدات": "Units Sold",
    "الكميه المباعه": "Units Sold", "الكميه": "quantity",
    "الخصومات": "discounts", "الخصم": "discount", "التكلفه": "cost",
    "التكاليف": "cost",
    "متوسط قيمه الطلب": "average order value",
    "متوسط قيمه الفاتوره": "average order value",
    "حجم السله": "basket size", "متوسط سعر البيع": "average selling price",
    "سعر الوحده": "unit price",
    "عدد العملاء": "number of customers", "العملاء": "customers",
    "الزباين": "customers", "عملاء": "customers",
    # Columns
    "نوع المتجر": "store type", "نوع الفرع": "store type",
    "الفروع": "stores", "الفرع": "store", "فرع": "store", "فروع": "stores",
    "المتاجر": "stores", "المتجر": "store", "المحلات": "stores",
    "المدن": "cities", "المدينه": "city",
    "المناطق": "regions", "المنطقه": "region",
    "الفيات الفرعيه": "subcategories", "الفيه الفرعيه": "subcategory",
    "الفيات": "categories", "الفيه": "category", "الاصناف": "categories",
    "العلامات التجاريه": "brands", "العلامه التجاريه": "brand",
    "الماركات": "brands", "الماركه": "brand", "البراند": "brand",
    "المنتجات": "products", "المنتج": "product",
    "قنوات البيع": "channels", "قناه البيع": "channel",
    "القنوات": "channels", "القناه": "channel",
    "طرق الدفع": "payment methods", "طريقه الدفع": "payment method",
    "شرايح العملاء": "customer segments", "شريحه العملاء": "customer segment",
    "الفيه العمريه": "age band", "الفيات العمريه": "age bands",
    "الجنس": "gender",
    # Cities, regions
    "المدينه المنوره": "Madinah", "الرياض": "Riyadh", "جده": "Jeddah",
    "الدمام": "Dammam", "الخبر": "Khobar", "مكه المكرمه": "Makkah",
    "مكه": "Makkah", "ابها": "Abha", "بريده": "Buraydah", "حايل": "Hail",
    "تبوك": "Tabuk",
    "المنطقه الوسطي": "Central region", "المنطقه الشرقيه": "Eastern region",
    "المنطقه الشماليه": "Northern region", "المنطقه الجنوبيه": "Southern region",
    "المنطقه الغربيه": "Western region",
    # Channels, payment, segments, gender
    "التوصيل": "Delivery", "توصيل": "Delivery",
    "الاستلام من المتجر": "Click & Collect", "استلام من المتجر": "Click & Collect",
    "اطلب واستلم": "Click & Collect",
    "داخل المتجر": "In-Store", "الشراء من المتجر": "In-Store",
    "نقدا": "Cash", "النقد": "Cash", "الكاش": "Cash", "كاش": "Cash",
    "البطاقه": "Card", "بطاقه": "Card", "مدي": "Card",
    "المحفظه": "Wallet", "محفظه": "Wallet",
    "الشركات": "Corporate", "الاعضاء": "Member", "السياح": "Tourist",
    "الذكور": "Male", "الرجال": "Male", "الاناث": "Female", "النساء": "Female",
    # Categories and subcategories
    "الاكسسوارات": "Accessories", "المشروبات الغازيه": "Soft Drinks",
    "المشروبات": "Beverages", "المواد الغذاييه": "Food", "الاغذيه": "Food",
    "الوجبات الخفيفه": "Snacks", "السناكس": "Snacks",
    "الوجبات الجاهزه": "Ready Meals", "القهوه": "Coffee", "الشاي": "Tea",
    "المياه": "Water", "العصاير": "Juice", "العصير": "Juice",
    "الالبان": "Dairy", "المخبوزات": "Bakery", "الشوكولاته": "Chocolate",
    "الشوكولا": "Chocolate", "الحلويات": "Candy", "الشيبس": "Chips",
    "المكسرات": "Nuts", "البسكويت": "Biscuits", "المجمدات": "Frozen",
    "الالكترونيات": "Electronics", "العنايه الشخصيه": "Personal Care",
    "الساندويتشات": "Sandwiches",
    # Months (Gulf and Levantine names) and days
    "يناير": "January", "فبراير": "February", "مارس": "March",
    "ابريل": "April", "مايو": "May", "يونيو": "June", "يوليو": "July",
    "اغسطس": "August", "سبتمبر": "September", "اكتوبر": "October",
    "نوفمبر": "November", "ديسمبر": "December",
    "كانون الثاني": "January", "شباط": "February", "اذار": "March",
    "نيسان": "April", "ايار": "May", "حزيران": "June", "تموز": "July",
    "اب": "August", "ايلول": "September", "تشرين الاول": "October",
    "تشرين الثاني": "November", "كانون الاول": "December",
    "الاحد": "Sunday", "الاثنين": "Monday", "الثلاثاء": "Tuesday",
    "الاربعاء": "Wednesday", "الخميس": "Thursday", "الجمعه": "Friday",
    "السبت": "Saturday",
    "الربع الاول": "Q1", "الربع الثاني": "Q2", "الربع الثالث": "Q3",
    "الربع الرابع": "Q4",
    # Periods and calendar words
    "نهايه الاسبوع": "weekends", "عطله نهايه الاسبوع": "weekends",
    "الويكند": "weekends", "ايام العمل": "weekdays",
    "ايام الاسبوع": "weekdays",
    "من بدايه السنه": "year to date", "منذ بدايه العام": "year to date",
    "من بدايه العام": "year to date",
    "السنه الماضيه": "last year", "العام الماضي": "last year",
    "السنه اللي فاتت": "last year", "العام المنصرم": "last year",
    "السنه الحاليه": "this year", "العام الحالي": "this year",
    "هذه السنه": "this year", "هذا العام": "this year", "هالسنه": "this year",
    "الشهر الماضي": "last month", "الشهر اللي فات": "last month",
    "هذا الشهر": "this month", "الشهر الحالي": "this month",
    "الربع الماضي": "last quarter", "الربع الحالي": "this quarter",
    "شهريا": "by month", "حسب الشهر": "by month", "لكل شهر": "per month",
    "سنويا": "by year", "حسب السنه": "by year", "لكل سنه": "per year",
    "سنتين": "two years", "سنتان": "two years", "عامين": "two years",
    "شهرين": "two months", "ربعين": "two quarters",
    "شهر رمضان": "Ramadan", "رمضان": "Ramadan",
    "عيد الفطر": "Eid al-Fitr", "عيد الاضحي": "Eid al-Adha",
    "اليوم الوطني": "Saudi National Day", "الجمعه البيضاء": "White Friday",
}

_PREFIX_WORDS = {"و": "and ", "ف": "", "ب": "in ", "ل": "for ", "ك": "as "}


def _term_pattern(term):
    words = [re.escape(w) for w in term.split()]
    first, rest = words[0], words[1:]
    if term.startswith("ال"):
        # "ال" + stem, or the contracted "لل" + stem after "ل".
        stem = first[2:]
        head = rf"(?P<p>[وف]?[بك]?)ال{stem}|(?P<l>[وف]?)لل{stem}"
        head = f"(?:{head})"
    else:
        head = rf"(?P<p>[وف]?[بلك]?){first}"
    tail = "".join(rf"\s+{w}" for w in rest)
    return head + tail


_GLOSSARY_RE = re.compile(
    "|".join(f"(?<![\\w])(?:{_term_pattern(t)})(?![\\w])".replace(
        "(?P<p>", f"(?P<p{i}>").replace("(?P<l>", f"(?P<l{i}>")
        for i, t in enumerate(sorted(GLOSSARY, key=len, reverse=True))))
_GLOSSARY_ORDER = sorted(GLOSSARY, key=len, reverse=True)


def apply_glossary(text):
    """Replace model terms and values in normalized Arabic with their
    English names. Returns ``(text, english_terms_used)``."""

    used = []

    def swap(match):
        for index, term in enumerate(_GLOSSARY_ORDER):
            prefix = match.group(f"p{index}")
            contracted = match.groupdict().get(f"l{index}")
            if prefix is None and contracted is None:
                continue
            english = GLOSSARY[term]
            used.append(english)
            if contracted is not None:      # "لل" = "for the"
                words = (_PREFIX_WORDS.get(contracted[:1], "") if contracted else "") + "for "
            else:
                words = "".join(_PREFIX_WORDS.get(c, "") for c in prefix)
            return f" {words}{english} "
        return match.group(0)

    text = _GLOSSARY_RE.sub(swap, text)
    return _SPACES.sub(" ", text).strip(), used


# ------------------------------------------------------------------
# Translation
# ------------------------------------------------------------------

INSTRUCTIONS = """\
You translate a business question about a Saudi retail sales dataset from \
Arabic (Modern Standard or Saudi/Gulf dialect, possibly mixed with English) \
into plain English.

Rules:
- Reply with JSON only, exactly {"english": "<the English question>"}: no notes, no answer to the question.
- Keep every number exactly as written, and keep dates as written.
- Words already in English are names from the dataset (for example Net \
Sales, Riyadh, Delivery, Q1, Ramadan 2025): keep them exactly, same spelling.
- Translate the meaning, not word by word: "كم" = how much / how many, \
"وش" / "ايش" = what, "ابي" / "ابغي" = I want, "عطني" / "اعطني" = give me, \
"اللي" = that / which, "حسب" = by, "لكل" = per, "مقابل" = against, \
"مقارنه" = compare, "اعلي" / "اكثر" = top / highest / most, \
"اقل" = lowest / least, "اخر" = last, "خلال" = during, \
"نمو" = growth, "حصه" / "نسبه" = share, "اتجاه" = trend.
- Do not add measures, filters or periods that the question does not ask for.
"""

# For questions about the PDFs on the Documents page: no sales vocabulary,
# so a question about a contract or a policy is not bent towards sales.
DOCUMENT_INSTRUCTIONS = """\
You translate a question about a set of documents (reports, policies, \
contracts, manuals) from Arabic (Modern Standard or Saudi/Gulf dialect, \
possibly mixed with English) into plain English, for searching those \
documents.

Rules:
- Reply with JSON only, exactly {"english": "<the English question>"}: no \
notes, no answer to the question.
- Keep every number, date and name exactly as written; keep words already \
in English exactly.
- Translate the meaning, not word by word ("وش" / "ايش" = what, "كم" = how \
much / how many, "ابي" = I want, "عطني" = give me, "اللي" = that / which).
- Do not add anything the question does not ask.
"""
INSTRUCTIONS_BY_DOMAIN = {"sales": INSTRUCTIONS, "documents": DOCUMENT_INSTRUCTIONS}

_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
_LABEL = re.compile(r"^(?:english|translation|question)\s*:\s*", re.I)


def _clean(reply):
    """The English question from the reply: the "english" field of a JSON
    reply (the agent's chat asks Ollama for JSON), else its first line."""

    reply = str(reply or "").strip()
    try:
        data = json.loads(reply)
    except ValueError:
        data = None
    if isinstance(data, dict):
        value = data.get("english")
        if not isinstance(value, str):
            strings = [v for v in data.values() if isinstance(v, str) and v.strip()]
            value = strings[0] if len(data) == 1 and strings else ""
        reply = value
    elif isinstance(data, str):
        reply = data
    lines = [line.strip() for line in reply.splitlines() if line.strip()]
    text = lines[0] if lines else ""
    text = _LABEL.sub("", text).strip().strip("\"'“”`").strip()
    return _SPACES.sub(" ", text)


def _numbers(text):
    """Numbers and dates the English must keep (dates counted whole)."""

    dates = _DATE.findall(text)
    rest = _DATE.sub(" ", text)
    return dates + _NUMBER.findall(rest)


def problems(source, english, terms):
    """What the translation lost or got wrong, as short phrases."""

    found = []
    if not english:
        return ["the reply was empty"]
    if has_arabic(english):
        found.append("the reply still contains Arabic words")
    kept = english
    for number in _numbers(source):
        if number in kept:
            kept = kept.replace(number, " ", 1)
        else:
            found.append(f"the number {number} is missing")
    lower = english.lower()
    # Only the model's proper names are checked; "sales" may fairly
    # become "revenue", "by month" "monthly".
    for term in dict.fromkeys(t for t in terms if t[:1].isupper()):
        if term.lower() not in lower:
            found.append(f'the name "{term}" is missing')
    return found


def translate(text, chat, model, terms=(), instructions=INSTRUCTIONS):
    """English for the (normalized, partly substituted) ``text``.

    Retries once, naming what was wrong; raises ``ArabicError`` if the second
    reply is still unusable."""

    messages = [{"role": "system", "content": instructions},
                {"role": "user", "content": text}]
    english = _clean(chat(model, messages))
    wrong = problems(text, english, terms)
    if not wrong:
        return english
    messages += [{"role": "assistant", "content": english},
                 {"role": "user", "content":
                  "Fix the translation: " + "; ".join(wrong)
                  + '. Reply with JSON only: {"english": "<the corrected '
                  'English question>"}.'}]
    english = _clean(chat(model, messages))
    wrong = problems(text, english, terms)
    if wrong:
        raise ArabicError("; ".join(wrong))
    return english


CACHE_SIZE = 64
_cache = {}     # (normalized question, model, domain) -> (english, notes)


NAMES_RULE = """
Names that appear in the documents: {names}.
When a word in the question sounds like one of these names (written in \
Arabic letters, or misheard by speech recognition, for example "لوم بورد" \
for "Lombard"), write that name exactly as listed.
"""


def to_english(question, chat, model, domain="sales", names=()):
    """Return ``(english, notes)`` for an Arabic question.

    ``domain``: "sales" (the Power BI page: the sales glossary puts the
    model's names in) or "documents" (the Documents page: a general
    translation, no glossary). ``names``: names from the documents searched,
    for the translation to recognise when they are said in Arabic.

    ``notes`` say how Hijri dates were read. Raises ``ArabicError`` when the
    question cannot be translated reliably. Successful translations are
    kept (``CACHE_SIZE`` of them), so the English shown under a spoken
    question before it is sent is the one that is answered, without a
    second model call."""

    text = normalize(question)
    names = tuple(names or ())
    key = (text, model, domain, names)
    if key in _cache:
        english, notes = _cache[key]
        return english, list(notes)
    text, notes = hijri_to_gregorian_text(text)
    terms = []
    if domain == "sales":
        text, terms = apply_glossary(text)
    if has_arabic(text):
        instructions = INSTRUCTIONS_BY_DOMAIN.get(domain, INSTRUCTIONS)
        if names:
            instructions += NAMES_RULE.format(names=", ".join(names))
        english = translate(text, chat, model, terms, instructions)
    else:
        # Everything was a known term (or the Arabic was only digits and
        # punctuation): no model call needed.
        english = text
    if len(_cache) >= CACHE_SIZE:
        _cache.pop(next(iter(_cache)))
    _cache[key] = (english, tuple(notes))
    return english, notes


UNREADABLE_MESSAGE = (
    "لم أتمكن من فهم السؤال بالعربية بشكل موثوق. يرجى إعادة صياغته بجملة "
    "قصيرة، أو كتابته بالإنجليزية.\n\n"
    "I couldn't translate that Arabic question reliably. Please rephrase it "
    "as one short sentence, or ask in English.")


# ------------------------------------------------------------------
# Answers in Arabic
# ------------------------------------------------------------------
# For a question asked in Arabic, the visible part of the answer (notes and
# the table's headers and well-known values) is shown in Arabic. The query
# plan, DAX and trace stay in English; brand and store names stay as they
# are in the data, like the chart in the report.

AR_LABELS = {
    "Net Sales": "صافي المبيعات", "Gross Sales": "إجمالي المبيعات",
    "Gross Profit": "إجمالي الربح", "Gross Margin %": "هامش الربح الإجمالي %",
    "Margin %": "هامش الربح %",
    "Margin on Gross Sales %": "الهامش على إجمالي المبيعات %",
    "Sales Variance": "الفرق عن الهدف", "Variance": "الفرق عن الهدف",
    "Target Achievement %": "نسبة تحقيق الهدف %", "Sales Target": "الهدف",
    "Units Sold": "الوحدات المباعة", "Total Discounts": "إجمالي الخصومات",
    "Cost": "التكلفة", "Quantity": "الكمية", "Orders": "الطلبات",
    "Distinct Customers": "عدد العملاء",
    "Change": "التغير", "Change %": "نسبة التغير %", "Share %": "الحصة %",
    "Date": "التاريخ", "Year": "السنة", "Quarter": "الربع",
    "MonthNumber": "رقم الشهر", "MonthName": "الشهر", "YearMonth": "الشهر",
    "WeekNumber": "رقم الأسبوع", "DayName": "اليوم",
    "IsWeekend": "نهاية الأسبوع",
    "StoreName": "الفرع", "StoreType": "نوع الفرع", "City": "المدينة",
    "Region": "المنطقة", "Category": "الفئة", "Subcategory": "الفئة الفرعية",
    "Brand": "العلامة التجارية", "ProductName": "المنتج",
    "Channel": "قناة البيع", "PaymentMethod": "طريقة الدفع",
    "CustomerSegment": "شريحة العملاء", "Gender": "الجنس",
    "AgeBand": "الفئة العمرية",
}

# "X per Y" headers ("Net Sales per Order"): the unit after "لكل".
AR_UNITS = {"Order": "طلب", "Unit": "وحدة", "Customer": "عميل",
            "Units Sold": "وحدة مباعة", "Orders": "طلب"}

AR_VALUES = {
    "Riyadh": "الرياض", "Jeddah": "جدة", "Dammam": "الدمام", "Khobar": "الخبر",
    "Makkah": "مكة", "Madinah": "المدينة المنورة", "Abha": "أبها",
    "Buraydah": "بريدة", "Hail": "حائل", "Tabuk": "تبوك",
    "Central": "الوسطى", "Eastern": "الشرقية", "Northern": "الشمالية",
    "Southern": "الجنوبية", "Western": "الغربية",
    "Express": "إكسبرس", "Mall": "مول", "Street": "شارع",
    "Click & Collect": "الاستلام من الفرع", "Delivery": "التوصيل",
    "In-Store": "داخل الفرع",
    "Card": "بطاقة", "Cash": "نقدًا", "Online": "إلكتروني", "Wallet": "محفظة",
    "Corporate": "الشركات", "Member": "الأعضاء", "Regular": "العاديون",
    "Tourist": "السياح", "Female": "إناث", "Male": "ذكور",
    "Not Specified": "غير محدد",
    "Accessories": "الإكسسوارات", "Beverages": "المشروبات", "Food": "الأغذية",
    "Snacks": "الوجبات الخفيفة",
    "Bakery": "المخبوزات", "Biscuits": "البسكويت", "Candy": "الحلويات",
    "Chips": "الشيبس", "Chocolate": "الشوكولاتة", "Coffee": "القهوة",
    "Convenience": "المستلزمات اليومية", "Dairy": "الألبان",
    "Electronics": "الإلكترونيات", "Frozen": "المجمدات", "Juice": "العصائر",
    "Nuts": "المكسرات", "Personal Care": "العناية الشخصية",
    "Ready Meals": "الوجبات الجاهزة", "Sandwiches": "الساندويتشات",
    "Seasonal": "الموسمية", "Soft Drinks": "المشروبات الغازية", "Tea": "الشاي",
    "Travel": "السفر", "Water": "المياه",
    "January": "يناير", "February": "فبراير", "March": "مارس",
    "April": "أبريل", "May": "مايو", "June": "يونيو", "July": "يوليو",
    "August": "أغسطس", "September": "سبتمبر", "October": "أكتوبر",
    "November": "نوفمبر", "December": "ديسمبر",
    "Saturday": "السبت", "Sunday": "الأحد", "Monday": "الاثنين",
    "Tuesday": "الثلاثاء", "Wednesday": "الأربعاء", "Thursday": "الخميس",
    "Friday": "الجمعة", "TRUE": "نعم", "FALSE": "لا",
}

_DIVIDER = re.compile(r"^\|(?:\s*:?-{3,}:?\s*\|)+\s*$")
_PER = re.compile(r"^(.+?) per (.+)$")


def _cells(line):
    """"| a | b |" -> ["a", "b"]; an escaped "\\|" stays inside its cell."""

    inner = line.strip()
    inner = inner[1:-1] if inner.endswith("|") else inner[1:]
    return [cell.strip() for cell in re.split(r"(?<!\\)\|", inner)]


def arabic_label(label):
    """Arabic for a table header, or the header itself if unknown."""

    if label in AR_LABELS:
        return AR_LABELS[label]
    per = _PER.match(label)
    if per and per.group(1) in AR_LABELS and per.group(2) in AR_UNITS:
        return f"{AR_LABELS[per.group(1)]} لكل {AR_UNITS[per.group(2)]}"
    year = re.match(r"^(.+) (\d{4})$", label)
    if year and year.group(1) in AR_LABELS:
        return f"{AR_LABELS[year.group(1)]} {year.group(2)}"
    return label


def localize_table(lines):
    """Arabic headers and well-known values in markdown table lines."""

    out = []
    for index, line in enumerate(lines):
        if not line.lstrip().startswith("|") or _DIVIDER.match(line.strip()):
            out.append(line)
            continue
        header = index + 1 < len(lines) and _DIVIDER.match(lines[index + 1].strip())
        cells = [arabic_label(c) if header else AR_VALUES.get(c, c)
                 for c in _cells(line)]
        out.append("| " + " | ".join(cells) + " |")
    return out


# The rest of the answer's visible text is written by the app from a small
# set of sentences, so it is put into Arabic here, in code. (A language
# model was tried first, 2026-11-20: qwen2.5:7b-instruct returned malformed
# JSON, translated the quoted English it was told to keep, wrote a line in
# Chinese, and added ~8 s plus a model swap per answer.) Free text from the
# reading step (its assumptions) stays in English under an Arabic label.

_SENTENCES = [
    (re.compile(r"^A chart of this answer replaced the one in the Power BI "
                r"report \(sign in on the right to see it\)\.?$"),
     lambda m: "أُضيف رسم بياني لهذه الإجابة في تقرير Power BI بدل الرسم السابق "
               "(سجّل الدخول على اليمين لعرضه)."),
    (re.compile(r"^A chart of this answer replaced the one in the Power BI "
                r"report \(sign in on the right to see it\)\. Note: (.+?)\.?$"),
     lambda m: "أُضيف رسم بياني لهذه الإجابة في تقرير Power BI بدل الرسم السابق "
               f"(سجّل الدخول على اليمين لعرضه). ملاحظة: {m.group(1)}."),
    (re.compile(r"^No chart was added: (.+?)\.?$"),
     lambda m: f"لم يُضف رسم بياني: {m.group(1)}."),
    (re.compile(r"^Showing the first (\d+) of (\d+) rows\.?$"),
     lambda m: f"عرض أول {m.group(1)} من {m.group(2)} صفًا."),
    (re.compile(r"^No data matches this question.*$"),
     lambda m: "لا توجد بيانات تطابق هذا السؤال (مثلًا تاريخ بعد آخر يوم في "
               "البيانات)."),
    (re.compile(r"^Note: (.+?)\.?$"),
     lambda m: f"ملاحظة: {_note(m.group(1)) or m.group(1)}."),
    (re.compile(r"^No query was executed\. Trace: (`[^`]+`)\.?$"),
     lambda m: f"لم يُنفَّذ أي استعلام. رقم التتبع: {m.group(1)}"),
    (re.compile(r"^Trace: (`[^`]+`)\.?$"), lambda m: f"رقم التتبع: {m.group(1)}"),
    (re.compile(r"^This doesn't seem to be about the sales data.*$"),
     lambda m: "يبدو أن هذا السؤال لا يتعلق ببيانات المبيعات، لذلك لم يُنفَّذ "
               "أي استعلام. اسأل عن المبيعات أو الأرباح أو الفروع أو المنتجات "
               "أو العملاء أو التواريخ."),
    (re.compile(r"^The query was valid but Power BI returned an error: (.+)$"),
     lambda m: f"الاستعلام صحيح لكن Power BI أعاد خطأ: {m.group(1)}"),
    (re.compile(r"^\*\*Error:\*\* (.+)$"), lambda m: f"**خطأ:** {m.group(1)}"),
]

# Items of the "Read ..." line.
_READ_ITEMS = [
    (re.compile(r'^the Arabic question as (".*")$'),
     lambda m: f"السؤال العربي على أنه {m.group(1)}"),
    (re.compile(r'^the question as (".*")$'),
     lambda m: f"وصيغ للاستعلام على أنه {m.group(1)}"),
    (re.compile(r"^Ramadan (\d{4}) AH as Ramadan (\d{4})$"),
     lambda m: f"رمضان {m.group(1)} هـ على أنه رمضان {m.group(2)}م"),
    (re.compile(r"^Eid al-Fitr (\d{4}) AH as Eid al-Fitr (\d{4})$"),
     lambda m: f"عيد الفطر {m.group(1)} هـ على أنه عيد الفطر {m.group(2)}م"),
    (re.compile(r"^Eid al-Adha (\d{4}) as (\S+) to (\S+)$"),
     lambda m: f"عيد الأضحى {m.group(1)} على أنه من {m.group(2)} إلى {m.group(3)}"),
    (re.compile(r"^Hijri month (\d+)/(\d{4}) AH as (\S+) to (\S+)$"),
     lambda m: f"الشهر الهجري {m.group(1)}/{m.group(2)} هـ على أنه من "
               f"{m.group(3)} إلى {m.group(4)}"),
    (re.compile(r"^the Hijri year (\d{4}) AH as (\S+) to (\S+)$"),
     lambda m: f"السنة الهجرية {m.group(1)} هـ على أنها من {m.group(2)} "
               f"إلى {m.group(3)}"),
]


_MONTH_ABBR = {"Jan": "يناير", "Feb": "فبراير", "Mar": "مارس", "Apr": "أبريل",
               "May": "مايو", "Jun": "يونيو", "Jul": "يوليو", "Aug": "أغسطس",
               "Sep": "سبتمبر", "Oct": "أكتوبر", "Nov": "نوفمبر", "Dec": "ديسمبر"}
_HOLIDAYS = {"Ramadan": "رمضان", "Eid al-Fitr": "عيد الفطر",
             "National Day": "اليوم الوطني", "Saudi National Day": "اليوم الوطني",
             "White Friday": "الجمعة البيضاء"}
_DAY_MONTH = re.compile(r"\b(\d{1,2}) (" + "|".join(_MONTH_ABBR) + r")\b")


def _dates(text):
    """"01 Mar to 29 Mar 2025" -> "1 مارس إلى 29 مارس 2025"."""

    text = _DAY_MONTH.sub(lambda m: f"{int(m.group(1))} {_MONTH_ABBR[m.group(2)]}", text)
    return text.replace(" to ", " إلى ")


_HOLIDAY = "|".join(re.escape(h) for h in sorted(_HOLIDAYS, key=len, reverse=True))
_NOTES = [
    (re.compile(rf"^({_HOLIDAY}) (\d{{4}}) is (.+)$"),
     lambda m: f"{_HOLIDAYS[m.group(1)]} {m.group(2)} من {_dates(m.group(3))}"),
    (re.compile(rf'^(".+") as ({_HOLIDAY}) (\d{{4}}) \((.+)\)$'),
     lambda m: f"{m.group(1)} على أنه {_HOLIDAYS[m.group(2)]} {m.group(3)} "
               f"({_dates(m.group(4))})"),
    (re.compile(r"^growth against the year before$"),
     lambda m: "النمو مقارنة بالسنة السابقة"),
    (re.compile(r"^growth from (\d{4}) to (\d{4}), the first and last years in the data$"),
     lambda m: f"النمو من {m.group(1)} إلى {m.group(2)}، أول وآخر سنة في البيانات"),
    (re.compile(r"^growth from (\d{4}) to (\d{4})( \(year to date\))?$"),
     lambda m: f"النمو من {m.group(1)} إلى {m.group(2)}"
               + (" (حتى تاريخه)" if m.group(3) else "")),
    (re.compile(r"^(.+)'s share of each total$"),
     lambda m: f"حصة {AR_VALUES.get(m.group(1), m.group(1))} من كل إجمالي"),
    (re.compile(r"^ranked by change %$"), lambda m: "مرتبة حسب نسبة التغير"),
    (re.compile(r"^no measure named, so net sales$"),
     lambda m: "لم يُذكر مقياس، لذا صافي المبيعات"),
    (re.compile(r"^no dates are known for (.+)$"),
     lambda m: f"لا تتوفر تواريخ لـ {m.group(1)}"),
]


def _note(text):
    """Arabic for a note the app writes, or ``None``."""

    for pattern, write in _READ_ITEMS + _NOTES:
        match = pattern.match(text)
        if match:
            return write(match)
    return None


def _read_line(text):
    """"Read a; b; c." -> Arabic for the known items; the others (the
    reading step's own assumptions) follow in English under a label."""

    items = [i.strip() for i in text[len("Read "):].rstrip(".").split("; ") if i.strip()]
    known, other = [], []
    for item in items:
        arabic = _note(item)
        if arabic:
            known.append(arabic)
        else:
            other.append(item)
    line = ("فُهم " + "؛ ".join(known) + ".") if known else ""
    if other:
        line += (" " if line else "") + "افتراضات (بالإنجليزية): " + "; ".join(other) + "."
    return line


def arabic_sentence(text):
    """Arabic for one line the app writes, or ``None`` if it is not one."""

    if text.startswith("Read "):
        return _read_line(text)
    for pattern, write in _SENTENCES:
        match = pattern.match(text)
        if match:
            return write(match)
    return None


_WRAP = re.compile(r"^(\*\*|_)(.*)\1$", re.S)


def localize_answer(answer, details_marker="**Query plan and DAX**"):
    """The answer with its visible part in Arabic: the app's own sentences
    and the table's headers and well-known values. Everything from
    ``details_marker`` on (plan, DAX, trace), code blocks and unknown text
    stay as they are."""

    body, marker, rest = str(answer).partition(details_marker)
    lines = localize_table(body.split("\n"))
    in_code = False
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("```"):
            in_code = not in_code
            continue
        if in_code or not stripped or stripped.startswith("|") or has_arabic(stripped):
            continue
        wrap = _WRAP.match(stripped)
        mark = wrap.group(1) if wrap and not stripped.startswith("**Error:**") else ""
        text = wrap.group(2).strip() if mark else stripped
        arabic = arabic_sentence(text)
        if arabic:
            lines[index] = f"{mark}{arabic}{mark}"
    return "\n".join(lines) + marker + rest
