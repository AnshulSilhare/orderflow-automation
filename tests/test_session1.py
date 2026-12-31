"""Checks for Session 1: working hours, dummy data and the two pages. They use their own empty database."""
import csv
import re
from collections import Counter
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

import databases
from app import main
from app.models import Base, Item, Order
from app.timing import add_hours, end_of_day, hours_between
from app.workflow import CANCELLED, COLUMNS, DISPATCHED, NAMES, STEPS
from data.seed import PLANTED, seed

AT = datetime(2026, 12, 28, 15, 0)  # a Monday afternoon


def new_db(at=AT):
    engine = databases.empty()
    Base.metadata.create_all(engine)
    make = sessionmaker(engine)
    with make() as session:
        seed(session, at)
    return make


@pytest.fixture(scope="module")
def make():
    return new_db()


@pytest.fixture
def db(make):
    with make() as session:
        yield session


@pytest.fixture
def client(make, monkeypatch):
    def test_db():
        with make() as session:
            yield session
    monkeypatch.setattr(main, "now", lambda: AT)
    main.app.dependency_overrides[main.get_db] = test_db
    yield TestClient(main.app, cookies={"role": ""})  # without "with", the real database is not touched
    main.app.dependency_overrides.clear()


def planted():
    with PLANTED.open(newline="") as f:
        return {row["order_no"]: row["case"] for row in csv.DictReader(f)}


# Working hours
def test_nights_and_sundays_are_not_counted():
    saturday, monday = datetime(2026, 12, 26, 18, 0), datetime(2026, 12, 28, 11, 0)
    assert add_hours(saturday, 2) == monday
    assert hours_between(saturday, monday) == 2
    assert hours_between(datetime(2026, 12, 27, 8), datetime(2026, 12, 27, 20)) == 0
    assert add_hours(datetime(2026, 12, 28, 10, 30), 8) == datetime(2026, 12, 28, 18, 30)


def test_adding_hours_agrees_with_counting_minutes():
    def count(start, end):
        minutes = 0
        while start < end:
            minutes += start.weekday() < 6 and (9, 30) <= (start.hour, start.minute) < (18, 30)
            start += timedelta(minutes=1)
        return minutes / 60
    start = datetime(2026, 12, 24, 7, 13)
    for hours in (0.5, 3, 9, 13.25, 40):
        end = add_hours(start, hours)
        assert hours_between(start, end) == pytest.approx(hours)
        assert count(start, end) == pytest.approx(hours, abs=0.02)
        assert add_hours(end, -hours) <= datetime(2026, 12, 24, 9, 30)


# Dummy data
def test_counts(db):
    steps = Counter(o.current_step for o in db.scalars(select(Order)))
    assert sum(steps.values()) == 60
    assert steps[DISPATCHED] + steps[CANCELLED] == 45
    assert sum(steps[s] for s in STEPS) == 15
    assert all(steps[s] for s in STEPS), "every step has at least one open order"
    assert Counter(planted().values()) == {"CREDIT_LIMIT": 6, "PAYMENT_OVERDUE": 5, "STOCK_SHORT": 8, "PICKING_BACKLOG": 5,
                                           "VEHICLE_NOT_AVAILABLE": 4, "ORDER_ERROR": 3, "CUSTOMER_REQUEST": 2}


def test_only_planted_orders_have_a_problem(db):
    cases = planted()
    side_steps = {"CREDIT_HOLD", "BACKORDER_DATE", "BACKORDER_WAIT"}
    slow_step = {"PICKING_BACKLOG": "PICKING", "VEHICLE_NOT_AVAILABLE": "STAGING", "CUSTOMER_REQUEST": "STAGING", "ORDER_ERROR": "ORDER_ENTRY"}
    for order in db.scalars(select(Order)):
        late = {s.step for s in order.steps if (s.finished_at or AT) > s.due_at}
        side = {s.step for s in order.steps} & side_steps
        case = cases.get(order.order_no)
        if case is None:
            assert not late and not side, order.order_no
        elif case in slow_step:
            assert late == {slow_step[case]} and not side, order.order_no
        else:
            assert side == ({"CREDIT_HOLD"} if case in ("CREDIT_LIMIT", "PAYMENT_OVERDUE") else side - {"CREDIT_HOLD"}) and side, order.order_no
            assert late <= side, order.order_no


def test_steps_join_up_and_order_numbers_follow_time(db):
    orders = db.scalars(select(Order).order_by(Order.order_no)).all()
    entered = [o.steps[0].started_at for o in orders]
    assert entered == sorted(entered)
    for o in orders:
        assert all(a.finished_at == b.started_at for a, b in zip(o.steps, o.steps[1:]))
        assert all(s.started_at <= (s.finished_at or AT) <= AT for s in o.steps)
        is_open = o.current_step in STEPS
        assert (o.steps[-1].finished_at is None) == is_open
        if is_open:
            assert o.steps[-1].step == o.current_step
        assert o.value == sum(line.qty * line.item.unit_price for line in o.lines)
        assert [h.new for h in o.history] == [s.step for s in o.steps] + ([] if is_open else [o.current_step])


def test_credit_and_stock_figures_fit_the_step(db):
    """The Session 2 rules must agree with where the open orders already are."""
    reserved = Counter()
    for o in db.scalars(select(Order).where(Order.current_step.in_(STEPS))):
        c = o.customer
        fails = c.outstanding + o.value > c.credit_limit or c.oldest_overdue_days > 15
        assert fails == (o.current_step == "CREDIT_HOLD"), o.order_no
        short = any(line.qty > line.item.on_hand - line.item.reserved for line in o.lines)
        if o.current_step not in ("PICKING", "STAGING"):
            assert short == o.current_step.startswith("BACKORDER"), o.order_no
        else:
            reserved.update({line.item_id: line.qty for line in o.lines})
    for item in db.scalars(select(Item)):
        assert item.reserved == reserved[item.id] <= item.on_hand


