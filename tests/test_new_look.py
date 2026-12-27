"""Checks for the new look: the 4 stage colours, and that no number is only in a picture.

A colour never stands alone, so the tests look for the name beside it. They do not look at the colours themselves.
"""
import re
from pathlib import Path

import pytest

from app import sop
from app.metrics import dashboard
from app.workflow import CANCELLED, COLUMNS, DISPATCHED, MANAGER, NAMES, ROLES, STAGES, STEPS, stage_of
from test_session1 import AT
from test_session2 import SAMPLE, client, db, get, make  # noqa: F401 (fixtures)
from test_session6 import add_reason, text_of

CSS = (Path(__file__).parents[1] / "app" / "static" / "style.css").read_text(encoding="utf-8")


def test_each_step_is_in_one_stage_and_has_the_stage_of_its_owner():
    steps = [step for _, steps in STAGES for step in steps]
    assert sorted(steps) == sorted([*STEPS, DISPATCHED]) and len(STAGES) == 4
    for step, (name, owner, _) in STEPS.items():
        assert stage_of(step) == stage_of(name) == stage_of(owner) != "s0"
    assert stage_of(MANAGER) == stage_of(CANCELLED) == stage_of("") == "s0"


@pytest.mark.parametrize("role", ["", *ROLES])
def test_the_role_icon_at_the_top_has_the_stage_of_the_role(client, role):
    client.cookies.set("role", role)
    for address in ("/", "/my-work", "/dashboard", "/process", "/orders/SO-1050"):
        bar = client.get(address).text.split('<div class="you')[1].split("</div>")[0]
        assert f'<span class="{stage_of(role)}"><svg' in bar and (not role or f"<b>{role}</b>" in bar)


def test_my_work_shows_the_stage_of_each_order(client, db):
    client.cookies.set("role", MANAGER)
    rows = re.findall(r'<li>\s*<span class="sign (\w*)">.*?/orders/(SO-\d+)".*?</b><span class="muted">([^<]+), ([^<]+)</span>', client.get("/my-work").text, re.S)
    assert len(rows) == 5 and len({stage for stage, *_ in rows}) > 1
    for stage, number, step, owner in rows:
        log = get(db, number).steps[-1]
        assert stage == stage_of(log.step) and (step, owner) == (NAMES[log.step], log.owner_role), "the name stands beside the colour"


@pytest.mark.parametrize("number", [*SAMPLE.values(), "SO-1001", "SO-1014"])
def test_only_finished_steps_and_the_step_of_now_have_a_colour(client, db, number):
    page, step = client.get(f"/orders/{number}").text, get(db, number).current_step
    line = re.findall(r'<li class="(\w+) ?(\w*)"[^>]*><span>([^<]+)', page.split('class="track"')[1].split("</ol>")[0])
    for state, stage, name in line:
        assert stage == ("" if state == "next" else "stop" if name == "Cancelled" else stage_of(name)), name
    assert f'class="panel todo staged {stage_of(step)}" id="next"' in page


def test_board_process_and_sops_have_the_stage_colours(client):
    board = client.get("/").text
    for name, steps in COLUMNS:
        assert re.search(rf'<section class="col {stage_of(steps[0])}[^"]*" data-steps="{" ".join(steps)}">\s*<header><h3>{name} ', board)
    page = client.get("/process").text
    for slug, one in sop.SOPS.items():
        role, stage = one["role"], stage_of(one["role"])
        assert re.search(rf'href="/process/{slug}"><span class="sign {stage}">.*?</span><b>{role}</b>', page)
        assert f'<article class="panel staged {stage} sop' in client.get(f"/process/{slug}").text


def test_a_contact_has_its_own_colour_and_not_the_one_of_the_page(client):
    """The Manager was green on the SOP of the Credit approver, because the colour of the page was taken over."""
    for slug, one in sop.SOPS.items():
        shown = re.findall(r'<dd class="(\w+)">.*?<strong>([^<]+)</strong>', client.get(f"/process/{slug}").text, re.S)
        assert shown == [(stage_of(who), who) for _, who, _ in one["wrong"]]


def test_every_share_in_the_strip_is_also_in_the_table(client):
    page = client.get("/dashboard").text
    strip, table = re.search(r'<div class="strip" aria-hidden="true">(.*?)</div>', page)[1], page.split('class="shares"')[1].split("</table>")[0]
    shares = re.findall(r'<i class="(s\d)"[^>]*>(?:<span>([^<]+)</span>)?', strip)
    rows = re.findall(r'<i class="dot (s\d)"></i><p><b>([^<]+)</b>.*?<td class="n"><b>([^<]+)</b>', table)
    assert len(shares) == len(rows) == len(STEPS)
    for (colour, share), (dot, name, written) in zip(shares, rows):
        assert colour == dot == stage_of(name) and share in ("", written)
    legend = re.findall(r'<span><i class="(s\d)"></i>([^<]+)</span>', page)
    assert legend == [(f"s{n}", name) for n, (name, _) in enumerate(STAGES, 1)]


