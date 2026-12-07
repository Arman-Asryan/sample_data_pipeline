"""Pipeline tasks.

Contract shared by every task: ``task(conn, execution_id, ...) -> dict`` that always
contains ``{'success': bool}`` (plus counters / ``error`` when relevant). Tasks never
raise for business or database failures - they roll back, write a FAILED row to
``audit.task_logs`` and return ``{'success': False, ...}`` so the flow can gate the
downstream tasks.

Atomicity: all data changes of one task run in one transaction (connection has
autocommit off). On any exception the transaction is rolled back; the audit rows are
written in their own short transactions so they survive the rollback.
Idempotency: staging is truncate-and-reload, dimensions/facts are MERGE/diff based, so
re-running with the same inputs changes nothing.
"""
from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pyodbc

from logger import get_logger
from pipeline_dimensional_data import config as flow_config
from pipeline_dimensional_data.config import DimensionSpec, StagingTableSpec
from pipeline_dimensional_data.validators import STAGING_MODELS, validate_rows
from utils import chunked, read_excel_sheet, read_sql_file, render_sql

log = get_logger("tasks")

COUNTER_KEYS = ("rows_read", "rows_inserted", "rows_updated", "rows_deleted", "rows_quarantined")
MAX_LOGGED_INVALID_ROWS = 25
UPDATE_CHUNK = 500

# Declares the runtime variables every parametrized .sql script relies on.
SQL_PRELUDE = """\
SET NOCOUNT ON;
SET XACT_ABORT ON;
DECLARE @execution_id UNIQUEIDENTIFIER = ?;
DECLARE @start_date   DATE             = ?;
DECLARE @end_date     DATE             = ?;
DECLARE @now          DATETIME2(3)     = SYSUTCDATETIME();
DECLARE @rows_read INT = 0, @rows_inserted INT = 0, @rows_updated INT = 0, @rows_deleted INT = 0;
"""


class TaskHalt(Exception):
    """Raised inside a task body to abort + roll back while still reporting counters."""

    def __init__(self, message: str, counters: Mapping[str, int] | None = None):
        super().__init__(message)
        self.counters = dict(counters or {})


# --------------------------------------------------------------------------- #
# audit helpers (each runs in its own committed transaction)
# --------------------------------------------------------------------------- #
def register_pipeline_run(conn, execution_id: str, start_date: dt.date, end_date: dt.date) -> None:
    cursor = conn.cursor()
    cursor.execute(
        "INSERT INTO audit.pipeline_runs (execution_id, start_date_param, end_date_param, status) "
        "VALUES (?, ?, ?, 'RUNNING')",
        (execution_id, start_date, end_date),
    )
    conn.commit()


def finish_pipeline_run(conn, execution_id: str, status: str, error_message: str | None = None) -> None:
    if status not in ("SUCCESS", "FAILED"):
        raise ValueError(f"Invalid final run status: {status!r}")
    cursor = conn.cursor()
    cursor.execute(
        "UPDATE audit.pipeline_runs SET status = ?, ended_at = SYSUTCDATETIME(), error_message = ? "
        "WHERE execution_id = ?",
        (status, error_message, execution_id),
    )
    conn.commit()


def log_task_start(conn, execution_id: str, task_name: str, source_table: str | None, target_table: str | None) -> int:
    cursor = conn.cursor()
    cursor.execute(
        "INSERT INTO audit.task_logs (execution_id, task_name, source_table, target_table, status) "
        "OUTPUT INSERTED.task_log_id VALUES (?, ?, ?, ?, 'RUNNING')",
        (execution_id, task_name, source_table, target_table),
    )
    task_log_id = int(cursor.fetchone()[0])
    conn.commit()
    return task_log_id


def log_task_end(conn, task_log_id: int, status: str, counters: Mapping[str, int] | None = None,
                 error_message: str | None = None) -> None:
    counters = counters or {}
    cursor = conn.cursor()
    cursor.execute(
        "UPDATE audit.task_logs SET ended_at = SYSUTCDATETIME(), status = ?, rows_read = ?, rows_inserted = ?, "
        "rows_updated = ?, rows_deleted = ?, rows_quarantined = ?, error_message = ? WHERE task_log_id = ?",
        (status, *(counters.get(key) for key in COUNTER_KEYS), error_message, task_log_id),
    )
    conn.commit()


def log_skipped_task(conn, execution_id: str, task_name: str, source_table: str | None,
                     target_table: str | None, reason: str) -> None:
    cursor = conn.cursor()
    cursor.execute(
        "INSERT INTO audit.task_logs (execution_id, task_name, source_table, target_table, ended_at, status, error_message) "
        "VALUES (?, ?, ?, ?, SYSUTCDATETIME(), 'SKIPPED', ?)",
        (execution_id, task_name, source_table, target_table, reason),
    )
    conn.commit()


# --------------------------------------------------------------------------- #
# task runner: transaction + audit + never-raise contract
# --------------------------------------------------------------------------- #
def _safe_rollback(conn) -> None:
    try:
        conn.rollback()
    except pyodbc.Error:  # connection already dead; nothing more we can do
        log.exception("Rollback failed")


