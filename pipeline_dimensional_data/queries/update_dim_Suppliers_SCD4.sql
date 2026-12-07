/* ============================================================================
   update_dim_Suppliers_SCD4.sql        SCD Type 4  (course pattern: instruction/SCD7_Complete.sql)

   Placeholders: {database} {schema} {table} {history_table}
   Runtime variables: @execution_id, @start_date, @end_date, @now, @rows_* counters

   Current table + history table linked by the durable key (Supplier_DURABLE_SK):
     - MERGE the current table: insert new suppliers (durable key from the sequence DEFAULT),
       overwrite changed ones
     - OUTPUT DELETED.* of every overwritten row into a table variable, then archive those prior
       states in {history_table} with ValidFrom (= when that state became current) and ValidTo (= now)
   The current table keeps exactly one row per supplier. Suppliers are never deleted (no SCD "delete" here).
   rows_inserted = new suppliers + history rows archived, rows_updated = overwritten suppliers
   ============================================================================ */
DECLARE @changes TABLE (
    change_action       NVARCHAR(10) NOT NULL,
    Supplier_DURABLE_SK INT NULL, SupplierID_NK INT NULL, SOR_SK_FK INT NULL,
    CompanyName NVARCHAR(200) NULL, ContactName NVARCHAR(200) NULL, ContactTitle NVARCHAR(200) NULL,
    Address NVARCHAR(300) NULL, City NVARCHAR(100) NULL, Region NVARCHAR(100) NULL, PostalCode NVARCHAR(50) NULL,
    Country NVARCHAR(100) NULL, Phone NVARCHAR(50) NULL, Fax NVARCHAR(50) NULL, HomePage NVARCHAR(MAX) NULL,
    staging_raw_id_nk   INT NULL,
    ValidFrom           DATETIME2(3) NULL
);
DECLARE @history_rows INT = 0;

SELECT @rows_read = COUNT(*)
FROM [{database}].[{schema}].[Staging_Raw_Suppliers]
WHERE is_quarantined = 0;

MERGE [{database}].[{schema}].[{table}] AS TARGET
USING (
    SELECT s.*, r.SOR_SK AS SOR_SK_FK
    FROM [{database}].[{schema}].[Staging_Raw_Suppliers] AS s
    JOIN [{database}].[{schema}].[Dim_SOR] AS r ON r.staging_raw_table_name = 'Staging_Raw_Suppliers'
    WHERE s.is_quarantined = 0
) AS SOURCE
    ON TARGET.SupplierID_NK = SOURCE.SupplierID
WHEN MATCHED AND EXISTS (
        SELECT SOURCE.CompanyName, SOURCE.ContactName, SOURCE.ContactTitle, SOURCE.Address, SOURCE.City,
               SOURCE.Region, SOURCE.PostalCode, SOURCE.Country, SOURCE.Phone, SOURCE.Fax, SOURCE.HomePage
        EXCEPT
        SELECT TARGET.CompanyName, TARGET.ContactName, TARGET.ContactTitle, TARGET.Address, TARGET.City,
               TARGET.Region, TARGET.PostalCode, TARGET.Country, TARGET.Phone, TARGET.Fax, TARGET.HomePage
    ) THEN
    UPDATE SET TARGET.CompanyName = SOURCE.CompanyName, TARGET.ContactName = SOURCE.ContactName,
               TARGET.ContactTitle = SOURCE.ContactTitle, TARGET.Address = SOURCE.Address, TARGET.City = SOURCE.City,
               TARGET.Region = SOURCE.Region, TARGET.PostalCode = SOURCE.PostalCode, TARGET.Country = SOURCE.Country,
               TARGET.Phone = SOURCE.Phone, TARGET.Fax = SOURCE.Fax, TARGET.HomePage = SOURCE.HomePage,
               TARGET.SOR_SK_FK = SOURCE.SOR_SK_FK, TARGET.staging_raw_id_nk = SOURCE.staging_raw_id_sk,
               TARGET.updated_at = @now
WHEN NOT MATCHED BY TARGET THEN
    INSERT (SOR_SK_FK, SupplierID_NK, CompanyName, ContactName, ContactTitle, Address, City, Region, PostalCode,
            Country, Phone, Fax, HomePage, staging_raw_id_nk, created_at, updated_at)
    VALUES (SOURCE.SOR_SK_FK, SOURCE.SupplierID, SOURCE.CompanyName, SOURCE.ContactName, SOURCE.ContactTitle,
            SOURCE.Address, SOURCE.City, SOURCE.Region, SOURCE.PostalCode, SOURCE.Country, SOURCE.Phone, SOURCE.Fax,
            SOURCE.HomePage, SOURCE.staging_raw_id_sk, @now, @now)
-- capture the previous version of every overwritten row (DELETED.* is NULL for inserts)
OUTPUT $action, DELETED.Supplier_DURABLE_SK, DELETED.SupplierID_NK, DELETED.SOR_SK_FK, DELETED.CompanyName,
       DELETED.ContactName, DELETED.ContactTitle, DELETED.Address, DELETED.City, DELETED.Region, DELETED.PostalCode,
       DELETED.Country, DELETED.Phone, DELETED.Fax, DELETED.HomePage, DELETED.staging_raw_id_nk, DELETED.updated_at
INTO @changes (change_action, Supplier_DURABLE_SK, SupplierID_NK, SOR_SK_FK, CompanyName, ContactName, ContactTitle,
               Address, City, Region, PostalCode, Country, Phone, Fax, HomePage, staging_raw_id_nk, ValidFrom);

-- archive the expired versions
INSERT INTO [{database}].[{schema}].[{history_table}]
    (Supplier_DURABLE_SK_FK, SupplierID_NK, SOR_SK_FK, CompanyName, ContactName, ContactTitle, Address, City, Region,
     PostalCode, Country, Phone, Fax, HomePage, staging_raw_id_nk, ValidFrom, ValidTo)
SELECT Supplier_DURABLE_SK, SupplierID_NK, SOR_SK_FK, CompanyName, ContactName, ContactTitle, Address, City, Region,
       PostalCode, Country, Phone, Fax, HomePage, staging_raw_id_nk, ValidFrom, @now
FROM @changes
WHERE change_action = 'UPDATE';
SET @history_rows = @@ROWCOUNT;

SELECT @rows_inserted = COUNT(*) + @history_rows FROM @changes WHERE change_action = 'INSERT';
SELECT @rows_updated  = COUNT(*) FROM @changes WHERE change_action = 'UPDATE';

SELECT @rows_read AS rows_read, @rows_inserted AS rows_inserted,
       @rows_updated AS rows_updated, @rows_deleted AS rows_deleted;
