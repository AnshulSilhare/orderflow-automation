"""Checks for Session 4: the reminder, the message to the Manager, the red strip, My work and the timed check with its token."""
import re
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.exc import OperationalError

from app import main, reminders
from app.models import Item, Notification, Order, OrderLine, StepLog
from app.reminders import ESCALATION, REMINDER, run_check
from app.timing import Clock, add_hours
from app.workflow import MANAGER, ROLES, STEPS
from test_session1 import AT, cards
from test_session2 import OWNER, SAMPLE, client, db, do, everything, file_db, get, make  # noqa: F401 (fixtures)
from test_session3 import at_once, site  # noqa: F401 (fixture)

TOKEN = "only-for-this-test"
RIGHT = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def one(db):
    """Only SO-1054 still needs the check: Picking with Warehouse, 8 hours, started Monday 9:30. Returns its open step."""
    db.execute(update(StepLog).values(reminded_at=AT, escalated_at=AT))
    log = get(db, "SO-1054").steps[-1]
    log.started_at, log.reminded_at, log.escalated_at = datetime(2026, 12, 28, 9, 30), None, None
    log.due_at = add_hours(log.started_at, 8)
    db.commit()
    return log


def sent(db):
    return [(n.type, n.to_role) for n in db.scalars(select(Notification).order_by(Notification.id))]


def numbers(page):
    """The orders on My work, from top to bottom."""
    return re.findall(r'<li>\s*<span class="sign.*?</svg></span>\s*<div><a href="/orders/(SO-\d+)"', page)


# When a message is sent
@pytest.mark.parametrize("hour, minute, second, expected", [
    (15, 29, 59, []), (15, 30, 0, [(REMINDER, "Warehouse")]), (17, 29, 59, [(REMINDER, "Warehouse")]),
    (17, 30, 0, [(REMINDER, "Warehouse"), (ESCALATION, MANAGER)])])
def test_reminder_at_75_and_manager_at_100_percent(db, one, hour, minute, second, expected):
    run_check(db, datetime(2026, 12, 28, hour, minute, second))
    assert sent(db) == expected


def test_one_reminder_and_one_escalation_over_the_whole_life(db, one):
    at, answers = one.started_at, []
    for _ in range(40):  # every half hour, for more than two working days
        at = add_hours(at, 0.5)
        answers.append(run_check(db, at))
    assert sent(db) == [(REMINDER, "Warehouse"), (ESCALATION, MANAGER)]
    assert sum(a["reminders"] for a in answers) == sum(a["escalations"] for a in answers) == 1
    assert (one.reminded_at, one.escalated_at) == (datetime(2026, 12, 28, 15, 30), datetime(2026, 12, 28, 17, 30))


def test_second_check_changes_nothing(db):
    assert run_check(db, AT) == {"reminders": 9, "escalations": 5}
    after = everything(db)
    assert run_check(db, AT) == run_check(db, AT + timedelta(seconds=1)) == {"reminders": 0, "escalations": 0}
    assert everything(db) == after


def test_the_messages_are_for_the_right_orders(db):
    run_check(db, AT)
    logs = [o.steps[-1] for o in db.scalars(select(Order).where(Order.current_step.in_(STEPS)))]
    got = {(n.order_id, n.type, n.to_role) for n in db.scalars(select(Notification))}
    assert got == {(s.order_id, REMINDER, OWNER[s.step]) for s in logs if Clock(s, AT).share >= 0.75} | {(s.order_id, ESCALATION, MANAGER) for s in logs if Clock(s, AT).late}
    assert all(s.reminded_at is None and s.escalated_at is None for s in db.scalars(select(StepLog).where(StepLog.finished_at.is_not(None))))


def test_checks_at_the_same_moment_send_once(file_db):
    def check():
        with file_db() as db:
            return run_check(db, AT)
    answers = at_once(*[check] * 6)
    assert sum(a["reminders"] for a in answers) == 9 and sum(a["escalations"] for a in answers) == 5
    with file_db() as db:
        rows = [(n.order_id, n.type) for n in db.scalars(select(Notification))]
        assert len(rows) == len(set(rows)) == 14


def test_nobody_is_reminded_about_a_step_that_was_just_finished(db, monkeypatch):
    """The step is finished after the check has read it and before it writes."""
    real = reminders.send_once

    def late(db, log, *rest):
        db.execute(update(StepLog).where(StepLog.id == log.id).values(finished_at=AT).execution_options(synchronize_session=False))
        return real(db, log, *rest)
    monkeypatch.setattr(reminders, "send_once", late)
    assert run_check(db, AT) == {"reminders": 0, "escalations": 0} and sent(db) == []


