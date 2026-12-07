"""Pydantic data-quality models for the staging raw tables.

Run immediately after staging ingestion and *before* any dimension/fact SQL.

Severity model
--------------
* Row level  - a record that violates its schema is QUARANTINED: it is copied to
  ``audit.quarantine`` with field-level reasons, flagged ``is_quarantined = 1`` in
  staging and ignored by every downstream script. Errors on a primary-key field
  (missing, wrong type, duplicate) are tagged ``CRITICAL``, everything else ``ERROR``.
* Batch level - the whole batch is HALTED (task returns ``success: False``) when the
  table is empty or the invalid ratio exceeds ``max_invalid_ratio``.

Rules applied to every table
----------------------------
* strict types (no ``"5"`` -> ``5``, no bool-as-int, no ISO strings as dates), unknown columns rejected
* surrounding whitespace stripped, control characters rejected, lengths capped at the staging DDL size
* keys are positive and fit SQL Server ``INT``; money has at most 4 decimals and a sanity ceiling
* dates lie in ``1900-01-01 .. today`` (or ``today + 1 year`` for planned dates)
* formats: phone numbers, postal codes, country names, customer and territory codes
* cross-field rules (date ordering, employee age, self-reporting) and batch-wide primary-key uniqueness
"""
from __future__ import annotations

import datetime as dt
import json
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Annotated, Any, ClassVar, Final, Literal, NamedTuple

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError, model_validator

Severity = Literal["CRITICAL", "ERROR"]
RawRow = Mapping[str, Any]

MIN_DATE: Final = dt.date(1900, 1, 1)
INT_MAX: Final = 2_147_483_647  # SQL Server INT
MIN_WORKING_AGE_DAYS: Final = 16 * 365
MAX_AMOUNT: Final = Decimal("1000000")  # sanity ceiling for prices / freight
MAX_COUNT: Final = 1_000_000  # sanity ceiling for quantities / stock levels

_CONTROL_CHARS: Final = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")  # tab / CR / LF are allowed


# --------------------------------------------------------------------------- #
# reusable field types
# --------------------------------------------------------------------------- #
def _no_control_chars(value: str) -> str:
    if _CONTROL_CHARS.search(value):
        raise ValueError("contains control characters")
    return value


def _matches(pattern: str, description: str) -> Callable[[str], str]:
    compiled = re.compile(pattern)

    def check(value: str) -> str:
        if not compiled.fullmatch(value):
            raise ValueError(f"not a valid {description}")
        return value

    return check


def _within(days_ahead: int) -> Callable[[dt.date], dt.date]:
    """Date must be between MIN_DATE and ``today + days_ahead`` (evaluated at validation time)."""

    def check(value: dt.date) -> dt.date:
        latest = dt.date.today() + dt.timedelta(days=days_ahead)
        if not MIN_DATE <= value <= latest:
            raise ValueError(f"date {value} is outside the valid range {MIN_DATE}..{latest}")
        return value

    return check


def text(max_length: int | None, *, required: bool = False, fmt: tuple[str, str] | None = None) -> Any:
    """Strict string, ``max_length`` = size of the staging column; ``fmt`` = (regex, description)."""
    rules: list[Any] = [Field(strict=True, min_length=int(required), max_length=max_length),
                        AfterValidator(_no_control_chars)]
    if fmt:
        rules.append(AfterValidator(_matches(*fmt)))
    return Annotated[(str, *rules)]


def _integer(upper: int, *, minimum: int) -> Any:
    return Annotated[int, Field(strict=True, ge=minimum, le=upper)]


def _decimal(*, upper: Decimal | None = None, minimum: Decimal = Decimal(0), exclusive: bool = False,
             digits: int = 19) -> Any:
    bound = {"gt": minimum} if exclusive else {"ge": minimum}
    return Annotated[Decimal, Field(max_digits=digits, decimal_places=4, le=upper, **bound)]


# identifiers and numbers
Key = _integer(INT_MAX, minimum=1)
Count = _integer(MAX_COUNT, minimum=0)
QuantityT = _integer(MAX_COUNT, minimum=1)
Money = _decimal(upper=MAX_AMOUNT)
PositiveMoney = _decimal(upper=MAX_AMOUNT, exclusive=True)
Fraction = _decimal(upper=Decimal(1), digits=5)
Flag = Annotated[bool, Field(strict=True)]

# dates (strict: ISO strings and datetimes are rejected)
PastDate = Annotated[dt.date, Field(strict=True), AfterValidator(_within(0))]
PlannedDate = Annotated[dt.date, Field(strict=True), AfterValidator(_within(366))]

