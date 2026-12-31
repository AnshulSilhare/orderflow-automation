"""Email updates: rows copied from Excel become notes on the right orders.

Power Automate catches the delay emails and writes them to an Excel table. A person copies the rows and pastes them here.
The pasted text is not trusted. The order number is found with a fixed pattern, never by AI, and nothing here moves an order.
"""
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import selectinload

from app.models import DemoState, Note, Order
from app.moves import Refused, clean
from app.suggestions import MAX_NOTE
from app.timing import IST, moment
from app.workflow import ROLES, STEPS

EMAIL = "Email"  # stands in author_role, where other notes have a role
COLUMNS = ["Received", "From", "Subject", "Message", "Status"]
HEADING = [name.casefold() for name in COLUMNS]
MAX_ROWS, MAX_PASTE = 20, 200_000

READY, ADDED = "Ready", "Added"
NO_NUMBER, MANY_NUMBERS, NOT_FOUND = "No order number", "More than one order number", "Order not found"
FINISHED, ALREADY, TOO_LONG = "Order already finished", "Already added", "Too long"

ORDER_NO = re.compile(r"(?<![A-Z0-9])SO-[0-9]{1,12}(?![A-Z0-9])", re.IGNORECASE | re.ASCII)
# Excel puts a cell in quotes if it has a line break, and doubles the quotes inside. All other cells come as they are.
CELL = re.compile(r'"((?:[^"]++|"")*+)"(?=[\t\n]|\Z)|([^\t\n]*+)')

# Where the new message ends. Excel can lose the line breaks, so most patterns also work inside a line. There, a capital letter tells a
# sign-off ("Regards, Asha") from normal words ("as regards payment").
NAME = r"(?!SO-)(?:[A-Z]\.\s?)*[A-Z][\w'-]*(?=,?\s+[^a-z\s]|,?\s*\Z|\n)"  # looks like a name: the next word is not a small one
SIGN_OFF = re.compile(rf"""
    \b(?i:(?:many\s+)?(?:thanks|thank\s+you)\s*(?:&|/|\band\b)\s*(?:(?:with|best|warm|kind)\s+)*(?:regards|rgds))\b(?!\s+(?i:to)\b)
  | \b(?i:(?:with\s+)?(?:best|warm|warmest|kind|kindest)\s+(?:regards|rgds))\b(?!\s+(?i:to)\b)
  | (?<!\b(?i:as)\s)(?<!\b(?i:in)\s)\b(?:(?i:with)\s+)?(?:Regards|REGARDS|Rgds)\b(?!\s+(?:[a-z]|TO\b|SO-))
  | \b(?i:yours\s+(?:sincerely|faithfully|truly))\b
  | \bSincerely\b(?!\s+[a-z])
  | (?:^|(?<=[.!?,]\s))(?:with\s+)?(?:regards|rgds|sincerely)(?=\s*(?:[,.!-]|\n|\Z))
  | ^(?i:(?:many\s+)?thanks|thank\s+you)[\s,.!-]*$
  | (?<=\S\s)(?:Many\s+[Tt]hanks|Thanks|Thank\s+[Yy]ou)(?:[,.!]*\s*\Z|[,.!]?\s+{NAME})
  | ^(?:Many\s+[Tt]hanks|Thanks|Thank\s+[Yy]ou),\s+{NAME}
  | ^--$ | (?<=\s)--(?:\Z|\s+{NAME})
  | \b[Ss]ent\ from\ (?:my\ (?:[A-Z]|i[PO]|phone|mobile|smartphone|tablet|android)|Outlook\b|Mail\ for\b|Yahoo\b)
  | \bGet\ Outlook\ for\b
""", re.VERBOSE | re.MULTILINE)
MONTH = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?"
BLOCK = r"\*?\bFrom:[\s\S]{1,300}?\b(?:Sent|Date):"
LINE = r"^_{3,}$|_{10,}|-{2,10}\s*(?i:Original\s+Message|Forwarded\s+message)\s*-{2,10}|\bBegin\s+forwarded\s+message:"
DATE = rf"(?:[A-Z][a-z]+,?\s+)?(?:\d{{1,4}}[./-]\d|\d{{1,2}}\s+{MONTH}|{MONTH}\s+\d)"  # also "Mon, 28 Dec"
WROTE = rf"\bOn\s+(?=[\s\S]{{0,60}}?(?:\d:\d\d|\d{{4}}|/\d\d\b)){DATE}(?:(?![a-z]{{3}}[.!?]\s)[\s\S]){{0,250}}?\bwrote:"  # with a year or a time, inside one sentence
OLDER = re.compile(rf"(?P<line>{LINE})|{BLOCK}|{WROTE}", re.MULTILINE)
FORWARDED = re.compile(BLOCK)
SUBJECT = re.compile(r"\bSubject:\*?[ ]?")
REPLY, PREFIXES = re.compile(r"\s*re\s*:", re.IGNORECASE), re.compile(r"(?:\s*(?:re|fwd?)\s*:)*\s*", re.IGNORECASE)
MORE_HEADERS = re.compile(r"(?:\n\*?(?:To|Cc|Bcc|Date|Sent|Reply-To|Importance|Priority|Attachments):[^\n]*)*")
RECEIVERS = re.compile(r"\s*(?:(?:To|Cc):(?:[^@\n]{0,80}@\S{1,200}[,;]\s)*[^@\n]{0,80}@\S+\s*)*")


