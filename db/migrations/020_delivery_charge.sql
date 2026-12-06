-- 020: delivery charge for real officers' quotes and orders (replaces "delivery not set").
--   Charge per supplying warehouse = straight-line km (as shown, 2 decimals) x delivery_rate_per_km,
--   at least delivery_min_charge_rs, rounded UP to the whole rupee. Home warehouse: 0. Delivery is to
--   the officer's home warehouse. Both settings are PLACEHOLDERS (5 per km, minimum 100), editable
--   with db/policy.py set KEY VALUE.
--   Quotes: new delivery mode 'own_rate' (app.usp_quote_goods). Nearby options are chosen and
--   numbered by final delivered price (goods + delivery), then distance. Goods prices and the floor
--   checks are unchanged; delivery is added on top and never covers a goods shortfall.
--   Orders: order_item.delivery_rs and sales_order.delivery_total (NULL on older orders: not set).
--   Old 'not_set' quotes and orders keep working. Nothing is deleted.
-- Backup before this migration: backups/inventory_pre020_*.bak (db/backup.py pre020).

INSERT dbo.policy_rule (rule_key, rule_value, value_type, is_required, description, updated_at, updated_by)
VALUES ('delivery_rate_per_km', N'5', 'decimal', 1,
        N'PLACEHOLDER rate: delivery charge in rupees per straight-line km from a supplying warehouse to the officer''s home warehouse. Home warehouse: no charge.',
        SYSUTCDATETIME(), N'migration 020'),
       ('delivery_min_charge_rs', N'100', 'decimal', 1,
        N'PLACEHOLDER minimum: smallest delivery charge in rupees for a warehouse other than home.',
        SYSUTCDATETIME(), N'migration 020');
GO

ALTER TABLE dbo.quote DROP CONSTRAINT ck_quote_delivery_mode;
ALTER TABLE dbo.quote ADD CONSTRAINT ck_quote_delivery_mode
    CHECK (delivery_mode IN ('not_set', 'test_rate', 'own_rate'));
ALTER TABLE dbo.quote DROP CONSTRAINT ck_quote_home_ref;
ALTER TABLE dbo.quote ADD CONSTRAINT ck_quote_home_ref CHECK (
    (home_ref_qty IS NULL AND home_ref_unit_price IS NULL)
    OR (home_ref_qty > 0 AND home_ref_unit_price > 0 AND delivery_mode IN ('not_set', 'own_rate')));
ALTER TABLE dbo.quote ADD delivery_per_km DECIMAL(18,2) NULL, delivery_min_rs DECIMAL(18,2) NULL;
-- Own-rate delivery per quote line, kept apart from the TEST-rate columns (delivery_charge, road_km).
ALTER TABLE dbo.quote_line ADD delivery_rs DECIMAL(18,2) NULL
    CONSTRAINT ck_quote_line_delivery_rs CHECK (delivery_rs IS NULL OR (delivery_rs >= 0 AND delivery_rs = ROUND(delivery_rs, 0)));
ALTER TABLE dbo.order_item ADD delivery_rs DECIMAL(18,2) NULL
    CONSTRAINT ck_order_item_delivery_rs CHECK (delivery_rs IS NULL OR (delivery_rs >= 0 AND delivery_rs = ROUND(delivery_rs, 0)));
ALTER TABLE dbo.sales_order ADD delivery_total DECIMAL(18,2) NULL
    CONSTRAINT ck_sales_order_delivery_total CHECK (delivery_total IS NULL OR (delivery_total >= 0 AND delivery_total = ROUND(delivery_total, 0)));
GO

-- Delivery charge from one supplying warehouse to the home warehouse. NULL when a setting is
-- missing or the distance is unknown (the app then says "not available").
CREATE FUNCTION dbo.fn_delivery_charge (@distance_km FLOAT, @is_home BIT)
RETURNS DECIMAL(18,2)
AS
BEGIN
    IF @is_home = 1 RETURN 0;
    IF @distance_km IS NULL RETURN NULL;
    DECLARE @rate DECIMAL(18,2) = TRY_CAST(dbo.fn_policy_value('delivery_rate_per_km') AS DECIMAL(18,2));
    DECLARE @min DECIMAL(18,2) = TRY_CAST(dbo.fn_policy_value('delivery_min_charge_rs') AS DECIMAL(18,2));
    IF @rate IS NULL OR @min IS NULL RETURN NULL;
    DECLARE @km DECIMAL(9,2) = CAST(ROUND(@distance_km, 2) AS DECIMAL(9,2));
    DECLARE @c DECIMAL(18,2) = @rate * @km;
    IF @c < @min SET @c = @min;
    RETURN CEILING(@c);
END
GO

