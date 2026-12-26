"""Create the DBChat demo shop: about three years of orders with known events in them.

The data is random but shaped like a real online shop (growth, seasons,
weekdays, Black Friday), and it has business events planted at known dates,
so the analyst agents' answers to "why did revenue drop?" can be checked
against the real cause (see ``EVENTS`` and evaluation/dbchat_analyst_cases.json).

Writes a SQLite file (tests, demo) and, with ``--postgres``, replaces the
tables of a PostgreSQL database (the app's default ``shop``). Back up first.

    .venv/Scripts/python.exe scripts/create_dbchat_sample_db.py [sqlite_path]
    .venv/Scripts/python.exe scripts/create_dbchat_sample_db.py --postgres \
        postgresql://postgres@localhost:5432/shop [--reader mcp_reader]

The same seed gives the same data in both databases.

Besides the sales tables there is the operational data a real shop keeps,
shaped by the same events, so the agents can discuss service as well as
sales: payment attempts (error codes), shipments (carriers, late
deliveries), support tickets (topics, resolution time, satisfaction),
product reviews, NPS survey answers, competitor prices, weekly stock and a
business log of incidents, decisions and market news (with entries that
had no effect, as in real life), and compliance records: marketing sends
with the consent at the time, privacy requests (30-day deadline) and
refunds (14 days in the EU). It comes from its own random stream, so
the sales tables are the same with or without it.
"""

import bisect
import math

import argparse
import random
import sqlite3
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SQLITE = ROOT / "data" / "dbchat_sample.db"
SEED = 2026
START = date(2024, 1, 1)
END = date(2026, 12, 18)          # the "yesterday" of the demo (today is 2026-12-19)

# ---------------------------------------------------------------- planted events
# Each is a known cause the analyst should find. Dates are inclusive.
EVENTS = [
    {"id": "electronics_stockout", "start": date(2025, 3, 10), "end": date(2025, 4, 6),
     "what": "Electronics out of stock: 80% of Electronics items could not be ordered."},
    {"id": "app_outage", "start": date(2025, 7, 14), "end": date(2025, 7, 27),
     "what": "Mobile app outage: 85% of app orders lost."},
    {"id": "home_price_rise", "start": date(2026, 2, 1), "end": END,
     "what": "Home category prices up 18%; 40% fewer Home items bought."},
    {"id": "paid_search_cut", "start": date(2026, 5, 1), "end": date(2026, 6, 30),
     "what": "Paid search budget cut 70%: 75% fewer new customers from paid search."},
    {"id": "germany_competitor", "start": date(2026, 9, 1), "end": END,
     "what": "A competitor launched in Germany: German orders fall by about 55%."},
    {"id": "paypal_failures", "start": date(2026, 11, 9), "end": date(2026, 11, 22),
     "what": "PayPal payment failures: half of PayPal orders cancelled."},
    # Service only (no effect on the order counts): seen in shipments,
    # tickets, reviews and NPS.
    {"id": "germany_carrier", "start": date(2026, 8, 15), "end": END,
     "what": "Cheaper carrier in Germany (ParcelOne): late deliveries from about 6% to 30%."},
    # Compliance only (no effect on the order counts).
    {"id": "germany_winback", "start": date(2026, 10, 12), "end": date(2026, 10, 16),
     "what": "Win-back email to every past German customer, about half without marketing "
             "consent: unsubscribes, complaints and objection/erasure requests follow, many "
             "answered after the 30-day deadline."},
    {"id": "paypal_refunds", "start": date(2026, 11, 9), "end": date(2026, 11, 22),
     "what": "Some failed PayPal checkouts still took the money; refunds took 15-40 days "
             "(EU rule: 14)."},
]
EV = {e["id"]: e for e in EVENTS}


def active(event_id, day):
    e = EV[event_id]
    return e["start"] <= day <= e["end"]


# ---------------------------------------------------------------- reference data
COUNTRIES = {  # country: (weight, cities)
    "USA": (0.20, ["New York", "Chicago", "Austin", "Seattle"]),
    "Germany": (0.15, ["Berlin", "Munich", "Hamburg"]),
    "France": (0.12, ["Paris", "Lyon", "Marseille"]),
    "United Kingdom": (0.11, ["London", "Manchester", "Leeds"]),
    "Spain": (0.08, ["Madrid", "Barcelona", "Valencia"]),
    "Saudi Arabia": (0.08, ["Riyadh", "Jeddah", "Dammam"]),
    "UAE": (0.07, ["Dubai", "Abu Dhabi"]),
    "Morocco": (0.06, ["Casablanca", "Rabat", "Marrakesh"]),
    "India": (0.07, ["Mumbai", "Bangalore", "Delhi"]),
    "Japan": (0.06, ["Tokyo", "Osaka"]),
}
CHANNELS = {"web": 0.50, "mobile_app": 0.35, "marketplace": 0.15}
PAYMENTS = {"card": 0.60, "paypal": 0.25, "cash_on_delivery": 0.15}
ACQUISITION = {"organic": 0.35, "paid_search": 0.30, "social": 0.20, "referral": 0.15}
SEGMENTS = {"consumer": 0.85, "business": 0.15}
CATEGORY_WEIGHT = {"Electronics": 0.30, "Home": 0.25, "Accessories": 0.20,
                   "Sports": 0.15, "Stationery": 0.10}

PRODUCTS = [  # name, category, list price, unit cost
    ("Wireless Mouse", "Electronics", 24.99, 11.0), ("Mechanical Keyboard", "Electronics", 89.0, 41.0),
    ("USB-C Hub", "Electronics", 39.5, 15.0), ("Noise-Cancelling Headphones", "Electronics", 199.0, 98.0),
    ("Monitor 27\"", "Electronics", 329.0, 205.0), ("Webcam HD", "Electronics", 69.0, 30.0),
    ("Portable SSD 1TB", "Electronics", 119.0, 72.0), ("Bluetooth Speaker", "Electronics", 79.0, 34.0),
    ("Smartwatch", "Electronics", 249.0, 140.0), ("Phone Charger 65W", "Electronics", 29.0, 9.0),
    ("Desk Lamp", "Home", 34.0, 14.0), ("Office Chair", "Home", 249.0, 120.0),
    ("Coffee Mug", "Home", 12.5, 3.5), ("Standing Desk", "Home", 459.0, 260.0),
    ("Throw Blanket", "Home", 39.0, 15.0), ("Wall Clock", "Home", 29.0, 10.0),
    ("Plant Pot Set", "Home", 24.0, 8.0), ("Air Purifier", "Home", 179.0, 95.0),
    ("Backpack", "Accessories", 59.0, 22.0), ("Water Bottle", "Accessories", 19.0, 6.0),
    ("Laptop Sleeve", "Accessories", 29.0, 9.0), ("Sunglasses", "Accessories", 89.0, 25.0),
    ("Leather Wallet", "Accessories", 45.0, 14.0), ("Travel Organizer", "Accessories", 25.0, 8.0),
    ("Yoga Mat", "Sports", 35.0, 12.0), ("Dumbbell Set", "Sports", 99.0, 52.0),
    ("Running Belt", "Sports", 22.0, 7.0), ("Resistance Bands", "Sports", 18.0, 5.0),
    ("Fitness Tracker", "Sports", 129.0, 61.0), ("Foam Roller", "Sports", 27.0, 9.0),
    ("Notebook A5", "Stationery", 6.0, 1.5), ("Gel Pens (10)", "Stationery", 9.9, 2.8),
    ("Desk Organizer", "Stationery", 21.0, 7.0), ("Fountain Pen", "Stationery", 49.0, 18.0),
    ("Sticky Notes (12)", "Stationery", 8.5, 2.0), ("Planner 2026", "Stationery", 19.0, 6.0),
]

