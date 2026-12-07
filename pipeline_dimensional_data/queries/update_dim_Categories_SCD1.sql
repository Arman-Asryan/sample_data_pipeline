/* ============================================================================
   update_dim_Categories_SCD1.sql       SCD Type 1  (course pattern: instruction/SCD1_Complete.sql)

   Template placeholders (rendered by utils.render_sql, identifier-validated):
     {database} {schema} {table}
   Runtime variables (declared by tasks.py before this script):
     @execution_id, @start_date, @end_date, @now,
     @rows_read, @rows_inserted, @rows_updated, @rows_deleted  (counters, returned by the final SELECT)

   - changed attributes are overwritten in place
   - new members are inserted (the durable key comes from the sequence DEFAULT of the table)
   - members absent from the source are deleted, but only when NO staging row (quarantined or not)
     exists for them, so a bad row can never delete a member
   ============================================================================ */
DECLARE @changes TABLE (change_action NVARCHAR(10) NOT NULL);

SELECT @rows_read = COUNT(*)
FROM [{database}].[{schema}].[Staging_Raw_Categories]
WHERE is_quarantined = 0;

MERGE [{database}].[{schema}].[{table}] AS TARGET
USING (
    SELECT s.staging_raw_id_sk, s.CategoryID, s.CategoryName, s.Description, r.SOR_SK AS SOR_SK_FK
    FROM [{database}].[{schema}].[Staging_Raw_Categories] AS s
    JOIN [{database}].[{schema}].[Dim_SOR] AS r ON r.staging_raw_table_name = 'Staging_Raw_Categories'
    WHERE s.is_quarantined = 0
) AS SOURCE
    ON TARGET.CategoryID_NK = SOURCE.CategoryID
-- matched and something changed (NULL-safe comparison)
WHEN MATCHED AND EXISTS (
        SELECT SOURCE.CategoryName, SOURCE.Description
        EXCEPT
        SELECT TARGET.CategoryName, TARGET.Description
    ) THEN
    UPDATE SET TARGET.CategoryName      = SOURCE.CategoryName,
               TARGET.Description       = SOURCE.Description,
               TARGET.SOR_SK_FK         = SOURCE.SOR_SK_FK,
               TARGET.staging_raw_id_nk = SOURCE.staging_raw_id_sk,
               TARGET.updated_at        = @now
-- not in the target yet
WHEN NOT MATCHED BY TARGET THEN
    INSERT (SOR_SK_FK, CategoryID_NK, CategoryName, Description, staging_raw_id_nk, created_at, updated_at)
    VALUES (SOURCE.SOR_SK_FK, SOURCE.CategoryID, SOURCE.CategoryName, SOURCE.Description, SOURCE.staging_raw_id_sk, @now, @now)
-- gone from the source
WHEN NOT MATCHED BY SOURCE AND NOT EXISTS (
        SELECT 1 FROM [{database}].[{schema}].[Staging_Raw_Categories] AS x WHERE x.CategoryID = TARGET.CategoryID_NK
    ) THEN
    DELETE
OUTPUT $action INTO @changes (change_action);

SELECT @rows_inserted = COUNT(*) FROM @changes WHERE change_action = 'INSERT';
SELECT @rows_updated  = COUNT(*) FROM @changes WHERE change_action = 'UPDATE';
SELECT @rows_deleted  = COUNT(*) FROM @changes WHERE change_action = 'DELETE';

SELECT @rows_read AS rows_read, @rows_inserted AS rows_inserted,
       @rows_updated AS rows_updated, @rows_deleted AS rows_deleted;
