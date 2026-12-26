"""Checks for Session 8: the points of the test list that were not tested on the real pages yet, and the planted problems.

The planted problems are compared with what a visitor reads on the pages. The sample reasons do not count here:
they are copied from data/planted.csv, so finding them again would prove nothing. The results are in docs/test_results.md.
"""
import re
from collections import Counter
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app import main
from app.ai_reason import by_keywords
from app.models import Base, Customer, DemoState, Item, Order, StepLimit, StepLog
from app.timing import hours_between
from app.workflow import DISPATCHED, NAMES, STEPS
from test_session1 import AT, cards, new_db, planted
from test_session2 import client, click, db, do, everything, file_db, get, make  # noqa: F401 (fixtures)
from test_session3 import site  # noqa: F401 (fixture)
from test_session5 import no_real_ai  # noqa: F401 (works for every test here: Google is never called)

SIDE_STEPS = {"Credit hold", "Backorder: set date", "Backorder: wait for stock"}
STEP_OF = {"CREDIT_LIMIT": "Credit hold", "PAYMENT_OVERDUE": "Credit hold", "STOCK_SHORT": "Backorder: set date", "PICKING_BACKLOG": "Picking",
           "VEHICLE_NOT_AVAILABLE": "Staging and vehicle", "CUSTOMER_REQUEST": "Staging and vehicle", "ORDER_ERROR": "Order entry"}
RULE_WORDS = {"CREDIT_LIMIT": "over the limit", "PAYMENT_OVERDUE": "an old bill is unpaid", "STOCK_SHORT": "Backorder: "}


# Points 1 to 4 and 6 of the list, with the real button
@pytest.mark.parametrize("room, days, goes_to", [(1, 0, "STOCK_CHECK"), (0, 0, "STOCK_CHECK"), (-1, 0, "CREDIT_HOLD"), (0, 15, "STOCK_CHECK"), (0, 16, "CREDIT_HOLD")])
def test_the_credit_button_at_the_exact_limits(client, db, room, days, goes_to):
    """`room` is what is left of the credit limit after this order, in rupees."""
    order = get(db, "SO-1059")
    order.customer = Customer(code="T1", name="Test customer", credit_limit=1000 + order.value + room, outstanding=1000, oldest_overdue_days=days)
    db.commit()
    assert click(client, db, "SO-1059", "Accounts", "check_credit") == goes_to


def test_short_stock_stays_until_a_date_is_entered(client, db):
    client.cookies.set("role", "Planning")
    visit, before = get(db, "SO-1053").steps[-1].id, everything(db)
    for form in ({}, {"date": ""}, {"date": "soon"}):
        assert client.post("/orders/SO-1053", data={"visit": visit, "action": "set_date", **form}).status_code == 400
    for skip in ("arrived", "picked", "dispatch", "check_stock"):
        assert client.post("/orders/SO-1053", data={"visit": visit, "action": skip, "date": "2026-12-30"}).status_code == 400
    assert everything(db) == before
    assert click(client, db, "SO-1053", "Planning", "set_date", date="2026-12-30") == "BACKORDER_WAIT"


# Point 10, for a moment inside a normal night. Without the 18:30 end, the other tests of working hours still passed
def test_the_clock_stands_still_on_a_weekday_night():
    start = datetime(2026, 12, 28, 18, 0)  # Monday, half an hour before closing
    for at in (datetime(2026, 12, 28, 18, 30), datetime(2026, 12, 28, 23, 0), datetime(2026, 12, 29, 4, 0), datetime(2026, 12, 29, 9, 30)):
        assert hours_between(start, at) == 0.5
    assert hours_between(start, datetime(2026, 12, 29, 10, 0)) == 1


# Point 16: everything, not only the orders
def all_rows(make):
    """Every value of every table. The id numbers may go on after a reset, so each one is replaced by its place in its table."""
    with make() as db:
        tables = {t.name: [dict(row) for row in db.execute(select(t).order_by(*t.primary_key)).mappings()] for t in Base.metadata.sorted_tables}
    place = {name: {row["id"]: i for i, row in enumerate(rows)} for name, rows in tables.items() if rows and "id" in rows[0]}
    for table in Base.metadata.sorted_tables:
        for row in tables[table.name]:
            for column in table.columns:
                target = next((key.column.table.name for key in column.foreign_keys), table.name if column.name == "id" else None)
                if target and row[column.name] is not None:
                    row[column.name] = place[target][row[column.name]]
    return tables


