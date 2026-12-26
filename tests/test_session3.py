"""Checks for Session 3: the Postgres address, Neon waking up, first start, resets, /health and text that Postgres refuses."""
import logging
import re
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from threading import Barrier

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

import databases
from app import database, demo, main
from app.models import AuditLog, Customer, DemoState, Item, Order, OrderLine, StepLog
from app.moves import Refused, act
from test_session1 import AT, picture
from test_session2 import FORM, SAMPLE, client, db, do, everything, file_db, fresh_db, get, make  # noqa: F401 (fixtures)

only_postgres = pytest.mark.skipif(not databases.POSTGRES, reason="needs Postgres")
TOMORROW = datetime(2026, 12, 29, 0, 0)
SECRETS = ("hidden-user", "hidden-pass", "hidden-host", "hidden-name")
ADDRESS = "postgresql://hidden-user:hidden-pass@hidden-host.invalid/hidden-name?sslmode=require"


def filled_at(make):
    with make() as db:
        return db.scalar(select(DemoState.filled_at))


def at_once(*jobs):
    """Runs the jobs at the same moment and returns their answers. An error in one of them fails the test."""
    ready = Barrier(len(jobs))

    def run(job):
        ready.wait()
        return job()
    with ThreadPoolExecutor(len(jobs)) as pool:
        return list(pool.map(run, jobs))


@pytest.fixture
def fills(monkeypatch):
    """Counts how often the dummy data is put in."""
    times, real = [], demo.seed
    monkeypatch.setattr(demo, "seed", lambda db, at: (times.append(at), real(db, at)))
    return times


@pytest.fixture
def site(file_db, monkeypatch):
    """The real app on a test database, with its own get_db, so the daily reset works as on the live site."""
    monkeypatch.setattr(main, "Session", file_db)
    monkeypatch.setattr(main, "now", lambda: AT)
    return lambda role="": TestClient(main.app, follow_redirects=False, cookies={"role": role})


# The address
@pytest.mark.parametrize("typed", ["postgresql://u:p@h/d?sslmode=require&channel_binding=require", "postgres://u:p@h/d", " postgresql://u:p@h/d\n"])
def test_postgres_address_uses_psycopg_3(typed):
    engine = database.connect(typed)
    assert engine.dialect.driver == "psycopg" and engine.url.host == "h" and engine.url.database == "d"


@pytest.mark.parametrize("nothing", [None, "", "  "])
def test_without_an_address_the_local_file_is_used(nothing):
    assert str(database.connect(nothing).url) == "sqlite:///orderflow.db"


@pytest.mark.parametrize("wrong", ["hidden-pass", "psql 'postgresql://hidden-user:hidden-pass@hidden-host/hidden-name'",
                                   "postgresql://hidden-user:hidden-pass:hidden-pass@hidden-host:hidden-pass/hidden-name", "mysql://hidden-user:hidden-pass@hidden-host/x"])
def test_an_unreadable_address_is_not_shown(wrong):
    with pytest.raises(ValueError, match="DATABASE_URL cannot be read") as error:
        database.connect(wrong)
    shown = "".join(traceback.format_exception(error.value, chain=True))
    assert error.value.__context__ is None and not any(s in shown.replace(repr(wrong), "") for s in SECRETS)


def test_a_failed_connection_does_not_show_the_address(monkeypatch):
    monkeypatch.setattr(database.time, "sleep", lambda seconds: None)
    with pytest.raises(OperationalError, match="Check the database and DATABASE_URL") as error:
        database.connect(ADDRESS).connect()
    shown = "".join(traceback.format_exception(error.value))
    assert not any(secret in shown for secret in SECRETS)


# Neon waking up
def failing(engine, monkeypatch, message, times):
    """The first `times` connections fail with this message. Returns the list of all tries."""
    tries, waits, real = [], [], engine.dialect.connect

    def connect(*args, **settings):
        tries.append(1)
        if len(tries) <= times:
            raise engine.dialect.dbapi.OperationalError(message)
        return real(*args, **settings)
    monkeypatch.setattr(engine.dialect, "connect", connect)
    monkeypatch.setattr(database.time, "sleep", waits.append)
    return tries, waits


@pytest.mark.parametrize("message, tries_made", [("server closed the connection", 3), ("password authentication failed for user hidden-user", 1)])
def test_it_tries_again_but_not_with_a_wrong_password(monkeypatch, message, tries_made):
    engine = database.connect(ADDRESS)
    tries, _ = failing(engine, monkeypatch, message, 99)
    with pytest.raises(OperationalError) as error:
        engine.connect()
    assert len(tries) == tries_made and "hidden-user" not in str(error.value)


@only_postgres
def test_a_sleeping_database_gets_time_to_wake_up(monkeypatch):
    engine = database.connect(databases.SERVER)
    tries, waits = failing(engine, monkeypatch, "the endpoint is starting", 2)
    with engine.connect() as db:
        assert db.scalar(text("SELECT 1")) == 1
    assert len(tries) == 3 and waits == [1, 3]
    engine.dispose()


