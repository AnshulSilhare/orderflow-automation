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

# What can be done in each step. The server picks the next step, never the browser.
ACTIONS = {
    "ORDER_ENTRY": ["confirm"],
    "CREDIT_CHECK": ["check_credit"],
    "CREDIT_HOLD": ["release", "reject"],
    "STOCK_CHECK": ["check_stock"],
    "BACKORDER_DATE": ["set_date"],
    "BACKORDER_WAIT": ["arrived"],
    "PICKING": ["picked"],
    "STAGING": ["dispatch"],
}
AFTER_CREDIT = ["STOCK_CHECK", "BACKORDER_DATE", "BACKORDER_WAIT", "PICKING", "STAGING"]  # these orders count in the credit check
STOCK_RESERVED = ["PICKING", "STAGING"]

MANAGER = "Manager"
CANCEL_ROLES = ["Sales", MANAGER]
ROLES = [*dict.fromkeys(owner for _, owner, _ in STEPS.values()), MANAGER]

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

# The 4 stages, each with its own colour (s1 to s4 in style.css). They are only for the look, no rule uses them.
STAGES = [
    ("Order entry", ["ORDER_ENTRY"]),
    ("Credit", ["CREDIT_CHECK", "CREDIT_HOLD"]),
    ("Stock and picking", ["STOCK_CHECK", "BACKORDER_DATE", "BACKORDER_WAIT", "PICKING"]),
    ("Dispatch", ["STAGING", DISPATCHED]),
]
STAGE_OF = {name: f"s{n}" for n, (_, steps) in enumerate(STAGES, 1) for step in steps for name in (step, NAMES[step], *STEPS.get(step, ())[1:2])}


def stage_of(name) -> str:
    """The colour class of a step or a role. s0 is grey, for the Manager and for a cancelled order, which belong to no stage."""
    return STAGE_OF.get(name, "s0")


def steps_ahead(current: str) -> list[str]:
    """Steps still to come if nothing else goes wrong. A side step returns to the normal path."""
    after = {"CREDIT_HOLD": "CREDIT_CHECK", "BACKORDER_DATE": "STOCK_CHECK", "BACKORDER_WAIT": "STOCK_CHECK"}
    place = after.get(current, current)
    ahead = NORMAL_PATH[NORMAL_PATH.index(place) + 1:] if place in NORMAL_PATH else []
    return ["BACKORDER_WAIT", *ahead] if current == "BACKORDER_DATE" else ahead
