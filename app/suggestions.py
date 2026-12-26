"""Notes, and the suggested delay reason that a person confirms or changes.

Nothing here moves an order. A suggestion is saved as "pending" and counts in reports only after a person has decided.
"""
from sqlalchemy import select, update

from app.ai_reason import AI, REASONS, suggest
from app.models import AuditLog, DemoState, Note, Order, StepLog, Suggestion
from app.moves import Refused, clean, may_act
from app.timing import Clock
from app.workflow import MANAGER, NAMES, ROLES, STEPS

MAX_NOTE = 500
PENDING, CONFIRMED, CHANGED, REPLACED = "pending", "confirmed", "changed", "replaced"
SAMPLE = "sample"  # the planted reason of a finished dummy order, see data/seed.py
SOURCE = {AI: "AI suggestion", "rule": "Rule suggestion", SAMPLE: "Sample data"}


def slow_step(order, at) -> StepLog:
    """The visit the delay reason is about: the open step, or for a finished order the step that was the latest.
    A sample reason belongs to the step with the planted problem, even if that step was not the latest."""
    if order.current_step in STEPS:
        return order.steps[-1]
    if sample := next((s.step_log_id for s in order.suggestions if s.source == SAMPLE), None):
        return next(log for log in order.steps if log.id == sample)
    return max(order.steps, key=lambda log: -Clock(log, at).left)


def latest(db, visit) -> Suggestion | None:
    return db.scalar(select(Suggestion).where(Suggestion.step_log_id == visit.id, Suggestion.status != REPLACED).order_by(Suggestion.id.desc()).limit(1))


def find(db, order_no, visit_id) -> tuple[Order, StepLog]:
    order, visit = db.scalar(select(Order).where(Order.order_no == order_no)), db.get(StepLog, visit_id)
    if order is None or visit is None or visit.order_id != order.id:
        raise Refused("This button does not belong to this order, or the demo data was reset since. Nothing was changed. Open the order again.")
    return order, visit


def claim(db, order_no, visit_id) -> tuple[Order, StepLog]:
    """Finds the step and keeps it still until everything is saved. A move, or a second person, waits. A reset of the demo data too."""
    db.execute(select(DemoState.id).with_for_update(read=True))
    # Writing the same value back locks the row on Postgres and the file on SQLite. What is read after it is up to date.
    db.execute(update(StepLog).where(StepLog.id == visit_id).values(owner_role=StepLog.owner_role).execution_options(synchronize_session=False))
    db.expire_all()
    return find(db, order_no, visit_id)


def check_step(order, visit, at):
    """After a move, the old step is over. An order that is finished keeps the step that was the latest, so that one can still be decided."""
    if visit.id != slow_step(order, at).id:
        raise Refused("The order has moved on. Nothing was changed. Open the order again.", 409)


def allow(role, visit):
    if not may_act(role, visit):
        raise Refused(f"Only {visit.owner_role} or {MANAGER} can do this. You are {role or 'only viewing'}.", 403)


def add_note(db, order_no, visit_id, role, form, at) -> None:
    order, visit = claim(db, order_no, visit_id)
    if role not in ROLES:
        raise Refused("Choose a role at the top first. Nothing was changed.", 403)
    if visit.finished_at:
        raise Refused("This step was already finished, so the note was not saved. Open the order again.", 409)
    text = clean(str(form.get("text", "")))
    if not any(c.isalnum() for c in text):
        raise Refused("Type a note first. Nothing was changed.")
    if len(text) > MAX_NOTE:
        raise Refused(f"The note can have {MAX_NOTE} characters at most. Nothing was changed.")
    db.add(Note(order_id=order.id, step_log_id=visit.id, author_role=role, text=text, created_at=at))
    db.commit()


def make_suggestion(db, order_no, visit_id, role, at) -> None:
    order, visit = find(db, order_no, visit_id)
    allow(role, visit)
    check_step(order, visit, at)
    check_open(db, visit)
    notes, step, late = [note.text for note in order.notes], NAMES[visit.step], -Clock(visit, at).left
    db.rollback()  # the answer can take some seconds, and nothing in the database should wait for it

    found = suggest(notes, step, late)
    if found is None:
        raise Refused("There are no notes to read. Add a note first.")

    order, visit = claim(db, order_no, visit_id)
    check_step(order, visit, at)  # again, because the order can move while the AI is thinking
    check_open(db, visit)
    db.execute(update(Suggestion).where(Suggestion.step_log_id == visit.id, Suggestion.status == PENDING).values(status=REPLACED))
    db.add(Suggestion(order_id=order.id, step_log_id=visit.id, source=found.source, reason_code=found.reason_code,
                      confidence=found.confidence, evidence=found.evidence, status=PENDING))
    db.commit()


def check_open(db, visit):
    if (now := latest(db, visit)) and now.status != PENDING:
        raise Refused("The reason for this step is already decided. Nothing was changed.", 409)


def review(db, order_no, visit_id, role, form, at) -> None:
    """A person confirms the suggestion or picks another reason. Only this makes a reason count."""
    order, visit = claim(db, order_no, visit_id)
    allow(role, visit)
    check_step(order, visit, at)
    number, action, chosen = str(form.get("suggestion", "")), form.get("action"), form.get("reason_code")
    shown = db.get(Suggestion, int(number)) if number.isascii() and number.isdigit() and len(number) < 10 else None
    if shown is None or shown.step_log_id != visit.id:
        raise Refused("This suggestion does not belong to this order. Nothing was changed. Open the order again.")
    if action not in ("confirm", "change") or (action == "change" and chosen not in REASONS):
        raise Refused("Choose a reason from the list. Nothing was changed.")
    final = shown.reason_code if action == "confirm" else chosen
    status = CONFIRMED if final == shown.reason_code else CHANGED
    won = db.execute(update(Suggestion).where(Suggestion.id == shown.id, Suggestion.status == PENDING)
                     .values(status=status, final_reason=final, reviewed_by=role, reviewed_at=at))
    if won.rowcount != 1:
        raise Refused("This suggestion was already decided or replaced, so nothing was changed.", 409)
    was = "" if status == CONFIRMED else f", not {REASONS[shown.reason_code][0]}"
    order.history.append(AuditLog(action=f"Delay reason {status}", reason=f"{REASONS[final][0]}{was}. {SOURCE[shown.source]} for {NAMES[visit.step]}", by_role=role, at=at))
    db.commit()
