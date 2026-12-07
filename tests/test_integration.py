"""End-to-end tests against the dockerized SQL Server.

    docker compose --env-file .env -f docker/docker-compose.yml up -d
    uv run pytest -m integration

Each test creates a throw-away database (ORDER_DDS_TEST) from the real DDL scripts, so
ORDER_DDS itself is never touched. Tests are skipped when SQL Server is unreachable.
"""
from __future__ import annotations

import datetime as dt
from pathlib import Path

import pyodbc
import pytest
from openpyxl import Workbook

import utils
from pipeline_dimensional_data import config
from pipeline_dimensional_data.flow import DimensionalDataFlow

pytestmark = pytest.mark.integration

TEST_DB = "ORDER_DDS_TEST"
ROOT = Path(__file__).resolve().parents[1]
WINDOW = ("1997-01-01", "1997-12-31")


# --------------------------------------------------------------------------- seed data
def base_seed() -> dict[str, list[tuple]]:
    d = dt.datetime
    return {
        "Region": [(1, "Eastern", "Gold", "High"), (2, "Western", "Silver", "Medium")],
        "Territories": [("T1", "Boston", "BO", 1), ("T2", "Seattle", "SE", 2), ("T3", "Denver", "DE", 2)],
        "Suppliers": [(1, "Acme", "Ann", "Mgr", "1 Road", "London", None, "E1", "UK", "111", None, None),
                      (2, "Beta", "Bob", "Mgr", "2 Road", "Paris", None, "P1", "France", "222", None, None)],
        "Categories": [(1, "Beverages", "drinks"), (2, "Condiments", "sauces")],
        "Shippers": [(1, "Speedy", "111"), (2, "United", "222")],
        "Employees": [(1, "Davolio", "Nancy", "Rep", "Ms.", d(1948, 12, 8), d(1992, 5, 1), "a", "Seattle", "WA", "1", "USA", "1", "1", "n", 2, "p"),
                      (2, "Fuller", "Andrew", "VP", "Dr.", d(1952, 2, 19), d(1992, 8, 14), "a", "Tacoma", "WA", "1", "USA", "1", "1", "n", None, "p"),
                      (3, "Leverling", "Janet", "Rep", "Ms.", d(1963, 8, 30), d(1992, 4, 1), "a", "Kirkland", "WA", "1", "USA", "1", "1", "n", 2, "p")],
        "Customers": [("ALFKI", "Alfreds", "Maria", "Rep", "Obere", "Berlin", None, "12209", "Germany", "030", None),
                      ("ANATR", "Ana", "Ana", "Owner", "Avda", "Mexico", None, "05021", "Mexico", "555", None)],
        "Products": [(1, "Chai", 1, 1, "10 boxes", 18.0, 39, 0, 10, False),
                     (2, "Chang", 1, 1, "24 bottles", 19.0, 17, 40, 25, False)],
        "Orders": [(10001, "ALFKI", 1, d(1997, 1, 10), d(1997, 2, 10), None, 1, 10.0, "n", "a", "c", None, None, "DE", "T1"),
                   (10002, "ANATR", 2, d(1997, 2, 10), d(1997, 3, 10), d(1997, 2, 15), 2, 6.0, "n", "a", "c", None, None, "MX", "T2"),
                   (10003, "ZZZZZ", 1, d(1997, 3, 10), d(1997, 4, 10), None, 1, 3.0, "n", "a", "c", None, None, "XX", "T1")],
        "OrderDetails": [(10001, 1, 18.0, 10, 0.0), (10001, 2, 19.0, 5, 0.1), (10002, 1, 18.0, 3, 0.0),
                         (10003, 1, 18.0, 1, 0.0),
                         (99999, 1, 10.0, 1, 0.0),          # order does not exist -> fact_error
                         (10002, 2, 19.0, 0, 0.0)],         # Quantity 0 -> quarantined by Pydantic
    }


