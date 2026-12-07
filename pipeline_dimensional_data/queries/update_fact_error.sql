/* ============================================================================
   update_fact_error.sql                Fact_Error routing via MERGE

   Placeholders: {database} {schema} {table}
   Runtime variables: @execution_id, @start_date, @end_date (inclusive), @now, @rows_* counters

   Collects every validated order line that could NOT enter Fact_Orders because a
   natural key is missing or does not resolve to a dimension member:
     ORDER_NOT_FOUND, CUSTOMER_NOT_FOUND, EMPLOYEE_NOT_FOUND, SHIPPER_NOT_FOUND,
     TERRITORY_NOT_FOUND, PRODUCT_NOT_FOUND
   Scope: lines whose order date is in the window, plus lines without any order
   (they have no date, so they are always re-evaluated).
   Self-healing: a line that is now resolvable is no longer in the source set and
   is therefore deleted from Fact_Error.
   Must run AFTER all dimensions (same window as update_fact.sql).
   ============================================================================ */
DECLARE @changes TABLE (change_action NVARCHAR(10) NOT NULL);
DECLARE @end_exclusive DATE = DATEADD(DAY, 1, @end_date);

DROP TABLE IF EXISTS #fact_error_src;

SELECT x.staging_raw_id_sk, x.OrderID, x.ProductID, x.CustomerID, x.EmployeeID, x.ShipVia, x.TerritoryID,
       x.OrderDate, x.UnitPrice, x.Quantity, x.Discount, x.SOR_SK,
       CAST(CONCAT_WS(';',
           CASE WHEN x.o_OrderID IS NULL THEN 'ORDER_NOT_FOUND' END,
           CASE WHEN x.o_OrderID IS NOT NULL AND x.Customer_TABLE_SK  IS NULL THEN 'CUSTOMER_NOT_FOUND:'  + ISNULL(x.CustomerID, 'NULL') END,
           CASE WHEN x.o_OrderID IS NOT NULL AND x.Employee_DURABLE_SK  IS NULL THEN 'EMPLOYEE_NOT_FOUND:'  + ISNULL(CAST(x.EmployeeID AS NVARCHAR(20)), 'NULL') END,
           CASE WHEN x.o_OrderID IS NOT NULL AND x.Shipper_DURABLE_SK   IS NULL THEN 'SHIPPER_NOT_FOUND:'   + ISNULL(CAST(x.ShipVia AS NVARCHAR(20)), 'NULL') END,
           CASE WHEN x.o_OrderID IS NOT NULL AND x.Territory_DURABLE_SK IS NULL THEN 'TERRITORY_NOT_FOUND:' + ISNULL(x.TerritoryID, 'NULL') END,
           CASE WHEN x.Product_TABLE_SK IS NULL THEN 'PRODUCT_NOT_FOUND:' + CAST(x.ProductID AS NVARCHAR(20)) END
       ) AS NVARCHAR(500)) AS error_reason