@dataclass
class Email:
    numbers: list[str]  # the different order numbers that were found
    text: str           # the note as it would be saved
    result: str = ""
    order: Order | None = field(default=None, repr=False)

    @property
    def number(self) -> str:
        return self.numbers[0] if len(self.numbers) == 1 else ""


def cells_of(pasted: str) -> list[list[str]]:
    """The rows and cells of the pasted text. Empty rows are left out. It stops early if the text cannot be our table."""
    text, rows, row, at = pasted.replace("\r\n", "\n").replace("\r", "\n"), [], [], 0
    while at <= len(text):
        cell = CELL.match(text, at)
        quoted, at = cell[1] is not None, cell.end()
        # A quote at the start of one row and at the end of a later row look like one big cell. That would put other emails, with their senders, into one note
        if quoted and cell[1].count("\t") >= len(COLUMNS) - 1:
            raise Refused(f"Row {len(rows) + 1} cannot be read, because of a quotation mark or a table in the email. Paste the other rows without it. Nothing was changed.")
        row.append(cell[1].replace('""', '"') if quoted else cell[2])
        row_ends = at == len(text) or text[at] == "\n"
        if len(row) > len(COLUMNS) or (row_ends and any(map(str.strip, row)) and len(row) < len(COLUMNS)):
            raise Refused(f"Row {len(rows) + 1} does not have {len(COLUMNS)} columns. Copy {', '.join(COLUMNS)} from Excel, in this order. Nothing was changed.")
        if row_ends:
            rows += [row] if any(map(str.strip, row)) else []
            row = []
        if len(rows) > MAX_ROWS + 1:  # one more is allowed for the heading
            break
        at += 1
    return rows


def received_text(cell: str) -> str:
    """The time as it stands in Excel. A time in the form of Power Automate (2026-12-28T04:45:00Z) is turned into India time."""
    cell = clean(cell)
    try:
        at = datetime.fromisoformat(cell) if ":" in cell else None
        at = at.astimezone(IST) if at and at.tzinfo else at
    except (ValueError, OverflowError):
        at = None
    return f"{at.day} {at:%b %Y, %H:%M}" if at else cell


def without_sender(text: str, sender: str) -> str:
    """Takes email addresses and the full name of the sender out of the text. A first name alone cannot be recognised."""
    text = " ".join("[email removed]" if re.search(r"[^@]@[^@]*\.[^\W\d]{2}", word) else word for word in text.split(" "))
    name = clean(sender.split("<")[0]).strip("\"' ")
    if len(name) > 2 and "@" not in name:
        text = re.sub(rf"(?<!\w){re.escape(name)}(?!\w)", "[name removed]", text, flags=re.IGNORECASE)
    return text


def after_the_block(text: str, subject: str) -> str:
    """The forwarded message: what stands after the From, Sent, To and Subject lines. Empty if they are not there."""
    block = FORWARDED.match(text)
    title = SUBJECT.search(text, 0, 5000) if block else None
    if not title:
        return ""
    if "\n" in text[:title.start()]:
        end = text.find("\n", title.end())
        return text[MORE_HEADERS.match(text, end).end():] if end >= 0 else ""
    # The line breaks are lost, so only the subject of this email can tell where the Subject line ends
    text, own = text[title.end():], subject[PREFIXES.match(subject).end():]
    same = re.compile(re.escape(own), re.IGNORECASE).match(text, PREFIXES.match(text).end()) if own else None
    return text[RECEIVERS.match(text, same.end()).end():] if same else text


def new_message(message: str, subject: str) -> str:
    """Only the new words of an email: without the sign-off, the signature and the older emails below."""
    text = "\n".join(filter(None, map(clean, message.splitlines())))
    for _ in range(10):  # a forward can hold another forward
        older = OLDER.search(text)
        above = text[:older.start()] if older else text
        sign_off = SIGN_OFF.search(above)
        above = clean(above[:sign_off.start()] if sign_off else above)
        if any(c.isalnum() for c in above):
            return above
        if not older or REPLY.match(subject):
            return ""
        text = after_the_block(text[older.end() if older["line"] else older.start():].lstrip(), subject)
    return ""


