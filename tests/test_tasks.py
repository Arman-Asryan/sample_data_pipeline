"""tasks.py with a fake pyodbc connection: success paths, rollback/error paths, edge cases."""
from __future__ import annotations

import datetime as dt
from decimal import Decimal
from unittest import mock

import pyodbc
import pytest

from pipeline_dimensional_data import config, tasks
from pipeline_dimensional_data.config import DimensionSpec, StagingTableSpec

EID = "11111111-1111-1111-1111-111111111111"
START, END = dt.date(1997, 1, 1), dt.date(1997, 12, 31)


def status_updates(conn):
    """The final status written by log_task_end / audit updates."""
    return [params[0] for sql, params in conn.statements("UPDATE audit.task_logs")]


class TestRunTask:
    def test_success_commits_and_audits(self, fake_conn):
        result = tasks.run_task(fake_conn, EID, "t", "src", "tgt", lambda cur: {"rows_read": 5, "rows_inserted": 5})
        assert result == {"success": True, "task": "t", "rows_read": 5, "rows_inserted": 5}
        assert fake_conn.rollbacks == 0
        assert status_updates(fake_conn) == ["SUCCESS"]
        start_sql, start_params = fake_conn.statements("INSERT INTO audit.task_logs")[0]
        assert start_params == (EID, "t", "src", "tgt")

    def test_pyodbc_error_rolls_back_and_reports(self, fake_conn):
        def body(cur):
            raise pyodbc.Error("42000", "boom")

        result = tasks.run_task(fake_conn, EID, "t", None, None, body)
        assert result["success"] is False and "boom" in result["error"]
        assert fake_conn.rollbacks == 1
        assert status_updates(fake_conn) == ["FAILED"]

    def test_task_halt_keeps_counters(self, fake_conn):
        def body(cur):
            raise tasks.TaskHalt("too many", {"rows_read": 9, "rows_quarantined": 8})

        result = tasks.run_task(fake_conn, EID, "t", None, None, body)
        assert result["success"] is False and result["rows_quarantined"] == 8
        _, params = fake_conn.statements("UPDATE audit.task_logs")[0]
        assert params[0] == "FAILED" and params[1] == 9 and params[5] == 8

    def test_audit_start_failure_fails_closed(self, fake_conn):
        fake_conn.fail_on["INSERT INTO audit.task_logs"] = pyodbc.Error("08S01", "link down")
        body = mock.Mock(return_value={})
        result = tasks.run_task(fake_conn, EID, "t", None, None, body)
        assert result["success"] is False and "audit failure" in result["error"]
        body.assert_not_called()

    def test_rollback_failure_is_swallowed(self, fake_conn):
        fake_conn.rollback = mock.Mock(side_effect=pyodbc.Error("08S01", "dead"))
        result = tasks.run_task(fake_conn, EID, "t", None, None, mock.Mock(side_effect=RuntimeError("x")))
        assert result["success"] is False


class TestAuditHelpers:
    def test_register_and_finish(self, fake_conn):
        tasks.register_pipeline_run(fake_conn, EID, START, END)
        tasks.finish_pipeline_run(fake_conn, EID, "SUCCESS")
        assert fake_conn.commits == 2
        assert fake_conn.statements("audit.pipeline_runs")[0][1] == (EID, START, END)

    def test_finish_rejects_bad_status(self, fake_conn):
        with pytest.raises(ValueError):
            tasks.finish_pipeline_run(fake_conn, EID, "RUNNING")

    def test_register_propagates_pyodbc_error(self, fake_conn):
        fake_conn.fail_on["audit.pipeline_runs"] = pyodbc.IntegrityError("23000", "dup")
        with pytest.raises(pyodbc.Error):
            tasks.register_pipeline_run(fake_conn, EID, START, END)

    def test_log_skipped(self, fake_conn):
        tasks.log_skipped_task(fake_conn, EID, "t", "s", "d", "because")
        sql, params = fake_conn.statements("SKIPPED")[0]
        assert params == (EID, "t", "s", "d", "because")


