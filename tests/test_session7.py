"""Checks for Session 7: the process maps and the SOPs say the same as the app.

Nothing here compares the SOP with a copy of itself. Moves are made with real orders, and each button or heading that an SOP
names is looked up on the real pages, opened with that role.
"""
import html
import re
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import delete, select

from app import process_map, sop
from app.models import AuditLog, Item, StepLimit, Suggestion
from app.rules import credit_check
from app.workflow import ACTIONS, CANCELLED, DISPATCHED, MANAGER, NAMES, ROLES, STEPS
from test_session1 import AT
from test_session2 import SAMPLE, client, db, do, get, make  # noqa: F401 (fixtures)

HEADINGS = ["1. Purpose", "2. When you act", "3. Steps", "4. Time limit", "5. If something is wrong, who to contact", "6. What gets recorded",
            "7. Version, date, owner"]
SLUGS = list(sop.SOPS)


@pytest.fixture(autouse=True)
def no_key(monkeypatch):
    """Real Gemini is never called from here, also if the computer has a key."""
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_MODEL", raising=False)


def words(page):
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", re.sub(r"<(svg|script).*?</\1>", " ", page, flags=re.S))).split())


def part(page, name):
    return re.search(rf'<section class="panel" id="{name}">.*?</section>', page, re.S)[0]


def every_text(one):
    """All sentences of one SOP."""
    steps = [text for title, rows in one["steps"] for text in (title, *rows)]
    return [one["purpose"], *one["when"], *steps, *one["rules"], *(text for row in one["wrong"] for text in row), *one["recorded"],
            *sop.RECORDED_FOR_ALL, *sop.time_rules(one["role"])]


def limits(db):
    return {row.step: row for row in db.scalars(select(StepLimit))}


# The maps
def test_the_page_opens_for_every_role_and_is_in_the_menu(client):
    for role in ("", *ROLES):
        client.cookies.set("role", role)
        page = client.get("/process")
        assert page.status_code == 200 and page.text.count("Your role</span>") == (1 if role else 0)
        assert '<a class="page" href="/process" aria-current="page">' in page.text and page.text.count('aria-current="page"') == 1
    for address in ("/", "/my-work", "/dashboard", "/orders/SO-1050", "/orders/SO-9999"):
        assert '<a class="page" href="/process">' in client.get(address).text


def test_the_before_map_is_marked_as_assumed_and_has_no_numbers(client):
    before = part(client.get("/process").text, "before")
    assert "Typical manual process, assumed for this demo" in before
    said = re.sub(r"<svg.*?</svg>", "", before, flags=re.S)
    assert not re.search(r"\d", words(said)), "no time, saving or other number"
    assert not re.search(r"\d", " ".join(name for name, *_ in process_map.BEFORE))


def test_the_after_map_has_the_steps_owners_and_limits_of_the_app(client, db):
    boxes = process_map.after_map(limits(db))["boxes"]
    assert [b["code"] for b in boxes] == [*STEPS, CANCELLED, DISPATCHED]
    for box in boxes[:len(STEPS)]:
        name, owner, hours = STEPS[box["code"]]
        assert (box["name"], box["lane"], box["limit"]) == (name, owner, f"{hours} h limit" if hours else "until the date")
        assert " ".join(box["lines"]) == name
        assert f"<b>{name}</b><span class=\"muted\">{owner}, {box['limit']}</span>" in client.get("/process").text
    assert process_map.LANES == ROLES


