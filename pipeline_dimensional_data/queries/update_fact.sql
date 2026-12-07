/* ============================================================================
   update_fact.sql                      Fact_Orders SNAPSHOT via MERGE

   Placeholders: {database} {schema} {table}
   Runtime variables: @execution_id, @start_date, @end_date (inclusive), @now, @rows_* counters

   Grain: one row per order line (OrderID + ProductID).
   Window: only orders with OrderDate in [@start_date, @end_date] are (re)synced.
     - matched + changed  -> UPDATE   (e.g. ShippedDate arrives later)
     - new                -> INSERT
     - in window but gone from the validated source -> DELETE (snapshot semantics;
       such lines are re-routed to Fact_Error by update_fact_error.sql)
   Date keys (yyyymmdd) point at Dim_Date, which is generated once by the DDL (1900-01-01..9999-12-31).
   Dimension keys are resolved to the CURRENT row of each dimension (SCD2 flagged
   IsCurrent = 1). Lines whose keys cannot be resolved are NOT loaded here.
   Freight is an order-level amount; it is allocated across lines pro-rata to
   LineTotal (equal split when the order total is zero) so SUM(Freight_Allocated)
   equals the order freight.
   ============================================================================ */
DECLARE @changes TABLE (change_action NVARCHAR(10) NOT NULL);
DECLARE @end_exclusive DATE = DATEADD(DAY, 1, @end_date);

SELECT @rows_read = COUNT(*)
FROM [{database}].[{schema}].[Staging_Raw_OrderDetails] AS od
JOIN [{database}].[{schema}].[Staging_Raw_Orders] AS o
    ON o.OrderID = od.OrderID AND o.is_quarantined = 0
WHERE od.is_quarantined = 0
  AND o.OrderDate >= @start_date AND o.OrderDate < @end_exclusive;

WITH line_totals AS (
    SELECT od.OrderID,
           SUM(CAST(od.UnitPrice * od.Quantity * (1 - od.Discount) AS DECIMAL(19,4))) AS order_total,
           COUNT(*) AS line_count
    FROM [{database}].[{schema}].[Staging_Raw_OrderDetails] AS od
    WHERE od.is_quarantined = 0
    GROUP BY od.OrderID
),
src AS (
    SELECT od.staging_raw_id_sk,
           od.OrderID, od.ProductID,
           c.Customer_TABLE_SK, e.Employee_DURABLE_SK, p.Product_TABLE_SK, sh.Shipper_DURABLE_SK, tr.Territory_DURABLE_SK,
           o.OrderDate, o.RequiredDate, o.ShippedDate,
           YEAR(o.OrderDate) * 10000 + MONTH(o.OrderDate) * 100 + DAY(o.OrderDate) AS OrderDate_SK,
           YEAR(o.RequiredDate) * 10000 + MONTH(o.RequiredDate) * 100 + DAY(o.RequiredDate) AS RequiredDate_SK,
           YEAR(o.ShippedDate) * 10000 + MONTH(o.ShippedDate) * 100 + DAY(o.ShippedDate) AS ShippedDate_SK,
           od.UnitPrice, od.Quantity, od.Discount,
           CAST(od.UnitPrice * od.Quantity * (1 - od.Discount) AS DECIMAL(19,4)) AS LineTotal,
           CAST(CASE WHEN lt.order_total > 0
                     THEN ISNULL(o.Freight, 0) * (od.UnitPrice * od.Quantity * (1 - od.Discount)) / lt.order_total
                     ELSE ISNULL(o.Freight, 0) / lt.line_count
                END AS DECIMAL(19,4)) AS Freight_Allocated,
           r.SOR_SK
    FROM [{database}].[{schema}].[Staging_Raw_OrderDetails] AS od
    JOIN [{database}].[{schema}].[Staging_Raw_Orders]       AS o   ON o.OrderID = od.OrderID AND o.is_quarantined = 0
    JOIN line_totals                                        AS lt  ON lt.OrderID = od.OrderID
    JOIN [{database}].[{schema}].[Dim_Customers_SCD2]            AS c   ON c.CustomerID_NK  = o.CustomerID  AND c.IsCurrent = 1
    JOIN [{database}].[{schema}].[Dim_Employees_SCD1]            AS e   ON e.EmployeeID_NK  = o.EmployeeID
    JOIN [{database}].[{schema}].[Dim_Products_SCD2]             AS p   ON p.ProductID_NK   = od.ProductID  AND p.IsCurrent = 1
    JOIN [{database}].[{schema}].[Dim_Shippers_SCD1]             AS sh  ON sh.ShipperID_NK  = o.ShipVia
    JOIN [{database}].[{schema}].[Dim_Territories_SCD3]          AS tr  ON tr.TerritoryID_NK = o.TerritoryID
    JOIN [{database}].[{schema}].[Dim_SOR]                  AS r   ON r.staging_raw_table_name = 'Staging_Raw_OrderDetails'
    WHERE od.is_quarantined = 0
      AND o.OrderDate >= @start_date AND o.OrderDate < @end_exclusive
)
MERGE [{database}].[{schema}].[{table}] AS t
USING src AS s
    ON t.OrderID_NK = s.OrderID AND t.ProductID_NK = s.ProductID