def v2_seed() -> dict[str, list[tuple]]:
    """Changes vs base_seed that exercise every SCD type + fact movements."""
    s = base_seed()
    s["Region"][1] = (2, "West", "Silver", "Medium")                              # SCD1 overwrite
    s["Territories"] = [("T1", "Boston North", "BO", 1), ("T2", "Seattle", "SE", 2)]   # SCD3 change + delete T3
    sup = list(s["Suppliers"][0]); sup[5] = "Manchester"; s["Suppliers"][0] = tuple(sup)  # SCD4
    s["Categories"] = [(1, "Beverages", "soft drinks")]                           # SCD1 update + delete cat 2
    s["Employees"] = s["Employees"][:2]                                           # delete employee 3
    cus = list(s["Customers"][0]); cus[5] = "Hamburg"; s["Customers"][0] = tuple(cus)  # SCD2
    prod = list(s["Products"][0]); prod[5] = 20.0; s["Products"][0] = tuple(prod)       # SCD2
    order = list(s["Orders"][0]); order[5] = dt.datetime(1997, 1, 15); s["Orders"][0] = tuple(order)  # shipped later
    order3 = list(s["Orders"][2]); order3[1] = "ANATR"; s["Orders"][2] = tuple(order3)  # unknown customer fixed
    return s


def write_workbook(path: Path, data: dict[str, list[tuple]]) -> Path:
    workbook = Workbook()
    workbook.remove(workbook.active)
    for spec in config.STAGING_TABLES:
        sheet = workbook.create_sheet(spec.sheet)
        sheet.append(list(spec.columns))
        for row in data[spec.sheet]:
            sheet.append(list(row))
    workbook.save(path)
    return path


# --------------------------------------------------------------------------- fixtures
@pytest.fixture(scope="session")
def server_config():
    utils.load_env_file()
    try:
        cfg = utils.parse_db_config(mode="docker")
        conn = utils.get_connection({**cfg, "login_timeout": "5"}, autocommit=True, database="master")
        conn.close()
    except (pyodbc.Error, ValueError, FileNotFoundError) as exc:
        pytest.skip(f"SQL Server not reachable ({exc}); run `docker compose up -d` first")
    return cfg


def _run_ddl(cfg) -> None:
    conn = utils.get_connection(cfg, autocommit=True, database="master")
    try:
        conn.cursor().execute(f"IF DB_ID('{TEST_DB}') IS NOT NULL BEGIN ALTER DATABASE {TEST_DB} SET SINGLE_USER "
                              f"WITH ROLLBACK IMMEDIATE; DROP DATABASE {TEST_DB}; END")
    finally:
        conn.close()
    utils.run_ddl_scripts(cfg, ROOT / "infrastructure_initiation", database=TEST_DB)   # same code path as local mode


@pytest.fixture
def db(server_config):
    cfg = {**server_config, "database": TEST_DB}
    _run_ddl(server_config)
    conn = utils.get_connection(cfg, autocommit=True)
    yield conn
    conn.close()


@pytest.fixture
def cfg(server_config):
    return {**server_config, "database": TEST_DB}


def run_flow(cfg, workbook: Path, window=WINDOW, max_invalid_ratio=0.5) -> dict:
    flow = DimensionalDataFlow(db_config=cfg, source_file=workbook, max_invalid_ratio=max_invalid_ratio)
    result = flow.exec(*window)
    return result


def scalar(conn, sql, *params):
    return conn.cursor().execute(sql, params).fetchone()[0]


def rows(conn, sql, *params):
    return [tuple(r) for r in conn.cursor().execute(sql, params).fetchall()]


@pytest.fixture
def seed_v1(tmp_path):
    return write_workbook(tmp_path / "v1.xlsx", base_seed())


@pytest.fixture
def seed_v2(tmp_path):
    return write_workbook(tmp_path / "v2.xlsx", v2_seed())


