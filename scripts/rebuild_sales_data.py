"""Rebuild the synthetic sales and target data so it behaves like a real
retailer: uneven stores, shocks, outliers and missed targets.

The earlier data (scripts/extend_sales_data.py, add_history_years.py,
rescale_targets.py) was over-normalised: the best store sold 1.15x the
weakest, every store-category-month reached 88-94 % of target, nearly every
customer bought every year and no line had more than 6 units.

This script keeps the dimension tables (DimDate, DimStore, DimProduct,
DimCustomer) and every column name, so the Power BI model and its measures
are unchanged, and regenerates:

* FactSales.csv  sales lines from 1 Jan 2021 to ``--until`` (default: yesterday)
* FactTarget.csv monthly targets by store and category, 2021-2026
* README.csv     period, row count and what the data contains

What the data now contains (fixed by ``--seed``):

* Stores differ several-fold: a flagship (Riyadh Mall 1), a star with fast
  growth (Riyadh Mall 2), weak stores, a store losing sales to a competitor
  from March 2024 (Tabuk Street 1), a renovation closure (Dammam Mall 2,
  1 Jul - 20 Aug 2024), two openings (Abha Mall 2, Feb 2022; Hail Street 2,
  15 Jun 2023) with a ramp-up, a four-day system outage (Jeddah Street 2,
  Oct 2025), and random outage and local-event days in every store.
* Uneven years: the 2021 COVID tail, a strong 2022, a 2023 Q3 slowdown, a
  soft 2025 summer, a strong 2026.
* Ramadan, Eid al-Fitr, Saudi National Day and White Friday on the app's
  own dates (src/analysis.py), with pilgrims in Makkah and Madinah, summer
  tourism in Abha, summer beverages and back-to-school accessories.
* Brands that rise (SunBite) and fall (Noura), a brand launch (PureLife,
  April 2023), two products out of stock with a clearance sale first.
* Yearly price and cost changes (a 2022 cost shock squeezes margins),
  promotions, loss-making clearance lines.
* Customers who join and leave over time; tourists, members, corporate
  buyers with occasional bulk orders, and a few very large B2B orders.
* Click & Collect launched in March 2022, wallets from mid-2021, delivery
  gaining share, cash declining (slower in the south and north).
* Targets planned from the previous year's actuals with management's
  growth plan: missed in 2023 and 2025, over-achieved by the star store,
  far missed by the declining store, and zero during the renovation.

Usage (a dry run prints a profile and writes nothing):

    python scripts/rebuild_sales_data.py
    python scripts/rebuild_sales_data.py --write

``--write`` first copies the dataset folder to
``<folder>_backup_before_rebuild_<date>`` (refuses if that backup exists).
Afterwards refresh the dataset in Power BI Desktop and publish (README).
"""

import argparse
import datetime as dt
import shutil
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.analysis import period_range  # noqa: E402

DEFAULT_DIR = Path(r"L:\Downloads\Saudi_Retail_MVP_PowerBI_Dataset")
START = dt.date(2021, 1, 1)
YEARS = range(2021, 2027)
TARGET_ORDERS = 120_000         # enough orders per store, category and month

# ------------------------------------------------------------ calendar

YEAR_LEVEL = {2021: 0.80, 2022: 0.98, 2023: 1.02, 2024: 1.12, 2025: 1.17,
              2026: 1.33, 2027: 1.40}
MONTH_FACTOR = {1: 0.93, 2: 0.95, 3: 1.00, 4: 0.98, 5: 0.97, 6: 1.02,
                7: 1.05, 8: 1.04, 9: 1.03, 10: 0.98, 11: 1.06, 12: 1.10}
WEEKDAY_FACTOR = {0: 0.86, 1: 0.88, 2: 0.95, 3: 1.14, 4: 1.30, 5: 1.22, 6: 0.96}


def macro_shock(day):
    """Economy-wide shocks on top of the yearly level."""

    if day < dt.date(2021, 4, 1):
        return 0.74                                  # COVID tail
    if dt.date(2023, 7, 1) <= day <= dt.date(2023, 9, 30):
        return 0.86                                  # 2023 Q3 slowdown
    if dt.date(2025, 6, 1) <= day <= dt.date(2025, 8, 31):
        return 0.88                                  # soft 2025 summer
    return 1.0