def test_a_reset_brings_back_every_value_in_every_table(site, file_db):
    fresh = all_rows(file_db)
    page = site("Manager")
    page.get("/")  # sends the reminders
    with file_db() as db:
        visit = lambda number: get(db, number).steps[-1].id
        for number, path, form in (("SO-1054", "/note", {"text": "Two pickers absent"}), ("SO-1048", "/suggest", {}), ("SO-1060", "", {"action": "confirm"}),
                                   ("SO-1051", "", {"action": "dispatch"}), ("SO-1055", "", {"action": "cancel", "reason": "test"}),
                                   ("SO-1046", "", {"action": "arrived", f"received_{get(db, 'SO-1046').lines[-1].item_id}": "35"})):
            assert page.post(f"/orders/{number}{path}", data={"visit": visit(number), **form}).status_code == 303, number
        get(db, "SO-1050").customer.credit_limit = 1
        db.get(StepLimit, "PICKING").limit_hours = 99
        db.get(DemoState, 1).filled_at = AT - timedelta(hours=1)  # so the reset is at the same moment as the first filling, and the times can be compared
        db.commit()
    changed = all_rows(file_db)
    assert {name for name in fresh if changed[name] != fresh[name]} == set(fresh) - {"order_lines"}, "every other table was changed"
    assert page.post("/reset").status_code == 303
    assert all_rows(file_db) == fresh


# The planted problems
def hours_counted(start, end):
    """Working hours day by day, without the functions of the app."""
    total, day = timedelta(), start.date()
    while day <= end.date():
        opens = datetime(day.year, day.month, day.day, 9, 30)
        if day.weekday() < 6:
            total += max(timedelta(), min(end, opens + timedelta(hours=9)) - max(start, opens))
        day += timedelta(days=1)
    return total


def really_late(order, at):
    """Names of the steps that took longer than the limit, worked out from the saved times only."""
    late = set()
    for log in order.steps:
        end, limit = log.finished_at or at, STEPS[log.step][2]
        last = datetime.combine(order.expected_stock_date, datetime.min.time()) + timedelta(hours=18, minutes=30) if limit is None else None
        if end > last if limit is None else hours_counted(log.started_at, end) > timedelta(hours=limit):
            late.add(NAMES[log.step])
    return late


def read_page(client, number):
    """What "Time in each step" says: {step: (marked as late, result)}"""
    steps = re.search(r'<ol class="timeline">(.*?)</ol>', client.get(f"/orders/{number}").text, re.S)[1]
    return {re.search(r"<b>(.*?)</b>", row)[1]: ('class="st act"' in row, re.search(r'<p class="muted">(.*?)</p>', row, re.S)[1])
            for row in re.findall(r"<li.*?</li>", steps, re.S) if 'class="ahead"' not in row}


@pytest.fixture(params=[AT, datetime(2026, 12, 27, 3), datetime(2026, 12, 26, 18, 30), datetime(2027, 1, 11, 9, 30)], ids=["Monday 15:00", "Sunday night", "Saturday closing", "January"])
def shown(request, monkeypatch):
    """The dummy data at different moments of a reset: (orders, what each order page shows, the client, the moment)."""
    at, new = request.param, new_db(request.param)

    def test_db():
        with new() as session:
            yield session
    monkeypatch.setattr(main, "now", lambda: at)
    main.app.dependency_overrides[main.get_db] = test_db
    looking = TestClient(main.app, cookies={"role": ""})
    with new() as db:
        orders = db.scalars(select(Order).order_by(Order.order_no)).all()
        yield orders, {o.order_no: read_page(looking, o.order_no) for o in orders}, looking, at
    main.app.dependency_overrides.clear()


def test_planted_problems_against_the_pages(shown):
    """The result in the report: 33 of 33 found, 0 of 27 wrong. 26 by the time limit, the other 7 only as a credit hold or backorder."""
    orders, page, _, _ = shown
    late = {n for n, steps in page.items() if any(is_late for is_late, _ in steps.values())}
    aside = {n for n, steps in page.items() if SIDE_STEPS & set(steps)}
    assert late | aside == set(planted()), "all 33 planted problems, and none of the 27 other orders"
    assert len(planted()) == 33 and len(orders) == 60
    assert len(late) == 26 and set(planted()) - late == {"SO-1008", "SO-1024", "SO-1042", "SO-1046", "SO-1047", "SO-1053", "SO-1056"}
    for number, case in planted().items():
        steps = page[number]
        assert STEP_OF[case] in steps and {name for name, (is_late, _) in steps.items() if is_late} <= {STEP_OF[case]}, f"{number}: the problem is at the right step"


def test_the_rules_name_the_reason_of_19_planted_problems(shown):
    """Credit and stock are named by a rule. For the other 14 the page shows only which step was slow, and the reason has to come from the notes."""
    _, page, _, _ = shown
    named = {}
    for number, steps in page.items():
        words = " ".join(result for _, result in steps.values())
        named |= {number: case for case, sign in RULE_WORDS.items() if sign in words}
    assert named == {n: case for n, case in planted().items() if case in RULE_WORDS} and len(named) == 19


