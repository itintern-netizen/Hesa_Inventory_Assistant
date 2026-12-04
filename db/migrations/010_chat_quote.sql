-- Chat app support: quotes without a delivery charge, for real officers only.
-- No real delivery rate exists yet, so the chat app must not use the TEST rate. A quote now
-- records its delivery_mode:
--   'test_rate' - app.usp_quote, unchanged: TEST delivery charge, options sorted by total.
--   'not_set'   - app.usp_quote_goods: no delivery charge or road distance, options sorted by
--                 straight-line distance, real officers only, no floor price in the output.
-- The quote logic moves to dbo.usp_quote_build, which the app login cannot run directly.

ALTER TABLE dbo.quote ADD delivery_mode VARCHAR(20) NOT NULL
    CONSTRAINT df_quote_delivery_mode DEFAULT 'test_rate'
    CONSTRAINT ck_quote_delivery_mode CHECK (delivery_mode IN ('test_rate', 'not_set'));

ALTER TABLE dbo.quote_line DROP CONSTRAINT ck_quote_line_delivery;
ALTER TABLE dbo.quote_line DROP CONSTRAINT ck_quote_line_distance;
ALTER TABLE dbo.quote_line ALTER COLUMN road_km DECIMAL(9,2) NULL;
ALTER TABLE dbo.quote_line ALTER COLUMN delivery_charge DECIMAL(18,2) NULL;
GO

ALTER TABLE dbo.quote_line ADD
    CONSTRAINT ck_quote_line_distance CHECK (distance_km >= 0 AND (road_km IS NULL OR road_km >= 0)),
    -- Either no delivery charge at all (not set), or a whole-rupee charge with its rate.
    CONSTRAINT ck_quote_line_delivery CHECK (
        (delivery_charge IS NULL AND road_km IS NULL AND delivery_rate_id IS NULL)
        OR (delivery_charge IS NOT NULL AND road_km IS NOT NULL AND delivery_charge >= 0
            AND delivery_charge = ROUND(delivery_charge, 0)
            AND (delivery_charge = 0 OR delivery_rate_id IS NOT NULL)));
GO

DROP PROCEDURE app.usp_quote;
GO

-- Builds and saves a quote; returns its id. Logic as documented in migration 009, plus
-- @delivery_mode: 'test_rate' prices delivery with the current rate and sorts by total;
-- 'not_set' leaves delivery empty (the home warehouse needs none) and sorts by distance.
CREATE PROCEDURE dbo.usp_quote_build
    @user_id INT, @product_id INT, @uom_code NVARCHAR(20), @pcs_per_unit DECIMAL(18,3), @qty DECIMAL(18,3),
    @delivery_mode VARCHAR(20), @quote_id INT OUTPUT
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;
    DECLARE @valid_minutes INT = 15;

    IF @delivery_mode IS NULL OR @delivery_mode NOT IN ('test_rate', 'not_set')
        THROW 50613, 'Unknown delivery mode.', 1;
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
    IF @delivery_mode = 'test_rate'
    BEGIN
        SELECT @rate_id = rate_id, @base = base_charge, @per_km = per_km, @road_factor = road_factor
        FROM dbo.delivery_rate WHERE valid_to IS NULL;
        IF @rate_id IS NULL
            THROW 50606, 'No current delivery rate.', 1;
    END

    DECLARE @snapshot_date DATE = (SELECT MAX(snapshot_date) FROM dbo.stock_snapshot);
    IF @snapshot_date IS NULL
        THROW 50607, 'No stock snapshot is loaded.', 1;
    DECLARE @today DATE = CAST(SYSDATETIMEOFFSET() AT TIME ZONE 'India Standard Time' AS DATE);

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
        distance_km FLOAT NOT NULL, road_km FLOAT NULL, delivery_charge DECIMAL(18,2) NULL,
        rate_id INT NULL);

    IF EXISTS (SELECT 1 FROM #stock WHERE warehouse_id = @home AND sellable_qty >= @qty
                                      AND unit_price IS NOT NULL)
        INSERT #pick
        SELECT lot_id, warehouse_id, floor_price, unit_price, price_source, price_id, 0, 0, 0, NULL
        FROM #stock WHERE warehouse_id = @home;
    ELSE
        INSERT #pick
        SELECT TOP (2) lot_id, warehouse_id, floor_price, unit_price, price_source, price_id,
               distance_km,
               CASE WHEN @delivery_mode = 'test_rate' THEN distance_km * @road_factor END,
               CASE WHEN @delivery_mode = 'test_rate'
                    THEN CEILING(ROUND(@base + @per_km * distance_km * @road_factor, 6)) END,
               @rate_id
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

    DECLARE @now DATETIME2 = SYSUTCDATETIME();
    BEGIN TRANSACTION;
        INSERT dbo.quote (user_id, home_warehouse_id, product_id, uom_code, pcs_per_unit, requested_qty,
                          status, snapshot_date, total_sellable_qty, short_qty, is_test, created_at,
                          expires_at, delivery_mode)
        VALUES (@user_id, @home, @product_id, @uom_code, @pcs_per_unit, @qty,
                @status, @snapshot_date, @total, @short, @is_test, @now,
                DATEADD(MINUTE, @valid_minutes, @now), @delivery_mode);
        SET @quote_id = SCOPE_IDENTITY();

        INSERT dbo.quote_line (quote_id, option_no, warehouse_id, lot_id, qty, floor_price, unit_price,
                               price_source, price_id, line_total, distance_km, road_km,
                               delivery_rate_id, delivery_charge)
        SELECT @quote_id,
               ROW_NUMBER() OVER (ORDER BY
                   CASE WHEN @delivery_mode = 'test_rate' THEN unit_price * @qty + delivery_charge END,
                   distance_km, warehouse_id),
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
END
GO