def level(day):
    """Yearly level, moving smoothly through the year."""

    start, end = YEAR_LEVEL[day.year], YEAR_LEVEL[day.year + 1]
    progress = (day.timetuple().tm_yday - 1) / 365
    return start + (end - start) * progress


def holidays(year):
    spans = {name: period_range(name, year) for name in
             ("ramadan", "eid", "national day", "white friday")}
    # White Friday sales run the whole last week of November.
    wf = spans["white friday"]
    if wf:
        spans["white friday"] = (wf[0] - dt.timedelta(days=4), wf[1])
    nd = spans["national day"]
    if nd:
        spans["national day"] = (nd[0] - dt.timedelta(days=1),
                                 nd[1] + dt.timedelta(days=1))
    return spans


def in_span(day, span):
    return bool(span) and span[0] <= day <= span[1]


# ------------------------------------------------------------ stores

TYPE_FACTOR = {"Mall": 1.25, "Street": 1.0, "Express": 0.78}
CITY_FACTOR = {"Riyadh": 1.45, "Jeddah": 1.30, "Dammam": 1.05, "Khobar": 1.0,
               "Makkah": 1.10, "Madinah": 0.95, "Abha": 0.80, "Tabuk": 0.75,
               "Buraydah": 0.85, "Hail": 0.70}


def store_profiles(stores, rng):
    profiles = {}
    for row in stores.itertuples():
        scale = (TYPE_FACTOR.get(row.StoreType, 1.0)
                 * CITY_FACTOR.get(row.City, 1.0)
                 * (row.AreaSqM / 350) ** 0.35
                 * rng.lognormal(0, 0.30))
        profiles[row.StoreKey] = {"scale": scale, "growth": rng.normal(0, 0.04),
                                  "open": START, "closed": [], "ramp": 0}
    special = {
        1: {"scale_x": 1.55},                                     # flagship
        11: {"growth": 0.20},                                     # star
        3: {"scale_x": 0.55},                                     # weak
        19: {"scale_x": 0.70, "growth": -0.03},
        17: {"open": dt.date(2022, 2, 1), "ramp": 180},
        20: {"open": dt.date(2023, 6, 15), "ramp": 240, "scale_x": 0.9},
        13: {"closed": [(dt.date(2024, 7, 1), dt.date(2024, 8, 20))],
             "after": (dt.date(2024, 8, 21), 1.22)},
        12: {"closed": [(dt.date(2025, 10, 12), dt.date(2025, 10, 15))]},
        8: {"competitor": dt.date(2024, 3, 1)},
    }
    for key, change in special.items():
        p = profiles[key]
        p["scale"] *= change.get("scale_x", 1.0)
        for name in ("growth", "open", "closed", "ramp", "after", "competitor"):
            if name in change:
                p[name] = change[name]
    # Random outage days (system down, power cut) and local-event spikes.
    for p in profiles.values():
        p["shocks"] = {}
        for year in YEARS:
            days = (dt.date(year, 12, 31) - dt.date(year, 1, 1)).days + 1
            for _ in range(rng.poisson(3)):
                day = dt.date(year, 1, 1) + dt.timedelta(int(rng.integers(days)))
                p["shocks"][day] = rng.uniform(0.05, 0.35)
            for _ in range(rng.poisson(3)):
                day = dt.date(year, 1, 1) + dt.timedelta(int(rng.integers(days)))
                p["shocks"][day] = rng.uniform(1.8, 3.4)
    return profiles


