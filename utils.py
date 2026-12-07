"""Flow-agnostic helpers: config parsing, DB connections, SQL templating, DDL bootstrap, Excel reading.

Nothing in here knows about the dimensional flow; it can be reused by any pipeline.
"""
from __future__ import annotations

import configparser
import datetime as dt
import os
import re
import uuid
from collections.abc import Iterable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

import pyodbc

PROJECT_ROOT = Path(__file__).resolve().parent
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "sql_server_config.cfg"
INFRASTRUCTURE_DIR = PROJECT_ROOT / "infrastructure_initiation"
DDL_SCRIPTS = ("dimensional_db_creation.sql", "staging_raw_table_creation.sql", "dimensional_db_table_creation.sql")

MODES = ("local", "docker")
DEFAULT_MODE = "local"
AUTH_MODES = ("windows", "sql")

# environment variable -> config key, per mode (separate names so a docker password can never leak into local mode)
_ENV_OVERRIDES = {
    "local": {
        "LOCAL_MSSQL_SERVER": "server", "LOCAL_MSSQL_PORT": "port", "LOCAL_MSSQL_DATABASE": "database",
        "LOCAL_MSSQL_AUTH": "auth", "LOCAL_MSSQL_USER": "username", "LOCAL_MSSQL_PASSWORD": "password",
        "LOCAL_MSSQL_DRIVER": "driver",
    },
    "docker": {
        "MSSQL_SERVER": "server", "MSSQL_PORT": "port", "MSSQL_DATABASE": "database", "MSSQL_AUTH": "auth",
        "MSSQL_USER": "username", "MSSQL_SA_PASSWORD": "password", "MSSQL_DRIVER": "driver",
    },
}
_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
_PLACEHOLDER_RE = re.compile(r"\{(\w+)\}")
_GO_RE = re.compile(r"^\s*GO\s*(?:--.*)?$", re.IGNORECASE | re.MULTILINE)


# --------------------------------------------------------------------------- #
# environment / config
# --------------------------------------------------------------------------- #
def load_env_file(path: str | os.PathLike | None = None) -> dict[str, str]:
    """Load ``KEY=VALUE`` lines from a .env file into ``os.environ`` (never overriding
    variables that are already set). Returns the values that were applied.
    Missing file is not an error: .env is optional."""
    env_path = Path(path) if path else PROJECT_ROOT / ".env"
    applied: dict[str, str] = {}
    if not env_path.is_file():
        return applied
    for raw in env_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip("'\"")
        if key and key not in os.environ:
            os.environ[key] = value
            applied[key] = value
    return applied


def _read_config(path: str | os.PathLike) -> configparser.ConfigParser:
    config_path = Path(path)
    if not config_path.is_file():
        raise FileNotFoundError(f"Config file not found: {config_path}")
    parser = configparser.ConfigParser()
    parser.read(config_path, encoding="utf-8")
    return parser


def resolve_mode(mode: str | None = None, env: Mapping[str, str] | None = None) -> str:
    """Explicit argument > PIPELINE_MODE env var > ``local``."""
    environment = os.environ if env is None else env
    value = (mode or environment.get("PIPELINE_MODE") or DEFAULT_MODE).strip().lower()
    if value not in MODES:
        raise ValueError(f"Unknown mode {value!r}; expected one of {', '.join(MODES)}")
    return value


def parse_db_config(
    path: str | os.PathLike | None = None,
    mode: str | None = None,
    env: Mapping[str, str] | None = None,
    overrides: Mapping[str, Any] | None = None,
) -> dict[str, str]:
    """Parse the ``[local]`` or ``[docker]`` section, applying env-var then explicit overrides.

    Raises FileNotFoundError for a missing file and ValueError for an unknown mode, an empty
    section or missing mandatory settings (``sql`` auth needs a username and a password).
    The returned dict contains the resolved ``mode``.
    """
    resolved_mode = resolve_mode(mode, env)
    parser = _read_config(path or DEFAULT_CONFIG_PATH)
    if not parser.has_section(resolved_mode) or not parser.items(resolved_mode):
        raise ValueError(f"Config has no [{resolved_mode}] settings")

    config = {key: value.strip() for key, value in parser.items(resolved_mode)}
    environment = os.environ if env is None else env
    for env_name, key in _ENV_OVERRIDES[resolved_mode].items():
        if environment.get(env_name):
            config[key] = environment[env_name]
    for key, value in (overrides or {}).items():
        if value is not None:
            config[key] = str(value)

    config["mode"] = resolved_mode
    config["auth"] = (config.get("auth") or "sql").lower()
    if config["auth"] not in AUTH_MODES:
        raise ValueError(f"auth must be one of {', '.join(AUTH_MODES)}, got {config['auth']!r}")

    required = ["server", "database", "driver"] + (["username", "password"] if config["auth"] == "sql" else [])
    missing = [key for key in required if not config.get(key)]
    if missing:
        hint = ""
        if "password" in missing:
            hint = (" (set MSSQL_SA_PASSWORD)" if resolved_mode == "docker"
                    else " (set LOCAL_MSSQL_PASSWORD, or use auth = windows)")
        raise ValueError(f"Missing required SQL Server settings for mode '{resolved_mode}': "
                         f"{', '.join(missing)}{hint}")
    return config


