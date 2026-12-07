"""Build the four demo input files from tools/raw_data_source_original.xlsx (the untouched real data).

    uv run python tools/make_sample_data.py

Each workbook has the 10 sheets; Orders/OrderDetails are split by OrderDate into four consecutive intervals.
File names carry the order-date interval (YYYYMMDD_YYYYMMDD) = the --start_date/--end_date to run with. Run in order:
  <start>_<end>_clean     no bad rows at all                                  -> SUCCESS, nothing quarantined
  ..._bad_under_threshold some bad rows, every table < 20 % invalid           -> SUCCESS, rows quarantined / Fact_Error
  ..._bad_under_threshold other bad rows + business changes (SCD1-4, deletes) -> SUCCESS, rows quarantined / Fact_Error
  ..._bad_beyond_threshold 2 of 3 Shippers invalid (67 % > 20 %)               -> circuit breaker: run FAILS, nothing loaded
Prints the defect catalogue (also in the README).
"""
from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path
from typing import Any, NamedTuple

from openpyxl import Workbook, load_workbook

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "tools" / "raw_data_source_original.xlsx"  # untouched copy of the real data


class OutputFile(NamedTuple):
    number: int
    path: Path
    start: dt.date
    end: dt.date
    purpose: str


def _file(number: int, name: str, start: dt.date, end: dt.date, purpose: str) -> OutputFile:
    return OutputFile(number, ROOT / "data" / f"raw_data_source_{start:%Y%m%d}_{end:%Y%m%d}_{name}.xlsx", start, end, purpose)


D = dt.date
FILES = (
    _file(1, "clean", D(1996, 7, 1), D(1996, 12, 31), "all rows clean"),
    _file(2, "bad_under_threshold", D(1997, 1, 1), D(1997, 4, 30), "bad rows below the 20 % threshold"),
    _file(3, "bad_under_threshold", D(1997, 5, 1), D(1997, 9, 30), "other bad rows below the threshold + SCD changes"),
    _file(4, "bad_beyond_threshold", D(1997, 10, 1), D(1998, 12, 31), "bad rows above the threshold -> circuit breaker"),
)

N_CUSTOMERS, N_PRODUCTS, N_ORDERS, LINES_PER_ORDER = 12, 77, 80, 3
SHEETS = ("Categories", "Customers", "Employees", "OrderDetails", "Orders", "Products", "Region",
          "Shippers", "Suppliers", "Territories")

Data = dict[str, tuple[list[str], list[list[Any]]]]
DEFECTS: list[tuple[int, str, str, str, str]] = []  # (file no., sheet, key, expected outcome, reason)
CHANGES: list[tuple[str, str]] = []                 # (table, change in file 3 vs the earlier files)

QUARANTINED, CRITICAL = "QUARANTINED", "QUARANTINED (CRITICAL)"
TO_FACT_ERROR = "LOADED, line -> Fact_Error"


def read_all() -> Data:
    wb = load_workbook(SOURCE, read_only=True, data_only=True)
    out: Data = {}
    for ws in wb:
        rows = list(ws.iter_rows(values_only=True))
        out[ws.title] = (list(rows[0]), [list(r) for r in rows[1:]])
    wb.close()
    return out


