"""Checks for Session 2: moving steps, credit rule, stock rule, backorder, cancel, roles, history and double clicks.

The tests under "At the same moment" matter most on Postgres (see databases.py). SQLite locks the whole file,
not single rows, so passing there does not prove that the row locks in moves.py work.
"""
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from threading import Barrier
from time import sleep

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Text, select
from sqlalchemy.orm import sessionmaker

import databases
from app import main, moves
from app.models import AuditLog, Base, Customer, Item, Order, OrderLine, StepLog
from app.moves import Refused, act
from app.rules import credit_check
from app.timing import add_hours, end_of_day
from app.workflow import ACTIONS, AFTER_CREDIT, CANCELLED, DISPATCHED, ROLES, STEPS
from data.seed import seed
from test_session1 import AT, new_db, planted

OWNER = {step: owner for step, (_, owner, _) in STEPS.items()}
# One open order of the dummy data in each step
SAMPLE = {"ORDER_ENTRY": "SO-1060", "CREDIT_CHECK": "SO-1059", "CREDIT_HOLD": "SO-1050", "STOCK_CHECK": "SO-1057", "BACKORDER_DATE": "SO-1053",
          "BACKORDER_WAIT": "SO-1046", "PICKING": "SO-1054", "STAGING": "SO-1051"}
FORM = {"release": {"reason": "ok"}, "reject": {"reason": "no"}, "set_date": {"date": "2026-12-30"}, "arrived": {"received_3": "35"},
        "cancel": {"reason": "not needed"}}
EVERY_ACTION = [(step, action) for step, actions in ACTIONS.items() for action in actions]


READY = new_db()  # filled once, then copied for each test, which is faster


def fresh_db():
    return sessionmaker(databases.copy_of(READY.kw["bind"]))


@pytest.fixture
def make():
    return fresh_db()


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
    yield TestClient(main.app, follow_redirects=False, cookies={"role": ""})  # only looking around
    main.app.dependency_overrides.clear()


def get(db, number) -> Order:
    db.expire_all()
    return db.scalar(select(Order).where(Order.order_no == number))


def do(db, number, action, role="Manager", at=AT, **form):
    order = get(db, number)
    act(db, number, order.steps[-1].id, action, role, form or FORM.get(action, {}), at)
    return get(db, number).current_step


def refused(db, number, action, role="Manager", visit=None, status=400, **form):
    """The move is refused with this status, and nothing in the database has changed."""
    before = everything(db)
    with pytest.raises(Refused) as error:
        act(db, number, visit or get(db, number).steps[-1].id, action, role, form, AT)
    db.rollback()
    assert error.value.status == status and everything(db) == before
    return str(error.value)


def everything(db):
    db.expire_all()
    return [db.execute(select(table).order_by(*table.primary_key)).all() for table in Base.metadata.sorted_tables]


def stock(db):
    db.expire_all()
    return {i.id: (i.on_hand, i.reserved) for i in db.scalars(select(Item))}


def quantities(order):
    return {line.item_id: line.qty for line in order.lines}


# The two ways through, on the real pages
def click(client, db, number, role, action, **form):
    client.cookies.set("role", role)
    page = client.get(f"/orders/{number}").text
    visit = re.search(r'name="visit" value="(\d+)"', page)[1]
    assert f'value="{action}"' in page, "the button is on the page"
    answer = client.post(f"/orders/{number}", data={"visit": visit, "action": action, **form})
    assert answer.status_code == 303, answer.text
    return get(db, number).current_step


def test_one_order_from_entry_to_dispatch(client, db):
    order, before = get(db, "SO-1060"), stock(db)
    owed, need = order.customer.outstanding, quantities(order)
    assert click(client, db, "SO-1060", "Sales", "confirm") == "CREDIT_CHECK"
    assert click(client, db, "SO-1060", "Accounts", "check_credit") == "STOCK_CHECK"
    assert click(client, db, "SO-1060", "Warehouse", "check_stock") == "PICKING"
    assert stock(db) == {i: (h, r + need.get(i, 0)) for i, (h, r) in before.items()}
    assert click(client, db, "SO-1060", "Warehouse", "picked") == "STAGING"
    assert click(client, db, "SO-1060", "Transport", "dispatch") == DISPATCHED
    assert stock(db) == {i: (h - need.get(i, 0), r) for i, (h, r) in before.items()}
    order = get(db, "SO-1060")
    assert order.customer.outstanding == owed + order.value
    assert [s.step for s in order.steps] == ["ORDER_ENTRY", "CREDIT_CHECK", "STOCK_CHECK", "PICKING", "STAGING"]


