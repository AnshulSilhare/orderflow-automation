"""Dummy data: 12 customers, 20 items and 60 orders. All names and numbers are made up.

Run it to reset the demo:  python -m data.seed
The random seed is fixed, so the same orders come back each time. Dates count back from today.
"""
import csv
import random
from datetime import timedelta
from pathlib import Path

from app.database import Session, engine
from app.models import AuditLog, Base, Customer, DemoState, Item, Note, Order, OrderLine, StepLimit, StepLog, Suggestion
from app.rules import credit_check
from app.suggestions import CONFIRMED, SAMPLE
from app.timing import add_hours, end_of_day, now
from app.workflow import CANCELLED, DISPATCHED, STEPS, STOCK_RESERVED

PLANTED = Path(__file__).with_name("planted.csv")

CUSTOMERS = [  # name, credit limit, outstanding, days the oldest bill is overdue
    ("Zulmekra Retail", 1500000, 320000, 0),
    ("Morthavika Stores", 1200000, 210000, 4),
    ("Quibdrano Mart", 500000, 460000, 0),       # near its limit
    ("Pashtiva Traders", 1000000, 180000, 0),
    ("Orlunthe Homeware", 1400000, 400000, 9),
    ("Kesthavro Distributors", 2000000, 650000, 0),
    ("Brindolu Supermart", 800000, 785000, 3),   # near its limit
    ("Namrivo Stores", 900000, 120000, 0),
    ("Jalvenda Traders", 1000000, 300000, 23),   # an old bill is unpaid
    ("Ulmetra Wholesale", 2500000, 900000, 6),
    ("Sorvikanu Homes", 1100000, 260000, 0),
    ("Thandrivel Bazaar", 1300000, 350000, 11),
]
NEAR_LIMIT_A, NEAR_LIMIT_B, OLD_BILL = 2, 6, 8
CLEAR = [i for i in range(12) if i not in (NEAR_LIMIT_A, NEAR_LIMIT_B, OLD_BILL)]

ITEMS = [  # name, price
    ("Steel water bottle 1 L", 420), ("Lunch box, 3 tiers", 560), ("Pressure cooker 5 L", 1450),
    ("Non-stick pan 26 cm", 890), ("Glass jar set of 6", 640), ("Dinner plate set of 12", 1180),
    ("Tea cup set of 6", 380), ("Mixing bowl set of 3", 520), ("Chopping board", 260),
    ("Kitchen knife set", 710), ("Storage box 20 L", 490), ("Laundry basket", 430),
    ("Floor mop with bucket", 960), ("Folding drying rack", 1240), ("Bath towel set of 2", 580),
    ("Bedsheet, double", 850), ("Pillow, pack of 2", 690), ("Table lamp", 780),
    ("Wall clock", 540), ("Door mat", 220),
]
SHORT_ITEMS = [2, 13, 17]  # used only by the three open orders that wait for stock

