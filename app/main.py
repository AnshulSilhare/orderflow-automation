"""Starts the app and serves the two pages: the order board and one order. Both are read only."""
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from fastapi import Depends, FastAPI, Request
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.orm import joinedload, selectinload

from app.models import Base, Customer, Order, OrderLine, Session, StepLimit, StepLog, engine
from app.timing import hours_between, now
from app.workflow import CANCELLED, COLUMNS, DISPATCHED, NAMES, STEPS, steps_ahead
from data.seed import rupees, seed

HERE = Path(__file__).parent
OWNERS = list(dict.fromkeys(owner for _, owner, _ in STEPS.values()))


@asynccontextmanager
async def start(_app):
    """Makes the tables, and fills them with the dummy data the first time."""
    Base.metadata.create_all(engine)
    with Session() as db:
        if not db.scalar(select(Customer.id).limit(1)):
            seed(db)
    yield


app = FastAPI(title="OrderFlow", lifespan=start)
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
pages = Jinja2Templates(directory=HERE / "templates")


def get_db():
    with Session() as db:
        yield db


def hours_text(hours: float) -> str:
    minutes = round(abs(hours) * 60)
    if minutes == 0:
        return "under 1 min"
    h, m = divmod(minutes, 60)
    return " ".join(part for part in (f"{h} h" if h else "", f"{m} min" if m else "") if part)


def day_text(at) -> str:
    return f"{at.day} {at:%b}"


pages.env.filters.update(
    rupees=lambda n: f"₹{rupees(n)}",
    hours=hours_text,
    day=day_text,
    moment=lambda at: f"{day_text(at)}, {at:%H:%M}",
    step=lambda code: NAMES.get(code, code),
)


@dataclass
class Clock:
    """How one step stands against its time limit. Used by the board and the order page."""
    log: StepLog
    at: datetime

    @property
    def taken(self) -> float:
        return hours_between(self.log.started_at, self.log.finished_at or self.at)

    @property
    def limit(self) -> float:
        return hours_between(self.log.started_at, self.log.due_at)

    @property
    def left(self) -> float:
        return self.limit - self.taken

    @property
    def share(self) -> float:
        return self.taken / self.limit if self.limit > 0 else 1

    @property
    def late(self) -> bool:
        return self.left < 0

    @property
    def tone(self) -> str:
        """Red past the limit, amber from 75% of the time, green before that."""
        return "act" if self.late else "wait" if self.share >= 0.75 else "good"

    @property
    def text(self) -> str:
        return f"{hours_text(self.left)} {'late' if self.late else 'left'}"


def dispatched_late(order: Order) -> bool:
    return order.steps[-1].finished_at.date() > order.promised_date


@app.get("/")
def board(request: Request, owner: str = "", late: bool = False, db=Depends(get_db)):
    at = now()
    owner = owner if owner in OWNERS else ""
    orders = db.scalars(select(Order).options(joinedload(Order.customer), selectinload(Order.steps))).all()

    open_orders = [(o, Clock(o.steps[-1], at)) for o in orders if o.current_step in STEPS]
    open_orders.sort(key=lambda pair: -pair[1].share)  # most urgent first
    shown = [(o, c) for o, c in open_orders if (not owner or c.log.owner_role == owner) and (c.late or not late)]

    limits = {row.step: row for row in db.scalars(select(StepLimit))}
    columns = [{"name": name, "limit": limits[steps[0]].limit_hours, "steps": steps,
                "cards": [(o, c) for o, c in shown if o.current_step in steps]} for name, steps in COLUMNS]

    newest = sorted((o for o in orders if o.current_step not in STEPS), key=lambda o: o.steps[-1].finished_at, reverse=True)
    late_ones = [(o, c) for o, c in open_orders if c.late]
    return pages.TemplateResponse(request, "board.html", {
        "at": at, "total": len(orders), "open_count": len(open_orders), "shown": len(shown), "columns": columns,
        "late": late_ones, "longest": max(late_ones, key=lambda pair: -pair[1].left, default=None),
        "soon": sum(c.tone == "wait" for _, c in open_orders),
        "dispatched": [(o, dispatched_late(o)) for o in newest if o.current_step == DISPATCHED],
        "cancelled": [o for o in newest if o.current_step == CANCELLED],
        "owners": OWNERS, "owner": owner, "late_only": late,
    })


@app.get("/orders/{order_no}")
def order_page(request: Request, order_no: str, db=Depends(get_db)):
    order = db.scalar(select(Order).where(Order.order_no == order_no).options(
        joinedload(Order.customer), selectinload(Order.steps), selectinload(Order.notes),
        selectinload(Order.history), selectinload(Order.lines).joinedload(OrderLine.item)))
    if order is None:
        return pages.TemplateResponse(request, "missing.html", {"order_no": order_no}, status_code=404)
    at = now()
    clocks = [Clock(log, at) for log in order.steps]
    limits = {row.step: row for row in db.scalars(select(StepLimit))}
    return pages.TemplateResponse(request, "order.html", {
        "at": at, "order": order, "clocks": clocks, "is_open": order.current_step in STEPS,
        "ahead": [limits[step] for step in steps_ahead(order.current_step)],
        "total_hours": sum(c.taken for c in clocks),
        "sent_late": order.current_step == DISPATCHED and dispatched_late(order),
        "step_of": {log.id: log.step for log in order.steps},
    })