def test_one_order_through_credit_hold_and_backorder(client, db):
    order = get(db, "SO-1055")
    order.customer.credit_limit = order.customer.outstanding + 1000
    line = order.lines[0]
    line.item.on_hand = line.item.reserved + line.qty - 1
    short, need = line.item_id, line.qty
    db.commit()
    assert click(client, db, "SO-1055", "Sales", "confirm") == "CREDIT_CHECK"
    assert click(client, db, "SO-1055", "Accounts", "check_credit") == "CREDIT_HOLD"
    assert click(client, db, "SO-1055", "Credit approver", "release", reason="Payment promised") == "STOCK_CHECK"
    assert click(client, db, "SO-1055", "Warehouse", "check_stock") == "BACKORDER_DATE"
    assert click(client, db, "SO-1055", "Planning", "set_date", date="2026-12-30") == "BACKORDER_WAIT"
    assert click(client, db, "SO-1055", "Planning", "arrived", **{f"received_{short}": 5}) == "PICKING"
    assert db.get(Item, short).reserved >= need
    assert click(client, db, "SO-1055", "Warehouse", "picked") == "STAGING"
    assert click(client, db, "SO-1055", "Transport", "dispatch") == DISPATCHED


# Order entry
@pytest.mark.parametrize("gap, words", [("customer", "a customer"), ("lines", "at least one item"), ("zero", "at least one item"), ("promised_date", "a promised date")])
def test_incomplete_order_stays_in_order_entry(client, db, gap, words):
    order = get(db, "SO-1060")
    if gap == "lines":
        for line in order.lines:
            db.delete(line)
    elif gap == "zero":
        for line in order.lines:
            line.qty = 0
    else:
        setattr(order, gap, None)
    db.commit()
    assert client.get("/").status_code == client.get("/orders/SO-1060").status_code == 200
    assert words in refused(db, "SO-1060", "confirm")


# Credit rule
@pytest.mark.parametrize("outstanding, open_orders, value, days, passes", [
    (400, 0, 100, 0, True), (900, 0, 100, 0, True), (900, 0, 101, 0, False),              # below, exactly at, Rs 1 over
    (500, 400, 100, 0, True), (500, 401, 100, 0, False), (0, 0, 100, 15, True), (0, 0, 100, 16, False), (900, 0, 200, 40, False)])
def test_credit_limits(outstanding, open_orders, value, days, passes):
    assert credit_check(1000, outstanding, open_orders, value, days)[0] == passes


def test_credit_reason_shows_all_numbers():
    assert credit_check(500000, 460000, 20000, 75000, 16)[1] == (
        "On hold: 55,000 over the limit and an old bill is unpaid. Limit 5,00,000, outstanding 4,60,000, other open orders 20,000, "
        "this order 75,000, total 5,55,000. Oldest bill 16 days overdue, 15 allowed")
    assert credit_check(500000, 0, 0, 75000, 0)[1].startswith("Passed. Limit 5,00,000")


def two_orders(db):
    """SO-1059 and SO-1060 get the same customer, whose limit has room for only one of them."""
    first, second = get(db, "SO-1059"), get(db, "SO-1060")
    customer = Customer(code="T1", name="Test customer", credit_limit=1000 + first.value + second.value - 1, outstanding=1000, oldest_overdue_days=0)
    first.customer = second.customer = customer
    db.commit()
    do(db, "SO-1060", "confirm")
    return first.value, second.value


def test_open_orders_past_credit_are_counted(db):
    first, second = two_orders(db)
    assert do(db, "SO-1059", "check_credit") == "STOCK_CHECK"
    assert do(db, "SO-1060", "check_credit") == "CREDIT_HOLD"
    assert f"other open orders {main.rupees(first)}, this order {main.rupees(second)}" in get(db, "SO-1060").steps[-2].result
    # An order on hold has not passed credit, so it does not count. After the release it does.
    assert main.open_order_value(db, get(db, "SO-1059")) == 0
    do(db, "SO-1060", "release")
    assert main.open_order_value(db, get(db, "SO-1059")) == second