def test_every_arrow_is_a_real_move_and_every_real_move_has_an_arrow(db):
    """Orders are moved in each possible way. The history then says which moves exist."""
    db.execute(AuditLog.__table__.delete())
    db.commit()
    order = get(db, SAMPLE["ORDER_ENTRY"])
    assert [do(db, order.order_no, a) for a in ("confirm", "check_credit", "check_stock", "picked", "dispatch")][-1] == DISPATCHED
    get(db, "SO-1059").customer.outstanding = 10 ** 8
    db.commit()
    assert do(db, "SO-1059", "check_credit") == "CREDIT_HOLD" and do(db, "SO-1059", "release") == "STOCK_CHECK"
    assert do(db, "SO-1050", "reject") == CANCELLED
    get(db, "SO-1057").lines[0].item.on_hand = 0
    db.commit()
    assert do(db, "SO-1057", "check_stock") == "BACKORDER_DATE" and do(db, "SO-1057", "set_date") == "BACKORDER_WAIT"
    item = get(db, "SO-1057").lines[0].item_id
    assert do(db, "SO-1057", "arrived", **{f"received_{item}": "1"}) == "BACKORDER_DATE" and do(db, "SO-1057", "set_date") == "BACKORDER_WAIT"
    assert do(db, "SO-1057", "arrived", **{f"received_{item}": "9999"}) == "PICKING"
    db.expire_all()
    real = {(row.old, row.new) for row in db.scalars(select(AuditLog))}
    assert {old for old, _ in real} == set(ACTIONS), "every step was left at least once"
    drawn = [(start, to) for start, to, *_ in process_map.ARROWS]
    assert set(drawn) == real and len(drawn) == len(real)


@pytest.mark.parametrize("small", [False, True])
def test_the_picture_draws_each_box_in_the_lane_of_its_owner(db, small):
    for plan in (process_map.before_map(), process_map.after_map(limits(db))):
        picture = process_map.drawn(plan, small)
        lanes = {lane["name"]: lane for lane in picture["lanes"]}
        for box in picture["boxes"]:
            lane = lanes[box["lane"]]
            assert lane["y"] < box["y"] - picture["box_h"] / 2 and box["y"] + picture["box_h"] / 2 < lane["y"] + lane["height"]
            assert 0 <= box["x"] - picture["box_w"] / 2 and box["x"] + picture["box_w"] / 2 <= picture["width"]
        assert len({(box["x"], box["y"]) for box in picture["boxes"]}) == len(picture["boxes"])
        assert len(picture["arrows"]) == len(plan["arrows"])


def test_a_changed_limit_or_owner_shows_on_the_map_and_in_the_sop(client, db):
    row = db.get(StepLimit, "PICKING")
    row.limit_hours, row.owner_role = 6, "Transport"
    db.commit()
    assert "<b>Picking</b><span class=\"muted\">Transport, 6 h limit</span>" in client.get("/process").text
    assert "Picking: 6 working hours." in words(client.get("/process/transport").text)
    assert "Picking: " not in words(client.get("/process/warehouse").text).split("4. Time limit")[1].split("5. If")[0]


# The SOPs
def test_there_is_one_sop_for_each_role(client):
    assert [one["role"] for one in sop.SOPS.values()] == ROLES and len(ROLES) == 7
    page = client.get("/process").text
    for slug in SLUGS:
        assert f'href="/process/{slug}"' in page
    missing = client.get("/process/nobody")
    assert missing.status_code == 404 and "SOP not found" in missing.text


@pytest.mark.parametrize("slug", SLUGS)
def test_each_sop_has_the_seven_parts_in_order(client, slug):
    page = client.get(f"/process/{slug}")
    assert page.status_code == 200 and re.findall(r"<h2>(.*?)</h2>", page.text) == HEADINGS
    for section in re.findall(r"<section><h2>.*?</section>", page.text, re.S):
        assert len(words(section)) > 40, "no empty part"
    assert "*" not in words(page.text)
    numbers = [int(n) for n in re.findall(r'<ol start="(\d+)"', page.text)]
    counts = [len(rows) for _, rows in sop.SOPS[slug]["steps"]]
    assert numbers == [1 + sum(counts[:i]) for i in range(len(counts))], "the numbers go on over all groups"


