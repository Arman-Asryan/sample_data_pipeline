"""Static configuration of the dimensional flow: what gets loaded, in which order, how.

Variation implemented: Table 3, Groups 1 / 3 / 6.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
QUERIES_DIR = PACKAGE_DIR / "queries"
DEFAULT_SCHEMA = "dbo"

FACT_SQL = "update_fact.sql"
FACT_ERROR_SQL = "update_fact_error.sql"
FACT_TABLE = "Fact_Orders"
FACT_ERROR_TABLE = "Fact_Error"
FACT_SOURCE_TABLE = "Staging_Raw_OrderDetails"


@dataclass(frozen=True)
class StagingTableSpec:
    """One worksheet of raw_data_source.xlsx -> one staging raw table."""

    sheet: str
    table: str
    columns: tuple[str, ...]  # expected worksheet columns == staging table columns (in order)
    decimal_columns: tuple[str, ...] = ()  # rounded to 4 dp (the xlsx stores float32 noise)


@dataclass(frozen=True)
class DimensionSpec:
    name: str
    scd_type: str  # human readable, e.g. "SCD1+delete"
    staging_table: str
    target_table: str
    sql_file: str
    history_table: str | None = None  # SCD4 only

    @property
    def sql_path(self) -> Path:
        return QUERIES_DIR / self.sql_file


STAGING_TABLES: tuple[StagingTableSpec, ...] = (
    StagingTableSpec("Region", "Staging_Raw_Region",
                     ("RegionID", "RegionDescription", "RegionCategory", "RegionImportance")),
    StagingTableSpec("Territories", "Staging_Raw_Territories",
                     ("TerritoryID", "TerritoryDescription", "TerritoryCode", "RegionID")),
    StagingTableSpec("Suppliers", "Staging_Raw_Suppliers",
                     ("SupplierID", "CompanyName", "ContactName", "ContactTitle", "Address", "City",
                      "Region", "PostalCode", "Country", "Phone", "Fax", "HomePage")),
    StagingTableSpec("Categories", "Staging_Raw_Categories",
                     ("CategoryID", "CategoryName", "Description")),
    StagingTableSpec("Shippers", "Staging_Raw_Shippers", ("ShipperID", "CompanyName", "Phone")),
    StagingTableSpec("Employees", "Staging_Raw_Employees",
                     ("EmployeeID", "LastName", "FirstName", "Title", "TitleOfCourtesy", "BirthDate",
                      "HireDate", "Address", "City", "Region", "PostalCode", "Country", "HomePhone",
                      "Extension", "Notes", "ReportsTo", "PhotoPath")),
    StagingTableSpec("Customers", "Staging_Raw_Customers",
                     ("CustomerID", "CompanyName", "ContactName", "ContactTitle", "Address", "City",
                      "Region", "PostalCode", "Country", "Phone", "Fax")),
    StagingTableSpec("Products", "Staging_Raw_Products",
                     ("ProductID", "ProductName", "SupplierID", "CategoryID", "QuantityPerUnit",
                      "UnitPrice", "UnitsInStock", "UnitsOnOrder", "ReorderLevel", "Discontinued"),
                     decimal_columns=("UnitPrice",)),
    StagingTableSpec("Orders", "Staging_Raw_Orders",
                     ("OrderID", "CustomerID", "EmployeeID", "OrderDate", "RequiredDate", "ShippedDate",
                      "ShipVia", "Freight", "ShipName", "ShipAddress", "ShipCity", "ShipRegion",
                      "ShipPostalCode", "ShipCountry", "TerritoryID"),
                     decimal_columns=("Freight",)),
    StagingTableSpec("OrderDetails", "Staging_Raw_OrderDetails",
                     ("OrderID", "ProductID", "UnitPrice", "Quantity", "Discount"),
                     decimal_columns=("UnitPrice", "Discount")),
)

# Execution order matters only for the fact steps (they need every dimension);
# the dimensions themselves are independent of each other.
DIMENSIONS: tuple[DimensionSpec, ...] = (
    DimensionSpec("Region", "SCD1", "Staging_Raw_Region", "Dim_Region_SCD1", "update_dim_Region_SCD1.sql"),
    DimensionSpec("Territories", "SCD3+delete", "Staging_Raw_Territories", "Dim_Territories_SCD3",
                  "update_dim_Territories_SCD3.sql"),
    DimensionSpec("Suppliers", "SCD4", "Staging_Raw_Suppliers", "Dim_Suppliers_SCD4",
                  "update_dim_Suppliers_SCD4.sql", history_table="Dim_Suppliers_SCD4_History"),
    DimensionSpec("Categories", "SCD1+delete", "Staging_Raw_Categories", "Dim_Categories_SCD1",
                  "update_dim_Categories_SCD1.sql"),
    DimensionSpec("Shippers", "SCD1", "Staging_Raw_Shippers", "Dim_Shippers_SCD1", "update_dim_Shippers_SCD1.sql"),
    DimensionSpec("Employees", "SCD1+delete", "Staging_Raw_Employees", "Dim_Employees_SCD1",
                  "update_dim_Employees_SCD1.sql"),
    DimensionSpec("Customers", "SCD2", "Staging_Raw_Customers", "Dim_Customers_SCD2", "update_dim_Customers_SCD2.sql"),
    DimensionSpec("Products", "SCD2", "Staging_Raw_Products", "Dim_Products_SCD2", "update_dim_Products_SCD2.sql"),
)
