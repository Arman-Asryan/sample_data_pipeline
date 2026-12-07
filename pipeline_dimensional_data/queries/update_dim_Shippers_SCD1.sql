/* ============================================================================
   update_dim_Shippers_SCD1.sql         SCD Type 1  (course pattern: instruction/SCD1_Complete.sql)

   Placeholders: {database} {schema} {table}
   Runtime variables: @execution_id, @start_date, @end_date, @now, @rows_* counters
   ============================================================================ */
DECLARE @changes TABLE (change_action NVARCHAR(10) NOT NULL);

SELECT @rows_read = COUNT(*)
FROM [{database}].[{schema}].[Staging_Raw_Shippers]
WHERE is_quarantined = 0;

MERGE [{database}].[{schema}].[{table}] AS TARGET
USING (
    SELECT s.staging_raw_id_sk, s.ShipperID, s.CompanyName, s.Phone, r.SOR_SK AS SOR_SK_FK
    FROM [{database}].[{schema}].[Staging_Raw_Shippers] AS s
    JOIN [{database}].[{schema}].[Dim_SOR] AS r ON r.staging_raw_table_name = 'Staging_Raw_Shippers'
    WHERE s.is_quarantined = 0
) AS SOURCE
    ON TARGET.ShipperID_NK = SOURCE.ShipperID
WHEN MATCHED AND EXISTS (
        SELECT SOURCE.CompanyName, SOURCE.Phone
        EXCEPT
        SELECT TARGET.CompanyName, TARGET.Phone
    ) THEN
    UPDATE SET TARGET.CompanyName      = SOURCE.CompanyName,
               TARGET.Phone            = SOURCE.Phone,
               TARGET.SOR_SK_FK        = SOURCE.SOR_SK_FK,
               TARGET.staging_raw_id_nk = SOURCE.staging_raw_id_sk,
               TARGET.updated_at       = @now
WHEN NOT MATCHED BY TARGET THEN
    INSERT (SOR_SK_FK, ShipperID_NK, CompanyName, Phone, staging_raw_id_nk, created_at, updated_at)
    VALUES (SOURCE.SOR_SK_FK, SOURCE.ShipperID, SOURCE.CompanyName, SOURCE.Phone, SOURCE.staging_raw_id_sk, @now, @now)
-- no "WHEN NOT MATCHED BY SOURCE ... DELETE": this dimension keeps members that disappear from the source
OUTPUT $action INTO @changes (change_action);

SELECT @rows_inserted = COUNT(*) FROM @changes WHERE change_action = 'INSERT';
SELECT @rows_updated  = COUNT(*) FROM @changes WHERE change_action = 'UPDATE';

SELECT @rows_read AS rows_read, @rows_inserted AS rows_inserted,
       @rows_updated AS rows_updated, @rows_deleted AS rows_deleted;
