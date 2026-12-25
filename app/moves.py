"""Moves an order from one step to the next. Every change of an order goes through act().

One call is one database transaction: either everything is saved, or nothing.
"""
import unicodedata
from datetime import date, datetime

from sqlalchemy import select, update

from app.models import AuditLog, Customer, DemoState, Item, Order, StepLimit, StepLog
from app.rules import credit_check, missing, needs, open_order_value, rupees, shortage_text, shortages
from app.timing import add_hours, end_of_day, first_open_day, is_working_day
from app.workflow import ACTIONS, CANCELLED, CANCEL_ROLES, DISPATCHED, MANAGER, NAMES, STEPS, STOCK_RESERVED

MAX_REASON = 200


class Refused(Exception):
    """The move is not allowed. Nothing is saved, and the text is shown to the user."""
    def __init__(self, text: str, status: int = 400):
        super().__init__(text)
        self.status = status


def may_act(role: str, visit: StepLog) -> bool:
    return role in (visit.owner_role, MANAGER)


def may_cancel(role: str) -> bool:
    return role in CANCEL_ROLES


def act(db, order_no: str, visit_id: int, action: str, role: str, form, at: datetime) -> None:
    """Does one action on one visit to a step. `visit_id` is the step_log row the button was made for."""
    db.execute(select(DemoState.id).with_for_update(read=True))  # moves can share this lock, a reset of the demo data waits for them
    order = db.scalar(select(Order).where(Order.order_no == order_no))
    visit = db.get(StepLog, visit_id)
    if order is None or visit is None or visit.order_id != order.id:
        raise Refused("This button does not belong to this order, or the demo data was reset since. Nothing was changed. Open the order again.")
    if action != "cancel" and action not in ACTIONS[visit.step]:
        raise Refused(f"That cannot be done in {NAMES[visit.step]}. Steps cannot be skipped.")
    if not (may_cancel(role) if action == "cancel" else may_act(role, visit)):
        allowed = " or ".join(CANCEL_ROLES) if action == "cancel" else f"{visit.owner_role} or {MANAGER}"
        raise Refused(f"Only {allowed} can do this. You are {role or 'only viewing'}.", 403)

    # The double click guard. The database closes the visit only if it is still open, so only one click can win.
    # It comes before the rules, so that they read the numbers after any earlier move is saved.
    closed = db.execute(update(StepLog).where(StepLog.id == visit_id, StepLog.finished_at.is_(None)).values(finished_at=at))
    if closed.rowcount != 1:
        raise Refused("This step was already finished, so nothing was changed.", 409)
    db.refresh(order)

    following, result = cancel(db, order, visit, form) if action == "cancel" else DO[action](db, order, form, at)
    visit.result = result
    order.current_step = following
    order.history.append(AuditLog(action="Order cancelled" if action == "cancel" else "Step finished", old=visit.step, new=following,
                                  reason=result, by_role=role, at=at))
    if following in STEPS:
        limit = db.get(StepLimit, following)
        due = end_of_day(order.expected_stock_date) if limit.limit_hours is None else add_hours(at, limit.limit_hours)
        order.steps.append(StepLog(step=following, owner_role=limit.owner_role, started_at=at, due_at=due))
    db.commit()


# Locks. Another move that needs the same rows waits until this one is saved.
# Postgres locks single rows. SQLite ignores this and locks the whole file instead.
def lock_customer(db, order) -> Customer:
    return db.scalar(select(Customer).where(Customer.id == order.customer_id).with_for_update().execution_options(populate_existing=True))


def lock_items(db, order) -> dict[int, Item]:
    rows = db.scalars(select(Item).where(Item.id.in_(needs(order))).order_by(Item.id).with_for_update().execution_options(populate_existing=True))
    return {item.id: item for item in rows}


def clean(text: str) -> str:
    """Removes control and invisible characters. The two joiners stay, because Hindi text and emojis need them."""
    text = "".join(" " if unicodedata.category(c) == "Cc" else c for c in text)
    return " ".join("".join(c for c in text if unicodedata.category(c) != "Cf" or c in "\u200c\u200d").split())