def test_open_order_counts_in_every_step_until_dispatch(db):
    first, second = two_orders(db)
    owed = lambda: get(db, "SO-1060").customer.outstanding + main.open_order_value(db, get(db, "SO-1060"))
    assert owed() == 1000
    for action in ("check_credit", "check_stock", "picked", "dispatch"):
        do(db, "SO-1059", action)
        assert owed() == 1000 + first  # dispatch moves the amount from open orders to outstanding, so it is never lost or doubled
    assert get(db, "SO-1059").customer.outstanding == 1000 + first
    assert do(db, "SO-1060", "check_credit") == "CREDIT_HOLD"


def test_cancelled_order_gives_its_credit_back(db):
    two_orders(db)
    do(db, "SO-1059", "check_credit")
    do(db, "SO-1059", "cancel")
    assert do(db, "SO-1060", "check_credit") == "STOCK_CHECK"


def test_backorders_are_counted_too():
    assert set(AFTER_CREDIT) == set(STEPS) - {"ORDER_ENTRY", "CREDIT_CHECK", "CREDIT_HOLD"}


# Credit hold
def test_hold_needs_a_reason_and_the_approver(db):
    for action in ("release", "reject"):
        for text in ("", "   ", "x" * 201):
            refused(db, "SO-1050", action, "Credit approver", reason=text)
        for role in set(ROLES) - {"Credit approver", "Manager"}:
            refused(db, "SO-1050", action, role, status=403, reason="ok")


def test_reject_cancels_and_changes_no_stock(db):
    before = stock(db)
    assert do(db, "SO-1050", "reject", "Credit approver", reason="No payment") == CANCELLED
    assert stock(db) == before and get(db, "SO-1050").steps[-1].result == "Rejected: No payment"


# Stock rule
def set_free(db, number, spare):
    """Free stock of the first item = what the order needs + spare."""
    line = get(db, number).lines[0]
    line.item.on_hand = line.item.reserved + line.qty + spare
    db.commit()
    return line.item_id


def test_exactly_enough_stock_is_reserved(db):
    item = set_free(db, "SO-1057", 0)
    assert do(db, "SO-1057", "check_stock") == "PICKING"
    assert db.get(Item, item).on_hand == db.get(Item, item).reserved


def test_one_short_line_reserves_nothing(db):
    set_free(db, "SO-1057", -1)
    before = stock(db)
    assert do(db, "SO-1057", "check_stock") == "BACKORDER_DATE"
    assert stock(db) == before
    assert re.search(r"Backorder: .+, needs \d+, available \d+", get(db, "SO-1057").steps[-2].result)


def test_same_item_on_two_lines_is_added_up(db):
    item = set_free(db, "SO-1057", 0)
    order = get(db, "SO-1057")
    order.lines.append(OrderLine(item_id=item, qty=1))
    db.commit()
    assert do(db, "SO-1057", "check_stock") == "BACKORDER_DATE"


def same_last_stock(db):
    """SO-1057 and SO-1058 both wait for the stock check and need the same last 10 pieces."""
    item = Item(sku="T-1", name="Last item", unit_price=10, on_hand=10, reserved=0)
    for number in ("SO-1057", "SO-1058"):
        order = get(db, number)
        for line in order.lines[1:]:
            db.delete(line)
        order.lines[0].item, order.lines[0].qty = item, 10
        db.commit()
    do(db, "SO-1058", "check_credit")
    return item.id


def test_last_stock_goes_to_one_order(db):
    item = same_last_stock(db)
    assert do(db, "SO-1057", "check_stock") == "PICKING"
    assert do(db, "SO-1058", "check_stock") == "BACKORDER_DATE"
    assert (db.get(Item, item).on_hand, db.get(Item, item).reserved) == (10, 10)


# Backorder
def test_date_is_needed_and_not_in_the_past(db):
    for text in ("", "soon", "2026-13-01", str(AT.date() - timedelta(days=1))):
        refused(db, "SO-1053", "set_date", "Planning", date=text)
    assert do(db, "SO-1053", "set_date", "Planning", date=str(AT.date())) == "BACKORDER_WAIT"
    order = get(db, "SO-1053")
    assert order.expected_stock_date == AT.date() and order.steps[-1].due_at == end_of_day(AT.date())


