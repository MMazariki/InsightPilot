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
"""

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

    return {"customers": customers, "products": products, "orders": orders,
            "order_items": items, "marketing_spend": spend}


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
    joined_on DATE NOT NULL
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
CREATE INDEX idx_orders_customer ON orders(customer_id);
CREATE INDEX idx_orders_date ON orders(ordered_on);
CREATE INDEX idx_items_product ON order_items(product_id);
CREATE VIEW order_totals AS
    SELECT o.id AS order_id, o.customer_id, o.ordered_on, o.status, o.channel,
           SUM(oi.quantity * oi.unit_price) AS total
    FROM orders o
    JOIN order_items oi ON oi.order_id = o.id
    GROUP BY o.id, o.customer_id, o.ordered_on, o.status, o.channel;
"""
ORDER = ["customers", "products", "orders", "order_items", "marketing_spend"]


def write_sqlite(data, path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    con = sqlite3.connect(path)
    con.executescript(TABLES.format(money="REAL"))
    for table in ORDER:
        rows = data[table]
        marks = ",".join("?" * len(rows[0]))
        con.executemany(f"INSERT INTO {table} VALUES ({marks})", rows)
    con.commit()
    con.close()


def write_postgres(data, url, reader=""):
    import psycopg

    with psycopg.connect(url) as con, con.cursor() as cur:
        cur.execute("DROP VIEW IF EXISTS order_totals")
        cur.execute("DROP TABLE IF EXISTS marketing_spend, order_items, orders, products, "
                    "customers CASCADE")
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
    print(f"Wrote {len(data['orders'])} orders, {len(data['order_items'])} order lines, "
          f"{len(data['customers'])} customers to {target}")


if __name__ == "__main__":
    main()