def store_factor(store, p, day, spans):
    if day < p["open"] or any(a <= day <= b for a, b in p["closed"]):
        return 0.0
    f = p["scale"] * (1 + p["growth"]) ** ((day - START).days / 365)
    if p["ramp"]:
        age = (day - p["open"]).days
        f *= min(1.0, 0.30 + 0.70 * age / p["ramp"])
    if "after" in p and day >= p["after"][0]:
        f *= p["after"][1]
    if "competitor" in p and day >= p["competitor"]:
        months = (day - p["competitor"]).days / 30
        f *= max(0.58, 1 - 0.045 * months)
    city = store.City
    if in_span(day, spans["ramadan"]):
        f *= {"Makkah": 1.85, "Madinah": 1.55}.get(city, 1.22)
    if in_span(day, spans["eid"]):
        f *= {"Makkah": 2.10, "Madinah": 1.80}.get(city, 1.55)
    if in_span(day, spans["national day"]):
        f *= 1.45
    if in_span(day, spans["white friday"]):
        f *= 1.75
    if city == "Abha" and day.month in (6, 7, 8):
        f *= 1.45                                    # summer tourism
    if city in ("Riyadh", "Dammam", "Khobar") and day.month in (7, 8):
        f *= 0.88                                    # residents travel
    return f * p["shocks"].get(day, 1.0)


# ------------------------------------------------------------ products

BRAND_TREND = {   # yearly multiplier on a brand's product weights
    "SunBite": {2021: 0.55, 2022: 0.70, 2023: 0.95, 2024: 1.30, 2025: 1.65, 2026: 2.0},
    "Noura": {2021: 1.40, 2022: 1.30, 2023: 1.05, 2024: 0.80, 2025: 0.62, 2026: 0.50},
}
BRAND_LAUNCH = {"PureLife": dt.date(2023, 4, 1)}
CATEGORY_WEIGHT = {"Beverages": 0.34, "Snacks": 0.27, "Food": 0.25, "Accessories": 0.14}
PRICE_INDEX = {2021: 0.88, 2022: 0.92, 2023: 0.96, 2024: 0.98, 2025: 1.00, 2026: 1.04}
COST_INDEX = {2021: 0.85, 2022: 0.98, 2023: 0.97, 2024: 0.97, 2025: 1.00, 2026: 1.05}


def category_factor(category, day, spans):
    f = 1.0
    if category == "Beverages":
        f *= {6: 1.35, 7: 1.45, 8: 1.40, 12: 0.85, 1: 0.80, 2: 0.85}.get(day.month, 1.0)
    if category == "Food" and in_span(day, spans["ramadan"]):
        f *= 1.45
    if category == "Snacks" and (in_span(day, spans["ramadan"])
                                 or in_span(day, spans["national day"])):
        f *= 1.25
    if category == "Accessories":
        if in_span(day, spans["white friday"]):
            f *= 2.6
        if (day.month == 8 and day.day >= 15) or (day.month == 9 and day.day <= 15):
            f *= 1.55                                # back to school
        if day.month == 12:
            f *= 1.2
    return f


def price_table(products, rng):
    """Unit price and cost per product and year (rounded to 0.25 SAR)."""

    rows = {}
    for p in products.itertuples():
        k = rng.uniform(0.6, 1.4)
        for year in YEARS:
            price = p.UnitPriceSAR * PRICE_INDEX[year] ** k * rng.normal(1, 0.015)
            cost = p.UnitCostSAR * COST_INDEX[year] ** k * rng.normal(1, 0.02)
            rows[(p.ProductKey, year)] = (max(0.25, round(price * 4) / 4),
                                          round(cost, 2))
    return rows


# ------------------------------------------------------------ customers

SEGMENT_WEIGHT = {"Member": 3.0, "Corporate": 1.4, "Regular": 1.0, "Tourist": 0.5}


def customer_lifetimes(customers, rng):
    n = len(customers)
    span = (dt.date(2026, 10, 1) - dt.date(2019, 1, 1)).days
    seg = customers.CustomerSegment.to_numpy()
    early = np.where(np.isin(seg, ["Member", "Corporate"]), 2.2, 1.2)  # beta(1, e): larger e joins earlier
    join = np.array([dt.date(2019, 1, 1) + dt.timedelta(int(span * rng.beta(1.0, e)))
                     for e in early])
    leave = np.array([j + dt.timedelta(int(rng.exponential(2.6) * 365))
                      if rng.random() < 0.38 else dt.date(2100, 1, 1) for j in join])
    return join, leave


# ------------------------------------------------------------ orders

LINES = (np.arange(1, 9), np.array([.38, .26, .15, .09, .055, .035, .02, .01]))
QTY = (np.arange(1, 7), np.array([.55, .25, .10, .05, .03, .02]))


