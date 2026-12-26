"""The semantic model: what the analyst agents may measure and slice by.

The agents never write the SQL for their numbers. They name a measure
("revenue"), a period and dimensions ("country"), and ``engine.py`` builds the
query from this model, so the figures in an answer are always computed the
same way. The model is JSON in ``settings["dbchat"]["semantic_model"]``
(Admin -> DBChat); ``DEFAULT_MODEL`` fits the demo ``shop`` database made by
``scripts/create_dbchat_sample_db.py``.

Fields:
    from        the FROM clause with its joins (one row per order line here)
    date        the date column analyses are run over
    measures    additive aggregates: {"sql", "label", "format"}
    ratios      measure / measure: {"num", "den", "label", "format"}
    dimensions  what to slice by: {"sql", "label"}; ``{period_start}`` in the
                SQL becomes the first day of the period being measured
                (for "new vs returning" customers)
    drivers     dimensions examined when explaining a change, in order
    factors     revenue as a product of measures and ratios, for the
                "volume vs basket vs price" decomposition
"""

import copy
import json

FORMATS = ("money", "count", "percent", "number")

# {start} {end_next}: the period; {filters}: " AND ..." for the question's
# filters (a signal without a condition for a filter is skipped);
# {log_from}: 270 days before the period (decisions still in force).
# {due_until}: 30 days after the period (payments coming due).
_TICKETS = ("support_tickets t JOIN customers c ON c.id = t.customer_id WHERE t.opened_on >= "
            "{start} AND t.opened_on < {end_next}{filters}")
_PAYMENTS = ("payment_attempts pa JOIN orders o ON o.id = pa.order_id JOIN customers c ON "
             "c.id = o.customer_id WHERE pa.attempted_on >= {start} AND pa.attempted_on < "
             "{end_next}{filters}")
_SHIPPED = ("shipments s JOIN orders o ON o.id = s.order_id JOIN customers c ON c.id = "
            "o.customer_id WHERE s.status = 'delivered' AND o.ordered_on >= {start} AND "
            "o.ordered_on < {end_next}{filters}")
_LATE = "1.0 * SUM(CASE WHEN s.delivered_on > s.promised_on THEN 1 ELSE 0 END) / COUNT(*)"
_NPS = ("100.0 * (SUM(CASE WHEN r.score >= 9 THEN 1 ELSE 0 END) - SUM(CASE WHEN r.score <= 6 "
        "THEN 1 ELSE 0 END)) / COUNT(*)")
_NPS_FROM = ("nps_responses r JOIN customers c ON c.id = r.customer_id WHERE r.responded_on >= "
             "{start} AND r.responded_on < {end_next}{filters}")
_CUSTOMER = {"country": "c.country = {value}", "segment": "c.segment = {value}",
             "acquisition_channel": "c.acquisition_channel = {value}"}
