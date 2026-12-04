-- Delivery charge = base_charge + per_km * (straight-line km * road_factor), per source warehouse.
-- Rates live here so they can change without code. Only one rate is current (valid_to IS NULL).

CREATE TABLE dbo.delivery_rate (
    rate_id     INT IDENTITY PRIMARY KEY,
    name        NVARCHAR(100) NOT NULL,
    base_charge DECIMAL(10,2) NOT NULL CHECK (base_charge >= 0),
    per_km      DECIMAL(10,2) NOT NULL CHECK (per_km >= 0),
    road_factor DECIMAL(4,2)  NOT NULL CHECK (road_factor BETWEEN 1.00 AND 3.00),
    valid_from  DATETIME2 NOT NULL DEFAULT SYSUTCDATETIME(),
    valid_to    DATETIME2 NULL,
    is_test     BIT NOT NULL DEFAULT 0,
    note        NVARCHAR(300) NULL,
    CHECK (valid_to IS NULL OR valid_to > valid_from),
    CHECK (is_test = 0 OR name LIKE 'TEST %')
);
CREATE UNIQUE INDEX ux_delivery_rate_current ON dbo.delivery_rate (valid_to) WHERE valid_to IS NULL;

INSERT dbo.delivery_rate (name, base_charge, per_km, road_factor, is_test, note)
VALUES (N'TEST default rate', 500.00, 15.00, 1.30, 1,
        N'TEST values from the build brief. Replace with real rates before go-live.');