def channel_payment(day, store, segment, rng):
    year = day.year + (day.timetuple().tm_yday - 1) / 365
    delivery = np.interp(year, [2021, 2026.9], [0.10, 0.32])
    delivery *= {"Express": 1.30, "Mall": 0.80}.get(store.StoreType, 1.0)
    collect = 0.0 if day < dt.date(2022, 3, 1) else np.interp(year, [2022.2, 2026.9], [0.02, 0.11])
    collect *= 1.4 if store.StoreType == "Mall" else 1.0
    if segment == "Tourist":
        delivery *= 0.2
    r = rng.random()
    channel = "Delivery" if r < delivery else "Click & Collect" if r < delivery + collect else "In-Store"
    cash = np.interp(year, [2021, 2026.9], [0.37, 0.14])
    cash *= 1.4 if store.Region in ("Southern", "Northern") else 1.0
    wallet = 0.0 if day < dt.date(2021, 6, 1) else np.interp(year, [2021.4, 2026.9], [0.02, 0.27])
    online = 0.0
    if channel != "In-Store":
        online, cash = 0.55, cash * 0.35
    r = rng.random()
    if r < online:
        return channel, "Online"
    r = rng.random()
    payment = "Cash" if r < cash else "Wallet" if r < cash + wallet else "Card"
    return channel, payment


def discount_rate(day, category, segment, spans, promo_weeks, clearance, rng):
    if clearance:
        return rng.choice([0.40, 0.50, 0.60])
    if in_span(day, spans["white friday"]):
        return rng.choice([.10, .20, .30, .40, .50], p=[.15, .25, .30, .20, .10])
    if in_span(day, spans["national day"]):
        return rng.choice([0, .10, .20, .23, .30], p=[.15, .20, .25, .30, .10])
    if (day.year, day.isocalendar()[1], category) in promo_weeks:
        return rng.choice([.15, .20, .25, .30], p=[.3, .3, .25, .15])
    if in_span(day, spans["ramadan"]):
        return rng.choice([0, .05, .10, .15, .25], p=[.40, .20, .20, .12, .08])
    rate = rng.choice([0, .03, .05, .10, .15], p=[.60, .10, .14, .11, .05])
    if segment == "Member" and rng.random() < 0.3:
        rate += 0.05
    if segment == "Corporate" and rng.random() < 0.5:
        rate = max(rate, 0.08)
    return rate


