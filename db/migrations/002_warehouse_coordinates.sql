-- Where each warehouse coordinate came from, plus a cleaned pincode-to-coordinate table.
-- db/geo_pincodes.py fills dbo.pincode_location from the India Post directory (data.gov.in)
-- and then calls dbo.usp_apply_pincode_coords. Coordinates set this way are approximate.

ALTER TABLE dbo.warehouse ADD
    coord_source     VARCHAR(20) NULL,
    coord_note       NVARCHAR(300) NULL,
    coord_updated_at DATETIME2 NULL;
GO

ALTER TABLE dbo.warehouse ADD
    CONSTRAINT ck_warehouse_coord_source CHECK (coord_source IN ('pincode_approx','geocoded','surveyed')),
    CONSTRAINT ck_warehouse_coord_pair CHECK (
        (latitude IS NULL AND longitude IS NULL AND coord_source IS NULL) OR
        (latitude IS NOT NULL AND longitude IS NOT NULL AND coord_source IS NOT NULL)),
    -- Mainland India and islands, roughly. Anything outside is a bad value.
    CONSTRAINT ck_warehouse_in_india CHECK (
        latitude IS NULL OR (latitude BETWEEN 6.5 AND 37.6 AND longitude BETWEEN 68.0 AND 97.5));

CREATE TABLE dbo.pincode_location (
    pincode         CHAR(6) NOT NULL PRIMARY KEY CHECK (pincode LIKE '[1-9][0-9][0-9][0-9][0-9][0-9]'),
    latitude        DECIMAL(9,6) NOT NULL CHECK (latitude BETWEEN 6.5 AND 37.6),
    longitude       DECIMAL(9,6) NOT NULL CHECK (longitude BETWEEN 68.0 AND 97.5),
    state_name      NVARCHAR(100) NULL,   -- as written in the source file
    points_used     INT NOT NULL CHECK (points_used >= 1),
    points_rejected INT NOT NULL CHECK (points_rejected >= 0),
    spread_km       DECIMAL(9,2) NOT NULL,  -- farthest kept point from the centre
    source_file     NVARCHAR(200) NOT NULL,
    loaded_at       DATETIME2 NOT NULL DEFAULT SYSUTCDATETIME()
);
GO

-- Sets approximate coordinates from dbo.pincode_location. Never overwrites a better source.
-- A warehouse is left unplaced when its pincode is missing from the table or the file
-- puts the pincode in a different state. Returns every warehouse still without coordinates.
CREATE PROCEDURE dbo.usp_apply_pincode_coords AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;
    BEGIN TRANSACTION;

    UPDATE w SET
        latitude = p.latitude, longitude = p.longitude,
        coord_source = 'pincode_approx',
        coord_note = CONCAT('India Post directory, ', p.points_used, ' post office(s) used, ',
                            p.points_rejected, ' rejected, spread ', p.spread_km, ' km; ', p.source_file),
        coord_updated_at = SYSUTCDATETIME()
    FROM dbo.warehouse w
    JOIN dbo.pincode_location p ON p.pincode = w.pincode
    WHERE (w.coord_source IS NULL OR w.coord_source = 'pincode_approx')
      AND (p.state_name IS NULL OR REPLACE(UPPER(p.state_name), ' ', '') = REPLACE(UPPER(w.state), ' ', ''));

    COMMIT TRANSACTION;

    SELECT w.warehouse_id, w.name, w.state, w.pincode,
           CASE WHEN p.pincode IS NULL THEN 'pincode has no usable coordinates'
                ELSE CONCAT('file puts pincode in ', p.state_name) END AS reason
    FROM dbo.warehouse w
    LEFT JOIN dbo.pincode_location p ON p.pincode = w.pincode
    WHERE w.latitude IS NULL
    ORDER BY w.state, w.name;
END