def picture(make):
    with make() as db:
        return [(o.order_no, o.customer.name, o.value, o.current_step, [(s.step, s.started_at, s.finished_at, s.result) for s in o.steps],
                 [n.text for n in o.notes]) for o in db.scalars(select(Order).order_by(Order.order_no))]


def test_same_data_after_a_reset(make):
    assert picture(make) == picture(new_db())


@pytest.mark.parametrize("at", [datetime(2026, 12, 27, 3), datetime(2026, 12, 28, 9, 30), datetime(2026, 12, 26, 23)])
def test_data_is_fine_at_night_and_on_sunday(at):
    rows = picture(new_db(at))
    assert len(rows) == 60 and all(s[1] <= at for r in rows for s in r[4])


# Pages
def cards(html):
    """{step group: order numbers in that column}"""
    parts = re.split(r'data-steps="([^"]+)"', html)
    return {parts[i]: re.findall(r'class="card[^"]*" href="/orders/(SO-\d+)"', parts[i + 1]) for i in range(1, len(parts), 2)}


def test_board_shows_60_orders_in_the_right_columns(client, db):
    shown = cards(client.get("/").text)
    assert len(shown) == len(COLUMNS) + 2
    assert sum(len(v) for v in shown.values()) == 60
    step = {o.order_no: o.current_step for o in db.scalars(select(Order))}
    for group, numbers in shown.items():
        assert numbers and all(step[n] in group.split() for n in numbers)


def test_older_dispatched_orders_are_in_a_closed_fold(client, db):
    page = client.get("/").text
    sent = sorted((o for o in db.scalars(select(Order)) if o.current_step == DISPATCHED), key=lambda o: o.steps[-1].finished_at, reverse=True)
    part = page.split('data-steps="DISPATCHED"')[1].split("</section>")[0]
    newest, older = part.split('<details class="fold"><summary>Show older orders</summary>')  # closed: no "open"
    numbers = [re.findall(r'href="/orders/(SO-\d+)"', text) for text in (newest, older)]
    assert numbers == [[o.order_no for o in sent[:10]], [o.order_no for o in sent[10:]]] and numbers[1]
    assert f"<h3>Dispatched <span>{len(sent)}</span></h3>" in part and f"<span>Dispatched</span><b>{len(sent)}</b>" in page, "the counts are of all"


def test_no_fold_with_ten_dispatched_orders(client, db):
    sent = [o for o in db.scalars(select(Order)) if o.current_step == DISPATCHED]
    for order in sent[10:]:
        order.current_step = CANCELLED
    db.commit()
    page = client.get("/").text
    assert "Show older orders" not in page and len(cards(page)["DISPATCHED"]) == 10


def test_filters(client, db):
    logs = {o.order_no: o.steps[-1] for o in db.scalars(select(Order).where(Order.current_step.in_(STEPS)))}
    shown = lambda url: {n for v in cards(client.get(url).text).values() for n in v}
    assert shown("/?owner=Warehouse") == {n for n, s in logs.items() if s.owner_role == "Warehouse"}
    late = {n for n, s in logs.items() if AT > s.due_at}
    assert shown("/?late=1") == late == {"SO-1048", "SO-1049", "SO-1050", "SO-1052", "SO-1055"}
    assert shown("/?owner=Credit%20approver&late=1") == {"SO-1050", "SO-1052"}
    assert len(shown("/?owner=nobody")) == 60


def test_every_order_page_opens(client, db):
    for o in db.scalars(select(Order)):
        page = client.get(f"/orders/{o.order_no}")
        assert page.status_code == 200 and o.customer.name in page.text
        assert all(NAMES[s.step] in page.text for s in o.steps)


def test_unknown_order_and_unsafe_text(client):
    page = client.get("/orders/<script>alert(1)<%2Fscript>")
    assert page.status_code == 404
    page = client.get("/orders/<img src=x>")
    assert page.status_code == 404 and "<img src=x>" not in page.text and "&lt;img" in page.text


def test_only_delayed_orders_miss_the_promised_date(db):
    sent = db.scalars(select(Order).where(Order.current_step == DISPATCHED)).all()
    late = {o.order_no for o in sent if main.dispatched_late(o)}
    assert late and late < set(planted())


# Problems found in the Session 1 review
def test_hours_keep_their_minutes():
    texts = {12.5: "12 h 30 min", 1.5: "1 h 30 min", 11: "11 h", 0.5: "30 min", 0.999: "1 h", -7.25: "7 h 15 min", -0.005: "under 1 min", 0: "under 1 min"}
    assert {hours: main.hours_text(hours) for hours in texts} == texts


def test_overdue_days_are_not_all_the_same(db):
    results = [s.result for o in db.scalars(select(Order)) if planted().get(o.order_no) == "PAYMENT_OVERDUE" for s in o.steps if s.step == "CREDIT_CHECK"]
    days = [int(re.search(r"(\d+) days overdue", text)[1]) for text in results]
    assert len(days) == len(set(days)) == 5 and min(days) > 15


def test_labels_and_menu_fit_the_order(client):
    is_open, finished = client.get("/orders/SO-1050").text, client.get("/orders/SO-1008").text
    assert "Total time so far" in is_open and "Time in this step" not in is_open
    assert "Total time<" in finished and "Total time so far" not in finished
    assert 'href="/" aria-current="true"' in is_open and 'href="/" aria-current="page"' in client.get("/").text