# --------------------------------------------------------------------------- tests
def test_infrastructure_objects_exist(db):
    assert scalar(db, "SELECT COUNT(*) FROM sys.schemas WHERE name = 'audit'") == 1
    assert scalar(db, "SELECT COUNT(*) FROM dbo.Dim_SOR") == 10
    tables = {r[0] for r in rows(db, "SELECT name FROM sys.tables")}
    for expected in ("Dim_Categories_SCD1", "Dim_Customers_SCD2", "Dim_Employees_SCD1", "Dim_Products_SCD2", "Dim_Region_SCD1", "Dim_Shippers_SCD1",
                     "Dim_Suppliers_SCD4", "Dim_Suppliers_SCD4_History", "Dim_Territories_SCD3", "Fact_Orders", "Fact_Error",
                     "Staging_Raw_OrderDetails", "Staging_Raw_Orders"):
        assert expected in tables
    assert scalar(db, "SELECT COUNT(*) FROM sys.sequences") >= 10
    # staging identity column present on every staging table
    assert scalar(db, "SELECT COUNT(*) FROM sys.identity_columns ic JOIN sys.tables t ON t.object_id = ic.object_id "
                      "WHERE t.name LIKE 'Staging_Raw_%' AND ic.name = 'staging_raw_id_sk'") == 10


def test_initial_load(cfg, db, seed_v1):
    result = run_flow(cfg, seed_v1)
    assert result["success"], result

    # dimensions
    assert scalar(db, "SELECT COUNT(*) FROM dbo.Dim_Region_SCD1") == 2
    assert scalar(db, "SELECT COUNT(*) FROM dbo.Dim_Territories_SCD3") == 3
    assert scalar(db, "SELECT COUNT(*) FROM dbo.Dim_Suppliers_SCD4") == 2
    assert scalar(db, "SELECT COUNT(*) FROM dbo.Dim_Customers_SCD2 WHERE IsCurrent = 1") == 2
    assert scalar(db, "SELECT ValidFrom FROM dbo.Dim_Customers_SCD2 WHERE CustomerID_NK = 'ALFKI'") == dt.date(1900, 1, 1)
    # SOR lineage on every dimension row
    assert scalar(db, "SELECT COUNT(*) FROM dbo.Dim_Customers_SCD2 c JOIN dbo.Dim_SOR s ON s.SOR_SK = c.SOR_SK_FK "
                      "WHERE s.staging_raw_table_name = 'Staging_Raw_Customers' AND c.staging_raw_id_nk IS NOT NULL") == 2

    # fact: 3 resolvable lines; error: unknown customer + orphan line
    assert rows(db, "SELECT OrderID_NK, ProductID_NK FROM dbo.Fact_Orders ORDER BY 1, 2") == [(10001, 1), (10001, 2), (10002, 1)]
    errors = rows(db, "SELECT OrderID_NK, ProductID_NK, error_reason FROM dbo.Fact_Error ORDER BY 1")
    assert errors == [(10003, 1, "CUSTOMER_NOT_FOUND:ZZZZZ"), (99999, 1, "ORDER_NOT_FOUND")]

    # measures
    assert float(scalar(db, "SELECT LineTotal FROM dbo.Fact_Orders WHERE OrderID_NK = 10001 AND ProductID_NK = 2")) == pytest.approx(85.5)
    assert float(scalar(db, "SELECT SUM(Freight_Allocated) FROM dbo.Fact_Orders WHERE OrderID_NK = 10001")) == pytest.approx(10.0)

    # Pydantic quarantine
    assert scalar(db, "SELECT COUNT(*) FROM dbo.Staging_Raw_OrderDetails WHERE is_quarantined = 1") == 1
    assert scalar(db, "SELECT COUNT(*) FROM audit.quarantine WHERE source_table = 'Staging_Raw_OrderDetails'") == 1


def test_audit_tables(cfg, db, seed_v1):
    result = run_flow(cfg, seed_v1)
    run = rows(db, "SELECT status, start_date_param, end_date_param, ended_at, error_message FROM audit.pipeline_runs "
                   "WHERE execution_id = ?", result["execution_id"])
    assert len(run) == 1 and run[0][0] == "SUCCESS" and run[0][1] == dt.date(1997, 1, 1) and run[0][3] is not None
    n_tasks = len(config.STAGING_TABLES) * 2 + len(config.DIMENSIONS) + 2
    assert scalar(db, "SELECT COUNT(*) FROM audit.task_logs WHERE execution_id = ?", result["execution_id"]) == n_tasks
    assert scalar(db, "SELECT COUNT(*) FROM audit.task_logs WHERE execution_id = ? AND status <> 'SUCCESS'", result["execution_id"]) == 0
    fact_log = rows(db, "SELECT rows_read, rows_inserted, rows_updated, rows_deleted FROM audit.task_logs "
                        "WHERE execution_id = ? AND task_name LIKE 'update_fact:%'", result["execution_id"])
    assert fact_log == [(4, 3, 0, 0)]  # 4 in-window lines read, 3 resolvable -> inserted, 1 -> Fact_Error
    val_log = rows(db, "SELECT rows_read, rows_quarantined FROM audit.task_logs WHERE execution_id = ? "
                       "AND task_name = 'validate_staging:Staging_Raw_OrderDetails'", result["execution_id"])
    assert val_log == [(6, 1)]