def build_sales(dims, until, seed):
    rng = np.random.default_rng(seed)
    stores, products, customers = dims["DimStore"], dims["DimProduct"], dims["DimCustomer"]
    profiles = store_profiles(stores, rng)
    prices = price_table(products, rng)
    join, leave = customer_lifetimes(customers, rng)
    cust_keys = customers.CustomerKey.to_numpy()
    cust_city = customers.City.to_numpy()
    cust_seg = customers.CustomerSegment.to_numpy()
    seg_weight = np.array([SEGMENT_WEIGHT.get(s, 1.0) for s in cust_seg])
    spans_by_year = {y: holidays(y) for y in range(2021, until.year + 1)}

    # Product popularity within its category, brand trends and launches.
    popularity = dict(zip(products.ProductKey, rng.lognormal(0, 0.8, len(products))))
    out_of_stock = dict(zip(rng.choice(products.ProductKey, 2, replace=False),
                            [dt.date(2025, 10, 1), dt.date(2026, 5, 1)]))
    by_category = {c: g for c, g in products.groupby("Category")}
    promo_weeks = {(y, int(w), c) for y in YEARS for c in CATEGORY_WEIGHT
                   for w in rng.choice(np.arange(2, 50), 3, replace=False)}

    days = [START + dt.timedelta(i) for i in range((until - START).days + 1)]
    base = np.array([[store_factor(s, profiles[s.StoreKey], d, spans_by_year[d.year])
                      * level(d) * macro_shock(d) * MONTH_FACTOR[d.month]
                      * WEEKDAY_FACTOR[d.weekday()]
                      for s in stores.itertuples()] for d in days])
    scale = TARGET_ORDERS / base.sum()

    lines, order_no = [], 0
    for i, day in enumerate(days):
        spans = spans_by_year[day.year]
        active = (join <= day) & (leave > day)
        weights = seg_weight * active
        ramadan = in_span(day, spans["ramadan"])
        cat_w = {c: CATEGORY_WEIGHT[c] * category_factor(c, day, spans) for c in CATEGORY_WEIGHT}
        cat_names = list(cat_w)
        cat_p = np.array([cat_w[c] for c in cat_names]); cat_p /= cat_p.sum()
        prod_p = {}
        for c, g in by_category.items():
            w = np.array([popularity[k] * BRAND_TREND.get(b, {}).get(day.year, 1.0)
                          * (0.0 if day < BRAND_LAUNCH.get(b, START) else 1.0)
                          * (0.0 if day >= out_of_stock.get(k, dt.date(2100, 1, 1)) else 1.0)
                          for k, b in zip(g.ProductKey, g.Brand)])
            prod_p[c] = (g.ProductKey.to_numpy(), w / w.sum())
        for j, store in enumerate(stores.itertuples()):
            mean = base[i, j] * scale
            if mean <= 0:
                continue
            n = rng.poisson(mean * rng.lognormal(-0.016, 0.18))
            if n == 0:
                continue
            local = weights * np.where(cust_city == store.City, 6.0, 1.0)
            if ramadan and store.City in ("Makkah", "Madinah"):
                local = local * np.where(cust_seg == "Tourist", 5.0, 1.0)
            local = local / local.sum()
            buyers = rng.choice(len(cust_keys), n, p=local)
            for b in buyers:
                order_no += 1
                segment = cust_seg[b]
                channel, payment = channel_payment(day, store, segment, rng)
                n_lines = rng.choice(LINES[0], p=LINES[1])
                if segment in ("Member", "Corporate"):
                    n_lines = min(8, n_lines + rng.integers(0, 2))
                bulk = segment == "Corporate" and rng.random() < 0.03
                mega = rng.random() < 0.00008                # a few B2B orders
                if mega:
                    n_lines = int(rng.integers(8, 16))
                cats = rng.choice(cat_names, n_lines, p=cat_p)
                for c in cats:
                    keys, p = prod_p[c]
                    product = int(rng.choice(keys, p=p))
                    qty = int(rng.choice(QTY[0], p=QTY[1]))
                    if c == "Beverages" and rng.random() < 0.15:
                        qty *= int(rng.choice([4, 6, 12]))   # packs
                    if bulk:
                        qty = int(min(80, 8 + rng.pareto(1.8) * 8))
                    if mega:
                        qty = int(rng.integers(20, 90))
                    gone = out_of_stock.get(product)
                    clearance = bool(gone) and gone - dt.timedelta(days=42) <= day < gone
                    lines.append((order_no, day, store.StoreKey, product,
                                  int(cust_keys[b]), qty, c, segment, channel,
                                  payment, clearance))

    frame = pd.DataFrame(lines, columns=[
        "Order", "Day", "StoreKey", "ProductKey", "CustomerKey", "Quantity",
        "Category", "Segment", "Channel", "PaymentMethod", "Clearance"])
    year = frame.Day.map(lambda d: d.year)
    price = [prices[(k, y)] for k, y in zip(frame.ProductKey, year)]
    frame["UnitPriceSAR"] = [p[0] for p in price]
    unit_cost = np.array([p[1] for p in price])
    frame["GrossSalesSAR"] = (frame.Quantity * frame.UnitPriceSAR).round(2)
    rates = [discount_rate(d, c, s, spans_by_year[d.year], promo_weeks, cl, rng)
             for d, c, s, cl in zip(frame.Day, frame.Category, frame.Segment,
                                    frame.Clearance)]
    frame["DiscountSAR"] = (frame.GrossSalesSAR * np.array(rates)).round(2)
    frame["NetSalesSAR"] = (frame.GrossSalesSAR - frame.DiscountSAR).round(2)
    frame["CostSAR"] = (frame.Quantity * unit_cost).round(2)
    frame["GrossProfitSAR"] = (frame.NetSalesSAR - frame.CostSAR).round(2)
    frame["DateKey"] = frame.Day.map(lambda d: int(d.strftime("%Y%m%d")))
    frame["OrderID"] = frame.Order.map(lambda n: f"ORD-{n:07d}")
    frame["SalesLineID"] = np.arange(1, len(frame) + 1)
    columns = ["SalesLineID", "OrderID", "DateKey", "StoreKey", "ProductKey",
               "CustomerKey", "Quantity", "UnitPriceSAR", "GrossSalesSAR",
               "DiscountSAR", "NetSalesSAR", "CostSAR", "GrossProfitSAR",
               "Channel", "PaymentMethod"]
    return frame[columns], frame, profiles


