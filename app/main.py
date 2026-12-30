"""Starts the app and serves the pages: the choice of a role, the order board, My work, the dashboard, one order, the email updates, and the process with the SOPs.

Moves are done in moves.py, resets of the dummy data in demo.py, reminders in reminders.py,
notes and delay reasons in suggestions.py, pasted emails in emails.py. The numbers of the dashboard come from metrics.py,
the process maps from process_map.py and the words of the SOPs from sop.py.
"""
import hmac
import logging
import os
import re
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qsl, quote

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markupsafe import Markup, escape
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import joinedload, selectinload

from app import emails, process_map, sop
from app.ai_reason import REASONS
from app.database import Session, is_postgres
from app.demo import new_day, reset_now, set_up
from app.metrics import dashboard, dispatched_late, percent_text
from app.models import DemoState, Order, OrderLine, StepLimit
from app.moves import MAX_REASON, Refused, act, may_act, may_cancel
from app.reminders import messages, run_check
from app.rules import open_order_value, rupees, shortages
from app.suggestions import MAX_NOTE, SOURCE, add_note, latest, make_suggestion, review, slow_step
from app.timing import Clock, day_text, first_open_day, hours_text, moment, now
from app.workflow import CANCELLED, COLUMNS, DISPATCHED, MANAGER, NAMES, ROLES, STAGES, STEPS, stage_of, steps_ahead

HERE = Path(__file__).parent
OWNERS = list(dict.fromkeys(owner for _, owner, _ in STEPS.values()))


@asynccontextmanager
async def start(_app):
    with Session() as db:
        set_up(db, now())
    yield


app = FastAPI(title="OrderFlow", lifespan=start)
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")


def chosen_role(request: Request) -> str:
    """The role picked at the top of the page. This is a demo: a real version needs logins."""
    role = request.cookies.get("role", "")
    return role if role in ROLES else ""


def on_every_page(request: Request) -> dict:
    url = request.url.remove_query_params(["saved", "reset", "hello", "done"])  # after a role change the old message should not come back
    back = inside(url.path + (f"?{url.query}" if url.query else ""))
    return {"role": chosen_role(request), "chosen": "role" in request.cookies, "hello": "hello" in request.query_params, "back": back, "check_failed": getattr(request.state, "check_failed", False)}


pages = Jinja2Templates(directory=HERE / "templates", context_processors=[on_every_page])


def role_first(request: Request):
    """Before anything else a visitor chooses a role, or only to look around. After that the page they wanted opens."""
    if "role" not in request.cookies:
        url = request.url
        raise HTTPException(303, headers={"Location": "/start?back=" + quote(url.path + (f"?{url.query}" if url.query else ""))})


def inside(back: str) -> str:
    """Only a page of this app, never another website. The address of a button has no page: it becomes its order, or the board."""
    if not back.startswith("/") or back.startswith(("//", "/\\")) or not back.isprintable():
        return "/"
    path = back.split("?")[0].rstrip("/")
    if path in ("/reset", "/role", "/jobs/check"):
        return "/"
    button = re.fullmatch(r"(/orders/[^/]+)/(note|suggest|reason)", path)
    return button[1] if button else back


def get_db():
    """The database for one visit. The first visit of a new day puts the dummy data back before the page is made."""
    with Session() as db:
        new_day(db, now())
        yield db


def one_moment(db=Depends(get_db)):
    """For pages that only read. Every query sees the same moment, so a reset in between cannot mix old and new rows."""
    if is_postgres(db):
        db.connection(execution_options={"isolation_level": "REPEATABLE READ"})
    return db


def checked_moment(request: Request, db=Depends(get_db)):
    """For the board and My work: sends the messages that are due, then reads. If the check fails, the page still opens and says so."""
    try:
        run_check(db, now())
    except Exception as error:
        db.rollback()
        request.state.check_failed = True
        logging.getLogger("uvicorn.error").warning("The time limit check failed: %s", type(error).__name__)
    return one_moment(db)


def job_only(request: Request):
    """Lets only the GitHub job in. Without a JOB_TOKEN in the settings, nobody gets in."""
    token = os.environ.get("JOB_TOKEN", "").strip()
    if not token or not hmac.compare_digest(request.headers.get("authorization", "").encode(), f"Bearer {token}".encode()):
        raise HTTPException(403, "JOB_TOKEN is missing or wrong")


def asked_order(order_no: str) -> str:
    """The order number in the web address. Postgres gives an error for a NUL character, so signs that cannot be shown are replaced."""
    return "".join(c if c.isprintable() else "\ufffd" for c in order_no)


@app.exception_handler(OperationalError)
def database_away(request: Request, error: OperationalError):
    """Only the kind of error goes to the log, because its text can name the server."""
    logging.getLogger("uvicorn.error").warning("Database error: %s", type(error.orig).__name__)
    return pages.TemplateResponse(request, "message.html", {"title": "The database is not answering", "text": "It may be waking up. Nothing was changed. Wait a few seconds and try again."},
                                  status_code=503, headers={"Retry-After": "5"})