# Open orders, oldest first: hours spent in each finished step, then hours so far in the current step
OPEN = {
    46: ([("ORDER_ENTRY", 1), ("CREDIT_CHECK", 1), ("STOCK_CHECK", 1), ("BACKORDER_DATE", 2)], ("BACKORDER_WAIT", 40)),
    47: ([("ORDER_ENTRY", 1), ("CREDIT_CHECK", 1), ("STOCK_CHECK", 1), ("BACKORDER_DATE", 3)], ("BACKORDER_WAIT", 30)),
    48: ([("ORDER_ENTRY", 1), ("CREDIT_CHECK", 1), ("STOCK_CHECK", 1.5)], ("PICKING", 19)),
    49: ([("ORDER_ENTRY", 1), ("CREDIT_CHECK", 1), ("STOCK_CHECK", 1), ("PICKING", 6)], ("STAGING", 9)),
    50: ([("ORDER_ENTRY", 1), ("CREDIT_CHECK", 0.5)], ("CREDIT_HOLD", 11)),
    51: ([("ORDER_ENTRY", 1), ("CREDIT_CHECK", 0.5), ("STOCK_CHECK", 0.5), ("PICKING", 6)], ("STAGING", 1.5)),
    52: ([("ORDER_ENTRY", 1), ("CREDIT_CHECK", 1)], ("CREDIT_HOLD", 5.5)),
    53: ([("ORDER_ENTRY", 0.8), ("CREDIT_CHECK", 1), ("STOCK_CHECK", 1)], ("BACKORDER_DATE", 3.4)),
    54: ([("ORDER_ENTRY", 1), ("CREDIT_CHECK", 0.7), ("STOCK_CHECK", 0.8)], ("PICKING", 3)),
    55: ([], ("ORDER_ENTRY", 4.5)),
    56: ([("ORDER_ENTRY", 0.7), ("CREDIT_CHECK", 0.8)], ("CREDIT_HOLD", 1.9)),
    57: ([("ORDER_ENTRY", 0.6), ("CREDIT_CHECK", 0.7)], ("STOCK_CHECK", 1.6)),
    58: ([("ORDER_ENTRY", 0.5)], ("CREDIT_CHECK", 1.7)),
    59: ([("ORDER_ENTRY", 0.6)], ("CREDIT_CHECK", 0.6)),
    60: ([], ("ORDER_ENTRY", 0.4)),
}
OPEN_CUSTOMER = {50: OLD_BILL, 52: NEAR_LIMIT_A, 56: NEAR_LIMIT_B}
OPEN_SHORT_ITEM = {46: SHORT_ITEMS[0], 47: SHORT_ITEMS[1], 53: SHORT_ITEMS[2]}
STOCK_DUE_IN_DAYS = {46: 1, 47: 3}
REJECTED = {14, 29}  # credit hold ended in a rejection, so the order was cancelled

NOTES = {  # case: (step the note belongs to, texts)
    "CREDIT_LIMIT": ("CREDIT_HOLD", ["Order takes the customer over the limit. Asked for approval.",
                                     "Limit crossed by this order, sales wants a one-time release.",
                                     "Customer asked for a higher limit, papers not received yet."]),
    "PAYMENT_OVERDUE": ("CREDIT_HOLD", ["Old bill still unpaid. Customer says payment will come on Friday.",
                                        "Payment pending from last month, called twice.",
                                        "Purana payment baaki hai, customer will pay this week."]),
    "STOCK_SHORT": ("BACKORDER_DATE", ["Not enough stock for one item, asked the supplier for a date.",
                                       "Stock short. Next lot is on the way.",
                                       "One line short, customer wants the full order together."]),
    "PICKING_BACKLOG": ("PICKING", ["Two pickers absent today, orders are piling up.",
                                    "Big order ahead in the queue, picking will start late.",
                                    "Warehouse full with inward stock, picking slow."]),
    "VEHICLE_NOT_AVAILABLE": ("STAGING", ["Vehicle not placed yet, transporter says evening.",
                                          "Truck broke down, waiting for another one.",
                                          "Gaadi late hai, goods are ready at the dock."]),
    "ORDER_ERROR": ("ORDER_ENTRY", ["Quantity on the order does not match the customer's mail.",
                                    "Delivery address missing, called the customer.",
                                    "Wrong item code entered, checking with the customer."]),
    "CUSTOMER_REQUEST": ("STAGING", ["Customer asked us to hold delivery, their store is closed for stock count.",
                                     "Customer wants delivery after the weekend."]),
}