def test_stock_arrives(db):
    short = get(db, "SO-1046").lines[-1]  # needs 60, 25 free
    item = f"received_{short.item_id}"
    for bad in ("-5", "1.5", "many", "100000", "²"):
        refused(db, "SO-1046", "arrived", "Planning", **{item: bad})
    assert do(db, "SO-1046", "arrived", "Planning", **{item: "34"}) == "BACKORDER_DATE", "one piece short: a new date is needed"
    order = get(db, "SO-1046")
    assert order.expected_stock_date is None and order.lines[-1].item.on_hand == 59 and order.lines[-1].item.reserved == 0
    do(db, "SO-1046", "set_date", "Planning", date="2026-12-31")
    assert do(db, "SO-1046", "arrived", "Planning", **{item: "1"}) == "PICKING"
    assert get(db, "SO-1046").lines[-1].item.reserved == 60


def test_received_stock_of_another_item_is_ignored(db):
    before = stock(db)
    other = next(i for i in before if i not in quantities(get(db, "SO-1046")))
    refused(db, "SO-1046", "arrived", **{f"received_{other}": "50"})
    assert stock(db) == before


# Cancel
@pytest.mark.parametrize("role", ["Sales", "Manager"])
@pytest.mark.parametrize("step", STEPS)
def test_cancel_at_any_step(db, step, role):
    number = SAMPLE[step]
    before, need = stock(db), quantities(get(db, number))
    held = need if step in ("PICKING", "STAGING") else {}
    refused(db, number, "cancel", role, reason=" ")
    assert do(db, number, "cancel", role, reason="Customer changed their mind") == CANCELLED
    assert stock(db) == {i: (h, r - held.get(i, 0)) for i, (h, r) in before.items()}
    last = get(db, number).history[-1]
    assert (last.action, last.old, last.new, last.by_role) == ("Order cancelled", step, CANCELLED, role) and "Customer changed their mind" in last.reason


@pytest.mark.parametrize("step", STEPS)
def test_other_roles_cannot_cancel(db, step):
    for role in [*set(ROLES) - {"Sales", "Manager"}, ""]:
        refused(db, SAMPLE[step], "cancel", role, status=403, reason="please")


def test_finished_orders_cannot_change(db):
    for number in ("SO-1045", "SO-1014"):
        for action in ("cancel", *ACTIONS[get(db, number).steps[-1].step]):
            refused(db, number, action, status=409, reason="late")


# Roles and steps
@pytest.mark.parametrize("step, action", EVERY_ACTION)
def test_only_the_owner_or_the_manager_can_act(step, action):
    with fresh_db()() as db:
        for role in [*set(ROLES) - {OWNER[step], "Manager"}, "", "Boss"]:
            refused(db, SAMPLE[step], action, role, status=403, **FORM.get(action, {}))
        assert do(db, SAMPLE[step], action, OWNER[step]) != step
    with fresh_db()() as db:
        assert do(db, SAMPLE[step], action, "Manager") != step


@pytest.mark.parametrize("step", STEPS)
def test_a_step_cannot_be_skipped(db, step):
    for other in {a for s, actions in ACTIONS.items() if s != step for a in actions} | {"", "DISPATCHED"}:
        refused(db, SAMPLE[step], other, reason="skip", date="2026-12-30")
    elsewhere = next(n for s, n in SAMPLE.items() if s != step)
    refused(db, SAMPLE[step], ACTIONS[step][0], visit=get(db, elsewhere).steps[-1].id, reason="x")


def test_web_address_and_form_tricks(client, db):
    before = everything(db)
    client.cookies.set("role", "Transport")
    visit = get(db, "SO-1060").steps[-1].id
    for data in ({}, {"visit": "abc"}, {"visit": "9" * 30, "action": "dispatch"}, {"visit": visit, "action": "dispatch"}, {"visit": visit, "action": "dispatch", "role": "Manager"}):
        assert client.post("/orders/SO-1060", data=data).status_code == 400
    assert client.post("/orders/SO-9999", data={"visit": visit, "action": "confirm"}).status_code == 404
    assert client.post("/orders/SO-1060", data={"visit": visit, "action": "confirm"}).status_code == 403
    client.get("/orders/SO-1060?action=confirm&saved=1")
    assert everything(db) == before


