/* ============================================================================
   update_dim_Employees_SCD1.sql        SCD Type 1  (course pattern: instruction/SCD1_Complete.sql)

   Placeholders: {database} {schema} {table}
   Runtime variables: @execution_id, @start_date, @end_date, @now, @rows_* counters
   (see update_dim_Categories_SCD1.sql for the contract)
   ============================================================================ */
DECLARE @changes TABLE (change_action NVARCHAR(10) NOT NULL);

SELECT @rows_read = COUNT(*)
FROM [{database}].[{schema}].[Staging_Raw_Employees]
WHERE is_quarantined = 0;

MERGE [{database}].[{schema}].[{table}] AS TARGET
USING (
    SELECT s.*, r.SOR_SK AS SOR_SK_FK
    FROM [{database}].[{schema}].[Staging_Raw_Employees] AS s
    JOIN [{database}].[{schema}].[Dim_SOR] AS r ON r.staging_raw_table_name = 'Staging_Raw_Employees'
    WHERE s.is_quarantined = 0
) AS SOURCE
    ON TARGET.EmployeeID_NK = SOURCE.EmployeeID
WHEN MATCHED AND EXISTS (
        SELECT SOURCE.LastName, SOURCE.FirstName, SOURCE.Title, SOURCE.TitleOfCourtesy, SOURCE.BirthDate,
               SOURCE.HireDate, SOURCE.Address, SOURCE.City, SOURCE.Region, SOURCE.PostalCode, SOURCE.Country,
               SOURCE.HomePhone, SOURCE.Extension, SOURCE.Notes, SOURCE.ReportsTo, SOURCE.PhotoPath
        EXCEPT
        SELECT TARGET.LastName, TARGET.FirstName, TARGET.Title, TARGET.TitleOfCourtesy, TARGET.BirthDate,
               TARGET.HireDate, TARGET.Address, TARGET.City, TARGET.Region, TARGET.PostalCode, TARGET.Country,
               TARGET.HomePhone, TARGET.Extension, TARGET.Notes, TARGET.ReportsTo_NK, TARGET.PhotoPath
    ) THEN
    UPDATE SET TARGET.LastName = SOURCE.LastName, TARGET.FirstName = SOURCE.FirstName, TARGET.Title = SOURCE.Title,
               TARGET.TitleOfCourtesy = SOURCE.TitleOfCourtesy, TARGET.BirthDate = SOURCE.BirthDate,
               TARGET.HireDate = SOURCE.HireDate, TARGET.Address = SOURCE.Address, TARGET.City = SOURCE.City,
               TARGET.Region = SOURCE.Region, TARGET.PostalCode = SOURCE.PostalCode, TARGET.Country = SOURCE.Country,
               TARGET.HomePhone = SOURCE.HomePhone, TARGET.Extension = SOURCE.Extension, TARGET.Notes = SOURCE.Notes,
               TARGET.ReportsTo_NK = SOURCE.ReportsTo, TARGET.PhotoPath = SOURCE.PhotoPath,
               TARGET.SOR_SK_FK = SOURCE.SOR_SK_FK, TARGET.staging_raw_id_nk = SOURCE.staging_raw_id_sk,
               TARGET.updated_at = @now
WHEN NOT MATCHED BY TARGET THEN
    INSERT (SOR_SK_FK, EmployeeID_NK, LastName, FirstName, Title, TitleOfCourtesy, BirthDate, HireDate, Address,
            City, Region, PostalCode, Country, HomePhone, Extension, Notes, ReportsTo_NK, PhotoPath,
            staging_raw_id_nk, created_at, updated_at)
    VALUES (SOURCE.SOR_SK_FK, SOURCE.EmployeeID, SOURCE.LastName, SOURCE.FirstName, SOURCE.Title, SOURCE.TitleOfCourtesy,
            SOURCE.BirthDate, SOURCE.HireDate, SOURCE.Address, SOURCE.City, SOURCE.Region, SOURCE.PostalCode,
            SOURCE.Country, SOURCE.HomePhone, SOURCE.Extension, SOURCE.Notes, SOURCE.ReportsTo, SOURCE.PhotoPath,
            SOURCE.staging_raw_id_sk, @now, @now)
WHEN NOT MATCHED BY SOURCE AND NOT EXISTS (
        SELECT 1 FROM [{database}].[{schema}].[Staging_Raw_Employees] AS x WHERE x.EmployeeID = TARGET.EmployeeID_NK
    ) THEN
    DELETE
OUTPUT $action INTO @changes (change_action);

SELECT @rows_inserted = COUNT(*) FROM @changes WHERE change_action = 'INSERT';
SELECT @rows_updated  = COUNT(*) FROM @changes WHERE change_action = 'UPDATE';
SELECT @rows_deleted  = COUNT(*) FROM @changes WHERE change_action = 'DELETE';

SELECT @rows_read AS rows_read, @rows_inserted AS rows_inserted,
       @rows_updated AS rows_updated, @rows_deleted AS rows_deleted;