def test_saturday_evening_continues_on_monday(db, one):
    one.started_at = datetime(2026, 12, 26, 18, 0)  # a Saturday. Half an hour is left that day
    one.due_at = add_hours(one.started_at, 2)
    db.commit()
    assert one.due_at == datetime(2026, 12, 28, 11, 0)
    for quiet in (datetime(2026, 12, 26, 23, 0), datetime(2026, 12, 27, 12, 0), datetime(2026, 12, 28, 9, 30), datetime(2026, 12, 28, 10, 29, 59)):
        assert run_check(db, quiet) == {"reminders": 0, "escalations": 0}
    assert run_check(db, datetime(2026, 12, 28, 10, 30)) == {"reminders": 1, "escalations": 0}
    assert run_check(db, datetime(2026, 12, 28, 11, 0)) == {"reminders": 0, "escalations": 1}


# Board
@pytest.mark.parametrize("hours, there", [(15.99, False), (16, True)])
def test_red_at_the_top_from_200_percent(client, db, hours, there):
    log = get(db, "SO-1054").steps[-1]
    log.started_at = add_hours(AT, -hours)
    log.due_at = add_hours(log.started_at, 8)
    db.commit()
    page = client.get("/").text
    top = page[page.index('class="urgent"'):page.index('class="board"')]
    assert ("SO-1054" in top) == there and {"SO-1048", "SO-1049", "SO-1050", "SO-1055"} <= set(re.findall(r"SO-\d+", top))
    assert sum(len(v) for v in cards(page).values()) == 60, "they stay in their columns too"


def test_the_red_strip_follows_the_filter_and_goes_away(client):
    page = client.get("/?owner=Transport").text
    assert "Twice the time limit or more <span>1<" in page
    assert 'class="urgent"' not in client.get("/?owner=Accounts").text


def test_opening_a_page_runs_the_check(client, db):
    for url in ("/", "/my-work"):
        db.execute(update(StepLog).values(reminded_at=None, escalated_at=None))
        db.query(Notification).delete()
        db.commit()
        for _ in range(2):
            assert client.get(url).status_code == 200
        assert len(sent(db)) == 14


@pytest.mark.parametrize("problem", [RuntimeError("secret words"), OperationalError("secret words", {}, Exception("secret words"))])
def test_the_pages_open_when_the_check_fails(client, db, monkeypatch, caplog, problem):
    before, real = everything(db), reminders.send_once

    def broken(db, *rest):
        real(db, *rest)  # something is written first, so this also shows that nothing half done is kept
        raise problem
    monkeypatch.setattr(reminders, "send_once", broken)
    client.cookies.set("role", "Warehouse")
    for url, words in (("/", "SO-1048"), ("/my-work", "SO-1048")):
        page = client.get(url)
        assert page.status_code == 200 and words in page.text and "check did not work" in page.text and "secret words" not in page.text
    assert everything(db) == before and "check failed" in caplog.text and "secret words" not in caplog.text
    monkeypatch.setattr(reminders, "send_once", real)
    assert "check did not work" not in client.get("/").text and len(sent(db)) == 14


def test_the_pages_open_after_a_real_database_error(client, db, monkeypatch):
    """On Postgres a failed command blocks the whole transaction, so the page needs a new one."""
    monkeypatch.setattr(main, "run_check", lambda db, at: db.execute(select(1).select_from(text("no_such_table"))))
    assert client.get("/").status_code == client.get("/my-work").status_code == 200


# My work
@pytest.mark.parametrize("role", ROLES)
def test_my_work_shows_the_open_steps_of_the_role_most_urgent_first(client, db, role):
    clocks = {o.order_no: Clock(o.steps[-1], AT) for o in db.scalars(select(Order).where(Order.current_step.in_(STEPS)))}
    mine = {n: c for n, c in clocks.items() if (c.late if role == MANAGER else c.log.owner_role == role)}
    client.cookies.set("role", role)
    shown = numbers(client.get("/my-work").text)
    assert shown == sorted(mine, key=lambda n: (-mine[n].share, n)) and shown


def test_equally_urgent_orders_keep_their_places(client, db):
    """SO-1049 and SO-1055 have both used 2.25 times their limit. The database may return them in any order."""
    pairs = [(o, Clock(o.steps[-1], AT)) for o in db.scalars(select(Order).where(Order.order_no.in_(["SO-1049", "SO-1055"])))]
    assert pairs[0][1].share == pairs[1][1].share
    for some_order in (pairs, pairs[::-1]):
        assert [o.order_no for o, _ in sorted(some_order, key=main.most_urgent_first)] == ["SO-1049", "SO-1055"]


