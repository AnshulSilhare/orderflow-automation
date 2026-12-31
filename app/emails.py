"""Email updates: rows copied from Excel become notes on the right orders.

Power Automate catches the delay emails and writes them to an Excel table. A person copies the rows and pastes them here.
The pasted text is not trusted. The order number is found with a fixed pattern, never by AI, and nothing here moves an order.
"""
import re
from bisect import bisect_left
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from itertools import islice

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

# Where the new message ends. Losing real text is worse than keeping a name, so if it is not clear, the text stays.
# alone: a line with nothing else. All others can also stand inside a line, because Excel can lose the line breaks. See closes().
SIGN_OFF = re.compile(r"""
    (?P<alone>^(?i:(?:(?:many|with)\ )?thanks|thanks\ (?:a\ lot|again)|thank\ you(?:\ (?:so|very)\ much)?|(?:with\ )?(?:regards|rgds)|sincerely|warmly|best|cheers
        |dhanyav?w?aa?d|सादर|धन्यवाद)[ ,.!।-]*$ | ^--$)
  | (?P<device>\b[Ss]ent\ from\ (?:my\ (?:[A-Z][\w-]*|i[PO]\w+|phone|mobile|smartphone|tablet|android)|Outlook|Mail|Yahoo\ Mail)\b
        (?:\ (?:for\ \w+|on\ Android|Galaxy|Android|smartphone|phone|mobile|tablet|device)\b)*[.]?
        |\bGet\ Outlook\ for\ \w+\ ?(?:<[^>\s]*>|\(http[^)\s]*\)|http\S*)?)
  | (?P<regards>\b(?i:(?:many\s+)?(?:thanks|thank\s+you)\s*(?:&|/|\band\b)\s*(?:(?:with|best|warm|kind)\s+)*(?:regards|rgds)
        |(?:with\s+)?(?:best|warm|warmest|kind|kindest)\s+(?:regards|rgds)|yours\s+(?:sincerely|faithfully|truly))\b
        |(?<!\b(?i:as)\s)(?<!\b(?i:in)\s)\b(?:(?i:with)\s+)?(?:Regards|REGARDS|Rgds|RGDS|Sincerely)\b)
  | (?P<small>(?<!\bas\s)(?<!\bin\s)\b(?:with\s+)?(?:regards|rgds|sincerely)\b)
  | (?P<thanks>\b(?:(?:Many|With)\s+[Tt]hanks|Thanks(?:\s+(?:a\s+lot|again))?|Thank\s+[Yy]ou(?:\s+(?:so|very)\s+much)?)\b)
  | (?P<small_thanks>(?<!\b(?i:no)\s)\bthanks\b)
  | (?P<dash>(?<=\s)--(?=\s|\Z))
""", re.VERBOSE | re.MULTILINE)
PHONE = r"(?<!\w)(?!\d{1,4}[-/.]\d{1,2}[-/.]\d)\+?\(?\d[\d ()/-]{6,20}\d(?!\w)"
CONTACT = re.compile(rf"{PHONE}|\S+@\S+|\bwww\.\S+|\bhttps?:\S+")
ONE_WORD = re.compile(rf"([^\s\d.,;:!?@<>()/-]{{2,40}})[.,]?\s*(?:{PHONE})?[.]?")
SMALL_WORD = re.compile(r"(?<![\w.'-])(?!(?:of|and|mob|mobile|ph|phone|tel|cell|email|contact)\b)[a-z]{2,}")
# A text that starts with one of these is not a name, also in capital letters
NO_NAME = re.compile(r"""(?:the|this|that|these|we|our|your|you|it|is|are|to|for|on|as|please|pls|kindly|payment|paid|truck|vehicle|driver|tempo|lorry|gaadi|puncture|breakdown
    |delay(?:ed)?|deliver(?:y|ed)|late|stock|material|goods|items?|wrong|missing|short|party|reached|reaching|received|done|noted|not|no|yes|ok|okay|will|can|now|today|tomorrow|still|also|but
    |new|wait|hold|call|send|sent|pending|update|invoice|cheque|address)\b""", re.VERBOSE | re.IGNORECASE)