@pytest.mark.parametrize("slug", SLUGS)
def test_each_sop_gives_the_time_limits_of_the_app(client, slug):
    role, said = sop.SOPS[slug]["role"], words(client.get(f"/process/{slug}").text).split("4. Time limit")[1].split("5. If")[0]
    for name, owner, hours in STEPS.values():
        assert (f"{name}: {f'{hours} working hours' if hours else 'until 18:30 on the expected date'}." in said) == (owner == role)
    assert "200%" in said and (role == MANAGER or ("75%" in said and "100%" in said))


@pytest.fixture
def seen(client, db):
    """Everything a role can read in the app when it follows its SOP: {role: words of the pages}."""
    client.get("/")  # sends the reminders
    pages = {}
    for role in ROLES:
        db.execute(delete(Suggestion).where(Suggestion.source != "sample"))  # each role starts without a suggestion of another role
        db.commit()
        client.cookies.set("role", role)
        mine = [number for step, number in SAMPLE.items() if role in (STEPS[step][1], MANAGER)]
        texts = [client.get(address).text for address in ("/", "/my-work")]
        for number in mine:
            for path, form in (("/note", {"text": "Two pickers absent"}), ("/suggest", {})):
                texts.append(client.get(f"/orders/{number}").text)
                visit = get(db, number).steps[-1].id
                assert client.post(f"/orders/{number}{path}", data={"visit": visit, **form}).status_code == 303
            texts.append(client.get(f"/orders/{number}").text)
        pages[role] = " ".join(words(text) for text in texts)
    return pages


def test_every_name_in_an_sop_is_on_the_real_pages(seen):
    for one in sop.SOPS.values():
        names = {name for text in every_text(one) for name in re.findall(r"\*(.+?)\*", text)}
        assert len(names) > 12
        assert not {name for name in names if name not in seen[one["role"]]}, one["role"]


def test_the_sop_also_fits_if_a_suggestion_is_already_there(client, db):
    """Then the page has no button "Suggest a reason", so the SOP says to press it only if there is none."""
    client.cookies.set("role", "Warehouse")
    client.post("/orders/SO-1048/suggest", data={"visit": get(db, "SO-1048").steps[-1].id})
    assert "Suggest a reason</button>" not in client.get("/orders/SO-1048").text
    for one in sop.SOPS.values():
        assert "If there is no suggestion yet, press *Suggest a reason*." in every_text(one)


def test_the_reason_comes_before_the_step_is_finished():
    """After a move the reason of the old step can no longer be asked for, so the order in the SOP matters."""
    finish = {"Confirm the order", "Run the credit check", "Release the order", "Run the stock check", "Save the date", "Loaded and dispatched", "Do the step with the SOP of that role"}
    for one in sop.SOPS.values():
        rows = [row for _, group in one["steps"] for row in group]
        last = max(i for i, row in enumerate(rows) if "*Change*" in row)
        assert last < min(i for i, row in enumerate(rows) if any(name in row for name in finish)), one["role"]


def test_what_is_pressed_is_a_button_or_a_link(client, db):
    """"Press" is only used for buttons."""
    client.cookies.set("role", MANAGER)
    pages = [client.get(address).text for address in ("/", *(f"/orders/{number}" for number in SAMPLE.values()))]
    order = get(db, "SO-1048")
    client.post("/orders/SO-1048/suggest", data={"visit": order.steps[-1].id})
    pages.append(client.get("/orders/SO-1048").text)
    buttons = {label for page in pages for label in re.findall(r"<button[^>]*>([^<]+)</button>", page)}
    pressed = {name for one in sop.SOPS.values() for text in every_text(one) for name in re.findall(r"[Pp]ress \*(.+?)\*", text)}
    assert pressed <= buttons
    main = {label for page in pages for label in re.findall(r'<button class="btn main"[^>]*>([^<]+)</button>', page)}
    assert main <= pressed, "each main button of the app is in an SOP"


def test_each_step_is_one_short_sentence():
    for one in sop.SOPS.values():
        for _, rows in one["steps"]:
            for row in rows:
                text = row.replace("*", "")
                assert text.endswith(".") and len(text.split()) <= 24, text
                assert not re.search(r"\b(and then|then press|and press)\b", text), text
    everything = " ".join(text for one in sop.SOPS.values() for text in every_text(one))
    assert not re.search("[\u2013\u2014]", everything)


