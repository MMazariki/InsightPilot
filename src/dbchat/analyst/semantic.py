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
