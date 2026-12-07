# DS 206 – Group Project #2: Dimensional Data Pipeline (ORDER_DDS)

A production-style ETL that loads the Northwind-style `raw_data_source_*.xlsx` into a **SQL Server**
dimensional data store (`ORDER_DDS`) running in **Docker**. Python 3.12, managed with **uv**.

```
raw_data_source_*.xlsx ──► staging_raw tables ──► Pydantic validation ──► dimensions (SCD1-4) ──► Fact_Orders
                          (truncate+reload)      quarantine / halt                               └► Fact_Error
                                   every step is transactional and logged to audit.* and logs/*.txt
```

**Implemented variation (Table 3): Groups 1 / 3 / 6**

| Dimension / Fact | Type | Notes |
|---|---|---|
| `Dim_Categories_SCD1` | SCD1 + delete | overwrite; members missing from source are deleted |
| `Dim_Customers_SCD2` | SCD2 | `Customer_TABLE_SK` per version + `Customer_DURABLE_SK`; `ValidFrom` / `ValidTo` (NULL = current) / `IsCurrent` |
| `Dim_Employees_SCD1` | SCD1 + delete | |
| `Dim_Products_SCD2` | SCD2 | tracked: name, supplier, category, qty/unit, price, discontinued |
| `Dim_Region_SCD1` | SCD1 | |
| `Dim_Shippers_SCD1` | SCD1 | |
| `Dim_Suppliers_SCD4` | SCD4 | current table + `Dim_Suppliers_SCD4_History` |
| `Dim_Territories_SCD3` | SCD3 (SCD1 MERGE incl. delete + prior value) | `TerritoryDescription_Current / _Prior` |
| `Dim_Date` | static calendar | `1900-01-01 … 9999-12-31` (2.96 M rows), generated once by the DDL, never refreshed; key `Date_SK` = `yyyymmdd` |
| `Fact_Orders` | SNAPSHOT | grain = order line (`OrderID`+`ProductID`), MERGE per date window |
| `Fact_Error` | – | lines that could not enter the fact (missing/invalid natural keys) |

---

## 0. Quick start - the four demo runs (local and Docker, separately)

The two modes are **independent**: different SQL Server, different database. Local mode writes to your installed instance
(`ORDER_DDS`, Windows login); Docker mode writes to the `ds206-sqlserver` container (`localhost,14333`, login `sa`,
`ORDER_DDS_DOCKER`). Run everything from the repository root in PowerShell (Git-Bash/WSL: same commands, see the note below).

The data is split into four workbooks named `raw_data_source_<start>_<end>_<label>.xlsx` (dates `YYYYMMDD` = the order-date interval).
Run them **in this order**:

| Run | File (in `data/`) | `--start_date` | `--end_date` | Expected |
|---|---|---|---|---|
| 1 | `raw_data_source_19960701_19961231_clean.xlsx` | 1996-07-01 | 1996-12-31 | `SUCCESS`, nothing quarantined |
| 2 | `raw_data_source_19970101_19970430_bad_under_threshold.xlsx` | 1997-01-01 | 1997-04-30 | `SUCCESS`, bad rows quarantined |
| 3 | `raw_data_source_19970501_19970930_bad_under_threshold.xlsx` | 1997-05-01 | 1997-09-30 | `SUCCESS`, bad rows quarantined, SCD changes |
| 4 | `raw_data_source_19971001_19981231_bad_beyond_threshold.xlsx` | 1997-10-01 | 1998-12-31 | **circuit breaker**: exit code 1, nothing loaded |

### 0.1 Local SQL Server (no Docker)

Prerequisites: SQL Server running, ODBC Driver 18, a Windows login allowed to `CREATE DATABASE`; `[local]` in `sql_server_config.cfg`
points at your instance (default `localhost`, `port` empty; named instance e.g. `localhost\SQLEXPRESS`).

```powershell
uv sync

# (optional) create the database + tables yourself; otherwise main.py does exactly this on the first run (idempotent)
sqlcmd -S localhost -E -C -I -b -i infrastructure_initiation\dimensional_db_creation.sql
sqlcmd -S localhost -E -C -I -b -i infrastructure_initiation\staging_raw_table_creation.sql
sqlcmd -S localhost -E -C -I -b -i infrastructure_initiation\dimensional_db_table_creation.sql

# the four runs (the first one takes ~1 min: Dim_Date is generated once)
uv run python main.py --mode local --source data/raw_data_source_19960701_19961231_clean.xlsx               --start_date 1996-07-01 --end_date 1996-12-31
uv run python main.py --mode local --source data/raw_data_source_19970101_19970430_bad_under_threshold.xlsx --start_date 1997-01-01 --end_date 1997-04-30
uv run python main.py --mode local --source data/raw_data_source_19970501_19970930_bad_under_threshold.xlsx --start_date 1997-05-01 --end_date 1997-09-30
uv run python main.py --mode local --source data/raw_data_source_19971001_19981231_bad_beyond_threshold.xlsx  --start_date 1997-10-01 --end_date 1998-12-31   # exit code 1

# inspect the last run (tasks, quarantined rows, Fact_Error) in database ORDER_DDS
sqlcmd -S localhost -E -C -I -d ORDER_DDS -i docker\inspect_last_run.sql

# wipe the local database completely
sqlcmd -S localhost -E -C -Q "ALTER DATABASE ORDER_DDS SET SINGLE_USER WITH ROLLBACK IMMEDIATE; DROP DATABASE ORDER_DDS"
```

