USE master;
GO

/* ==========================================================================
   Create Tables & Populate Source Data
   ========================================================================== */

-- Create the source table
DROP TABLE IF EXISTS Products;
GO
CREATE TABLE Products
(
   ProductID INT PRIMARY KEY,
   ProductName VARCHAR(100),
   Rate MONEY
) 
GO

-- Insert records into the source table
INSERT INTO Products
VALUES
   (1, 'Tea', 10.00),
   (2, 'Coffee', 20.00),
   (3, 'Muffin', 30.00),
   (4, 'Biscuit', 40.00)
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
   ('master.dbo.Products', 'DB TABLE')
GO

-- Create the destination table
DROP TABLE IF EXISTS Dim_Products_SCD1;
GO
CREATE TABLE Dim_Products_SCD1
(
   Product_DURABLE_SK INT PRIMARY KEY IDENTITY(1,1),
   SOR_SK_FK INT NOT NULL,
   ProductID_NK INT NOT NULL,
   ProductName VARCHAR(100),
   Rate MONEY
) 
GO

/* ==========================================================================
   Create ETL Stored Procedure
   ========================================================================== */

-- Create the stored procedure for populating the SCD1
DROP PROCEDURE IF EXISTS dbo.product_SCD1_ETL;
GO
CREATE PROCEDURE dbo.product_SCD1_ETL
AS
BEGIN TRY
MERGE Dim_Products_SCD1 AS TARGET
USING (
	SELECT 
		p.*,
		s.SOR_SK AS sor_sk_fk
    FROM Products AS p
    LEFT JOIN Dim_SOR AS s
		ON s.SOR_NAME = 'master.dbo.Products'
        AND s.SOR_TYPE = 'DB TABLE'
) AS SOURCE 
ON (TARGET.ProductID_NK = SOURCE.ProductID) 
-- When records are matched, update the records if there is any change
WHEN MATCHED AND 
	Isnull(TARGET.ProductName, '') <> Isnull(SOURCE.ProductName, '') OR
	Isnull(TARGET.Rate, '') <> Isnull(SOURCE.Rate, '')
THEN UPDATE SET TARGET.ProductName = SOURCE.ProductName, TARGET.Rate = SOURCE.Rate 
-- When no records are matched, insert the incoming records from source table to target table
WHEN NOT MATCHED BY TARGET 
THEN INSERT (SOR_SK_FK, ProductID_NK, ProductName, Rate) VALUES (SOURCE.SOR_SK_FK, SOURCE.ProductID, SOURCE.ProductName, SOURCE.Rate)
-- When there is a row that exists in target and same record does not exist in source then delete this record target
WHEN NOT MATCHED BY SOURCE 
THEN DELETE 
/* $action specifies a column of type nvarchar(10) in the OUTPUT clause that returns 
   one of three values for each row: 'INSERT', 'UPDATE', or 'DELETE' according to the action that was performed on that row */
OUTPUT $action, 
DELETED.SOR_SK_FK AS TargetSOR_SK_FK, 
DELETED.ProductID_NK AS TargetProductID, 
DELETED.ProductName AS TargetProductName, 
DELETED.Rate AS TargetRate, 
INSERTED.SOR_SK_FK AS SourceSOR_SK_FK, 
INSERTED.ProductID_NK AS SourceProductID, 
INSERTED.ProductName AS SourceProductName, 
INSERTED.Rate AS SourceRate; 
END TRY
BEGIN CATCH
    THROW
END CATCH
GO

/* ==========================================================================
   Testing
   ========================================================================== */

-- Scenario 1: Empty destination table
SELECT * FROM products;
EXEC dbo.product_SCD1_ETL;
SELECT * FROM Dim_Products_SCD1;

-- Scenario 2: New entry in the source table
INSERT INTO Products
VALUES
   (5, 'Ice Tea', 9.00)
GO
SELECT * FROM products;
EXEC dbo.product_SCD1_ETL;
SELECT * FROM Dim_Products_SCD1;

-- Scenario 3: Updated entry in the source table
Update Products
SET Rate = 15.00 
WHERE ProductID = 1;
GO
SELECT * FROM products;
EXEC dbo.product_SCD1_ETL;
SELECT * FROM Dim_Products_SCD1;

-- Scenario 4: Removed entry in the source table
DELETE FROM Products
WHERE ProductID = 2;
GO
SELECT * FROM products;
EXEC dbo.product_SCD1_ETL;
SELECT * FROM Dim_Products_SCD1;