def finished_plan(rng, case, rejected):
    """Steps and hours of a finished order. Only the step with the planted problem runs long."""
    hours = lambda low, high: round(rng.uniform(low, high), 2)
    plan = [("ORDER_ENTRY", hours(3, 8) if case == "ORDER_ERROR" else hours(0.3, 1.5)), ("CREDIT_CHECK", hours(0.3, 1.5))]
    if case in ("CREDIT_LIMIT", "PAYMENT_OVERDUE"):
        plan.append(("CREDIT_HOLD", hours(2, 12)))
    if rejected:
        return plan
    plan.append(("STOCK_CHECK", hours(0.3, 1.5)))
    if case == "STOCK_SHORT":
        plan += [("BACKORDER_DATE", hours(1, 5.5)), ("BACKORDER_WAIT", hours(12, 27))]
    plan.append(("PICKING", hours(10, 18) if case == "PICKING_BACKLOG" else hours(2, 6.5)))
    slow = {"VEHICLE_NOT_AVAILABLE": (5.5, 13), "CUSTOMER_REQUEST": (12, 22)}
    plan.append(("STAGING", hours(*slow.get(case, (1, 3.2)))))
    return plan


def seed(session, at=None):
    """Fills empty tables. `at` is the moment the demo is set to, normally now."""
    at = at or now()
    rng = random.Random(2026)
    session.merge(DemoState(id=1, filled_at=at))
    with PLANTED.open(newline="") as f:
        cases = {int(row["order_no"][-2:]): row["case"] for row in csv.DictReader(f)}

    customers = [Customer(code=f"C{i:02}", name=name, credit_limit=limit, outstanding=used, oldest_overdue_days=days)
                 for i, (name, limit, used, days) in enumerate(CUSTOMERS, 1)]
    items = [Item(sku=f"IT-{i:02}", name=name, unit_price=price, on_hand=rng.randrange(400, 900, 10), reserved=0)
             for i, (name, price) in enumerate(ITEMS, 1)]
    session.add_all(customers + items)
    session.add_all(StepLimit(step=step, owner_role=owner, limit_hours=limit) for step, (_, owner, limit) in STEPS.items())

    orders = [add_order(session, rng, n, cases.get(n), customers, items, at) for n in range(1, 61)]
    for n, order in enumerate(orders, 1):
        write_credit_result(order, cases.get(n), orders)
    session.commit()


def add_order(session, rng, n, case, customers, items, at):
    is_open = n in OPEN
    if is_open:
        done, (current, elapsed) = OPEN[n]
        plan = [*done, (current, None)]
        hours_ago = sum(h for _, h in done) + elapsed
        customer = customers[OPEN_CUSTOMER.get(n, CLEAR[n % len(CLEAR)])]
    else:
        plan = finished_plan(rng, case, n in REJECTED)
        current = CANCELLED if n in REJECTED else DISPATCHED
        hours_ago = 60 + (45 - n) * 6 + rng.uniform(0, 5)  # one new order about every 6 working hours
        customer = rng.choice(customers)
    entered = add_hours(at, -hours_ago)

    normal_items = [item for i, item in enumerate(items) if i not in SHORT_ITEMS]
    lines = [OrderLine(item=item, qty=rng.randrange(20, 90, 10)) for item in rng.sample(normal_items, rng.randint(2, 4))]
    if n in OPEN_SHORT_ITEM:
        short = items[OPEN_SHORT_ITEM[n]]
        short.on_hand = 25
        lines.append(OrderLine(item=short, qty=60))
    if current in STOCK_RESERVED:  # stock is reserved but has not left yet
        for line in lines:
            line.item.reserved += line.qty

    order = Order(order_no=f"SO-{1000 + n}", customer=customer, lines=lines, current_step=current,
                  value=sum(line.qty * line.item.unit_price for line in lines),
                  promised_date=add_hours(entered, rng.choice([18, 27])).date())
    session.add(order)
    order.history.append(AuditLog(action="Order created", new="ORDER_ENTRY", by_role="Sales", at=entered))

    started = entered
    for i, (step, hours) in enumerate(plan):
        finished = None if hours is None else add_hours(started, hours)
        _, owner, limit = STEPS[step]
        if step == "BACKORDER_WAIT":
            order.expected_stock_date = finished.date() if finished else add_hours(at, 9 * STOCK_DUE_IN_DAYS[n]).date()
            due = end_of_day(order.expected_stock_date)
        else:
            due = add_hours(started, limit)
        log = StepLog(step=step, owner_role=owner, started_at=started, due_at=due, finished_at=finished)
        order.steps.append(log)
        if finished:
            following = plan[i + 1][0] if i + 1 < len(plan) else current
            log.result = result_text(order, step, following, case, is_open)  # the credit result is written at the end
            order.history.append(AuditLog(action="Step finished", old=step, new=following, reason=log.result,
                                          by_role=owner, at=finished))
            started = finished
    session.flush()

    if case:
        note_step, texts = NOTES[case]
        log = next(s for s in order.steps if s.step == note_step)
        until = log.finished_at or at
        written = min(add_hours(log.started_at, 0.4), until)
        session.add(Note(order_id=order.id, step_log_id=log.id, author_role=log.owner_role,
                         text=texts[n % len(texts)], created_at=written))
        if not is_open:  # so the dashboard has reasons to show after a reset. No person and no AI decided these
            session.add(Suggestion(order_id=order.id, step_log_id=log.id, source=SAMPLE, reason_code=case, confidence="", evidence="",
                                   status=CONFIRMED, final_reason=case))
        if n in OPEN_SHORT_ITEM and log.finished_at:
            session.add(Note(order_id=order.id, step_log_id=order.steps[-1].id, author_role="Planning",
                             text="Supplier confirmed the date by phone.", created_at=add_hours(log.finished_at, 1)))
    return order