FIRST = ["Amina", "Youssef", "Lena", "Carlos", "Mei", "Omar", "Sara", "Jonas", "Priya", "Lucas",
         "Nora", "Hiro", "Fatima", "Noah", "Layla", "Ethan", "Chloe", "Ali", "Sofia", "Daniel",
         "Hana", "Mateo", "Aisha", "Leo", "Yuki", "Khalid", "Emma", "Ravi", "Ines", "Tom"]
LAST = ["Benali", "Smith", "Garcia", "Chen", "Muller", "Haddad", "Rossi", "Kim", "Dubois", "Silva",
        "Al-Harbi", "Johnson", "Schmidt", "Martin", "Tanaka", "Patel", "Lopez", "Brown", "Khan",
        "Moreau"]

SEASON = {1: 0.86, 2: 0.90, 3: 1.00, 4: 0.97, 5: 1.00, 6: 0.95,
          7: 0.93, 8: 0.91, 9: 1.00, 10: 1.05, 11: 1.22, 12: 1.30}
WEEKDAY = [1.00, 0.97, 0.98, 1.02, 1.08, 1.12, 0.90]   # Monday .. Sunday


def black_friday(year):
    """The Friday after the fourth Thursday of November."""

    first = date(year, 11, 1)
    thursdays = [first + timedelta(days=i) for i in range(30)
                 if (first + timedelta(days=i)).weekday() == 3]
    return thursdays[3] + timedelta(days=1)


def pick(rng, weights):
    keys = list(weights)
    return rng.choices(keys, weights=[weights[k] for k in keys])[0]


# ---------------------------------------------------------------- generation

def generate(seed=SEED):
    rng = random.Random(seed)
    products = [(i + 1, *p) for i, p in enumerate(PRODUCTS)]
    by_category = {}
    for pid, _name, category, price, _cost in products:
        by_category.setdefault(category, []).append((pid, price))

    customers = []          # (id, name, email, country, city, segment, acquisition, joined_on)
    loyal = []              # ids, repeated by how often they come back

    def new_customer(day, acquisition):
        cid = len(customers) + 1
        first, last = rng.choice(FIRST), rng.choice(LAST)
        country = pick(rng, {k: v[0] for k, v in COUNTRIES.items()})
        city = rng.choice(COUNTRIES[country][1])
        segment = pick(rng, SEGMENTS)
        email = f"{first.lower()}.{last.lower().replace('-', '')}{cid}@example.com"
        customers.append((cid, f"{first} {last}", email, country, city, segment, acquisition,
                          day.isoformat()))
        loyal.extend([cid] * rng.choice((1, 1, 2, 3, 5)))
        return cid

    for _ in range(600):    # customers from before the data starts
        new_customer(START - timedelta(days=rng.randint(30, 700)), pick(rng, ACQUISITION))

    orders, items = [], []
    fridays = {y: black_friday(y) for y in range(START.year, END.year + 1)}
    day = START
    while day <= END:
        years = (day - START).days / 365.25
        volume = 26 * (1.22 ** years) * SEASON[day.month] * WEEKDAY[day.weekday()]
        friday = fridays[day.year]
        big_sale = friday - timedelta(days=1) <= day <= friday + timedelta(days=3)
        if big_sale:
            volume *= 2.1
        candidates = max(0, round(volume * rng.uniform(0.88, 1.12)))
        for _ in range(candidates):
            is_new = rng.random() < 0.30
            acquisition = pick(rng, ACQUISITION) if is_new else None
            if is_new and acquisition == "paid_search" and active("paid_search_cut", day):
                if rng.random() < 0.75:
                    continue            # these people never found the shop
            channel = pick(rng, CHANNELS)
            if channel == "mobile_app" and active("app_outage", day) and rng.random() < 0.85:
                continue
            cid = new_customer(day, acquisition) if is_new else rng.choice(loyal)
            customer = customers[cid - 1]
            if customer[3] == "Germany" and active("germany_competitor", day):
                ramp = min(1.0, (day - EV["germany_competitor"]["start"]).days / 21)
                if rng.random() < 0.55 * ramp:
                    continue
            business = customer[5] == "business"
            basket = rng.choices((1, 2, 3, 4), weights=(20, 30, 25, 25) if business
                                 else (45, 30, 15, 10))[0]
            coupon, discount = None, 0.0
            if big_sale and rng.random() < 0.6:
                coupon, discount = "BLACKFRIDAY25", 0.25
            elif rng.random() < 0.12:
                coupon, discount = ("WELCOME10" if is_new else "SAVE10"), 0.10
            lines = {}
            for _ in range(basket):
                category = pick(rng, CATEGORY_WEIGHT)
                if (category == "Electronics" and active("electronics_stockout", day)
                        and rng.random() < 0.80):
                    continue
                price_factor = 1.0
                if category == "Home" and active("home_price_rise", day):
                    price_factor = 1.18
                    if rng.random() < 0.40:
                        continue
                pid, price = rng.choice(by_category[category])
                if pid in lines:
                    continue
                quantity = rng.choices((1, 2, 3), weights=(75, 18, 7))[0]
                if business:
                    quantity += rng.choice((0, 0, 1, 2))
                lines[pid] = (quantity, round(price * price_factor * (1 - discount), 2))
            if not lines:
                continue                # nothing they wanted could be bought
            payment = pick(rng, PAYMENTS)
            age = (END - day).days
            cancel = 0.50 if payment == "paypal" and active("paypal_failures", day) else 0.04
            if rng.random() < cancel:
                status = "cancelled"
            elif age < 3:
                status = "pending"
            elif age < 9:
                status = rng.choice(("shipped", "shipped", "pending"))
            else:
                status = "delivered"
            oid = len(orders) + 1
            orders.append((oid, cid, day.isoformat(), status, channel, payment, coupon))
            for pid, (quantity, unit) in lines.items():
                items.append((oid, pid, quantity, unit))
        day += timedelta(days=1)

    spend = []
    week = START - timedelta(days=START.weekday())
    while week <= END:
        years = (week - START).days / 365.25
        for channel, base in (("paid_search", 5200), ("social", 2600), ("referral", 600)):
            amount = base * (1.15 ** years) * rng.uniform(0.9, 1.1)
            if channel == "paid_search" and active("paid_search_cut", week + timedelta(days=3)):
                amount *= 0.30
            if week.month in (11, 12):
                amount *= 1.25
            spend.append((week.isoformat(), channel, round(amount, 2)))
        week += timedelta(days=7)

    data = {"customers": customers, "products": products, "orders": orders,
            "order_items": items, "marketing_spend": spend}
    data.update(operations(data, seed))
    data.update(cashflow(data, seed))
    data.update(requests(data, seed))
    return data


# ---------------------------------------------------------------- operations

