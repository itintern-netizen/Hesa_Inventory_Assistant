-- Step 2: sellable stock, distance, search and quote.
-- The app login may run only the procedures in schema `app`; the dbo functions are reached
-- through them (same owner, so no grants are needed).

-- Straight-line km: haversine on a sphere of radius 6371 km, the same formula as db/geo_pincodes.py.
CREATE FUNCTION dbo.fn_distance_km (@lat1 FLOAT, @lon1 FLOAT, @lat2 FLOAT, @lon2 FLOAT)
RETURNS FLOAT
WITH SCHEMABINDING, RETURNS NULL ON NULL INPUT
AS
BEGIN
    RETURN 2 * 6371.0 * ASIN(SQRT(
        POWER(SIN((RADIANS(@lat2) - RADIANS(@lat1)) / 2), 2)
        + COS(RADIANS(@lat1)) * COS(RADIANS(@lat2))
          * POWER(SIN((RADIANS(@lon2) - RADIANS(@lon1)) / 2), 2)));
END
GO

-- Sellable full units and floor price per lot, from the latest snapshot date only.
-- Sellable = on hand - reserved - hold - expired/damaged, whole units, never below 0.
--   Hold and expired/damaged are in pieces: with a pack size they become full units rounded up;
--   with pack size 0 they are subtracted as units. (Cautious temporary rule, 2026-12-04.)
--   A lot with no row on the latest snapshot date has nothing sellable.
-- Floor price per unit = available_value / (available_qty + available_loose_pcs / pcs_per_unit),
--   or available_value / available_qty when pcs_per_unit = 0. NULL (unpriced) when the value or
--   quantity is zero or negative, or loose pieces are negative.
CREATE FUNCTION dbo.fn_sellable_lots ()
RETURNS TABLE
AS RETURN
SELECT l.lot_id, l.warehouse_id, l.product_id, l.uom_code, l.pcs_per_unit,
       latest.snapshot_date, l.on_hand_qty, l.reserved_qty, h.hold_units, h.expired_units,
       CAST(CASE WHEN s.warehouse_id IS NULL THEN 0
                 WHEN r.raw_qty < 0 THEN 0
                 ELSE FLOOR(r.raw_qty) END AS DECIMAL(18,3)) AS sellable_qty,
       CASE WHEN s.available_qty > 0 AND s.available_value > 0 AND s.available_loose_pcs >= 0 THEN
            CAST(CASE WHEN s.pcs_per_unit > 0
                      THEN CAST(s.available_value * s.pcs_per_unit AS DECIMAL(24,5))
                           / CAST(s.available_qty * s.pcs_per_unit + s.available_loose_pcs AS DECIMAL(19,6))
                      ELSE CAST(s.available_value AS DECIMAL(20,2)) / CAST(s.available_qty AS DECIMAL(18,3))
                 END AS DECIMAL(28,10))
       END AS floor_price
FROM dbo.stock_lot l
CROSS JOIN (SELECT MAX(snapshot_date) AS snapshot_date FROM dbo.stock_snapshot) latest
LEFT JOIN dbo.stock_snapshot s
       ON s.snapshot_date = latest.snapshot_date AND s.warehouse_id = l.warehouse_id
      AND s.product_id = l.product_id AND s.uom_code = l.uom_code AND s.pcs_per_unit = l.pcs_per_unit
CROSS APPLY (SELECT
    CASE WHEN l.pcs_per_unit > 0 THEN CEILING(ISNULL(s.hold_qty_pcs, 0) / l.pcs_per_unit)
         ELSE ISNULL(s.hold_qty_pcs, 0) END AS hold_units,
    CASE WHEN l.pcs_per_unit > 0 THEN CEILING(ISNULL(s.expired_damaged_qty, 0) / l.pcs_per_unit)
         ELSE ISNULL(s.expired_damaged_qty, 0) END AS expired_units) h
CROSS APPLY (SELECT l.on_hand_qty - l.reserved_qty - h.hold_units - h.expired_units AS raw_qty) r;
GO