CREATE OR ALTER PROCEDURE dbo.usp_quote_build
    @user_id INT, @product_id INT, @uom_code NVARCHAR(20), @pcs_per_unit DECIMAL(18,3), @qty DECIMAL(18,3),
    @delivery_mode VARCHAR(20), @quote_id INT OUTPUT
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;

    IF @delivery_mode IS NULL OR @delivery_mode NOT IN ('test_rate', 'not_set', 'own_rate')
        THROW 50613, 'Unknown delivery mode.', 1;
    IF @qty IS NULL OR @qty <= 0 OR @qty <> ROUND(@qty, 0)
        THROW 50601, 'Quantity must be a whole number of units above zero.', 1;
    IF @uom_code IS NULL OR @pcs_per_unit IS NULL
        THROW 50605, 'Unit and pack size are required.', 1;

    DECLARE @valid_minutes INT = TRY_CAST(dbo.fn_policy_value('quote_valid_minutes') AS INT);
    IF @valid_minutes IS NULL OR @valid_minutes <= 0
        THROW 50614, 'quote_valid_minutes is not set in dbo.policy_rule.', 1;

    -- Area limits apply to goods-only quotes only.
    DECLARE @policy BIT = CASE WHEN @delivery_mode IN ('not_set', 'own_rate') THEN 1 ELSE 0 END;
    DECLARE @max_km DECIMAL(9,2) = NULL, @states NVARCHAR(400) = NULL;
    IF @policy = 1
    BEGIN
        SET @max_km = TRY_CAST(dbo.fn_policy_value('max_delivery_km') AS DECIMAL(9,2));
        SET @states = dbo.fn_policy_value('enabled_states');
        IF @max_km IS NULL OR @states IS NULL
            THROW 50615, 'max_delivery_km or enabled_states is not set in dbo.policy_rule.', 1;
    END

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

    DECLARE @rate_id INT, @base DECIMAL(10,2), @per_km_test DECIMAL(10,2), @road_factor DECIMAL(4,2);
    IF @delivery_mode = 'test_rate'
    BEGIN
        SELECT @rate_id = rate_id, @base = base_charge, @per_km_test = per_km, @road_factor = road_factor
        FROM dbo.delivery_rate WHERE valid_to IS NULL;
        IF @rate_id IS NULL
            THROW 50606, 'No current delivery rate.', 1;
    END

    DECLARE @per_km DECIMAL(18,2) = NULL, @min_rs DECIMAL(18,2) = NULL;
    IF @delivery_mode = 'own_rate'
    BEGIN
        SET @per_km = TRY_CAST(dbo.fn_policy_value('delivery_rate_per_km') AS DECIMAL(18,2));
        SET @min_rs = TRY_CAST(dbo.fn_policy_value('delivery_min_charge_rs') AS DECIMAL(18,2));
        IF @per_km IS NULL OR @min_rs IS NULL
            THROW 50628, 'delivery_rate_per_km or delivery_min_charge_rs is not set in dbo.policy_rule.', 1;
    END

    DECLARE @snapshot_date DATE = (SELECT MAX(snapshot_date) FROM dbo.stock_snapshot);
    IF @snapshot_date IS NULL
        THROW 50607, 'No stock snapshot is loaded.', 1;
    DECLARE @today DATE = CAST(SYSDATETIMEOFFSET() AT TIME ZONE 'India Standard Time' AS DATE);

    CREATE TABLE #stock (
        lot_id INT NOT NULL, warehouse_id INT NOT NULL, sellable_qty DECIMAL(18,3) NOT NULL,
        floor_price DECIMAL(28,10) NULL, unit_price DECIMAL(18,2) NULL, price_source VARCHAR(20) NULL,
        price_id INT NULL, distance_km FLOAT NULL, in_policy BIT NOT NULL, own_delivery DECIMAL(18,2) NULL);
    INSERT #stock (lot_id, warehouse_id, sellable_qty, floor_price, unit_price, price_source, price_id,
                   distance_km, in_policy, own_delivery)
    SELECT x.lot_id, x.warehouse_id, x.sellable_qty, x.floor_price, x.unit_price, x.price_source, x.price_id,
           x.distance_km,
           CASE WHEN @policy = 0 OR x.warehouse_id = @home THEN 1
                WHEN x.distance_km IS NULL THEN 0
                WHEN x.distance_km <= @max_km
                     AND x.state IN (SELECT sc.state_name FROM dbo.state_code sc
                                     JOIN STRING_SPLIT(@states, N',') v ON sc.state_code = LTRIM(RTRIM(v.value)))
                THEN 1 ELSE 0 END,
           CASE WHEN @delivery_mode = 'own_rate'
                THEN dbo.fn_delivery_charge(x.distance_km, CASE WHEN x.warehouse_id = @home THEN 1 ELSE 0 END) END
    FROM (SELECT p.*, CASE WHEN p.warehouse_id = @home THEN 0
                           ELSE dbo.fn_distance_km(@home_lat, @home_lon, p.latitude, p.longitude) END AS distance_km
          FROM dbo.fn_priced_lots(@product_id, @uom_code, @pcs_per_unit, @today) p) x;

    -- Today every warehouse holds one lot per product, unit and pack. Step 3 must revisit this
    -- before lots are split (for example by received date).
    IF EXISTS (SELECT 1 FROM #stock GROUP BY warehouse_id HAVING COUNT(*) > 1)
        THROW 50609, 'A warehouse holds more than one lot of this variant; quoting expects one.', 1;

    DECLARE @total DECIMAL(18,3) = ISNULL((SELECT SUM(sellable_qty) FROM #stock), 0);

    CREATE TABLE #pick (
        lot_id INT NOT NULL, warehouse_id INT NOT NULL, floor_price DECIMAL(28,10) NOT NULL,
        unit_price DECIMAL(18,2) NOT NULL, price_source VARCHAR(20) NOT NULL, price_id INT NULL,
        distance_km FLOAT NOT NULL, road_km FLOAT NULL, delivery_charge DECIMAL(18,2) NULL,
        rate_id INT NULL, own_delivery DECIMAL(18,2) NULL);

    DECLARE @home_ref_qty DECIMAL(18,3) = NULL, @home_ref_price DECIMAL(18,2) = NULL;
    IF @delivery_mode IN ('not_set', 'own_rate')
        SELECT @home_ref_qty = sellable_qty, @home_ref_price = unit_price
        FROM #stock WHERE warehouse_id = @home AND unit_price IS NOT NULL;

    IF EXISTS (SELECT 1 FROM #stock WHERE warehouse_id = @home AND sellable_qty >= @qty
                                      AND unit_price IS NOT NULL)
    BEGIN
        INSERT #pick
        SELECT lot_id, warehouse_id, floor_price, unit_price, price_source, price_id,
               0, CASE WHEN @delivery_mode = 'own_rate' THEN NULL ELSE 0 END,
               CASE WHEN @delivery_mode = 'own_rate' THEN NULL ELSE 0 END, NULL, own_delivery
        FROM #stock WHERE warehouse_id = @home;
        IF @delivery_mode IN ('not_set', 'own_rate')
            INSERT #pick
            SELECT TOP (2) lot_id, warehouse_id, floor_price, unit_price, price_source, price_id,
                   distance_km, NULL, NULL, NULL, own_delivery
            FROM #stock
            WHERE warehouse_id <> @home AND sellable_qty >= @qty AND in_policy = 1
              AND unit_price IS NOT NULL AND distance_km IS NOT NULL
              AND (@delivery_mode <> 'own_rate' OR own_delivery IS NOT NULL)
            ORDER BY CASE WHEN @delivery_mode = 'own_rate' THEN unit_price * @qty + own_delivery END,
                     distance_km, warehouse_id;
    END
    ELSE
        INSERT #pick
        SELECT TOP (2) lot_id, warehouse_id, floor_price, unit_price, price_source, price_id,
               distance_km,
               CASE WHEN @delivery_mode = 'test_rate' THEN distance_km * @road_factor END,
               CASE WHEN @delivery_mode = 'test_rate'
                    THEN CEILING(ROUND(@base + @per_km_test * distance_km * @road_factor, 6)) END,
               @rate_id, own_delivery
        FROM #stock
        WHERE warehouse_id <> @home AND sellable_qty >= @qty AND in_policy = 1
          AND unit_price IS NOT NULL AND distance_km IS NOT NULL
          AND (@delivery_mode <> 'own_rate' OR own_delivery IS NOT NULL)
        ORDER BY CASE WHEN @delivery_mode = 'own_rate' THEN unit_price * @qty + own_delivery END,
                 distance_km, warehouse_id;

    DECLARE @status VARCHAR(30), @short DECIMAL(18,3) = NULL;
    IF EXISTS (SELECT 1 FROM #pick)
        SET @status = 'quoted';
    ELSE IF EXISTS (SELECT 1 FROM #stock WHERE sellable_qty >= @qty AND unit_price IS NULL AND in_policy = 1)
        SET @status = 'needs_manual_price';
    ELSE IF EXISTS (SELECT 1 FROM #stock WHERE sellable_qty >= @qty AND distance_km IS NULL)
        THROW 50608, 'A warehouse holding the full quantity has no coordinates.', 1;
    ELSE IF EXISTS (SELECT 1 FROM #stock WHERE sellable_qty >= @qty AND in_policy = 0)
        SET @status = 'outside_policy';
    ELSE IF @total >= @qty
        SET @status = 'no_single_warehouse';
    ELSE
        SELECT @status = 'unavailable', @short = @qty - @total;

    DECLARE @now DATETIME2 = SYSUTCDATETIME();
    BEGIN TRANSACTION;
        INSERT dbo.quote (user_id, home_warehouse_id, product_id, uom_code, pcs_per_unit, requested_qty,
                          status, snapshot_date, total_sellable_qty, short_qty, is_test, created_at,
                          expires_at, delivery_mode, home_ref_qty, home_ref_unit_price,
                          policy_max_km, policy_states, delivery_per_km, delivery_min_rs)
        VALUES (@user_id, @home, @product_id, @uom_code, @pcs_per_unit, @qty,
                @status, @snapshot_date, @total, @short, @is_test, @now,
                DATEADD(MINUTE, @valid_minutes, @now), @delivery_mode, @home_ref_qty, @home_ref_price,
                @max_km, @states, @per_km, @min_rs);
        SET @quote_id = SCOPE_IDENTITY();

        INSERT dbo.quote_line (quote_id, option_no, warehouse_id, lot_id, qty, floor_price, unit_price,
                               price_source, price_id, line_total, distance_km, road_km,
                               delivery_rate_id, delivery_charge, delivery_rs)
        SELECT @quote_id,
               ROW_NUMBER() OVER (ORDER BY
                   CASE WHEN @delivery_mode = 'test_rate' THEN unit_price * @qty + delivery_charge
                        WHEN @delivery_mode = 'own_rate' THEN unit_price * @qty + own_delivery END,
                   distance_km, warehouse_id),
               warehouse_id, lot_id, @qty, CAST(floor_price AS DECIMAL(18,6)), unit_price,
               price_source, price_id, unit_price * @qty,
               CAST(ROUND(distance_km, 2) AS DECIMAL(9,2)), CAST(ROUND(road_km, 2) AS DECIMAL(9,2)),
               rate_id, delivery_charge, own_delivery
        FROM #pick;

        IF @status = 'unavailable'
            INSERT dbo.unmet_demand (product_id, warehouse_id, uom_code, requested_qty, user_id,
                                     pcs_per_unit, short_qty, quote_id, is_test)
            VALUES (@product_id, @home, @uom_code, @qty, @user_id, @pcs_per_unit, @short, @quote_id, @is_test);
    COMMIT TRANSACTION;
END
GO

-- Chat quote for real officers: goods + own-rate delivery, by delivered price; no floor price returned.
CREATE OR ALTER PROCEDURE app.usp_quote_goods
    @user_id INT, @product_id INT, @uom_code NVARCHAR(20), @pcs_per_unit DECIMAL(18,3), @qty DECIMAL(18,3)
AS
BEGIN
    SET NOCOUNT ON;
    IF NOT EXISTS (SELECT 1 FROM dbo.app_user WHERE user_id = @user_id AND is_active = 1 AND is_test = 0)
        THROW 50612, 'Only an active real officer can get a chat quote.', 1;
    DECLARE @quote_id INT;
    EXEC dbo.usp_quote_build @user_id, @product_id, @uom_code, @pcs_per_unit, @qty,
                             'own_rate', @quote_id OUTPUT;
    EXEC app.usp_get_quote_goods @quote_id = @quote_id, @user_id = @user_id;
END
GO

CREATE OR ALTER PROCEDURE app.usp_get_quote_goods @quote_id INT, @user_id INT AS
BEGIN
    SET NOCOUNT ON;
    SELECT q.quote_id, q.status, q.home_warehouse_id, hw.name AS home_warehouse,
           q.product_id, p.sku_code, p.name AS product, q.uom_code, q.pcs_per_unit, q.requested_qty,
           q.total_sellable_qty, q.short_qty, q.home_ref_qty, q.home_ref_unit_price,
           q.policy_max_km, q.policy_states, q.delivery_mode, q.delivery_per_km, q.delivery_min_rs,
           q.snapshot_date, q.created_at, q.expires_at,
           CAST(CASE WHEN q.expires_at <= SYSUTCDATETIME() THEN 1 ELSE 0 END AS BIT) AS is_expired
    FROM dbo.quote q
    JOIN dbo.product p ON p.product_id = q.product_id
    JOIN dbo.warehouse hw ON hw.warehouse_id = q.home_warehouse_id
    WHERE q.quote_id = @quote_id AND q.user_id = @user_id AND q.delivery_mode IN ('not_set', 'own_rate');

    SELECT l.option_no, l.warehouse_id, w.name AS warehouse, w.district, w.state, w.coord_source,
           CAST(CASE WHEN l.warehouse_id = q.home_warehouse_id THEN 1 ELSE 0 END AS BIT) AS is_home,
           l.qty, l.unit_price, l.line_total AS goods_total, l.distance_km, l.delivery_rs,
           CAST(l.line_total + l.delivery_rs AS DECIMAL(18,2)) AS delivered_total
    FROM dbo.quote_line l
    JOIN dbo.quote q ON q.quote_id = l.quote_id
    JOIN dbo.warehouse w ON w.warehouse_id = l.warehouse_id
    WHERE l.quote_id = @quote_id AND q.user_id = @user_id AND q.delivery_mode IN ('not_set', 'own_rate')
    ORDER BY l.option_no;
END
GO

CREATE OR ALTER PROCEDURE app.usp_split_goods
    @user_id INT, @product_id INT, @uom_code NVARCHAR(20), @pcs_per_unit DECIMAL(18,3), @qty DECIMAL(18,3)
AS
BEGIN
    SET NOCOUNT ON;
    IF NOT EXISTS (SELECT 1 FROM dbo.app_user WHERE user_id = @user_id AND is_active = 1 AND is_test = 0)
        THROW 50612, 'Only an active real officer can get a chat quote.', 1;
    IF @qty IS NULL OR @qty <= 0 OR @qty <> ROUND(@qty, 0)
        THROW 50601, 'Quantity must be a whole number of units above zero.', 1;

    DECLARE @max_km DECIMAL(9,2) = TRY_CAST(dbo.fn_policy_value('max_delivery_km') AS DECIMAL(9,2));
    DECLARE @states NVARCHAR(400) = dbo.fn_policy_value('enabled_states');
    IF @max_km IS NULL OR @states IS NULL
        THROW 50615, 'max_delivery_km or enabled_states is not set in dbo.policy_rule.', 1;

    DECLARE @home INT, @home_name NVARCHAR(200), @home_lat FLOAT, @home_lon FLOAT;
    SELECT @home = u.home_warehouse_id, @home_name = w.name, @home_lat = w.latitude, @home_lon = w.longitude
    FROM dbo.app_user u JOIN dbo.warehouse w ON w.warehouse_id = u.home_warehouse_id
    WHERE u.user_id = @user_id;
    IF @home_lat IS NULL OR @home_lon IS NULL
        THROW 50604, 'The home warehouse has no coordinates.', 1;
    DECLARE @today DATE = CAST(SYSDATETIMEOFFSET() AT TIME ZONE 'India Standard Time' AS DATE);

    SELECT x.*,
           CASE WHEN x.warehouse_id = @home THEN 1
                WHEN x.distance_km IS NULL THEN 0
                WHEN x.distance_km <= @max_km
                     AND x.state IN (SELECT sc.state_name FROM dbo.state_code sc
                                     JOIN STRING_SPLIT(@states, N',') v ON sc.state_code = LTRIM(RTRIM(v.value)))
                THEN 1 ELSE 0 END AS in_policy
    INTO #s
    FROM (SELECT p.*, CASE WHEN p.warehouse_id = @home THEN 0
                           ELSE dbo.fn_distance_km(@home_lat, @home_lon, p.latitude, p.longitude) END AS distance_km
          FROM dbo.fn_priced_lots(@product_id, @uom_code, @pcs_per_unit, @today) p) x;

    IF EXISTS (SELECT 1 FROM #s WHERE unit_price < floor_price)      -- never below the floor
        THROW 50616, 'A selling price is below the floor.', 1;

    WITH c AS (
        SELECT warehouse_id, sellable_qty, unit_price, distance_km,
               SUM(sellable_qty) OVER (ORDER BY distance_km, warehouse_id ROWS UNBOUNDED PRECEDING) AS cum
        FROM #s WHERE in_policy = 1 AND unit_price IS NOT NULL)
    SELECT ROW_NUMBER() OVER (ORDER BY distance_km, warehouse_id) AS part_no, warehouse_id, distance_km, unit_price,
           CAST(CASE WHEN cum <= @qty THEN sellable_qty ELSE @qty - (cum - sellable_qty) END AS DECIMAL(18,3)) AS qty
    INTO #parts
    FROM c WHERE cum - sellable_qty < @qty;

    SELECT @qty AS requested_qty, @home_name AS home_warehouse,
           (SELECT CASE WHEN COUNT(*) = COUNT(dbo.fn_delivery_charge(distance_km, CASE WHEN warehouse_id = @home THEN 1 ELSE 0 END))
                        THEN SUM(dbo.fn_delivery_charge(distance_km, CASE WHEN warehouse_id = @home THEN 1 ELSE 0 END)) END
            FROM #parts) AS delivery_total,
           ISNULL((SELECT SUM(qty) FROM #parts), 0) AS covered_qty,
           (SELECT COUNT(*) FROM #parts) AS parts,
           ISNULL((SELECT SUM(sellable_qty) FROM #s WHERE in_policy = 0), 0) AS outside_policy_qty,
           ISNULL((SELECT SUM(sellable_qty) FROM #s WHERE in_policy = 1 AND unit_price IS NULL), 0) AS unpriced_qty,
           @max_km AS policy_max_km, @states AS policy_states;

    SELECT pt.part_no, pt.warehouse_id, w.name AS warehouse, w.district, w.state,
           CAST(CASE WHEN pt.warehouse_id = @home THEN 1 ELSE 0 END AS BIT) AS is_home,
           CAST(ROUND(pt.distance_km, 2) AS DECIMAL(9,2)) AS distance_km,
           pt.qty, pt.unit_price, CAST(pt.unit_price * pt.qty AS DECIMAL(18,2)) AS goods_total,
           dbo.fn_delivery_charge(pt.distance_km, CASE WHEN pt.warehouse_id = @home THEN 1 ELSE 0 END) AS delivery_rs,
           CAST(pt.unit_price * pt.qty
                + dbo.fn_delivery_charge(pt.distance_km, CASE WHEN pt.warehouse_id = @home THEN 1 ELSE 0 END)
                AS DECIMAL(18,2)) AS delivered_total
    FROM #parts pt JOIN dbo.warehouse w ON w.warehouse_id = pt.warehouse_id
    ORDER BY pt.part_no;
END
GO

CREATE OR ALTER PROCEDURE app.usp_order_place
    @user_id INT, @request_key UNIQUEIDENTIFIER, @quote_id INT, @option_no INT = NULL, @parts NVARCHAR(MAX) = NULL
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;
    EXEC dbo.usp_order_expire_due_internal;

    DECLARE @existing INT, @owner INT;
    SELECT @existing = order_id, @owner = user_id FROM dbo.sales_order WHERE request_key = @request_key;
    IF @existing IS NOT NULL
    BEGIN
        IF @owner <> @user_id THROW 50715, 'This request belongs to another officer.', 1;
        SELECT @existing AS order_id, CAST(1 AS BIT) AS already_booked;
        RETURN;
    END

    IF NOT EXISTS (SELECT 1 FROM dbo.app_user WHERE user_id = @user_id AND is_active = 1 AND is_test = 0
                   AND role = 'field_officer')
        THROW 50716, 'Only an active real officer can book.', 1;

    DECLARE @status VARCHAR(30), @expires DATETIME2, @product INT, @uom NVARCHAR(20), @pcs DECIMAL(18,3),
            @qty DECIMAL(18,3), @home INT, @mode VARCHAR(20);
    SELECT @status = status, @expires = expires_at, @product = product_id, @uom = uom_code, @pcs = pcs_per_unit,
           @qty = requested_qty, @home = home_warehouse_id, @mode = delivery_mode
    FROM dbo.quote WHERE quote_id = @quote_id AND user_id = @user_id AND delivery_mode IN ('not_set', 'own_rate');
    IF @status IS NULL
        THROW 50710, 'Quote not found.', 1;
    IF @expires <= SYSUTCDATETIME()
        THROW 50711, 'The quote has expired.', 1;
    IF EXISTS (SELECT 1 FROM dbo.sales_order WHERE quote_id = @quote_id)
        THROW 50712, 'This quote has already been booked.', 1;

    DECLARE @hold INT = TRY_CAST(dbo.fn_policy_value('order_hold_hours') AS INT);
    IF @hold IS NULL OR @hold <= 0
        THROW 50717, 'order_hold_hours is not set in dbo.policy_rule.', 1;
    DECLARE @today DATE = CAST(SYSDATETIMEOFFSET() AT TIME ZONE 'India Standard Time' AS DATE);

    CREATE TABLE #want (part_no INT NOT NULL, warehouse_id INT NOT NULL, lot_id INT NOT NULL,
                        qty DECIMAL(18,3) NOT NULL, unit_price DECIMAL(18,2) NOT NULL,
                        floor_price DECIMAL(28,10) NOT NULL, delivery_rs DECIMAL(18,2) NULL);
    DECLARE @type VARCHAR(10);

    IF @option_no IS NOT NULL
    BEGIN
        IF @status <> 'quoted' THROW 50718, 'This quote has no options to book.', 1;
        SET @type = 'single';
        INSERT #want
        SELECT 1, l.warehouse_id, l.lot_id, l.qty, l.unit_price, p.floor_price, l.delivery_rs
        FROM dbo.quote_line l
        JOIN dbo.fn_priced_lots(@product, @uom, @pcs, @today) p ON p.lot_id = l.lot_id
        WHERE l.quote_id = @quote_id AND l.option_no = @option_no;
        IF NOT EXISTS (SELECT 1 FROM #want)
            THROW 50714, 'Not enough stock now for that option.', 1;
    END
    ELSE
    BEGIN
        IF @status NOT IN ('no_single_warehouse', 'outside_policy') OR @parts IS NULL OR ISJSON(@parts) <> 1
            THROW 50718, 'Nothing to book: give an option or the split suggestion.', 1;
        SET @type = 'split';
        DECLARE @max_km DECIMAL(9,2) = TRY_CAST(dbo.fn_policy_value('max_delivery_km') AS DECIMAL(9,2));
        DECLARE @states NVARCHAR(400) = dbo.fn_policy_value('enabled_states');
        DECLARE @hlat FLOAT, @hlon FLOAT;
        SELECT @hlat = latitude, @hlon = longitude FROM dbo.warehouse WHERE warehouse_id = @home;
        SELECT j.warehouse_id, j.qty, j.unit_price
        INTO #parts
        FROM OPENJSON(@parts) WITH (warehouse_id INT, qty DECIMAL(18,3), unit_price DECIMAL(18,2)) j;
        IF EXISTS (SELECT 1 FROM #parts WHERE warehouse_id IS NULL OR qty IS NULL OR qty <= 0 OR qty <> ROUND(qty, 0)
                   OR unit_price IS NULL)
           OR EXISTS (SELECT warehouse_id FROM #parts GROUP BY warehouse_id HAVING COUNT(*) > 1)
           OR (SELECT SUM(qty) FROM #parts) <> @qty
            THROW 50719, 'The split does not add up to the quoted quantity.', 1;
        INSERT #want
        SELECT ROW_NUMBER() OVER (ORDER BY CASE WHEN pt.warehouse_id = @home THEN 0 ELSE 1 END,
                                           dbo.fn_distance_km(@hlat, @hlon, p.latitude, p.longitude), pt.warehouse_id),
               pt.warehouse_id, p.lot_id, pt.qty, p.unit_price, p.floor_price,
               CASE WHEN @mode = 'own_rate'
                    THEN dbo.fn_delivery_charge(dbo.fn_distance_km(@hlat, @hlon, p.latitude, p.longitude),
                                                CASE WHEN pt.warehouse_id = @home THEN 1 ELSE 0 END) END
        FROM #parts pt
        JOIN dbo.fn_priced_lots(@product, @uom, @pcs, @today) p ON p.warehouse_id = pt.warehouse_id
        WHERE p.unit_price = pt.unit_price AND p.floor_price IS NOT NULL
          AND (pt.warehouse_id = @home
               OR (dbo.fn_distance_km(@hlat, @hlon, p.latitude, p.longitude) <= @max_km
                   AND p.state IN (SELECT sc.state_name FROM dbo.state_code sc
                                   JOIN STRING_SPLIT(@states, N',') v ON sc.state_code = LTRIM(RTRIM(v.value)))));
        DECLARE @gone NVARCHAR(200) = NULL;
        SELECT TOP (1) @gone = w.name
        FROM #parts pt JOIN dbo.warehouse w ON w.warehouse_id = pt.warehouse_id
        WHERE NOT EXISTS (SELECT 1 FROM #want x WHERE x.warehouse_id = pt.warehouse_id)
          AND EXISTS (SELECT 1 FROM dbo.fn_sellable_lots() s
                      WHERE s.warehouse_id = pt.warehouse_id AND s.product_id = @product AND s.uom_code = @uom
                        AND s.pcs_per_unit = @pcs AND s.sellable_qty < pt.qty);
        IF @gone IS NOT NULL
        BEGIN
            DECLARE @gone_msg NVARCHAR(400) = N'Not enough stock now at ' + @gone + N'. Nothing was booked.';
            THROW 50714, @gone_msg, 1;
        END
        IF (SELECT COUNT(*) FROM #want) <> (SELECT COUNT(*) FROM #parts)
            THROW 50713, 'Prices or the allowed area changed since the suggestion. Ask for a new quote.', 1;
    END

    IF EXISTS (SELECT 1 FROM #want WHERE unit_price < floor_price)
        THROW 50616, 'A selling price is below the floor.', 1;
    IF @mode = 'own_rate' AND EXISTS (SELECT 1 FROM #want WHERE delivery_rs IS NULL)
        THROW 50628, 'delivery_rate_per_km or delivery_min_charge_rs is not set in dbo.policy_rule.', 1;

    DECLARE @order_id INT, @now DATETIME2 = SYSUTCDATETIME(), @short NVARCHAR(200);
    BEGIN TRANSACTION;
        -- Same yes sent twice at once: the second waits here, then finds the first order.
        SELECT @existing = order_id FROM dbo.sales_order WITH (UPDLOCK, HOLDLOCK) WHERE request_key = @request_key;
        IF @existing IS NOT NULL
        BEGIN
            COMMIT TRANSACTION;
            SELECT @existing AS order_id, CAST(1 AS BIT) AS already_booked;
            RETURN;
        END
        IF EXISTS (SELECT 1 FROM dbo.sales_order WITH (UPDLOCK, HOLDLOCK) WHERE quote_id = @quote_id)
            THROW 50712, 'This quote has already been booked.', 1;

        -- Lock the lots, then re-check sellable stock. Two officers can't both get the same units.
        DECLARE @locked INT = (SELECT COUNT(*) FROM dbo.stock_lot WITH (UPDLOCK, HOLDLOCK)
                               WHERE lot_id IN (SELECT lot_id FROM #want));
        SELECT TOP (1) @short = w.name
        FROM #want x
        JOIN dbo.fn_sellable_lots() s ON s.lot_id = x.lot_id
        JOIN dbo.warehouse w ON w.warehouse_id = x.warehouse_id
        WHERE s.sellable_qty < x.qty;
        IF @short IS NOT NULL OR @locked <> (SELECT COUNT(*) FROM #want)
        BEGIN
            DECLARE @msg NVARCHAR(400) = N'Not enough stock now at ' + ISNULL(@short, N'a warehouse') + N'. Nothing was booked.';
            THROW 50714, @msg, 1;
        END

        INSERT dbo.sales_order (user_id, request_key, status, quote_id, home_warehouse_id, order_type, goods_total,
                                hold_until, is_test, created_at, updated_at, delivery_total)
        VALUES (@user_id, @request_key, 'pending_approval', @quote_id, @home, @type,
                (SELECT SUM(unit_price * qty) FROM #want), DATEADD(HOUR, @hold, @now), 0, @now, @now,
                CASE WHEN @mode = 'own_rate' THEN (SELECT SUM(delivery_rs) FROM #want) END);
        SET @order_id = SCOPE_IDENTITY();
        UPDATE dbo.sales_order SET invoice_no = 'PF-' + RIGHT('000000' + CAST(@order_id AS VARCHAR(10)), 6)
        WHERE order_id = @order_id;

        INSERT dbo.order_item (order_id, product_id, uom_code, qty, unit_price, part_no, warehouse_id, lot_id,
                               pcs_per_unit, floor_price, line_total, status, delivery_rs)
        SELECT @order_id, @product, @uom, qty, unit_price, part_no, warehouse_id, lot_id, @pcs,
               CAST(floor_price AS DECIMAL(18,6)), unit_price * qty, 'reserved', delivery_rs
        FROM #want;

        INSERT dbo.order_allocation (order_item_id, lot_id, qty)
        SELECT i.order_item_id, i.lot_id, i.qty FROM dbo.order_item i WHERE i.order_id = @order_id;

        UPDATE l SET reserved_qty = l.reserved_qty + x.qty
        FROM dbo.stock_lot l JOIN #want x ON x.lot_id = l.lot_id;

        INSERT dbo.stock_movement (lot_id, movement_type, qty, loose_pcs, order_id)
        SELECT lot_id, 'reserve', qty, 0, @order_id FROM #want;

        INSERT dbo.approval (order_id, warehouse_id, decision)
        SELECT @order_id, warehouse_id, 'pending' FROM #want;
    COMMIT TRANSACTION;
    SELECT @order_id AS order_id, CAST(0 AS BIT) AS already_booked;
END
GO

CREATE OR ALTER PROCEDURE app.usp_order_get @order_id INT, @user_id INT AS
BEGIN
    SET NOCOUNT ON;
    EXEC dbo.usp_order_expire_due_internal;
    IF NOT EXISTS (SELECT 1 FROM dbo.sales_order o WHERE o.order_id = @order_id AND
                   (o.user_id = @user_id OR EXISTS (
                        SELECT 1 FROM dbo.order_item i JOIN dbo.warehouse w ON w.warehouse_id = i.warehouse_id
                        WHERE i.order_id = o.order_id AND w.incharge_user_id = @user_id)))
    BEGIN
        SELECT TOP (0) CAST(NULL AS INT) AS order_id;
        SELECT TOP (0) CAST(NULL AS INT) AS part_no;
        RETURN;
    END
    SELECT o.order_id, o.invoice_no, o.status, o.order_type, o.created_at, o.updated_at, o.hold_until,
           o.goods_total, o.delivery_total, o.closed_reason, o.quote_id,
           u.name AS officer, u.phone AS officer_phone, hw.name AS home_warehouse, hw.district AS home_district,
           hw.state AS home_state, p.sku_code, p.name AS product, i.uom_code, i.pcs_per_unit,
           (SELECT SUM(qty) FROM dbo.order_item WHERE order_id = o.order_id) AS qty
    FROM dbo.sales_order o
    JOIN dbo.app_user u ON u.user_id = o.user_id
    JOIN dbo.warehouse hw ON hw.warehouse_id = o.home_warehouse_id
    CROSS APPLY (SELECT TOP (1) * FROM dbo.order_item WHERE order_id = o.order_id ORDER BY part_no) i
    JOIN dbo.product p ON p.product_id = i.product_id
    WHERE o.order_id = @order_id;

    SELECT i.part_no, i.warehouse_id, w.name AS warehouse, w.district, w.state, i.qty, i.unit_price, i.line_total, i.delivery_rs,
           i.status AS part_status, a.decision, a.reason, a.decided_at, m.name AS manager, w.incharge_name,
           i.dispatched_at, i.delivered_at
    FROM dbo.order_item i
    JOIN dbo.warehouse w ON w.warehouse_id = i.warehouse_id
    LEFT JOIN dbo.approval a ON a.order_id = i.order_id AND a.warehouse_id = i.warehouse_id
    LEFT JOIN dbo.app_user m ON m.user_id = w.incharge_user_id
    WHERE i.order_id = @order_id
    ORDER BY i.part_no;
END
GO

CREATE OR ALTER PROCEDURE app.usp_order_list @user_id INT AS
BEGIN
    SET NOCOUNT ON;
    EXEC dbo.usp_order_expire_due_internal;
    SELECT TOP (5) o.order_id, o.invoice_no, o.status, o.order_type, o.goods_total, o.delivery_total, o.created_at, o.hold_until,
           p.name AS product, (SELECT SUM(qty) FROM dbo.order_item WHERE order_id = o.order_id) AS qty,
           (SELECT TOP (1) uom_code FROM dbo.order_item WHERE order_id = o.order_id) AS uom_code
    FROM dbo.sales_order o
    CROSS APPLY (SELECT TOP (1) product_id FROM dbo.order_item WHERE order_id = o.order_id) i
    JOIN dbo.product p ON p.product_id = i.product_id
    WHERE o.user_id = @user_id
    ORDER BY o.order_id DESC;
END
GO

CREATE OR ALTER PROCEDURE app.usp_order_history @user_id INT, @top INT = 50 AS
BEGIN
    SET NOCOUNT ON;
    EXEC dbo.usp_order_expire_due_internal;
    SELECT TOP (CASE WHEN @top BETWEEN 1 AND 200 THEN @top ELSE 50 END)
           o.order_id, o.invoice_no, o.status, o.order_type, o.goods_total, o.delivery_total, o.created_at, o.updated_at,
           o.hold_until, o.closed_reason, p.sku_code, p.name AS product, i.uom_code, i.pcs_per_unit,
           (SELECT SUM(qty) FROM dbo.order_item WHERE order_id = o.order_id) AS qty,
           (SELECT COUNT(*) FROM dbo.order_item WHERE order_id = o.order_id) AS parts,
           (SELECT STRING_AGG(w.name, ', ') WITHIN GROUP (ORDER BY x.part_no)
            FROM dbo.order_item x JOIN dbo.warehouse w ON w.warehouse_id = x.warehouse_id
            WHERE x.order_id = o.order_id) AS warehouses,
           CAST(CASE WHEN o.status IN ('pending_approval', 'ready_for_delivery')
                     AND NOT EXISTS (SELECT 1 FROM dbo.order_item WHERE order_id = o.order_id
                                     AND status IN ('dispatched', 'delivered')) THEN 1 ELSE 0 END AS BIT) AS can_cancel
    FROM dbo.sales_order o
    CROSS APPLY (SELECT TOP (1) product_id, uom_code, pcs_per_unit FROM dbo.order_item
                 WHERE order_id = o.order_id ORDER BY part_no) i
    JOIN dbo.product p ON p.product_id = i.product_id
    WHERE o.user_id = @user_id
    ORDER BY o.order_id DESC;
END
GO

CREATE OR ALTER PROCEDURE app.usp_manager_orders @manager_id INT AS
BEGIN
    SET NOCOUNT ON;
    EXEC dbo.usp_order_expire_due_internal;
    SELECT o.order_id, o.invoice_no, o.status, o.order_type, o.created_at, o.hold_until, o.closed_reason,
           u.name AS officer, hw.name AS home_warehouse, p.sku_code, p.name AS product, i.uom_code, i.pcs_per_unit,
           i.part_no, w.warehouse_id, w.name AS warehouse, i.qty, i.unit_price, i.line_total, i.delivery_rs, o.delivery_total, i.status AS part_status,
           a.decision, a.reason, a.decided_at,
           (SELECT COUNT(*) FROM dbo.order_item WHERE order_id = o.order_id) AS parts
    FROM dbo.order_item i
    JOIN dbo.warehouse w ON w.warehouse_id = i.warehouse_id AND w.incharge_user_id = @manager_id
    JOIN dbo.sales_order o ON o.order_id = i.order_id
    JOIN dbo.app_user u ON u.user_id = o.user_id
    JOIN dbo.warehouse hw ON hw.warehouse_id = o.home_warehouse_id
    JOIN dbo.product p ON p.product_id = i.product_id
    LEFT JOIN dbo.approval a ON a.order_id = o.order_id AND a.warehouse_id = i.warehouse_id
    WHERE o.status IN ('pending_approval', 'ready_for_delivery', 'dispatched')
       OR o.updated_at >= DATEADD(DAY, -30, SYSUTCDATETIME())
    ORDER BY CASE o.status WHEN 'pending_approval' THEN 0 WHEN 'ready_for_delivery' THEN 1
                           WHEN 'dispatched' THEN 2 ELSE 3 END, o.order_id DESC;
END
GO

CREATE OR ALTER PROCEDURE app.usp_head_office_orders @user_id INT, @warehouse_id INT = NULL AS
BEGIN
    SET NOCOUNT ON;
    IF NOT EXISTS (SELECT 1 FROM dbo.app_user WHERE user_id = @user_id AND role = 'head_office' AND is_active = 1)
        THROW 50801, 'Head office only.', 1;
    EXEC dbo.usp_order_expire_due_internal;
    SELECT TOP (300)
           o.order_id, o.invoice_no, o.status, o.order_type, o.goods_total, o.delivery_total, o.created_at, o.updated_at,
           o.closed_reason, u.name AS officer, hw.name AS deliver_to, p.sku_code, p.name AS product,
           i.uom_code, i.pcs_per_unit,
           (SELECT SUM(qty) FROM dbo.order_item WHERE order_id = o.order_id) AS qty,
           (SELECT COUNT(*) FROM dbo.order_item WHERE order_id = o.order_id) AS parts,
           (SELECT STRING_AGG(w.name, ', ') WITHIN GROUP (ORDER BY x.part_no)
            FROM dbo.order_item x JOIN dbo.warehouse w ON w.warehouse_id = x.warehouse_id
            WHERE x.order_id = o.order_id) AS warehouses,
           (SELECT COUNT(*) FROM dbo.approval a WHERE a.order_id = o.order_id AND a.decision = 'pending') AS approvals_waiting
    FROM dbo.sales_order o
    CROSS APPLY (SELECT TOP (1) product_id, uom_code, pcs_per_unit FROM dbo.order_item
                 WHERE order_id = o.order_id ORDER BY part_no) i
    JOIN dbo.product p ON p.product_id = i.product_id
    JOIN dbo.app_user u ON u.user_id = o.user_id
    JOIN dbo.warehouse hw ON hw.warehouse_id = o.home_warehouse_id
    WHERE (o.status IN ('pending_approval', 'ready_for_delivery', 'dispatched')
           OR o.updated_at >= DATEADD(DAY, -30, SYSUTCDATETIME()))
      AND (@warehouse_id IS NULL OR o.home_warehouse_id = @warehouse_id
           OR EXISTS (SELECT 1 FROM dbo.order_item x WHERE x.order_id = o.order_id AND x.warehouse_id = @warehouse_id))
    ORDER BY o.order_id DESC;
END