@only_postgres
def test_connections_closed_by_the_database_are_replaced():
    engine = database.connect(databases.SERVER)
    with engine.connect() as db:
        old = db.scalar(text("SELECT pg_backend_pid()"))
    databases.on_server(f"SELECT pg_terminate_backend({old})")  # this is what the app sees when Neon goes to sleep
    with engine.connect() as db:
        assert db.scalar(text("SELECT pg_backend_pid()")) != old
    engine.dispose()


def test_a_page_says_so_when_the_database_is_away(monkeypatch, caplog):
    monkeypatch.setattr(database.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(main, "Session", sessionmaker(database.connect(ADDRESS)))
    with caplog.at_level(logging.DEBUG):
        answer = TestClient(main.app, cookies={"role": ""}).get("/")
    assert answer.status_code == 503 and "not answering" in answer.text and "Database error: OperationalError" in caplog.text
    assert not any(secret in answer.text + caplog.text for secret in SECRETS)


@only_postgres
def test_this_is_postgres_16():
    assert databases.on_server("SHOW server_version").startswith("16")


# First start
def test_an_empty_database_is_filled_and_a_filled_one_is_left_alone(tmp_path, fills):
    make = sessionmaker(databases.for_many(tmp_path))
    with make() as db:
        demo.set_up(db, AT)
    assert len(picture(make)) == 60 and filled_at(make) == AT
    with make() as db:
        do(db, "SO-1060", "confirm")
        before = everything(db)
        demo.set_up(db, TOMORROW)
        assert everything(db) == before and len(fills) == 1
    make.kw["bind"].dispose()


def test_a_database_from_session_2_is_kept_until_the_first_visit(db, fills):
    db.delete(db.get(DemoState, 1))
    db.commit()
    demo.set_up(db, AT)
    assert not fills and db.scalar(select(DemoState.filled_at)) == datetime(2000, 1, 1)
    demo.new_day(db, AT)
    assert fills == [AT]


@only_postgres
def test_two_starts_at_once_fill_it_once(tmp_path, fills):
    make = sessionmaker(databases.for_many(tmp_path))

    def start():
        with make() as db:
            demo.set_up(db, AT)
    at_once(start, start, start)
    assert len(fills) == 1 and len(picture(make)) == 60


# Reset on a new day
def test_reset_only_on_a_new_day(make, db, fills):
    fresh = picture(make)
    do(db, "SO-1060", "confirm")
    demo.new_day(db, datetime(2026, 12, 28, 23, 59, 59))
    assert not fills and picture(make) != fresh
    demo.new_day(db, TOMORROW)
    demo.new_day(db, TOMORROW + timedelta(hours=20))
    assert fills == [TOMORROW] and filled_at(make) == TOMORROW
    assert [(o[0], o[1], o[2], o[3]) for o in picture(make)] == [(o[0], o[1], o[2], o[3]) for o in fresh]


def test_two_first_visits_at_once_reset_once(site, file_db, monkeypatch, fills):
    with file_db() as db:
        do(db, "SO-1060", "confirm")
    monkeypatch.setattr(main, "now", lambda: TOMORROW)
    pages = at_once(*[lambda url=url: site().get(url) for url in ("/", "/", "/orders/SO-1060", "/?late=1")])
    assert [p.status_code for p in pages] == [200] * 4 and fills == [TOMORROW]
    assert "Finish the step: Order entry" in pages[2].text, "everyone sees the new data"
    assert len(picture(file_db)) == 60 and filled_at(file_db) == TOMORROW


def test_a_failed_reset_changes_nothing(db, monkeypatch):
    before = everything(db)

    def broken(session, at):
        raise RuntimeError
    monkeypatch.setattr(demo, "seed", broken)
    with pytest.raises(RuntimeError):
        demo.new_day(db, TOMORROW)
    db.rollback()
    assert everything(db) == before


# Reset button
def test_only_the_manager_sees_and_uses_the_button(site, file_db, fills):
    site().get("/")  # the first visit sends the reminders
    with file_db() as db:
        before = everything(db)
    for role in ("", "Sales", "Transport"):
        assert "Reset demo data" not in site(role).get("/").text
        answer = site(role).post("/reset")
        assert answer.status_code == 403 and "Only the Manager" in answer.text
    assert site("Manager").get("/reset").status_code == 405
    with file_db() as db:
        assert everything(db) == before and not fills
    assert "Reset demo data" in site("Manager").get("/").text


def test_the_button_brings_the_same_data_back(site, file_db, monkeypatch):
    fresh = picture(file_db)
    with file_db() as db:
        do(db, "SO-1060", "confirm")
        do(db, "SO-1051", "dispatch")
        visit = get(db, "SO-1054").steps[-1].id
    monkeypatch.setattr(main, "now", lambda: AT + timedelta(seconds=30))
    answer = site("Manager").post("/reset")
    assert answer.status_code == 303 and answer.headers["location"] == "/?reset=1"
    page = site("Manager").get("/?reset=1").text
    assert "reset at 15:00. All 60 orders" in page and 'href="/start?back=/"' in page
    assert [o[:4] for o in picture(file_db)] == [o[:4] for o in fresh]
    with file_db() as db:
        assert [i.id for i in db.scalars(select(Item)) if i.reserved < 0 or i.reserved > i.on_hand] == []
    old = site("Manager").post("/orders/SO-1054", data={"visit": visit, "action": "picked"})
    assert old.status_code == 400 and "the demo data was reset" in old.text, "a button from before the reset does nothing"


def test_the_message_needs_a_real_reset(site, monkeypatch):
    monkeypatch.setattr(main, "now", lambda: AT + timedelta(minutes=6))
    assert "was reset at" not in site().get("/?reset=1").text


def test_a_double_click_resets_once(file_db, fills):
    def press():
        with file_db() as db:
            return demo.reset_now(db, AT + timedelta(minutes=1))
    assert sorted(at_once(press, press)) == [False, True] and len(fills) == 1
    assert len(picture(file_db)) == 60


def test_moves_and_a_reset_at_once_do_not_break_the_data(file_db):
    for turn in range(1, 6):
        with file_db() as db:
            moves = [(SAMPLE[step], get(db, SAMPLE[step]).steps[-1].id, action) for step, action in
                     (("STAGING", "dispatch"), ("PICKING", "cancel"), ("STOCK_CHECK", "check_stock"), ("BACKORDER_WAIT", "arrived"))]

        def move(number, visit, action):
            with file_db() as db:
                try:
                    act(db, number, visit, action, "Manager", FORM.get(action, {}), AT)
                except Refused:
                    pass

        def reset():
            with file_db() as db:
                return demo.reset_now(db, AT + timedelta(minutes=turn))
        assert at_once(reset, *[lambda m=m: move(*m) for m in moves])[0] is True
        with file_db() as db:
            assert db.scalar(select(func.count()).select_from(Order)) == 60 and db.scalar(select(func.count()).select_from(Customer)) == 12
            for order in db.scalars(select(Order)):
                assert (order.steps[-1].finished_at is None) == (order.current_step in SAMPLE), order.order_no
            assert all(0 <= i.reserved <= i.on_hand for i in db.scalars(select(Item)))


@only_postgres
def test_a_page_never_mixes_old_and_new_rows(file_db):
    with file_db() as reader, file_db() as other:
        main.one_moment(reader)
        first = {o.id for o in reader.scalars(select(Order))}
        assert demo.reset_now(other, AT + timedelta(minutes=1))
        assert {s.order_id for s in reader.scalars(select(StepLog))} == first


# Health
def test_health_does_not_wake_the_database(monkeypatch):
    def used():
        raise AssertionError("the database was used")
    monkeypatch.setattr(main, "Session", used)
    answer = TestClient(main.app).get("/health")
    assert answer.status_code == 200 and answer.json() == {"status": "ok"}


# Text that Postgres refuses and SQLite does not
def test_nul_in_the_web_address(client, db):
    client.get("/")  # the first visit sends the reminders
    before = everything(db)
    client.cookies.set("role", "Manager")
    visit = get(db, "SO-1060").steps[-1].id
    for number in ("%00", "SO-1060%00", "%00SO-1060", "SO-%001060", "SO-1060%0A"):
        assert client.get(f"/orders/{number}").status_code == 404
        assert client.post(f"/orders/{number}", data={"visit": visit, "action": "confirm"}).status_code == 404
    assert client.get("/?owner=%00").status_code == 200
    assert client.post("/orders/SO-1060", content=f"visit={visit}%00&action=confirm").status_code == 400
    assert client.post("/orders/SO-1060", content=f"visit={visit}&action=confirm%00").status_code == 400
    assert everything(db) == before


def test_long_backorder_text_on_the_real_page(client, db):
    order = get(db, "SO-1057")
    for item in db.scalars(select(Item)):
        order.lines.append(OrderLine(item=item, qty=99999))
    db.commit()
    client.cookies.set("role", "Warehouse")
    answer = client.post("/orders/SO-1057", data={"visit": order.steps[-1].id, "action": "check_stock"})
    assert answer.status_code == 303
    saved = db.scalar(select(AuditLog.reason).where(AuditLog.new == "BACKORDER_DATE").order_by(AuditLog.id.desc()).limit(1))
    assert len(saved) > 800 and saved.count("needs") == 20 and saved in client.get("/orders/SO-1057?saved=1").text


# Problem found in the Session 3 review
@pytest.mark.parametrize("role", ["", "Sales"])
def test_role_change_after_a_refused_reset_opens_a_page(site, role):  # 37
    browser = site(role)
    back = re.search(r'href="/start\?back=([^"]*)"', browser.post("/reset").text)[1]
    answer = browser.post("/role", data={"role": "Manager", "back": back}, follow_redirects=True)
    assert back == "/" and answer.status_code == 200 and "<h1>My work</h1>" in answer.text
