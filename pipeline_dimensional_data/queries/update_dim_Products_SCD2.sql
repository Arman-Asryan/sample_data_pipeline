/* ============================================================================
   update_dim_Products_SCD2.sql         SCD Type 2  (course pattern: instruction/SCD2_Complete.sql)

   Placeholders: {database} {schema} {table}
   Runtime variables: @execution_id, @start_date, @end_date, @now, @rows_* counters
   (steps and key semantics: see update_dim_Customers_SCD2.sql)

   Tracked attributes: ProductName, SupplierID, CategoryID, QuantityPerUnit, UnitPrice, Discontinued.
   Inventory counters (UnitsInStock, UnitsOnOrder, ReorderLevel) are operational noise and deliberately
   not versioned.
   rows_updated = versions expired, rows_inserted = versions created
   ============================================================================ */
DECLARE @today DATE = CAST(@now AS DATE);
DECLARE @yesterday DATE = DATEADD(DAY, -1, @today);
DECLARE @expired_missing INT = 0, @expired_changed INT = 0, @inserted_new INT = 0, @inserted_versions INT = 0;

SELECT @rows_read = COUNT(*)
FROM [{database}].[{schema}].[Staging_Raw_Products]
WHERE is_quarantined = 0;

/* Step 0: expire products no longer present in the source */
UPDATE t
SET t.ValidTo   = CASE WHEN t.ValidFrom > @yesterday THEN t.ValidFrom ELSE @yesterday END,
    t.IsCurrent = 0,
    t.updated_at = @now
FROM [{database}].[{schema}].[{table}] AS t
WHERE t.IsCurrent = 1
  AND NOT EXISTS (SELECT 1 FROM [{database}].[{schema}].[Staging_Raw_Products] AS s WHERE s.ProductID = t.ProductID_NK);
SET @expired_missing = @@ROWCOUNT;

/* Step 1: expire current rows whose attributes changed */
UPDATE t
SET t.ValidTo   = CASE WHEN t.ValidFrom > @yesterday THEN t.ValidFrom ELSE @yesterday END,
    t.IsCurrent = 0,
    t.updated_at = @now
FROM [{database}].[{schema}].[{table}] AS t
JOIN [{database}].[{schema}].[Staging_Raw_Products] AS s
    ON s.ProductID = t.ProductID_NK
   AND s.is_quarantined = 0
WHERE t.IsCurrent = 1
  AND EXISTS (
        SELECT s.ProductName, s.SupplierID, s.CategoryID, s.QuantityPerUnit, s.UnitPrice, s.Discontinued
        EXCEPT
        SELECT t.ProductName, t.SupplierID_NK, t.CategoryID_NK, t.QuantityPerUnit, t.UnitPrice, t.Discontinued
  );
SET @expired_changed = @@ROWCOUNT;

/* Step 2: brand-new products -> new durable key */
INSERT INTO [{database}].[{schema}].[{table}]
    (Product_DURABLE_SK, ProductID_NK, SOR_SK_FK, ProductName, SupplierID_NK, CategoryID_NK, QuantityPerUnit,
     UnitPrice, Discontinued, ValidFrom, ValidTo, IsCurrent, staging_raw_id_nk, created_at, updated_at)
SELECT NEXT VALUE FOR [{database}].[{schema}].[seq_{table}],
       s.ProductID, r.SOR_SK, s.ProductName, s.SupplierID, s.CategoryID, s.QuantityPerUnit,
       s.UnitPrice, s.Discontinued,
       CAST('1900-01-01' AS DATE), NULL, 1, s.staging_raw_id_sk, @now, @now
FROM [{database}].[{schema}].[Staging_Raw_Products] AS s
JOIN [{database}].[{schema}].[Dim_SOR] AS r ON r.staging_raw_table_name = 'Staging_Raw_Products'
WHERE s.is_quarantined = 0
  AND NOT EXISTS (SELECT 1 FROM [{database}].[{schema}].[{table}] AS h WHERE h.ProductID_NK = s.ProductID);
SET @inserted_new = @@ROWCOUNT;

/* Step 3: new version of a known product -> same durable key */
INSERT INTO [{database}].[{schema}].[{table}]
    (Product_DURABLE_SK, ProductID_NK, SOR_SK_FK, ProductName, SupplierID_NK, CategoryID_NK, QuantityPerUnit,
     UnitPrice, Discontinued, ValidFrom, ValidTo, IsCurrent, staging_raw_id_nk, created_at, updated_at)
SELECT (SELECT TOP 1 h.Product_DURABLE_SK FROM [{database}].[{schema}].[{table}] AS h
        WHERE h.ProductID_NK = s.ProductID ORDER BY h.Product_TABLE_SK DESC),
       s.ProductID, r.SOR_SK, s.ProductName, s.SupplierID, s.CategoryID, s.QuantityPerUnit,
       s.UnitPrice, s.Discontinued,
       @today, NULL, 1, s.staging_raw_id_sk, @now, @now
FROM [{database}].[{schema}].[Staging_Raw_Products] AS s
JOIN [{database}].[{schema}].[Dim_SOR] AS r ON r.staging_raw_table_name = 'Staging_Raw_Products'
WHERE s.is_quarantined = 0
  AND EXISTS     (SELECT 1 FROM [{database}].[{schema}].[{table}] AS h WHERE h.ProductID_NK = s.ProductID)
  AND NOT EXISTS (SELECT 1 FROM [{database}].[{schema}].[{table}] AS c WHERE c.ProductID_NK = s.ProductID AND c.IsCurrent = 1);
SET @inserted_versions = @@ROWCOUNT;

SET @rows_updated  = @expired_missing + @expired_changed;
SET @rows_inserted = @inserted_new + @inserted_versions;

SELECT @rows_read AS rows_read, @rows_inserted AS rows_inserted,
       @rows_updated AS rows_updated, @rows_deleted AS rows_deleted;
