"""Empty databases for the tests. SQLite normally, or a real Postgres if TEST_DATABASE_URL is set.

On Postgres each test gets a database named orderflow_test_... that no other test is using. After the test it is used
again, because making a new one is slow. All of them are deleted at the end.
"""
import os
from uuid import uuid4

from sqlalchemy import create_engine, delete, insert, select, text
from sqlalchemy.pool import NullPool, StaticPool

from app.database import read_address
from app.models import Base

SERVER = os.environ.get("TEST_DATABASE_URL")
POSTGRES = bool(SERVER)
in_use, free = [], []  # engines, one for each Postgres database


def on_server(command):
    """Runs one command on the server. Returns the value if there is one."""
    engine = create_engine(read_address(SERVER), poolclass=NullPool, isolation_level="AUTOCOMMIT")
    with engine.connect() as db:
        answer = db.execute(text(command))
        return answer.scalar() if answer.returns_rows else None


def postgres():
    if free:
        engine = free.pop()
    else:
        name = f"orderflow_test_{uuid4().hex[:12]}"
        on_server(f"CREATE DATABASE {name}")
        engine = create_engine(read_address(SERVER).set(database=name), pool_size=2, max_overflow=20, connect_args={"prepare_threshold": None})
    in_use.append(engine)
    return engine


def without_tables(engine):
    with engine.begin() as db:
        db.execute(text("DROP SCHEMA public CASCADE"))
        db.execute(text("CREATE SCHEMA public"))
    return engine


def give_back(engines):
    for engine in engines:
        in_use.remove(engine)
        free.append(engine)


def delete_all():
    for engine in in_use + free:
        engine.dispose()
        on_server(f"DROP DATABASE {engine.url.database} WITH (FORCE)")


def empty():
    return without_tables(postgres()) if POSTGRES else create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})


def copy_of(engine):
    if not POSTGRES:
        new = empty()
        with engine.connect() as ready, new.connect() as copy:
            ready.connection.driver_connection.backup(copy.connection.driver_connection)
        return new
    new = postgres()
    with engine.connect() as ready, new.begin() as copy:
        Base.metadata.create_all(copy)
        for table in reversed(Base.metadata.sorted_tables):
            copy.execute(delete(table))
        for table in Base.metadata.sorted_tables:
            if rows := [dict(row) for row in ready.execute(select(table)).mappings()]:
                copy.execute(insert(table), rows)
                if "id" in table.c:  # new rows continue after the copied ones
                    copy.execute(text(f"SELECT setval(pg_get_serial_sequence('{table.name}', 'id'), max(id)) FROM {table.name}"))
    return new


def for_many(folder):
    """An empty database that several connections can use at the same moment. In SQLite that needs a file."""
    return without_tables(postgres()) if POSTGRES else create_engine(f"sqlite:///{folder / 'test.db'}")