def read(pasted: str) -> list[Email]:
    """Turns the pasted text into emails. A text that is not our table is refused as a whole."""
    if len(pasted) > MAX_PASTE:
        raise Refused("This is too much text. Paste fewer rows. Nothing was changed.")
    emails = []
    for line, row in enumerate(cells_of(pasted), 1):
        names = [clean(cell).casefold() for cell in row]
        if names == HEADING:
            continue
        if sorted(names) == sorted(HEADING):
            raise Refused(f"The columns must be in this order: {', '.join(COLUMNS)}. Nothing was changed.")
        received, sender, subject, message, _status = row
        when = received_text(received)
        if not re.search(r"\d", when) or "@" in when or len(when) > 40:
            raise Refused(f"Row {line} has no date in the first column. Copy all {len(COLUMNS)} columns. If Excel shows ####, make the column wider first. Nothing was changed.")
        subject, new, message = clean(subject), new_message(message, clean(subject)), clean(message)
        numbers = next(filter(None, (ORDER_NO.findall(part) for part in (subject, message))), [])  # the message only if the subject has none
        emails.append(Email(list(dict.fromkeys(number.upper() for number in numbers)), f"Received {when}. {without_sender(new or subject, sender)}"))
    if len(emails) > MAX_ROWS:
        raise Refused(f"Paste {MAX_ROWS} rows at most. Nothing was changed.")
    if not emails:
        raise Refused("Paste the rows from Excel first. Nothing was changed.")
    return emails


def check(db, emails: list[Email]) -> list[Email]:
    """Gives each email its result. Only reads."""
    numbers = {email.number for email in emails if email.number}
    orders = {order.order_no: order for order in db.scalars(select(Order).where(Order.order_no.in_(numbers)).options(selectinload(Order.steps), selectinload(Order.notes)))}
    seen = {(order.order_no, note.text) for order in orders.values() for note in order.notes if note.author_role == EMAIL}
    for email in emails:
        email.order, this = orders.get(email.number), (email.number, email.text)
        if not email.numbers:
            email.result = NO_NUMBER
        elif not email.number:
            email.result = MANY_NUMBERS
        elif email.order is None:
            email.result = NOT_FOUND
        elif this in seen:  # also if the order moved on or was finished since, or if the same row is pasted twice
            email.result = ALREADY
        elif email.order.current_step not in STEPS:
            email.result = FINISHED
        elif len(email.text) > MAX_NOTE:
            email.result = TOO_LONG
        else:
            email.result = READY
            seen.add(this)
    return emails


def add(db, pasted: str, role: str, at: datetime) -> list[Email]:
    """Checks everything again and saves the ready emails as notes on the step that is open now. All of them, or none."""
    if role not in ROLES:
        raise Refused("You are only looking around. Choose a role at the top to save. Nothing was changed.", 403)
    emails = read(pasted)
    db.execute(select(DemoState.id).with_for_update(read=True))  # a reset of the demo data waits
    # Writing the same value back locks the order on Postgres and the file on SQLite. A second click waits here and then finds the
    # notes of the first. The orders are locked one by one in a fixed order, so two people never wait for each other.
    for number in sorted({email.number for email in emails if email.number}):
        db.execute(update(Order).where(Order.order_no == number).values(value=Order.value).execution_options(synchronize_session=False))
    db.expire_all()
    for email in check(db, emails):
        if email.result == READY:
            db.add(Note(order_id=email.order.id, step_log_id=email.order.steps[-1].id, author_role=EMAIL, text=email.text, created_at=at))
            email.result = ADDED
    db.commit()
    return emails


def sample(at: datetime) -> str:
    """Rows as Excel copies them, made up for the demo. The time is the same all day, so a second try on one day finds the first."""
    day = f"{at - timedelta(days=1):%Y-%m-%d}"
    return "\n".join("\t".join(row) for row in [
        COLUMNS,
        [f"{day} 16:20", "Dummy Transport <transport@example.com>", "SO-1049 delayed", '"Tempo has a puncture near the depot.\nDriver says ""two hours more""."', "New"],
        [f"{day} 16:45", "Dummy Customer <customer@example.com>", "Address change", "Please use the new delivery address for SO-1055, the old one is wrong.", "New"],
        [f"{day} 17:05", "Dummy Customer <customer@example.com>", "Where is my order?", "It was promised for this week.", "New"],
        [f"{day} 17:30", "Dummy Transport <transport@example.com>", "SO-1001 is late", "The lorry left late.", "New"],
    ])