def test_the_squares_are_the_numbers_beside_them(client, db):
    """More than one line of squares, made by people and by the sample data."""
    for number in ("SO-1050", "SO-1052", "SO-1055", "SO-1056", "SO-1060"):
        add_reason(db, number, "rule", "confirmed", "STOCK_SHORT")
    page, rows = client.get("/dashboard").text, dashboard(db, AT)["reasons"]
    assert rows[0]["name"] == "Stock short" and rows[0]["count"] > 5
    shown = re.findall(r'<li><div><b>([^<]+)</b> <span class="small muted">([^<]+)</span></div>\s*<span class="units" aria-hidden="true">(.*?)</span><b aria-hidden="true">(\d+)</b>', page)
    assert len(shown) == len(rows)
    for (name, words, squares, count), row in zip(shown, rows):
        assert (name, int(count)) == (row["name"], row["count"]) and words.startswith(f"{row['count']} of 29")
        assert (squares.count("<i></i>"), squares.count('<i class="sample"></i>')) == (row["people"], row["sample"])


def test_a_screen_reader_gets_the_count_if_all_is_sample_data(client):
    page = client.get("/dashboard").text
    assert re.findall(r'<b>([^<]+)</b> <span class="sr">5 of 24</span>', page) == ["Stock short"]
    assert "Decided by a person: 0 Sample data: 24" in text_of(page, "reasons")


def test_the_bar_of_a_phone_browser_has_the_colour_of_the_top_bar(client):
    """The page starts light. theme.js reads the same colour again after a change of the theme."""
    first = re.search(r'<meta name="theme-color" content="([^"]+)">', client.get("/").text)[1]
    assert first == re.search(r"--nav: (#\w+)", CSS)[1]


def rules(selector):
    """What the style says for one selector, outside print and small screens."""
    screen = re.sub(r"/\*.*?\*/", "", CSS, flags=re.S).split("@media (max-width")[0]
    return " ".join(body for names, body in re.findall(r"([^{}]+)\{([^{}]*)\}", screen) if selector in [name.strip() for name in names.split(",")])


def test_a_tap_has_our_own_colour_and_not_the_box_of_the_phone():
    assert "-webkit-tap-highlight-color: transparent" in rules(":root")
    for thing in ("a", ".btn:not(.main)", "summary", ".chips a", ".card", ".roles button", ".jobs li", ".big > summary"):
        assert "var(--press)" in rules(f"{thing}:active"), thing
    script = (Path(__file__).parents[1] / "app" / "static" / "theme.js").read_text(encoding="utf-8")
    assert "addEventListener('touchstart'" in script  # an iPhone shows no pressed colour without it


def test_hover_is_only_for_a_mouse():
    """After a tap a phone keeps the hover colour, so it looked as if the thing was still pressed."""
    start = CSS.index("@media (hover: hover)")
    outside = CSS[:start] + CSS[CSS.index("\n}", start):]
    assert ":hover" not in outside and CSS.count("@media (hover: hover)") == 1


def test_hover_pressed_and_focus_never_change_the_corners():
    for names, body in re.findall(r"([^{}]+)\{([^{}]*)\}", re.sub(r"/\*.*?\*/", "", CSS, flags=re.S)):
        if re.search(r":(hover|active|focus)", names):
            assert "border-radius" not in body, names


def test_the_outline_for_the_keyboard_is_there_and_goes_around_the_whole_row():
    assert "outline: 2px solid" in rules(":focus-visible") and "outline: 2px solid" in rules(".jobs a:focus-visible::after")
    without = [names.strip() for names, body in re.findall(r"([^{}]+)\{([^{}]*)\}", CSS) if re.search(r"outline: (0|none)", body)]
    assert len(without) == 1 and without[0].endswith(".jobs a:focus-visible")
    assert "0 0 15px 15px" in rules(".jobs li:last-child") and "0 0 15px 15px" in rules(".jobs li:last-child a::after")


def test_a_page_printed_from_the_dark_theme_has_no_dark_theme_colours():
    """Paper is white. The pale red and amber of the dark theme cannot be read there."""
    def colours(start):
        block = CSS[CSS.index(start) + len(start):]
        return dict(re.findall(r"(--[\w-]+): (#\w{6});", block[:block.index("}")]))
    light, dark, paper = colours("\n:root {"), colours('\n[data-theme="dark"] {'), colours(':root, :root[data-theme="dark"] {')
    not_on_paper = {"--nav", "--hover", "--press", "--bar"}  # the menu, colours for a mouse or finger, and the step line of an order
    assert set(dark) - set(paper) == not_on_paper
    for name in paper:
        if re.fullmatch(r"--(critical|warn|ok|s\d)(-soft)?", name):
            assert paper[name] == light[name], name


def test_the_end_of_an_order_has_its_stage_colour_on_the_process_map(client):
    """Dispatched is part of the stage Dispatch, as on the order page. Cancelled belongs to no stage, so it is grey."""
    ends = re.findall(r'<g class="(s\d)"[^>]*>\s*<(?:circle|rect) class="box"[^>]*>(?:<circle class="dot"[^>]*>)?\s*<text [^>]*>(Dispatched|Cancelled)</text>', client.get("/process").text)
    assert sorted(ends) == [("s0", "Cancelled")] * 2 + [("s4", "Dispatched")] * 2, "once in the wide map, once in the small one"


def test_closing_a_toggle_stops_the_movement_that_opening_it_started():
    """Only reads the script. The movement itself was measured in Chrome."""
    script = (Path(__file__).parents[1] / "app" / "static" / "theme.js").read_text(encoding="utf-8")
    closing, opening = script[script.index("if (part.open) {"):].split("requestAnimationFrame", 1)
    assert "window.scrollTo({ top: window.scrollY, behavior: 'instant' })" in closing
    assert opening.index("if (!part.open) return;") < opening.index("window.scrollBy")
