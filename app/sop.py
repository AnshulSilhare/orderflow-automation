"""The SOP (standard operating procedure) of each role, one A4 page each.

Each has a picture of the real order page with the numbers of the steps. Words between *stars* are written the same way in the app: buttons, fields, pages and headings. A test looks for each
of them on the real pages. Limits in numbers come from the code, and time limits from the step_limits table.
"""
from app.ai_reason import CALLS_PER_HOUR
from app.moves import MAX_REASON
from app.rules import MAX_OVERDUE_DAYS
from app.timing import ESCALATE_AT, REMIND_AT, TOP_AT
from app.workflow import CANCEL_ROLES, MANAGER, NAMES

VERSION, DATE, KEPT_BY = "2.0", "26 December 2026", MANAGER


# What a role does, for the page where the role is chosen
JOBS = {
    "Sales": "Checks new orders and confirms them.",
    "Accounts": "Runs the credit check.",
    "Credit approver": "Releases or rejects orders on hold.",
    "Warehouse": "Checks the stock and picks the orders.",
    "Planning": "Gives a date when stock is short.",
    "Transport": "Loads the orders and sends them out.",
    MANAGER: "Helps with every late order.",
}
# What has to be done in a step, for the list in My work
TO_DO = {
    "ORDER_ENTRY": "Check and confirm the order", "CREDIT_CHECK": "Run the credit check", "CREDIT_HOLD": "Release or reject the order",
    "STOCK_CHECK": "Run the stock check", "BACKORDER_DATE": "Give a date for the stock", "BACKORDER_WAIT": "Enter the stock when it comes",
    "PICKING": "Pick every line", "STAGING": "Load and dispatch",
}


# Each step is (text, place). The place is where its number stands in the picture: "#id" of a part of the page, or the words of a
# button or link. scripts/sop_pictures.py puts the numbers there, and a test looks for each place on the real page.
def first_steps(role, order="Open the first order, it is the most urgent."):
    return [(f"Look at your role at the top. If it is not *{role}*, open *Change role* and choose it.", "Change role"), (f"Open *My work*. {order}", "My work")]


READ = ("Read the notes.", "#notes")
LATE = ("Only if the step is late: press *Suggest a reason*. If it is right, press *Confirm*.", "Suggest a reason")
CANCEL = "open *Cancel this order*, type why in *Reason* and press *Cancel the order*."

# Under the steps, the same for every role that owns a step
HELP = ["Late, but no note says why: open *Add a note*, type why, press *Add note*. Do it before you finish the step.",
        "A suggestion is already there: only check it. If it is wrong, use *Or another reason* and press *Change*."]
RED = ("A red message appears", MANAGER, "Read it first. Nothing was changed.")
NO_TIME = ("You cannot finish in time", MANAGER, "Tell them before the limit.")


def part(picture, order, steps, title="", hours=0, note=""):
    """One picture and its steps. The picture is taken of this dummy order, `hours` after the start of the demo data.
    `note` is typed into the order first, if the dummy order has none."""
    return {"title": title, "picture": picture, "order": order, "steps": steps, "hours": hours, "note": note}


