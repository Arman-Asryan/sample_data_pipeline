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
 [ValidFrom] [datetime] DEFAULT current_timestamp,
 CONSTRAINT [PK_Client] PRIMARY KEY CLUSTERED 
	([ID] ASC) WITH (PAD_INDEX = OFF, STATISTICS_NORECOMPUTE = OFF, IGNORE_DUP_KEY = OFF, ALLOW_ROW_LOCKS = ON, ALLOW_PAGE_LOCKS = ON) ON [PRIMARY]) ON [PRIMARY];
GO

-- Populate the source table
SET IDENTITY_INSERT [dbo].[Client] ON
INSERT [dbo].[Client] ([ID], [ClientName], [Country], [Town], [County], [Address1], [Address2], [ClientType], [ClientSize]) VALUES (1, N'John Smith', N'UK', N'Uttoxeter', N'Staffs', N'4, Grove Drive', NULL, N'Private', N'M')
INSERT [dbo].[Client] ([ID], [ClientName], [Country], [Town], [County], [Address1], [Address2], [ClientType], [ClientSize]) VALUES (2, N'Bauhaus Motors', N'UK', N'Oxford', N'Oxon', N'Suite 27', N'12-14 Turl Street', N'Business', N'S')
INSERT [dbo].[Client] ([ID], [ClientName], [Country], [Town], [County], [Address1], [Address2], [ClientType], [ClientSize]) VALUES (7, N'Honest Fred', N'UK', N'Stoke', N'Staffs', NULL, NULL, N'Business', N'S')
INSERT [dbo].[Client] ([ID], [ClientName], [Country], [Town], [County], [Address1], [Address2], [ClientType], [ClientSize]) VALUES (8, N'Fast Eddie', N'Wales', N'Cardiff', NULL, NULL, NULL, N'Business', N'L')
INSERT [dbo].[Client] ([ID], [ClientName], [Country], [Town], [County], [Address1], [Address2], [ClientType], [ClientSize]) VALUES (9, N'Slow Sid', N'France', N'Avignon', N'Vaucluse', N'2, Rue des Courtisans', NULL, N'Private', N'M')
SET IDENTITY_INSERT [dbo].[Client] OFF;
GO

-- Check the values of the source table
SELECT * FROM [dbo].[Client];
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
    AS INT
    START WITH 1
    INCREMENT BY 1;
GO

/* --------------------------------------------------------------------------
   Type 7 SCD - Hybrid approach combining Type 1 (current dimension table) 
                and Type 2 (historical dimension table) linked by a shared durable key

   The current table holds only the latest version of each record with a durable surrogate key.
   When attributes change, the previous version is archived in the history table with its own 
   table surrogate key and a foreign key pointing back to the durable surrogate key, while 
   the current table is updated in place.
   -------------------------------------------------------------------------- */

-- Create destination history table
DROP TABLE IF EXISTS [dbo].[Client_SCD7_History];
GO

CREATE TABLE [dbo].[Client_SCD7_History]
(
 [ClientID_TABLE_SK] [int] IDENTITY(1,1) NOT NULL,
 [ClientID_DURABLE_SK_FK] [int] NOT NULL,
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
 [ValidFrom] [datetime] NULL,
 [ValidTo] [datetime] NULL
);
GO

-- Create destination current table
DROP TABLE IF EXISTS [dbo].[Client_SCD7_Current];
GO

CREATE TABLE [dbo].[Client_SCD7_Current]
(
 [ClientID_DURABLE_SK] [int] NOT NULL DEFAULT (NEXT VALUE FOR dbo.ClientID_DURABLE_SK_Seq),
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
 [ValidFrom] [datetime] NULL
);
GO

/* ==========================================================================
   Create ETL Stored Procedure
   ========================================================================== */

-- Create the ETL procedure for SCD Type 7
DROP PROCEDURE IF EXISTS dbo.Client_SCD7_ETL;
GO

