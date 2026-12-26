"""Checks for Session 6: the sample reasons in the dummy data, and every number on the dashboard."""
import re
from collections import Counter
from datetime import datetime, timedelta

import pytest
from sqlalchemy import delete, select

from app import suggestions
from app.metrics import dashboard, dispatched_late, percent_text
from app.models import AuditLog, Note, Notification, Order, OrderLine, StepLog, Suggestion
from app.timing import Clock, add_hours
from app.workflow import NAMES, ROLES, STEPS
from test_session1 import AT, cards, new_db, planted
from test_session2 import client, db, do, everything, get, make  # noqa: F401 (fixtures)

NEW = dict(reason_code="CREDIT_LIMIT", confidence="high", evidence="limit")
FIVE = ["SO-1001", "SO-1005", "SO-1014", "SO-1016", "SO-1050"]


def text_of(html, part=""):
    """What a person reads, on the page or in one panel."""
    if part:
        html = re.search(rf'<section class="(?:panel|block)" id="{part}">.*?</section>', html, re.S)[0]
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


def add_reason(db, number, source, status, final=None, **more):
    order = get(db, number)
    row = Suggestion(order_id=order.id, step_log_id=order.steps[-1].id, source=source, status=status, final_reason=final, **{**NEW, **more})
    db.add(row)
    db.commit()


def no_reasons(db):
    db.execute(delete(Suggestion))
    db.commit()


def hms(text):
    """'6:08:24' -> hours"""
    h, m, s = map(int, text.split(":"))
    return pytest.approx(h + m / 60 + s / 3600, abs=1e-6)


# Sample reasons
def test_each_finished_planted_order_has_its_reason_as_sample_data(db):
    finished = {o.order_no for o in db.scalars(select(Order)) if o.current_step not in STEPS}
    rows = {s.order_id: s for s in db.scalars(select(Suggestion))}
    found = {o.order_no: rows[o.id] for o in db.scalars(select(Order)) if o.id in rows}
    assert {n: s.final_reason for n, s in found.items()} == {n: case for n, case in planted().items() if n in finished}
    assert len(rows) == len(db.scalars(select(Suggestion)).all()) == 24
    assert {(s.source, s.status, s.reviewed_by, s.reviewed_at) for s in rows.values()} == {("sample", "confirmed", None, None)}
    assert not db.scalars(select(AuditLog).where(AuditLog.action.like("Delay reason%"))).all()  # nobody decided them, so the history does not say so


@pytest.mark.parametrize("at", [AT, datetime(2026, 12, 27, 3), datetime(2026, 12, 28, 9, 30), datetime(2026, 12, 26, 23)])
def test_the_order_page_shows_sample_data_at_any_time_of_the_reset(at):
    with new_db(at)() as db:
        for o in db.scalars(select(Order)):
            case, shown = planted().get(o.order_no), suggestions.latest(db, suggestions.slow_step(o, at))
            assert (shown and shown.final_reason) == (case if o.current_step not in STEPS else None), o.order_no


def test_the_words_on_the_order_page(client):
    for role in ("", *ROLES):
        client.cookies.set("role", role)
        page = text_of(client.get("/orders/SO-1008").text, "reason")  # its slowest step is another one than the planted step
        assert page == "Delay reason For Backorder: set date. Sample data Sample data Stock short This reason came with the dummy order. No person and no AI decided it."
    assert "Sample data" not in client.get("/orders/SO-1050").text and "Sample data" not in client.get("/orders/SO-1001").text


def test_a_sample_reason_cannot_be_decided_again(client, db):
    order, before = get(db, "SO-1005"), everything(db)
    sample = db.scalar(select(Suggestion).where(Suggestion.order_id == order.id))
    client.cookies.set("role", "Manager")
    for log in order.steps:
        assert client.post("/orders/SO-1005/suggest", data={"visit": log.id}).status_code == 409
        for form in ({"action": "confirm"}, {"action": "change", "reason_code": "UNCLEAR"}):
            assert client.post("/orders/SO-1005/reason", data={"visit": log.id, "suggestion": sample.id, **form}).status_code in (400, 409)
    assert everything(db) == before