-- Unchanged behaviour (migration 009): TEST delivery rate, options sorted by total.
CREATE PROCEDURE app.usp_quote
    @user_id INT, @product_id INT, @uom_code NVARCHAR(20), @pcs_per_unit DECIMAL(18,3), @qty DECIMAL(18,3)
AS
BEGIN
    SET NOCOUNT ON;
    DECLARE @quote_id INT;
    EXEC dbo.usp_quote_build @user_id, @product_id, @uom_code, @pcs_per_unit, @qty,
                             'test_rate', @quote_id OUTPUT;
    EXEC app.usp_get_quote @quote_id = @quote_id, @user_id = @user_id;
END
GO

-- A saved goods-only quote, for its officer only. No floor price, no delivery charge.
CREATE PROCEDURE app.usp_get_quote_goods @quote_id INT, @user_id INT AS
BEGIN
    SET NOCOUNT ON;
    SELECT q.quote_id, q.status, q.home_warehouse_id, hw.name AS home_warehouse,
           q.product_id, p.sku_code, p.name AS product, q.uom_code, q.pcs_per_unit, q.requested_qty,
           q.total_sellable_qty, q.short_qty, q.snapshot_date, q.created_at, q.expires_at,
           CAST(CASE WHEN q.expires_at <= SYSUTCDATETIME() THEN 1 ELSE 0 END AS BIT) AS is_expired
    FROM dbo.quote q
    JOIN dbo.product p ON p.product_id = q.product_id
    JOIN dbo.warehouse hw ON hw.warehouse_id = q.home_warehouse_id
    WHERE q.quote_id = @quote_id AND q.user_id = @user_id AND q.delivery_mode = 'not_set';

    SELECT l.option_no, l.warehouse_id, w.name AS warehouse, w.district, w.state, w.coord_source,
           CAST(CASE WHEN l.warehouse_id = q.home_warehouse_id THEN 1 ELSE 0 END AS BIT) AS is_home,
           l.qty, l.unit_price, l.line_total AS goods_total, l.distance_km
    FROM dbo.quote_line l
    JOIN dbo.quote q ON q.quote_id = l.quote_id
    JOIN dbo.warehouse w ON w.warehouse_id = l.warehouse_id
    WHERE l.quote_id = @quote_id AND q.user_id = @user_id AND q.delivery_mode = 'not_set'
    ORDER BY l.option_no;
END
GO

-- Chat quote for real officers: no delivery charge, nearest first, no floor price returned.
CREATE PROCEDURE app.usp_quote_goods
    @user_id INT, @product_id INT, @uom_code NVARCHAR(20), @pcs_per_unit DECIMAL(18,3), @qty DECIMAL(18,3)
AS
BEGIN
    SET NOCOUNT ON;
    IF NOT EXISTS (SELECT 1 FROM dbo.app_user WHERE user_id = @user_id AND is_active = 1 AND is_test = 0)
        THROW 50612, 'Only an active real officer can get a chat quote.', 1;
    DECLARE @quote_id INT;
    EXEC dbo.usp_quote_build @user_id, @product_id, @uom_code, @pcs_per_unit, @qty,
                             'not_set', @quote_id OUTPUT;
    EXEC app.usp_get_quote_goods @quote_id = @quote_id, @user_id = @user_id;
END
GO

-- Product id, SKU and name for every product, so the app can match what an officer typed.
-- No stock, price or warehouse data.
CREATE PROCEDURE app.usp_product_catalog AS
BEGIN
    SET NOCOUNT ON;
    SELECT product_id, sku_code, name FROM dbo.product ORDER BY product_id;
END