SURE = re.compile(r"--|.*(?:regards|rgds|sincerely|yours)", re.IGNORECASE | re.DOTALL)
GREETING = re.compile(r"(?i:hi|hello|dear|respected|namaste|good (?:morning|afternoon|evening|day))(?: (?:[A-Z][\w.]*|all|team|sir|madam|ji|everyone))*[ ,.!-]*")

MONTH = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?"
LINE = r"(?:^_{3,}$|_{10,}|-{2,10}\s*(?i:Original\s+Message|Forwarded\s+message)\s*-{2,10}|\bBegin\s+forwarded\s+message:)"
DATE = rf"(?:[A-Z][a-z]+,?\s+)?(?:\d{{1,4}}[./-]\d|\d{{1,2}}\s+{MONTH}|{MONTH}\s+\d)"  # also "Mon, 28 Dec"
WROTE = rf"\bOn\s+(?=[\s\S]{{0,60}}?(?:\d:\d\d|\d{{4}}|/\d\d\b)){DATE}(?:(?![a-z]{{3}}[.!?]\s)[\s\S]){{0,250}}?\bwrote:"  # with a year or a time, inside one sentence
OLDER = re.compile(rf"(?P<line>{LINE})|{WROTE}", re.MULTILINE)
QUOTED = re.compile(rf"(?:(?:{LINE}|{WROTE})\n(?=>))|^>.*\n?", re.MULTILINE)  # the lines with ">", and the line that announces them
# In small letters only at the start of a line, because "from: Pune" can be normal text
FROM = re.compile(r"\*?\bFrom:|^\*?(?i:from):", re.MULTILINE)
SENT = re.compile(r"\b(?:Sent|Date):|^\*?(?i:sent|date):", re.MULTILINE)
SUBJECT = re.compile(r"\bSubject:\*?[ ]?|^\*?(?i:subject):\*?[ ]?", re.MULTILINE)
MANY = 200  # no real email has so many sign-offs or From lines. It keeps a strange large paste fast
NEAR, FAR = 300, 3000  # the longest way from "From:" to "Sent:". The long one only if a Subject line belongs to it
HEADER = re.compile(r"\*?(?:from|to|cc|bcc|date|sent|subject|reply-to|importance|priority|attachments):|.*[@;<]", re.IGNORECASE)
REPLY, PREFIXES = re.compile(r"\s*re\s*:", re.IGNORECASE), re.compile(r"(?:\s*(?:re|fwd?)\s*:)*\s*", re.IGNORECASE)
MORE_HEADERS = re.compile(r"(?:\n\*?(?:To|Cc|Bcc|Date|Sent|Reply-To|Importance|Priority|Attachments):[^\n]*)*", re.IGNORECASE)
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


def has_words(text: str) -> bool:
    return any(c.isalnum() for c in text)


def like_a_name(text: str) -> bool:
    """A name and a job title: it starts with a capital letter and has no word in small letters."""
    text = CONTACT.split(text, maxsplit=1)[0].lstrip(" ,.!-")
    return bool(re.match(r"[A-Z][^\W\d]*(?![\w])", text)) and not NO_NAME.match(text) and not SMALL_WORD.search(text)


def closes(text: str, found: re.Match) -> bool:
    """True if these words really are a sign-off here, and not a part of a sentence."""
    kind, after = found.lastgroup, text[found.end():found.end() + 300]
    if kind in ("alone", "device"):
        return True
    line = after.split("\n")[0]
    rest = line.strip(" ,.!-")
    if not rest:
        return kind in ("regards", "thanks", "dash") or (kind == "small" and text[:found.start()].rstrip(" ").endswith((".", "!", "?", ",", "\n")))
    one = ONE_WORD.fullmatch(" ".join(after.lstrip(" ,.!-").split())) if len(after) < 300 else None
    if one and not NO_NAME.match(one[1]) and kind != "dash":  # "thanks asha" at the very end
        return kind != "small" or line.startswith(",")
    if kind in ("small", "small_thanks") or not like_a_name(rest):
        return False
    return kind == "regards" or (kind == "thanks" and line[0] not in ".!") or bool(CONTACT.search(rest))