### 0.2 Docker (container only - your local SQL Server is never touched)

Prerequisites: Docker Desktop running; `Copy-Item .env.example .env` and set a strong `MSSQL_SA_PASSWORD` in `.env`.

```powershell
# start SQL Server; the init job creates ORDER_DDS_DOCKER (wait for "ORDER_DDS_DOCKER initialised successfully", ~1 min)
docker compose --env-file .env -f docker/docker-compose.yml up -d
docker compose --env-file .env -f docker/docker-compose.yml logs -f sqlserver-init      # Ctrl+C when finished

# build the pipeline image (repeat after any code or data change)
docker compose --env-file .env -f docker/docker-compose.yml --profile app build pipeline

# the four runs
$R = "docker compose --env-file .env -f docker/docker-compose.yml --profile app run --rm pipeline"
Invoke-Expression "$R --source=data/raw_data_source_19960701_19961231_clean.xlsx               --start_date=1996-07-01 --end_date=1996-12-31"
Invoke-Expression "$R --source=data/raw_data_source_19970101_19970430_bad_under_threshold.xlsx --start_date=1997-01-01 --end_date=1997-04-30"
Invoke-Expression "$R --source=data/raw_data_source_19970501_19970930_bad_under_threshold.xlsx --start_date=1997-05-01 --end_date=1997-09-30"
Invoke-Expression "$R --source=data/raw_data_source_19971001_19981231_bad_beyond_threshold.xlsx  --start_date=1997-10-01 --end_date=1998-12-31"   # exit code 1

# inspect the last run in database ORDER_DDS_DOCKER
Get-Content docker\inspect_last_run.sql | docker exec -i ds206-sqlserver sh -c '/opt/mssql-tools18/bin/sqlcmd -S localhost -U sa -P "$MSSQL_SA_PASSWORD" -C -I -W -s" | " -d ORDER_DDS_DOCKER'

# wipe the container and its data completely
docker compose --env-file .env -f docker/docker-compose.yml --profile app down -v
```
For an IDE / SSMS use server `localhost,14333`, login `sa`, the `.env` password, database `ORDER_DDS_DOCKER`, *trust server certificate*.

### 0.3 What you should see (both modes, after all four runs)

`audit.pipeline_runs`: 3 x `SUCCESS` + 1 x `FAILED`; `audit.quarantine` = 27 rows; `Fact_Orders` = 116; `Fact_Error` = 14.
Run 4 fails on purpose: 2 of 3 Shippers are invalid (67 % > the 20 % limit), validation halts, every later task is `SKIPPED`
and nothing is written. To tell the servers apart run `SELECT @@SERVERNAME, DB_NAME();` (container id + `ORDER_DDS_DOCKER` vs your machine name + `ORDER_DDS`).
Details of every planted defect and the SCD changes: section 4b.

*Git-Bash / WSL:* use `R="docker compose --env-file .env -f docker/docker-compose.yml --profile app run --rm pipeline"` and `$R --source=... --start_date=... --end_date=...`;
in Git-Bash prefix `docker exec` commands with `MSYS_NO_PATHCONV=1` and use `< docker/inspect_last_run.sql` instead of `Get-Content`.

---

## 1. Repository layout

```
main.py                         CLI entry point
utils.py                        flow-agnostic helpers (config, connections, SQL templating, Excel)
logger.py                       structured file logger (execution_id on every record)
sql_server_config.cfg           DB connection + pipeline settings (password via env, never in the file)
requirements.txt                pinned dependencies (exported from uv.lock)
pyproject.toml / uv.lock        uv project definition + lockfile
.env.example                    template for local secrets (copy to .env)
data/raw_data_source_{1..4}_*.xlsx four demo input files: clean / bad under threshold x2 / bad over threshold (see 4b)
docker/                         docker-compose.yml, init_db.sh, Dockerfile.pipeline
infrastructure_initiation/      static DDL: database, staging tables, dimensional + audit tables
pipeline_dimensional_data/
    flow.py                     DimensionalDataFlow orchestration
    tasks.py                    atomic tasks + audit logging
    validators.py               Pydantic staging models + validation logic
    config.py                   what to load, in which order
    queries/                    parametrized T-SQL (update_dim_*.sql, update_fact*.sql)
logs/                           logs_dimensional_data_pipeline.txt
tests/                          pytest suite (unit + integration)
tools/make_sample_data.py       builds the four demo files in data/ from tools/raw_data_source_original.xlsx
```

---

## 2. Setup - two independent modes