# ------------------------------------------------------------ targets

PLAN_GROWTH = {2022: 1.16, 2023: 1.20, 2024: 1.06, 2025: 1.24, 2026: 1.12}
STORE_PLAN = {8: 1.06, 11: 0.96}   # management misreads the trend


def build_targets(detail, profiles, rng):
    """Monthly targets planned at the start of each year from the previous
    year's actuals (so shocks during the year are missed)."""

    detail = detail.assign(YearMonth=detail.Day.map(lambda d: d.strftime("%Y-%m")))
    actual = detail.groupby(["YearMonth", "StoreKey", "Category"]).NetSalesSAR.sum()
    company = detail.groupby("YearMonth").NetSalesSAR.sum()
    rows = []
    for year in YEARS:
        months = [f"{year}-{m:02d}" for m in range(1, 13)]
        for store, p in profiles.items():
            for category in CATEGORY_WEIGHT:
                for ym in months:
                    month_start = dt.date(year, int(ym[5:]), 1)
                    if month_start < p["open"].replace(day=1):
                        continue
                    prev = f"{year - 1}{ym[4:]}"
                    last = actual.get((prev, store, category), 0.0)
                    if year == 2021:
                        # The first year has no history: the year's average
                        # month for the store and category, shaped like the
                        # company's months (a plan that ignores the COVID tail).
                        own = actual.xs((store, category), level=(1, 2))
                        own = own[own.index.str.startswith("2021")]
                        shape = company.get(ym, 0) / company[
                            company.index.str.startswith("2021")].mean()
                        plan = own.mean() * max(shape, 0.95) * 1.04
                    elif last > 0:
                        # Half last year's same month, half its average month
                        # shaped like the company's months (planners smooth
                        # one-off spikes and outages).
                        own = actual.xs((store, category), level=(1, 2))
                        own = own[own.index.str.startswith(str(year - 1))]
                        shape = company.get(prev, 0) / company[
                            company.index.str.startswith(str(year - 1))].mean()
                        base = 0.5 * last + 0.5 * own.mean() * shape
                        plan = base * PLAN_GROWTH[year] * STORE_PLAN.get(store, 1.0)
                    else:
                        # A new store (or a month it was closed): a typical
                        # store's same month last year, a little lower.
                        others = actual.xs((prev, category), level=(0, 2))
                        plan = others.median() * 0.85 if len(others) else 0.0
                    plan *= rng.normal(1.0, 0.05)
                    if plan > 0:
                        rows.append((ym, store, category, round(plan, -1) or 10.0))
    return pd.DataFrame(rows, columns=["YearMonth", "StoreKey", "Category", "SalesTargetSAR"])


# ------------------------------------------------------------ report

