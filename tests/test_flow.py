"""DimensionalDataFlow orchestration: ordering, gating and audit of the run lifecycle."""
from __future__ import annotations

import datetime as dt
from unittest import mock

import pytest

from pipeline_dimensional_data import config, tasks
from pipeline_dimensional_data.flow import DimensionalDataFlow

DB_CONFIG = {"server": "x", "port": "1", "database": "ORDER_DDS", "username": "u", "password": "p",
             "driver": "D"}
N_STEPS = len(config.STAGING_TABLES) * 2 + len(config.DIMENSIONS) + 2


@pytest.fixture
def conn():
    return mock.MagicMock(name="connection")


@pytest.fixture
def calls(monkeypatch):
    """Replace every task with a recorder that succeeds; tests flip individual ones to fail."""
    recorded: list[str] = []
    outcomes: dict[str, dict] = {}

    def make(label_fn):
        def fake(*args, **kwargs):
            label = label_fn(*args, **kwargs)
            recorded.append(label)
            return outcomes.get(label, {"success": True, "task": label})
        return fake

    monkeypatch.setattr(tasks, "load_staging_table", make(lambda c, e, spec, *a, **k: f"load:{spec.table}"))
    monkeypatch.setattr(tasks, "validate_staging_table", make(lambda c, e, table, *a, **k: f"validate:{table}"))
    monkeypatch.setattr(tasks, "update_dimension", make(lambda c, e, spec, *a, **k: f"dim:{spec.target_table}"))
    monkeypatch.setattr(tasks, "update_fact", make(lambda *a, **k: "fact"))
    monkeypatch.setattr(tasks, "update_fact_error", make(lambda *a, **k: "fact_error"))
    for name in ("register_pipeline_run", "finish_pipeline_run", "log_skipped_task"):
        monkeypatch.setattr(tasks, name, mock.Mock(name=name))
    recorded_outcomes = outcomes
    return recorded, recorded_outcomes


def make_flow(conn):
    return DimensionalDataFlow(db_config=DB_CONFIG, source_file="x.xlsx", connection_factory=lambda cfg: conn)


class TestInit:
    def test_generates_execution_id_and_binds_logger(self, conn):
        from logger import get_execution_id

        a, b = make_flow(conn), make_flow(conn)
        assert a.execution_id != b.execution_id and len(a.execution_id) == 36
        assert get_execution_id() == b.execution_id

    def test_rejects_bad_database_name(self, conn):
        with pytest.raises(ValueError):
            DimensionalDataFlow(db_config={**DB_CONFIG, "database": "x;drop"}, connection_factory=lambda c: conn)


class TestExecHappyPath:
    def test_runs_every_step_in_order_and_marks_success(self, conn, calls):
        recorded, _ = calls
        flow = make_flow(conn)
        result = flow.exec("1997-01-01", "1997-12-31")

        assert result["success"] is True and result["failed_task"] is None
        assert len(recorded) == N_STEPS == len(result["results"])

        loads = [r for r in recorded if r.startswith("load:")]
        validates = [r for r in recorded if r.startswith("validate:")]
        dims = [r for r in recorded if r.startswith("dim:")]
        assert recorded == loads + validates + dims + ["fact", "fact_error"]  # strict phase ordering
        assert len(dims) == 8

        tasks.register_pipeline_run.assert_called_once_with(conn, flow.execution_id, dt.date(1997, 1, 1), dt.date(1997, 12, 31))
        tasks.finish_pipeline_run.assert_called_once_with(conn, flow.execution_id, "SUCCESS")
        tasks.log_skipped_task.assert_not_called()
        conn.close.assert_called_once()

    def test_dates_forwarded_to_fact_tasks(self, conn, monkeypatch):
        seen = {}
        monkeypatch.setattr(tasks, "register_pipeline_run", mock.Mock())
        monkeypatch.setattr(tasks, "finish_pipeline_run", mock.Mock())
        monkeypatch.setattr(tasks, "load_staging_table", lambda *a, **k: {"success": True})
        monkeypatch.setattr(tasks, "validate_staging_table", lambda *a, **k: {"success": True})
        monkeypatch.setattr(tasks, "update_dimension", lambda *a, **k: {"success": True})
        monkeypatch.setattr(tasks, "update_fact", lambda c, e, db, s, en, sch: seen.update(fact=(db, s, en)) or {"success": True})
        monkeypatch.setattr(tasks, "update_fact_error", lambda c, e, db, s, en, sch: seen.update(err=(db, s, en)) or {"success": True})
        make_flow(conn).exec("1997-02-01", "1997-02-28")
        expected = ("ORDER_DDS", dt.date(1997, 2, 1), dt.date(1997, 2, 28))
        assert seen == {"fact": expected, "err": expected}


