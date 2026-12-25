"""The connection to the database: Postgres if DATABASE_URL is set, otherwise the local file orderflow.db.

The address holds a password, so it is never printed. Errors from here say what is wrong without showing any part of it.
"""
import os
import time

from sqlalchemy import create_engine, event, make_url
from sqlalchemy.orm import sessionmaker

LOCAL_FILE = "sqlite:///orderflow.db"
WAITS = (1, 3)  # seconds before the second and the third try

NO_ANSWER = "The database did not answer"
PROBLEMS = [  # words in the error, what we say instead
    ("password authentication failed", "The database refused the user name or password"),
    ("resolve host", "The database host name was not found"),
    ("translate host", "The database host name was not found"),
    ("getaddrinfo", "The database host name was not found"),
    ("does not exist", "The database name or user does not exist"),
    ("quota", "The free limit of the database is used up"),
]


def read_address(text):
    """Turns the address into one for psycopg 3. Neon gives postgresql://, which SQLAlchemy would read as the older psycopg2."""
    text = (text or "").strip() or LOCAL_FILE
    for start in ("postgresql://", "postgres://"):
        if text.startswith(start):
            text = "postgresql+psycopg://" + text[len(start):]
    try:
        url = make_url(text)
    except Exception:  # its own error can show a part of the password
        url = None
    if url is None or url.drivername not in ("postgresql+psycopg", "sqlite"):
        raise ValueError("DATABASE_URL cannot be read. Copy the connection string again, it starts with postgresql://")
    return url


def connect(text):
    """The engine: it opens connections, keeps some ready and checks each one before use."""
    url = read_address(text)
    if url.drivername == "sqlite":
        return create_engine(url)
    # Neon sleeps after 5 quiet minutes and closes every connection. pool_pre_ping replaces a closed one before a page
    # uses it, and pool_recycle does not keep any for longer than 4 minutes.
    # Neon's shared connections (-pooler in the address) do not go well with prepared statements, so those are off.
    engine = create_engine(url, pool_pre_ping=True, pool_recycle=240, connect_args={"connect_timeout": 10, "prepare_threshold": None})

    @event.listens_for(engine, "do_connect")
    def wait_for_wake_up(dialect, _record, args, settings):
        """Neon needs a moment to wake up, so a failed connection is tried again. A wrong password is not."""
        for wait in (*WAITS, 0):
            try:
                return dialect.connect(*args, **settings)
            except dialect.dbapi.Error as error:
                words = str(error).lower()
                problem = next((ours for theirs, ours in PROBLEMS if theirs in words), NO_ANSWER)
            if problem != NO_ANSWER:
                break
            time.sleep(wait)
        raise dialect.dbapi.OperationalError(f"{problem}. Check the database and DATABASE_URL.")  # without the first error, which names the host

    return engine


def is_postgres(db) -> bool:
    return db.get_bind().dialect.name == "postgresql"


engine = connect(os.environ.get("DATABASE_URL"))
Session = sessionmaker(engine)