def run_task(
    conn,
    execution_id: str,
    task_name: str,
    source_table: str | None,
    target_table: str | None,
    body: Callable[[Any], Mapping[str, int]],
) -> dict[str, Any]:
    """Execute ``body(cursor) -> counters`` atomically with audit logging."""
    log.info("START %s (source=%s target=%s)", task_name, source_table, target_table)
    try:
        task_log_id = log_task_start(conn, execution_id, task_name, source_table, target_table)
    except Exception as exc:  # cannot even audit -> fail closed
        log.exception("Could not write task start to audit.task_logs for %s", task_name)
        return {"success": False, "task": task_name, "error": f"audit failure: {exc}"}

    counters: dict[str, int] = {}
    try:
        counters = dict(body(conn.cursor()))
        conn.commit()
    except TaskHalt as halt:
        _safe_rollback(conn)
        counters = halt.counters
        return _finish_failed(conn, task_log_id, task_name, counters, str(halt))
    except Exception as exc:  # noqa: BLE001 - contract: tasks report, never raise
        _safe_rollback(conn)
        log.exception("Task %s failed and was rolled back", task_name)
        return _finish_failed(conn, task_log_id, task_name, counters, f"{type(exc).__name__}: {exc}")

    try:
        log_task_end(conn, task_log_id, "SUCCESS", counters)
    except Exception as exc:  # noqa: BLE001
        log.exception("Could not write task end to audit.task_logs for %s", task_name)
        return {"success": False, "task": task_name, "error": f"audit failure: {exc}", **counters}
    log.info("SUCCESS %s %s", task_name, _fmt(counters))
    return {"success": True, "task": task_name, **counters}


def _finish_failed(conn, task_log_id: int, task_name: str, counters: Mapping[str, int], error: str) -> dict[str, Any]:
    log.error("FAILED %s: %s", task_name, error)
    try:
        log_task_end(conn, task_log_id, "FAILED", counters, error[:4000])
    except Exception:  # noqa: BLE001
        log.exception("Could not record failure of %s in audit.task_logs", task_name)
    return {"success": False, "task": task_name, "error": error, **counters}


def _fmt(counters: Mapping[str, int]) -> str:
    return " ".join(f"{key}={counters[key]}" for key in COUNTER_KEYS if counters.get(key) is not None)


# --------------------------------------------------------------------------- #
# 1. staging ingestion
# --------------------------------------------------------------------------- #
def _convert(value: Any, decimal: bool) -> Any:
    if decimal and isinstance(value, (int, float)) and not isinstance(value, bool):
        return round(float(value), 4)
    return value


def load_staging_table(conn, execution_id: str, spec: StagingTableSpec, source_file: str | Path,
                       schema: str = flow_config.DEFAULT_SCHEMA) -> dict[str, Any]:
    """Truncate-and-reload one staging raw table from its worksheet."""

    def body(cursor) -> dict[str, int]:
        columns, rows = read_excel_sheet(source_file, spec.sheet)
        missing = [col for col in spec.columns if col not in columns]
        if missing:
            raise ValueError(f"Sheet {spec.sheet!r} is missing columns: {missing}")
        index = [columns.index(col) for col in spec.columns]
        decimal_flags = [col in spec.decimal_columns for col in spec.columns]
        payload = [
            tuple(_convert(row[i], flag) for i, flag in zip(index, decimal_flags)) for row in rows
        ]

        target = render_sql("[{schema}].[{table}]", schema=schema, table=spec.table)
        cursor.execute(f"TRUNCATE TABLE {target}")
        if payload:
            column_list = ", ".join(f"[{col}]" for col in spec.columns)
            placeholders = ", ".join("?" for _ in spec.columns)
            cursor.fast_executemany = True
            cursor.executemany(f"INSERT INTO {target} ({column_list}) VALUES ({placeholders})", payload)
        return {"rows_read": len(rows), "rows_inserted": len(payload)}

    return run_task(conn, execution_id, f"load_staging:{spec.table}", f"{spec.sheet} (xlsx)", spec.table, body)