class TestExecuteSqlScript:
    def test_renders_binds_params_and_reads_counters(self, fake_conn, tmp_path):
        sql = tmp_path / "q.sql"
        sql.write_text("SELECT 1 FROM [{database}].[{schema}].[{table}];", encoding="utf-8")
        counters = tasks.execute_sql_script(
            fake_conn.cursor(), sql, {"database": "ORDER_DDS", "schema": "dbo", "table": "Dim_X"}, EID, START, END)
        assert counters == {"rows_read": 10, "rows_inserted": 4, "rows_updated": 3, "rows_deleted": 1}
        executed_sql, params = fake_conn.executed[0]
        assert executed_sql.startswith("SET NOCOUNT ON") and "[ORDER_DDS].[dbo].[Dim_X]" in executed_sql
        assert params == (EID, START, END)

    def test_null_dates_are_passed_through_for_dimensions(self, fake_conn, tmp_path):
        sql = tmp_path / "q.sql"
        sql.write_text("SELECT 1;", encoding="utf-8")
        tasks.execute_sql_script(fake_conn.cursor(), sql, {}, EID, None, None)
        assert fake_conn.executed[0][1] == (EID, None, None)

    def test_missing_sql_file(self, fake_conn, tmp_path):
        with pytest.raises(FileNotFoundError):
            tasks.execute_sql_script(fake_conn.cursor(), tmp_path / "nope.sql", {}, EID, None, None)

    def test_script_without_counters_row(self, fake_conn, tmp_path):
        sql = tmp_path / "q.sql"
        sql.write_text("SELECT 1;", encoding="utf-8")
        fake_conn.script_counters = {}
        with mock.patch.object(tasks, "SQL_PRELUDE", "-- no counters\n"):
            with pytest.raises(RuntimeError, match="no counters"):
                tasks.execute_sql_script(fake_conn.cursor(), sql, {}, EID, None, None)

    def test_every_shipped_script_has_a_counters_select_and_balanced_placeholders(self):
        import re

        scripts = sorted(config.QUERIES_DIR.glob("update_*.sql"))
        assert len(scripts) == 10
        for script in scripts:
            text = script.read_text(encoding="utf-8")
            assert "@rows_read AS rows_read" in text, script.name
            assert set(re.findall(r"\{(\w+)\}", text)) <= {"database", "schema", "table", "history_table"}, script.name


class TestSqlTasks:
    def test_update_dimension_success(self, fake_conn):
        spec = config.DIMENSIONS[0]
        result = tasks.update_dimension(fake_conn, EID, spec, "ORDER_DDS")
        assert result["success"] is True and result["rows_inserted"] == 4
        assert fake_conn.commits >= 2
        script_sql = fake_conn.statements("SET NOCOUNT ON")[0][0]
        assert "[ORDER_DDS].[dbo].[Dim_Region_SCD1]" in script_sql

    def test_update_dimension_passes_history_table(self, fake_conn):
        spec = next(d for d in config.DIMENSIONS if d.history_table)
        assert tasks.update_dimension(fake_conn, EID, spec, "ORDER_DDS")["success"] is True
        assert "[Dim_Suppliers_SCD4_History]" in fake_conn.statements("SET NOCOUNT ON")[0][0]

    def test_update_dimension_sql_error_rolls_back(self, fake_conn):
        fake_conn.fail_on["SET NOCOUNT ON"] = pyodbc.ProgrammingError("42S02", "Invalid object name")
        result = tasks.update_dimension(fake_conn, EID, config.DIMENSIONS[0], "ORDER_DDS")
        assert result["success"] is False and "Invalid object name" in result["error"]
        assert fake_conn.rollbacks == 1

    def test_update_dimension_missing_sql_file(self, fake_conn):
        spec = DimensionSpec("X", "SCD1", "Staging_Raw_X", "Dim_X", "does_not_exist.sql")
        result = tasks.update_dimension(fake_conn, EID, spec, "ORDER_DDS")
        assert result["success"] is False and "FileNotFoundError" in result["error"]
        assert fake_conn.rollbacks == 1

    @pytest.mark.parametrize("database", ["", None, "a;DROP DATABASE x", "has space"])
    def test_invalid_database_name_is_rejected(self, fake_conn, database):
        result = tasks.update_fact(fake_conn, EID, database, START, END)
        assert result["success"] is False and "Invalid SQL identifier" in result["error"]
        assert not fake_conn.statements("SET NOCOUNT ON")

    def test_update_fact_and_error_pass_window(self, fake_conn):
        assert tasks.update_fact(fake_conn, EID, "ORDER_DDS", START, END)["success"]
        assert tasks.update_fact_error(fake_conn, EID, "ORDER_DDS", START, END)["success"]
        for sql, params in fake_conn.statements("SET NOCOUNT ON"):
            assert params == (EID, START, END)