def test_idempotent_rerun(cfg, db, seed_v1):
    first = run_flow(cfg, seed_v1)
    assert first["success"]
    tables = ["Dim_Region_SCD1", "Dim_Territories_SCD3", "Dim_Suppliers_SCD4", "Dim_Suppliers_SCD4_History", "Dim_Categories_SCD1",
              "Dim_Shippers_SCD1", "Dim_Employees_SCD1", "Dim_Customers_SCD2", "Dim_Products_SCD2", "Fact_Orders", "Fact_Error"]
    snapshot = {t: rows(db, f"SELECT * FROM dbo.{t} ORDER BY 1") for t in tables}

    second = run_flow(cfg, seed_v1)
    assert second["success"]

    # business rows untouched: same surrogate keys, same timestamps, no history growth
    for table in tables:
        assert rows(db, f"SELECT * FROM dbo.{table} ORDER BY 1") == snapshot[table], table
    changes = rows(db, "SELECT task_name, rows_inserted, rows_updated, rows_deleted FROM audit.task_logs "
                       "WHERE execution_id = ? AND (task_name LIKE 'update_%')", second["execution_id"])
    assert changes and all(r[1:] == (0, 0, 0) for r in changes), changes


def test_scd_transitions_and_fact_movements(cfg, db, seed_v1, seed_v2):
    assert run_flow(cfg, seed_v1)["success"]
    alfki_sk = scalar(db, "SELECT Customer_TABLE_SK FROM dbo.Dim_Customers_SCD2 WHERE CustomerID_NK = 'ALFKI'")
    fact_sk_10001 = scalar(db, "SELECT Fact_Orders_SK FROM dbo.Fact_Orders WHERE OrderID_NK = 10001 AND ProductID_NK = 1")

    result = run_flow(cfg, seed_v2)
    assert result["success"], result

    # SCD1: overwritten in place
    assert scalar(db, "SELECT RegionDescription FROM dbo.Dim_Region_SCD1 WHERE RegionID_NK = 2") == "West"
    assert scalar(db, "SELECT COUNT(*) FROM dbo.Dim_Region_SCD1") == 2
    # SCD1 + delete (categories + employees)
    assert scalar(db, "SELECT Description FROM dbo.Dim_Categories_SCD1 WHERE CategoryID_NK = 1") == "soft drinks"
    assert scalar(db, "SELECT COUNT(*) FROM dbo.Dim_Categories_SCD1 WHERE CategoryID_NK = 2") == 0
    assert scalar(db, "SELECT COUNT(*) FROM dbo.Dim_Employees_SCD1 WHERE EmployeeID_NK = 3") == 0
    # SCD2: old version expired, new version current, SK changed
    versions = rows(db, "SELECT IsCurrent, City FROM dbo.Dim_Customers_SCD2 WHERE CustomerID_NK = 'ALFKI' ORDER BY Customer_TABLE_SK")
    assert versions == [(False, "Berlin"), (True, "Hamburg")]
    assert scalar(db, "SELECT Customer_TABLE_SK FROM dbo.Dim_Customers_SCD2 WHERE CustomerID_NK = 'ALFKI' AND IsCurrent = 1") != alfki_sk
    assert scalar(db, "SELECT COUNT(*) FROM dbo.Dim_Customers_SCD2 WHERE CustomerID_NK = 'ALFKI' AND ValidTo IS NULL") == 1
    assert scalar(db, "SELECT COUNT(*) FROM dbo.Dim_Products_SCD2 WHERE ProductID_NK = 1") == 2
    assert float(scalar(db, "SELECT UnitPrice FROM dbo.Dim_Products_SCD2 WHERE ProductID_NK = 1 AND IsCurrent = 1")) == 20.0
    # SCD3 + delete: current/prior, T3 removed
    assert rows(db, "SELECT TerritoryDescription_Current, TerritoryDescription_Prior FROM dbo.Dim_Territories_SCD3 "
                    "WHERE TerritoryID_NK = 'T1'") == [("Boston North", "Boston")]
    assert rows(db, "SELECT TerritoryDescription_Current, TerritoryDescription_Prior FROM dbo.Dim_Territories_SCD3 "
                    "WHERE TerritoryID_NK = 'T2'") == [("Seattle", None)]
    assert scalar(db, "SELECT COUNT(*) FROM dbo.Dim_Territories_SCD3 WHERE TerritoryID_NK = 'T3'") == 0
    # SCD4: current table overwritten, prior state archived in history
    assert scalar(db, "SELECT City FROM dbo.Dim_Suppliers_SCD4 WHERE SupplierID_NK = 1") == "Manchester"
    assert scalar(db, "SELECT COUNT(*) FROM dbo.Dim_Suppliers_SCD4") == 2
    assert rows(db, "SELECT City, SupplierID_NK FROM dbo.Dim_Suppliers_SCD4_History") == [("London", 1)]

    # fact snapshot: order 10001 shipped later -> updated in place (same SK); 10003 customer fixed -> moved into fact
    assert scalar(db, "SELECT ShippedDate FROM dbo.Fact_Orders WHERE OrderID_NK = 10001 AND ProductID_NK = 1") == dt.date(1997, 1, 15)
    assert scalar(db, "SELECT Fact_Orders_SK FROM dbo.Fact_Orders WHERE OrderID_NK = 10001 AND ProductID_NK = 1") == fact_sk_10001
    assert scalar(db, "SELECT COUNT(*) FROM dbo.Fact_Orders") == 4
    # new fact rows use the *current* product version
    assert scalar(db, "SELECT COUNT(*) FROM dbo.Fact_Orders f JOIN dbo.Dim_Products_SCD2 p ON p.Product_TABLE_SK = f.Product_TABLE_SK "
                      "WHERE p.IsCurrent = 1 AND f.ProductID_NK = 1 AND f.OrderID_NK = 10003") == 1
    # fact_error self-heals: only the orphan remains
    assert rows(db, "SELECT OrderID_NK, error_reason FROM dbo.Fact_Error") == [(99999, "ORDER_NOT_FOUND")]