# text, sized to the staging DDL
CustomerCodeT = text(10, required=True, fmt=(r"[A-Z0-9]+", "customer code (A-Z, 0-9)"))
TerritoryCodeT = text(20, required=True, fmt=(r"[A-Za-z0-9]+", "territory code (letters/digits)"))
CompanyNameT = text(200, required=True)
PersonNameT = text(100, required=True)
CountryT = text(100, fmt=(r"[^\W\d_](?:[^\W\d_]|[ .'\-])*", "country name"))
RequiredCountryT = text(100, required=True, fmt=(r"[^\W\d_](?:[^\W\d_]|[ .'\-])*", "country name"))
PhoneT = text(50, fmt=(r"[0-9 ()+\-./xX]+", "phone number"))
PostalCodeT = text(50, fmt=(r"[A-Za-z0-9][A-Za-z0-9 \-]*", "postal code"))
AddressT = text(300)
CityT = text(100)
RegionT = text(100)
Label200 = text(200)
Label100 = text(100)
Label50 = text(50)
Label20 = text(20)
Label500 = text(500)
LongText = text(None)  # NVARCHAR(MAX)


ExtensionT = text(20, fmt=(r"[0-9]+", "phone extension"))
Name100T = text(100, required=True)


# --------------------------------------------------------------------------- #
# models
# --------------------------------------------------------------------------- #
class StagingModel(BaseModel):
    """Base: unknown columns are an error, surrounding whitespace is stripped."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    primary_key: ClassVar[tuple[str, ...]]

    staging_raw_id_sk: Key


class CategoryRecord(StagingModel):
    primary_key = ("CategoryID",)
    CategoryID: Key
    CategoryName: Name100T
    Description: Label500 | None = None


class CustomerRecord(StagingModel):
    primary_key = ("CustomerID",)
    CustomerID: CustomerCodeT
    CompanyName: CompanyNameT
    ContactName: Label200 | None = None
    ContactTitle: Label200 | None = None
    Address: AddressT | None = None
    City: CityT | None = None
    Region: RegionT | None = None
    PostalCode: PostalCodeT | None = None
    Country: RequiredCountryT
    Phone: PhoneT | None = None
    Fax: PhoneT | None = None


class EmployeeRecord(StagingModel):
    primary_key = ("EmployeeID",)
    EmployeeID: Key
    LastName: PersonNameT
    FirstName: PersonNameT
    Title: Label200 | None = None
    TitleOfCourtesy: Label50 | None = None
    BirthDate: PastDate | None = None
    HireDate: PlannedDate | None = None
    Address: AddressT | None = None
    City: CityT | None = None
    Region: RegionT | None = None
    PostalCode: PostalCodeT | None = None
    Country: CountryT | None = None
    HomePhone: PhoneT | None = None
    Extension: ExtensionT | None = None
    Notes: LongText | None = None
    ReportsTo: Key | None = None
    PhotoPath: Label500 | None = None

    @model_validator(mode="after")
    def _hire_and_hierarchy(self) -> EmployeeRecord:
        if self.BirthDate and self.HireDate:
            if self.HireDate <= self.BirthDate:
                raise ValueError("HireDate must be after BirthDate")
            if (self.HireDate - self.BirthDate).days < MIN_WORKING_AGE_DAYS:
                raise ValueError("HireDate implies the employee was younger than 16 when hired")
        if self.ReportsTo is not None and self.ReportsTo == self.EmployeeID:
            raise ValueError("ReportsTo cannot reference the employee itself")
        return self


class OrderRecord(StagingModel):
    primary_key = ("OrderID",)
    OrderID: Key
    CustomerID: CustomerCodeT
    EmployeeID: Key
    OrderDate: PastDate
    RequiredDate: PlannedDate | None = None
    ShippedDate: PastDate | None = None
    ShipVia: Key
    Freight: Money | None = None
    ShipName: Label200 | None = None
    ShipAddress: AddressT | None = None
    ShipCity: CityT | None = None
    ShipRegion: RegionT | None = None
    ShipPostalCode: PostalCodeT | None = None
    ShipCountry: CountryT | None = None
    TerritoryID: TerritoryCodeT

    @model_validator(mode="after")
    def _date_order(self) -> OrderRecord:
        if self.RequiredDate and self.RequiredDate < self.OrderDate:
            raise ValueError("RequiredDate cannot precede OrderDate")
        if self.ShippedDate and self.ShippedDate < self.OrderDate:
            raise ValueError("ShippedDate cannot precede OrderDate")
        return self


class OrderDetailRecord(StagingModel):
    primary_key = ("OrderID", "ProductID")
    OrderID: Key
    ProductID: Key
    UnitPrice: PositiveMoney
    Quantity: QuantityT
    Discount: Fraction


class ProductRecord(StagingModel):
    primary_key = ("ProductID",)
    ProductID: Key
    ProductName: CompanyNameT
    SupplierID: Key | None = None
    CategoryID: Key | None = None
    QuantityPerUnit: Label100 | None = None
    UnitPrice: Money | None = None
    UnitsInStock: Count | None = None
    UnitsOnOrder: Count | None = None
    ReorderLevel: Count | None = None
    Discontinued: Flag | None = None


class RegionRecord(StagingModel):
    primary_key = ("RegionID",)
    RegionID: Key
    RegionDescription: Name100T
    RegionCategory: Label100 | None = None
    RegionImportance: Label100 | None = None


class ShipperRecord(StagingModel):
    primary_key = ("ShipperID",)
    ShipperID: Key
    CompanyName: CompanyNameT
    Phone: PhoneT | None = None


class SupplierRecord(StagingModel):
    primary_key = ("SupplierID",)
    SupplierID: Key
    CompanyName: CompanyNameT
    ContactName: Label200 | None = None
    ContactTitle: Label200 | None = None
    Address: AddressT | None = None
    City: CityT | None = None
    Region: RegionT | None = None
    PostalCode: PostalCodeT | None = None
    Country: RequiredCountryT
    Phone: PhoneT | None = None
    Fax: PhoneT | None = None
    HomePage: LongText | None = None


class TerritoryRecord(StagingModel):
    primary_key = ("TerritoryID",)
    TerritoryID: TerritoryCodeT
    TerritoryDescription: CompanyNameT
    TerritoryCode: Label20 | None = None
    RegionID: Key


class ModelSpec(NamedTuple):
    """Registry entry; unpacks as ``model, primary_key``."""

    model: type[StagingModel]
    primary_key: tuple[str, ...]


def _spec(model: type[StagingModel]) -> ModelSpec:
    return ModelSpec(model, model.primary_key)


STAGING_MODELS: dict[str, ModelSpec] = {
    "Staging_Raw_Categories": _spec(CategoryRecord),
    "Staging_Raw_Customers": _spec(CustomerRecord),
    "Staging_Raw_Employees": _spec(EmployeeRecord),
    "Staging_Raw_OrderDetails": _spec(OrderDetailRecord),
    "Staging_Raw_Orders": _spec(OrderRecord),
    "Staging_Raw_Products": _spec(ProductRecord),
    "Staging_Raw_Region": _spec(RegionRecord),
    "Staging_Raw_Shippers": _spec(ShipperRecord),
    "Staging_Raw_Suppliers": _spec(SupplierRecord),
    "Staging_Raw_Territories": _spec(TerritoryRecord),
}


# --------------------------------------------------------------------------- #
# result containers
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class FieldIssue:
    field: str
    message: str
    severity: Severity

    def as_dict(self) -> dict[str, str]:
        return {"field": self.field, "message": self.message, "severity": self.severity}


@dataclass(frozen=True, slots=True)
class InvalidRow:
    staging_raw_id_sk: Any
    key: dict[str, Any]
    issues: list[FieldIssue]
    record: dict[str, Any]

    @property
    def severity(self) -> Severity:
        return "CRITICAL" if any(i.severity == "CRITICAL" for i in self.issues) else "ERROR"

    def issues_json(self) -> str:
        return json.dumps([i.as_dict() for i in self.issues], default=str)

    def record_json(self) -> str:
        return json.dumps(self.record, default=str)

    def summary(self) -> str:
        return "; ".join(f"{i.field}: {i.message}" for i in self.issues)


@dataclass(slots=True)
class ValidationResult:
    table: str
    rows_read: int = 0
    valid_count: int = 0
    invalid: list[InvalidRow] = field(default_factory=list)

    @property
    def invalid_count(self) -> int:
        return len(self.invalid)

    @property
    def invalid_ratio(self) -> float:
        return self.invalid_count / self.rows_read if self.rows_read else 0.0


# --------------------------------------------------------------------------- #
# validation
# --------------------------------------------------------------------------- #
def _issues_from_error(error: ValidationError, primary_key: tuple[str, ...]) -> list[FieldIssue]:
    issues: list[FieldIssue] = []
    for err in error.errors():
        location = ".".join(str(part) for part in err["loc"]) or "<record>"
        severity: Severity = "CRITICAL" if location in primary_key else "ERROR"
        issues.append(FieldIssue(location, err["msg"].removeprefix("Value error, "), severity))
    return issues


def validate_rows(table: str, rows: Iterable[RawRow]) -> ValidationResult:
    """Validate every row of a staging table with its Pydantic model.

    Also enforces primary-key uniqueness across the batch (the first occurrence wins;
    later duplicates are rejected as CRITICAL) because a duplicate key would corrupt the
    MERGE statements downstream.
    """
    if table not in STAGING_MODELS:
        raise KeyError(f"No validator registered for staging table {table!r}")
    model, primary_key = STAGING_MODELS[table]
    result = ValidationResult(table=table)
    seen_keys: set[tuple[Any, ...]] = set()

    for row in rows:
        result.rows_read += 1
        record = dict(row)
        key = {name: record.get(name) for name in primary_key}
        row_id = record.get("staging_raw_id_sk")
        try:
            model.model_validate(record)
        except ValidationError as exc:
            result.invalid.append(InvalidRow(row_id, key, _issues_from_error(exc, primary_key), record))
            continue

        key_values = tuple(key.values())
        if key_values in seen_keys:
            issue = FieldIssue(",".join(primary_key), f"duplicate primary key {key_values}", "CRITICAL")
            result.invalid.append(InvalidRow(row_id, key, [issue], record))
            continue
        seen_keys.add(key_values)
        result.valid_count += 1

    return result