def test_my_work_without_a_role(client):
    page = client.get("/my-work").text
    assert "Choose your role" in page and not numbers(page)
    client.cookies.set("role", "Boss")
    assert not numbers(client.get("/my-work").text)


def test_each_role_sees_its_own_message(client):
    for role, there, missing in (("Warehouse", "Reminder 28 Dec, 15:00: Picking was due", "Escalated"), (MANAGER, "Escalated 28 Dec, 15:00: Picking was due", "Reminder 28")):
        client.cookies.set("role", role)
        page = client.get("/my-work").text
        assert there in page and missing not in page


def test_messages_of_a_finished_step_are_no_longer_work(client, db):
    client.get("/")
    old = get(db, "SO-1048").id
    assert {n.type for n in db.scalars(select(Notification).where(Notification.order_id == old))} == {REMINDER, ESCALATION}
    do(db, "SO-1048", "picked")
    for role in ROLES:
        client.cookies.set("role", role)
        page = client.get("/my-work").text
        assert ("SO-1048" in page) == (role == "Transport") and "Picking was due 28 Dec, 15:00" not in page
        row = page[page.index(">SO-1048<"):].split("</li>")[0] if role == "Transport" else ""
        assert "Reminder" not in row and "Escalated" not in row
    top = client.get("/").text
    assert "SO-1048" not in top[top.index('class="urgent"'):top.index('class="board"')]


def test_the_same_step_again_starts_without_the_old_message(client, db):
    """SO-1053 comes back to "set date". The reminder from the first time must not appear again."""
    order = get(db, "SO-1053")
    client.cookies.set("role", "Planning")
    assert "Backorder: set date is due" in client.get("/my-work").text
    do(db, "SO-1053", "set_date")
    for item in {line.item for line in get(db, "SO-1053").lines}:
        item.on_hand = item.reserved
    db.commit()
    first = get(db, "SO-1053").lines[0].item_id
    assert do(db, "SO-1053", "arrived", **{f"received_{first}": "1"}) == "BACKORDER_DATE"
    page = client.get("/my-work").text
    assert "SO-1053" in page and "Backorder: set date is due" not in page and order.steps[-1].reminded_at is None


def test_my_work_is_empty_when_nothing_is_open(client, db):
    for number in ("SO-1049", "SO-1051"):
        do(db, number, "cancel")
    client.cookies.set("role", "Transport")
    assert "Nothing to do now" in client.get("/my-work").text


def test_the_order_page_shows_when_the_messages_were_sent(client):
    client.get("/")
    page = client.get("/orders/SO-1048").text
    assert "Warehouse reminded 28 Dec, 15:00" in page and "Manager told 28 Dec, 15:00" in page


def test_unsafe_names_are_shown_safely_on_my_work(client, db):
    get(db, "SO-1048").customer.name = "<script>alert(1)</script>"
    db.commit()
    client.cookies.set("role", "Warehouse")
    page = client.get("/my-work").text
    assert "<script>alert(1)" not in page and "&lt;script&gt;alert(1)" in page


# Problem 40 of the Session 4 review
def test_the_reminder_shows_the_exact_percentage(db, one):  # 40 a
    """Computers store 0.76 * 3 / 3 as a little less than 0.76, so cutting it off gave 75%."""
    wrong = []
    for limit in range(1, 61):
        for percent in range(75, 100):
            if limit * 36 * percent % 1 == 0:
                one.reminded_at, one.due_at = None, add_hours(one.started_at, limit)
                clock = Clock(one, add_hours(one.started_at, limit * percent / 100))
                if reminders.percent(clock.share) != percent:
                    wrong.append((limit, percent))
    assert not wrong
    assert reminders.percent(0.9999) == 99, "never 100% before the limit"


def test_the_percentage_in_the_message(db, one):  # 40 a
    one.due_at = add_hours(one.started_at, 3)
    db.commit()
    run_check(db, add_hours(one.started_at, 3 * 0.76))
    assert "76% of the time is used" in db.scalar(select(Notification.text))


@pytest.mark.parametrize("seconds, words", [(-20, "under 1 min left"), (0, "due now"), (20, "under 1 min late"), (60, "1 min late")])
def test_exactly_at_the_limit_it_is_due_now(client, db, seconds, words):  # 40 b
    log = get(db, "SO-1054").steps[-1]
    log.started_at, log.due_at = add_hours(AT, -8 - seconds / 3600), add_hours(AT, -seconds / 3600)
    db.commit()
    client.cookies.set("role", "Warehouse")
    for page in (client.get("/my-work").text, client.get("/orders/SO-1054").text, client.get("/?owner=Warehouse").text):
        assert f">{words}</span>" in page
        assert seconds or "under 1 min late" not in page


