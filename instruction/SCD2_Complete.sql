USE master;
GO

/* ==========================================================================
   Create Tables & Populate Source Data
   ========================================================================== */

-- Create a source table
DROP TABLE IF EXISTS [dbo].[Client];
GO 

CREATE TABLE [dbo].[Client](
 [ID] [int] IDENTITY(1,1) NOT NULL,
 [ClientName] [varchar](150) NULL,
 [Country] [varchar](50) NULL,
 [Town] [varchar](50) NULL,
 [County] [varchar](50) NULL,
 [Address1] [varchar](50) NULL,
 [Address2] [varchar](50) NULL,
 [ClientType] [varchar](20) NULL,
 [ClientSize] [varchar](10) NULL,
 CONSTRAINT [PK_Client] PRIMARY KEY CLUSTERED 
	([ID] ASC) WITH (PAD_INDEX = OFF, STATISTICS_NORECOMPUTE = OFF, IGNORE_DUP_KEY = OFF, ALLOW_ROW_LOCKS = ON, ALLOW_PAGE_LOCKS = ON) ON [PRIMARY]) ON [PRIMARY];
GO

-- Populate the source table
SET IDENTITY_INSERT [dbo].[Client] ON
INSERT [dbo].[Client] ([ID], [ClientName], [Country], [Town], [County], [Address1], [Address2], [ClientType], [ClientSize]) VALUES (1, N'John Smith', N'UK', N'Uttoxeter', N'Staffs', N'4, Grove Drive', NULL, N'Private', N'M')
INSERT [dbo].[Client] ([ID], [ClientName], [Country], [Town], [County], [Address1], [Address2], [ClientType], [ClientSize]) VALUES (2, N'Bauhaus Motors', N'UK', N'Oxford', N'Oxon', N'Suite 27', N'12-14 Turl Street', N'Business', N'S')
INSERT [dbo].[Client] ([ID], [ClientName], [Country], [Town], [County], [Address1], [Address2], [ClientType], [ClientSize]) VALUES (3, N'Honest Fred', N'UK', N'Stoke', N'Staffs', NULL, NULL, N'Business', N'S')
INSERT [dbo].[Client] ([ID], [ClientName], [Country], [Town], [County], [Address1], [Address2], [ClientType], [ClientSize]) VALUES (4, N'Fast Eddie', N'Wales', N'Cardiff', NULL, NULL, NULL, N'Business', N'L')
INSERT [dbo].[Client] ([ID], [ClientName], [Country], [Town], [County], [Address1], [Address2], [ClientType], [ClientSize]) VALUES (5, N'Slow Sid', N'France', N'Avignon', N'Vaucluse', N'2, Rue des Courtisans', NULL, N'Private', N'M')
SET IDENTITY_INSERT [dbo].[Client] OFF;
GO

-- Check the values of the source table
SELECT * FROM Client;
GO

-- Create the SOR dimension table
DROP TABLE IF EXISTS Dim_SOR;
GO
CREATE TABLE Dim_SOR
(
   SOR_SK INT PRIMARY KEY IDENTITY(1,1),
   SOR_NAME VARCHAR(100),
   SOR_TYPE VARCHAR(100)
) 
GO
INSERT INTO Dim_SOR
VALUES
   ('master.dbo.Clients', 'DB TABLE')
GO

-- Create a sequence to deal with concurrency
DROP SEQUENCE IF EXISTS dbo.ClientID_DURABLE_SK_Seq;
GO
CREATE SEQUENCE dbo.ClientID_DURABLE_SK_Seq
    AS BIGINT
    START WITH 1
    INCREMENT BY 1;

/* --------------------------------------------------------------------------
   Type 2 SCD - Keep a history of previous attributes as separate records, 
                indicate the dates they were valid, and flag the currently valid record

   This approach will add a new record to the dimension table every time that the source data changes. 
   To ensure that the multiple records can be used appropriately, 
   the surrogate key will change every time new data is added, while the business key will remain the same. 
   As is usual for SCD Type 2, three metadata (or "tracking") fields will be added:

   ValidFrom - to indicate the date that the record can be used,
   ValidTo - the date that it was ceased being valid.
   IsCurrent - to flag which of the dimension records is the current one.
   -------------------------------------------------------------------------- */

