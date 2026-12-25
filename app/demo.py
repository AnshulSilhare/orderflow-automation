"""Fills the empty database the first time, and puts the dummy data back: by button, and once on each new day."""
from datetime import datetime, time, timedelta

from sqlalchemy import delete, func, select, update

from app.database import is_postgres
from app.models import Base, Customer, DemoState
from data.seed import seed

SETUP_LOCK = 20261229  # any fixed number, the same for every copy of the app


def set_up(db, at: datetime) -> None:
    """Makes the tables that are missing, and adds the dummy data only if there is none. Data that is there stays."""
    if is_postgres(db):  # Render can start a new copy while the old one still runs. The second one waits here
        db.execute(select(func.pg_advisory_xact_lock(SETUP_LOCK)))
    Base.metadata.create_all(db.connection())
    if db.scalar(select(Customer.id).limit(1)) is None:
        seed(db, at)
    elif db.get(DemoState, 1) is None:  # filled before the daily reset existed, so the day is not known
        db.add(DemoState(id=1, filled_at=datetime(2000, 1, 1)))
    db.commit()


def refill(db, at: datetime, last_before: datetime) -> bool:
    """Deletes everything and adds the dummy data again, if the last time was before `last_before`.

    The update of the one demo_state row is the lock. If two people ask at once, the second waits here until the first
    is saved. Then the time is new, no row fits, and nothing is done twice. Until it is saved, others see the old data.
    """
    won = db.execute(update(DemoState).where(DemoState.filled_at < last_before).values(filled_at=at))
    if won.rowcount != 1:
        db.rollback()
        return False
    for table in reversed(Base.metadata.sorted_tables):  # first the tables that point to others
        if table is not DemoState.__table__:
            db.execute(delete(table))
    seed(db, at)
    return True


def new_day(db, at: datetime) -> None:
    """Resets on the first visit of a day, India time."""
    midnight = datetime.combine(at.date(), time())
    last = db.scalar(select(DemoState.filled_at))
    if last and last < midnight:
        refill(db, at, midnight)
    db.rollback()  # nothing stays open


def reset_now(db, at: datetime) -> bool:
    """The button. A double click counts once."""
    return refill(db, at, at - timedelta(seconds=5))