# The numbers, against the other pages
def test_totals_match_the_order_list(client, db):
    numbers, orders = dashboard(db, AT), db.scalars(select(Order)).all()
    board = client.get("/").text
    shown = cards(board)
    figures = re.findall(r"<b[^>]*>(\d+)</b>", board)[:2]
    assert [numbers["open"], numbers["late"]] == [int(n) for n in figures] == [15, 5]
    assert numbers["sent"] == len(shown["DISPATCHED"]) and numbers["on_time"] == board.count('hollow good">On time')
    assert numbers["sent"] - numbers["on_time"] == board.count("After promised date")
    clocks = [Clock(s, AT) for o in orders for s in o.steps]
    assert numbers["total"] == pytest.approx(sum(c.taken for c in clocks)) == pytest.approx(sum(row["hours"] for row in numbers["steps"]))
    assert numbers["delay"] == pytest.approx(sum(row["hours"] for row in numbers["owners"])) == pytest.approx(sum(-c.left for c in clocks if c.left < 0))
    assert sum(row["count"] for row in numbers["owners"]) == sum(c.left < 0 for c in clocks)
    assert sum(row["count"] for row in numbers["steps"]) == sum(bool(c.log.finished_at) for c in clocks)
    assert sum(row["count"] for row in numbers["reasons"]) == numbers["decided"] == numbers["sample"] == 24


def test_five_orders_worked_out_by_hand(db):
    """The working is written out in the notes of the project. No function of the app was used for it."""
    others = [o.id for o in db.scalars(select(Order)) if o.order_no not in FIVE]
    for table in (Suggestion, Note, Notification, OrderLine, AuditLog, StepLog):
        db.execute(delete(table).where(table.order_id.in_(others)))
    db.execute(delete(Order).where(Order.id.in_(others)))
    db.commit()
    db.expire_all()
    numbers = dashboard(db, AT)
    by_hand = {  # step: hours, completed steps, average
        "ORDER_ENTRY": ("4:30:00", 5, "0:54:00"), "CREDIT_CHECK": ("4:00:36", 5, None), "CREDIT_HOLD": ("17:08:24", 1, "6:08:24"),
        "STOCK_CHECK": ("3:10:12", 3, "1:03:24"), "BACKORDER_DATE": ("4:01:12", 1, "4:01:12"), "BACKORDER_WAIT": ("26:25:12", 1, "26:25:12"),
        "PICKING": ("24:42:00", 3, "8:14:00"), "STAGING": ("4:06:36", 3, "1:22:12")}
    for step, row in zip(STEPS, numbers["steps"]):
        hours, count, average = by_hand[step]
        assert (row["name"], row["hours"], row["count"]) == (NAMES[step], hms(hours), count), step
        assert average is None or row["average"] == hms(average), step
    assert numbers["total"] == hms("88:04:12") and numbers["delay"] == hms("18:59:24")
    assert [(r["name"], r["hours"], r["count"]) for r in numbers["owners"][:3]] == [("Warehouse", hms("9:49:48"), 1), ("Credit approver", hms("9:08:24"), 2), ("Planning", hms("0:01:12"), 1)]
    assert [percent_text(r["hours"], numbers["total"]) for r in numbers["steps"]] == ["5%", "5%", "19%", "4%", "5%", "30%", "28%", "5%"]
    assert (numbers["open"], numbers["late"], numbers["on_time"], numbers["sent"]) == (1, 1, 2, 3)
    assert {r["name"]: r["count"] for r in numbers["reasons"]} == {"Picking backlog": 1, "Credit limit": 1, "Stock short": 1}


# The rules of each number
def test_open_steps_count_in_the_share_but_not_in_the_average(db):
    before = {r["name"]: r for r in dashboard(db, AT)["steps"]}["Picking"]
    after = {r["name"]: r for r in dashboard(db, add_hours(AT, 2))["steps"]}["Picking"]
    waiting = sum(o.current_step == "PICKING" for o in db.scalars(select(Order)))
    assert after["hours"] == pytest.approx(before["hours"] + 2 * waiting) and waiting
    assert (after["average"], after["count"]) == (before["average"], before["count"])


def test_a_cancelled_step_is_not_completed_but_a_rejected_one_is(db):
    row = lambda name: {r["name"]: r for r in dashboard(db, AT)["steps"]}[name]
    picking, hold = row("Picking"), row("Credit hold")
    do(db, "SO-1048", "cancel")
    assert (row("Picking")["count"], row("Picking")["average"], row("Picking")["hours"]) == (picking["count"], picking["average"], picking["hours"])
    do(db, "SO-1050", "reject", reason="Cancelled: no payment")
    assert row("Credit hold")["count"] == hold["count"] + 1