-- A saved quote, for its officer only: header, then one row per line with each option's total.
CREATE PROCEDURE app.usp_get_quote @quote_id INT, @user_id INT AS
BEGIN
    SET NOCOUNT ON;
    SELECT q.quote_id, q.status, q.is_test, q.user_id, q.home_warehouse_id, hw.name AS home_warehouse,
           q.product_id, p.sku_code, p.name AS product, q.uom_code, q.pcs_per_unit, q.requested_qty,
           q.total_sellable_qty, q.short_qty, q.snapshot_date, q.created_at, q.expires_at,
           CAST(CASE WHEN q.expires_at <= SYSUTCDATETIME() THEN 1 ELSE 0 END AS BIT) AS is_expired
    FROM dbo.quote q
    JOIN dbo.product p ON p.product_id = q.product_id
    JOIN dbo.warehouse hw ON hw.warehouse_id = q.home_warehouse_id
    WHERE q.quote_id = @quote_id AND q.user_id = @user_id;

    SELECT l.option_no, l.warehouse_id, w.name AS warehouse, w.district, w.state, w.coord_source,
           l.qty, l.floor_price, l.unit_price, l.price_source, l.line_total,
           l.distance_km, l.road_km, l.delivery_charge,
           SUM(l.line_total + l.delivery_charge) OVER (PARTITION BY l.option_no) AS option_total
    FROM dbo.quote_line l
    JOIN dbo.quote q ON q.quote_id = l.quote_id
    JOIN dbo.warehouse w ON w.warehouse_id = l.warehouse_id
    WHERE l.quote_id = @quote_id AND q.user_id = @user_id
    ORDER BY l.option_no, l.warehouse_id;
END
GO

