"""The SOP (standard operating procedure) of each role, one A4 page each.

Words between *stars* are written the same way in the app: buttons, fields, pages and headings. A test looks for each
of them on the real pages. Limits in numbers come from the code, and time limits from the step_limits table.
"""
from app.ai_reason import CALLS_PER_HOUR
from app.moves import MAX_REASON
from app.rules import MAX_OVERDUE_DAYS
from app.timing import ESCALATE_AT, REMIND_AT, TOP_AT
from app.workflow import CANCEL_ROLES, MANAGER, NAMES

VERSION, DATE, KEPT_BY = "1.0", "26 December 2026", MANAGER


def open_order(role):
    return [
        "Open the app.",
        f"Choose *{role}* in *Your role* at the top.",
        "Press *Set role*.",
        "Open *My work*.",
        "Open the first order. The most urgent is first.",
    ]


def say_why(role):
    return [
        "Read *Notes*.",
        f"If no note says why, type it in *New note as {role}*.",
        "If you typed a note, press *Add note*.",
        "If there is no suggestion yet, press *Suggest a reason*.",
        "Read the suggestion under *Delay reason*.",
        "If it is right, press *Confirm*.",
        "If it is wrong, choose the right one in *Or another reason*.",
        "If you chose another one, press *Change*.",
    ]


START = "Open your order"
LATE = "If the step is late and has no delay reason yet: record why before you finish it"
CANCEL = ("Only if the order must be cancelled", [
    "Open the order on the *Order board*.",
    "Open *Cancel this order*.",
    "Type why in *Reason*.",
    "Press *Cancel the order*.",
])
SAVED = "Read the green message. It names the next step."
RED = ("A red message appears", MANAGER, "Read the message first. Nothing was changed.")
NO_TIME = ("You cannot finish in time", MANAGER, "Do this before the time limit is over.")