def test_window_limits_fact_changes(cfg, db, seed_v1, tmp_path):
    assert run_flow(cfg, seed_v1)["success"]
    changed = base_seed()
    order = list(changed["Orders"][0]); order[5] = dt.datetime(1997, 1, 20); changed["Orders"][0] = tuple(order)  # in January
    later = write_workbook(tmp_path / "later.xlsx", changed)

    assert run_flow(cfg, later, window=("1997-02-01", "1997-02-28"))["success"]
    # January order is outside the window -> untouched
    assert scalar(db, "SELECT ShippedDate FROM dbo.Fact_Orders WHERE OrderID_NK = 10001 AND ProductID_NK = 1") is None
    assert scalar(db, "SELECT COUNT(*) FROM dbo.Fact_Orders") == 3

    assert run_flow(cfg, later, window=("1997-01-01", "1997-01-31"))["success"]
    assert scalar(db, "SELECT ShippedDate FROM dbo.Fact_Orders WHERE OrderID_NK = 10001 AND ProductID_NK = 1") == dt.date(1997, 1, 20)


def test_validation_halt_stops_pipeline_and_gates_downstream(cfg, db, tmp_path):
    bad = base_seed()
    bad["Shippers"] = [(1, "Speedy", "1"), (-5, "Broken", "2")]       # 50% invalid > 20% threshold
    workbook = write_workbook(tmp_path / "bad.xlsx", bad)

    result = run_flow(cfg, workbook, max_invalid_ratio=0.2)

    assert result["success"] is False and result["failed_task"] == "validate_staging:Staging_Raw_Shippers"
    run = rows(db, "SELECT status, error_message FROM audit.pipeline_runs WHERE execution_id = ?", result["execution_id"])[0]
    assert run[0] == "FAILED" and "Staging_Raw_Shippers" in run[1]
    statuses = dict(rows(db, "SELECT task_name, status FROM audit.task_logs WHERE execution_id = ?", result["execution_id"]))
    assert statuses["validate_staging:Staging_Raw_Shippers"] == "FAILED"
    assert statuses["update_fact:Fact_Orders"] == "SKIPPED" and statuses["update_dim:Dim_Region_SCD1"] == "SKIPPED"
    # nothing reached the DDS
    assert scalar(db, "SELECT COUNT(*) FROM dbo.Dim_Region_SCD1") == 0 and scalar(db, "SELECT COUNT(*) FROM dbo.Fact_Orders") == 0
    # the halted validation was rolled back: no quarantine flags/rows persisted for it
    assert scalar(db, "SELECT COUNT(*) FROM dbo.Staging_Raw_Shippers WHERE is_quarantined = 1") == 0