SOPS = {
    "sales": {
        "role": "Sales",
        "purpose": "Only complete orders go into the process, so no later step has to stop and ask.",
        "when": [f"An order is in *{NAMES['ORDER_ENTRY']}*.", "A customer wants to cancel an order that is not dispatched yet."],
        "parts": [part("sales", "SO-1055", [
            *first_steps("Sales"),
            ("Check the items and quantities.", "#items"),
            READ, LATE,
            ("If the order is right, press *Confirm the order*.", "Confirm the order"),
            (f"Only if the customer cancels: {CANCEL}", "#cancel"),
        ])],
        "rules": ["The app needs a customer, at least one item and a promised date. Then the order goes to Credit check.",
                  "To cancel an order in a later step, open it on the *Order board*. Reserved stock is free again. A cancelled order cannot be brought back."],
        "wrong": [("A customer, item, quantity or date is wrong or missing", MANAGER, "Do not confirm. Add a note. This demo has no page to change an order."),
                  NO_TIME, RED],
        "recorded": ["\"Order complete\", or \"Cancelled\" with your reason."],
    },
    "accounts": {
        "role": "Accounts",
        "purpose": "Every order is checked against the same credit rule, with the numbers saved.",
        "when": [f"An order is in *{NAMES['CREDIT_CHECK']}*."],
        "parts": [part("accounts", "SO-1058", [
            *first_steps("Accounts"),
            ("Read the numbers under *Customer credit*.", "#credit"),
            READ, LATE,
            ("Press *Run the credit check*.", "Run the credit check"),
        ], hours=1, note="Many orders came in today, the check started late.")],
        "rules": ["The app decides, not you. It adds outstanding, other open orders past credit and this order.",
                  f"Credit hold: the total is more than the limit, or the oldest unpaid bill is more than {MAX_OVERDUE_DAYS} days overdue. "
                  f"Exactly at the limit passes. Day {MAX_OVERDUE_DAYS} passes.",
                  "Everything else goes to Stock check."],
        "wrong": [("A number under *Customer credit* looks wrong", MANAGER, "Do not run the check. Add a note."),
                  ("The order is on hold and Sales asks why", "Credit approver", "This role decides now."), NO_TIME, RED],
        "recorded": ["Passed or on hold, with the limit, outstanding, other open orders, this order, the total and the days overdue."],
    },
    "credit-approver": {
        "role": "Credit approver",
        "purpose": "A person decides about each order on hold, and gives a reason.",
        "when": [f"An order is in *{NAMES['CREDIT_HOLD']}*."],
        "parts": [part("credit-approver", "SO-1050", [
            *first_steps("Credit approver"),
            ("Read the numbers under *Customer credit*.", "#credit"),
            READ, LATE,
            ("Type in *Reason* why you release or reject.", "#why"),
            ("If the order can go on, press *Release the order*.", "Release the order"),
            ("If it cannot, press *Reject and cancel*.", "Reject and cancel"),
        ])],
        "rules": ["Release: the order goes to Stock check. The credit rule does not run again.",
                  "Reject: the order is cancelled. This cannot be undone.",
                  f"Without a reason the app saves nothing. {MAX_REASON} characters at most."],
        "wrong": [("The credit numbers look wrong", "Accounts", "Do this before you decide."),
                  ("You do not know when the customer will pay", "Sales", "Do this before you decide."), NO_TIME, RED],
        "recorded": ["\"Released\" or \"Rejected\", with your reason."],
    },
    "warehouse": {
        "role": "Warehouse",
        "purpose": "Stock is promised only once, and each order is picked complete.",
        "when": [f"An order is in *{NAMES['STOCK_CHECK']}*.", f"An order is in *{NAMES['PICKING']}*. The picture shows this step."],
        "parts": [part("warehouse", "SO-1048", [
            *first_steps("Warehouse"),
            ("Read *Items*. In Picking, pick every line.", "#items"),
            READ, LATE,
            ("In Picking, press *All lines picked*. In Stock check, press *Run the stock check* at the same place.", "All lines picked"),
        ])],
        "rules": ["Stock check: if every item is available, all are reserved and the order goes to Picking. Available is on hand minus reserved.",
                  "One item is short: nothing is reserved and the whole order goes to Planning. There are no part shipments.",
                  "After Picking the order goes to Transport."],
        "wrong": [("The shelf has less than the app says", MANAGER, "Do not press *All lines picked*. Add a note."),
                  ("Someone asks when short stock will come", "Planning", "Planning sets the date."), NO_TIME, RED],
        "recorded": ["\"All items reserved\", or each short item with needed and available. \"All lines picked\"."],
    },
    "planning": {
        "role": "Planning",
        "purpose": "Every order that waits for stock has a date, and goes on when the stock is there.",
        "when": [f"Task A: stock is short and no date is set. The step is *{NAMES['BACKORDER_DATE']}*.",
                 f"Task B: the stock has come. The step is *{NAMES['BACKORDER_WAIT']}*."],
        "parts": [
            part("planning-a", "SO-1053", [
                *first_steps("Planning", "Open an order that needs a date."),
                READ,
                ("Ask the supplier for the day. Enter it in *Expected date*.", "#date"),
                ("Press *Save the date*.", "Save the date"),
            ], title="Task A: Give a date"),
            part("planning-b", "SO-1046", [
                *first_steps("Planning", "Open the order whose stock has come."),
                READ,
                ("Count what came in. Enter the number in *Received*.", "#finish input[type=number]"),
                ("Press *Stock arrived, check again*.", "Stock arrived, check again"),
            ], title="Task B: Stock has come"),
        ],
        "rules": ["Only if the step is late: under *Why is it late?* press *Suggest a reason*. If it is right, press *Confirm*.",
                  "The date must be a working day, Monday to Saturday, and not over yet.",
                  "Enough stock: all items are reserved and the order goes to Picking.", "Still short: do Task A again."],
        "wrong": [("The supplier gives no date", MANAGER, "Add a note."),
                  ("The stock does not come on the date", "Manager and Sales", "Add a note. The date cannot be changed while the order waits."), NO_TIME, RED],
        "recorded": ["The expected date. What was received, and if all items were reserved."],
    },
    "transport": {
        "role": "Transport",
        "purpose": "Picked orders leave on a vehicle, and the app shows them as dispatched only when they have left.",
        "when": [f"An order is in *{NAMES['STAGING']}*."],
        "parts": [part("transport", "SO-1049", [
            *first_steps("Transport"),
            ("Load the goods listed under *Items*.", "#items"),
            READ, LATE,
            ("When the vehicle has left, press *Loaded and dispatched*.", "Loaded and dispatched"),
        ])],
        "rules": ["The items are taken out of stock. The order value is added to the customer's outstanding amount.",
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
        "parts": [part("manager", "SO-1048", [
            *first_steps(MANAGER),
            ("Read the step and the owner. Ask the owner what is missing.", "#now"),
            READ, LATE,
            ("Only if the owner cannot do it: finish the step with the SOP of that role.", "#finish"),
            (f"Only if the order must stop: {CANCEL}", "#cancel"),
        ])],
        "rules": ["You can do every step, but you cannot skip one. A cancelled order cannot be brought back. Its reserved stock is free again.",
                  "To start the demo again: on the *Order board* open *Reset demo data* and press *Reset now*. Everyone's changes are deleted, with their history."],
        "wrong": [("A credit number is wrong", "Accounts", ""), ("Stock is wrong", "Warehouse", ""), ("The stock does not come on the date", "Planning", ""),
                  ("The app does not open, or says the time limit check did not work", "The person who runs the app", "First wait a few seconds and open it again.")],
        "recorded": ["Each step you do, saved as Manager and not as the owner."],
    },
}
RECORDED_FOR_ALL = ["*History* shows the time, your role, the change and why. Notes and delay reasons are saved too.",
                    "The app saves your role, not your name. Type dummy data only."]


def steps_of(role, limits) -> list:
    """[(step, time limit in words)] for the steps this role owns, from the step_limits table."""
    return [(NAMES[step], f"{row.limit_hours} working hours" if row.limit_hours is not None else "until 18:30 on the expected date")
            for step in NAMES if (row := limits.get(step)) and row.owner_role == role]


def halves(text) -> tuple[str, str]:
    """"Reject: the order is cancelled." is shown in two columns: ("Reject", "The order is cancelled."). Without a colon the first one is empty."""
    when, colon, what = text.partition(": ")
    return (when, what[0].upper() + what[1:]) if colon else ("", text)


def time_marks(role) -> list[tuple[str, str]]:
    """What happens when a part of the time limit is used, for the line in the SOP."""
    if role == MANAGER:
        return []
    return [(f"{REMIND_AT:.0%} of the time used", "You get one *Reminder* in *My work*."), (f"{ESCALATE_AT:.0%}", "The step is late and the Manager is told."),
            (f"{TOP_AT:.0%}", "The order is in red at the top of the *Order board*.")]


def time_rules(role) -> list[str]:
    if role == MANAGER:
        return ["The Manager has no own time limit. The late step keeps counting until it is finished.",
                f"At {TOP_AT:.0%} of its limit the order is also in red at the top of the *Order board*."]
    return ["Only Monday to Saturday, 9:30 to 18:30, is counted."]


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