SIGNALS = [
    {"name": "tickets", "label": "Support tickets", "kind": "change", "format": "count",
     "what": "tickets about", "min_n": 10, "min_change": 5, "min_rel": 0.3,
     "sql": f"SELECT t.topic AS segment, COUNT(*) AS value FROM {_TICKETS} GROUP BY t.topic",
     "filters": _CUSTOMER},
    {"name": "customer_requests", "label": "What customers ask for", "kind": "change",
     "format": "count", "what": "requests for", "min_n": 8, "min_change": 5, "min_rel": 0.3,
     "sql": "SELECT cr.request AS segment, COUNT(*) AS value FROM customer_requests cr WHERE "
            "cr.requested_on >= {start} AND cr.requested_on < {end_next}{filters} GROUP BY "
            "cr.request",
     "filters": {"country": "cr.country = {value}", "category": "cr.category = {value}"}},
    {"name": "support_quality", "label": "Customer service", "kind": "change",
     "format": "number", "decimals": 1, "min_n": 20, "min_change": 0.2, "min_rel": 0.08,
     "sql": f"SELECT 'average resolution time (hours)' AS segment, AVG(t.resolution_hours) "
            f"AS value, COUNT(t.resolution_hours) AS n FROM {_TICKETS} UNION ALL "
            f"SELECT 'average satisfaction (1-5)', AVG(t.satisfaction), COUNT(t.satisfaction) "
            f"FROM {_TICKETS}",
     "filters": _CUSTOMER},
    {"name": "payment_failures", "label": "Failed payment attempts", "kind": "change",
     "format": "percent", "what": "failure rate for", "min_n": 30, "min_change": 0.03,
     "sql": f"SELECT pa.payment_method AS segment, 1.0 * SUM(CASE WHEN pa.result = 'failed' "
            f"THEN 1 ELSE 0 END) / COUNT(*) AS value, COUNT(*) AS n FROM {_PAYMENTS} "
            f"GROUP BY pa.payment_method",
     "filters": dict(_CUSTOMER, payment_method="pa.payment_method = {value}",
                     channel="o.channel = {value}")},
    {"name": "payment_errors", "label": "Payment errors", "kind": "change", "format": "count",
     "what": "failed attempts with", "min_n": 10, "min_change": 10, "min_rel": 0.5,
     "sql": f"SELECT pa.error_code AS segment, COUNT(*) AS value FROM {_PAYMENTS} "
            f"AND pa.result = 'failed' GROUP BY pa.error_code",
     "filters": dict(_CUSTOMER, payment_method="pa.payment_method = {value}",
                     channel="o.channel = {value}")},
    {"name": "late_deliveries", "label": "Late deliveries", "kind": "change",
     "format": "percent", "what": "late deliveries in", "min_n": 30, "min_change": 0.04,
     "sql": f"SELECT c.country AS segment, {_LATE} AS value, COUNT(*) AS n FROM {_SHIPPED} "
            f"GROUP BY c.country",
     "filters": dict(_CUSTOMER, channel="o.channel = {value}")},
    {"name": "carriers", "label": "Carriers with the most late deliveries", "kind": "level",
     "format": "percent", "order": "desc", "min_n": 30, "report_above": 0.1,
     "sql": f"SELECT s.carrier AS segment, {_LATE} AS value, COUNT(*) AS n FROM {_SHIPPED} "
            f"GROUP BY s.carrier",
     "filters": dict(_CUSTOMER, channel="o.channel = {value}")},
    {"name": "nps", "label": "Net Promoter Score", "kind": "change", "format": "number",
     "decimals": 0, "what": "NPS in", "min_n": 15, "min_change": 15, "delta_unit": " points",
     "sql": f"SELECT c.country AS segment, {_NPS} AS value, COUNT(*) AS n FROM {_NPS_FROM} "
            f"GROUP BY c.country UNION ALL SELECT 'all countries', {_NPS}, COUNT(*) "
            f"FROM {_NPS_FROM}",
     "filters": _CUSTOMER},
    {"name": "nps_comments", "label": "What unhappy customers say (NPS 0-6)", "kind": "quotes",
     "sql": f"SELECT r.comment AS segment, COUNT(*) AS value FROM {_NPS_FROM} AND r.score <= 6 "
            f"GROUP BY r.comment ORDER BY COUNT(*) DESC",
     "filters": _CUSTOMER},
    {"name": "ratings", "label": "Product ratings", "kind": "change", "format": "number",
     "decimals": 2, "what": "average rating for", "min_n": 15, "min_change": 0.25,
     "sql": "SELECT p.category AS segment, AVG(r.rating) AS value, COUNT(*) AS n "
            "FROM product_reviews r JOIN products p ON p.id = r.product_id JOIN customers c ON "
            "c.id = r.customer_id WHERE r.reviewed_on >= {start} AND r.reviewed_on < "
            "{end_next}{filters} GROUP BY p.category",
     "filters": dict(_CUSTOMER, category="p.category = {value}",
                     product="p.name = {value}")},
    {"name": "review_comments", "label": "What 1-2 star reviews say", "kind": "quotes",
     "sql": "SELECT r.comment AS segment, COUNT(*) AS value FROM product_reviews r JOIN "
            "products p ON p.id = r.product_id JOIN customers c ON c.id = r.customer_id WHERE "
            "r.reviewed_on >= {start} AND r.reviewed_on < {end_next}{filters} AND r.rating <= 2 "
            "GROUP BY r.comment ORDER BY COUNT(*) DESC",
     "filters": dict(_CUSTOMER, category="p.category = {value}", product="p.name = {value}")},
    {"name": "stock", "label": "Days out of stock", "kind": "change", "format": "count",
     "what": "product-days out of stock in", "min_n": 10, "min_change": 10, "min_rel": 0.5,
     "sql": "SELECT p.category AS segment, SUM(s.days_out_of_stock) AS value FROM stock_levels "
            "s JOIN products p ON p.id = s.product_id WHERE s.week_start >= {start} AND "
            "s.week_start < {end_next}{filters} GROUP BY p.category",
     "filters": {"category": "p.category = {value}", "product": "p.name = {value}"}},
    {"name": "competitors", "label": "Competitor prices (their price as % of ours)",
     "kind": "level", "format": "number", "decimals": 0, "order": "asc", "report_below": 92,
     "sql": "SELECT cp.competitor || ', ' || cp.category || ', ' || cp.country AS segment, "
            "AVG(cp.price_index) AS value FROM competitor_prices cp WHERE cp.week_start >= "
            "{start} AND cp.week_start < {end_next}{filters} GROUP BY cp.competitor, "
            "cp.category, cp.country",
     "filters": {"country": "cp.country = {value}", "category": "cp.category = {value}"}},
    {"name": "consent", "label": "Marketing opt-in of the customers who ordered",
     "kind": "level", "format": "percent", "order": "asc", "min_n": 30, "limit": 3,
     "sql": "SELECT c.country AS segment, AVG(CASE WHEN c.marketing_opt_in THEN 1.0 ELSE 0 END) "
            "AS value, COUNT(*) AS n FROM customers c WHERE c.id IN (SELECT o.customer_id FROM "
            "orders o WHERE o.ordered_on >= {start} AND o.ordered_on < {end_next}){filters} "
            "GROUP BY c.country",
     "filters": _CUSTOMER},
    {"name": "marketing_consent", "label": "Marketing sent without consent", "kind": "level",
     "format": "percent", "order": "desc", "min_n": 30, "report_above": 0.02,
     "sql": "SELECT ms.campaign AS segment, 1.0 * SUM(CASE WHEN ms.had_consent THEN 0 ELSE 1 "
            "END) / COUNT(*) AS value, COUNT(*) AS n FROM marketing_sends ms JOIN customers c "
            "ON c.id = ms.customer_id WHERE ms.sent_on >= {start} AND ms.sent_on < "
            "{end_next}{filters} GROUP BY ms.campaign",
     "filters": _CUSTOMER},
    {"name": "marketing_reactions", "label": "Marketing reactions", "kind": "change",
     "format": "count", "min_n": 10, "min_change": 10, "min_rel": 0.5,
     "sql": "SELECT 'unsubscribes' AS segment, SUM(CASE WHEN ms.unsubscribed THEN 1 ELSE 0 END) "
            "AS value FROM marketing_sends ms JOIN customers c ON c.id = ms.customer_id WHERE "
            "ms.sent_on >= {start} AND ms.sent_on < {end_next}{filters} UNION ALL SELECT "
            "'complaints about marketing', SUM(CASE WHEN ms.complained THEN 1 ELSE 0 END) FROM "
            "marketing_sends ms JOIN customers c ON c.id = ms.customer_id WHERE ms.sent_on >= "
            "{start} AND ms.sent_on < {end_next}{filters}",
     "filters": _CUSTOMER},
    {"name": "privacy_requests", "label": "Privacy requests", "kind": "change",
     "format": "count", "what": "requests for", "min_n": 10, "min_change": 8, "min_rel": 0.5,
     "sql": "SELECT pr.kind AS segment, COUNT(*) AS value FROM privacy_requests pr JOIN "
            "customers c ON c.id = pr.customer_id WHERE pr.received_on >= {start} AND "
            "pr.received_on < {end_next}{filters} GROUP BY pr.kind",
     "filters": _CUSTOMER},
    {"name": "privacy_overdue", "label": "Privacy requests answered after the 30-day deadline",
     "kind": "level", "format": "percent", "order": "desc", "min_n": 5, "report_above": 0.05,
     "sql": "SELECT 'all requests' AS segment, 1.0 * SUM(CASE WHEN pr.completed_on > pr.due_on "
            "OR (pr.completed_on IS NULL AND pr.due_on < {end_next}) THEN 1 ELSE 0 END) / "
            "COUNT(*) AS value, COUNT(*) AS n FROM privacy_requests pr JOIN customers c ON "
            "c.id = pr.customer_id WHERE pr.received_on >= {start} AND pr.received_on < "
            "{end_next}{filters}",
     "filters": _CUSTOMER},
    {"name": "late_refunds", "label": "Refunds later than 14 days", "kind": "level",
     "format": "percent", "order": "desc", "min_n": 5, "report_above": 0.05,
     "sql": "SELECT r.reason AS segment, 1.0 * SUM(CASE WHEN r.refunded_on > r.due_on OR "
            "(r.refunded_on IS NULL AND r.due_on < {end_next}) THEN 1 ELSE 0 END) / COUNT(*) "
            "AS value, COUNT(*) AS n FROM refunds r JOIN orders o ON o.id = r.order_id JOIN "
            "customers c ON c.id = o.customer_id WHERE r.requested_on >= {start} AND "
            "r.requested_on < {end_next}{filters} GROUP BY r.reason",
     "filters": dict(_CUSTOMER, payment_method="o.payment_method = {value}",
                     channel="o.channel = {value}")},
    {"name": "cash_position", "label": "Company cash position", "kind": "change",
     "format": "money", "min_n": 1, "min_change": 25000, "any_filter": True,
     "sql": "SELECT 'lowest cash balance' AS segment, MIN(cb.cash_on_hand) AS value, COUNT(*) AS "
            "n FROM cash_balance cb WHERE cb.day >= {start} AND cb.day < {end_next} UNION ALL "
            "SELECT 'highest credit line drawn', MAX(cb.credit_line_drawn), COUNT(*) FROM "
            "cash_balance cb WHERE cb.day >= {start} AND cb.day < {end_next} UNION ALL SELECT "
            "'highest PayPal reserve held', MAX(cb.paypal_reserve_held), COUNT(*) FROM "
            "cash_balance cb WHERE cb.day >= {start} AND cb.day < {end_next} UNION ALL SELECT "
            "'cash at the end', cb.cash_on_hand, 1 FROM cash_balance cb WHERE cb.day = (SELECT "
            "MAX(e.day) FROM cash_balance e WHERE e.day >= {start} AND e.day < {end_next}) "
            "UNION ALL SELECT 'credit line left at the end', cb.credit_line_limit - "
            "cb.credit_line_drawn, 1 FROM cash_balance cb WHERE cb.day = (SELECT MAX(e.day) "
            "FROM cash_balance e WHERE e.day >= {start} AND e.day < {end_next})",
     "filters": {}},
    {"name": "cash_flows", "label": "Company cash flows", "kind": "change", "format": "money",
     "additive": True, "min_n": 10000, "min_change": 15000, "min_rel": 0.25, "any_filter": True,
     # direction: money "in", money "out", or "financing" (the credit line).
     "sql": "SELECT cm.category AS segment, SUM(ABS(cm.amount)) AS value, CASE WHEN "
            "cm.category LIKE 'credit line%' THEN 'financing' WHEN SUM(cm.amount) < 0 THEN "
            "'out' ELSE 'in' END AS direction FROM cash_movements cm "
            "WHERE cm.day >= {start} AND cm.day < {end_next} GROUP BY cm.category",
     "filters": {}},
    {"name": "supplier_terms", "label": "Days suppliers give us to pay (fewer is worse "
     "for cash)", "kind": "change",
     "format": "number", "decimals": 0, "delta_unit": " days", "what": "average for",
     "min_n": 2, "min_change": 5,
     "sql": "SELECT si.supplier AS segment, AVG(si.terms_days) AS value, COUNT(*) AS n FROM "
            "supplier_invoices si WHERE si.invoice_on >= {start} AND si.invoice_on < "
            "{end_next}{filters} GROUP BY si.supplier",
     "filters": {"category": "si.category = {value}"}},
    {"name": "upcoming_payments", "label": "Supplier invoices falling due",
     "kind": "level", "format": "money", "order": "desc", "min_n": 1, "limit": 4,
     "window": "next 30 days", "any_filter": True,
     "sql": "SELECT si.supplier AS segment, SUM(si.amount) AS value, COUNT(*) AS n FROM "
            "supplier_invoices si WHERE si.due_on >= {end_next} AND si.due_on < {due_until} "
            "GROUP BY si.supplier",
     "filters": {}},
    {"name": "supplier_late", "label": "Supplier invoices paid after the due date",
     "kind": "level", "format": "percent", "order": "desc", "min_n": 2, "report_above": 0.1,
     "sql": "SELECT si.supplier AS segment, 1.0 * SUM(CASE WHEN si.paid_on > si.due_on THEN 1 "
            "ELSE 0 END) / COUNT(*) AS value, COUNT(*) AS n FROM supplier_invoices si WHERE "
            "si.due_on >= {start} AND si.due_on < {end_next}{filters} GROUP BY si.supplier",
     "filters": {"category": "si.category = {value}"}},
    {"name": "business_log", "label": "Business log", "kind": "log",
     "sql": "SELECT b.kind, b.area, b.title AS segment, b.details, b.starts_on, b.ends_on "
            "FROM business_log b WHERE (b.starts_on < {end_next} AND COALESCE(b.ends_on, "
            "b.starts_on) >= {start}) OR (b.ends_on IS NULL AND b.starts_on >= {log_from} AND "
            "b.starts_on < {end_next}) ORDER BY b.starts_on",
     "filters": {}, "any_filter": True},
]
SIGNAL_KINDS = ("change", "level", "quotes", "log")