def parse_pipeline_settings(path: str | os.PathLike | None = None) -> dict[str, Any]:
    """Parse the optional ``[pipeline]`` section with defaults applied."""
    parser = _read_config(path or DEFAULT_CONFIG_PATH)
    section = parser["pipeline"] if parser.has_section("pipeline") else {}
    source = Path(section.get("source_file", "data/raw_data_source_19960701_19961231_clean.xlsx"))
    return {
        "source_file": source if source.is_absolute() else PROJECT_ROOT / source,
        "max_invalid_ratio": float(section.get("max_invalid_ratio", 0.20)),
    }


def describe_target(config: Mapping[str, str]) -> str:
    """Human readable, secret-free description of where a config points (for logs)."""
    port = f":{config['port']}" if config.get("port") else ""
    return f"mode={config.get('mode', '?')} server={config['server']}{port} database={config['database']} auth={config.get('auth', 'sql')}"


# --------------------------------------------------------------------------- #
# connections
# --------------------------------------------------------------------------- #
def _odbc_escape(value: str) -> str:
    """Wrap a connection-string value in braces so ';' and '=' are literal."""
    return "{" + value.replace("}", "}}") + "}"


def build_connection_string(config: Mapping[str, str], database: str | None = None) -> str:
    server = config["server"] + (f",{config['port']}" if config.get("port") else "")
    parts = [f"DRIVER={{{config['driver']}}}", f"SERVER={server}", f"DATABASE={database or config['database']}"]
    if config.get("auth", "sql") == "windows":
        parts.append("Trusted_Connection=yes")
    else:
        parts += [f"UID={_odbc_escape(config['username'])}", f"PWD={_odbc_escape(config['password'])}"]
    parts += [f"Encrypt={config.get('encrypt', 'yes')}",
              f"TrustServerCertificate={config.get('trust_server_certificate', 'yes')}"]
    return ";".join(parts) + ";"


def get_connection(
    config: Mapping[str, str], autocommit: bool = False, database: str | None = None
) -> pyodbc.Connection:
    """Open a pyodbc connection. Transactions are explicit unless ``autocommit``."""
    timeout = int(config.get("login_timeout", 30))
    return pyodbc.connect(build_connection_string(config, database), autocommit=autocommit, timeout=timeout)


def run_ddl_scripts(
    config: Mapping[str, str],
    scripts_dir: str | os.PathLike | None = None,
    database: str | None = None,
    scripts: Sequence[str] = DDL_SCRIPTS,
) -> None:
    """Create the database and every table/sequence/schema on the configured server (idempotent).

    This is what the Docker ``sqlserver-init`` job does for the container; local mode runs it
    from Python so a plain SQL Server installation needs no manual setup. The scripts hard-code
    ``ORDER_DDS``; it is replaced by ``database`` (default: the configured database name).
    """
    target = validate_identifier(database or config["database"])
    folder = Path(scripts_dir) if scripts_dir else INFRASTRUCTURE_DIR
    conn = get_connection(config, autocommit=True, database="master")
    try:
        cursor = conn.cursor()
        for name in scripts:
            text = read_sql_file(folder / name).replace("ORDER_DDS", target)
            for batch in split_sql_batches(text):
                cursor.execute(batch)
    finally:
        conn.close()


# --------------------------------------------------------------------------- #
# identifiers / uuids / dates
# --------------------------------------------------------------------------- #
def generate_uuid() -> str:
    """Random UUID4 as a string (used for execution_id)."""
    return str(uuid.uuid4())


