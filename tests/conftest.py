"""Says which database the tests use, and gives the Postgres databases back after each test."""
import pytest

import databases


def pytest_report_header():
    return f"database: {'Postgres ' + databases.on_server('SHOW server_version') if databases.POSTGRES else 'SQLite'}"


@pytest.fixture(autouse=True)
def give_back_after_each_test():
    before = databases.in_use[:]
    yield
    databases.give_back([engine for engine in databases.in_use if engine not in before])


def pytest_unconfigure():
    databases.delete_all()
