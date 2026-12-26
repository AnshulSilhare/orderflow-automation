"""Says which database the tests use, gives the Postgres databases back after each test, and names failed tests on GitHub."""
import os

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


def pytest_terminal_summary(terminalreporter):
    """GitHub shows the full log only after signing in. These lines appear on the public page of the run."""
    if os.environ.get("GITHUB_ACTIONS"):
        for report in terminalreporter.getreports("failed") + terminalreporter.getreports("error"):
            crash = getattr(report.longrepr, "reprcrash", None)
            why = (crash.message if crash else str(report.longrepr))[:600].replace("%", "%25").replace("\r", "").replace("\n", "%0A")
            terminalreporter.write_line(f"::error title={report.nodeid.replace(':', '-').replace(',', ' ')}::{why}")
