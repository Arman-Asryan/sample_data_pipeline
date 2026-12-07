"""Pydantic staging models: accept good records, reject bad types / keys / ranges."""
from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest
from pydantic import ValidationError

from pipeline_dimensional_data import validators as v
from pipeline_dimensional_data.config import STAGING_TABLES


def order_detail(**kw):
    base = {"staging_raw_id_sk": 1, "OrderID": 10248, "ProductID": 11, "UnitPrice": Decimal("14.0000"),
            "Quantity": 12, "Discount": Decimal("0.05")}
    return {**base, **kw}


def order(**kw):
    base = {"staging_raw_id_sk": 1, "OrderID": 10248, "CustomerID": "VINET", "EmployeeID": 5,
            "OrderDate": dt.date(1996, 7, 4), "RequiredDate": dt.date(1996, 8, 1),
            "ShippedDate": dt.date(1996, 7, 16), "ShipVia": 3, "Freight": Decimal("32.38"),
            "ShipName": "x", "ShipAddress": "x", "ShipCity": "x", "ShipRegion": None,
            "ShipPostalCode": None, "ShipCountry": "France", "TerritoryID": "19713"}
    return {**base, **kw}


def employee(**kw):
    base = {"staging_raw_id_sk": 1, "EmployeeID": 1, "LastName": "Davolio", "FirstName": "Nancy",
            "Title": None, "TitleOfCourtesy": None, "BirthDate": dt.date(1948, 12, 8),
            "HireDate": dt.date(1992, 5, 1), "Address": None, "City": None, "Region": None,
            "PostalCode": None, "Country": None, "HomePhone": None, "Extension": None, "Notes": None,
            "ReportsTo": 2, "PhotoPath": None}
    return {**base, **kw}


class TestOrderDetail:
    def test_accepts_valid(self):
        assert v.OrderDetailRecord.model_validate(order_detail()).Quantity == 12

    @pytest.mark.parametrize("override", [
        {"Quantity": 0}, {"Quantity": -3}, {"UnitPrice": Decimal("0")}, {"UnitPrice": Decimal("-1")},
        {"Discount": Decimal("1.01")}, {"Discount": Decimal("-0.01")},
        {"OrderID": None}, {"ProductID": 0},
        {"Quantity": "12"},          # strict: no str -> int coercion
        {"Quantity": 1.5},           # strict: float is not an int
        {"Quantity": True},          # strict: bool is not an int
        {"UnitPrice": "abc"},
    ])
    def test_rejects_invalid(self, override):
        with pytest.raises(ValidationError):
            v.OrderDetailRecord.model_validate(order_detail(**override))

    def test_discount_bounds_are_inclusive(self):
        v.OrderDetailRecord.model_validate(order_detail(Discount=Decimal("0")))
        v.OrderDetailRecord.model_validate(order_detail(Discount=Decimal("1")))

    def test_missing_required_key(self):
        record = order_detail()
        del record["OrderID"]
        with pytest.raises(ValidationError):
            v.OrderDetailRecord.model_validate(record)

    def test_unknown_column_forbidden(self):
        with pytest.raises(ValidationError):
            v.OrderDetailRecord.model_validate(order_detail(Surprise=1))


class TestOrder:
    def test_accepts_valid_and_unshipped(self):
        v.OrderRecord.model_validate(order())
        v.OrderRecord.model_validate(order(ShippedDate=None))

    @pytest.mark.parametrize("override", [
        {"ShippedDate": dt.date(1996, 7, 1)},        # before order
        {"RequiredDate": dt.date(1996, 7, 1)},
        {"OrderDate": dt.date(1850, 1, 1)},          # out of range
        {"OrderDate": None}, {"OrderDate": "1996-07-04"},
        {"CustomerID": None}, {"CustomerID": ""}, {"CustomerID": "TOOLONGKEY123"},
        {"Freight": Decimal("-1")}, {"TerritoryID": None}, {"ShipVia": 0},
    ])
    def test_rejects_invalid(self, override):
        with pytest.raises(ValidationError):
            v.OrderRecord.model_validate(order(**override))


