"""The steps an order goes through, and the columns of the board."""

# step: (name, owner role, example time limit in working hours)
# These are the starting values. The app reads owners and limits from the step_limits table.
STEPS = {
    "ORDER_ENTRY": ("Order entry", "Sales", 2),
    "CREDIT_CHECK": ("Credit check", "Accounts", 2),
    "CREDIT_HOLD": ("Credit hold", "Credit approver", 4),
    "STOCK_CHECK": ("Stock check", "Warehouse", 2),
    "BACKORDER_DATE": ("Backorder: set date", "Planning", 4),
    "BACKORDER_WAIT": ("Backorder: wait for stock", "Planning", None),  # until the expected date
    "PICKING": ("Picking", "Warehouse", 8),
    "STAGING": ("Staging and vehicle", "Transport", 4),
}
DISPATCHED, CANCELLED = "DISPATCHED", "CANCELLED"
NAMES = {step: name for step, (name, _, _) in STEPS.items()} | {DISPATCHED: "Dispatched", CANCELLED: "Cancelled"}

# The way through when nothing goes wrong
NORMAL_PATH = ["ORDER_ENTRY", "CREDIT_CHECK", "STOCK_CHECK", "PICKING", "STAGING"]

# Columns for open orders. The two backorder steps share one column.
COLUMNS = [
    ("Order entry", ["ORDER_ENTRY"]),
    ("Credit check", ["CREDIT_CHECK"]),
    ("Credit hold", ["CREDIT_HOLD"]),
    ("Stock check", ["STOCK_CHECK"]),
    ("Backorder", ["BACKORDER_DATE", "BACKORDER_WAIT"]),
    ("Picking", ["PICKING"]),
    ("Staging and vehicle", ["STAGING"]),
]


def steps_ahead(current: str) -> list[str]:
    """Steps still to come if nothing else goes wrong. A side step returns to the normal path."""
    after = {"CREDIT_HOLD": "CREDIT_CHECK", "BACKORDER_DATE": "STOCK_CHECK", "BACKORDER_WAIT": "STOCK_CHECK"}
    place = after.get(current, current)
    ahead = NORMAL_PATH[NORMAL_PATH.index(place) + 1:] if place in NORMAL_PATH else []
    return ["BACKORDER_WAIT", *ahead] if current == "BACKORDER_DATE" else ahead