COMPETITOR = "Nordkauf"               # the German competitor (fictional)
EU = {"Germany", "France", "Spain"}
CARRIERS = {"USA": "SwiftShip US", "Germany": "Rheinpost", "France": "Colis Rapide",
            "United Kingdom": "Royal Parcel", "Spain": "Envio Express",
            "Saudi Arabia": "Desert Express", "UAE": "Desert Express",
            "Morocco": "Atlas Livraison", "India": "IndiaPost Plus", "Japan": "Sakura Delivery"}
PROMISED_DAYS = {"USA": 3, "Germany": 2, "France": 3, "United Kingdom": 2, "Spain": 3,
                 "Saudi Arabia": 4, "UAE": 3, "Morocco": 5, "India": 5, "Japan": 3}
REVIEW_TEXT = {
    "good": ["Great quality, exactly as described.", "Fast delivery and well packed.",
             "Very happy with it, would buy again.", "Good value for the price.",
             "Works perfectly."],
    "ok": ["Does the job.", "Fine, nothing special.", "Decent, but the packaging was poor.",
           "OK for the price."],
    "bad": ["Stopped working after two weeks.", "Not as described.",
            "Poor quality for the money."],
    "late": ["Took far too long to arrive.", "Delivery was a week late and nobody told me.",
             "The product is fine but the delivery was very late."],
    "late_de": ["Die Lieferung kam viel zu spät. Parcel arrived 6 days late with ParcelOne.",
                "Delivery with the new carrier was late and the tracking never updated.",
                "Product fine, delivery terrible since you changed the carrier."],
    "price": ["Nice, but much more expensive than last year.",
              "Good product, but the new price is too high.",
              "Quality is the same, the price is not. Found it cheaper elsewhere."],
}
NPS_TEXT = {
    "promoter": ["Easy to order and fast delivery.", "Good prices and friendly support.",
                 "Always reliable.", "Great selection."],
    "passive": ["Fine overall.", "Delivery could be faster.", "Prices are OK.",
                "The app is a bit slow."],
    "detractor": ["Support took days to answer.", "Too expensive now.",
                  "My order arrived damaged.", "Hard to return items."],
    "late_de": ["Deliveries are late since the carrier change.",
                f"{COMPETITOR} delivers next day for free, you take a week.",
                "Tracking with ParcelOne is useless and the parcel was late."],
    "competitor_de": [f"{COMPETITOR} is cheaper and delivers next day.",
                      f"I now order most things from {COMPETITOR}.",
                      f"Why should I wait three days when {COMPETITOR} delivers tomorrow?"],
    "payment": ["PayPal kept failing at checkout, so I gave up.",
                "Payment failed three times, I ordered somewhere else."],
    "price": ["Your Home prices went up a lot.", "Home items are much more expensive now."],
}
BUSINESS_LOG = [  # logged_on, start, end, area, kind, title, details
    (date(2024, 6, 3), date(2024, 6, 3), date(2024, 6, 3), "website", "incident",
     "Website search slow for three hours", "Search index rebuild; checkout not affected."),
    (date(2024, 10, 14), date(2024, 10, 14), None, "logistics", "decision",
     "New warehouse management system live", "Planned go-live; no delays reported."),
    (date(2025, 1, 15), date(2025, 1, 15), None, "marketing", "decision",
     "Newsletter template refreshed", "New layout for the weekly newsletter."),
    (date(2025, 3, 12), date(2025, 3, 10), date(2025, 4, 6), "supply", "incident",
     "Electronics supplier shipments held at port",
     "Most Electronics items out of stock until the containers cleared customs."),
    (date(2025, 7, 14), date(2025, 7, 14), date(2025, 7, 27), "mobile_app", "incident",
     "Mobile app 5.2 crashes at checkout",
     "Release 5.2 crashed on payment for most Android and iOS users; fixed in 5.2.3."),
    (date(2025, 10, 2), date(2025, 10, 2), date(2025, 10, 2), "payments", "incident",
     "Card 3-D Secure outage, 40 minutes", "Customers could retry; few orders lost."),
    (date(2025, 11, 20), date(2025, 11, 27), date(2025, 12, 1), "marketing", "decision",
     "Black Friday campaign approved", "25% off with BLACKFRIDAY25."),
    (date(2026, 1, 20), date(2026, 2, 1), None, "pricing", "decision",
     "Home category prices up 18%", "Supplier costs rose; competitors did not follow."),
    (date(2026, 3, 10), date(2026, 3, 10), None, "support", "decision",
     "Two agents added to customer service", "Ticket volume growth."),
    (date(2026, 4, 24), date(2026, 5, 1), date(2026, 6, 30), "marketing", "decision",
     "Paid search budget cut by 70% for May and June",
     "Budget moved to brand campaigns for two months."),
    (date(2026, 6, 1), date(2026, 6, 1), None, "marketing", "decision",
     "Loyalty programme pilot in the UAE", "Points on every order for UAE customers."),
    (date(2026, 8, 10), date(2026, 8, 15), None, "logistics", "decision",
     "Germany: carrier changed from Rheinpost to ParcelOne",
     "ParcelOne is 22% cheaper per parcel."),
    (date(2026, 9, 20), date(2026, 9, 1), None, "market", "news",
     f"{COMPETITOR} launched its online shop in Germany",
     "Free next-day delivery and prices about 12% below ours on Electronics and Home."),
    (date(2026, 10, 5), date(2026, 10, 5), None, "pricing", "decision",
     "Sports category price check: unchanged", "Our prices are in line with the market."),
    (date(2026, 10, 9), date(2026, 10, 12), date(2026, 10, 16), "marketing", "decision",
     "Germany win-back email to all past customers",
     f"Sent to the full German customer list to win customers back from {COMPETITOR}."),
    (date(2026, 10, 28), date(2026, 10, 27), date(2026, 10, 27), "privacy", "incident",
     "Customer email list shared with an agency without a data processing agreement",
     "Marketing sent a spreadsheet of German customer emails to BrightReach (agency) "
     "for the win-back campaign; no DPA signed."),
    (date(2026, 11, 10), date(2026, 11, 9), date(2026, 11, 22), "payments", "incident",
     "PayPal checkout timeouts", "Gateway errors PP-TIMEOUT and PP-5XX at the provider; "
     "about half of PayPal payments failed."),
    (date(2026, 12, 1), date(2026, 11, 23), None, "payments", "incident",
     "Refunds for failed PayPal checkouts delayed",
     "Payments taken for failed checkouts are refunded by hand; backlog of several weeks."),
    (date(2026, 12, 7), date(2026, 12, 7), None, "compliance", "news",
     "Data protection authority asks about marketing email complaints",
     "Letter from the Hamburg data protection authority after customer complaints about "
     "the October win-back email; answer due within four weeks."),
    # Finance (see cashflow()).
    (date(2025, 4, 7), date(2025, 4, 8), None, "finance", "decision",
     "Electronics restock paid in advance",
     "After the stock-out VoltSupply asked for payment up front for the bulk restock."),
    (date(2025, 9, 15), date(2025, 9, 15), None, "finance", "decision",
     "New bank account fee plan", "Lower monthly fees; no other change."),
    (date(2026, 3, 1), date(2026, 3, 1), None, "finance", "decision",
     "Credit line of $250,000 agreed with the bank",
     "Drawn automatically when cash falls below $60,000; interest 9% a year."),
    (date(2026, 6, 25), date(2026, 7, 1), date(2026, 9, 1), "finance", "decision",
     "Warehouse automation project approved",
     "$300,000 in two payments of $150,000, in July and September."),
    (date(2026, 8, 3), date(2026, 8, 3), None, "finance", "decision",
     "Accounts payable moved to a new finance system",
     "Several supplier invoices were paid late during the switch."),
    (date(2026, 9, 25), date(2026, 9, 30), date(2026, 9, 30), "finance", "decision",
     "Dividend of $250,000 paid to the owners", "Approved by the owners at the annual meeting."),
    (date(2026, 9, 28), date(2026, 10, 1), None, "finance", "news",
     "VoltSupply shortens payment terms from 60 to 30 days",
     "Our main Electronics supplier, after several invoices were paid late in August and "
     "September."),
    (date(2026, 11, 13), date(2026, 11, 12), None, "finance", "incident",
     "PayPal holds a 25% reserve on payouts",
     "After the spike in failed and refunded payments PayPal keeps 25% of each payout for "
     "60 days."),
]