# --------------------------------------------------------------------------- #
# 2. Pydantic validation
# --------------------------------------------------------------------------- #
def validate_staging_table(conn, execution_id: str, table: str, max_invalid_ratio: float = 0.20,
                           schema: str = flow_config.DEFAULT_SCHEMA) -> dict[str, Any]:
    """Validate a staging table with its Pydantic model; quarantine bad rows, halt bad batches."""

    def body(cursor) -> dict[str, int]:
        if table not in STAGING_MODELS:
            raise KeyError(f"No validator registered for {table}")
        model, _ = STAGING_MODELS[table]
        columns = list(model.model_fields)
        qualified = render_sql("[{schema}].[{table}]", schema=schema, table=table)
        cursor.execute(f"SELECT {', '.join(f'[{c}]' for c in columns)} FROM {qualified}")
        rows = [dict(zip(columns, record)) for record in cursor.fetchall()]

        result = validate_rows(table, rows)
        counters = {"rows_read": result.rows_read, "rows_quarantined": result.invalid_count}

        for bad in result.invalid[:MAX_LOGGED_INVALID_ROWS]:
            log.warning("VALIDATION %s staging_raw_id_sk=%s key=%s severity=%s -> %s",
                        table, bad.staging_raw_id_sk, bad.key, bad.severity, bad.summary())
        if result.invalid_count > MAX_LOGGED_INVALID_ROWS:
            log.warning("VALIDATION %s: %d further invalid rows not listed (see audit.quarantine)",
                        table, result.invalid_count - MAX_LOGGED_INVALID_ROWS)

        if result.rows_read == 0:
            raise TaskHalt(f"{table} is empty - refusing to continue (a delete-enabled dimension "
                           "would otherwise be wiped)", counters)
        if result.invalid_ratio > max_invalid_ratio:
            raise TaskHalt(
                f"{table}: {result.invalid_count}/{result.rows_read} rows invalid "
                f"({result.invalid_ratio:.1%} > allowed {max_invalid_ratio:.1%}) - batch halted", counters)

        if result.invalid:
            cursor.executemany(
                "INSERT INTO audit.quarantine (execution_id, source_table, staging_raw_id_sk, record_json, error_details) "
                "VALUES (?, ?, ?, ?, ?)",
                [(execution_id, table, bad.staging_raw_id_sk, bad.record_json(), bad.issues_json())
                 for bad in result.invalid],
            )
            for chunk in chunked([bad.staging_raw_id_sk for bad in result.invalid], UPDATE_CHUNK):
                marks = ", ".join("?" for _ in chunk)
                cursor.execute(f"UPDATE {qualified} SET is_quarantined = 1 WHERE staging_raw_id_sk IN ({marks})", chunk)
        log.info("VALIDATION %s: %d valid, %d quarantined", table, result.valid_count, result.invalid_count)
        return counters

    return run_task(conn, execution_id, f"validate_staging:{table}", table, table, body)


# --------------------------------------------------------------------------- #
# 3. parametrized SQL scripts (dimensions, fact, fact_error)
# --------------------------------------------------------------------------- #
def execute_sql_script(cursor, sql_path: str | Path, identifiers: Mapping[str, str], execution_id: str,
                       start_date: dt.date | None, end_date: dt.date | None) -> dict[str, int]:
    """Render + run one parametrized script; returns its rows_* counters.

    Scripts must finish with ``SELECT @rows_read AS rows_read, ...`` (see queries/).
    """
    template = read_sql_file(sql_path)
    script = SQL_PRELUDE + render_sql(template, **identifiers)
    cursor.execute(script, (execution_id, start_date, end_date))

    row = None
    while True:  # skip any non-result-set statements to reach the final counters SELECT
        if cursor.description:
            row = cursor.fetchone()
            break
        if not cursor.nextset():
            break
    if row is None:
        raise RuntimeError(f"{Path(sql_path).name} returned no counters row")
    names = [col[0] for col in cursor.description]
    return {name: int(value or 0) for name, value in zip(names, row)}


def _sql_task(conn, execution_id: str, task_name: str, source_table: str, target_table: str, sql_file: Path,
              identifiers: Mapping[str, str], start_date, end_date) -> dict[str, Any]:
    def body(cursor) -> dict[str, int]:
        return execute_sql_script(cursor, sql_file, identifiers, execution_id, start_date, end_date)

    return run_task(conn, execution_id, task_name, source_table, target_table, body)


def update_dimension(conn, execution_id: str, spec: DimensionSpec, database: str,
                     schema: str = flow_config.DEFAULT_SCHEMA) -> dict[str, Any]:
    identifiers = {"database": database, "schema": schema, "table": spec.target_table}
    if spec.history_table:
        identifiers["history_table"] = spec.history_table
    return _sql_task(conn, execution_id, f"update_dim:{spec.target_table} ({spec.scd_type})",
                     spec.staging_table, spec.target_table, spec.sql_path, identifiers, None, None)


def update_fact(conn, execution_id: str, database: str, start_date: dt.date, end_date: dt.date,
                schema: str = flow_config.DEFAULT_SCHEMA) -> dict[str, Any]:
    identifiers = {"database": database, "schema": schema, "table": flow_config.FACT_TABLE}
    return _sql_task(conn, execution_id, f"update_fact:{flow_config.FACT_TABLE}", flow_config.FACT_SOURCE_TABLE,
                     flow_config.FACT_TABLE, flow_config.QUERIES_DIR / flow_config.FACT_SQL, identifiers,
                     start_date, end_date)


def update_fact_error(conn, execution_id: str, database: str, start_date: dt.date, end_date: dt.date,
                      schema: str = flow_config.DEFAULT_SCHEMA) -> dict[str, Any]:
    identifiers = {"database": database, "schema": schema, "table": flow_config.FACT_ERROR_TABLE}
    return _sql_task(conn, execution_id, f"update_fact_error:{flow_config.FACT_ERROR_TABLE}",
                     flow_config.FACT_SOURCE_TABLE, flow_config.FACT_ERROR_TABLE,
                     flow_config.QUERIES_DIR / flow_config.FACT_ERROR_SQL, identifiers, start_date, end_date)
