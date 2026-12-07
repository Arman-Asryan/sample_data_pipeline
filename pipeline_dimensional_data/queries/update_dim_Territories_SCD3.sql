/* ============================================================================
   update_dim_Territories_SCD3.sql      SCD Type 3  (= SCD1 MERGE + one tracked attribute)

   Placeholders: {database} {schema} {table}
   Runtime variables: @execution_id, @start_date, @end_date, @now, @rows_* counters

   Identical to the SCD1 pattern (instruction/SCD1_Complete.sql: update / insert / delete) except
   that TerritoryDescription is kept twice: _Current holds the new value and _Prior the value it
   replaced. TerritoryCode and RegionID are plain overwrite attributes.
   ============================================================================ */
DECLARE @changes TABLE (change_action NVARCHAR(10) NOT NULL);

SELECT @rows_read = COUNT(*)
FROM [{database}].[{schema}].[Staging_Raw_Territories]
WHERE is_quarantined = 0;

MERGE [{database}].[{schema}].[{table}] AS TARGET
USING (
    SELECT s.staging_raw_id_sk, s.TerritoryID, s.TerritoryDescription, s.TerritoryCode, s.RegionID, r.SOR_SK AS SOR_SK_FK
    FROM [{database}].[{schema}].[Staging_Raw_Territories] AS s
    JOIN [{database}].[{schema}].[Dim_SOR] AS r ON r.staging_raw_table_name = 'Staging_Raw_Territories'
    WHERE s.is_quarantined = 0
) AS SOURCE
    ON TARGET.TerritoryID_NK = SOURCE.TerritoryID
WHEN MATCHED AND EXISTS (
        SELECT SOURCE.TerritoryDescription, SOURCE.TerritoryCode, SOURCE.RegionID
        EXCEPT
        SELECT TARGET.TerritoryDescription_Current, TARGET.TerritoryCode, TARGET.RegionID_NK
    ) THEN
    /* every right-hand side is evaluated against the PRE-update row, so _Prior receives the old _Current */
    UPDATE SET
        TARGET.TerritoryDescription_Prior =
            CASE WHEN EXISTS (SELECT SOURCE.TerritoryDescription EXCEPT SELECT TARGET.TerritoryDescription_Current)
                 THEN TARGET.TerritoryDescription_Current ELSE TARGET.TerritoryDescription_Prior END,
        TARGET.TerritoryDescription_Current = SOURCE.TerritoryDescription,
        TARGET.TerritoryCode     = SOURCE.TerritoryCode,
        TARGET.RegionID_NK       = SOURCE.RegionID,
        TARGET.SOR_SK_FK         = SOURCE.SOR_SK_FK,
        TARGET.staging_raw_id_nk = SOURCE.staging_raw_id_sk,
        TARGET.updated_at        = @now
WHEN NOT MATCHED BY TARGET THEN
    INSERT (SOR_SK_FK, TerritoryID_NK, TerritoryDescription_Current, TerritoryDescription_Prior, TerritoryCode,
            RegionID_NK, staging_raw_id_nk, created_at, updated_at)
    VALUES (SOURCE.SOR_SK_FK, SOURCE.TerritoryID, SOURCE.TerritoryDescription, NULL, SOURCE.TerritoryCode,
            SOURCE.RegionID, SOURCE.staging_raw_id_sk, @now, @now)
WHEN NOT MATCHED BY SOURCE AND NOT EXISTS (
        SELECT 1 FROM [{database}].[{schema}].[Staging_Raw_Territories] AS x WHERE x.TerritoryID = TARGET.TerritoryID_NK
    ) THEN
    DELETE
OUTPUT $action INTO @changes (change_action);

SELECT @rows_inserted = COUNT(*) FROM @changes WHERE change_action = 'INSERT';
SELECT @rows_updated  = COUNT(*) FROM @changes WHERE change_action = 'UPDATE';
SELECT @rows_deleted  = COUNT(*) FROM @changes WHERE change_action = 'DELETE';

SELECT @rows_read AS rows_read, @rows_inserted AS rows_inserted,
       @rows_updated AS rows_updated, @rows_deleted AS rows_deleted;