INTO #fact_error_src
FROM (
    SELECT od.staging_raw_id_sk, od.OrderID, od.ProductID, od.UnitPrice, od.Quantity, od.Discount,
           o.OrderID AS o_OrderID, o.CustomerID, o.EmployeeID, o.ShipVia, o.TerritoryID, o.OrderDate,
           c.Customer_TABLE_SK, e.Employee_DURABLE_SK, p.Product_TABLE_SK, sh.Shipper_DURABLE_SK, tr.Territory_DURABLE_SK, r.SOR_SK
    FROM [{database}].[{schema}].[Staging_Raw_OrderDetails] AS od
    LEFT JOIN [{database}].[{schema}].[Staging_Raw_Orders]  AS o  ON o.OrderID = od.OrderID AND o.is_quarantined = 0
    LEFT JOIN [{database}].[{schema}].[Dim_Customers_SCD2]       AS c  ON c.CustomerID_NK   = o.CustomerID AND c.IsCurrent = 1
    LEFT JOIN [{database}].[{schema}].[Dim_Employees_SCD1]       AS e  ON e.EmployeeID_NK   = o.EmployeeID
    LEFT JOIN [{database}].[{schema}].[Dim_Products_SCD2]        AS p  ON p.ProductID_NK    = od.ProductID AND p.IsCurrent = 1
    LEFT JOIN [{database}].[{schema}].[Dim_Shippers_SCD1]        AS sh ON sh.ShipperID_NK   = o.ShipVia
    LEFT JOIN [{database}].[{schema}].[Dim_Territories_SCD3]     AS tr ON tr.TerritoryID_NK = o.TerritoryID
    JOIN [{database}].[{schema}].[Dim_SOR]                  AS r  ON r.staging_raw_table_name = 'Staging_Raw_OrderDetails'
    WHERE od.is_quarantined = 0
      AND (o.OrderID IS NULL OR (o.OrderDate >= @start_date AND o.OrderDate < @end_exclusive))
) AS x
WHERE x.o_OrderID IS NULL OR x.Customer_TABLE_SK IS NULL OR x.Employee_DURABLE_SK IS NULL
   OR x.Product_TABLE_SK IS NULL OR x.Shipper_DURABLE_SK IS NULL OR x.Territory_DURABLE_SK IS NULL;

SELECT @rows_read = COUNT(*) FROM #fact_error_src;

MERGE [{database}].[{schema}].[{table}] AS t
USING #fact_error_src AS s
    ON t.OrderID_NK = s.OrderID AND t.ProductID_NK = s.ProductID
WHEN MATCHED AND EXISTS (
        SELECT s.CustomerID, s.EmployeeID, s.ShipVia, s.TerritoryID, s.OrderDate, s.UnitPrice,
               s.Quantity, s.Discount, s.error_reason
        EXCEPT
        SELECT t.CustomerID_NK, t.EmployeeID_NK, t.ShipVia_NK, t.TerritoryID_NK, t.OrderDate, t.UnitPrice,
               t.Quantity, t.Discount, t.error_reason
    ) THEN
    UPDATE SET t.CustomerID_NK = s.CustomerID, t.EmployeeID_NK = s.EmployeeID, t.ShipVia_NK = s.ShipVia,
               t.TerritoryID_NK = s.TerritoryID, t.OrderDate = s.OrderDate, t.UnitPrice = s.UnitPrice,
               t.Quantity = s.Quantity, t.Discount = s.Discount, t.error_reason = s.error_reason,
               t.SOR_SK_FK = s.SOR_SK, t.staging_raw_id_sk = s.staging_raw_id_sk, t.updated_at = @now
WHEN NOT MATCHED BY TARGET THEN
    INSERT (OrderID_NK, ProductID_NK, CustomerID_NK, EmployeeID_NK, ShipVia_NK, TerritoryID_NK, OrderDate,
            UnitPrice, Quantity, Discount, error_reason, SOR_SK_FK, staging_raw_id_sk, created_at, updated_at)
    VALUES (s.OrderID, s.ProductID, s.CustomerID, s.EmployeeID, s.ShipVia, s.TerritoryID, s.OrderDate,
            s.UnitPrice, s.Quantity, s.Discount, s.error_reason, s.SOR_SK, s.staging_raw_id_sk, @now, @now)
WHEN NOT MATCHED BY SOURCE AND (t.OrderDate IS NULL OR (t.OrderDate >= @start_date AND t.OrderDate < @end_exclusive)) THEN
    DELETE
OUTPUT $action INTO @changes (change_action);

DROP TABLE IF EXISTS #fact_error_src;

SELECT @rows_inserted = COUNT(*) FROM @changes WHERE change_action = 'INSERT';
SELECT @rows_updated  = COUNT(*) FROM @changes WHERE change_action = 'UPDATE';
SELECT @rows_deleted  = COUNT(*) FROM @changes WHERE change_action = 'DELETE';

SELECT @rows_read AS rows_read, @rows_inserted AS rows_inserted,
       @rows_updated AS rows_updated, @rows_deleted AS rows_deleted;