WHEN MATCHED AND EXISTS (
        SELECT s.Customer_TABLE_SK, s.Employee_DURABLE_SK, s.Product_TABLE_SK, s.Shipper_DURABLE_SK, s.Territory_DURABLE_SK,
               s.OrderDate, s.RequiredDate, s.ShippedDate, s.OrderDate_SK, s.RequiredDate_SK, s.ShippedDate_SK,
               s.UnitPrice, s.Quantity, s.Discount, s.LineTotal, s.Freight_Allocated
        EXCEPT
        SELECT t.Customer_TABLE_SK, t.Employee_DURABLE_SK, t.Product_TABLE_SK, t.Shipper_DURABLE_SK, t.Territory_DURABLE_SK,
               t.OrderDate, t.RequiredDate, t.ShippedDate, t.OrderDate_SK, t.RequiredDate_SK, t.ShippedDate_SK,
               t.UnitPrice, t.Quantity, t.Discount, t.LineTotal, t.Freight_Allocated
    ) THEN
    UPDATE SET t.Customer_TABLE_SK = s.Customer_TABLE_SK, t.Employee_DURABLE_SK = s.Employee_DURABLE_SK, t.Product_TABLE_SK = s.Product_TABLE_SK,
               t.Shipper_DURABLE_SK = s.Shipper_DURABLE_SK, t.Territory_DURABLE_SK = s.Territory_DURABLE_SK,
               t.OrderDate = s.OrderDate, t.RequiredDate = s.RequiredDate, t.ShippedDate = s.ShippedDate,
               t.OrderDate_SK = s.OrderDate_SK, t.RequiredDate_SK = s.RequiredDate_SK, t.ShippedDate_SK = s.ShippedDate_SK,
               t.UnitPrice = s.UnitPrice, t.Quantity = s.Quantity, t.Discount = s.Discount,
               t.LineTotal = s.LineTotal, t.Freight_Allocated = s.Freight_Allocated,
               t.SOR_SK_FK = s.SOR_SK, t.staging_raw_id_sk = s.staging_raw_id_sk, t.updated_at = @now
WHEN NOT MATCHED BY TARGET THEN
    INSERT (OrderID_NK, ProductID_NK, Customer_TABLE_SK, Employee_DURABLE_SK, Product_TABLE_SK, Shipper_DURABLE_SK, Territory_DURABLE_SK,
            OrderDate, RequiredDate, ShippedDate, OrderDate_SK, RequiredDate_SK, ShippedDate_SK,
            UnitPrice, Quantity, Discount, LineTotal,
            Freight_Allocated, SOR_SK_FK, staging_raw_id_sk, created_at, updated_at)
    VALUES (s.OrderID, s.ProductID, s.Customer_TABLE_SK, s.Employee_DURABLE_SK, s.Product_TABLE_SK, s.Shipper_DURABLE_SK, s.Territory_DURABLE_SK,
            s.OrderDate, s.RequiredDate, s.ShippedDate, s.OrderDate_SK, s.RequiredDate_SK, s.ShippedDate_SK,
            s.UnitPrice, s.Quantity, s.Discount, s.LineTotal,
            s.Freight_Allocated, s.SOR_SK, s.staging_raw_id_sk, @now, @now)
WHEN NOT MATCHED BY SOURCE AND t.OrderDate >= @start_date AND t.OrderDate < @end_exclusive THEN
    DELETE
OUTPUT $action INTO @changes (change_action);

SELECT @rows_inserted = COUNT(*) FROM @changes WHERE change_action = 'INSERT';
SELECT @rows_updated  = COUNT(*) FROM @changes WHERE change_action = 'UPDATE';
SELECT @rows_deleted  = COUNT(*) FROM @changes WHERE change_action = 'DELETE';

SELECT @rows_read AS rows_read, @rows_inserted AS rows_inserted,
       @rows_updated AS rows_updated, @rows_deleted AS rows_deleted;
