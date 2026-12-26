"""Checks for the order page after the test with a friend: what to do on the left, the details on the right."""
import re
from datetime import timedelta

import pytest

from app import main
from app.workflow import MANAGER, ROLES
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
    assert closed == ["Add a note", "Cancel this order", "Time in each step", "History"]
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
    assert "To do it, choose Credit approver or Manager" in page and "Add a note" not in page and 'name="reason"' not in page
    assert all(opened(client, "SO-1050", role).count('id="finish"') == 1 for role in ROLES)