def test_a_step_due_at_closing_time_is_due_now_all_night(db, one):  # 40 b
    one.due_at = datetime(2026, 12, 28, 18, 30)
    assert {Clock(one, at).text for at in (one.due_at, datetime(2026, 12, 28, 23, 0), datetime(2026, 12, 29, 9, 30))} == {"due now"}


def test_the_sentence_on_my_work_fits_the_number_of_orders(client, db):  # 40 c
    def sentence(role):
        client.cookies.set("role", role)
        page = client.get("/my-work").text
        return " ".join(re.search(r"<h1>My work</h1>\s*<p>(.*?)</p>", page, re.S)[1].split())
    assert sentence("Transport") == "Transport: 2 open steps, 1 past the time limit. The most urgent is first, compared with its time limit."
    do(db, "SO-1051", "cancel")
    assert sentence("Transport") == "Transport: 1 open step, 1 past the time limit."
    do(db, "SO-1049", "cancel")
    assert sentence("Transport") == "Transport has no open steps."
    for number in ("SO-1048", "SO-1050", "SO-1052"):
        do(db, number, "cancel")
    assert sentence(MANAGER) == "1 open order is past the time limit."
    do(db, "SO-1055", "cancel")
    assert sentence(MANAGER) == "No open order is past the time limit."


# The timed check
@pytest.mark.parametrize("setting", [None, "", "  ", TOKEN])
@pytest.mark.parametrize("header", [None, "", "Bearer", "Bearer ", "Bearer wrong", TOKEN, f"Basic {TOKEN}", f"Bearer {TOKEN}x", "Bearer \u00e9".encode("latin-1")])
def test_without_the_right_token_the_database_is_not_touched(site, monkeypatch, setting, header):
    monkeypatch.delenv("JOB_TOKEN", raising=False)
    if setting is not None:
        monkeypatch.setenv("JOB_TOKEN", setting)

    def used():
        raise AssertionError("the database was used")
    monkeypatch.setattr(main, "Session", used)
    answer = site(MANAGER).post("/jobs/check", headers={"Authorization": header} if header is not None else {})
    assert answer.status_code == 403 and TOKEN not in answer.text


def test_the_job_checks_once_with_the_right_token(site, file_db, monkeypatch):
    monkeypatch.setenv("JOB_TOKEN", f" {TOKEN}\n")  # a copied token often has a space or a new line at the end
    assert site().post("/jobs/check", headers=RIGHT).json() == {"reminders": 9, "escalations": 5}
    assert site().post("/jobs/check", headers=RIGHT).json() == {"reminders": 0, "escalations": 0}
    assert site().get("/jobs/check", headers=RIGHT).status_code == 405
    with file_db() as db:
        assert len(sent(db)) == 14


def test_the_job_and_visitors_at_once_send_once(site, file_db, monkeypatch):
    monkeypatch.setenv("JOB_TOKEN", TOKEN)
    pages = at_once(*[lambda: site().post("/jobs/check", headers=RIGHT)] * 2, *[lambda url=url: site("Warehouse").get(url) for url in ("/", "/", "/my-work", "/my-work")])
    assert [p.status_code for p in pages] == [200] * 6 and not any("check did not work" in p.text for p in pages)
    with file_db() as db:
        assert len(sent(db)) == 14


def test_the_job_turns_red_when_the_check_fails(site, monkeypatch):
    monkeypatch.setenv("JOB_TOKEN", TOKEN)

    def broken(db, at):
        raise OperationalError("x", {}, Exception())
    monkeypatch.setattr(main, "run_check", broken)
    assert site().post("/jobs/check", headers=RIGHT).status_code == 503


# Long text on Postgres, problem 34 of the Session 2 review
def test_a_very_long_reason_is_saved_and_shown_in_full(client, db):
    order = get(db, "SO-1057")
    for _ in range(3):
        for item in db.scalars(select(Item)).all():
            item.name = f"{item.name} {'x' * 40}"[:80]
            order.lines.append(OrderLine(item=item, qty=99999))
    db.commit()
    client.cookies.set("role", "Warehouse")
    assert client.post("/orders/SO-1057", data={"visit": order.steps[-1].id, "action": "check_stock"}).status_code == 303
    order = get(db, "SO-1057")
    assert len(order.steps[-2].result) > 1500 and order.steps[-2].result == order.history[-1].reason
    assert order.history[-1].reason in client.get("/orders/SO-1057").text