@app.get("/health")
def health():
    """For Render, which asks every few seconds. It leaves the database alone, or Neon would never sleep and its free hours would run out."""
    return {"status": "ok"}


async def sent_form(request: Request) -> dict:
    """The fields of a form. A form with the same field twice is unclear, so nothing of it is used."""
    fields = parse_qsl((await request.body()).decode(errors="replace"))
    return dict(fields) if len(dict(fields)) == len(fields) else {}


pages.env.filters.update(
    rupees=lambda n: f"₹{rupees(n)}",
    hours=hours_text,
    day=day_text,
    moment=moment,
    step=lambda code: NAMES.get(code, code),
    marked=lambda text: Markup(re.sub(r"\*(.+?)\*", r"<b>\1</b>", str(escape(text)))),  # *words of the app* in an SOP
    halves=sop.halves,
    stage=stage_of,
    sentence=lambda text: text if text.endswith((".", "!", "?", "।")) else f"{text}.",
)


def most_urgent_first(pair):
    """For sorting. Two orders that are equally urgent stay in the order of their numbers, because the database gives no fixed order."""
    order, clock = pair
    return -clock.share, order.order_no


def work_of(role, orders, at) -> list:
    """The open steps of a role, most urgent first. For the Manager: every open step past its time limit."""
    mine = [(o, c) for o in orders if (c := Clock(o.steps[-1], at)) and (c.late if role == MANAGER else c.log.owner_role == role)]
    return sorted(mine, key=most_urgent_first)


def open_orders_of(db) -> list:
    return db.scalars(select(Order).where(Order.current_step.in_(STEPS)).options(joinedload(Order.customer), selectinload(Order.steps))).all()


@app.get("/start")
def choose(request: Request, back: str = "/", db=Depends(one_moment)):
    """The first page: who are you? Each role shows how much work is waiting."""
    at, orders, choices = now(), open_orders_of(db), []
    for role in ROLES:
        work = work_of(role, orders, at)
        tones = {c.tone for _, c in work}  # the same colours as on the order board. The worst one counts
        tone = "act" if "act" in tones else "wait" if "wait" in tones else "good"
        choices.append((role, sop.JOBS[role], len(work), sum(c.late for _, c in work), tone))
    choices.append(("", "See all orders. You cannot change anything.", 0, 0, ""))
    return pages.TemplateResponse(request, "start.html", {"choices": choices, "then": inside(back)})


@app.get("/", dependencies=[Depends(role_first)])
def board(request: Request, owner: str = "", late: bool = False, reset: str = "", db=Depends(checked_moment)):
    at = now()
    filled_at = db.scalar(select(DemoState.filled_at))
    owner = owner if owner in OWNERS else ""
    orders = db.scalars(select(Order).options(joinedload(Order.customer), selectinload(Order.steps))).all()

    open_orders = [(o, Clock(o.steps[-1], at)) for o in orders if o.current_step in STEPS]
    open_orders.sort(key=most_urgent_first)
    shown = [(o, c) for o, c in open_orders if (not owner or c.log.owner_role == owner) and (c.late or not late)]

    limits = step_limits(db)
    columns = [{"name": name, "limit": limits[steps[0]].limit_hours, "steps": steps,
                "cards": [(o, c) for o, c in shown if o.current_step in steps]} for name, steps in COLUMNS]

    newest = sorted((o for o in orders if o.current_step not in STEPS), key=lambda o: o.steps[-1].finished_at, reverse=True)
    late_ones = [(o, c) for o, c in open_orders if c.late]
    return pages.TemplateResponse(request, "board.html", {
        "at": at, "total": len(orders), "open_count": len(open_orders), "shown": len(shown), "columns": columns,
        "late": late_ones, "longest": max(late_ones, key=lambda pair: -pair[1].left, default=None),
        "very_late": [(o, c) for o, c in shown if c.very_late],
        "soon": sum(c.tone == "wait" for _, c in open_orders),
        "dispatched": [(o, dispatched_late(o)) for o in newest if o.current_step == DISPATCHED],
        "cancelled": [o for o in newest if o.current_step == CANCELLED],
        "owners": OWNERS, "owner": owner, "late_only": late,
        "manager": chosen_role(request) == MANAGER, "filled_at": filled_at,
        "just_reset": reset in ("1", "already") and filled_at and at - filled_at < timedelta(minutes=5), "reset_again": reset == "already",
    })