def test_late_orders_against_the_board_and_the_dashboard(shown):
    orders, page, looking, at = shown
    truth = {o.order_no: really_late(o, at) for o in orders}
    assert {n: {name for name, (is_late, _) in steps.items() if is_late} for n, steps in page.items()} == truth
    now_late = {o.order_no for o in orders if o.current_step in STEPS and NAMES[o.current_step] in truth[o.order_no]}
    listed = {n for numbers in cards(looking.get("/?late=1").text).values() for n in numbers}
    assert listed == now_late == {"SO-1048", "SO-1049", "SO-1050", "SO-1052", "SO-1055"}
    assert len(now_late) == 5 and sum(o.order_no in planted() for o in orders if o.current_step in STEPS) == 9, "4 open problems are not late yet"
    sent_late = {o.order_no for o in orders if o.current_step == DISPATCHED and o.steps[-1].finished_at.date() > o.promised_date}
    board = looking.get("/").text
    assert set(re.findall(r'href="/orders/(SO-\d+)"><b>[^<]*</b>(?:(?!</a>).)*After promised date', board, re.S)) == sent_late
    assert sent_late <= set(planted()) and len(sent_late) in (7, 8)  # it depends on where the Sundays are


def test_the_rules_decide_the_same_for_open_orders_again(db):
    """The past of the dummy orders is written by data/seed.py. Here the open ones go back and the rules decide again: 3 on hold, 3 short, 7 pass."""
    def back_to(order, step):
        for item_id, need in Counter({line.item_id: line.qty for line in order.lines}).items():
            if order.current_step in ("PICKING", "STAGING"):
                db.get(Item, item_id).reserved -= need
        order.steps.append(StepLog(step=step, owner_role=STEPS[step][1], started_at=AT, due_at=AT))
        order.current_step = step
        db.commit()
    came_to = {}
    for number in [o.order_no for o in db.scalars(select(Order).order_by(Order.id)) if o.current_step in STEPS and o.current_step != "ORDER_ENTRY"]:
        order = get(db, number)
        if order.current_step != "CREDIT_CHECK":
            back_to(order, "CREDIT_CHECK")
        came_to[number] = do(db, number, "check_credit")
        if came_to[number] == "STOCK_CHECK":
            came_to[number] = do(db, number, "check_stock")
    assert {n for n, step in came_to.items() if step == "CREDIT_HOLD"} == {"SO-1050", "SO-1052", "SO-1056"}
    assert {n for n, step in came_to.items() if step == "BACKORDER_DATE"} == {"SO-1046", "SO-1047", "SO-1053"}
    assert sum(step == "PICKING" for step in came_to.values()) == len(came_to) - 6 == 7


def test_keywords_on_the_planted_notes(db):
    """31 of 33. "One line short, customer wants the full order together." has no keyword. These notes were known when the keywords were written."""
    found = {o.order_no: by_keywords([note.text for note in o.notes]).reason_code for o in db.scalars(select(Order)) if o.notes}
    assert set(found) == set(planted())
    assert {n: code for n, code in found.items() if code != planted()[n]} == {"SO-1008": "UNCLEAR", "SO-1053": "UNCLEAR"}


# Found while the pictures for the README were made: a second reset within 5 seconds does nothing, but the page said that all orders are back
def test_a_reset_that_did_nothing_does_not_say_all_orders_are_back(site, file_db):
    """The seed was at AT and the clock of the test stands still, so this press counts as the second click of a double click."""
    with file_db() as db:
        do(db, "SO-1060", "confirm")
    page = site("Manager")
    answer = page.post("/reset")
    assert answer.status_code == 303
    text = page.get(answer.headers["location"]).text
    with file_db() as db:
        assert get(db, "SO-1060").current_step == "CREDIT_CHECK"
    assert "back at the start" not in text and "already reset at 15:00" in text and "Changes made after that are still there" in text


# Problems found in the final review
@pytest.mark.parametrize("back, opens", [("/reset", "/my-work"), ("/reset?x=1", "/my-work"), ("/reset/", "/my-work"), ("/role", "/my-work"), ("/jobs/check", "/my-work"),
                                         ("/orders/SO-1060/note", "/orders/SO-1060"), ("/orders/SO-1060/suggest?x=1", "/orders/SO-1060"), ("/orders/SO-1060/reason", "/orders/SO-1060")])
def test_a_role_change_never_opens_the_address_of_a_button(client, back, opens):  # 58
    answer = client.post("/role", data={"role": "Sales", "back": back})
    assert answer.headers["location"] == f"{opens}?hello=1"
    assert client.get(answer.headers["location"]).status_code == 200


@pytest.mark.parametrize("button", ["note", "suggest", "reason"])
def test_role_change_after_a_refused_button_returns_to_the_order(client, button):  # 58, the way a visitor meets it
    client.cookies.set("role", "Sales")
    refused = client.post(f"/orders/SO-1060/{button}", data={"visit": "0"})
    back = re.search(r'href="/start\?back=([^"]*)"', refused.text)[1]
    assert refused.status_code == 400 and back == "/orders/SO-1060"


def test_note_added_is_not_shown_on_an_order_without_notes(client, db):  # 59
    assert not get(db, "SO-1060").notes and "Your note is added" not in client.get("/orders/SO-1060?done=note").text
    client.cookies.set("role", "Sales")
    answer = client.post("/orders/SO-1060/note", data={"visit": get(db, "SO-1060").steps[-1].id, "text": "Customer called"})
    assert "Your note is added" in client.get(answer.headers["location"]).text