DEFAULT_MODEL = {
    "name": "Online shop",
    "currency": "$",
    "from": ("order_items oi JOIN orders o ON o.id = oi.order_id "
             "JOIN products p ON p.id = oi.product_id "
             "JOIN customers c ON c.id = o.customer_id"),
    "date": "o.ordered_on",
    "measures": {
        "revenue": {"label": "Revenue", "format": "money",
                    "sql": "SUM(CASE WHEN o.status <> 'cancelled' "
                           "THEN oi.quantity * oi.unit_price ELSE 0 END)"},
        "orders": {"label": "Orders", "format": "count",
                   "sql": "COUNT(DISTINCT CASE WHEN o.status <> 'cancelled' THEN o.id END)"},
        "placed_orders": {"label": "Orders placed", "format": "count",
                          "sql": "COUNT(DISTINCT o.id)"},
        "cancelled_orders": {"label": "Cancelled orders", "format": "count",
                             "sql": "COUNT(DISTINCT CASE WHEN o.status = 'cancelled' "
                                    "THEN o.id END)"},
        "units": {"label": "Units sold", "format": "count",
                  "sql": "SUM(CASE WHEN o.status <> 'cancelled' THEN oi.quantity ELSE 0 END)"},
        "customers": {"label": "Customers", "format": "count",
                      "sql": "COUNT(DISTINCT CASE WHEN o.status <> 'cancelled' "
                             "THEN o.customer_id END)"},
        "gross_profit": {"label": "Gross profit", "format": "money",
                         "sql": "SUM(CASE WHEN o.status <> 'cancelled' "
                                "THEN oi.quantity * (oi.unit_price - p.unit_cost) ELSE 0 END)"},
    },
    "ratios": {
        "aov": {"label": "Average order value", "num": "revenue", "den": "orders",
                "format": "money"},
        "units_per_order": {"label": "Units per order", "num": "units", "den": "orders",
                            "format": "number"},
        "avg_unit_price": {"label": "Average price per unit", "num": "revenue",
                           "den": "units", "format": "money"},
        "completion_rate": {"label": "Share of orders not cancelled", "num": "orders",
                            "den": "placed_orders", "format": "percent"},
        "cancellation_rate": {"label": "Cancellation rate", "num": "cancelled_orders",
                              "den": "placed_orders", "format": "percent"},
        "gross_margin": {"label": "Gross margin", "num": "gross_profit", "den": "revenue",
                         "format": "percent"},
        "revenue_per_customer": {"label": "Revenue per customer", "num": "revenue",
                                 "den": "customers", "format": "money"},
    },
    "dimensions": {
        "category": {"label": "Product category", "sql": "p.category"},
        "product": {"label": "Product", "sql": "p.name"},
        "country": {"label": "Country", "sql": "c.country"},
        "city": {"label": "City", "sql": "c.city"},
        "channel": {"label": "Sales channel", "sql": "o.channel"},
        "payment_method": {"label": "Payment method", "sql": "o.payment_method"},
        "acquisition_channel": {"label": "Customer acquisition channel",
                                "sql": "c.acquisition_channel"},
        "segment": {"label": "Customer segment", "sql": "c.segment"},
        "customer_type": {"label": "New vs returning customers",
                          "sql": "CASE WHEN c.joined_on >= {period_start} "
                                 "THEN 'new' ELSE 'returning' END"},
        "coupon": {"label": "Coupon", "sql": "COALESCE(o.coupon_code, 'none')"},
    },
    "drivers": ["category", "country", "channel", "payment_method", "customer_type",
                "acquisition_channel", "segment"],
    "factors": {"measure": "revenue",
                "chain": ["placed_orders", "completion_rate", "units_per_order",
                          "avg_unit_price"]},
    # Service signals: the shop's operational data, compared over the same
    # periods as the sales (see SIGNAL_KINDS). Optional; a query that fails
    # (no such table) is skipped.
    "signals": SIGNALS,
}


