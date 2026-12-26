"""The timed check: one reminder to the owner at 75% of the time limit, one message to the Manager at 100%.

It runs when the board or My work opens, and 4 times on working days from GitHub Actions. Running it again sends nothing new.
"""
from sqlalchemy import or_, select, update

from app.models import DemoState, Notification, StepLog
from app.timing import ESCALATE_AT, REMIND_AT, Clock, moment
from app.workflow import MANAGER, NAMES

REMINDER, ESCALATION = "REMINDER", "ESCALATION"


def percent(share: float) -> int:
    """Rounded down, so it never says 100% too early. The inner round removes the tiny error in numbers like 0.76, which is stored as 0.7599999..."""
    return int(round(share * 100, 6))


def run_check(db, at) -> dict:
    """Looks at every open step and sends the messages that are due. Everything is saved together, or nothing."""
    db.execute(select(DemoState.id).with_for_update(read=True))  # like a move: a reset of the demo data waits for this
    logs = db.scalars(select(StepLog).where(StepLog.finished_at.is_(None), or_(StepLog.reminded_at.is_(None), StepLog.escalated_at.is_(None)))
                      .order_by(StepLog.id)).all()  # always in the same order, so two checks cannot block each other
    reminders = escalations = 0
    for log in logs:
        used, step, due = Clock(log, at).share, NAMES[log.step], moment(log.due_at)
        if used >= REMIND_AT:
            text = f"{step} was due {due}. The time limit is over." if used >= ESCALATE_AT else f"{step} is due {due}. {percent(used)}% of the time is used."
            reminders += send_once(db, log, StepLog.reminded_at, REMINDER, log.owner_role, text, at)
        if used >= ESCALATE_AT:
            escalations += send_once(db, log, StepLog.escalated_at, ESCALATION, MANAGER, f"{step} was due {due}. {log.owner_role} has not finished it.", at)
    db.commit()
    return {"reminders": reminders, "escalations": escalations}


def send_once(db, log, mark, kind, to_role, text, at) -> int:
    """The database sets the mark only if it is still empty and the step is still open. Whoever sets it writes the message."""
    won = db.execute(update(StepLog).where(StepLog.id == log.id, StepLog.finished_at.is_(None), mark.is_(None)).values({mark: at}))
    if won.rowcount == 1:
        db.add(Notification(order_id=log.order_id, to_role=to_role, type=kind, text=text, created_at=at))
    return won.rowcount


def messages(db, logs, role) -> dict:
    """{order id: the message this role got about this visit to the step}. Only for open steps, so old messages are never shown as work."""
    kind, mark = (ESCALATION, "escalated_at") if role == MANAGER else (REMINDER, "reminded_at")
    sent = {(log.order_id, getattr(log, mark)) for log in logs if not log.finished_at}
    rows = db.scalars(select(Notification).where(Notification.to_role == role, Notification.type == kind, Notification.order_id.in_([o for o, _ in sent])))
    return {row.order_id: row for row in rows if (row.order_id, row.created_at) in sent}