@app.get("/my-work", dependencies=[Depends(role_first)])
def my_work(request: Request, db=Depends(checked_moment)):
    at, role = now(), chosen_role(request)
    mine = work_of(role, open_orders_of(db), at)
    told = messages(db, [c.log for _, c in mine], role)
    return pages.TemplateResponse(request, "my_work.html", {
        "at": at, "work": [(o, c, told.get(o.id)) for o, c in mine], "late": sum(c.late for _, c in mine), "manager": role == MANAGER, "to_do": sop.TO_DO})


@app.get("/dashboard", dependencies=[Depends(role_first)])
def show_dashboard(request: Request, db=Depends(one_moment)):
    at = now()
    return pages.TemplateResponse(request, "dashboard.html", {"at": at, "percent": percent_text, "stages": [(name, stage_of(steps[0])) for name, steps in STAGES], **dashboard(db, at)})


@app.get("/email-updates", dependencies=[Depends(role_first)])
def email_updates(request: Request):
    return email_page(request)


@app.post("/email-updates", dependencies=[Depends(role_first)])
def use_emails(request: Request, form=Depends(sent_form), db=Depends(get_db)):
    """"Check" and the sample only read. "Add to orders" checks everything again and then saves."""
    at, action = now(), form.get("action")
    pasted = emails.sample(at) if action == "sample" else form.get("text", "")
    try:
        found = emails.add(db, pasted, chosen_role(request), at) if action == "add" else emails.check(db, emails.read(pasted))
    except Refused as refused:
        db.rollback()
        return email_page(request, pasted, refused=refused)
    return email_page(request, pasted, found, saved=action == "add")


def email_page(request, pasted="", found=(), saved=False, refused=None):
    return pages.TemplateResponse(request, "emails.html", {
        "pasted": pasted, "found": found, "saved": saved, "refused": refused, "max_rows": emails.MAX_ROWS, "max_note": MAX_NOTE, "columns": emails.COLUMNS,
        "ready": [email for email in found if email.result in (emails.READY, emails.ADDED)],
        "tones": {emails.READY: "good", emails.ADDED: "good", emails.ALREADY: "hollow"},  # all others need a person
    }, status_code=refused.status if refused else 200)


def step_limits(db) -> dict:
    return {row.step: row for row in db.scalars(select(StepLimit))}


@app.get("/process", dependencies=[Depends(role_first)])
def show_process(request: Request, db=Depends(one_moment)):
    """The process before and after, and the list of SOPs. Owners and time limits are read from the step_limits table."""
    limits = step_limits(db)
    before, after = process_map.before_map(), process_map.after_map(limits)
    return pages.TemplateResponse(request, "process.html", {
        "before": process_map.drawn(before), "before_small": process_map.drawn(before, small=True),
        "after": process_map.drawn(after), "after_small": process_map.drawn(after, small=True), "ways": process_map.ways_out(after),
        "manager": MANAGER, "cancel_rule": sop.CANCEL_RULE, "when_late": sop.WHEN_LATE,
        "sops": [(slug, one["role"], sop.steps_of(one["role"], limits)) for slug, one in sop.SOPS.items()]})


@app.get("/process/{slug}", dependencies=[Depends(role_first)])
def show_sop(request: Request, slug: str, db=Depends(one_moment)):
    if slug not in sop.SOPS:
        return pages.TemplateResponse(request, "message.html", {"title": "SOP not found", "text": "There is one SOP for each role. Open Process and SOP to see them."}, status_code=404)
    one = sop.SOPS[slug]
    return pages.TemplateResponse(request, "sop.html", {
        "sop": one, "roles_sop": [(other, row["role"]) for other, row in sop.SOPS.items()], "limits": sop.steps_of(one["role"], step_limits(db)),
        "time_rules": sop.time_rules(one["role"]), "time_marks": sop.time_marks(one["role"]), "recorded": sop.RECORDED_FOR_ALL, "help": sop.HELP, "version": sop.VERSION, "date": sop.DATE, "kept_by": sop.KEPT_BY})


@app.post("/jobs/check", dependencies=[Depends(job_only)])
def timed_check(db=Depends(get_db)):
    """For the GitHub job. A failure is not hidden here, so the job turns red."""
    return run_check(db, now())


@app.post("/reset")
def reset_demo(request: Request, db=Depends(get_db)):
    if chosen_role(request) != MANAGER:
        return pages.TemplateResponse(request, "message.html", {"title": "Not allowed", "text": "Only the Manager can reset the demo data. Nothing was changed."}, status_code=403)
    done = reset_now(db, now())  # False for the second click of a double click
    return RedirectResponse("/?reset=1" if done else "/?reset=already", status_code=303)


@app.post("/role")
def choose_role(form=Depends(sent_form)):
    """Remembers the role in a cookie. Other websites cannot send this cookie with a form.
    Then the page they came from opens and says that it worked. From the board, a role goes straight to its own work."""
    role, back = form.get("role", "") if form.get("role") in ROLES else "", inside(form.get("back", "/"))
    if role and back == "/":
        back = "/my-work"
    answer = RedirectResponse(back + ("&" if "?" in back else "?") + "hello=1", status_code=303)
    answer.set_cookie("role", role, httponly=True, samesite="lax")
    return answer


