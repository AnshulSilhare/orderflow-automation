"""The two process maps (swimlanes) on the page "Process and SOP".

A map is a list of boxes and a list of arrows. drawn() turns it into lines and boxes for an SVG picture, once wide and
once small for a phone. Names, owners and time limits of the "after" map come from the app, so they cannot differ from it.
"""
from app.workflow import CANCELLED, DISPATCHED, MANAGER, NAMES, STEPS

# Before. An example, not taken from any company. (name, who, column, lines of text in the box)
BEFORE = [
    ("Order entered in ERP", "Sales", 1, ["Order entered", "in ERP"]),
    ("Credit check by call or email", "Accounts", 2, ["Credit check", "by call or email"]),
    ("Stock checked by hand", "Warehouse", 3, ["Stock checked", "by hand"]),
    ("Pick and pack", "Warehouse", 4, ["Pick and pack"]),
    ("Load and dispatch", "Transport", 5, ["Load and", "dispatch"]),
]
BEFORE_ARROWS = [(1, 2, "down", ""), (2, 3, "down", ""), (3, 4, "straight", ""), (4, 5, "down", "")]

# After: the column of each box, and the lines of text where the name is too long for one line
COLUMN = {"ORDER_ENTRY": 1, "CREDIT_CHECK": 2, "CREDIT_HOLD": 3, "STOCK_CHECK": 4, "BACKORDER_DATE": 5, "BACKORDER_WAIT": 6,
          "PICKING": 7, "STAGING": 8, DISPATCHED: 9, CANCELLED: 5}
LINES = {"BACKORDER_DATE": ["Backorder:", "set date"], "BACKORDER_WAIT": ["Backorder:", "wait for stock"], "STAGING": ["Staging and", "vehicle"]}
# Every way an order can move, except "Cancel the order", which is written below the map. A test moves real orders and compares.
ARROWS = [  # from, to, shape, words
    ("ORDER_ENTRY", "CREDIT_CHECK", "down", ""),
    ("CREDIT_CHECK", "CREDIT_HOLD", "down", "Hold"),
    ("CREDIT_CHECK", "STOCK_CHECK", "below", "Pass"),
    ("CREDIT_HOLD", "STOCK_CHECK", "below", "Release"),
    ("CREDIT_HOLD", CANCELLED, "straight", "Reject"),
    ("STOCK_CHECK", "PICKING", "straight", "Enough stock"),
    ("STOCK_CHECK", "BACKORDER_DATE", "below", "Short"),
    ("BACKORDER_DATE", "BACKORDER_WAIT", "straight", ""),
    ("BACKORDER_WAIT", "BACKORDER_DATE", "loop", "Still short"),
    ("BACKORDER_WAIT", "PICKING", "up", "Enough"),
    ("PICKING", "STAGING", "down", ""),
    ("STAGING", DISPATCHED, "straight", ""),
]
LANES = [*dict.fromkeys(owner for _, owner, _ in STEPS.values()), MANAGER]


def limit_text(limit_hours) -> str:
    return "until the date" if limit_hours is None else f"{limit_hours} h limit"


def before_map() -> dict:
    boxes = [{"code": n, "no": n, "name": name, "lane": who, "column": column, "lines": lines, "limit": ""}
             for n, (name, who, column, lines) in enumerate(BEFORE, 1)]
    return {"boxes": boxes, "arrows": BEFORE_ARROWS, "lanes": list(dict.fromkeys(who for _, who, _, _ in BEFORE)), "columns": 5}


def after_map(limits) -> dict:
    """`limits` are the rows of the step_limits table: {step: row with owner_role and limit_hours}."""
    boxes = [{"code": step, "no": n, "name": NAMES[step], "lane": limits[step].owner_role, "column": COLUMN[step],
              "lines": LINES.get(step, [NAMES[step]]), "limit": limit_text(limits[step].limit_hours)} for n, step in enumerate(STEPS, 1)]
    boxes += [{"code": code, "no": None, "name": NAMES[code], "lane": limits[step].owner_role, "column": COLUMN[code], "lines": [NAMES[code]], "limit": ""}
              for code, step in ((CANCELLED, "CREDIT_HOLD"), (DISPATCHED, "STAGING"))]
    return {"boxes": boxes, "arrows": ARROWS, "lanes": LANES, "columns": 9}


def ways_out(plan) -> dict:
    """{box: [(words, name of the next box)]}, for the list under the picture."""
    names = {box["code"]: box["name"] for box in plan["boxes"]}
    return {code: [(words, names[to]) for start, to, _, words in plan["arrows"] if start == code] for code in names}


def drawn(plan, small=False) -> dict:
    """Places for an SVG picture. Small: only the number of each step fits, the names are in the list below it."""
    width, left, right = (340, 4, 16) if small else (1088, 108, 8)
    column = (width - left - right) / plan["columns"]
    box_w, box_h = (26, 26) if small else (min(column - 12, 136), 70)
    lane_h, middle, loop = (72, 38, 12) if small else (96, 48, 12)

    lanes, y = [], 0
    for name in plan["lanes"]:
        height = lane_h + (18 if any(shape == "loop" and place(plan, start)["lane"] == name for start, _, shape, _ in plan["arrows"]) else 0)
        lanes.append({"name": name, "y": y, "height": height, "middle": y + middle})
        y += height
    row = {lane["name"]: lane["middle"] for lane in lanes}
    at = {box["code"]: (left + (box["column"] - 0.5) * column, row[box["lane"]]) for box in plan["boxes"]}

    arrows = []
    for start, to, shape, words in plan["arrows"]:
        (x1, y1), (x2, y2), w, h = at[start], at[to], box_w / 2, box_h / 2
        edge = next(lane["y"] for lane in lanes if lane["middle"] == max(y1, y2))  # the line between the two lanes
        path, label = {
            "straight": (f"M{x1 + w:.1f} {y1}H{x2 - w:.1f}", ((x1 + x2) / 2, y1 - 6, "middle")),
            "down": (f"M{x1 + w:.1f} {y1}H{x2:.1f}V{y2 - h}", (x2 + 5, y1 + h, "start")),
            "below": (f"M{x1:.1f} {y1 + h}V{y2}H{x2 - w:.1f}", (x1 + 5, y1 + h + (10 if small else 13), "start")),
            "up": (f"M{x1 + w:.1f} {y1}H{x2:.1f}V{y2 + h}", (x2 - 5, edge + (13 if small else 4), "end")),
            "loop": (f"M{x1:.1f} {y1 + h}v{loop}H{x2:.1f}v-{loop}", ((x1 + x2) / 2, y1 + h + loop + (12 if small else 14), "middle")),
        }[shape]
        arrows.append({"path": path, "words": words, "x": label[0], "y": label[1], "anchor": label[2]})
    boxes = [{**box, "x": at[box["code"]][0], "y": at[box["code"]][1]} for box in plan["boxes"]]
    return {"width": width, "height": y, "left": left, "box_w": box_w, "box_h": box_h, "small": small, "names_right": small and plan["columns"] > 5, "lanes": lanes, "arrows": arrows, "boxes": boxes}


def place(plan, code) -> dict:
    return next(box for box in plan["boxes"] if box["code"] == code)