def build_clean() -> Data:
    """Small, referentially consistent subset of the real data (no defects)."""
    src = read_all()
    col = {name: {c: i for i, c in enumerate(cols)} for name, (cols, _) in src.items()}
    customers = src["Customers"][1][:N_CUSTOMERS]
    cust_ids = {r[0] for r in customers}
    products = src["Products"][1][:N_PRODUCTS]
    prod_ids = {r[0] for r in products}

    details_by_order: dict[int, list[list[Any]]] = {}
    for r in src["OrderDetails"][1]:
        if r[col["OrderDetails"]["ProductID"]] in prod_ids:
            details_by_order.setdefault(r[0], []).append(r)
    candidates = sorted((r for r in src["Orders"][1]
                         if r[col["Orders"]["CustomerID"]] in cust_ids and r[0] in details_by_order),
                        key=lambda r: r[0])
    step = max(1, len(candidates) // N_ORDERS)          # spread the sample over the whole date range
    orders = candidates[::step][:N_ORDERS]
    details = [d for o in orders for d in details_by_order[o[0]][:LINES_PER_ORDER]]
    terr_ids = {r[col["Orders"]["TerritoryID"]] for r in orders}
    territories = [r for r in src["Territories"][1] if r[0] in terr_ids]
    territories += [r for r in src["Territories"][1] if r[0] not in terr_ids][: max(0, 12 - len(territories))]

    rows = {"Region": src["Region"][1], "Territories": territories, "Suppliers": src["Suppliers"][1][:8],
            "Categories": src["Categories"][1], "Shippers": src["Shippers"][1], "Employees": src["Employees"][1],
            "Customers": customers, "Products": products, "Orders": orders, "OrderDetails": details}
    return {name: (src[name][0], [r[:] for r in rs]) for name, rs in rows.items()}


def split_by_date(data: Data, window: tuple[dt.date, dt.date]) -> Data:
    """Copy of ``data`` whose Orders/OrderDetails only cover ``window`` (inclusive)."""
    order_date = data["Orders"][0].index("OrderDate")
    kept = [r[:] for r in data["Orders"][1] if window[0] <= r[order_date].date() <= window[1]]
    ids = {r[0] for r in kept}
    out: Data = {k: (cols, [r[:] for r in rows]) for k, (cols, rows) in data.items()}
    out["Orders"] = (data["Orders"][0], kept)
    out["OrderDetails"] = (data["OrderDetails"][0], [r[:] for r in data["OrderDetails"][1] if r[0] in ids])
    return out


class Part:
    """One output workbook: mutate rows by (sheet, index, column) and record what was planted / changed."""

    def __init__(self, number: int, data: Data) -> None:
        self.n, self.data = number, data
        self.col = {name: {c: i for i, c in enumerate(cols)} for name, (cols, _) in data.items()}

    def rows(self, sheet: str) -> list[list[Any]]:
        return self.data[sheet][1]

    def get(self, sheet: str, index: int, column: str) -> Any:
        return self.rows(sheet)[index][self.col[sheet][column]]

    def set(self, sheet: str, index: int, column: str, value: Any) -> list[Any]:
        row = self.rows(sheet)[index]
        row[self.col[sheet][column]] = value
        return row

    def plant(self, sheet: str, key: Any, outcome: str, reason: str) -> None:
        DEFECTS.append((self.n, sheet, str(key), outcome, reason))


def apply_changes_later(p: Part) -> None:
    """Business changes between load 1 and load 2 (every SCD type + deletes)."""
    row = p.set("Region", 1, "RegionDescription", p.get("Region", 1, "RegionDescription") + " (renamed)")
    CHANGES.append(("Dim_Region_SCD1", f"region {row[0]} description overwritten in place"))
    row = p.set("Customers", 0, "City", "Newtown")
    CHANGES.append(("Dim_Customers_SCD2", f"customer {row[0]} moves city -> old version expired, new version created"))
    row = p.set("Products", 0, "UnitPrice", float(p.get("Products", 0, "UnitPrice")) + 2)
    CHANGES.append(("Dim_Products_SCD2", f"product {row[0]} price +2 -> new version; new fact rows use it"))
    row = p.set("Suppliers", 0, "City", "Newcastle")
    CHANGES.append(("Dim_Suppliers_SCD4", f"supplier {row[0]} changes city -> prior state archived in Dim_Suppliers_SCD4_History"))
    old = p.get("Territories", 1, "TerritoryDescription")
    row = p.set("Territories", 1, "TerritoryDescription", old + " North")
    CHANGES.append(("Dim_Territories_SCD3", f"territory {row[0]} description -> _Current new value, _Prior = '{old}'"))
    gone = p.rows("Territories").pop()
    CHANGES.append(("Dim_Territories_SCD3", f"territory {gone[0]} removed from source -> deleted"))
    row = p.set("Categories", 0, "Description", "updated description")
    CHANGES.append(("Dim_Categories_SCD1", f"category {row[0]} description overwritten"))
    gone = p.rows("Categories").pop(7)
    CHANGES.append(("Dim_Categories_SCD1", f"category {gone[0]} removed from source -> deleted"))
    gone = p.rows("Employees").pop(8)
    CHANGES.append(("Dim_Employees_SCD1", f"employee {gone[0]} removed from source -> deleted (their orders -> Fact_Error)"))


def plant_file2(p: Part) -> None:
    r = p.set("Territories", 0, "TerritoryDescription", None)
    p.plant("Territories", r[0], QUARANTINED, "TerritoryDescription is blank")
    r = p.set("Suppliers", 1, "Country", None)
    p.plant("Suppliers", r[0], QUARANTINED, "Country is missing")
    r = p.set("Employees", 3, "HireDate", dt.datetime(1930, 1, 1))
    o = p.set("Orders", 7, "EmployeeID", r[0])
    p.plant("Employees", r[0], QUARANTINED, f"HireDate precedes BirthDate -> order {o[0]} lines go to Fact_Error (EMPLOYEE_NOT_FOUND)")
    r = p.set("Customers", 2, "CompanyName", None)
    o = p.set("Orders", 8, "CustomerID", r[0])
    p.plant("Customers", r[0], QUARANTINED, f"CompanyName is blank -> order {o[0]} lines go to Fact_Error (CUSTOMER_NOT_FOUND)")
    r = p.set("Customers", 3, "PostalCode", "#!?")
    p.plant("Customers", r[0], QUARANTINED, "PostalCode is not a valid postal code")
    r = p.set("Products", 4, "UnitPrice", -9.5)
    p.plant("Products", r[0], QUARANTINED, "UnitPrice is negative")
    r = p.set("Orders", 6, "ShippedDate", p.get("Orders", 6, "OrderDate") - dt.timedelta(days=30))
    p.plant("Orders", r[0], QUARANTINED, "ShippedDate is before OrderDate (its lines then go to Fact_Error)")
    r = p.set("Orders", 10, "ShipPostalCode", "!!")
    p.plant("Orders", r[0], QUARANTINED, "ShipPostalCode is not a valid postal code")
    for i, column, value, why in ((3, "Quantity", 0, "Quantity = 0"),
                                  (11, "Discount", 1.5, "Discount 1.5 outside [0, 1]"),
                                  (20, "Quantity", 2_000_000, "Quantity above the 1,000,000 ceiling")):
        r = p.set("OrderDetails", i, column, value)
        p.plant("OrderDetails", f"{r[0]}/{r[1]}", QUARANTINED, why)
    details = p.rows("OrderDetails")
    twin = details[25][:]
    twin[p.col["OrderDetails"]["Quantity"]] = 99
    details.append(twin)
    p.plant("OrderDetails", f"{twin[0]}/{twin[1]}", CRITICAL, "duplicate primary key (OrderID, ProductID)")
    product_id = p.rows("Products")[1][0]
    details.append([99999, product_id, 12.0, 1, 0.0])
    p.plant("OrderDetails", f"99999/{product_id}", TO_FACT_ERROR, "order 99999 does not exist (ORDER_NOT_FOUND)")


def plant_file3(p: Part) -> None:
    territories = p.rows("Territories")
    extra = territories[0][:]
    extra[0] = "01 581"
    territories.append(extra)
    p.plant("Territories", extra[0], CRITICAL, "TerritoryID is not alphanumeric")
    r = p.set("Suppliers", 3, "Phone", "n/a")
    p.plant("Suppliers", r[0], QUARANTINED, "Phone is not a valid phone number")
    categories = p.rows("Categories")
    dup = categories[2][:]
    dup[p.col["Categories"]["CategoryName"]] = "Beverages (duplicate key)"
    categories.append(dup)
    p.plant("Categories", dup[0], CRITICAL, "duplicate primary key CategoryID (2nd occurrence)")
    r = p.set("Employees", 5, "HireDate", p.get("Employees", 5, "BirthDate") + dt.timedelta(days=12 * 365))
    p.plant("Employees", r[0], QUARANTINED, "hired at age 12 (must be >= 16)")
    customers = p.rows("Customers")
    nokey = customers[5][:]
    nokey[0] = None
    customers.append(nokey)
    p.plant("Customers", "<null key>", CRITICAL, "CustomerID is NULL")
    badid = customers[6][:]
    badid[0] = "bad id"
    customers.append(badid)
    p.plant("Customers", badid[0], CRITICAL, "CustomerID must be A-Z / 0-9")
    r = p.set("Products", 9, "ProductName", "   ")
    p.plant("Products", r[0], QUARANTINED, "ProductName is blank")
    r = p.set("Products", 12, "ReorderLevel", -5)
    p.plant("Products", r[0], QUARANTINED, "ReorderLevel is negative")
    r = p.set("Products", 15, "UnitsInStock", 2_000_000)
    p.plant("Products", r[0], QUARANTINED, "UnitsInStock above the 1,000,000 ceiling")
    r = p.set("Orders", 3, "RequiredDate", p.get("Orders", 3, "OrderDate") - dt.timedelta(days=1))
    p.plant("Orders", r[0], QUARANTINED, "RequiredDate is before OrderDate (its lines then go to Fact_Error)")
    r = p.set("Orders", 5, "Freight", 2_000_000)
    p.plant("Orders", r[0], QUARANTINED, "Freight above the 1,000,000 ceiling")
    r = p.set("Orders", 8, "ShippedDate", dt.datetime(2099, 1, 1))
    p.plant("Orders", r[0], QUARANTINED, "ShippedDate is in the future")
    details = p.rows("OrderDetails")
    r = p.set("OrderDetails", 4, "UnitPrice", -5)
    p.plant("OrderDetails", f"{r[0]}/{r[1]}", QUARANTINED, "UnitPrice is negative")
    r = p.set("OrderDetails", 14, "UnitPrice", 2_000_000)
    p.plant("OrderDetails", f"{r[0]}/{r[1]}", QUARANTINED, "UnitPrice above the 1,000,000 ceiling")
    twin = details[22][:]
    twin[p.col["OrderDetails"]["Quantity"]] = 99
    details.append(twin)
    p.plant("OrderDetails", f"{twin[0]}/{twin[1]}", CRITICAL, "duplicate primary key (OrderID, ProductID)")
    # these pass validation but fail the dimension lookups -> Fact_Error
    orders = p.rows("Orders")
    ghost = orders[0][:]
    ghost[0] = 90001
    ghost[p.col["Orders"]["CustomerID"]] = "GHOST"
    ghost[p.col["Orders"]["ShippedDate"]] = None
    orders.append(ghost)
    details.append([90001, p.rows("Products")[0][0], 10.0, 2, 0.0])
    p.plant("Orders", "90001", TO_FACT_ERROR, "CustomerID 'GHOST' does not exist (CUSTOMER_NOT_FOUND:GHOST)")
    details.append([orders[0][0], 777, 8.0, 1, 0.0])
    p.plant("OrderDetails", f"{orders[0][0]}/777", TO_FACT_ERROR, "product 777 does not exist (PRODUCT_NOT_FOUND:777)")


def plant_file4(p: Part) -> None:
    """More than 20 % of Shippers invalid -> validation HALTS the whole run (circuit breaker)."""
    r = p.set("Shippers", 1, "ShipperID", -2)
    p.plant("Shippers", r[0], "BREAKER (batch halted)", "ShipperID is negative")
    r = p.set("Shippers", 2, "CompanyName", None)
    p.plant("Shippers", r[1] or r[0], "BREAKER (batch halted)", "CompanyName is blank -> 2 of 3 rows invalid = 67 % > 20 %")


def write(path: Path, data: Data) -> None:
    wb = Workbook()
    wb.remove(wb.active)
    for name in SHEETS:
        cols, rows = data[name]
        ws = wb.create_sheet(name)
        ws.append(cols)
        for r in rows:
            ws.append(r)
    wb.save(path)


def main() -> int:
    clean = build_clean()
    parts = {f.number: Part(f.number, split_by_date(clean, (f.start, f.end))) for f in FILES}
    apply_changes_later(parts[3])  # before planting, so removed rows can't collide with defect rows
    plant_file2(parts[2])
    plant_file3(parts[3])
    plant_file4(parts[4])
    for f in FILES:
        write(f.path, parts[f.number].data)
        data = parts[f.number].data
        print(f"Wrote {f.path.relative_to(ROOT)}  ({sum(len(r) for _, r in data.values())} rows)  "
              f"--start_date {f.start} --end_date {f.end}  [{f.purpose}]")
        print("  " + ", ".join(f"{name} {len(rows)}" for name, (_, rows) in data.items()))
    print("\n| File | Sheet | Row key | Expected outcome | Planted defect |\n|---|---|---|---|---|")
    for n, sheet, key, outcome, reason in DEFECTS:
        print(f"| {n} | {sheet} | {key} | {outcome} | {reason} |")
    print("\n| Table | Change in file 3 (vs the earlier files) |\n|---|---|")
    for table, what in CHANGES:
        print(f"| {table} | {what} |")
    return 0


if __name__ == "__main__":
    sys.exit(main())