def test_failed_task_is_rolled_back_atomically(cfg, db, seed_v1):
    """A dimension script failing half-way must leave that dimension unchanged."""
    assert run_flow(cfg, seed_v1)["success"]
    before = rows(db, "SELECT * FROM dbo.Dim_Customers_SCD2 ORDER BY 1")
    # sabotage: customers script's 2nd statement fails (NOT NULL column) after step 1 expired a row
    db.cursor().execute("UPDATE dbo.Staging_Raw_Customers SET City = City")  # no-op, keeps staging non-empty
    db.cursor().execute("ALTER TABLE dbo.Dim_Customers_SCD2 ADD CONSTRAINT CK_boom CHECK (City IS NULL OR City <> 'Hamburg')")
    changed = base_seed()
    cus = list(changed["Customers"][0]); cus[5] = "Hamburg"; changed["Customers"][0] = tuple(cus)
    workbook = write_workbook(seed_v1.parent / "boom.xlsx", changed)

    result = run_flow(cfg, workbook)

    assert result["success"] is False and result["failed_task"].startswith("update_dim:Dim_Customers_SCD2")
    assert rows(db, "SELECT * FROM dbo.Dim_Customers_SCD2 ORDER BY 1") == before   # expiry of step 1 was rolled back


def test_dim_date_is_complete_and_fact_uses_it(cfg, db, seed_v1):
    assert scalar(db, "SELECT COUNT(*) FROM dbo.Dim_Date") == (dt.date(9999, 12, 31) - dt.date(1900, 1, 1)).days + 1
    assert rows(db, "SELECT MIN(FullDate), MAX(FullDate), MAX(Date_SK) FROM dbo.Dim_Date") == [(dt.date(1900, 1, 1), dt.date(9999, 12, 31), 99991231)]
    # spot-check attributes (locale independent) and leap-year logic
    assert rows(db, "SELECT DayName, MonthName, [Quarter], DayOfWeek, IsWeekend, IsLeapYear, ISOWeek, LastDayOfMonth "
                    "FROM dbo.Dim_Date WHERE Date_SK = 19970215") == [("Saturday", "February", 1, 6, True, False, 7, dt.date(1997, 2, 28))]
    assert scalar(db, "SELECT COUNT(*) FROM dbo.Dim_Date WHERE FullDate = '2000-02-29' AND IsLeapYear = 1") == 1
    assert scalar(db, "SELECT COUNT(*) FROM dbo.Dim_Date WHERE FullDate = '1900-02-28' AND IsLeapYear = 0") == 1

    assert run_flow(cfg, seed_v1)["success"]
    assert rows(db, "SELECT OrderDate_SK, RequiredDate_SK, ShippedDate_SK FROM dbo.Fact_Orders WHERE OrderID_NK = 10002 AND ProductID_NK = 1") \
        == [(19970210, 19970310, 19970215)]
    assert scalar(db, "SELECT ShippedDate_SK FROM dbo.Fact_Orders WHERE OrderID_NK = 10001 AND ProductID_NK = 1") is None
    assert scalar(db, "SELECT COUNT(*) FROM dbo.Fact_Orders f JOIN dbo.Dim_Date d ON d.Date_SK = f.OrderDate_SK WHERE d.FullDate <> f.OrderDate") == 0