-- Create a destination table
DROP TABLE IF EXISTS [dbo].[Client_SCD2];
GO

CREATE TABLE [dbo].[Client_SCD2](
 [ClientID_TABLE_SK] [int] IDENTITY(1,1) NOT NULL,
 [ClientID_DURABLE_SK] [int] NOT NULL,
 [ClientID_NK] [int] NOT NULL,
 [SOR_SK_FK] [int] NOT NULL,
 [ClientName] [varchar](150) NULL,
 [Country] [varchar](50) NULL,
 [Town] [varchar](50) NULL,
 [County] [varchar](50) NULL,
 [Address1] [varchar](50) NULL,
 [Address2] [varchar](50) NULL,
 [ClientType] [varchar](20) NULL,
 [ClientSize] [varchar](10) NULL,
 ValidFrom DATE NULL,
 ValidTo DATE NULL,
 IsCurrent BIT NULL
) ON [PRIMARY]
GO

/* ==========================================================================
   Create ETL Stored Procedure
   ========================================================================== */

-- Create a procedure
DROP PROCEDURE IF EXISTS dbo.Populate_Client_SCD2
GO

CREATE PROCEDURE Populate_Client_SCD2
AS
BEGIN
    SET NOCOUNT ON; -- Prevents extra result sets from interfering with output

    /* ----------------------------------------------------------------------
       Step 0: Expire customers no longer present in source
       ---------------------------------------------------------------------- */
    /* Expire any currently active customers (IsCurrent = 1) that do not exist
       in the source [Client] table. These customers are considered deleted. */
    UPDATE target
    SET target.ValidTo = DATEADD(DAY, -1, CAST(GETDATE() AS DATE)),
        target.IsCurrent = 0
    FROM [dbo].[Client_SCD2] AS target
    LEFT JOIN [dbo].[Client] AS source
        ON target.ClientID_NK = source.ID
    WHERE target.IsCurrent = 1
      AND source.ID IS NULL; -- Expire records not present in source

    /* ----------------------------------------------------------------------
       Step 1: Expire old records when client data changes
       ---------------------------------------------------------------------- */
    -- Expire current records whose attributes have changed compared to source.
    UPDATE target
    SET target.ValidTo = DATEADD(DAY, -1, CAST(GETDATE() AS DATE)), 
        target.IsCurrent = 0
    FROM [dbo].[Client_SCD2] AS target
    JOIN [dbo].[Client] AS source
        ON target.ClientID_NK = source.ID 
        AND target.IsCurrent = 1
    WHERE 
        ISNULL(target.ClientName, '') <> ISNULL(source.ClientName, '') OR
		ISNULL(target.Country, '') <> ISNULL(source.Country, '') OR
		ISNULL(target.Town, '') <> ISNULL(source.Town, '') OR
		ISNULL(target.County, '') <> ISNULL(source.County, '') OR
		ISNULL(target.Address1, '') <> ISNULL(source.Address1, '') OR
		ISNULL(target.Address2, '') <> ISNULL(source.Address2, '') OR
		ISNULL(target.ClientType, '') <> ISNULL(source.ClientType, '') OR
		ISNULL(target.ClientSize, '') <> ISNULL(source.ClientSize, '');

    /* ----------------------------------------------------------------------
       Step 2: Insert brand new clients (never seen before)
       ---------------------------------------------------------------------- */
    -- Insert records for clients that do not exist in Client_SCD2.
    INSERT INTO [dbo].[Client_SCD2] (
        ClientID_DURABLE_SK, ClientID_NK, SOR_SK_FK, ClientName, Country, Town, County,
        Address1, Address2, ClientType, ClientSize, ValidFrom, ValidTo, IsCurrent
    )
    SELECT 
        NEXT VALUE FOR dbo.ClientID_DURABLE_SK_Seq AS ClientID_DURABLE_SK, -- Generate new durable key
		source.ID AS ClientID_NK,
		dim_sor.SOR_SK AS SOR_SK_FK,
        source.ClientName, source.Country, source.Town, source.County,
        source.Address1, source.Address2, source.ClientType, source.ClientSize,
        CAST(GETDATE() AS DATE) AS ValidFrom,
        NULL AS ValidTo,
        1 AS IsCurrent
    FROM [dbo].[Client] AS source
    LEFT JOIN [dbo].[Client_SCD2] AS existing
        ON source.ID = existing.ClientID_NK
	LEFT JOIN Dim_SOR AS dim_sor
            ON dim_sor.SOR_NAME = 'master.dbo.Clients'
            AND dim_sor.SOR_TYPE = 'DB TABLE'
    WHERE existing.ClientID_NK IS NULL; -- Only new customers

    /* ----------------------------------------------------------------------
       Step 3: Insert updated clients (changed attributes → new version)
       ---------------------------------------------------------------------- */
    -- Insert a new version of clients whose attributes have changed.
    INSERT INTO [dbo].[Client_SCD2] (
        ClientID_DURABLE_SK, SOR_SK_FK, ClientID_NK, ClientName, Country, Town, County,
        Address1, Address2, ClientType, ClientSize, ValidFrom, ValidTo, IsCurrent
    )
    SELECT 
        existing.ClientID_DURABLE_SK, -- Keep the same durable key
		existing.SOR_SK_FK,
        source.ID AS ClientID_NK,
        source.ClientName, source.Country, source.Town, source.County,
        source.Address1, source.Address2, source.ClientType, source.ClientSize,
        CAST(GETDATE() AS DATE) AS ValidFrom,
        NULL AS ValidTo,
        1 AS IsCurrent
    FROM [dbo].[Client] AS source
    JOIN (
        SELECT 
            *,
            ROW_NUMBER() OVER (PARTITION BY ClientID_NK ORDER BY ClientID_DURABLE_SK DESC) AS rn
        FROM [dbo].[Client_SCD2]
        WHERE IsCurrent = 0
    ) AS existing
        ON source.ID = existing.ClientID_NK
    WHERE existing.rn = 1 -- Only select the most recent expired version per client
      AND (
        ISNULL(source.ClientName, '') <> ISNULL(existing.ClientName, '') OR
		ISNULL(source.Country, '') <> ISNULL(existing.Country, '') OR
		ISNULL(source.Town, '') <> ISNULL(existing.Town, '') OR
		ISNULL(source.County, '') <> ISNULL(existing.County, '') OR
		ISNULL(source.Address1, '') <> ISNULL(existing.Address1, '') OR
		ISNULL(source.Address2, '') <> ISNULL(existing.Address2, '') OR
		ISNULL(source.ClientType, '') <> ISNULL(existing.ClientType, '') OR
		ISNULL(source.ClientSize, '') <> ISNULL(existing.ClientSize, '')
      ); -- Only insert when data has changed