-- Quote one product variant (product, unit, pack size) for an officer.
--   1. The home warehouse, if it can supply and price the full quantity: one option, no delivery.
--   2. Otherwise the two nearest other warehouses that can, ignoring state borders, each with
--      base + per_km * straight-line km * road factor (rounded up to the rupee). Cheaper total first.
--   An unpriced warehouse (home included) is skipped and the next priced one is used.
--   No option: needs_manual_price if a warehouse holds the full quantity but none can be priced;
--   no_single_warehouse if the stock exists only spread over warehouses; otherwise unavailable,
--   recorded in unmet_demand with the quantity short.
-- Selling price per unit = the floor rounded up to the paisa, or a higher current dbo.price.
-- Saves the quote (valid 15 minutes) and returns it as app.usp_get_quote does.
CREATE PROCEDURE app.usp_quote
    @user_id INT, @product_id INT, @uom_code NVARCHAR(20), @pcs_per_unit DECIMAL(18,3), @qty DECIMAL(18,3)
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;
    DECLARE @valid_minutes INT = 15;

    IF @qty IS NULL OR @qty <= 0 OR @qty <> ROUND(@qty, 0)
        THROW 50601, 'Quantity must be a whole number of units above zero.', 1;
    IF @uom_code IS NULL OR @pcs_per_unit IS NULL
        THROW 50605, 'Unit and pack size are required.', 1;

    DECLARE @home INT, @is_test BIT, @home_lat FLOAT, @home_lon FLOAT;
    SELECT @home = u.home_warehouse_id, @is_test = u.is_test,
           @home_lat = w.latitude, @home_lon = w.longitude
    FROM dbo.app_user u
    JOIN dbo.warehouse w ON w.warehouse_id = u.home_warehouse_id
    WHERE u.user_id = @user_id AND u.is_active = 1;
    IF @home IS NULL
        THROW 50602, 'Unknown or inactive officer, or the officer has no home warehouse.', 1;
    IF @home_lat IS NULL OR @home_lon IS NULL
        THROW 50604, 'The home warehouse has no coordinates.', 1;
    IF NOT EXISTS (SELECT 1 FROM dbo.product WHERE product_id = @product_id)
        THROW 50603, 'Unknown product.', 1;

    DECLARE @rate_id INT, @base DECIMAL(10,2), @per_km DECIMAL(10,2), @road_factor DECIMAL(4,2);
    SELECT @rate_id = rate_id, @base = base_charge, @per_km = per_km, @road_factor = road_factor
    FROM dbo.delivery_rate WHERE valid_to IS NULL;
    IF @rate_id IS NULL
        THROW 50606, 'No current delivery rate.', 1;

    DECLARE @snapshot_date DATE = (SELECT MAX(snapshot_date) FROM dbo.stock_snapshot);
    IF @snapshot_date IS NULL
        THROW 50607, 'No stock snapshot is loaded.', 1;
    DECLARE @today DATE = CAST(SYSDATETIMEOFFSET() AT TIME ZONE 'India Standard Time' AS DATE);

    -- Every active warehouse with sellable stock of this variant.
    CREATE TABLE #stock (
        lot_id INT NOT NULL, warehouse_id INT NOT NULL, sellable_qty DECIMAL(18,3) NOT NULL,
        floor_price DECIMAL(28,10) NULL, unit_price DECIMAL(18,2) NULL, price_source VARCHAR(20) NULL,
        price_id INT NULL, distance_km FLOAT NULL);
    INSERT #stock (lot_id, warehouse_id, sellable_qty, floor_price, unit_price, price_source, price_id, distance_km)
    SELECT s.lot_id, s.warehouse_id, s.sellable_qty, s.floor_price,
           CASE WHEN s.floor_price IS NULL THEN NULL
                WHEN pr.unit_price > s.floor_price THEN pr.unit_price
                ELSE CAST(CEILING(s.floor_price * 100) / 100 AS DECIMAL(18,2)) END,
           CASE WHEN s.floor_price IS NULL THEN NULL
                WHEN pr.unit_price > s.floor_price THEN 'price_table' ELSE 'floor' END,
           CASE WHEN pr.unit_price > s.floor_price THEN pr.price_id END,
           CASE WHEN s.warehouse_id = @home THEN 0
                ELSE dbo.fn_distance_km(@home_lat, @home_lon, w.latitude, w.longitude) END
    FROM dbo.fn_sellable_lots() s
    JOIN dbo.warehouse w ON w.warehouse_id = s.warehouse_id AND w.is_active = 1
    OUTER APPLY (SELECT TOP (1) p.price_id, p.unit_price
                 FROM dbo.price p
                 WHERE p.warehouse_id = s.warehouse_id AND p.product_id = s.product_id
                   AND p.uom_code = s.uom_code AND p.pcs_per_unit = s.pcs_per_unit
                   AND p.valid_from <= @today
                 ORDER BY p.valid_from DESC) pr
    WHERE s.product_id = @product_id AND s.uom_code = @uom_code AND s.pcs_per_unit = @pcs_per_unit
      AND s.sellable_qty > 0;

    -- Today every warehouse holds one lot per product, unit and pack. Step 3 must revisit this
    -- before lots are split (for example by received date).
    IF EXISTS (SELECT 1 FROM #stock GROUP BY warehouse_id HAVING COUNT(*) > 1)
        THROW 50609, 'A warehouse holds more than one lot of this variant; quoting expects one.', 1;

    DECLARE @total DECIMAL(18,3) = ISNULL((SELECT SUM(sellable_qty) FROM #stock), 0);

    CREATE TABLE #pick (
        lot_id INT NOT NULL, warehouse_id INT NOT NULL, floor_price DECIMAL(28,10) NOT NULL,
        unit_price DECIMAL(18,2) NOT NULL, price_source VARCHAR(20) NOT NULL, price_id INT NULL,
        distance_km FLOAT NOT NULL, road_km FLOAT NOT NULL, delivery_charge DECIMAL(18,2) NOT NULL,
        rate_id INT NULL);

    IF EXISTS (SELECT 1 FROM #stock WHERE warehouse_id = @home AND sellable_qty >= @qty
                                      AND unit_price IS NOT NULL)
        INSERT #pick
        SELECT lot_id, warehouse_id, floor_price, unit_price, price_source, price_id, 0, 0, 0, NULL
        FROM #stock WHERE warehouse_id = @home;
    ELSE
        INSERT #pick
        SELECT TOP (2) lot_id, warehouse_id, floor_price, unit_price, price_source, price_id,
               distance_km, distance_km * @road_factor,
               CEILING(ROUND(@base + @per_km * distance_km * @road_factor, 6)), @rate_id
        FROM #stock
        WHERE warehouse_id <> @home AND sellable_qty >= @qty
          AND unit_price IS NOT NULL AND distance_km IS NOT NULL
        ORDER BY distance_km, warehouse_id;

    DECLARE @status VARCHAR(30), @short DECIMAL(18,3) = NULL;
    IF EXISTS (SELECT 1 FROM #pick)
        SET @status = 'quoted';
    ELSE IF EXISTS (SELECT 1 FROM #stock WHERE sellable_qty >= @qty AND unit_price IS NULL)
        SET @status = 'needs_manual_price';
    ELSE IF EXISTS (SELECT 1 FROM #stock WHERE sellable_qty >= @qty)
        THROW 50608, 'A warehouse holding the full quantity has no coordinates.', 1;
    ELSE IF @total >= @qty
        SET @status = 'no_single_warehouse';
    ELSE
        SELECT @status = 'unavailable', @short = @qty - @total;

    DECLARE @quote_id INT, @now DATETIME2 = SYSUTCDATETIME();
    BEGIN TRANSACTION;
        INSERT dbo.quote (user_id, home_warehouse_id, product_id, uom_code, pcs_per_unit, requested_qty,
                          status, snapshot_date, total_sellable_qty, short_qty, is_test, created_at, expires_at)
        VALUES (@user_id, @home, @product_id, @uom_code, @pcs_per_unit, @qty,
                @status, @snapshot_date, @total, @short, @is_test, @now, DATEADD(MINUTE, @valid_minutes, @now));
        SET @quote_id = SCOPE_IDENTITY();

        INSERT dbo.quote_line (quote_id, option_no, warehouse_id, lot_id, qty, floor_price, unit_price,
                               price_source, price_id, line_total, distance_km, road_km,
                               delivery_rate_id, delivery_charge)
        SELECT @quote_id,
               ROW_NUMBER() OVER (ORDER BY unit_price * @qty + delivery_charge, distance_km, warehouse_id),
               warehouse_id, lot_id, @qty, CAST(floor_price AS DECIMAL(18,6)), unit_price,
               price_source, price_id, unit_price * @qty,
               CAST(ROUND(distance_km, 2) AS DECIMAL(9,2)), CAST(ROUND(road_km, 2) AS DECIMAL(9,2)),
               rate_id, delivery_charge
        FROM #pick;

        IF @status = 'unavailable'
            INSERT dbo.unmet_demand (product_id, warehouse_id, uom_code, requested_qty, user_id,
                                     pcs_per_unit, short_qty, quote_id, is_test)
            VALUES (@product_id, @home, @uom_code, @qty, @user_id, @pcs_per_unit, @short, @quote_id, @is_test);
    COMMIT TRANSACTION;

    EXEC app.usp_get_quote @quote_id = @quote_id, @user_id = @user_id;
END
GO

-- Find products by SKU, name or alias and list each variant (unit, pack size) with sellable stock.
-- With @user_id, also the officer's home warehouse stock. At most 50 rows, exact SKU first.
CREATE PROCEDURE app.usp_product_variants @search NVARCHAR(100), @user_id INT = NULL AS
BEGIN
    SET NOCOUNT ON;
    DECLARE @s NVARCHAR(100) = LTRIM(RTRIM(@search));
    IF @s IS NULL OR LEN(@s) < 2
        THROW 50611, 'Search text must be at least 2 characters.', 1;
    DECLARE @like NVARCHAR(320) =
        N'%' + REPLACE(REPLACE(REPLACE(@s, N'[', N'[[]'), N'%', N'[%]'), N'_', N'[_]') + N'%';
    DECLARE @home INT = (SELECT home_warehouse_id FROM dbo.app_user WHERE user_id = @user_id AND is_active = 1);

    WITH matches AS (
        SELECT p.product_id, p.sku_code, p.name,
               CASE WHEN p.sku_code = @s THEN 0 WHEN p.name LIKE @like THEN 1 ELSE 2 END AS match_rank
        FROM dbo.product p
        WHERE p.sku_code = @s OR p.name LIKE @like
           OR EXISTS (SELECT 1 FROM dbo.product_alias a WHERE a.product_id = p.product_id AND a.alias LIKE @like))
    SELECT TOP (50) m.product_id, m.sku_code, m.name, v.uom_code, v.pcs_per_unit,
           SUM(v.sellable_qty) AS total_sellable_qty,
           COUNT(CASE WHEN v.sellable_qty > 0 THEN 1 END) AS warehouses_with_stock,
           CASE WHEN @home IS NULL THEN NULL
                ELSE ISNULL(SUM(CASE WHEN v.warehouse_id = @home THEN v.sellable_qty END), 0) END AS home_sellable_qty
    FROM matches m
    JOIN dbo.fn_sellable_lots() v ON v.product_id = m.product_id
    JOIN dbo.warehouse w ON w.warehouse_id = v.warehouse_id AND w.is_active = 1
    GROUP BY m.product_id, m.sku_code, m.name, m.match_rank, v.uom_code, v.pcs_per_unit
    ORDER BY m.match_rank, m.name, v.uom_code, v.pcs_per_unit;
END