def typed_reason(form) -> str:
    reason = clean(str(form.get("reason", "")))
    if not any(c.isalnum() for c in reason):
        raise Refused("Type a reason first. Nothing was changed.")
    if len(reason) > MAX_REASON:
        raise Refused(f"The reason can have {MAX_REASON} characters at most. Nothing was changed.")
    return reason


# One function for each action. It returns the next step and the reason that is saved in the history.
def confirm_entry(db, order, form, at):
    if gaps := missing(order):
        raise Refused(f"The order still needs {', '.join(gaps)}. Nothing was changed.")
    return "CREDIT_CHECK", "Order complete"


def check_credit(db, order, form, at):
    customer = lock_customer(db, order)
    passed, reason = credit_check(customer.credit_limit, customer.outstanding, open_order_value(db, order), order.value, customer.oldest_overdue_days)
    return "STOCK_CHECK" if passed else "CREDIT_HOLD", reason


def release_hold(db, order, form, at):
    lock_customer(db, order)  # from now on this order counts in the customer's next credit check
    return "STOCK_CHECK", f"Released: {typed_reason(form)}"


def reject_hold(db, order, form, at):
    return CANCELLED, f"Rejected: {typed_reason(form)}"


def check_stock(db, order, form, at):
    """Reserves every item, or none of them."""
    items = lock_items(db, order)
    if short := shortages(order):
        return "BACKORDER_DATE", shortage_text(short)
    for item_id, need in needs(order).items():
        items[item_id].reserved += need
    return "PICKING", "All items reserved"


def set_date(db, order, form, at):
    try:
        day = date.fromisoformat(str(form.get("date", "")))
    except ValueError:
        raise Refused("Enter the date the stock is expected. Nothing was changed.") from None
    if not is_working_day(day):
        raise Refused("The expected date is a Sunday. Choose a working day, Monday to Saturday. Nothing was changed.")
    if day < (first := first_open_day(at)):
        raise Refused(f"That day is already over. Choose {first.day} {first:%b} or later. Nothing was changed.")
    order.expected_stock_date = day
    return "BACKORDER_WAIT", f"Stock expected on {day.day} {day:%b %Y}"


def stock_arrived(db, order, form, at):
    """Adds what came in, then runs the stock rule again. Still short: Planning sets a new date."""
    came = []
    for item_id, item in lock_items(db, order).items():
        text = str(form.get(f"received_{item_id}", "")).strip() or "0"
        if not (text.isascii() and text.isdigit() and len(text) <= 5):
            raise Refused("Enter the received quantity as a whole number, 0 to 99999. Nothing was changed.")
        if int(text):
            item.on_hand += int(text)
            came.append(f"{int(text)} x {item.name}")
    db.flush()
    following, result = check_stock(db, order, form, at)
    if following == "BACKORDER_DATE" and not came:  # otherwise the time limit would start again for no reason
        raise Refused("Nothing was received and the stock is still short. Nothing was changed.")
    if following == "BACKORDER_DATE":
        order.expected_stock_date = None
    return following, f"Received {', '.join(came)}. {result}" if came else result


def finish_picking(db, order, form, at):
    return "STAGING", "All lines picked"


def dispatch(db, order, form, at):
    """The goods leave: stock goes down, and the customer now owes the money."""
    customer, items = lock_customer(db, order), lock_items(db, order)
    for item_id, need in needs(order).items():
        items[item_id].on_hand -= need
        items[item_id].reserved -= need
    customer.outstanding += order.value
    return DISPATCHED, f"Loaded and dispatched. {rupees(order.value)} added to the customer's outstanding amount"


def cancel(db, order, visit, form):
    reason = f"Cancelled: {typed_reason(form)}"
    if visit.step in STOCK_RESERVED:
        items = lock_items(db, order)
        for item_id, need in needs(order).items():
            items[item_id].reserved -= need
        reason = f"{reason.rstrip('.')}. Reserved stock released"
    return CANCELLED, reason


DO = {"confirm": confirm_entry, "check_credit": check_credit, "release": release_hold, "reject": reject_hold, "check_stock": check_stock,
      "set_date": set_date, "arrived": stock_arrived, "picked": finish_picking, "dispatch": dispatch}