def test_page_shows_only_what_the_role_may_do(client, db):
    for step, number in SAMPLE.items():
        for role in [*ROLES, ""]:
            client.cookies.set("role", role)
            page = client.get(f"/orders/{number}").text
            for action in ACTIONS[step]:
                assert (f'value="{action}"' in page) == (role in (OWNER[step], "Manager")), (step, role)
            assert ('value="cancel"' in page) == (role in ("Sales", "Manager"))


def test_role_selector(client):
    answer = client.post("/role", data={"role": "Credit approver", "back": "/orders/SO-1050"})
    assert answer.headers["location"] == "/orders/SO-1050?hello=1" and "samesite=lax" in answer.headers["set-cookie"].lower()
    assert "You are <b>Credit approver</b>" in client.get("/").text
    for back in ("https://example.com", "//example.com", "/\\example.com"):
        assert client.post("/role", data={"role": "Sales", "back": back}).headers["location"] == "/my-work?hello=1"
    client.post("/role", data={"role": "Boss"})
    assert "only looking around" in client.get("/").text


# History
@pytest.mark.parametrize("step, action", EVERY_ACTION)
def test_history_saves_who_when_from_to_and_why(db, step, action):
    number, at = SAMPLE[step], AT + timedelta(minutes=7)
    rows = len(get(db, number).history)
    new = do(db, number, action, OWNER[step], at=at)
    order = get(db, number)
    last, visit = order.history[-1], next(s for s in reversed(order.steps) if s.step == step)
    assert len(order.history) == rows + 1
    assert (last.by_role, last.at, last.old, last.new) == (OWNER[step], at, step, new) and last.reason
    assert visit.finished_at == at and visit.result == last.reason
    if new in STEPS:
        now = order.steps[-1]
        assert (now.step, now.owner_role, now.started_at, now.finished_at) == (new, OWNER[new], at, None)
        assert now.due_at == (end_of_day(order.expected_stock_date) if new == "BACKORDER_WAIT" else add_hours(at, STEPS[new][2]))


def test_typed_text_is_shown_safely(client, db):
    do(db, "SO-1050", "reject", reason="<script>alert(1)</script>")
    page = client.get("/orders/SO-1050?saved=1").text
    assert "<script>alert(1)" not in page and "&lt;script&gt;alert(1)" in page


# Double click
@pytest.mark.parametrize("step, action", [*EVERY_ACTION, ("PICKING", "cancel")])
def test_second_click_changes_nothing(client, db, step, action):
    number = SAMPLE[step]
    client.cookies.set("role", "Manager")
    data = {"visit": get(db, number).steps[-1].id, "action": action, **FORM.get(action, {})}
    assert client.post(f"/orders/{number}", data=data).status_code == 303
    after = everything(db)
    second = client.post(f"/orders/{number}", data=data)
    assert second.status_code == 409 and "already finished" in second.text
    assert everything(db) == after


# At the same moment. See the note at the top.
@pytest.fixture
def file_db(tmp_path):
    engine = databases.for_many(tmp_path)
    Base.metadata.create_all(engine)
    make = sessionmaker(engine)
    with make() as session:
        seed(session, AT)
    yield make
    engine.dispose()


def together(make, moves):
    """Runs all moves at once, each with its own connection. Returns 'saved' or the refusal status of each."""
    ready = Barrier(len(moves))

    def run(move):
        number, visit, action = move
        with make() as db:
            ready.wait()
            try:
                act(db, number, visit, action, "Manager", FORM.get(action, {}), AT)
                return "saved"
            except Refused as error:
                return error.status
    with ThreadPoolExecutor(len(moves)) as pool:
        return sorted(pool.map(run, moves), key=str)


def slow_down(monkeypatch, rule):
    """Waits between reading the numbers and saving. Without the row lock, both moves would now read the same old numbers."""
    real = getattr(moves, rule)

    def slow(*numbers):
        answer = real(*numbers)
        sleep(0.5)
        return answer
    monkeypatch.setattr(moves, rule, slow)