class TestEmployee:
    def test_accepts_valid(self):
        v.EmployeeRecord.model_validate(employee())

    def test_hired_before_born(self):
        with pytest.raises(ValidationError, match="HireDate"):
            v.EmployeeRecord.model_validate(employee(HireDate=dt.date(1940, 1, 1)))

    def test_cannot_report_to_self(self):
        with pytest.raises(ValidationError, match="ReportsTo"):
            v.EmployeeRecord.model_validate(employee(ReportsTo=1))

    def test_future_birth_date_rejected(self):
        with pytest.raises(ValidationError):
            v.EmployeeRecord.model_validate(employee(BirthDate=dt.date.today() + dt.timedelta(days=800),
                                                     HireDate=dt.date.today() + dt.timedelta(days=900)))


class TestOtherEntities:
    def test_product(self):
        base = {"staging_raw_id_sk": 1, "ProductID": 1, "ProductName": "Chai", "SupplierID": 1, "CategoryID": 1,
                "QuantityPerUnit": "x", "UnitPrice": Decimal("18"), "UnitsInStock": 39, "UnitsOnOrder": 0,
                "ReorderLevel": 10, "Discontinued": False}
        v.ProductRecord.model_validate(base)
        for bad in ({"UnitPrice": Decimal("-1")}, {"UnitsInStock": -1}, {"Discontinued": "no"}, {"ProductName": "  "}):
            with pytest.raises(ValidationError):
                v.ProductRecord.model_validate({**base, **bad})

    def test_region_shipper_category_territory_supplier_customer(self):
        v.RegionRecord.model_validate({"staging_raw_id_sk": 1, "RegionID": 1, "RegionDescription": "East",
                                       "RegionCategory": None, "RegionImportance": None})
        v.ShipperRecord.model_validate({"staging_raw_id_sk": 1, "ShipperID": 1, "CompanyName": "S", "Phone": None})
        v.CategoryRecord.model_validate({"staging_raw_id_sk": 1, "CategoryID": 1, "CategoryName": "B", "Description": None})
        v.TerritoryRecord.model_validate({"staging_raw_id_sk": 1, "TerritoryID": "01581", "TerritoryDescription": "W",
                                          "TerritoryCode": "WE", "RegionID": 1})
        with pytest.raises(ValidationError):
            v.TerritoryRecord.model_validate({"staging_raw_id_sk": 1, "TerritoryID": 1581, "TerritoryDescription": "W",
                                              "TerritoryCode": "WE", "RegionID": 1})  # key must be str
        with pytest.raises(ValidationError):
            v.SupplierRecord.model_validate({"staging_raw_id_sk": 1, "SupplierID": 1, "CompanyName": "S", "Country": None})
        with pytest.raises(ValidationError):
            v.CustomerRecord.model_validate({"staging_raw_id_sk": 1, "CustomerID": "A", "CompanyName": None, "Country": "x"})


class TestRegistry:
    def test_every_staging_table_has_a_model_matching_its_columns(self):
        for spec in STAGING_TABLES:
            model, pk = v.STAGING_MODELS[spec.table]
            assert set(model.model_fields) == {"staging_raw_id_sk", *spec.columns}, spec.table
            assert set(pk) <= set(spec.columns)