**The two modes are different servers *and* different databases:** local = your installed instance (database `ORDER_DDS`, Windows auth);
docker = the `ds206-sqlserver` container (`localhost,14333`, login `sa`, database `ORDER_DDS_DOCKER`). Run `SELECT @@SERVERNAME, DB_NAME()` in a client to see which one you are on
(the container's server name is its container id, your installation shows your machine name).

| | **local** (default) | **docker** |
|---|---|---|
| Command | `uv run python main.py --start_date=... --end_date=...` | `docker compose ... --profile app run --rm pipeline --start_date=... --end_date=...` |
| SQL Server used | **your installed SQL Server** | the `ds206-sqlserver` container only |
| Database creation | automatic: `ORDER_DDS` + every table/sequence/schema is created (idempotent) on each run, then updated | automatic: the `sqlserver-init` job runs the same DDL when the container starts, creating **`ORDER_DDS_DOCKER`** |
| Authentication | Windows (integrated) by default | SQL login `sa` + `MSSQL_SA_PASSWORD` |
| Where it connects | `localhost` (shared memory / named pipes / TCP, whatever the instance offers) | inside Docker: `sqlserver:1433`; from your host (IDE): `localhost:14333` |
| Touches the other one? | never | never - the container cannot see your local instance and the docker profile never reads `[local]` |

Selection order: `--mode local|docker` > env `PIPELINE_MODE` > `local`. The compose `pipeline` service sets `PIPELINE_MODE=docker`,
so the containerized run can only ever reach the container. Every run logs its target
(`Target: mode=local server=localhost database=ORDER_DDS auth=windows`). `uv run python main.py --mode docker ...` is also possible: it runs
Python on the host but talks to the container (`localhost:14333`), never to the local instance.

Prerequisites: **[uv](https://docs.astral.sh/uv/)** and the **Microsoft ODBC Driver 18 for SQL Server** for any run that starts Python on
your machine (local mode, `--mode docker`, tests). **Docker** (Desktop or Engine + Compose v2) for docker mode - which itself needs nothing else (see §4).

### 2.1 Python environment (uv)

```bash
uv sync                       # creates .venv with Python 3.12 + all pinned deps (incl. pytest)
```
No uv? `python -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt` works too.

ODBC driver install (one-off):
* **Windows** - https://learn.microsoft.com/sql/connect/odbc/download-odbc-driver-for-sql-server
* **macOS** - `brew tap microsoft/mssql-release && brew install msodbcsql18`
* **Linux / WSL (Ubuntu/Debian)** - follow https://learn.microsoft.com/sql/connect/odbc/linux-mac/installing-the-microsoft-odbc-driver-for-sql-server

### 2.2 Local mode - your own SQL Server

Nothing to set up beyond having SQL Server running and an account that may `CREATE DATABASE` (the default Windows login of a developer
install is sysadmin). Then simply:

```bash
uv run python main.py --start_date=1996-01-01 --end_date=1998-12-31
```
The first run creates `ORDER_DDS` (takes ~1 min because the 2.96 M-row `Dim_Date` is generated once); later runs only update it.
Settings live in the `[local]` section of `sql_server_config.cfg`:
* default instance: `server = localhost`, **leave `port` empty** (works even when TCP/IP is disabled and only shared memory is on);
* named instance: `server = localhost\SQLEXPRESS`; TCP-enabled instance: set `port = 1433`;
* SQL authentication instead of Windows: `auth = sql` and set `LOCAL_MSSQL_USER` / `LOCAL_MSSQL_PASSWORD`.

Environment overrides: `LOCAL_MSSQL_SERVER`, `_PORT`, `_DATABASE`, `_AUTH`, `_USER`, `_PASSWORD`, `_DRIVER`. In SSMS the database appears under your
instance as `ORDER_DDS`.

### 2.3 Docker mode - SQL Server in a container

```bash
cp .env.example .env          # Windows PowerShell: Copy-Item .env.example .env
#   edit MSSQL_SA_PASSWORD (>= 8 chars, upper+lower+digit+symbol)
docker compose --env-file .env -f docker/docker-compose.yml up -d
docker compose --env-file .env -f docker/docker-compose.yml logs sqlserver-init     # "ORDER_DDS_DOCKER initialised successfully"
```

What happens:
1. `sqlserver` - SQL Server 2022 (Developer) with a named volume, health-checked, published on host port **14333**
   (deliberately not 1433, which a local installation may use; change with `MSSQL_PORT`).
2. `sqlserver-init` - one-shot job that waits for health, then `init_db.sh` runs, in order,
   `dimensional_db_creation.sql` -> `staging_raw_table_creation.sql` -> `dimensional_db_table_creation.sql`.
   All scripts are **idempotent** (safe to re-run; re-run with `docker compose ... up sqlserver-init`).

Platform notes: the image is x86-64. On Apple-silicon / ARM hosts Docker runs it through emulation
(`MSSQL_PLATFORM=linux/amd64`, the default; enable Rosetta/emulation in Docker Desktop). Reset everything: `docker compose ... down -v`.
Settings: `[docker]` section; env overrides `MSSQL_SERVER`, `MSSQL_PORT`, `MSSQL_DATABASE`, `MSSQL_USER`, `MSSQL_SA_PASSWORD` (the password is only
ever read from the environment / `.env`, never from the file).

### 2.4 Shared settings

`[pipeline]` section: `source_file` (default `data/raw_data_source_19960701_19961231_clean.xlsx`) and `max_invalid_ratio` (default `0.20`).

---

## 3. Running the pipeline

```bash
uv run python main.py --start_date=1996-07-01 --end_date=1998-05-31                 # local SQL Server (default mode)
uv run python main.py --mode docker --start_date=... --end_date=...                 # container, from the host
docker compose --env-file .env -f docker/docker-compose.yml --profile app run --rm pipeline --start_date=... --end_date=...   # all in Docker
```

| Argument | Meaning |
|---|---|
| `--start_date YYYY-MM-DD` | **required**, first `OrderDate` (inclusive) synchronised into the fact tables |
| `--end_date YYYY-MM-DD` | **required**, last `OrderDate` (inclusive) |
| `--mode local\|docker` | which SQL Server to use (default: `$PIPELINE_MODE`, else `local`); see §2 |
| `--config PATH` | alternative config file |
| `--source PATH` | alternative source workbook |
| `--log-level` | `DEBUG`/`INFO`/`WARNING`/`ERROR` (default `INFO`) |

Exit codes: `0` success · `1` pipeline failed (see audit/log) · `2` bad arguments or configuration.
Dimensions are always loaded in full; the date window only scopes the **fact** tables. Re-running (same or
different window) is safe – see *Idempotency* below. The source data spans 1996-07-04 … 1998-05-06.

### Step order (strictly sequential, gated)

1. `load_staging:<table>` ×10 – truncate + bulk reload each staging table from its worksheet
2. `validate_staging:<table>` ×10 – Pydantic validation (quarantine / halt)
3. `update_dim:<Dim_*>` ×8 – SCD1/2/3/4 scripts
4. `update_fact:Fact_Orders` – MERGE into the fact for the window
5. `update_fact_error:Fact_Error` – route unresolved lines

Every task returns `{'success': True|False, ...}`. The first failure stops the run; remaining steps are
written to `audit.task_logs` as `SKIPPED`, and `audit.pipeline_runs.status` becomes `FAILED`.

---

## 4. Running everything in Docker (no local Python / ODBC driver)

```bash
docker compose --env-file .env -f docker/docker-compose.yml --profile app run --rm pipeline \
    --start_date=1996-07-01 --end_date=1998-05-31
```
Builds `docker/Dockerfile.pipeline` (Python 3.12 + ODBC Driver 18 + uv-locked deps), waits for the DB init job,
and runs the same CLI. Logs land in `./logs`.

---

## 4b. Demo dataset & checking the results in Docker

The demo input is **four workbooks** built from the real data (`tools/raw_data_source_original.xlsx`, untouched) by
`tools/make_sample_data.py` (`uv run python tools/make_sample_data.py` rebuilds them). Each has all 10 sheets; `Orders` /
`OrderDetails` are split by order date into four consecutive intervals. Run them **in order** against the same database:

| # | File | `--start_date` .. `--end_date` | What it demonstrates | Result |
|---|---|---|---|---|
| 1 | `data/raw_data_source_19960701_19961231_clean.xlsx` (default `source_file`) | 1996-07-01 .. 1996-12-31 | every row valid | `SUCCESS`, nothing quarantined, `Fact_Orders` +38, `Fact_Error` 0 |
| 2 | `data/raw_data_source_19970101_19970430_bad_under_threshold.xlsx` | 1997-01-01 .. 1997-04-30 | bad rows, every table < 20 % invalid | `SUCCESS`, 12 quarantined, `Fact_Orders` +32, `Fact_Error` 7 |
| 3 | `data/raw_data_source_19970501_19970930_bad_under_threshold.xlsx` | 1997-05-01 .. 1997-09-30 | other bad rows + SCD1-4 changes and deletes | `SUCCESS`, 15 quarantined, `Fact_Orders` +46, `Fact_Error` 14 |
| 4 | `data/raw_data_source_19971001_19981231_bad_beyond_threshold.xlsx` | 1997-10-01 .. 1998-12-31 | 2 of 3 Shippers invalid (67 % > 20 %) | **circuit breaker**: exit code 1, run `FAILED`, later tasks `SKIPPED`, nothing loaded |

Totals after all four runs: 3 `SUCCESS` + 1 `FAILED` in `audit.pipeline_runs`, `audit.quarantine` = 27, `Fact_Orders` = 116, `Fact_Error` = 14.

Commands for both modes (run, inspect, wipe): **section 0**.
(PowerShell: `Get-Content docker/inspect_last_run.sql | docker exec -i ... `; Git-Bash on Windows: prefix `MSYS_NO_PATHCONV=1`. The password is
read from the container's environment.) Ad-hoc SQL: `docker exec -it ds206-sqlserver sh -c '/opt/mssql-tools18/bin/sqlcmd -S localhost -U sa -P "$MSSQL_SA_PASSWORD" -C -I -d ORDER_DDS_DOCKER'`
or any SQL client on `localhost,14333`. WARNING lines in `logs/logs_dimensional_data_pipeline.txt` list each rejected row.
For a full load of the real data: `--source=tools/raw_data_source_original.xlsx --start_date=1996-01-01 --end_date=1998-12-31`.

Quarantined parents cascade: a quarantined customer/employee/territory is missing from its dimension, so every *valid* order line
referencing it lands in `Fact_Error` (`*_NOT_FOUND`). `Fact_Error` is re-synced as a whole, so errors without a resolvable order
date (`ORDER_NOT_FOUND`) from file 2 are replaced by those of file 3 (7 deleted, 14 present afterwards). Running a file again reports
0 changes everywhere (idempotency); running file 4 first would halt before anything is written.

**The circuit breaker (file 4).** Validation of `Staging_Raw_Shippers` finds 2 of 3 rows invalid, above `max_invalid_ratio`
(0.20), so that task fails and rolls back, every downstream task is `SKIPPED`, and `main.py` exits with 1. Bad rows below the threshold are quarantined
and the run continues; above it the whole batch is refused because it looks like a broken extract, not a few dirty rows.

Planted defects (first column = file number):

| File | Sheet | Row key | Expected outcome | Planted defect |
|---|---|---|---|---|
| 2 | Territories | 14450 | QUARANTINED | TerritoryDescription is blank |
| 2 | Suppliers | 2 | QUARANTINED | Country is missing |
| 2 | Employees | 4 | QUARANTINED | HireDate precedes BirthDate -> order 10453 lines go to Fact_Error (EMPLOYEE_NOT_FOUND) |
| 2 | Customers | ANTON | QUARANTINED | CompanyName is blank -> order 10470 lines go to Fact_Error (CUSTOMER_NOT_FOUND) |
| 2 | Customers | AROUT | QUARANTINED | PostalCode is not a valid postal code |
| 2 | Products | 5 | QUARANTINED | UnitPrice is negative |
| 2 | Orders | 10449 | QUARANTINED | ShippedDate is before OrderDate (its lines then go to Fact_Error) |
| 2 | Orders | 10484 | QUARANTINED | ShipPostalCode is not a valid postal code |
| 2 | OrderDetails | 10411/44 | QUARANTINED | Quantity = 0 |
| 2 | OrderDetails | 10444/35 | QUARANTINED | Discount 1.5 outside [0, 1] |
| 2 | OrderDetails | 10453/70 | QUARANTINED | Quantity above the 1,000,000 ceiling |
| 2 | OrderDetails | 10471/56 | QUARANTINED (CRITICAL) | duplicate primary key (OrderID, ProductID) |
| 2 | OrderDetails | 99999/2 | LOADED, line -> Fact_Error | order 99999 does not exist (ORDER_NOT_FOUND) |
| 3 | Territories | 01 581 | QUARANTINED (CRITICAL) | TerritoryID is not alphanumeric |
| 3 | Suppliers | 4 | QUARANTINED | Phone is not a valid phone number |
| 3 | Categories | 3 | QUARANTINED (CRITICAL) | duplicate primary key CategoryID (2nd occurrence) |
| 3 | Employees | 6 | QUARANTINED | hired at age 12 (must be >= 16) |
| 3 | Customers | <null key> | QUARANTINED (CRITICAL) | CustomerID is NULL |
| 3 | Customers | bad id | QUARANTINED (CRITICAL) | CustomerID must be A-Z / 0-9 |
| 3 | Products | 10 | QUARANTINED | ProductName is blank |
| 3 | Products | 13 | QUARANTINED | ReorderLevel is negative |
| 3 | Products | 16 | QUARANTINED | UnitsInStock above the 1,000,000 ceiling |
| 3 | Orders | 10538 | QUARANTINED | RequiredDate is before OrderDate (its lines then go to Fact_Error) |
| 3 | Orders | 10558 | QUARANTINED | Freight above the 1,000,000 ceiling |
| 3 | Orders | 10572 | QUARANTINED | ShippedDate is in the future |
| 3 | OrderDetails | 10525/40 | QUARANTINED | UnitPrice is negative |
| 3 | OrderDetails | 10558/53 | QUARANTINED | UnitPrice above the 1,000,000 ceiling |
| 3 | OrderDetails | 10572/16 | QUARANTINED (CRITICAL) | duplicate primary key (OrderID, ProductID) |
| 3 | Orders | 90001 | LOADED, line -> Fact_Error | CustomerID 'GHOST' does not exist (CUSTOMER_NOT_FOUND:GHOST) |
| 3 | OrderDetails | 10524/777 | LOADED, line -> Fact_Error | product 777 does not exist (PRODUCT_NOT_FOUND:777) |
| 4 | Shippers | -2 | BREAKER (batch halted) | ShipperID is negative |
| 4 | Shippers | 3 | BREAKER (batch halted) | CompanyName is blank -> 2 of 3 rows invalid = 67 % > 20 % |

Business changes in file 3 (applied relative to the dimensions of files 1, 2 and 4):

| Table | Change in file 3 (vs the earlier files) |
|---|---|
| Dim_Region_SCD1 | region 2 description overwritten in place |
| Dim_Customers_SCD2 | customer ALFKI moves city -> old version expired, new version created |
| Dim_Products_SCD2 | product 1 price +2 -> new version; new fact rows use it |
| Dim_Suppliers_SCD4 | supplier 1 changes city -> prior state archived in Dim_Suppliers_SCD4_History |
| Dim_Territories_SCD3 | territory 19713 description -> _Current new value, _Prior = 'Neward' |
| Dim_Territories_SCD3 | territory 01833 removed from source -> deleted |
| Dim_Categories_SCD1 | category 1 description overwritten |
| Dim_Categories_SCD1 | category 8 removed from source -> deleted |
| Dim_Employees_SCD1 | employee 9 removed from source -> deleted (their orders -> Fact_Error) |

---

## 4c. Connecting from an IDE / SQL client

The container publishes SQL Server on the host (`localhost,14333`, or your `MSSQL_PORT`), so any client on your machine can connect.
Your own **local** SQL Server (local mode) is a different server: connect to it with `localhost` (or `.\\SQLEXPRESS`) and Windows authentication.
Use these settings for the **Docker** instance in every tool below:

| Field | Value |
|---|---|
| Host / server | `localhost`, port `14333` (SSMS and Azure Data Studio: `localhost,14333`) |
| Authentication | SQL Login (username + password) |
| User | `sa` |
| Password | `MSSQL_SA_PASSWORD` from your `.env` |
| Database | `ORDER_DDS_DOCKER` |
| Certificate | **trust server certificate** (the container uses a self-signed one) |

Check the container first: `docker ps` must show `ds206-sqlserver` as `healthy`.

### Option A - inside your IDE (no extra install)
**PyCharm Professional / DataGrip / IntelliJ Ultimate** (the *Database* tool window is not in the Community editions):
1. *View -> Tool Windows -> Database* -> **+** -> *Data Source* -> **Microsoft SQL Server**.
2. Fill in host, port, user, password and database from the table above.
3. Click **Download missing driver files**, then **Test Connection**. If it reports a certificate error, open the **Advanced** tab and set
   `trustServerCertificate` = `true`.
4. Apply, then expand *ORDER_DDS_DOCKER -> dbo / audit -> tables*. Open a console with **Ctrl+Shift+F10** and run queries with **Ctrl+Enter**.

**VS Code** (works in any edition): install the *SQL Server (mssql)* extension, *Add Connection* -> server `localhost,14333`, SQL Login,
`sa`, database `ORDER_DDS_DOCKER`, tick *Trust server certificate*.

**PyCharm Community** has no database tool: use Option B, or run queries from Python (`utils.get_connection(utils.parse_db_config())`).

### Option B - a separate SQL client
| Tool | Install | Notes |
|---|---|---|
| **SSMS** (Windows) | https://aka.ms/ssmsfullsetup | Server name `localhost,14333`, *SQL Server Authentication*, tick *Trust server certificate*, optionally *Options -> Connect to database* = `ORDER_DDS_DOCKER` |
| **DBeaver** (Windows/macOS/Linux, free) | https://dbeaver.io/download/ | *New connection -> SQL Server*; on the *Driver properties* tab set `trustServerCertificate` = `true` |
| **Azure Data Studio** | retired by Microsoft, still works if installed | same fields as SSMS |

### Troubleshooting
| Symptom | Fix |
|---|---|
| "certificate chain was issued by an authority that is not trusted" | tick *Trust server certificate* / set `trustServerCertificate=true` |
| "Login failed for user 'sa'" | wrong password; it is fixed when the volume is first created - after editing `.env` run `docker compose ... down -v` then `up -d` |
| Timeout / connection refused | container not healthy yet (`docker ps`), or port 14333 already used - change `MSSQL_PORT` in `.env` and use that port |

### First queries
```sql
SELECT t.name, SUM(p.rows) AS row_count                        -- what is in the warehouse
FROM sys.tables t JOIN sys.partitions p ON p.object_id = t.object_id AND p.index_id IN (0,1)
GROUP BY t.name ORDER BY t.name;

SELECT TOP 20 d.FullDate, c.CompanyName AS customer, p.ProductName, f.Quantity, f.LineTotal   -- star join
FROM dbo.Fact_Orders f
JOIN dbo.Dim_Date d           ON d.Date_SK     = f.OrderDate_SK
JOIN dbo.Dim_Customers_SCD2 c ON c.Customer_TABLE_SK = f.Customer_TABLE_SK
JOIN dbo.Dim_Products_SCD2 p  ON p.Product_TABLE_SK  = f.Product_TABLE_SK
ORDER BY d.FullDate;

SELECT * FROM dbo.Fact_Error;                                   -- valid rows whose keys did not resolve
SELECT source_table, staging_raw_id_sk, error_details FROM audit.quarantine;   -- rows rejected by Pydantic
SELECT * FROM audit.pipeline_runs ORDER BY started_at DESC;     -- run history
SELECT task_name, status, rows_read, rows_inserted, rows_updated, rows_deleted, rows_quarantined
FROM audit.task_logs
WHERE execution_id = (SELECT TOP 1 execution_id FROM audit.pipeline_runs ORDER BY started_at DESC)
ORDER BY task_log_id;
```

---

## 5. Architecture & design decisions

* **Parametrized SQL** (`pipeline_dimensional_data/queries/`): identifiers `{database}`, `{schema}`, `{table}`
  (+ `{history_table}`) are substituted by `utils.render_sql`, which **allow-lists** identifiers
  (`^[A-Za-z_][A-Za-z0-9_]*$`) – T-SQL cannot bind identifiers as parameters. Values (`@execution_id`,
  `@start_date`, `@end_date`) are real bound parameters (`?`) declared in a prelude (`tasks.SQL_PRELUDE`).
  Each script ends with `SELECT @rows_read, @rows_inserted, @rows_updated, @rows_deleted`, which feeds `audit.task_logs`.
* **Key naming (follows the course scripts in `instruction/`):** `<X>_DURABLE_SK` = durable surrogate key from a `SEQUENCE`
  (identical for every version of a member), `<X>_TABLE_SK` = per-version `IDENTITY` key (SCD2 tables and the SCD4 history table),
  `<X>_NK` = natural key, `SOR_SK_FK` = system of record. The table name carries the SCD type (`Dim_Customers_SCD2`, ...).
* **SCD patterns (taken from `instruction/`):** SCD1 = `MERGE` update / insert / delete (`SCD1_Complete.sql`); SCD2 = expire missing +
  expire changed + insert new + insert new version, with `ValidFrom` / `ValidTo` / `IsCurrent` and a shared durable key (`SCD2_Complete.sql`);
  SCD4 = current table `MERGE` + `OUTPUT DELETED` into a history table linked by the durable key (`SCD7_Complete.sql`);
  SCD3 = the SCD1 `MERGE` plus a `_Current` / `_Prior` pair for one attribute. Delete behaviour follows Table 3: only
  Categories, Employees and Territories delete members; Region and Shippers keep them.
* **Lineage:** every dimension row carries `SOR_SK_FK` (→ `Dim_SOR`) and `staging_raw_id_nk`; fact/error rows carry
  `SOR_SK_FK` and `staging_raw_id_sk`.
* **Change detection** uses `EXISTS (SELECT new EXCEPT SELECT old)` – NULL-safe, no hashing.
* **Atomicity:** one transaction per task (autocommit off); any exception ⇒ rollback + `FAILED` audit row.
  Audit rows are committed in separate short transactions so they survive the rollback. A mid-script failure
  in e.g. the SCD2 script (after the "expire" step) leaves the dimension untouched (covered by an integration test).
* **Idempotency:** staging is truncate-and-reload; dimension/fact scripts only write on a real difference;
  `Fact_Orders` is MERGEd on `(OrderID, ProductID)`. A second run with the same data reports 0/0/0 changes
  and keeps all surrogate keys and timestamps (integration-tested).
* **Fact semantics (SNAPSHOT):** within the window the fact mirrors the validated source: new lines are inserted,
  changed lines (e.g. a `ShippedDate` that arrives later) updated, and lines that disappeared (or now fail a lookup)
  deleted – then picked up by `Fact_Error`. Dimension keys resolve to the **current** SCD2 version (`IsCurrent = 1`); the fact stores `Customer_TABLE_SK` / `Product_TABLE_SK` (version keys) and the durable keys of the other dimensions.
  `Freight` is order-level, so it is allocated to lines pro-rata to `LineTotal` (sums back to the order freight).
* **Deletes are safe:** "with delete" dimensions delete a member only if **no** staging row exists for it
  (a quarantined row can never delete a member), and validation halts on an empty staging table.
* **No FK from the fact to `Dim_Employees_SCD1` / `Dim_Territories_SCD3`** (they are "with delete"); unresolved keys are
  routed to `Fact_Error` instead. FKs exist for the other dimensions and for `Dim_SOR`.

### Data-quality rules (Pydantic – `validators.py`)

| Entity | Rules |
|---|---|
| all | strict types (no `"5"`→5, no bool-as-int, dates are real `date`s), unknown columns forbidden, whitespace stripped, control characters rejected (tab/CR/LF allowed), text capped at the staging column size, keys `1 … 2^31-1`, PK unique in batch (first wins) |
| formats | phone/fax `[0-9 ()+-./xX]`, postal code alphanumeric + space/hyphen, country letters/space/`.'-`, `CustomerID` `[A-Z0-9]{1,10}`, `TerritoryID` alphanumeric, employee `Extension` digits |
| numbers | money has ≤ 4 decimals and ≤ 1,000,000; quantities and stock counters `0 … 1,000,000` |
| OrderDetails | `UnitPrice > 0`, `Quantity ≥ 1`, `0 ≤ Discount ≤ 1` |
| Orders | `OrderDate`/`ShippedDate` in `1900-01-01 … today`, `RequiredDate` up to today+1y; `RequiredDate ≥ OrderDate`; `ShippedDate ≥ OrderDate`; `Freight ≥ 0`; `CustomerID`, `EmployeeID`, `ShipVia`, `TerritoryID` required |
| Employees | `BirthDate ≤ today`, `HireDate ≤ today+1y`, `HireDate > BirthDate`, age at hire ≥ 16, `ReportsTo ≠ EmployeeID` |
| Products | `UnitPrice ≥ 0`, stock counters `≥ 0`, `Discontinued` a real boolean |
| Customers / Suppliers / Categories / Region / Shippers / Territories | required names (`CompanyName`, `CategoryName`, …), `Country` for customers/suppliers, `RegionID > 0` for territories |

Each model declares its own `primary_key`; field types (`Key`, `Money`, `PastDate`, `text(...)`) are defined once at the
top of `validators.py`. The rules produce 0 false positives on the full 3,200-row `tools/raw_data_source_original.xlsx`.

**Severity & handling**
* *Row level* – an invalid row is **quarantined**: copied to `audit.quarantine` (JSON record + field-level reasons +
  severity), flagged `is_quarantined = 1` in staging, ignored by every downstream script, and logged with its
  `staging_raw_id_sk`, key and reasons. Problems on a primary-key field (null, wrong type, duplicate) are `CRITICAL`, the rest `ERROR`.
* *Batch level* – the task **halts** (rollback, `success: False`, downstream skipped) if the table is empty or
  more than `max_invalid_ratio` (default 20 %) of its rows are invalid. Counts go to `audit.task_logs.rows_read / rows_quarantined`.

Orders referencing missing/invalid natural keys that pass validation (e.g. unknown customer, order line without an
order) are routed to `Fact_Error` with `error_reason` such as `CUSTOMER_NOT_FOUND:ZZZZZ;PRODUCT_NOT_FOUND:99`.

---

## 6. Audit schema

```
audit.pipeline_runs  execution_id (UUID PK) | start_date_param | end_date_param | started_at | ended_at
                     | status (RUNNING/SUCCESS/FAILED) | error_message
audit.task_logs      task_log_id (IDENTITY PK) | execution_id (FK) | task_name | source_table | target_table
                     | started_at | ended_at | rows_read | rows_inserted | rows_updated | rows_deleted
                     | rows_quarantined | status (RUNNING/SUCCESS/FAILED/SKIPPED) | error_message
audit.quarantine     quarantine_id | execution_id (FK) | source_table | staging_raw_id_sk | record_json
                     | error_details | quarantined_at              (extra: rows rejected by the validators)
```
Counter semantics: SCD2 – `updated` = versions expired, `inserted` = versions created; SCD4 – `inserted` includes the
rows archived to the history table; fact – counts relate to the window.

Useful queries:

```sql
-- latest runs
SELECT TOP 10 * FROM audit.pipeline_runs ORDER BY started_at DESC;

-- per-task telemetry of one run
SELECT task_name, status, rows_read, rows_inserted, rows_updated, rows_deleted, rows_quarantined,
       DATEDIFF(MILLISECOND, started_at, ended_at) AS ms, error_message
FROM audit.task_logs WHERE execution_id = '<uuid>' ORDER BY task_log_id;

-- failures and skipped tasks
SELECT r.execution_id, r.started_at, t.task_name, t.status, t.error_message
FROM audit.pipeline_runs r JOIN audit.task_logs t ON t.execution_id = r.execution_id
WHERE t.status IN ('FAILED','SKIPPED') ORDER BY r.started_at DESC, t.task_log_id;

-- quarantined rows and why
SELECT source_table, staging_raw_id_sk, error_details, record_json FROM audit.quarantine ORDER BY quarantine_id DESC;

-- rows routed to Fact_Error
SELECT error_reason, COUNT(*) FROM dbo.Fact_Error GROUP BY error_reason;
```
Connect with any SQL client (Docker: `localhost,14333`, user `sa`; local mode: your instance, Windows auth; database `ORDER_DDS_DOCKER` in Docker, `ORDER_DDS` locally) or:
`docker exec -it ds206-sqlserver /opt/mssql-tools18/bin/sqlcmd -S localhost -U sa -C -I -d ORDER_DDS_DOCKER`.

---

## 7. Logging

`logs/logs_dimensional_data_pipeline.txt` (rotating, 5 MB × 5) and console:

```
2026-12-06 20:10:29,094 | INFO     | f5a147a4-3beb-4455-967d-0814df7b2e19 | dimensional_data_pipeline.tasks | SUCCESS update_dim:Dim_Products_SCD2 (SCD2) rows_read=77 ...
```
`timestamp | level | execution_id | logger | message`. The `execution_id` is stamped on every record by a logging
filter fed from a `ContextVar`, and matches `audit.pipeline_runs.execution_id`.

---

## 8. Tests

```bash
uv run pytest -m "not integration"      # 131 fast unit tests, no database needed
uv run pytest                           # everything (integration tests need the Docker DB: §2.2)
uv run pytest --cov=. --cov-report=term-missing
```

| File | Covers |
|---|---|
| `test_utils.py` | config parsing/env overrides, empty/missing config, SQL file reading (`FileNotFoundError`), identifier allow-listing, UUIDs, date parsing, Excel cleaning, `pyodbc.Error` on connect |
| `test_validators.py` | every Pydantic model: valid records accepted; wrong types, missing keys, out-of-range values, bad date ordering rejected; duplicate keys; severity; format / length / range / cross-field rules |
| `test_tasks.py` | mocked `pyodbc`: success paths, rollback + audit on `pyodbc.Error`, halt on empty/over-threshold validation, null/invalid parameters, missing SQL file |
| `test_flow.py` | orchestration ordering and **gating** – downstream tasks are skipped (and audited) when an upstream task returns `{'success': False}` or raises; run lifecycle in `audit.pipeline_runs` |
| `test_integration.py` | real SQL Server (throw-away `ORDER_DDS_TEST` built from the real DDL): DDL objects, full load, SCD1–SCD4 transitions, deletes, fact movement & `Fact_Error` routing/self-healing, audit rows, date-window isolation, idempotent re-run, atomic rollback, validation halt |

Integration tests create and drop `ORDER_DDS_TEST` themselves – your `ORDER_DDS` data is never touched – and are
skipped automatically when SQL Server is unreachable.

---

## 9. Troubleshooting

| Symptom | Fix |
|---|---|
| `Data source name not found … driver` | install ODBC Driver 18 (§2.1) or use the Docker route (§4) |
| `Missing required SQL Server settings ... password` | docker mode: set `MSSQL_SA_PASSWORD` (or fill `.env`); local mode: use `auth = windows` or set `LOCAL_MSSQL_PASSWORD` |
| Local mode: `TCP Provider: The wait operation timed out` / `Server is not found` | your instance has TCP/IP disabled: leave `port` empty in `[local]` (default) |
| Local mode: `Cannot open database` / permission denied | the Windows account needs the right to `CREATE DATABASE` (sysadmin / dbcreator) |
| Login timeout / connection refused | `docker compose ... ps`; wait for `healthy`; check `MSSQL_PORT` (docker mode connects to `localhost:14333`) |
| SQL Server container exits immediately | password fails complexity rules; or < 2 GB RAM given to Docker |
| `CREATE INDEX failed … QUOTED_IDENTIFIER` | run the DDL through `init_db.sh` (uses `sqlcmd -I`) or add `-I` to sqlcmd |
| Windows: `exec ... init_db.sh: no such file` | CRLF line endings – `.gitattributes` forces LF; or `dos2unix docker/init_db.sh` |

---

## 10. Out of scope

Part 3 (Power BI dashboard, extra credit) is intentionally not implemented and there is no `dashboard/` folder; `ORDER_DDS` is ready to be used as its source.