def test_eight_clicks_at_once_move_an_order_once(file_db):
    with file_db() as db:
        order = get(db, "SO-1051")
        visit, need, before = order.steps[-1].id, quantities(order), stock(db)
        owed = order.customer.outstanding
    assert together(file_db, [("SO-1051", visit, "dispatch")] * 8) == [409] * 7 + ["saved"]
    with file_db() as db:
        assert stock(db) == {i: (h - need.get(i, 0), r - need.get(i, 0)) for i, (h, r) in before.items()}
        assert get(db, "SO-1051").customer.outstanding == owed + get(db, "SO-1051").value


def test_dispatch_and_cancel_at_once_only_one_wins(file_db):
    with file_db() as db:
        visit = get(db, "SO-1051").steps[-1].id
    assert together(file_db, [("SO-1051", visit, "dispatch"), ("SO-1051", visit, "cancel")]) == [409, "saved"]


def test_last_stock_at_once_goes_to_one_order(file_db, monkeypatch):
    slow_down(monkeypatch, "shortages")
    with file_db() as db:
        item = same_last_stock(db)
        clicks = [(n, get(db, n).steps[-1].id, "check_stock") for n in ("SO-1057", "SO-1058")]
    assert together(file_db, clicks) == ["saved", "saved"]
    with file_db() as db:
        assert sorted(get(db, n).current_step for n in ("SO-1057", "SO-1058")) == ["BACKORDER_DATE", "PICKING"]
        assert db.get(Item, item).reserved == 10


def test_credit_room_for_one_at_once_goes_to_one_order(file_db, monkeypatch):
    slow_down(monkeypatch, "credit_check")
    with file_db() as db:
        two_orders(db)
        clicks = [(n, get(db, n).steps[-1].id, "check_credit") for n in ("SO-1059", "SO-1060")]
    assert together(file_db, clicks) == ["saved", "saved"]
    with file_db() as db:
        assert sorted(get(db, n).current_step for n in ("SO-1059", "SO-1060")) == ["CREDIT_HOLD", "STOCK_CHECK"]


# Dummy data against the new credit rule
def test_33_planted_and_27_clean_orders_follow_the_credit_rule(db):
    cases, seen = planted(), 0
    orders = db.scalars(select(Order).order_by(Order.order_no)).all()
    assert len(cases) == 33 and len(orders) == 60
    for o in orders:
        check = next((s for s in o.steps if s.step == "CREDIT_CHECK" and s.finished_at), None)
        if check is None:
            continue
        seen += 1
        limit, owed, others, value, total = (int(n.replace(",", "")) for n in re.search(
            r"Limit ([\d,]+), outstanding ([\d,]+), other open orders ([\d,]+), this order ([\d,]+), total ([\d,]+)\.", check.result).groups())
        days = int(re.search(r"Oldest bill (\d+) days", check.result)[1])
        assert value == o.value and total == owed + others + value and limit == o.customer.credit_limit and owed >= 0
        case = cases.get(o.order_no)
        assert (total > limit) == (case == "CREDIT_LIMIT") and (days > 15) == (case == "PAYMENT_OVERDUE"), o.order_no
        assert check.result.startswith("On hold") == any(s.step == "CREDIT_HOLD" for s in o.steps)
        assert next(h for h in o.history if h.old == "CREDIT_CHECK").reason == check.result
    assert seen == 60 - sum(o.current_step in ("ORDER_ENTRY", "CREDIT_CHECK") for o in orders)


def test_open_orders_get_the_same_credit_answer_today(db):
    for o in db.scalars(select(Order).where(Order.current_step.in_(STEPS))):
        c = o.customer
        passed = credit_check(c.credit_limit, c.outstanding, main.open_order_value(db, o), o.value, c.oldest_overdue_days)[0]
        assert passed == (o.current_step != "CREDIT_HOLD"), o.order_no


# Problems found in the Session 2 review
def test_saved_message_needs_a_real_move(client, db):  # 31
    assert "Saved:" not in client.get("/orders/SO-1060?saved=1").text
    do(db, "SO-1060", "confirm")
    assert "Saved: Order entry to Credit check. Order complete.<" in client.get("/orders/SO-1060?saved=1").text