class TestValidateRows:
    def test_counts_and_details(self):
        rows = [order_detail(staging_raw_id_sk=1),
                order_detail(staging_raw_id_sk=2, ProductID=12, Quantity=0),
                order_detail(staging_raw_id_sk=3, ProductID=13)]
        result = v.validate_rows("Staging_Raw_OrderDetails", rows)
        assert (result.rows_read, result.valid_count, result.invalid_count) == (3, 2, 1)
        bad = result.invalid[0]
        assert bad.staging_raw_id_sk == 2 and bad.key == {"OrderID": 10248, "ProductID": 12}
        assert bad.issues[0].field == "Quantity" and bad.severity == "ERROR"
        assert result.invalid_ratio == pytest.approx(1 / 3)

    def test_null_primary_key_is_critical(self):
        result = v.validate_rows("Staging_Raw_OrderDetails", [order_detail(OrderID=None)])
        assert result.invalid[0].severity == "CRITICAL"

    def test_duplicate_keys_flagged_first_wins(self):
        rows = [order_detail(staging_raw_id_sk=1), order_detail(staging_raw_id_sk=2)]
        result = v.validate_rows("Staging_Raw_OrderDetails", rows)
        assert result.valid_count == 1 and result.invalid[0].staging_raw_id_sk == 2
        assert "duplicate primary key" in result.invalid[0].summary()
        assert result.invalid[0].severity == "CRITICAL"

    def test_unknown_table(self):
        with pytest.raises(KeyError):
            v.validate_rows("Nope", [])

    def test_empty_batch(self):
        result = v.validate_rows("Staging_Raw_Orders", [])
        assert result.rows_read == 0 and result.invalid_ratio == 0.0

    def test_json_serialisation_of_invalid_row(self):
        result = v.validate_rows("Staging_Raw_Orders", [order(OrderDate=None)])
        bad = result.invalid[0]
        assert "OrderDate" in bad.issues_json() and "1996" not in bad.issues_json()
        assert '"CustomerID": "VINET"' in bad.record_json()


def customer(**kw):
    base = {"staging_raw_id_sk": 1, "CustomerID": "ALFKI", "CompanyName": "Alfreds", "ContactName": "Maria",
            "ContactTitle": None, "Address": "Obere Str. 57", "City": "Berlin", "Region": None,
            "PostalCode": "12209", "Country": "Germany", "Phone": "030-0074321", "Fax": "030-0076545"}
    return {**base, **kw}