def test_late_now_and_delay_hours_at_the_limit(db):
    """Due now is late, as on the board, but no hour is past the limit yet."""
    log = get(db, "SO-1054").steps[-1]
    late = lambda at: (dashboard(db, at)["late"], next(r["count"] for r in dashboard(db, at)["owners"] if r["name"] == "Warehouse"))
    before, steps = late(log.due_at - timedelta(minutes=1))
    assert late(log.due_at) == (before + 1, steps)
    assert late(log.due_at + timedelta(minutes=1)) == (before + 1, steps + 1)


@pytest.mark.parametrize("seconds, words", [
    (0, "Warehouse and Transport: 2 h each of 4 h."),
    (20, "Transport and Warehouse: 2 h each of 4 h."),  # the page shows minutes, so this looks the same
    (60, "Transport: 2 h 1 min of 4 h 1 min.")])
def test_the_headline_names_all_roles_with_the_most_delay(client, db, seconds, words):
    keep = {"SO-1048": 0, "SO-1049": seconds}  # open in Picking and in Staging
    for order in db.scalars(select(Order)):
        for log in order.steps:
            if order.order_no in keep and not log.finished_at:
                log.due_at = add_hours(AT, -2 - keep[order.order_no] / 3600)
                log.started_at = add_hours(log.due_at, -1)
            else:
                log.finished_at = log.due_at = log.started_at  # no time taken, so no delay
    db.commit()
    assert f"Most delay hours are with {words}" in text_of(client.get("/dashboard").text)


def test_on_time_means_on_the_promised_day_or_before(db):
    order = get(db, "SO-1001")
    sent = order.steps[-1].finished_at.date()
    on_time = []
    for day in (sent - timedelta(days=1), sent, sent + timedelta(days=1)):
        order.promised_date = day
        db.flush()
        on_time.append(dashboard(db, AT)["on_time"])
    assert on_time == [on_time[0], on_time[0] + 1, on_time[0] + 1] and not dispatched_late(order)


@pytest.mark.parametrize("source", ["ai", "rule"])
@pytest.mark.parametrize("status", ["pending", "replaced"])
def test_undecided_reasons_are_in_no_number(client, db, source, status):
    before = text_of(client.get("/dashboard").text)
    add_reason(db, "SO-1050", source, status)
    assert text_of(client.get("/dashboard").text) == before


def test_reasons_count_what_the_person_chose(client, db):
    add_reason(db, "SO-1050", "ai", "changed", "PAYMENT_OVERDUE")
    add_reason(db, "SO-1052", "rule", "confirmed", "CREDIT_LIMIT")
    rows = {r["name"]: (r["people"], r["sample"]) for r in dashboard(db, AT)["reasons"]}
    was = Counter(case for n, case in planted().items() if n <= "SO-1045")
    assert rows["Payment overdue"] == (1, was["PAYMENT_OVERDUE"]) and rows["Credit limit"] == (1, was["CREDIT_LIMIT"])
    page = client.get("/dashboard").text
    assert "Top delay reasons: Credit limit, Payment overdue and Stock short, 5 each of 26 (24 are sample data)." in text_of(page)
    panel = text_of(page, "reasons")
    assert "26 decided reasons" in panel and "Decided by a person: 2 Sample data: 24" in panel and "Payment overdue 5 of 26, 4 sample data" in panel


def test_each_reason_row_says_how_much_is_sample_data(client, db):
    """In words, because the colour of the bar is not enough. With sample data only, the line above the chart says it for all rows."""
    panel = lambda: text_of(client.get("/dashboard").text, "reasons")
    assert "Sample data: 24" in panel() and "sample data" not in panel()
    add_reason(db, "SO-1050", "ai", "confirmed", "UNCLEAR")
    add_reason(db, "SO-1052", "rule", "confirmed", "ORDER_ERROR")
    rows = {r["name"]: r for r in dashboard(db, AT)["reasons"]}
    assert rows["Stock short"]["people"] == 0 and rows["Unclear"]["sample"] == 0
    for name, row in rows.items():
        words = {row["count"]: ", all sample data", 0: ""}.get(row["sample"], f", {row['sample']} sample data")
        assert re.search(rf"{name} {row['count']} of 26{words}(?! ?,)", panel()), name
    assert panel().count("sample data") == sum(row["sample"] > 0 for row in rows.values())