def validate_identifier(name: Any) -> str:
    """Allow-list a SQL identifier (database/schema/table). Blocks injection via templating."""
    if not isinstance(name, str) or not _IDENTIFIER_RE.match(name):
        raise ValueError(f"Invalid SQL identifier: {name!r}")
    return name


def parse_date(value: str | dt.date | None, name: str = "date") -> dt.date:
    """Parse ``YYYY-MM-DD`` strictly. ``None``/blank/invalid raises ValueError."""
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    if not value or not str(value).strip():
        raise ValueError(f"{name} is required (format YYYY-MM-DD)")
    try:
        return dt.datetime.strptime(str(value).strip(), "%Y-%m-%d").date()
    except ValueError as exc:
        raise ValueError(f"{name} must be formatted YYYY-MM-DD, got {value!r}") from exc


# --------------------------------------------------------------------------- #
# SQL files and templating
# --------------------------------------------------------------------------- #
def read_sql_file(path: str | os.PathLike) -> str:
    """Read a .sql file as UTF-8. FileNotFoundError if absent, ValueError if empty."""
    sql_path = Path(path)
    if not sql_path.is_file():
        raise FileNotFoundError(f"SQL file not found: {sql_path}")
    text = sql_path.read_text(encoding="utf-8-sig")
    if not text.strip():
        raise ValueError(f"SQL file is empty: {sql_path}")
    return text


def render_sql(template: str, **identifiers: str) -> str:
    """Substitute ``{database}``/``{schema}``/``{table}``-style placeholders.

    Identifiers cannot be bound as query parameters in T-SQL, so each value is
    allow-listed with :func:`validate_identifier`. Unknown placeholders raise
    KeyError so a typo can never reach the database half-rendered.
    """
    safe = {key: validate_identifier(value) for key, value in identifiers.items()}

    def _sub(match: re.Match[str]) -> str:
        key = match.group(1)
        if key not in safe:
            raise KeyError(f"No value supplied for SQL placeholder {{{key}}}")
        return safe[key]

    return _PLACEHOLDER_RE.sub(_sub, template)


def split_sql_batches(script: str) -> list[str]:
    """Split a sqlcmd-style script on ``GO`` separator lines into executable batches."""
    return [batch.strip() for batch in _GO_RE.split(script) if batch.strip()]


# --------------------------------------------------------------------------- #
# data helpers
# --------------------------------------------------------------------------- #
def chunked(items: Sequence[Any] | Iterable[Any], size: int) -> Iterator[list[Any]]:
    if size < 1:
        raise ValueError("chunk size must be >= 1")
    batch: list[Any] = []
    for item in items:
        batch.append(item)
        if len(batch) == size:
            yield batch
            batch = []
    if batch:
        yield batch


def _clean_cell(value: Any) -> Any:
    """Normalise raw Excel cells: strip control-char artefacts, blank string -> None."""
    if isinstance(value, str):
        value = value.replace("_x000D_", "").replace("\r", "").strip()
        return value or None
    if isinstance(value, dt.datetime):
        return value.date() if value.time() == dt.time(0) else value
    return value


def read_excel_sheet(path: str | os.PathLike, sheet_name: str) -> tuple[list[str], list[tuple[Any, ...]]]:
    """Return ``(columns, rows)`` for a worksheet with cells cleaned.

    FileNotFoundError when the workbook is missing; KeyError (with the available
    sheet names) when the sheet is missing; ValueError for an empty sheet.
    """
    from openpyxl import load_workbook  # local import: only needed for staging loads

    workbook_path = Path(path)
    if not workbook_path.is_file():
        raise FileNotFoundError(f"Source workbook not found: {workbook_path}")
    workbook = load_workbook(workbook_path, read_only=True, data_only=True)
    try:
        if sheet_name not in workbook.sheetnames:
            raise KeyError(f"Sheet {sheet_name!r} not in workbook (available: {workbook.sheetnames})")
        iterator = workbook[sheet_name].iter_rows(values_only=True)
        header = next(iterator, None)
        if not header or all(cell is None for cell in header):
            raise ValueError(f"Sheet {sheet_name!r} is empty")
        columns = [str(cell).strip() for cell in header if cell is not None]
        width = len(columns)
        rows = [
            tuple(_clean_cell(cell) for cell in row[:width])
            for row in iterator
            if any(cell is not None for cell in row[:width])
        ]
        return columns, rows
    finally:
        workbook.close()