class TestFieldRules:
    """Format, length, range and cross-field rules added on top of the type checks."""

    def test_valid_customer_with_international_formats(self):
        for override in ({}, {"Phone": "(171) 555-7788", "PostalCode": "WA1 1DP", "Country": "Côte d'Ivoire"},
                         {"Phone": "+44 20 7946 0958 x12", "PostalCode": "S-958 22", "Country": "U.K."}):
            v.CustomerRecord.model_validate(customer(**override))

    @pytest.mark.parametrize("override, message", [
        ({"Phone": "call me"}, "phone number"),
        ({"Fax": "12;34"}, "phone number"),
        ({"PostalCode": "#!?"}, "postal code"),
        ({"Country": "G3rmany"}, "country name"),
        ({"Country": "123"}, "country name"),
        ({"CustomerID": "alfki"}, "customer code"),
        ({"CustomerID": "AL FK"}, "customer code"),
        ({"CompanyName": "bad\x00name"}, "control characters"),
        ({"CompanyName": "x" * 201}, "at most 200"),
        ({"City": "y" * 101}, "at most 100"),
        ({"staging_raw_id_sk": 0}, "greater than or equal to 1"),
        ({"staging_raw_id_sk": 2**31}, "less than or equal to"),
    ])
    def test_customer_rules(self, override, message):
        with pytest.raises(ValidationError, match=message):
            v.CustomerRecord.model_validate(customer(**override))

    def test_whitespace_is_stripped_before_checks(self):
        assert v.CustomerRecord.model_validate(customer(CompanyName="  Alfreds  ")).CompanyName == "Alfreds"
        with pytest.raises(ValidationError):
            v.CustomerRecord.model_validate(customer(CompanyName="   "))

    def test_newlines_allowed_in_free_text_but_not_other_control_chars(self):
        v.EmployeeRecord.model_validate(employee(Notes="line1\nline2\ttabbed"))
        with pytest.raises(ValidationError, match="control characters"):
            v.EmployeeRecord.model_validate(employee(Notes="bell\x07"))

    @pytest.mark.parametrize("override", [
        {"HireDate": dt.date(1960, 1, 1), "BirthDate": dt.date(1948, 12, 8)},  # hired at 11
        {"BirthDate": dt.date.today() + dt.timedelta(days=1), "HireDate": None},  # born tomorrow
        {"Extension": "12ab"}, {"HomePhone": "n/a"}, {"ReportsTo": 0}, {"EmployeeID": 2**31},
    ])
    def test_employee_rules(self, override):
        with pytest.raises(ValidationError):
            v.EmployeeRecord.model_validate(employee(**override))

    def test_planned_dates_may_be_up_to_a_year_ahead_but_actual_dates_may_not(self):
        soon = dt.date.today() + dt.timedelta(days=30)
        v.OrderRecord.model_validate(order(OrderDate=dt.date.today(), RequiredDate=soon, ShippedDate=None))
        v.EmployeeRecord.model_validate(employee(HireDate=soon))
        with pytest.raises(ValidationError):
            v.OrderRecord.model_validate(order(OrderDate=soon, RequiredDate=None, ShippedDate=None))
        with pytest.raises(ValidationError):
            v.OrderRecord.model_validate(order(ShippedDate=soon))

    @pytest.mark.parametrize("override", [
        {"Freight": Decimal("1000000.01")}, {"Freight": Decimal("1.00001")},  # ceiling / 4 decimals
        {"TerritoryID": "01 581"}, {"ShipCountry": "F4"}, {"ShipPostalCode": "!!"},
    ])
    def test_order_rules(self, override):
        with pytest.raises(ValidationError):
            v.OrderRecord.model_validate(order(**override))

    @pytest.mark.parametrize("override", [
        {"Quantity": 1_000_001}, {"UnitPrice": Decimal("1000001")}, {"Discount": Decimal("0.00001")},
    ])
    def test_order_detail_ceilings_and_precision(self, override):
        with pytest.raises(ValidationError):
            v.OrderDetailRecord.model_validate(order_detail(**override))

    def test_product_limits(self):
        base = {"staging_raw_id_sk": 1, "ProductID": 1, "ProductName": "Chai", "UnitsInStock": 5}
        v.ProductRecord.model_validate(base)
        for bad in ({"UnitsOnOrder": 1_000_001}, {"ReorderLevel": -1}, {"QuantityPerUnit": "q" * 101},
                    {"Discontinued": 1}, {"UnitPrice": Decimal("1000001")}):
            with pytest.raises(ValidationError):
                v.ProductRecord.model_validate({**base, **bad})

    def test_territory_and_region_rules(self):
        with pytest.raises(ValidationError, match="territory code"):
            v.TerritoryRecord.model_validate({"staging_raw_id_sk": 1, "TerritoryID": "A-1",
                                              "TerritoryDescription": "W", "RegionID": 1})
        with pytest.raises(ValidationError):
            v.RegionRecord.model_validate({"staging_raw_id_sk": 1, "RegionID": 1, "RegionDescription": "r" * 101})


class TestRegistryMetadata:
    def test_primary_keys_come_from_the_models(self):
        for model, pk in v.STAGING_MODELS.values():
            assert pk == model.primary_key and pk and set(pk) <= set(model.model_fields)

    def test_registry_unpacks_like_a_tuple(self):
        model, pk = v.STAGING_MODELS["Staging_Raw_OrderDetails"]
        assert model is v.OrderDetailRecord and pk == ("OrderID", "ProductID")

    def test_issue_messages_are_readable(self):
        result = v.validate_rows("Staging_Raw_Customers", [customer(Phone="call me", Country="G3")])
        assert {i.field for i in result.invalid[0].issues} == {"Phone", "Country"}
        assert "not a valid phone number" in result.invalid[0].summary()