def test_ai_agreement_counts_only_reviewed_ai_suggestions(client, db):
    page = lambda: text_of(client.get("/dashboard").text)
    assert "AI agreement No reviews yet" in page() and "Top delay reason: Stock short, 5 of 24, all sample data." in page()
    add_reason(db, "SO-1050", "rule", "confirmed", "CREDIT_LIMIT")
    add_reason(db, "SO-1050", "rule", "changed", "UNCLEAR")
    add_reason(db, "SO-1050", "ai", "pending")
    add_reason(db, "SO-1050", "ai", "replaced")
    assert "AI agreement No reviews yet" in page()
    add_reason(db, "SO-1052", "ai", "changed", "PAYMENT_OVERDUE")
    assert "AI agreement 0% 0 of 1 reviewed" in page()
    add_reason(db, "SO-1056", "ai", "confirmed", "CREDIT_LIMIT")
    add_reason(db, "SO-1055", "ai", "confirmed", "CREDIT_LIMIT")
    assert "AI agreement 67% 2 of 3 reviewed" in page()


def test_from_the_buttons_to_the_dashboard(client, db, monkeypatch):
    """A suggestion counts only after Confirm was pressed."""
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    client.cookies.set("role", "Manager")
    visit = get(db, "SO-1050").steps[-1].id
    client.post("/orders/SO-1050/suggest", data={"visit": visit})
    assert dashboard(db, AT)["decided"] == 24
    number = get(db, "SO-1050").suggestions[-1].id
    client.post("/orders/SO-1050/reason", data={"visit": visit, "suggestion": number, "action": "confirm"})
    db.expire_all()
    numbers = dashboard(db, AT)
    assert (numbers["decided"], numbers["sample"], numbers["reviewed"]) == (25, 24, 0)


def test_percent_never_rounds_to_all_or_none():
    texts = {(0, 9): "0%", (9, 9): "100%", (1, 400): "under 1%", (399, 400): "over 99%", (2, 3): "67%"}
    assert {pair: percent_text(*pair) for pair in texts} == texts


# The page
def test_the_page_says_the_count_beside_each_number(client):
    page = client.get("/dashboard").text
    text = text_of(page)
    assert re.search(r"Late now 5 of 15 open orders On-time dispatch \d+% \d+ of 43 dispatched AI agreement No reviews yet", text)
    heads, *steps = [[" ".join(re.sub(r"<[^>]+>", " ", cell).split()) for cell in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", row, re.S)]
                     for row in re.findall(r"<tr>.*?</tr>", page.split('id="steps"')[1].split("</table>")[0], re.S)]
    assert heads == ["Step", "Share", "Total time", "Average", "Completed"] and len(steps) == len(STEPS)
    for _, share, total, average, completed in steps:
        assert re.fullmatch(r"\d+%", share) and re.fullmatch(r"\d+ h( \d+ min)?", total) and re.fullmatch(r"[\dhmin ]+", average) and completed.isdigit()
    assert re.search(r"Share of all \d+ h", text) and 'href="/dashboard" aria-current="page"' in page and page.count("aria-current") == 1
    assert "aria-current" not in client.get("/my-work").text.split('href="/dashboard"')[1].split(">")[0]


def test_roles_only_and_no_promises(client, db):
    text = text_of(client.get("/dashboard").text).lower()
    assert not [o.customer.name for o in db.scalars(select(Order)) if o.customer.name.lower() in text] and "so-1" not in text
    assert not [words for words in ("saved", "improve", "faster", "none ", "nan") if words in text]


def test_the_page_opens_without_orders_or_reasons(client, db):
    no_reasons(db)
    text = text_of(client.get("/dashboard").text)
    assert "No decided reasons yet" in text and "0 decided reasons" in text and "Top delay reason:" not in text
    for table in (Note, Notification, OrderLine, AuditLog, StepLog, Order):
        db.execute(delete(table))
    db.commit()
    page = client.get("/dashboard")
    assert page.status_code == 200 and "None dispatched yet" in page.text and "No step went past its time limit" in page.text


def test_opening_the_dashboard_changes_nothing(client, db):
    before = everything(db)
    assert client.get("/dashboard").status_code == 200 and everything(db) == before
    assert not db.scalars(select(Notification)).all()