END;
GO

/* ==========================================================================
   Testing
   ========================================================================== */

-- Scenario 1: Empty destination table
SELECT * FROM [dbo].[Client];
EXEC Populate_Client_SCD2;
SELECT * FROM [dbo].[Client_SCD2];

-- Scenario 2: New rows in the source table
INSERT [dbo].[Client] ([ClientName], [Country], [Town], [County], [Address1], [Address2], [ClientType], [ClientSize]) VALUES (N'Petros', N'UK', N'Uttoxeter', N'Staffs', N'4, Grove Drive', NULL, N'Private', N'M')
GO
SELECT * FROM [dbo].[Client];
EXEC Populate_Client_SCD2;
SELECT * FROM [dbo].[Client_SCD2];

-- Scenario 3: Delete records in source table and expire them in dim table
DELETE [dbo].[Client] WHERE ID = 5;
GO
SELECT * FROM [dbo].[Client];
EXEC Populate_Client_SCD2;
SELECT * FROM [dbo].[Client_SCD2];

-- Scenario 4: Updated rows in the source table
UPDATE [dbo].[Client] SET Country = 'Armenia' WHERE ClientName = 'Petros';
GO
SELECT * FROM [dbo].[Client];
EXEC Populate_Client_SCD2;
SELECT * FROM [dbo].[Client_SCD2];

UPDATE [dbo].[Client]
	SET Country = 'Georgia'
	WHERE ClientName = 'Petros';
GO
UPDATE [dbo].[Client]
	SET Country = 'Spain'
	WHERE ClientName = 'John Smith';
GO
SELECT * FROM [dbo].[Client];
EXEC Populate_Client_SCD2;
SELECT * FROM [dbo].[Client_SCD2];