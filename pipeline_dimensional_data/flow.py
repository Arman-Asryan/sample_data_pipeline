"""DimensionalDataFlow: sequential, gated orchestration of the whole ETL."""
from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from logger import get_logger, set_execution_id
from pipeline_dimensional_data import config as flow_config
from pipeline_dimensional_data import tasks
from utils import generate_uuid, get_connection, parse_date, parse_db_config, parse_pipeline_settings, validate_identifier

log = get_logger("flow")


@dataclass(frozen=True)
class Step:
    name: str
    source_table: str | None
    target_table: str | None
    run: Callable[[Any], dict[str, Any]]  # takes the connection, returns {'success': bool, ...}


class DimensionalDataFlow:
    """Runs: load staging -> validate (Pydantic) -> dimensions (SCD1-4) -> fact -> fact_error.

    Every step must return ``{'success': True}``; the first ``False`` (or exception) stops the
    run and all remaining steps are recorded as SKIPPED. The run itself is tracked in
    ``audit.pipeline_runs`` under ``self.execution_id``.
    """

    def __init__(
        self,
        db_config: Mapping[str, str] | None = None,
        config_path: str | Path | None = None,
        mode: str | None = None,
        source_file: str | Path | None = None,
        max_invalid_ratio: float | None = None,
        schema: str = flow_config.DEFAULT_SCHEMA,
        connection_factory: Callable[[Mapping[str, str]], Any] | None = None,
    ) -> None:
        self.execution_id: str = generate_uuid()
        set_execution_id(self.execution_id)

        self.db_config = dict(db_config) if db_config else parse_db_config(config_path, mode)
        settings = parse_pipeline_settings(config_path)
        self.source_file = Path(source_file) if source_file else settings["source_file"]
        self.max_invalid_ratio = settings["max_invalid_ratio"] if max_invalid_ratio is None else max_invalid_ratio
        self.schema = validate_identifier(schema)
        self.database = validate_identifier(self.db_config["database"])
        self._connect = connection_factory or (lambda cfg: get_connection(cfg, autocommit=False))

    # ------------------------------------------------------------------ steps
    def build_steps(self, start_date: dt.date, end_date: dt.date) -> list[Step]:
        """Ordered step list. Task functions are looked up on the ``tasks`` module at call time."""
        eid, schema, database = self.execution_id, self.schema, self.database
        steps: list[Step] = []

        for spec in flow_config.STAGING_TABLES:
            steps.append(Step(
                f"load_staging:{spec.table}", f"{spec.sheet} (xlsx)", spec.table,
                lambda conn, spec=spec: tasks.load_staging_table(conn, eid, spec, self.source_file, schema)))
        for spec in flow_config.STAGING_TABLES:
            steps.append(Step(
                f"validate_staging:{spec.table}", spec.table, spec.table,
                lambda conn, spec=spec: tasks.validate_staging_table(
                    conn, eid, spec.table, self.max_invalid_ratio, schema)))
        for dim in flow_config.DIMENSIONS:
            steps.append(Step(
                f"update_dim:{dim.target_table}", dim.staging_table, dim.target_table,
                lambda conn, dim=dim: tasks.update_dimension(conn, eid, dim, database, schema)))
        steps.append(Step(
            f"update_fact:{flow_config.FACT_TABLE}", flow_config.FACT_SOURCE_TABLE, flow_config.FACT_TABLE,
            lambda conn: tasks.update_fact(conn, eid, database, start_date, end_date, schema)))
        steps.append(Step(
            f"update_fact_error:{flow_config.FACT_ERROR_TABLE}", flow_config.FACT_SOURCE_TABLE,
            flow_config.FACT_ERROR_TABLE,
            lambda conn: tasks.update_fact_error(conn, eid, database, start_date, end_date, schema)))
        return steps

    # ------------------------------------------------------------------- exec
    def exec(self, start_date: str | dt.date, end_date: str | dt.date) -> dict[str, Any]:
        """Run the pipeline for orders with OrderDate in [start_date, end_date] (inclusive)."""
        start = parse_date(start_date, "start_date")
        end = parse_date(end_date, "end_date")
        if start > end:
            raise ValueError(f"start_date {start} is after end_date {end}")

        log.info("Pipeline run %s started (window %s .. %s)", self.execution_id, start, end)
        conn = self._connect(self.db_config)
        results: list[dict[str, Any]] = []
        failed: dict[str, Any] | None = None
        try:
            tasks.register_pipeline_run(conn, self.execution_id, start, end)

            for step in self.build_steps(start, end):
                if failed is not None:
                    reason = f"skipped: upstream task {failed['task']} failed"
                    log.warning("SKIP %s (%s)", step.name, reason)
                    self._audit_skip(conn, step, reason)
                    results.append({"success": False, "skipped": True, "task": step.name})
                    continue
                result = self._run_step(conn, step)
                results.append(result)
                if not result.get("success"):
                    failed = result

            if failed is None:
                tasks.finish_pipeline_run(conn, self.execution_id, "SUCCESS")
                log.info("Pipeline run %s finished: SUCCESS", self.execution_id)
            else:
                message = f"{failed['task']}: {failed.get('error', 'task reported failure')}"
                tasks.finish_pipeline_run(conn, self.execution_id, "FAILED", message[:4000])
                log.error("Pipeline run %s finished: FAILED (%s)", self.execution_id, message)
        except Exception as exc:  # run could not be tracked/finished - surface as failure
            log.exception("Pipeline run %s aborted", self.execution_id)
            self._try_mark_failed(conn, f"{type(exc).__name__}: {exc}")
            return {"success": False, "execution_id": self.execution_id, "failed_task": None,
                    "error": f"{type(exc).__name__}: {exc}", "results": results}
        finally:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                log.debug("Connection close failed", exc_info=True)

        return {
            "success": failed is None,
            "execution_id": self.execution_id,
            "failed_task": failed["task"] if failed else None,
            "error": failed.get("error") if failed else None,
            "results": results,
        }

    # ---------------------------------------------------------------- helpers
    def _run_step(self, conn, step: Step) -> dict[str, Any]:
        try:
            result = step.run(conn)
        except Exception as exc:  # noqa: BLE001 - a task violated its no-raise contract
            log.exception("Step %s raised", step.name)
            return {"success": False, "task": step.name, "error": f"{type(exc).__name__}: {exc}"}
        if not isinstance(result, dict) or "success" not in result:
            return {"success": False, "task": step.name, "error": f"task returned invalid result: {result!r}"}
        result.setdefault("task", step.name)
        return result

    def _audit_skip(self, conn, step: Step, reason: str) -> None:
        try:
            tasks.log_skipped_task(conn, self.execution_id, step.name, step.source_table, step.target_table, reason)
        except Exception:  # noqa: BLE001
            log.exception("Could not audit skipped step %s", step.name)

    def _try_mark_failed(self, conn, message: str) -> None:
        try:
            conn.rollback()
            tasks.finish_pipeline_run(conn, self.execution_id, "FAILED", message[:4000])
        except Exception:  # noqa: BLE001 - e.g. run was never registered
            log.debug("Could not mark run as FAILED", exc_info=True)