class ModelError(ValueError):
    """The semantic model is not usable; the message says what to fix."""


def default_model():
    return copy.deepcopy(DEFAULT_MODEL)


def parse(text_or_dict):
    """A semantic model from JSON text or a dict; raises ``ModelError``."""

    if isinstance(text_or_dict, str):
        if not text_or_dict.strip():
            return default_model()
        try:
            model = json.loads(text_or_dict)
        except ValueError as exc:
            raise ModelError(f"The semantic model is not valid JSON: {exc}") from None
    else:
        model = copy.deepcopy(text_or_dict)
    validate(model)
    return model


def validate(model):
    if not isinstance(model, dict):
        raise ModelError("The semantic model must be a JSON object.")
    for key in ("from", "date", "measures", "dimensions"):
        if not model.get(key):
            raise ModelError(f"The semantic model needs '{key}'.")
    if not isinstance(model["measures"], dict) or not isinstance(model["dimensions"], dict):
        raise ModelError("'measures' and 'dimensions' must be objects.")
    for name, spec in model["measures"].items():
        if not isinstance(spec, dict) or not spec.get("sql"):
            raise ModelError(f"Measure '{name}' needs 'sql'.")
        if spec.get("format", "number") not in FORMATS:
            raise ModelError(f"Measure '{name}': format must be one of {', '.join(FORMATS)}.")
    for name, spec in (model.get("ratios") or {}).items():
        if not isinstance(spec, dict):
            raise ModelError(f"Ratio '{name}' must be an object.")
        for side in ("num", "den"):
            if spec.get(side) not in model["measures"]:
                raise ModelError(f"Ratio '{name}': '{side}' must name a measure.")
    for name, spec in model["dimensions"].items():
        if not isinstance(spec, dict) or not spec.get("sql"):
            raise ModelError(f"Dimension '{name}' needs 'sql'.")
    for name in model.get("drivers") or []:
        if name not in model["dimensions"]:
            raise ModelError(f"Driver '{name}' is not a dimension.")
    for spec in model.get("signals") or []:
        if not isinstance(spec, dict) or not spec.get("name") or not spec.get("sql"):
            raise ModelError("Every signal needs 'name' and 'sql'.")
        if spec.get("kind", "change") not in SIGNAL_KINDS:
            raise ModelError(f"Signal '{spec['name']}': kind must be one of "
                             f"{', '.join(SIGNAL_KINDS)}.")
    factors = model.get("factors")
    if factors:
        known = set(model["measures"]) | set(model.get("ratios") or {})
        if factors.get("measure") not in model["measures"]:
            raise ModelError("'factors.measure' must name a measure.")
        if not all(f in known for f in factors.get("chain") or []):
            raise ModelError("Every name in 'factors.chain' must be a measure or ratio.")
    return model


def metric_names(model):
    return list(model["measures"]) + list(model.get("ratios") or {})


def metric_spec(model, name):
    if name in model["measures"]:
        return model["measures"][name]
    return (model.get("ratios") or {}).get(name)


def label(model, name):
    spec = metric_spec(model, name) or model["dimensions"].get(name) or {}
    return spec.get("label") or name.replace("_", " ")


def fmt_kind(model, name):
    return (metric_spec(model, name) or {}).get("format", "number")


def drivers(model):
    return list(model.get("drivers") or model["dimensions"])