SOPS = {
    "sales": {
        "role": "Sales",
        "purpose": "Only complete orders go into the process, so no later step has to stop and ask.",
        "when": [f"An order is in *{NAMES['ORDER_ENTRY']}*.", "A customer wants to cancel an order that is not dispatched yet."],
        "steps": [
            (START, open_order("Sales")),
            (LATE, say_why("Sales")),
            ("Send the order on", [
                "Check the customer and the promised date under the order number.",
                "Check each item and quantity under *Items*.",
                "Press *Confirm the order*.",
                SAVED,
            ]),
            CANCEL,
        ],
        "rules": ["The app needs a customer, at least one item and a promised date. Then the order goes to Credit check.",
                  "Cancel: reserved stock is free again. A cancelled order cannot be brought back."],
        "wrong": [("A customer, item, quantity or date is wrong or missing", MANAGER, "Do not confirm. Add a note. This demo has no page to change an order."),
                  ("The customer asks why the order is waiting", "The owner of the step", "The name of the role is at the top of the order."), NO_TIME, RED],
        "recorded": ["\"Order complete\", or \"Cancelled\" with your reason."],
    },
    "accounts": {
        "role": "Accounts",
        "purpose": "Every order is checked against the same credit rule, with the numbers saved.",
        "when": [f"An order is in *{NAMES['CREDIT_CHECK']}*."],
        "steps": [
            (START, open_order("Accounts")),
            (LATE, say_why("Accounts")),
            ("Check the credit", [
                "Read the numbers under *Customer credit*.",
                "Press *Run the credit check*.",
                SAVED,
            ]),
        ],
        "rules": ["The app decides, not you. It adds outstanding, other open orders past credit and this order.",
                  "Total more than the credit limit: Credit hold. Exactly at the limit passes.",
                  f"Oldest unpaid bill more than {MAX_OVERDUE_DAYS} days overdue: Credit hold. Day {MAX_OVERDUE_DAYS} passes.",
                  "Everything else: the order goes to Stock check."],
        "wrong": [("A number under *Customer credit* looks wrong", MANAGER, "Do not run the check. Add a note."),
                  ("The order is on hold and Sales asks why", "Credit approver", "This role decides now."), NO_TIME, RED],
        "recorded": ["Passed or on hold, with the limit, outstanding, other open orders, this order, the total and the days overdue."],
    },
    "credit-approver": {
        "role": "Credit approver",
        "purpose": "A person decides about each order on hold, and gives a reason.",
        "when": [f"An order is in *{NAMES['CREDIT_HOLD']}*."],
        "steps": [
            (START, open_order("Credit approver")),
            (LATE, say_why("Credit approver")),
            ("Decide", [
                "Read why the order is on hold, under *Next action: Credit hold*.",
                "Read *Notes*.",
                "Decide if the order can go on.",
                f"Type why in *Reason*, {MAX_REASON} characters at most.",
                "If it can go on, press *Release the order*.",
                "If it cannot, press *Reject and cancel*.",
                "Read the green message.",
            ]),
        ],
        "rules": ["Release: the order goes to Stock check. The credit rule does not run again.",
                  "Reject: the order is cancelled. This cannot be undone.",
                  "Without a reason the app saves nothing."],
        "wrong": [("The credit numbers look wrong", "Accounts", "Do this before you decide."),
                  ("You do not know when the customer will pay", "Sales", "Do this before you decide."), NO_TIME, RED],
        "recorded": ["\"Released\" or \"Rejected\", with your reason."],
    },
    "warehouse": {
        "role": "Warehouse",
        "purpose": "Stock is promised only once, and each order is picked complete.",
        "when": [f"An order is in *{NAMES['STOCK_CHECK']}*.", f"An order is in *{NAMES['PICKING']}*."],
        "steps": [
            (START, open_order("Warehouse")),
            (LATE, say_why("Warehouse")),
            ("If the step is Stock check", [
                "Press *Run the stock check*.",
                SAVED,
            ]),
            ("If the step is Picking", [
                "Pick every line under *Items*.",
                "Compare the picked quantities with the list.",
                "Press *All lines picked*.",
                SAVED,
            ]),
        ],
        "rules": ["Available stock is on hand minus reserved.",
                  "Every item is available: all are reserved and the order goes to Picking.",
                  "One item is short: nothing is reserved and the whole order goes to Planning. There are no part shipments.",
                  "After Picking the order goes to Transport."],
        "wrong": [("The shelf has less than the app says", MANAGER, "Do not press *All lines picked*. Add a note."),
                  ("Someone asks when short stock will come", "Planning", "Planning sets the date."), NO_TIME, RED],
        "recorded": ["\"All items reserved\", or each short item with needed and available.", "\"All lines picked\"."],
    },
    "planning": {
        "role": "Planning",
        "purpose": "Every order that waits for stock has a date, and goes on when the stock is there.",
        "when": [f"An order is in *{NAMES['BACKORDER_DATE']}*.", f"An order is in *{NAMES['BACKORDER_WAIT']}* and the stock has come."],
        "steps": [
            (START, open_order("Planning")),
            (LATE, say_why("Planning")),
            ("If the step is Backorder: set date", [
                "Ask the supplier when the stock will come.",
                "Enter the day in *Expected date*.",
                "Press *Save the date*.",
                SAVED,
            ]),
            ("If the step is Backorder: wait for stock", [
                "Wait until the stock is there.",
                "Count what came in.",
                "Enter the number in *Received*, for each item shown.",
                "Press *Stock arrived, check again*.",
                SAVED,
            ]),
        ],
        "rules": ["The date must be a working day, Monday to Saturday, and not over yet.",
                  "Enough stock: all items are reserved and the order goes to Picking.",
                  "Still short: the order goes back to *Backorder: set date*. Ask for a new date.",
                  "No item is shown: enough stock is free now. Only press the button."],
        "wrong": [("The supplier gives no date", MANAGER, "Add a note."),
                  ("The stock does not come on the date", "Manager and Sales", "Add a note. The date cannot be changed while the order waits."), NO_TIME, RED],
        "recorded": ["The expected date.", "What was received, and if all items were reserved."],
    },
    "transport": {
        "role": "Transport",
        "purpose": "Picked orders leave on a vehicle, and the app shows them as dispatched only when they have left.",
        "when": [f"An order is in *{NAMES['STAGING']}*."],
        "steps": [
            (START, open_order("Transport")),
            (LATE, say_why("Transport")),
            ("Send the goods", [
                "Arrange a vehicle.",
                "Compare the goods with the list under *Items*.",
                "Load the goods.",
                "Send the vehicle.",
                "Press *Loaded and dispatched*.",
                "Read the green message.",
            ]),
        ],
        "rules": ["The items are taken out of stock.",
                  "The order value is added to the customer's outstanding amount.",
                  "A dispatched order cannot be cancelled or moved back."],
        "wrong": [("Goods are missing or damaged", "Warehouse", "Do not press the button. Add a note."),
                  ("There is no vehicle", MANAGER, "Add a note."),
                  ("The customer asks to wait", "Sales", "Add a note."), NO_TIME, RED],
        "recorded": ["\"Loaded and dispatched\", with the amount added to the customer's outstanding amount."],
    },
    "manager": {
        "role": MANAGER,
        "purpose": "Late orders get help, and every delay has a reason.",
        "when": ["A step has reached its time limit. The order is then in your *My work*, with the word *Escalated*.",
                 "Another role asks you for help."],
        "steps": [
            (START, open_order(MANAGER)),
            ("Find out what is wrong", [
                "Read the step and the owner at the top of the order.",
                "Ask the owner what is missing.",
            ]),
            ("If the step has no delay reason yet: record why before it is finished", say_why(MANAGER)),
            ("Only if the owner cannot finish the step", [
                "Do the step with the SOP of that role. You have the same buttons.",
            ]),
            CANCEL,
            ("Only if the demo must start again", [
                "Open the *Order board*.",
                "Open *Reset demo data*.",
                "Press *Reset now*.",
            ]),
        ],
        "rules": ["You can do every step, but you cannot skip one.",
                  "Cancel: reserved stock is free again. A cancelled order cannot be brought back.",
                  "Reset: everyone's changes are deleted, with their history."],
        "wrong": [("A credit number is wrong", "Accounts", ""), ("Stock is wrong", "Warehouse", ""), ("The stock does not come on the date", "Planning", ""),
                  ("The app does not open, or says the time limit check did not work", "The person who runs the app", "First wait a few seconds and open it again.")],
        "recorded": ["Each step you do, saved as Manager and not as the owner."],
    },
}
SLUG = {sop["role"]: slug for slug, sop in SOPS.items()}
RECORDED_FOR_ALL = ["*History* shows the time, your role, the change and why. Notes and delay reasons are saved too.",
                    "The app saves your role, not your name. Type dummy data only."]