def write_credit_result(order, case, orders):
    """Saves the credit numbers as they were when the order was checked, using the same rule as the app."""
    check = next((s for s in order.steps if s.step == "CREDIT_CHECK" and s.finished_at), None)
    if check is None:
        return

    def counted(other):
        """True if the other order had passed credit and was not dispatched at that moment."""
        passed = [s.finished_at for s in other.steps if s.step in ("CREDIT_CHECK", "CREDIT_HOLD")][-1:]
        left = other.steps[-1].finished_at
        return passed and passed[0] and passed[0] <= check.finished_at and other.current_step != CANCELLED and not (left and left <= check.finished_at)

    customer, value = order.customer, order.value
    others = sum(o.value for o in orders if o is not order and o.customer is customer and counted(o))
    outstanding, days = customer.outstanding, customer.oldest_overdue_days
    if order.current_step not in STEPS:  # finished orders are older, so the customer's numbers were different then
        room = (customer.credit_limit - others - value) // 1000 * 1000
        outstanding = room + max(value // 2000, 1) * 1000 if case == "CREDIT_LIMIT" else min(outstanding, room)
        days = 16 + value // 100 % 23 if case == "PAYMENT_OVERDUE" else days if days <= 15 else 0
    check.result = credit_check(customer.credit_limit, outstanding, others, value, days)[1]
    next(h for h in order.history if h.old == "CREDIT_CHECK").reason = check.result


def result_text(order, step, following, case, is_open):
    if step == "ORDER_ENTRY":
        return "Order corrected and complete" if case == "ORDER_ERROR" else "Order complete"
    if step == "CREDIT_CHECK":
        return None
    if step == "CREDIT_HOLD":
        return "Rejected: the customer gave no payment date" if following == CANCELLED else "Released: approved for this order only"
    if step == "STOCK_CHECK" and case == "STOCK_SHORT":
        line = order.lines[-1]
        return f"Backorder: {line.item.name}, needs {line.qty}, available {line.item.on_hand if is_open else line.qty // 3}"
    if step == "BACKORDER_DATE":
        return "Expected date entered"
    return {"STOCK_CHECK": "All items reserved", "BACKORDER_WAIT": "Stock arrived, items reserved",
            "PICKING": "All lines picked", "STAGING": "Loaded and dispatched"}[step]


def reset():
    """Makes the tables new as well, for use after a change in models.py. The button in the app only changes the rows."""
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    with Session() as session:
        seed(session)


if __name__ == "__main__":
    reset()
    print("Demo data reset: 60 orders.")
