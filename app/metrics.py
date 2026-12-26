"""The numbers on the dashboard. They are worked out again on each visit and never saved.

It shows roles, not people, because the aim is to fix steps. It never says "time saved": there is no real data from before.
"""
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.ai_reason import AI, REASONS
from app.models import Order, Suggestion
from app.suggestions import CHANGED, CONFIRMED, SAMPLE
from app.timing import Clock, hours_text
from app.workflow import DISPATCHED, STEPS


def dispatched_late(order: Order) -> bool:
    return order.steps[-1].finished_at.date() > order.promised_date


def percent_text(part: float, whole: float) -> str:
    """Rounded, but 100% only means all and 0% only means none."""
    share = round(100 * part / whole)
    return "under 1%" if share == 0 and part else "over 99%" if share == 100 and part < whole else f"{share}%"


def completed(log) -> bool:
    """A step that was stopped because the order was cancelled is over, but nobody completed it. A rejected credit hold is completed."""
    return bool(log.finished_at) and not (log.result or "").startswith("Cancelled: ")


def dashboard(db, at) -> dict:
    orders = db.scalars(select(Order).options(selectinload(Order.steps)).order_by(Order.id)).all()
    decided = db.scalars(select(Suggestion).where(Suggestion.status.in_([CONFIRMED, CHANGED]))).all()
    clocks = [Clock(log, at) for order in orders for log in order.steps]
    now_open = [Clock(order.steps[-1], at) for order in orders if order.current_step in STEPS]
    sent = [order for order in orders if order.current_step == DISPATCHED]
    reviewed = [row for row in decided if row.source == AI]
    owners = delay_by_owner(clocks)
    return {
        "open": len(now_open), "late": sum(clock.late for clock in now_open),
        "sent": len(sent), "on_time": sum(not dispatched_late(order) for order in sent),
        "reviewed": len(reviewed), "agreed": sum(row.status == CONFIRMED for row in reviewed),
        "total": sum(clock.taken for clock in clocks), "steps": time_by_step(clocks),
        "delay": sum(over(clock) for clock in clocks), "owners": owners, "most_delay": most_delay(owners),
        "decided": len(decided), "sample": sum(row.source == SAMPLE for row in decided), "reasons": top_reasons(decided),
    }


def over(clock) -> float:
    """Working hours past the time limit. An open step counts until now."""
    return max(0, -clock.left)


def time_by_step(clocks) -> list[dict]:
    """In the order of the process. All hours count in the share, but only completed steps in the average."""
    rows = []
    for step, (name, owner, _) in STEPS.items():
        mine = [clock for clock in clocks if clock.log.step == step]
        done = [clock.taken for clock in mine if completed(clock.log)]
        rows.append({"name": name, "owner": owner, "hours": sum(clock.taken for clock in mine),
                     "count": len(done), "average": sum(done) / len(done) if done else None})
    return rows


def delay_by_owner(clocks) -> list[dict]:
    """Most hours first. Roles without delay stay in the list with 0."""
    rows = []
    for owner in dict.fromkeys(owner for _, owner, _ in STEPS.values()):
        late = [over(clock) for clock in clocks if clock.log.owner_role == owner and over(clock) > 0]
        rows.append({"name": owner, "hours": sum(late), "count": len(late)})
    return sorted(rows, key=lambda row: -row["hours"])


def most_delay(owners) -> list[dict]:
    """The role with the most delay hours, or all of them if the page shows the same time for more than one."""
    return [row for row in owners if row["hours"] and hours_text(row["hours"]) == hours_text(owners[0]["hours"])]


def top_reasons(decided) -> list[dict]:
    """Most frequent first. Pending and replaced suggestions never get here."""
    rows = []
    for code, (name, _) in REASONS.items():
        mine = [row.source == SAMPLE for row in decided if row.final_reason == code]
        if mine:
            rows.append({"name": name, "count": len(mine), "sample": sum(mine), "people": len(mine) - sum(mine)})
    return sorted(rows, key=lambda row: -row["count"])
