/* ============================================================================
   dimensional_db_creation.sql
   Creates the empty ORDER_DDS database. Idempotent: safe to re-run.
   ============================================================================ */
IF DB_ID(N'ORDER_DDS') IS NULL
BEGIN
    CREATE DATABASE ORDER_DDS;
END;
GO

ALTER DATABASE ORDER_DDS SET RECOVERY SIMPLE;
GO