@pytest.mark.parametrize("at, day, first", [
    (datetime(2026, 12, 25, 23, 26), "2026-12-25", "2026-12-26"),   # today, but after closing
    (datetime(2026, 12, 25, 18, 30), "2026-12-25", "2026-12-26"),
    (datetime(2026, 12, 25, 11, 0), "2026-12-27", "2026-12-25"),    # a Sunday
    (datetime(2026, 12, 27, 11, 0), "2026-12-27", "2026-12-28"),    # today is a Sunday
    (datetime(2026, 12, 26, 19, 0), "2026-12-27", "2026-12-28")])   # Saturday evening
def test_expected_date_must_be_a_working_day_that_is_not_over(monkeypatch, at, day, first):  # 32
    with new_db(at)() as db:
        visit = get(db, "SO-1053").steps[-1].id
        with pytest.raises(Refused):
            act(db, "SO-1053", visit, "set_date", "Planning", {"date": day}, at)
        db.rollback()
        monkeypatch.setattr(main, "now", lambda: at)
        main.app.dependency_overrides[main.get_db] = lambda: db
        page = TestClient(main.app, cookies={"role": "Planning"}).get("/orders/SO-1053").text
        main.app.dependency_overrides.clear()
        assert f'min="{first}"' in page
        assert do(db, "SO-1053", "set_date", "Planning", at=at, date=first) == "BACKORDER_WAIT"
        assert get(db, "SO-1053").steps[-1].due_at > at


def test_invisible_reasons_are_refused(db):  # 33
    for text in ("\u200b\u200b\u200b", "\x00", "\u2060 \ufeff", "...", "\u202e"):
        refused(db, "SO-1050", "release", reason=text)


@pytest.mark.parametrize("typed, saved", [("bad\x00byte", "bad byte"), ("line one\nline\ttwo", "line one line two"), ("pay\u202eed", "payed"),
                                          ("क्\u200dष paid", "क्\u200dष paid"), ("ok \U0001F44D", "ok \U0001F44D")])
def test_control_characters_are_not_saved(db, typed, saved):  # 33
    do(db, "SO-1050", "release", reason=typed)
    assert get(db, "SO-1050").steps[-2].result == f"Released: {saved}"


def test_a_long_result_has_no_length_limit(db):  # 34
    order = get(db, "SO-1057")
    for item in db.scalars(select(Item)):
        order.lines.append(OrderLine(item=item, qty=99999))
    db.commit()
    do(db, "SO-1057", "check_stock")
    assert len(get(db, "SO-1057").steps[-2].result) > 800
    assert isinstance(StepLog.__table__.c.result.type, Text) and isinstance(AuditLog.__table__.c.reason.type, Text)


def test_nothing_received_does_not_restart_the_clock(db):  # 35
    assert "still short" in refused(db, "SO-1046", "arrived", "Planning", received_3="0")
    line = get(db, "SO-1046").lines[-1]
    line.item.on_hand = line.item.reserved + line.qty  # stock became free in another way
    db.commit()
    assert do(db, "SO-1046", "arrived", "Planning", received_3="0") == "PICKING"


def test_a_form_with_the_same_field_twice_is_refused(client, db):  # 36 a
    client.cookies.set("role", "Manager")
    before, visit = everything(db), get(db, "SO-1056").steps[-1].id
    answer = client.post("/orders/SO-1056", content=f"visit={visit}&reason=x&action=release&action=reject")
    assert answer.status_code == 400 and everything(db) == before


def test_no_double_full_stop(client, db):  # 36 b
    do(db, "SO-1050", "release", reason="Paid in full.")
    do(db, "SO-1054", "cancel", reason="Not needed.")
    for number in ("SO-1050", "SO-1054"):
        page = client.get(f"/orders/{number}?saved=1").text
        assert ".." not in re.sub(r"<[^>]*>", "", page)
    assert "Paid in full." in client.get("/orders/SO-1050?saved=1").text


def test_role_change_keeps_the_filter(client):  # 36 c
    assert 'href="/start?back=/%3Fowner%3DWarehouse"' in client.get("/?owner=Warehouse&saved=1").text
    assert 'href="/start?back=/%3Fowner%3DCredit%2Bapprover%26late%3D1"' in client.get("/?owner=Credit%20approver&late=1").text
    assert 'href="/start?back=/orders/SO-1050"' in client.get("/orders/SO-1050?saved=1").text
    kept = client.post("/role", data={"role": "Sales", "back": "/?owner=Warehouse"}).headers["location"]
    assert kept == "/?owner=Warehouse&hello=1"
