"""CLI entry point.

    uv run python main.py --start_date=1996-07-01 --end_date=1998-05-31                 # local SQL Server (default)
    uv run python main.py --mode docker --start_date=... --end_date=...                 # SQL Server container via localhost
    docker compose ... --profile app run --rm pipeline --start_date=... --end_date=...  # everything inside Docker
"""
from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Sequence

from logger import get_log_file_path, setup_logger
from utils import describe_target, load_env_file, parse_date, resolve_mode, run_ddl_scripts


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="main.py",
        description="Load the raw data workbook into ORDER_DDS (staging -> validation -> dimensions -> facts).",
    )
    parser.add_argument("--start_date", required=True, metavar="YYYY-MM-DD",
                        help="first OrderDate (inclusive) to load into the fact tables")
    parser.add_argument("--end_date", required=True, metavar="YYYY-MM-DD",
                        help="last OrderDate (inclusive) to load into the fact tables")
    parser.add_argument("--mode", choices=["local", "docker"], default=None,
                        help="local = your installed SQL Server (database + tables are created automatically); "
                             "docker = the SQL Server container only. Default: $PIPELINE_MODE, else local")
    parser.add_argument("--config", default=None, help="path to sql_server_config.cfg (default: repo root)")
    parser.add_argument("--source", default=None, help="path to the source .xlsx (default: from config)")
    parser.add_argument("--log-level", default="INFO", choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        start, end = parse_date(args.start_date, "--start_date"), parse_date(args.end_date, "--end_date")
        if start > end:
            raise ValueError(f"--start_date {start} is after --end_date {end}")
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    load_env_file()  # optional .env (docker password etc.)

    from pipeline_dimensional_data.flow import DimensionalDataFlow  # after env is loaded

    try:
        mode = resolve_mode(args.mode)
        flow = DimensionalDataFlow(config_path=args.config, mode=mode, source_file=args.source)
    except (FileNotFoundError, ValueError) as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2

    logger = setup_logger(flow.execution_id, level=getattr(logging, args.log_level))
    logger.info("Log file: %s", get_log_file_path())
    logger.info("Target: %s", describe_target(flow.db_config))

    if mode == "local":
        # A plain SQL Server installation has no init job: create ORDER_DDS + all objects (idempotent).
        try:
            logger.info("Local mode: ensuring database '%s' and its objects exist (first run also builds Dim_Date)",
                        flow.db_config["database"])
            run_ddl_scripts(flow.db_config)
        except Exception:  # noqa: BLE001
            logger.exception("Could not initialise the local database (needs permission to CREATE DATABASE)")
            return 1

    try:
        result = flow.exec(start, end)
    except Exception:  # noqa: BLE001
        logger.exception("Unhandled error")
        return 1

    if result["success"]:
        logger.info("Run %s succeeded", result["execution_id"])
        return 0
    logger.error("Run %s FAILED at %s: %s", result["execution_id"], result["failed_task"], result["error"])
    return 1


if __name__ == "__main__":
    sys.exit(main())