# The rules written in the SOPs
def test_the_credit_rule_in_the_sop_is_the_rule_of_the_app():
    said = " ".join(sop.SOPS["accounts"]["rules"])
    assert "Exactly at the limit passes" in said and credit_check(100, 50, 20, 30, 0)[0] and not credit_check(100, 50, 20, 31, 0)[0]
    assert "more than 15 days overdue" in said and "Day 15 passes" in said and credit_check(100, 0, 0, 1, 15)[0] and not credit_check(100, 0, 0, 1, 16)[0]


def test_a_released_order_skips_the_credit_rule_and_a_rejected_one_is_final(client, db):
    assert do(db, "SO-1052", "release", role="Credit approver") == "STOCK_CHECK"
    assert do(db, "SO-1050", "reject", role="Credit approver") == CANCELLED
    client.cookies.set("role", MANAGER)
    assert "Next action" not in client.get("/orders/SO-1050").text


def test_the_waiting_date_cannot_be_changed(client):
    client.cookies.set("role", "Planning")
    assert 'type="date"' not in client.get("/orders/SO-1046").text


def test_the_stock_and_dispatch_rules_in_the_sops(db):
    order = get(db, "SO-1057")
    short, other = order.lines[0].item, order.lines[1].item
    short.on_hand, before = short.reserved, other.reserved
    db.commit()
    assert do(db, "SO-1057", "check_stock", role="Warehouse") == "BACKORDER_DATE" and db.get(Item, other.id).reserved == before
    order = get(db, "SO-1051")
    line, owed = order.lines[0], order.customer.outstanding
    on_hand = line.item.on_hand
    assert do(db, "SO-1051", "dispatch", role="Transport") == DISPATCHED
    order = get(db, "SO-1051")
    assert order.lines[0].item.on_hand == on_hand - line.qty and order.customer.outstanding == owed + order.value


# The 3 tasks for a friend: they can be done with the demo data. This is not the test with a friend
def test_the_three_tasks_can_be_done(client, db):
    text = (Path(__file__).parents[1] / "docs" / "sop_friend_test.md").read_text(encoding="utf-8")
    assert re.findall(r"\*\*Task (\d)", text) == ["1", "2", "3"] and "not done yet" in text
    tasks = text.split("## Tasks")[1].split("## How to check")[0]
    assert not {name for one in sop.SOPS.values() for t in every_text(one) for name in re.findall(r"[Pp]ress \*(.+?)\*", t) if name in tasks}, "the tasks do not name the button"

    def send(role, number, path="", **form):
        client.cookies.set("role", role)
        assert number in client.get("/my-work").text
        return client.post(f"/orders/{number}{path}", data={"visit": get(db, number).steps[-1].id, **form}).status_code

    assert send("Credit approver", "SO-1050", action="release", reason="Customer pays on Friday") == 303
    wednesday = AT.date() + timedelta(days=7 - AT.weekday() + 2)
    assert send("Planning", "SO-1053", action="set_date", date=wednesday.isoformat()) == 303
    assert send("Warehouse", "SO-1048", "/suggest") == 303
    suggestion = re.search(r'name="suggestion" value="(\d+)"', client.get("/orders/SO-1048").text)[1]
    assert send("Warehouse", "SO-1048", "/reason", action="confirm", suggestion=suggestion) == 303
    assert send("Warehouse", "SO-1048", action="picked") == 303
    assert [get(db, n).current_step for n in ("SO-1050", "SO-1053", "SO-1048")] == ["STOCK_CHECK", "BACKORDER_WAIT", "STAGING"]
    assert get(db, "SO-1053").expected_stock_date == wednesday
    assert [row.action for row in get(db, "SO-1048").history][-2:] == ["Delay reason confirmed", "Step finished"]
    assert "Picking backlog" in get(db, "SO-1048").history[-2].reason