def operations(data, seed):
    rng = random.Random(seed + 7)       # its own stream: the sales tables do not change
    customers, products, orders = data["customers"], data["products"], data["orders"]
    category = {p[0]: p[2] for p in products}
    lines = {}
    for oid, pid, quantity, _unit in data["order_items"]:
        lines.setdefault(oid, []).append(pid)

    # Marketing consent (GDPR in the EU: fewer opt-ins).
    data["customers"] = customers = [
        c + (rng.random() < (0.45 if c[3] in EU else 0.65),) for c in customers]
    country = {c[0]: c[3] for c in customers}
    joined = sorted((date.fromisoformat(c[7]), c[0]) for c in customers)
    join_days = [d for d, _ in joined]

    def someone(day):
        return joined[rng.randrange(max(1, bisect.bisect_right(join_days, day)))][1]

    payments, shipments, tickets, reviews, nps, refunds = [], [], [], [], [], []
    totals = {}
    for oid, pid, quantity, unit in data["order_items"]:
        totals[oid] = totals.get(oid, 0.0) + quantity * unit
    quality = {p[0]: rng.uniform(3.7, 4.6) for p in products}
    fridays = {y: black_friday(y) for y in range(START.year, END.year + 1)}

    def ticket(cid, oid, day, topic):
        tickets.append([len(tickets) + 1, cid, oid, day, topic])

    for oid, cid, ordered, status, channel, method, _coupon in orders:
        day = date.fromisoformat(ordered)
        where = country[cid]
        # ---- payment attempts
        failed_checkout = False
        if method != "cash_on_delivery":
            provider = "PayPal" if method == "paypal" else "CardPay"
            if status == "cancelled" and method == "paypal" and active("paypal_failures", day) \
                    and rng.random() < 0.92:
                failed_checkout = True
                for _ in range(rng.choice((1, 2, 2, 3))):
                    payments.append((day, oid, method, provider, "failed", rng.choices(
                        ("PP-TIMEOUT", "PP-5XX", "PP-DECLINED"), (50, 35, 15))[0]))
            else:
                if rng.random() < 0.03 or (status == "cancelled" and rng.random() < 0.3):
                    code = rng.choice(("PP-DECLINED",) if method == "paypal" else
                                      ("DECLINED", "INSUFFICIENT_FUNDS", "3DS_FAILED"))
                    payments.append((day, oid, method, provider, "failed", code))
                    failed_checkout = status == "cancelled"
                if not failed_checkout:
                    payments.append((day, oid, method, provider, "succeeded", None))
        if failed_checkout:
            # A timeout after the money was taken: the refund is done by hand.
            if active("paypal_refunds", day) and rng.random() < 0.3:
                days = rng.randint(15, 40)
                refunds.append((oid, day + timedelta(days=1), days, round(totals.get(oid, 0), 2),
                                "failed_checkout"))
            if rng.random() < 0.6:
                ticket(cid, oid, day + timedelta(days=rng.choice((0, 0, 1))), "payment_problem")
            if rng.random() < 0.2:
                nps.append((cid, day + timedelta(days=3), rng.randint(0, 4),
                            rng.choice(NPS_TEXT["payment"])))
            continue
        # ---- shipments
        if status == "cancelled" and method != "cash_on_delivery":
            refunds.append((oid, day + timedelta(days=rng.choice((0, 1))), rng.randint(2, 7),
                            round(totals.get(oid, 0), 2), "order_cancelled"))
        if status not in ("shipped", "delivered"):
            continue
        carrier = CARRIERS[where]
        new_carrier = where == "Germany" and day >= EV["germany_carrier"]["start"]
        if new_carrier:
            carrier = "ParcelOne"
        shipped = day + timedelta(days=rng.choice((0, 1, 1, 2)))
        promised = day + timedelta(days=PROMISED_DAYS[where] + 2)
        late_chance = 0.30 if new_carrier else 0.06
        if day.month in (11, 12):
            late_chance += 0.03
        friday = fridays[day.year]
        if friday - timedelta(days=1) <= day <= friday + timedelta(days=4):
            late_chance += 0.08
        late = rng.random() < late_chance
        transit = (PROMISED_DAYS[where] + rng.randint(2, 6)) if late else \
            max(1, PROMISED_DAYS[where] - rng.choice((0, 0, 1)))
        delivered = shipped + timedelta(days=transit)
        late = delivered > promised
        if status == "shipped" or delivered > END:
            shipments.append((oid, carrier, shipped, promised, None, "in_transit"))
            continue
        shipments.append((oid, carrier, shipped, promised, delivered, "delivered"))
        # ---- tickets about the order
        if late and rng.random() < (0.55 if new_carrier else 0.40):
            ticket(cid, oid, promised + timedelta(days=rng.randint(1, 3)), "late_delivery")
        if rng.random() < 0.012:
            ticket(cid, oid, delivered + timedelta(days=rng.randint(0, 2)), "damaged_item")
        if rng.random() < 0.02:
            ticket(cid, oid, delivered + timedelta(days=rng.randint(1, 14)), "return_request")
        if rng.random() < 0.006:
            ticket(cid, oid, day, "product_question")
        home = [pid for pid in lines.get(oid, []) if category[pid] == "Home"]
        pricey = bool(home) and active("home_price_rise", day)
        if pricey and rng.random() < 0.04:
            ticket(cid, oid, day + timedelta(days=rng.randint(0, 5)), "price_complaint")
        # ---- reviews
        for pid in lines.get(oid, []):
            if rng.random() >= 0.07:
                continue
            score = quality[pid] + rng.gauss(0, 0.9)
            reason = None
            if late:
                score -= 1.4
                reason = "late_de" if new_carrier else "late"
            if category[pid] == "Home" and active("home_price_rise", day):
                score -= 0.7
                reason = reason or ("price" if rng.random() < 0.6 else None)
            rating = max(1, min(5, round(score)))
            band = reason or ("good" if rating >= 4 else "ok" if rating == 3 else "bad")
            reviews.append((pid, cid, oid, delivered + timedelta(days=rng.randint(2, 20)),
                            rating, rng.choice(REVIEW_TEXT[band])))
        # ---- NPS survey a week after delivery
        if rng.random() < 0.05:
            score = rng.choices(range(11), (2, 1, 2, 2, 3, 5, 7, 12, 22, 22, 22))[0]
            reason = None
            if late:
                score -= 3
                reason = "late_de" if new_carrier else None
            if where == "Germany" and active("germany_competitor", day) and rng.random() < 0.5:
                score -= 3
                reason = reason or "competitor_de"
            if pricey:
                score -= 2
                reason = reason or "price"
            score = max(0, min(10, score))
            band = reason or ("promoter" if score >= 9 else "passive" if score >= 7
                              else "detractor")
            nps.append((cid, delivered + timedelta(days=7), score, rng.choice(NPS_TEXT[band])))

    # ---- tickets without an order
    day = START
    while day <= END:
        for topic, per_day in (("account_access", 2.5), ("product_question", 1.5),
                               ("app_problem", 0.8), ("out_of_stock", 0.5)):
            rate = per_day * (1.2 ** ((day - START).days / 365.25))
            if topic == "app_problem" and active("app_outage", day):
                rate = 45
            if topic == "out_of_stock" and active("electronics_stockout", day):
                rate = 20
            for _ in range(_poisson(rng, rate)):
                ticket(someone(day), None, day, topic)
        if active("home_price_rise", day) and day <= date(2026, 4, 30):
            for _ in range(_poisson(rng, 3)):
                ticket(someone(day), None, day, "price_complaint")
        if active("germany_competitor", day):
            for _ in range(_poisson(rng, 2.5)):
                germans = [c for c in (someone(day) for _ in range(8)) if country[c] == "Germany"]
                if germans:
                    ticket(germans[0], None, day, "price_match_request")
        day += timedelta(days=1)

    # ---- ticket handling: slower when support is overloaded
    per_day = {}
    for t in tickets:
        per_day[t[3]] = per_day.get(t[3], 0) + 1
    typical = sorted(per_day.values())[len(per_day) // 2]
    unhappy = {"late_delivery": 1.0, "payment_problem": 1.0, "price_complaint": 1.2,
               "price_match_request": 0.8, "app_problem": 0.9, "damaged_item": 0.8,
               "out_of_stock": 0.7}
    finished_tickets = []
    for tid, cid, oid, opened, topic in sorted(tickets, key=lambda t: t[3]):
        if opened > END:
            continue
        load = per_day.get(opened, typical) / max(typical, 1)
        hours = round(rng.lognormvariate(math.log(9), 0.7) * max(1.0, load ** 1.3), 1)
        open_now = (END - opened).days < 4 and rng.random() < 0.5
        score = 4.3 - unhappy.get(topic, 0.2) - min(2.0, hours / 48) + rng.gauss(0, 0.7)
        satisfaction = None if open_now or rng.random() < 0.35 else max(1, min(5, round(score)))
        finished_tickets.append((len(finished_tickets) + 1, cid, oid, opened,
                                 rng.choices(("email", "chat", "phone"), (5, 4, 2))[0], topic,
                                 "open" if open_now else "resolved",
                                 None if open_now else hours, satisfaction))

    # ---- competitor prices (their price as % of ours) and weekly stock
    prices, stock = [], []
    week = START - timedelta(days=START.weekday())
    while week <= END:
        for where in COUNTRIES:
            for cat in CATEGORY_WEIGHT:
                index = 100 + rng.uniform(-3, 3)
                if cat == "Home" and week + timedelta(days=3) >= EV["home_price_rise"]["start"]:
                    index = 100 / 1.18 + rng.uniform(-2, 2)
                prices.append((week, where, cat, "MarketHub", round(index, 1)))
                if where == "Germany" and week + timedelta(days=6) >= \
                        EV["germany_competitor"]["start"]:
                    base = 88 if cat in ("Electronics", "Home") else 95
                    if cat == "Home" and week >= EV["home_price_rise"]["start"]:
                        base = 80
                    prices.append((week, where, cat, COMPETITOR, round(base + rng.uniform(-2, 2),
                                                                        1)))
        for pid, _name, cat, _price, _cost in products:
            out = 0
            stockout = active("electronics_stockout", week + timedelta(days=3))
            if cat == "Electronics" and stockout and rng.random() < 0.8:
                out = rng.randint(5, 7)
            elif rng.random() < 0.03:
                out = rng.randint(1, 2)
            units = 0 if out >= 7 else max(0, round(rng.gauss(140, 35) * (1 - out / 7)))
            stock.append((week, pid, units, out))
        week += timedelta(days=7)

    # ---- marketing sends (a weekly newsletter sample, campaigns) and privacy requests
    consent = {c[0]: c[8] for c in customers}
    sends, requests = [], []

    def send(cid, day, channel, campaign):
        ok = consent[cid]
        winback = campaign == "Germany win-back"
        unsub = rng.random() < ((0.14 if not ok else 0.02) if winback else 0.004)
        complaint = rng.random() < ((0.05 if not ok else 0.003) if winback else 0.0005)
        sends.append((cid, day, channel, campaign, ok, rng.random() < (0.18 if winback else 0.25),
                      unsub, complaint))
        if winback and not ok and (unsub or complaint) and rng.random() < 0.6:
            requests.append((cid, day + timedelta(days=rng.randint(1, 14)),
                             rng.choice(("objection_to_marketing", "objection_to_marketing",
                                         "erasure", "access"))))

    opted = [c[0] for c in customers if c[8]]
    week = START - timedelta(days=START.weekday())
    while week <= END:
        known = bisect.bisect_right(join_days, week)
        pool = [cid for d, cid in joined[:known] if consent[cid]] or opted
        for cid in rng.sample(pool, min(120, len(pool))):
            send(cid, week + timedelta(days=1), "email", "Weekly newsletter")
        week += timedelta(days=7)
    for year in range(START.year, END.year + 1):
        friday = black_friday(year)
        if friday > END:
            continue
        for cid in rng.sample(opted, min(400, len(opted))):
            send(cid, friday - timedelta(days=2), "sms", f"Black Friday {year}")
    recent = {cid for _oid, cid, ordered, *_rest in orders
              if date(2025, 4, 12) <= date.fromisoformat(ordered) <= date(2026, 10, 11)}
    for cid in sorted(recent):
        if country[cid] == "Germany":
            send(cid, EV["germany_winback"]["start"] + timedelta(days=rng.randint(0, 4)),
                 "email", "Germany win-back")
    day = START
    while day <= END:
        for _ in range(_poisson(rng, 0.4)):
            requests.append((someone(day), day, rng.choices(
                ("access", "erasure", "objection_to_marketing", "rectification"),
                (4, 3, 2, 1))[0]))
        day += timedelta(days=1)
    privacy = []
    for cid, received, kind in sorted(requests, key=lambda r: r[1]):
        if received > END:
            continue
        backlog = date(2026, 10, 12) <= received <= date(2026, 12, 18)
        done = received + timedelta(days=rng.randint(12, 50) if backlog else rng.randint(3, 20))
        privacy.append((len(privacy) + 1, cid, received, kind, received + timedelta(days=30),
                        done if done <= END else None))

    return {
        "marketing_sends": [(i + 1, *m) for i, m in enumerate(sorted(sends, key=lambda m: m[1]))],
        "privacy_requests": privacy,
        "refunds": [(i + 1, *r) for i, r in enumerate(
            sorted(((oid, req, req + timedelta(days=14),
                     req + timedelta(days=days) if req + timedelta(days=days) <= END else None,
                     amount, reason) for oid, req, days, amount, reason in refunds
                    if req <= END), key=lambda r: r[1]))],
        "payment_attempts": [(i + 1, *p) for i, p in enumerate(payments)],
        "shipments": shipments,
        "support_tickets": finished_tickets,
        "product_reviews": [(i + 1, *r) for i, r in enumerate(
            sorted((r for r in reviews if r[3] <= END), key=lambda r: r[3]))],
        "nps_responses": [(i + 1, *r) for i, r in enumerate(
            sorted((r for r in nps if r[1] <= END), key=lambda r: r[1]))],
        "competitor_prices": prices,
        "stock_levels": stock,
        "business_log": [(i + 1, *entry) for i, entry in enumerate(BUSINESS_LOG)],
    }


# ---------------------------------------------------------------- cash flow

SUPPLIERS = {"Electronics": "VoltSupply", "Home": "Casa Goods", "Accessories": "CarryAll Ltd",
             "Sports": "FitSource", "Stationery": "PaperWorks"}
CREDIT_LINE = (date(2026, 3, 1), 250_000.0)         # agreed on, limit
START_CASH = 140_000.0
MIN_CASH, REPAY_ABOVE = 60_000.0, 180_000.0


# What customers ask the shop for (surveys, chat, reviews, email): the
# requests behind "what do customers need?". Base weights, then the events
# move them: tracking and next-day delivery in Germany after the carrier
# change and the competitor, price match on Home after the price rise, other
# ways to pay after the PayPal failures, fewer loyalty requests in the UAE
# once the loyalty pilot started.
REQUESTS = {"easier returns": 0.20, "faster delivery": 0.13, "delivery tracking": 0.09,
            "pay later option": 0.08, "more payment options": 0.07, "price match": 0.09,
            "loyalty points": 0.08, "gift wrapping": 0.06, "bigger product range": 0.08,
            "support in Arabic": 0.04, "free next-day delivery": 0.04,
            "restock alerts": 0.04}
REQUEST_SOURCES = {"survey": 0.35, "support chat": 0.30, "review": 0.20, "email": 0.15}


def requests(data, seed):
    rng = random.Random(seed + 13)      # its own stream: no other table changes
    country = {c[0]: c[3] for c in data["customers"]}
    category = {p[0]: p[2] for p in data["products"]}
    first_item = {}
    for oid, pid, _q, _u in data["order_items"]:
        first_item.setdefault(oid, pid)
    rows = []
    for oid, cid, ordered, status, channel, method, _coupon in data["orders"]:
        day = date.fromisoformat(ordered)
        where, cat = country[cid], category.get(first_item.get(oid))
        weights = dict(REQUESTS)
        if where not in ("UAE", "Saudi Arabia", "Morocco"):
            weights["support in Arabic"] = 0.0
        if where == "Germany" and day >= EV["germany_carrier"]["start"]:
            weights["delivery tracking"] *= 5
            weights["faster delivery"] *= 2
        if where == "Germany" and day >= EV["germany_competitor"]["start"]:
            weights["free next-day delivery"] *= 6
            weights["price match"] *= 2.5
        if cat == "Home" and day >= EV["home_price_rise"]["start"]:
            weights["price match"] *= 4
        if cat == "Electronics" and active("electronics_stockout", day):
            weights["restock alerts"] *= 8
        if method == "paypal" and day >= EV["paypal_failures"]["start"]:
            weights["more payment options"] *= 5
            weights["pay later option"] *= 2.5
        if where == "UAE" and day >= date(2026, 6, 1):
            weights["loyalty points"] *= 0.2
        unhappy = status == "cancelled" or (where == "Germany"
                                            and day >= EV["germany_carrier"]["start"])
        if rng.random() >= (0.11 if unhappy else 0.06):
            continue
        asked = min(END, day + timedelta(days=rng.randint(1, 20)))
        request = rng.choices(list(weights), list(weights.values()))[0]
        source = rng.choices(list(REQUEST_SOURCES), list(REQUEST_SOURCES.values()))[0]
        rows.append([len(rows) + 1, asked, cid, where, source, request,
                     cat if request in ("price match", "bigger product range",
                                        "restock alerts") else None])
    rows.sort(key=lambda r: r[1])
    for number, row in enumerate(rows, 1):
        row[0] = number
    return {"customer_requests": [tuple(r) for r in rows]}


def cashflow(data, seed):
    """Daily cash: receipts from the orders, refunds, supplier invoices on
    their terms, marketing, payroll, rent, shipping, fees, taxes and the
    credit line (drawn below MIN_CASH). Its own random stream."""

    rng = random.Random(seed + 11)
    cost = {p[0]: p[4] for p in data["products"]}
    category = {p[0]: p[2] for p in data["products"]}
    totals, cogs = {}, {}
    for oid, pid, quantity, unit in data["order_items"]:
        totals[oid] = totals.get(oid, 0.0) + quantity * unit
    delivered = {s[0]: s[4] for s in data["shipments"] if s[4]}
    refunded = {r[1] for r in data["refunds"]}
    order_day, sold = {}, set()
    moves = {}                     # (day, category, counterparty) -> amount

    def move(day, name, amount, who=""):
        if day > END or abs(amount) < 0.005:
            return
        moves[(day, name, who)] = moves.get((day, name, who), 0.0) + amount

    paypal_held = []               # (release day, amount)
    reserve_from = date(2026, 11, 12)
    for oid, cid, ordered, status, channel, method, _coupon in data["orders"]:
        day = date.fromisoformat(ordered)
        order_day[oid] = day
        if status != "cancelled":
            sold.add(oid)
        if status == "cancelled" and oid not in refunded:
            continue               # never paid (or paid cash on delivery: nothing)
        amount = totals.get(oid, 0.0)
        if channel == "marketplace":
            payout = day + timedelta(days=14 - day.weekday() % 14 + 7)
            move(payout, "marketplace payouts", amount * 0.85, "Marketplace")
            continue
        if method == "cash_on_delivery":
            if oid in delivered:
                move(delivered[oid] + timedelta(days=2), "cash on delivery collected", amount * 0.98,
                     "Carriers")
            continue
        if method == "paypal":
            net = amount * (1 - 0.029)
            if day >= reserve_from:
                paypal_held.append((day + timedelta(days=61), net * 0.25))
                net *= 0.75
            move(day + timedelta(days=1), "card and PayPal receipts", net, "PayPal")
        else:
            move(day + timedelta(days=2), "card and PayPal receipts", amount * (1 - 0.018),
                 "CardPay")
    for release, held in paypal_held:
        move(release, "card and PayPal receipts", held, "PayPal")
    for _rid, oid, _req, _due, refunded_on, amount, _reason in data["refunds"]:
        if refunded_on:
            move(refunded_on, "refunds paid", -amount, "Customers")

    # Supplier invoices: every Monday, the cost of last week's units per category.
    for oid, pid, quantity, _unit in data["order_items"]:
        if oid in sold:
            week = order_day[oid] - timedelta(days=order_day[oid].weekday())
            key = (week, category[pid])
            cogs[key] = cogs.get(key, 0.0) + quantity * cost[pid]
    invoices = []
    for (week, cat), amount in sorted(cogs.items()):
        invoice_on = week + timedelta(days=7)
        supplier = SUPPLIERS[cat]
        terms = 30
        if cat == "Electronics":
            terms = 30 if invoice_on >= date(2026, 10, 1) else 60
        amount = round(amount * rng.uniform(0.95, 1.08), 2)
        due = invoice_on + timedelta(days=terms)
        paid = due
        if date(2026, 7, 20) <= due <= date(2026, 9, 30) and rng.random() < 0.6:
            paid = due + timedelta(days=rng.randint(8, 21))      # the new finance system
        invoices.append([supplier, cat, invoice_on, terms, due, paid, amount, "weekly stock"])
    restock = date(2025, 4, 8)                                 # after the stock-out, prepaid
    invoices.append(["VoltSupply", "Electronics", restock, 0, restock, restock, 185_000.0,
                     "restock after stock-out (prepaid)"])
    for year in range(START.year, END.year + 1):               # Black Friday stock
        invoice_on = date(year, 10, 5)
        weekly = sum(a for (w, c), a in cogs.items() if w.year == year and w.month == 9) / 4.3
        invoices.append(["VoltSupply", "Electronics", invoice_on, 30,
                         invoice_on + timedelta(days=30), invoice_on + timedelta(days=30),
                         round(weekly * 3.0, 2), "Black Friday stock"])
    for supplier, _cat, _inv, _terms, _due, paid, amount, _note in invoices:
        move(paid, "supplier payments", -amount, supplier)

    move(date(2026, 7, 1), "capital spending", -150_000.0, "Warehouse automation")
    move(date(2026, 9, 1), "capital spending", -150_000.0, "Warehouse automation")
    move(date(2026, 9, 30), "dividend", -250_000.0, "Owners")
    for week, channel, amount in data["marketing_spend"]:
        move(date.fromisoformat(week) if isinstance(week, str) else week, "marketing", -amount,
             channel.replace("_", " "))
    carriers = {}
    for oid, carrier, shipped, *_rest in data["shipments"]:
        week = shipped - timedelta(days=shipped.weekday()) + timedelta(days=14)
        rate = 4.70 if carrier == "ParcelOne" else 6.0
        carriers[(week, carrier)] = carriers.get((week, carrier), 0.0) + rate
    for (week, carrier), amount in carriers.items():
        move(week, "shipping", -amount, carrier)
    month = date(START.year, START.month, 1)
    while month <= END:
        years = (month - START).days / 365.25
        move(month.replace(day=25), "payroll", -round(24_000 * (1.06 ** years), 2), "Staff")
        move(month, "rent and running costs", -round(6_500 * (1.04 ** years)
                                                     * rng.uniform(0.95, 1.1), 2), "Various")
        if month.month in (1, 4, 7, 10):                       # taxes for the last quarter
            q_end = month - timedelta(days=1)
            q_start = date(q_end.year, ((q_end.month - 1) // 3) * 3 + 1, 1)
            if q_start >= START:
                revenue = sum(totals[o[0]] for o in data["orders"] if o[3] != "cancelled"
                              and q_start <= date.fromisoformat(o[2]) <= q_end)
                move(month.replace(day=20), "taxes", -round(revenue * 0.035, 2), "Tax office")
        month = date(month.year + (month.month == 12), month.month % 12 + 1, 1)

    # Day by day: the balance, the credit line and interest.
    by_day = {}
    for (day, name, who), amount in moves.items():
        by_day.setdefault(day, []).append((name, who, amount))
    cash, drawn, rows, balance = START_CASH, 0.0, [], []
    day = START
    while day <= END:
        for name, who, amount in by_day.get(day, []):
            cash += amount
            rows.append((day, name, who, round(amount, 2)))
        limit = CREDIT_LINE[1] if day >= CREDIT_LINE[0] else 0.0
        if day.day == 1 and drawn:
            interest = round(drawn * 0.09 / 12, 2)
            cash -= interest
            rows.append((day, "interest", "Bank", -interest))
        if cash < MIN_CASH and drawn < limit:
            need = min(limit - drawn, round(MIN_CASH - cash + 40_000, -3))
            drawn += need
            cash += need
            rows.append((day, "credit line drawn", "Bank", need))
        elif cash > REPAY_ABOVE and drawn:
            back = min(drawn, round(cash - REPAY_ABOVE + 20_000, -3))
            drawn -= back
            cash -= back
            rows.append((day, "credit line repaid", "Bank", -back))
        held = sum(a for release, a in paypal_held if release > day and
                   release - timedelta(days=61) <= day)
        balance.append((day, round(cash, 2), round(drawn, 2), limit, round(held, 2)))
        day += timedelta(days=1)
    return {
        "cash_movements": [(i + 1, *r) for i, r in enumerate(rows)],
        "cash_balance": balance,
        "supplier_invoices": [(i + 1, *inv) for i, inv in enumerate(
            sorted(invoices, key=lambda inv: inv[2])) if inv[2] <= END],
    }


def _poisson(rng, mean):
    """A Poisson count (Knuth; the means here are small)."""

    if mean > 30:
        return max(0, round(rng.gauss(mean, math.sqrt(mean))))
    limit, k, product = math.exp(-mean), 0, rng.random()
    while product > limit:
        k += 1
        product *= rng.random()
    return k


# ---------------------------------------------------------------- writers

TABLES = """
CREATE TABLE customers (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT UNIQUE NOT NULL,
    country TEXT NOT NULL,
    city TEXT NOT NULL,
    segment TEXT NOT NULL CHECK (segment IN ('consumer','business')),
    acquisition_channel TEXT NOT NULL,
    joined_on DATE NOT NULL,
    marketing_opt_in BOOLEAN NOT NULL
);
CREATE TABLE products (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    price {money} NOT NULL,
    unit_cost {money} NOT NULL
);
CREATE TABLE orders (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    ordered_on DATE NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending','shipped','delivered','cancelled')),
    channel TEXT NOT NULL,
    payment_method TEXT NOT NULL,
    coupon_code TEXT
);
CREATE TABLE order_items (
    order_id INTEGER NOT NULL REFERENCES orders(id),
    product_id INTEGER NOT NULL REFERENCES products(id),
    quantity INTEGER NOT NULL,
    unit_price {money} NOT NULL,
    PRIMARY KEY (order_id, product_id)
);
CREATE TABLE marketing_spend (
    week_start DATE NOT NULL,
    channel TEXT NOT NULL,
    spend {money} NOT NULL,
    PRIMARY KEY (week_start, channel)
);
CREATE TABLE payment_attempts (
    id INTEGER PRIMARY KEY,
    attempted_on DATE NOT NULL,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    payment_method TEXT NOT NULL,
    provider TEXT NOT NULL,
    result TEXT NOT NULL CHECK (result IN ('succeeded','failed')),
    error_code TEXT
);
CREATE TABLE shipments (
    order_id INTEGER PRIMARY KEY REFERENCES orders(id),
    carrier TEXT NOT NULL,
    shipped_on DATE NOT NULL,
    promised_on DATE NOT NULL,
    delivered_on DATE,
    status TEXT NOT NULL CHECK (status IN ('in_transit','delivered'))
);
CREATE TABLE support_tickets (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    order_id INTEGER REFERENCES orders(id),
    opened_on DATE NOT NULL,
    contact_channel TEXT NOT NULL,
    topic TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('open','resolved')),
    resolution_hours {money},
    satisfaction INTEGER CHECK (satisfaction BETWEEN 1 AND 5)
);
CREATE TABLE product_reviews (
    id INTEGER PRIMARY KEY,
    product_id INTEGER NOT NULL REFERENCES products(id),
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    order_id INTEGER NOT NULL REFERENCES orders(id),
    reviewed_on DATE NOT NULL,
    rating INTEGER NOT NULL CHECK (rating BETWEEN 1 AND 5),
    comment TEXT
);
CREATE TABLE nps_responses (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    responded_on DATE NOT NULL,
    score INTEGER NOT NULL CHECK (score BETWEEN 0 AND 10),
    comment TEXT
);
CREATE TABLE competitor_prices (
    week_start DATE NOT NULL,
    country TEXT NOT NULL,
    category TEXT NOT NULL,
    competitor TEXT NOT NULL,
    price_index {money} NOT NULL,
    PRIMARY KEY (week_start, country, category, competitor)
);
CREATE TABLE stock_levels (
    week_start DATE NOT NULL,
    product_id INTEGER NOT NULL REFERENCES products(id),
    units_on_hand INTEGER NOT NULL,
    days_out_of_stock INTEGER NOT NULL,
    PRIMARY KEY (week_start, product_id)
);
CREATE TABLE business_log (
    id INTEGER PRIMARY KEY,
    logged_on DATE NOT NULL,
    starts_on DATE NOT NULL,
    ends_on DATE,
    area TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('incident','decision','news')),
    title TEXT NOT NULL,
    details TEXT
);
CREATE TABLE marketing_sends (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    sent_on DATE NOT NULL,
    channel TEXT NOT NULL,
    campaign TEXT NOT NULL,
    had_consent BOOLEAN NOT NULL,
    opened BOOLEAN NOT NULL,
    unsubscribed BOOLEAN NOT NULL,
    complained BOOLEAN NOT NULL
);
CREATE TABLE privacy_requests (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    received_on DATE NOT NULL,
    kind TEXT NOT NULL,
    due_on DATE NOT NULL,
    completed_on DATE
);
CREATE TABLE refunds (
    id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    requested_on DATE NOT NULL,
    due_on DATE NOT NULL,
    refunded_on DATE,
    amount {money} NOT NULL,
    reason TEXT NOT NULL
);
CREATE TABLE cash_movements (
    id INTEGER PRIMARY KEY,
    day DATE NOT NULL,
    category TEXT NOT NULL,
    counterparty TEXT NOT NULL,
    amount {money} NOT NULL
);
CREATE TABLE cash_balance (
    day DATE PRIMARY KEY,
    cash_on_hand {money} NOT NULL,
    credit_line_drawn {money} NOT NULL,
    credit_line_limit {money} NOT NULL,
    paypal_reserve_held {money} NOT NULL
);
CREATE TABLE supplier_invoices (
    id INTEGER PRIMARY KEY,
    supplier TEXT NOT NULL,
    category TEXT NOT NULL,
    invoice_on DATE NOT NULL,
    terms_days INTEGER NOT NULL,
    due_on DATE NOT NULL,
    paid_on DATE,
    amount {money} NOT NULL,
    note TEXT
);
CREATE TABLE customer_requests (
    id INTEGER PRIMARY KEY,
    requested_on DATE NOT NULL,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    country TEXT NOT NULL,
    source TEXT NOT NULL,
    request TEXT NOT NULL,
    category TEXT
);
CREATE INDEX idx_requests_day ON customer_requests(requested_on);
CREATE INDEX idx_orders_customer ON orders(customer_id);
CREATE INDEX idx_cash_day ON cash_movements(day);
CREATE INDEX idx_sends_date ON marketing_sends(sent_on);
CREATE INDEX idx_payments_order ON payment_attempts(order_id);
CREATE INDEX idx_payments_date ON payment_attempts(attempted_on);
CREATE INDEX idx_tickets_date ON support_tickets(opened_on);
CREATE INDEX idx_reviews_date ON product_reviews(reviewed_on);
CREATE INDEX idx_nps_date ON nps_responses(responded_on);
CREATE INDEX idx_orders_date ON orders(ordered_on);
CREATE INDEX idx_items_product ON order_items(product_id);
CREATE VIEW order_totals AS
    SELECT o.id AS order_id, o.customer_id, o.ordered_on, o.status, o.channel,
           SUM(oi.quantity * oi.unit_price) AS total
    FROM orders o
    JOIN order_items oi ON oi.order_id = o.id
    GROUP BY o.id, o.customer_id, o.ordered_on, o.status, o.channel;
"""
ORDER = ["customers", "products", "orders", "order_items", "marketing_spend",
         "payment_attempts", "shipments", "support_tickets", "product_reviews",
         "nps_responses", "competitor_prices", "stock_levels", "business_log",
         "marketing_sends", "privacy_requests", "refunds", "cash_movements", "cash_balance",
         "supplier_invoices", "customer_requests"]


def write_sqlite(data, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    con = sqlite3.connect(path)
    con.executescript(TABLES.format(money="REAL"))
    for table in ORDER:
        rows = [tuple(v.isoformat() if isinstance(v, date) else v for v in row)
                for row in data[table]]
        marks = ",".join("?" * len(rows[0]))
        con.executemany(f"INSERT INTO {table} VALUES ({marks})", rows)
    con.commit()
    con.close()


def write_postgres(data, url, reader=""):
    import psycopg

    with psycopg.connect(url) as con, con.cursor() as cur:
        cur.execute("DROP VIEW IF EXISTS order_totals")
        cur.execute("DROP TABLE IF EXISTS " + ", ".join(reversed(ORDER)) + " CASCADE")
        cur.execute(TABLES.format(money="NUMERIC(10,2)"))
        for table in ORDER:
            with cur.copy(f"COPY {table} FROM STDIN") as copy:
                for row in data[table]:
                    copy.write_row(row)
        if reader:
            cur.execute(f'GRANT SELECT ON ALL TABLES IN SCHEMA public TO "{reader}"')
        con.commit()


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("sqlite_path", nargs="?", default=str(DEFAULT_SQLITE))
    parser.add_argument("--postgres", help="replace the tables of this PostgreSQL database")
    parser.add_argument("--reader", default="mcp_reader",
                        help="PostgreSQL role that gets SELECT on the new tables")
    parser.add_argument("--seed", type=int, default=SEED)
    args = parser.parse_args()
    data = generate(args.seed)
    if args.postgres:
        write_postgres(data, args.postgres, args.reader)
        target = "PostgreSQL"
    else:
        write_sqlite(data, args.sqlite_path)
        target = args.sqlite_path
    print(f"Wrote to {target}: " + ", ".join(f"{len(data[t])} {t}" for t in ORDER))


if __name__ == "__main__":
    main()
