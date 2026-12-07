/* ============================================================================
   update_dim_Customers_SCD2.sql        SCD Type 2  (course pattern: instruction/SCD2_Complete.sql)

   Placeholders: {database} {schema} {table}
   Runtime variables: @execution_id, @start_date, @end_date, @now, @rows_* counters

   Every version of a customer shares Customer_DURABLE_SK (drawn from seq_<table> for a brand-new
   customer, re-used for later versions); each version has its own Customer_TABLE_SK (IDENTITY).
   ValidFrom / ValidTo are dates, ValidTo is NULL while the version is current (IsCurrent = 1).

   Step 0  expire current rows whose customer is gone from the source (no staging row at all)
   Step 1  expire current rows whose attributes changed
   Step 2  insert brand-new customers          (new durable key; ValidFrom 1900-01-01 so history always resolves)
   Step 3  insert new versions of known customers that have no current row (changed or re-appeared)
   Re-running with unchanged staging data is a no-op (idempotent).
   rows_updated = versions expired, rows_inserted = versions created
   ============================================================================ */
DECLARE @today DATE = CAST(@now AS DATE);
DECLARE @yesterday DATE = DATEADD(DAY, -1, @today);
DECLARE @expired_missing INT = 0, @expired_changed INT = 0, @inserted_new INT = 0, @inserted_versions INT = 0;

SELECT @rows_read = COUNT(*)
FROM [{database}].[{schema}].[Staging_Raw_Customers]
WHERE is_quarantined = 0;

/* Step 0: expire customers no longer present in the source */
UPDATE t
SET t.ValidTo   = CASE WHEN t.ValidFrom > @yesterday THEN t.ValidFrom ELSE @yesterday END,
    t.IsCurrent = 0,
    t.updated_at = @now
FROM [{database}].[{schema}].[{table}] AS t
WHERE t.IsCurrent = 1
  AND NOT EXISTS (SELECT 1 FROM [{database}].[{schema}].[Staging_Raw_Customers] AS s WHERE s.CustomerID = t.CustomerID_NK);
SET @expired_missing = @@ROWCOUNT;

/* Step 1: expire current rows whose attributes changed */
UPDATE t
SET t.ValidTo   = CASE WHEN t.ValidFrom > @yesterday THEN t.ValidFrom ELSE @yesterday END,
    t.IsCurrent = 0,
    t.updated_at = @now
FROM [{database}].[{schema}].[{table}] AS t
JOIN [{database}].[{schema}].[Staging_Raw_Customers] AS s
    ON s.CustomerID = t.CustomerID_NK
   AND s.is_quarantined = 0
WHERE t.IsCurrent = 1
  AND EXISTS (
        SELECT s.CompanyName, s.ContactName, s.ContactTitle, s.Address, s.City, s.Region,
               s.PostalCode, s.Country, s.Phone, s.Fax
        EXCEPT
        SELECT t.CompanyName, t.ContactName, t.ContactTitle, t.Address, t.City, t.Region,
               t.PostalCode, t.Country, t.Phone, t.Fax
  );
SET @expired_changed = @@ROWCOUNT;

/* Step 2: brand-new customers (never seen before) -> new durable key */
INSERT INTO [{database}].[{schema}].[{table}]
    (Customer_DURABLE_SK, CustomerID_NK, SOR_SK_FK, CompanyName, ContactName, ContactTitle, Address, City, Region,
     PostalCode, Country, Phone, Fax, ValidFrom, ValidTo, IsCurrent, staging_raw_id_nk, created_at, updated_at)
SELECT NEXT VALUE FOR [{database}].[{schema}].[seq_{table}],
       s.CustomerID, r.SOR_SK, s.CompanyName, s.ContactName, s.ContactTitle, s.Address, s.City, s.Region,
       s.PostalCode, s.Country, s.Phone, s.Fax,
       CAST('1900-01-01' AS DATE), NULL, 1, s.staging_raw_id_sk, @now, @now
FROM [{database}].[{schema}].[Staging_Raw_Customers] AS s
JOIN [{database}].[{schema}].[Dim_SOR] AS r ON r.staging_raw_table_name = 'Staging_Raw_Customers'
WHERE s.is_quarantined = 0
  AND NOT EXISTS (SELECT 1 FROM [{database}].[{schema}].[{table}] AS h WHERE h.CustomerID_NK = s.CustomerID);
SET @inserted_new = @@ROWCOUNT;

/* Step 3: new version of a known customer (just expired by step 1, or re-appeared after step 0) -> same durable key */
INSERT INTO [{database}].[{schema}].[{table}]
    (Customer_DURABLE_SK, CustomerID_NK, SOR_SK_FK, CompanyName, ContactName, ContactTitle, Address, City, Region,
     PostalCode, Country, Phone, Fax, ValidFrom, ValidTo, IsCurrent, staging_raw_id_nk, created_at, updated_at)
SELECT (SELECT TOP 1 h.Customer_DURABLE_SK FROM [{database}].[{schema}].[{table}] AS h
        WHERE h.CustomerID_NK = s.CustomerID ORDER BY h.Customer_TABLE_SK DESC),
       s.CustomerID, r.SOR_SK, s.CompanyName, s.ContactName, s.ContactTitle, s.Address, s.City, s.Region,
       s.PostalCode, s.Country, s.Phone, s.Fax,
       @today, NULL, 1, s.staging_raw_id_sk, @now, @now
FROM [{database}].[{schema}].[Staging_Raw_Customers] AS s
JOIN [{database}].[{schema}].[Dim_SOR] AS r ON r.staging_raw_table_name = 'Staging_Raw_Customers'
WHERE s.is_quarantined = 0
  AND EXISTS     (SELECT 1 FROM [{database}].[{schema}].[{table}] AS h WHERE h.CustomerID_NK = s.CustomerID)
  AND NOT EXISTS (SELECT 1 FROM [{database}].[{schema}].[{table}] AS c WHERE c.CustomerID_NK = s.CustomerID AND c.IsCurrent = 1);
SET @inserted_versions = @@ROWCOUNT;

SET @rows_updated  = @expired_missing + @expired_changed;
SET @rows_inserted = @inserted_new + @inserted_versions;

SELECT @rows_read AS rows_read, @rows_inserted AS rows_inserted,
       @rows_updated AS rows_updated, @rows_deleted AS rows_deleted;