def profile(sales, detail, targets, stores):
    year = sales.DateKey // 10000
    print(f"rows {len(sales):,}  orders {sales.OrderID.nunique():,}  "
          f"{sales.DateKey.min()} - {sales.DateKey.max()}")
    print("net sales by year:", sales.groupby(year).NetSalesSAR.sum().round(0).to_dict())
    print("gross margin by year:", (sales.groupby(year).GrossProfitSAR.sum()
                                    / sales.groupby(year).NetSalesSAR.sum()).round(3).to_dict())
    print("distinct customers by year:", sales.groupby(year).CustomerKey.nunique().to_dict())
    daily = sales.groupby("DateKey").NetSalesSAR.sum()
    print(f"daily net: cv {daily.std() / daily.mean():.2f}, max/median "
          f"{daily.max() / daily.median():.1f}")
    st = sales[year == 2025].groupby("StoreKey").NetSalesSAR.sum()
    names = stores.set_index("StoreKey").StoreName
    print(f"2025 stores: best {names[st.idxmax()]} {st.max():,.0f}, weakest "
          f"{names[st.idxmin()]} {st.min():,.0f} ({st.max() / st.min():.1f}x)")
    print("quantity: p50 %d, p99 %d, max %d" % tuple(sales.Quantity.quantile([.5, .99, 1])))
    print(f"lines with a loss: {(sales.GrossProfitSAR < 0).mean():.2%}")
    act = detail.assign(YearMonth=detail.Day.map(lambda d: d.strftime("%Y-%m"))) \
        .groupby(["YearMonth", "StoreKey", "Category"]).NetSalesSAR.sum().rename("Actual")
    m = targets.set_index(["YearMonth", "StoreKey", "Category"]).join(act).fillna(0)
    m = m[m.index.get_level_values(0) <= sales.DateKey.max().astype(str)[:4] + "-"
          + sales.DateKey.max().astype(str)[4:6]]
    m["Ach"] = m.Actual / m.SalesTargetSAR
    print("achievement store-category-month quantiles:",
          m.Ach.quantile([.05, .25, .5, .75, .95]).round(2).to_dict())
    y = m.groupby(m.index.get_level_values(0).str[:4])[["Actual", "SalesTargetSAR"]].sum()
    print("achievement by year:", (y.Actual / y.SalesTargetSAR).round(3).to_dict())
    s = m.groupby(level=1)[["Actual", "SalesTargetSAR"]].sum()
    s = (s.Actual / s.SalesTargetSAR).rename(names)
    print("achievement by store: lowest", s.nsmallest(2).round(2).to_dict(),
          "highest", s.nlargest(2).round(2).to_dict())
    print("share of months below 90 % of target:", f"{(m.Ach < 0.9).mean():.0%}")
    for col in ("Channel", "PaymentMethod"):
        mix = sales.pivot_table(index=year, columns=col, values="NetSalesSAR", aggfunc="sum")
        print(col, "share by year:\n", mix.div(mix.sum(axis=1), axis=0).round(3))


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dir", type=Path, default=DEFAULT_DIR)
    parser.add_argument("--until", type=dt.date.fromisoformat,
                        default=dt.date.today() - dt.timedelta(days=1))
    parser.add_argument("--seed", type=int, default=2026)
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()

    dims = {name: pd.read_csv(args.dir / f"{name}.csv")
            for name in ("DimStore", "DimProduct", "DimCustomer", "DimDate")}
    sales, detail, profiles = build_sales(dims, args.until, args.seed)
    targets = build_targets(detail, profiles, np.random.default_rng(args.seed + 1))
    profile(sales, detail, targets, dims["DimStore"])
    if not args.write:
        print("\nDry run: nothing written (add --write).")
        return

    backup = args.dir.with_name(
        f"{args.dir.name}_backup_before_rebuild_{dt.date.today():%Y%m%d}")
    if backup.exists():
        sys.exit(f"Backup {backup} already exists; not overwriting it.")
    shutil.copytree(args.dir, backup)
    print(f"\nBacked up to {backup}")
    sales.to_csv(args.dir / "FactSales.csv", index=False)
    targets.to_csv(args.dir / "FactTarget.csv", index=False)
    readme = pd.read_csv(args.dir / "README.csv")
    details = dict(zip(readme.Item, readme.Details))
    details["Period"] = (f"1 Jan 2021 to {args.until:%d %b %Y} (rebuilt by InsightPilot "
                         f"scripts/rebuild_sales_data.py on {dt.date.today():%d %b %Y}, "
                         f"seed {args.seed})")
    details["FactSales grain"] = f"One row per sales line; {len(sales):,} rows"
    details["Realism"] = ("Uneven stores, openings, a renovation closure, a declining "
                          "store, outages and event days, holidays, brand trends, price "
                          "and cost changes, bulk and B2B orders, customers joining and "
                          "leaving, channel and payment shifts, targets missed in 2023 "
                          "and 2025")
    pd.DataFrame({"Item": list(details), "Details": list(details.values())}).to_csv(
        args.dir / "README.csv", index=False)
    print(f"Wrote FactSales.csv ({len(sales):,} rows), FactTarget.csv "
          f"({len(targets):,} rows) and README.csv to {args.dir}")


if __name__ == "__main__":
    main()
