/* ============================================================================
   update_dim_Region_SCD1.sql           SCD Type 1  (course pattern: instruction/SCD1_Complete.sql)

   Placeholders: {database} {schema} {table}
   Runtime variables: @execution_id, @start_date, @end_date, @now, @rows_* counters
   ============================================================================ */
DECLARE @changes TABLE (change_action NVARCHAR(10) NOT NULL);

SELECT @rows_read = COUNT(*)
FROM [{database}].[{schema}].[Staging_Raw_Region]
WHERE is_quarantined = 0;

MERGE [{database}].[{schema}].[{table}] AS TARGET
USING (
    SELECT s.staging_raw_id_sk, s.RegionID, s.RegionDescription, s.RegionCategory, s.RegionImportance, r.SOR_SK AS SOR_SK_FK
    FROM [{database}].[{schema}].[Staging_Raw_Region] AS s
    JOIN [{database}].[{schema}].[Dim_SOR] AS r ON r.staging_raw_table_name = 'Staging_Raw_Region'
    WHERE s.is_quarantined = 0
) AS SOURCE
    ON TARGET.RegionID_NK = SOURCE.RegionID
WHEN MATCHED AND EXISTS (
        SELECT SOURCE.RegionDescription, SOURCE.RegionCategory, SOURCE.RegionImportance
        EXCEPT
        SELECT TARGET.RegionDescription, TARGET.RegionCategory, TARGET.RegionImportance
    ) THEN
    UPDATE SET TARGET.RegionDescription = SOURCE.RegionDescription,
               TARGET.RegionCategory    = SOURCE.RegionCategory,
               TARGET.RegionImportance  = SOURCE.RegionImportance,
               TARGET.SOR_SK_FK         = SOURCE.SOR_SK_FK,
               TARGET.staging_raw_id_nk = SOURCE.staging_raw_id_sk,
               TARGET.updated_at        = @now
WHEN NOT MATCHED BY TARGET THEN
    INSERT (SOR_SK_FK, RegionID_NK, RegionDescription, RegionCategory, RegionImportance, staging_raw_id_nk, created_at, updated_at)
    VALUES (SOURCE.SOR_SK_FK, SOURCE.RegionID, SOURCE.RegionDescription, SOURCE.RegionCategory, SOURCE.RegionImportance,
            SOURCE.staging_raw_id_sk, @now, @now)
-- no "WHEN NOT MATCHED BY SOURCE ... DELETE": this dimension keeps members that disappear from the source
OUTPUT $action INTO @changes (change_action);

SELECT @rows_inserted = COUNT(*) FROM @changes WHERE change_action = 'INSERT';
SELECT @rows_updated  = COUNT(*) FROM @changes WHERE change_action = 'UPDATE';

SELECT @rows_read AS rows_read, @rows_inserted AS rows_inserted,
       @rows_updated AS rows_updated, @rows_deleted AS rows_deleted;