class TestLoadStaging:
    SPEC = StagingTableSpec("Shippers", "Staging_Raw_Shippers", ("ShipperID", "CompanyName", "Phone"))

    def test_truncates_then_bulk_inserts(self, fake_conn):
        with mock.patch.object(tasks, "read_excel_sheet",
                               return_value=(["ShipperID", "CompanyName", "Phone", "Extra"],
                                             [(1, "A", "1", "x"), (2, "B", None, "y")])):
            result = tasks.load_staging_table(fake_conn, EID, self.SPEC, "file.xlsx")
        assert result["success"] and result["rows_inserted"] == 2
        statements = [sql for sql, _ in fake_conn.executed]
        assert any(s.startswith("TRUNCATE TABLE [dbo].[Staging_Raw_Shippers]") for s in statements)
        insert_sql, payload = fake_conn.statements("INSERT INTO [dbo].[Staging_Raw_Shippers]")[0]
        assert "[ShipperID], [CompanyName], [Phone]" in insert_sql
        assert payload == [(1, "A", "1"), (2, "B", None)]

    def test_rounds_decimal_columns(self, fake_conn):
        spec = StagingTableSpec("OrderDetails", "Staging_Raw_OrderDetails",
                                ("OrderID", "UnitPrice", "Discount"), decimal_columns=("UnitPrice", "Discount"))
        with mock.patch.object(tasks, "read_excel_sheet",
                               return_value=(["OrderID", "UnitPrice", "Discount"], [(1, 14.0, 0.05000000074505806)])):
            tasks.load_staging_table(fake_conn, EID, spec, "f.xlsx")
        assert fake_conn.statements("INSERT INTO [dbo].[Staging_Raw_OrderDetails]")[0][1] == [(1, 14.0, 0.05)]

    def test_empty_sheet_still_truncates(self, fake_conn):
        with mock.patch.object(tasks, "read_excel_sheet", return_value=(["ShipperID", "CompanyName", "Phone"], [])):
            result = tasks.load_staging_table(fake_conn, EID, self.SPEC, "f.xlsx")
        assert result["success"] and result["rows_inserted"] == 0
        assert not fake_conn.statements("INSERT INTO [dbo].[Staging_Raw_Shippers]")

    def test_missing_columns_fail(self, fake_conn):
        with mock.patch.object(tasks, "read_excel_sheet", return_value=(["ShipperID"], [(1,)])):
            result = tasks.load_staging_table(fake_conn, EID, self.SPEC, "f.xlsx")
        assert result["success"] is False and "missing columns" in result["error"]
        assert fake_conn.rollbacks == 1

    def test_missing_workbook(self, fake_conn, tmp_path):
        result = tasks.load_staging_table(fake_conn, EID, self.SPEC, tmp_path / "nope.xlsx")
        assert result["success"] is False and "FileNotFoundError" in result["error"]

    def test_database_error_during_insert_rolls_back(self, fake_conn):
        fake_conn.fail_on["INSERT INTO [dbo].[Staging_Raw_Shippers]"] = pyodbc.Error("22001", "truncation")
        with mock.patch.object(tasks, "read_excel_sheet", return_value=(["ShipperID", "CompanyName", "Phone"], [(1, "A", "1")])):
            result = tasks.load_staging_table(fake_conn, EID, self.SPEC, "f.xlsx")
        assert result["success"] is False and fake_conn.rollbacks == 1


class TestValidateStaging:
    @staticmethod
    def detail_row(i, **kw):
        row = {"staging_raw_id_sk": i, "OrderID": 1, "ProductID": i, "UnitPrice": Decimal("5"), "Quantity": 2,
               "Discount": Decimal("0")}
        row.update(kw)
        return tuple(row[c] for c in ("staging_raw_id_sk", "OrderID", "ProductID", "UnitPrice", "Quantity", "Discount"))

    def test_all_valid(self, fake_conn):
        fake_conn.select_rows = [self.detail_row(1), self.detail_row(2)]
        result = tasks.validate_staging_table(fake_conn, EID, "Staging_Raw_OrderDetails")
        assert result["success"] and result["rows_read"] == 2 and result["rows_quarantined"] == 0
        assert not fake_conn.statements("audit.quarantine")

    def test_invalid_rows_quarantined_and_flagged(self, fake_conn):
        rows = [self.detail_row(i) for i in range(1, 10)] + [self.detail_row(10, Quantity=0)]
        fake_conn.select_rows = rows
        result = tasks.validate_staging_table(fake_conn, EID, "Staging_Raw_OrderDetails", max_invalid_ratio=0.2)
        assert result["success"] and result["rows_quarantined"] == 1
        _, payload = fake_conn.statements("INSERT INTO audit.quarantine")[0]
        assert payload[0][:3] == (EID, "Staging_Raw_OrderDetails", 10) and "Quantity" in payload[0][4]
        update_sql, params = fake_conn.statements("SET is_quarantined = 1")[0]
        assert params == [10]

    def test_ratio_over_threshold_halts_and_rolls_back(self, fake_conn):
        fake_conn.select_rows = [self.detail_row(1), self.detail_row(2, Quantity=0)]
        result = tasks.validate_staging_table(fake_conn, EID, "Staging_Raw_OrderDetails", max_invalid_ratio=0.2)
        assert result["success"] is False and "halted" in result["error"]
        assert result["rows_quarantined"] == 1 and fake_conn.rollbacks == 1
        assert not fake_conn.statements("SET is_quarantined = 1")

    def test_empty_table_halts(self, fake_conn):
        fake_conn.select_rows = []
        result = tasks.validate_staging_table(fake_conn, EID, "Staging_Raw_OrderDetails")
        assert result["success"] is False and "empty" in result["error"]

    def test_unknown_table(self, fake_conn):
        result = tasks.validate_staging_table(fake_conn, EID, "Staging_Raw_Nope")
        assert result["success"] is False and "KeyError" in result["error"]

    def test_database_error_is_reported(self, fake_conn):
        fake_conn.fail_on["FROM [dbo].[Staging_Raw_OrderDetails]"] = pyodbc.Error("42S02", "no table")
        result = tasks.validate_staging_table(fake_conn, EID, "Staging_Raw_OrderDetails")
        assert result["success"] is False and fake_conn.rollbacks == 1