CREATE PROCEDURE dbo.Client_SCD7_ETL
AS  
BEGIN
    SET NOCOUNT ON;

    DECLARE @Client_SCD7 TABLE
    (
        [ClientID_DURABLE_SK] [int] NULL,
        [ClientID_NK] [int] NULL,
        [SOR_SK_FK] [int] NULL,
        [ClientName] [varchar](150) NULL,
        [Country] [varchar](50) NULL,
        [Town] [varchar](50) NULL,
        [County] [varchar](50) NULL,
        [Address1] [varchar](50) NULL,
        [Address2] [varchar](50) NULL,
        [ClientType] [varchar](20) NULL,
        [ClientSize] [varchar](10) NULL,
        [ValidFrom] [datetime] NULL,
        [MergeAction] [varchar](10) NULL
    );

    -- Merge source data into current dimension table
    MERGE dbo.Client_SCD7_Current AS TARGET
    USING (
        SELECT 
            src.*,
            sor.SOR_SK AS SOR_SK_FK
        FROM dbo.Client AS src
        LEFT JOIN Dim_SOR AS sor
            ON sor.SOR_NAME = 'master.dbo.Clients'
            AND sor.SOR_TYPE = 'DB TABLE'
    ) AS SOURCE
    ON (SOURCE.ID = TARGET.ClientID_NK)

    -- Insert new clients using the durable key sequence default
    WHEN NOT MATCHED BY TARGET THEN
        INSERT (ClientID_NK, SOR_SK_FK, ClientName, Country, Town, County, Address1, Address2, ClientType, ClientSize, ValidFrom)
        VALUES (SOURCE.ID, SOURCE.SOR_SK_FK, SOURCE.ClientName, SOURCE.Country, SOURCE.Town, SOURCE.County, SOURCE.Address1, SOURCE.Address2, SOURCE.ClientType, SOURCE.ClientSize, SOURCE.ValidFrom)

	-- Remove expired clients (aka deleted from source) from current table into the history table
	WHEN NOT MATCHED BY SOURCE THEN
		DELETE
     
    -- Update existing clients when any attribute changes
    WHEN MATCHED AND (
        ISNULL(TARGET.ClientName, '') <> ISNULL(SOURCE.ClientName, '') OR
        ISNULL(TARGET.Country, '') <> ISNULL(SOURCE.Country, '') OR
        ISNULL(TARGET.Town, '') <> ISNULL(SOURCE.Town, '') OR
        ISNULL(TARGET.County, '') <> ISNULL(SOURCE.County, '') OR
        ISNULL(TARGET.Address1, '') <> ISNULL(SOURCE.Address1, '') OR
        ISNULL(TARGET.Address2, '') <> ISNULL(SOURCE.Address2, '') OR
        ISNULL(TARGET.ClientType, '') <> ISNULL(SOURCE.ClientType, '') OR
        ISNULL(TARGET.ClientSize, '') <> ISNULL(SOURCE.ClientSize, '') OR
        ISNULL(TARGET.ValidFrom, '') <> ISNULL(SOURCE.ValidFrom, '')
    )
    THEN UPDATE SET
        TARGET.ClientName = SOURCE.ClientName,
        TARGET.Country = SOURCE.Country,
        TARGET.Town = SOURCE.Town,
        TARGET.County = SOURCE.County,
        TARGET.Address1 = SOURCE.Address1,
        TARGET.Address2 = SOURCE.Address2,
        TARGET.ClientType = SOURCE.ClientType,
        TARGET.ClientSize = SOURCE.ClientSize,
        TARGET.ValidFrom = SOURCE.ValidFrom

    -- Capture previous versions of updated rows for history tracking
    OUTPUT 
        DELETED.ClientID_DURABLE_SK, 
        DELETED.ClientID_NK, 
        DELETED.SOR_SK_FK, 
        DELETED.ClientName, 
        DELETED.Country, 
        DELETED.Town, 
        DELETED.County, 
        DELETED.Address1, 
        DELETED.Address2, 
        DELETED.ClientType, 
        DELETED.ClientSize, 
        DELETED.ValidFrom, 
        $Action AS MergeAction
    INTO @Client_SCD7 (
        ClientID_DURABLE_SK, ClientID_NK, SOR_SK_FK, ClientName, Country, Town, County, Address1, Address2, ClientType, ClientSize, ValidFrom, MergeAction
    );

    -- Close out open records in the history table if any exist
    UPDATE TP7
    SET TP7.ValidTo = CONVERT(DATE, GETDATE())
    FROM dbo.Client_SCD7_History TP7
    INNER JOIN @Client_SCD7 TMP
        ON TP7.ClientID_NK = TMP.ClientID_NK
    WHERE TP7.ValidTo IS NULL;

    -- Insert expired versions into the history table
    INSERT INTO dbo.Client_SCD7_History (
        ClientID_DURABLE_SK_FK, ClientID_NK, SOR_SK_FK, ClientName, Country, Town, County, Address1, Address2, ClientType, ClientSize, ValidFrom, ValidTo
    )
    SELECT 
        ClientID_DURABLE_SK, ClientID_NK, SOR_SK_FK, ClientName, Country, Town, County, Address1, Address2, ClientType, ClientSize, ValidFrom, GETDATE()
    FROM @Client_SCD7
    WHERE ClientID_NK IS NOT NULL;
END;
GO

/* ==========================================================================
   Testing
   ========================================================================== */

-- Scenario 1: Empty destination tables
SELECT * FROM [dbo].[Client];
EXEC Client_SCD7_ETL;
SELECT * FROM [dbo].[Client_SCD7_Current];
SELECT * FROM [dbo].[Client_SCD7_History];

-- Scenario 2: New rows in the source table
SET IDENTITY_INSERT [dbo].[Client] ON
INSERT [dbo].[Client] ([ID], [ClientName], [Country], [Town], [County], [Address1], [Address2], [ClientType], [ClientSize]) VALUES (10, N'Petros', N'UK', N'Uttoxeter', N'Staffs', N'4, Grove Drive', NULL, N'Private', N'M')
SET IDENTITY_INSERT [dbo].[Client] OFF;
GO
SELECT * FROM [dbo].[Client];
EXEC Client_SCD7_ETL;
SELECT * FROM [dbo].[Client_SCD7_Current];
SELECT * FROM [dbo].[Client_SCD7_History];

-- Scenario 3: Updated rows in the source table
UPDATE [dbo].[Client]
	SET Country = 'Armenia'
	WHERE ClientName = 'Petros';
GO
SELECT * FROM [dbo].[Client];
EXEC Client_SCD7_ETL;
SELECT * FROM [dbo].[Client_SCD7_Current];
SELECT * FROM [dbo].[Client_SCD7_History];

UPDATE [dbo].[Client]
	SET Country = 'Georgia'
	WHERE ClientName = 'Petros';
GO
SELECT * FROM [dbo].[Client];
EXEC Client_SCD7_ETL;
SELECT * FROM [dbo].[Client_SCD7_Current];
SELECT * FROM [dbo].[Client_SCD7_History];


DELETE [dbo].[Client] WHERE ID = 7;
GO
SELECT * FROM [dbo].[Client];
EXEC Client_SCD7_ETL;
SELECT * FROM [dbo].[Client_SCD7_Current];
SELECT * FROM [dbo].[Client_SCD7_History];