def steps_of(role, limits) -> list:
    """[(step, time limit in words)] for the steps this role owns, from the step_limits table."""
    return [(NAMES[step], f"{row.limit_hours} working hours" if row.limit_hours is not None else "until 18:30 on the expected date")
            for step in NAMES if (row := limits.get(step)) and row.owner_role == role]


def time_rules(role) -> list[str]:
    if role == MANAGER:
        return ["The Manager has no own time limit. The late step keeps counting until it is finished.",
                f"At {TOP_AT:.0%} of its limit the order is also in red at the top of the *Order board*."]
    return ["Only Monday to Saturday, 9:30 to 18:30, is counted.",
            f"{REMIND_AT:.0%} of the time used: you get one *Reminder* in *My work*. {ESCALATE_AT:.0%}: the step is late and the Manager is told. "
            f"{TOP_AT:.0%}: the order is in red at the top of the *Order board*."]


# For the page with the maps
WHEN_LATE = [
    (f"{REMIND_AT:.0%} of the time used", "The owner gets one reminder in My work."),
    (f"{ESCALATE_AT:.0%}", "The step is late. The Manager is told once."),
    (f"{TOP_AT:.0%}", "The order is in red at the top of the Order board."),
    ("Delay reason", "The owner or the Manager asks for a suggestion from the notes. "
                     f"AI suggests, or fixed keywords if the AI cannot be used or after {CALLS_PER_HOUR} AI calls in an hour. "
                     "It counts only after a person confirms or changes it. It never moves an order."),
]
CANCEL_RULE = f"{' or the '.join(CANCEL_ROLES)} can cancel an order in any step before dispatch, with a reason. The owner of a step or the {MANAGER} finishes it. No step can be skipped."
