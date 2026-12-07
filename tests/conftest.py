"""Shared fixtures: a fake pyodbc connection for DB-free unit tests, plus the helpers
used by the integration tests (seed workbooks, throw-away database)."""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pyodbc  # noqa: E402

from logger import set_execution_id  # noqa: E402


class FakeCursor:
    """Records SQL and answers the handful of statement shapes the tasks issue."""

    def __init__(self, conn: FakeConnection) -> None:
        self.conn = conn
        self.description: list[tuple[str]] | None = None
        self._rows: list[tuple] = []
        self.fast_executemany = False

    def execute(self, sql: str, params: Any = ()) -> FakeCursor:
        self.conn.executed.append((sql, params))
        for marker, error in self.conn.fail_on.items():
            if marker in sql:
                raise error
        self.description, self._rows = None, []
        if "OUTPUT INSERTED.task_log_id" in sql:
            self.description, self._rows = [("task_log_id",)], [(self.conn.next_task_log_id,)]
        elif sql.startswith("SET NOCOUNT ON"):
            names, values = zip(*self.conn.script_counters.items())
            self.description, self._rows = [(n,) for n in names], [tuple(values)]
        elif sql.lstrip().upper().startswith("SELECT") and self.conn.select_rows is not None:
            self.description, self._rows = [("c",)], list(self.conn.select_rows)
        return self

    def executemany(self, sql: str, seq: Any) -> None:
        self.conn.executed.append((sql, list(seq)))
        for marker, error in self.conn.fail_on.items():
            if marker in sql:
                raise error

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)

    def nextset(self) -> bool:
        return False


class FakeConnection:
    def __init__(self) -> None:
        self.executed: list[tuple[str, Any]] = []
        self.commits = 0
        self.rollbacks = 0
        self.closed = False
        self.next_task_log_id = 7
        self.script_counters = {"rows_read": 10, "rows_inserted": 4, "rows_updated": 3, "rows_deleted": 1}
        self.select_rows: list[tuple] | None = None
        self.fail_on: dict[str, Exception] = {}

    def cursor(self) -> FakeCursor:
        return FakeCursor(self)

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1

    def close(self) -> None:
        self.closed = True

    # convenience for assertions
    def statements(self, contains: str) -> list[tuple[str, Any]]:
        return [(sql, params) for sql, params in self.executed if contains in sql]


@pytest.fixture
def fake_conn() -> FakeConnection:
    return FakeConnection()


@pytest.fixture(autouse=True)
def _reset_execution_id():
    set_execution_id(None)
    yield
    set_execution_id(None)


@pytest.fixture
def pyodbc_error() -> type[pyodbc.Error]:
    return pyodbc.Error
