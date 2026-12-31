"""Checks for the order page after the test with a friend: what to do on the left, the details on the right."""
import html
import re
from datetime import timedelta

import pytest
from sqlalchemy import select

from app import main, sop
from app.models import Order
from app.timing import add_hours
from app.workflow import MANAGER, NAMES, ROLES, STEPS
from test_session1 import AT
from test_session2 import SAMPLE, client, db, do, get, make  # noqa: F401 (fixtures)


@pytest.fixture(autouse=True)
def no_key(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_MODEL", raising=False)


def opened(client, number, role=MANAGER):
    client.cookies.set("role", role)
    return client.get(f"/orders/{number}").text


def titles(page):
    return re.findall(r"<h3>(.*?)</h3>", page.split('id="next"')[1])


@pytest.mark.parametrize("step, number", SAMPLE.items())
def test_the_steps_are_numbered_without_a_gap(client, db, step, number):
    for hours in (0, 100):
        main.now = lambda: AT + timedelta(hours=hours)  # the fixture of client puts the real clock back
        page = opened(client, number)
        found = titles(page)
        late = "h late" in page.split('id="now"')[1].split("</section>")[0] or "min late" in page.split('id="now"')[1].split("</section>")[0]
        assert [title.split(".")[0] for title in found] == [str(i + 1) for i in range(len(found))]
        assert found[0] == "1. Read the notes" and found[-1].startswith(f"{len(found)}. Finish the step: ")
        assert (len(found) == 3) == late and ("2. Why is it late?" in found) == late
        if hours:
            assert late


@pytest.mark.parametrize("step, number", SAMPLE.items())
def test_credit_comes_first_only_for_the_credit_steps(client, step, number):
    page = opened(client, number)
    credit_first = page.index('id="credit"') < page.index('id="items"')
    assert credit_first == (step in ("CREDIT_CHECK", "CREDIT_HOLD"))
    brief = page.split('<div class="brief">')[1].split("</div>")[0]
    assert (brief.index("Credit:") < brief.index("Items:")) == credit_first, "the short summary has the same order"


@pytest.mark.parametrize("number", SAMPLE.values())
def test_the_information_comes_before_the_actions(client, number):
    page = opened(client, number)
    assert page.index('class="brief"') < page.index('id="items"') < page.index('id="next"') < page.index('id="notes"') < page.index('id="finish"')


def test_long_parts_open_with_a_toggle_and_are_closed_at_first(client):
    page = opened(client, "SO-1048")
    closed = re.findall(r"<details(?! open)[^>]*><summary[^>]*>(.*?)</summary>", page)
    assert closed == ["All steps", "Add a note", "Cancel this order", "Time in each step", "History"]
    assert re.findall(r"<details open><summary>(.*?)</summary>", page) == ["All details"]


def test_each_text_box_says_what_it_is_for(client):
    for number in SAMPLE.values():
        page = opened(client, number)
        boxes = re.findall(r'<(?:input|textarea)[^>]*(?:name="reason"|name="text"|type="date"|type="number")[^>]*>', page)
        assert len(boxes) >= 2
        for box in boxes:
            help_id = re.search(r'aria-describedby="([^" ]+)', box)[1]
            assert re.search(rf'id="{help_id}">[^<]{{15,}}</p>', page), box
    page = opened(client, "SO-1050")
    assert "Information for others who work on this order." in page and "Why you release or reject. It is saved in History." in page


def test_a_finished_order_has_nothing_to_do(client, db):
    for number, late in (("SO-1008", True), ("SO-1001", False)):
        page = opened(client, number)
        assert "What to do" not in page and "Finish the step" not in page and "Add a note" not in page and "Notes" in titles(page)
        assert ("Delay reason" in titles(page)) == late


def test_without_a_role_the_page_can_only_be_read(client):
    page = opened(client, "SO-1050", "")
    assert "Continue as Credit approver</button>" in page and "Add a note" not in page and 'name="reason"' not in page
    assert all(opened(client, "SO-1050", role).count('id="finish"') == 1 for role in ROLES)


# The role comes first, and each click gets an answer
@pytest.fixture
def new_visitor(client):
    client.cookies.clear()
    return client


@pytest.mark.parametrize("address", ["/", "/my-work", "/dashboard", "/process", "/process/sales", "/orders/SO-1050", "/?owner=Warehouse&late=1"])
def test_a_new_visitor_chooses_a_role_before_any_content(new_visitor, address):
    answer = new_visitor.get(address)
    assert answer.status_code == 303 and "SO-10" not in answer.text and answer.headers["location"].startswith("/start?back=")
    page = new_visitor.get(answer.headers["location"]).text
    assert "<h1>Who are you today?</h1>" in page and 'class="page" href' not in page, "no menu yet"
    back = html.unescape(re.search(r'name="back" value="([^"]*)"', page)[1])
    assert back == address
    assert new_visitor.post("/role", data={"role": "", "back": back}).headers["location"].split("hello=1")[0].rstrip("?&") == address


def test_the_start_page_counts_the_work_of_each_role(client, db):
    page = client.get("/start").text
    cards = dict(re.findall(r'<button name="role" value="([^"]*)".*?>(.*?)</button>', page, re.S))
    assert list(cards) == [*ROLES, ""]
    for role in ROLES:
        client.cookies.set("role", role)
        work = client.get("/my-work").text
        listed = len(re.findall(r'<div><a href="/orders/SO-', work))
        numbers = [int(n) for n in re.findall(r"(\d+) (?:late|to do)", cards[role])]
        assert max(numbers) == listed, role


# Share of the time limit that each of the two open credit checks has used, and the colour of Accounts on the first page
@pytest.mark.parametrize("used, tone, words", [
    ((0.2, 0.74), "good", "2 to do"),
    ((0.2, 0.75), "wait", "2 to do"),
    ((0.2, 0.99), "wait", "2 to do"),
    ((0.2, 1), "act", "1 late, 2 to do"),
    ((0.8, 1.5), "act", "1 late, 2 to do"),  # one is close and one is late: red wins
    ((1.2, 1.5), "act", "2 late"),
])
def test_the_start_page_is_red_amber_or_green_like_the_board(client, db, used, tone, words):
    orders = db.scalars(select(Order).where(Order.current_step == "CREDIT_CHECK")).all()
    assert len(orders) == len(used)
    for order, share in zip(orders, used):
        order.steps[-1].started_at, order.steps[-1].due_at = add_hours(AT, -2 * share), add_hours(AT, 2 - 2 * share)
    db.commit()
    card = re.search(r'<button name="role" value="Accounts".*?</button>', client.get("/start").text, re.S)[0]
    assert f'<span class="st {tone}">{words}</span>' in card
    on_board = re.findall(r'<a class="card (act|wait|good)"', client.get("/?owner=Accounts").text)
    assert tone == next(name for name in ("act", "wait", "good") if name in on_board), "the worst colour on the order board"


@pytest.mark.parametrize("role", ROLES)
def test_a_new_role_is_confirmed_once_and_always_shown(client, role):
    answer = client.post("/role", data={"role": role, "back": "/"})
    assert answer.headers["location"] == "/my-work?hello=1", "a role starts with its own work"
    page = client.get(answer.headers["location"]).text
    assert f'role="status">You are now <b>{role}</b>' in page and "hello" not in re.search(r'href="/start\?back=([^"]*)"', page)[1]
    for address in ("/", "/my-work", "/dashboard", "/process", "/orders/SO-1050"):
        page = client.get(address).text
        assert f"You are <b>{role}</b>" in page and "You are now" not in page
        assert page.index(f"You are <b>{role}</b>") < page.index("<h1>"), "before the content"


def test_a_step_of_someone_else_offers_their_role(client):
    page = opened(client, "SO-1050", "Sales")
    assert "You are Sales, so you can only read it." in page
    form = page.split('id="finish"')[1].split("</form>")[0]
    assert 'action="/role"' in form and 'name="back" value="/orders/SO-1050"' in form and 'value="Credit approver"' in form


def test_each_click_gets_an_answer(client, db):
    client.cookies.set("role", "Warehouse")
    def send(path, **form):
        answer = client.post(f"/orders/SO-1048{path}", data={"visit": get(db, "SO-1048").steps[-1].id, **form})
        return client.get(answer.headers["location"]).text
    assert "Your note is added." in send("/note", text="Two pickers absent")
    page = send("/suggest")
    assert "Here is a suggestion. Is it right?" in page
    assert "The reason is saved." in send("/reason", action="confirm", suggestion=re.search(r'name="suggestion" value="(\d+)"', page)[1])
    page = send("", action="picked")
    assert "Saved: Picking to Staging and vehicle." in page and '<a class="btn" href="/my-work">Go to my next order</a>' in page
    assert not re.search("Your note is added|Here is a suggestion|The reason is saved|Saved:", client.get("/orders/SO-1048").text)


@pytest.mark.parametrize("step, number", SAMPLE.items())
def test_the_line_of_steps_shows_where_the_order_is(client, step, number):
    shown = re.findall(r'<li class="(\w+)[^"]*"[^>]*><span>([^<]+)', opened(client, number).split('class="track"')[1].split("</ol>")[0])
    states = [state for state, _ in shown]
    assert states == sorted(states, key=["past", "now", "next"].index) and [name for state, name in shown if state == "now"] == [NAMES[step]]
    assert len({name for _, name in shown}) == len(shown) and shown[-1][1] == NAMES["DISPATCHED"]


@pytest.mark.parametrize("number", [*SAMPLE.values(), "SO-1053", "SO-1001", "SO-1014"])
def test_the_closed_list_of_all_steps_says_the_same_as_the_line(client, number):
    page = opened(client, number)
    line = re.findall(r'<li class="(\w+)[^"]*"[^>]*><span>([^<]+)', page.split('class="track"')[1].split("</ol>")[0])
    fold = re.search(r'<details class="fold all-steps"><summary>All steps</summary>\s*<ol>(.*?)</ol>', page, re.S)[1]  # closed: no "open"
    words = {"past": "Done", "now": "Now", "next": "Next"}
    ends = {"Dispatched": words["next" if line[-1][0] == "next" else "past"], "Cancelled": ""}  # a finished order has no step of now
    assert re.findall(r"<li><div><span>([^<]+)</span>(?:<span class=\"\w+\">([^<]+)</span>)?</div></li>", fold) == [(name, ends.get(name, words[state])) for state, name in line]
    assert "<a" not in fold and "<button" not in fold and (number != "SO-1053" or len(line) == 8)


@pytest.mark.parametrize("number, end", [("SO-1001", '<span>Dispatched</span><span class="past">Done</span>'), ("SO-1014", "<span>Cancelled</span>")])
def test_a_finished_order_has_no_step_of_now_in_the_list(client, number, end):
    fold = opened(client, number).split("<summary>All steps</summary>")[1].split("</details>")[0]
    assert f"<li><div>{end}</div></li></ol>" in fold and ">Now<" not in fold and ">Next<" not in fold


def test_the_line_beside_the_role_is_short(client):
    assert "Demo with dummy data.</span>" in opened(client, "SO-1048") and "logins" not in opened(client, "SO-1048")
    assert "a real version needs logins" in client.get("/start").text


def test_my_work_says_what_to_do_in_every_step(client):
    assert set(sop.TO_DO) == set(STEPS) and list(sop.JOBS) == ROLES
    client.cookies.set("role", "Warehouse")
    page = client.get("/my-work").text
    assert "<b>Pick every line</b>" in page and "<b>Run the stock check</b>" in page and page.count("Start here") == 1