class TestGating:
    @pytest.mark.parametrize("failing,expected_ran", [
        ("load:Staging_Raw_Region", 1),
        ("validate:Staging_Raw_Orders", len(config.STAGING_TABLES) + 9),
        ("dim:Dim_Suppliers_SCD4", len(config.STAGING_TABLES) * 2 + 3),
        ("fact", len(config.STAGING_TABLES) * 2 + len(config.DIMENSIONS) + 1),
    ])
    def test_downstream_tasks_skipped_after_failure(self, conn, calls, failing, expected_ran):
        recorded, outcomes = calls
        outcomes[failing] = {"success": False, "task": failing, "error": "kaput"}
        flow = make_flow(conn)

        result = flow.exec("1997-01-01", "1997-12-31")

        assert result["success"] is False and result["failed_task"] == failing and result["error"] == "kaput"
        assert len(recorded) == expected_ran and recorded[-1] == failing   # nothing ran after the failure
        skipped = [r for r in result["results"] if r.get("skipped")]
        assert len(skipped) == N_STEPS - expected_ran
        assert tasks.log_skipped_task.call_count == len(skipped)
        reason = tasks.log_skipped_task.call_args.args[-1]
        assert failing in reason
        tasks.finish_pipeline_run.assert_called_once()
        args = tasks.finish_pipeline_run.call_args.args
        assert args[2] == "FAILED" and "kaput" in args[3]
        conn.close.assert_called_once()

    def test_fact_error_never_runs_when_fact_fails(self, conn, calls):
        recorded, outcomes = calls
        outcomes["fact"] = {"success": False, "task": "fact"}
        make_flow(conn).exec("1997-01-01", "1997-01-31")
        assert "fact_error" not in recorded

    def test_task_that_raises_is_treated_as_failure(self, conn, calls, monkeypatch):
        recorded, _ = calls
        monkeypatch.setattr(tasks, "update_dimension", mock.Mock(side_effect=RuntimeError("contract broken")))
        result = make_flow(conn).exec("1997-01-01", "1997-12-31")
        assert result["success"] is False and "contract broken" in result["error"]
        assert "fact" not in recorded

    def test_task_returning_garbage_is_failure(self, conn, calls, monkeypatch):
        monkeypatch.setattr(tasks, "load_staging_table", lambda *a, **k: None)
        result = make_flow(conn).exec("1997-01-01", "1997-12-31")
        assert result["success"] is False and "invalid result" in result["error"]


class TestExecEdgeCases:
    @pytest.mark.parametrize("start,end", [(None, "1997-01-01"), ("1997-01-01", None), ("bad", "1997-01-01"),
                                           ("1997-12-31", "1997-01-01")])
    def test_bad_dates_raise_before_touching_the_database(self, start, end):
        factory = mock.Mock()
        flow = DimensionalDataFlow(db_config=DB_CONFIG, source_file="x.xlsx", connection_factory=factory)
        with pytest.raises(ValueError):
            flow.exec(start, end)
        factory.assert_not_called()

    def test_registration_failure_returns_failure_and_closes_connection(self, conn, calls, monkeypatch):
        recorded, _ = calls
        monkeypatch.setattr(tasks, "register_pipeline_run", mock.Mock(side_effect=RuntimeError("no audit schema")))
        result = make_flow(conn).exec("1997-01-01", "1997-12-31")
        assert result["success"] is False and "no audit schema" in result["error"]
        assert recorded == []
        conn.close.assert_called_once()

    def test_connection_failure_propagates(self):
        flow = DimensionalDataFlow(db_config=DB_CONFIG, source_file="x.xlsx",
                                   connection_factory=mock.Mock(side_effect=ConnectionError("down")))
        with pytest.raises(ConnectionError):
            flow.exec("1997-01-01", "1997-12-31")