@app.post("/orders/{order_no}")
def do_action(request: Request, order_no: str = Depends(asked_order), form=Depends(sent_form), db=Depends(get_db)):
    return try_it(request, order_no, db, "?saved=1", lambda: act(db, order_no, visit_number(form), form.get("action", ""), chosen_role(request), form, now()))


@app.post("/orders/{order_no}/note")
def write_note(request: Request, order_no: str = Depends(asked_order), form=Depends(sent_form), db=Depends(get_db)):
    return try_it(request, order_no, db, "?done=note#notes", lambda: add_note(db, order_no, visit_number(form), chosen_role(request), form, now()))


@app.post("/orders/{order_no}/suggest")
def suggest_reason(request: Request, order_no: str = Depends(asked_order), form=Depends(sent_form), db=Depends(get_db)):
    return try_it(request, order_no, db, "?done=suggest#reason", lambda: make_suggestion(db, order_no, visit_number(form), chosen_role(request), now()))


@app.post("/orders/{order_no}/reason")
def decide_reason(request: Request, order_no: str = Depends(asked_order), form=Depends(sent_form), db=Depends(get_db)):
    return try_it(request, order_no, db, "?done=reason#reason", lambda: review(db, order_no, visit_number(form), chosen_role(request), form, now()))


def visit_number(form) -> int:
    visit = form.get("visit", "")
    return int(visit) if visit.isascii() and visit.isdigit() and len(visit) < 10 else 0


def try_it(request, order_no, db, then, job):
    """Does the job and returns to the order. If it is refused, the order page says why."""
    try:
        job()
    except Refused as refused:
        db.rollback()
        return order_page(request, order_no, db=db, refused=refused)
    return RedirectResponse(f"/orders/{order_no}{then}", status_code=303)


@app.get("/orders/{order_no}", dependencies=[Depends(role_first)])
def show_order(request: Request, order_no: str = Depends(asked_order), saved: bool = False, done: str = "", db=Depends(one_moment)):
    return order_page(request, order_no, db, saved=saved, done=done)


def track(order) -> list:
    """The way of this order from entry to the end: (step, "past", "now" or "next"). A step that comes again is shown once."""
    ahead = [step for step in steps_ahead(order.current_step) if step != order.current_step]
    past = [step for step in dict.fromkeys(log.step for log in order.steps) if step != order.current_step and step not in ahead]
    end = [(DISPATCHED, "next")] if order.current_step in STEPS else []
    return [*((step, "past") for step in past), (order.current_step, "now"), *((step, "next") for step in ahead), *end]


def order_page(request, order_no, db, refused=None, saved=False, done=""):
    order = db.scalar(select(Order).where(Order.order_no == order_no).options(
        joinedload(Order.customer), selectinload(Order.steps), selectinload(Order.notes),
        selectinload(Order.history), selectinload(Order.lines).joinedload(OrderLine.item)))
    if order is None:
        return pages.TemplateResponse(request, "missing.html", {"order_no": order_no}, status_code=404)
    at = now()
    clocks = [Clock(log, at) for log in order.steps]
    slow, sent_late = slow_step(order, at), order.current_step == DISPATCHED and dispatched_late(order)
    suggestion = latest(db, slow)
    limits = step_limits(db)
    return pages.TemplateResponse(request, "order.html", {
        "at": at, "order": order, "clocks": clocks, "is_open": order.current_step in STEPS,
        "ahead": [limits[step] for step in steps_ahead(order.current_step)], "track": track(order), "done": done, "slugs": {one["role"]: slug for slug, one in sop.SOPS.items()},
        "total_hours": sum(c.taken for c in clocks),
        "sent_late": sent_late,
        "step_of": {log.id: log.step for log in order.steps},
        "may_act": may_act(chosen_role(request), clocks[-1].log), "may_cancel": may_cancel(chosen_role(request)), "manager": MANAGER,
        "slow": slow, "suggestion": suggestion, "show_reason": bool(Clock(slow, at).late or sent_late or suggestion),  # "Why is it late?" only if something is late
        "may_decide": may_act(chosen_role(request), slow), "reasons": {code: name for code, (name, _) in REASONS.items()},
        "source": SOURCE, "max_note": MAX_NOTE, "max_reason": MAX_REASON, "refused": refused, "saved": order.history[-1] if saved and order.history[-1].old else None,
        "first_day": first_open_day(at),
        "short": shortages(order) if order.current_step == "BACKORDER_WAIT" else [],
        "open_value": open_order_value(db, order) if order.customer else 0,
    }, status_code=refused.status if refused else 200)