def own_words(text: str) -> tuple[str, bool]:
    """The text above the sign-off. If nothing stands above it, the text below, and False if that could also be only a name."""
    start, last = 0, None
    for found in [*islice(SIGN_OFF.finditer(text), MANY), None]:
        if found and not closes(text, found):
            continue
        part = text[start:found.start() if found else len(text)].strip(" \n,.!-" if last else " \n")
        words = clean(part)
        if has_words(words) and not (found and not last and GREETING.fullmatch(words)):
            if not last:
                return words, True
            one, others = ONE_WORD.fullmatch(words), CONTACT.sub("", words)  # others: without phone numbers and addresses
            if has_words(others) and (NO_NAME.match(words) or not (one or like_a_name(part.split("\n")[0]))):
                return clean(text[start:found.start() if found else len(text)]).lstrip(" ,.!-"), True
            # After "Thanks" there can be a short message. After "Regards", or with a phone number, it is a signature
            if not (SURE.match(last[0]) or others != words) or (not one and SMALL_WORD.search(others)):
                return words, False
        if found:
            start, last = found.end(), found
    return "", True


def find_older(text: str) -> tuple[int, int] | None:
    """Where the older email starts, and where its From block can start."""
    line = OLDER.search(text)
    sent, subjects = ([m.start() for m in pattern.finditer(text)] for pattern in (SENT, SUBJECT))
    for block in islice(FROM.finditer(text, 0, line.start() if line else len(text)), MANY):
        start, end = block.start(), block.end()
        at = bisect_left(sent, end)
        if at == len(sent):
            break
        way, title = sent[at] - end, bisect_left(subjects, end)
        between = text[end:sent[at]] if way <= FAR else ""
        if way > FAR or (way > NEAR and (title == len(subjects) or subjects[title] - end > 2 * FAR)):
            continue
        if (start == 0 or text[start - 1] == "\n") and not all(HEADER.match(part) for part in between.split("\n")[1:] if part):
            continue  # normal lines stand between them
        return start, start
    return (line.start(), line.end() if line["line"] else line.start()) if line else None


def after_the_block(text: str, subject: str) -> str:
    """The forwarded message: what stands after the From, Sent, To and Subject lines. Empty if they are not there."""
    if (find_older(text) or (1,))[0] != 0 or not FROM.match(text):
        return ""
    title = SUBJECT.search(text, 0, 3 * FAR)
    if not title or "\n" in text[:title.start()]:
        end = text.find("\n", title.end() if title else 0)
        return text[MORE_HEADERS.match(text, end).end():] if end >= 0 else ""
    # The line breaks are lost, so only the subject of this email can tell where the Subject line ends
    text, own = text[title.end():], subject[PREFIXES.match(subject).end():]
    same = re.compile(re.escape(own), re.IGNORECASE).match(text, PREFIXES.match(text).end()) if own else None
    return text[RECEIVERS.match(text, same.end()).end():] if same else text


def without_older(text: str, subject: str) -> str:
    unclear = []  # it could be a name or a short message, so it is kept, together with the forwarded text or the subject
    for _ in range(10):  # a forward can hold another forward
        older = find_older(text)
        words, clear = own_words(text[:older[0]] if older else text)
        if words and clear and not (older and GREETING.fullmatch(words)):
            return " ".join([*unclear, words])
        unclear += [words] if words and not clear else []
        if not older:
            break
        line, text = text[older[0]:older[1]], text[older[1]:].lstrip()
        if line.startswith("_") and (find_older(text) or (1,))[0] != 0:
            continue  # only a line at the top, without an older email below
        if REPLY.match(subject):
            break
        text = after_the_block(text, subject)
    return " ".join([subject, *unclear]) if unclear else ""


def new_message(message: str, subject: str) -> str:
    """Only the new words of an email: without the sign-off, the signature and the older emails. Empty if nothing is left."""
    text = "\n".join(filter(None, map(clean, message.splitlines())))
    if "\n" not in text or not re.search("^>", text, re.MULTILINE):
        return without_older(text, subject)
    words = without_older(QUOTED.sub("", text), subject)
    if not words and not REPLY.match(subject):  # a forward can have ">" on every line
        words = without_older(re.sub("^[> ]+", "", text, flags=re.MULTILINE), subject)
    return words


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
