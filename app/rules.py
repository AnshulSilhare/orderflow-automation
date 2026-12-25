"""The fixed rules: is the order complete, does it pass credit, is there enough stock.

These functions only decide and explain. Moving the order is done in moves.py.
"""
from sqlalchemy import func, select

from app.models import Item, Order
from app.workflow import AFTER_CREDIT

MAX_OVERDUE_DAYS = 15


def rupees(amount: int) -> str:
    """125000 -> 1,25,000"""
    head, tail = str(amount)[:-3], str(amount)[-3:]
    while len(head) > 2:
        head, tail = head[:-2], f"{head[-2:]},{tail}"
    return f"{head},{tail}" if head else tail


def missing(order: Order) -> list[str]:
    """What an order still needs before it can leave order entry."""
    return [name for name, there in (("a customer", order.customer), ("at least one item", any(line.qty > 0 for line in order.lines)),
                                     ("a promised date", order.promised_date)) if not there]


def open_order_value(db, order: Order) -> int:
    """Value of this customer's other orders that have passed credit and are not dispatched yet."""
    return db.scalar(select(func.coalesce(func.sum(Order.value), 0)).where(
        Order.customer_id == order.customer_id, Order.id != order.id, Order.current_step.in_(AFTER_CREDIT)))


def credit_check(limit: int, outstanding: int, open_orders: int, value: int, overdue_days: int) -> tuple[bool, str]:
    """Hold if the total goes over the limit, or if the oldest unpaid bill is more than 15 days overdue."""
    total = outstanding + open_orders + value
    problems = []
    if total > limit:
        problems.append(f"{rupees(total - limit)} over the limit")
    if overdue_days > MAX_OVERDUE_DAYS:
        problems.append("an old bill is unpaid")
    return not problems, (
        f"{'On hold: ' + ' and '.join(problems) if problems else 'Passed'}. Limit {rupees(limit)}, outstanding {rupees(outstanding)}, "
        f"other open orders {rupees(open_orders)}, this order {rupees(value)}, total {rupees(total)}. "
        f"Oldest bill {overdue_days} days overdue, {MAX_OVERDUE_DAYS} allowed")


def needs(order: Order) -> dict[int, int]:
    """Quantity needed of each item. The same item on two lines is added up."""
    total = {}
    for line in order.lines:
        total[line.item_id] = total.get(line.item_id, 0) + line.qty
    return total


def shortages(order: Order) -> list[tuple[Item, int, int]]:
    """(item, needed, available) for each item without enough free stock. Available = on hand minus reserved."""
    items = {line.item_id: line.item for line in order.lines}
    return [(items[i], need, items[i].on_hand - items[i].reserved) for i, need in needs(order).items()
            if need > items[i].on_hand - items[i].reserved]


def shortage_text(short) -> str:
    return "Backorder: " + "; ".join(f"{item.name}, needs {need}, available {free}" for item, need, free in short)
