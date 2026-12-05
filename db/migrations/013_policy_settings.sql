-- Policy settings for the agents (Procurement, Policy), editable without code or restart.
--
-- * dbo.policy_rule becomes one row per setting (key, value, type). The old per-product table was
--   empty and used nowhere (checked 2026-12-05); it is replaced. Backup before this migration:
--   backups/inventory_pre013_20261205T162756Z.bak.
-- * NULL value = not configured. Required settings can't be cleared. Values are validated and
--   every change is kept in dbo.policy_rule_history (by dbo.usp_policy_set and a trigger).
-- * Only admins change settings (db/policy.py, as sa, through dbo.usp_policy_set). The app login
--   reads them through app.usp_policy_get and cannot write them.
-- * dbo.state_code maps the state codes used in settings (and in warehouse names) to
--   dbo.warehouse.state.
-- * Goods-only quotes (delivery_mode 'not_set') now apply the settings: other warehouses must be in
--   an enabled state and within max_delivery_km (straight line) of home; home always counts.
--   New status 'outside_policy': the full quantity is held only outside those limits.
--   Quote validity comes from quote_valid_minutes for both modes. TEST-rate quotes are otherwise
--   unchanged.
-- * app.usp_split_goods suggests a split across the nearest warehouses within the limits.
--   It saves and reserves nothing, and returns no floor price.

DROP TABLE dbo.policy_rule;
GO

CREATE TABLE dbo.state_code (
    state_code VARCHAR(5)    NOT NULL CONSTRAINT pk_state_code PRIMARY KEY,
    state_name NVARCHAR(100) NOT NULL CONSTRAINT uq_state_code_name UNIQUE
);
INSERT dbo.state_code (state_code, state_name) VALUES
    ('AP', N'Andhra Pradesh'), ('GJ', N'Gujarat'), ('KA', N'Karnataka'), ('MP', N'Madhya Pradesh'),
    ('OD', N'Odisha'), ('TN', N'Tamil Nadu'), ('TG', N'Telangana');

IF EXISTS (SELECT 1 FROM dbo.warehouse w WHERE NOT EXISTS
           (SELECT 1 FROM dbo.state_code s WHERE s.state_name = w.state))
    THROW 50630, 'A warehouse state has no state code.', 1;

CREATE TABLE dbo.policy_rule (
    rule_key    VARCHAR(50)   NOT NULL CONSTRAINT pk_policy_rule PRIMARY KEY,
    rule_value  NVARCHAR(400) NULL,              -- NULL = not configured
    value_type  VARCHAR(20)   NOT NULL CONSTRAINT ck_policy_rule_type
                CHECK (value_type IN ('decimal', 'integer', 'state_list', 'boolean')),
    is_required BIT           NOT NULL,
    description NVARCHAR(400) NOT NULL,
    updated_at  DATETIME2     NOT NULL CONSTRAINT df_policy_rule_updated DEFAULT SYSUTCDATETIME(),
    updated_by  NVARCHAR(200) NOT NULL,
    CONSTRAINT ck_policy_rule_required CHECK (is_required = 0 OR rule_value IS NOT NULL)
);

CREATE TABLE dbo.policy_rule_history (
    history_id INT IDENTITY CONSTRAINT pk_policy_rule_history PRIMARY KEY,
    rule_key   VARCHAR(50)   NOT NULL CONSTRAINT fk_policy_history_rule REFERENCES dbo.policy_rule,
    old_value  NVARCHAR(400) NULL,
    new_value  NVARCHAR(400) NULL,
    changed_at DATETIME2     NOT NULL CONSTRAINT df_policy_history_at DEFAULT SYSUTCDATETIME(),
    changed_by NVARCHAR(200) NOT NULL,
    reason     NVARCHAR(400) NULL
);

INSERT dbo.policy_rule (rule_key, rule_value, value_type, is_required, description, updated_by) VALUES
    ('max_delivery_km', N'300', 'decimal', 1,
     N'Farthest other warehouse offered, straight-line km from the home warehouse. Home always counts.',
     N'migration 013'),
    ('enabled_states', N'GJ,MP', 'state_list', 1,
     N'States whose warehouses may be offered (codes from dbo.state_code). Home always counts.',
     N'migration 013'),
    ('quote_valid_minutes', N'15', 'integer', 1, N'Minutes a quote stays valid.', N'migration 013'),
    ('min_order_qty', NULL, 'integer', 0, N'Smallest order, in whole units of the chosen pack.', N'migration 013'),
    ('approval_limit_rs', NULL, 'decimal', 0,
     N'Goods total in rupees above which manager approval is needed.', N'migration 013'),
    ('delivery_time_days', NULL, 'integer', 0, N'Promised delivery time in days.', N'migration 013'),
    ('allow_interstate_transfer', NULL, 'boolean', 0,
     N'Whether stock may come from a warehouse in another state (true/false).', N'migration 013');

INSERT dbo.policy_rule_history (rule_key, old_value, new_value, changed_by, reason)
SELECT rule_key, NULL, rule_value, N'migration 013', N'initial setting' FROM dbo.policy_rule;
GO

-- Every change to a setting is recorded, also one made outside dbo.usp_policy_set.
CREATE TRIGGER dbo.tr_policy_rule_history ON dbo.policy_rule AFTER UPDATE AS
BEGIN
    SET NOCOUNT ON;
    INSERT dbo.policy_rule_history (rule_key, old_value, new_value, changed_by, reason)
    SELECT i.rule_key, d.rule_value, i.rule_value,
           ISNULL(CAST(SESSION_CONTEXT(N'policy_changed_by') AS NVARCHAR(200)), SUSER_SNAME()),
           CAST(SESSION_CONTEXT(N'policy_reason') AS NVARCHAR(400))
    FROM inserted i JOIN deleted d ON d.rule_key = i.rule_key
    WHERE ISNULL(i.rule_value, N'<null>') <> ISNULL(d.rule_value, N'<null>');
END
GO

CREATE TRIGGER dbo.tr_policy_rule_no_delete ON dbo.policy_rule INSTEAD OF DELETE AS
BEGIN
    THROW 50629, 'Policy settings are not deleted; clear an optional one with db/policy.py set KEY --unset.', 1;
END
GO

CREATE FUNCTION dbo.fn_policy_value (@rule_key VARCHAR(50))
RETURNS NVARCHAR(400)
AS
BEGIN
    RETURN (SELECT rule_value FROM dbo.policy_rule WHERE rule_key = @rule_key);
END
GO

-- Validate and change one setting. @value NULL clears it (optional settings only).
-- Admin only: the app login cannot run dbo procedures.
CREATE PROCEDURE dbo.usp_policy_set
    @rule_key VARCHAR(50), @value NVARCHAR(400), @changed_by NVARCHAR(200), @reason NVARCHAR(400) = NULL
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;
    DECLARE @type VARCHAR(20), @required BIT, @old NVARCHAR(400);
    SELECT @type = value_type, @required = is_required, @old = rule_value
    FROM dbo.policy_rule WHERE rule_key = @rule_key;
    IF @type IS NULL
        THROW 50620, 'Unknown setting.', 1;
    IF @changed_by IS NULL OR LTRIM(RTRIM(@changed_by)) = N''
        THROW 50621, 'Say who is making the change.', 1;

    DECLARE @v NVARCHAR(400) = NULLIF(LTRIM(RTRIM(@value)), N'');
    IF @v IS NULL AND @required = 1
        THROW 50622, 'This setting is required and cannot be cleared.', 1;

    IF @v IS NOT NULL AND @type = 'integer'
    BEGIN
        DECLARE @i INT = TRY_CAST(@v AS INT);
        IF @i IS NULL OR @v LIKE N'%[^0-9]%' OR @i <= 0
            THROW 50623, 'Expected a whole number above zero.', 1;
        IF @rule_key = 'quote_valid_minutes' AND @i > 1440
            THROW 50624, 'quote_valid_minutes must be at most 1440 (one day).', 1;
        IF @rule_key = 'delivery_time_days' AND @i > 365
            THROW 50624, 'delivery_time_days must be at most 365.', 1;
        SET @v = CAST(@i AS NVARCHAR(20));
    END
    IF @v IS NOT NULL AND @type = 'decimal'
    BEGIN
        DECLARE @d DECIMAL(18,2) = TRY_CAST(@v AS DECIMAL(18,2));
        IF @d IS NULL OR @v LIKE N'%[^0-9.]%' OR TRY_CAST(@v AS DECIMAL(38,10)) <> @d
            THROW 50625, 'Expected a number with at most 2 decimals.', 1;
        IF @d <= 0
            THROW 50625, 'Expected a number above zero.', 1;
        IF @rule_key = 'max_delivery_km' AND @d > 5000
            THROW 50624, 'max_delivery_km must be at most 5000.', 1;
        SET @v = CASE WHEN @d = ROUND(@d, 0) THEN CAST(CAST(@d AS DECIMAL(18,0)) AS NVARCHAR(40))
                      ELSE CAST(@d AS NVARCHAR(40)) END;
    END
    IF @v IS NOT NULL AND @type = 'boolean'
    BEGIN
        SET @v = LOWER(@v);
        IF @v NOT IN (N'true', N'false')
            THROW 50626, 'Expected true or false.', 1;
    END
    IF @v IS NOT NULL AND @type = 'state_list'
    BEGIN
        DECLARE @codes TABLE (code NVARCHAR(400));
        INSERT @codes SELECT UPPER(LTRIM(RTRIM(value))) FROM STRING_SPLIT(@v, N',');
        IF EXISTS (SELECT 1 FROM @codes WHERE code = N'')
            THROW 50627, 'Empty state code in the list.', 1;
        IF EXISTS (SELECT 1 FROM @codes c WHERE NOT EXISTS
                   (SELECT 1 FROM dbo.state_code s WHERE s.state_code = c.code))
            THROW 50627, 'Unknown state code; use codes from dbo.state_code.', 1;
        IF EXISTS (SELECT code FROM @codes GROUP BY code HAVING COUNT(*) > 1)
            THROW 50627, 'A state code is listed twice.', 1;
        SET @v = (SELECT STRING_AGG(CAST(code AS NVARCHAR(MAX)), N',') WITHIN GROUP (ORDER BY code) FROM @codes);
    END

    IF ISNULL(@v, N'<null>') <> ISNULL(@old, N'<null>')
    BEGIN
        EXEC sp_set_session_context N'policy_changed_by', @changed_by;
        EXEC sp_set_session_context N'policy_reason', @reason;
        UPDATE dbo.policy_rule
        SET rule_value = @v, updated_at = SYSUTCDATETIME(), updated_by = @changed_by
        WHERE rule_key = @rule_key;
        EXEC sp_set_session_context N'policy_changed_by', NULL;
        EXEC sp_set_session_context N'policy_reason', NULL;
    END

    SELECT rule_key, @old AS old_value, rule_value AS new_value,
           CAST(CASE WHEN ISNULL(@v, N'<null>') <> ISNULL(@old, N'<null>') THEN 1 ELSE 0 END AS BIT) AS changed
    FROM dbo.policy_rule WHERE rule_key = @rule_key;
END
GO

-- Read-only view of the settings for the app (Policy agent). Read fresh on every request.
CREATE PROCEDURE app.usp_policy_get AS
BEGIN
    SET NOCOUNT ON;
    SELECT rule_key, rule_value, value_type, is_required, description, updated_at
    FROM dbo.policy_rule ORDER BY rule_key;
END
GO

DENY INSERT, UPDATE, DELETE ON dbo.policy_rule TO app_executor;
DENY INSERT, UPDATE, DELETE ON dbo.policy_rule_history TO app_executor;
GO

-- Sellable stock of one variant with its selling price (floor rounded up to the paisa, or a
-- higher current dbo.price), per lot. Same rules as migration 009-011; shared by the quote builder
-- and the split suggestion.
CREATE FUNCTION dbo.fn_priced_lots (@product_id INT, @uom_code NVARCHAR(20), @pcs_per_unit DECIMAL(18,3), @today DATE)
RETURNS TABLE
AS RETURN
SELECT s.lot_id, s.warehouse_id, s.sellable_qty, s.floor_price,
       CASE WHEN s.floor_price IS NULL THEN NULL
            WHEN pr.unit_price > s.floor_price THEN pr.unit_price
            ELSE CAST(CEILING(s.floor_price * 100) / 100 AS DECIMAL(18,2)) END AS unit_price,
       CASE WHEN s.floor_price IS NULL THEN NULL
            WHEN pr.unit_price > s.floor_price THEN 'price_table' ELSE 'floor' END AS price_source,
       CASE WHEN pr.unit_price > s.floor_price THEN pr.price_id END AS price_id,
       w.state, w.latitude, w.longitude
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
GO

ALTER TABLE dbo.quote DROP CONSTRAINT ck_quote_status;
ALTER TABLE dbo.quote ADD
    policy_max_km DECIMAL(9,2)  NULL,      -- settings applied to a goods-only quote
    policy_states NVARCHAR(400) NULL;
GO
ALTER TABLE dbo.quote ADD CONSTRAINT ck_quote_status CHECK (status IN
    ('quoted', 'no_single_warehouse', 'unavailable', 'needs_manual_price', 'outside_policy'));
GO

CREATE OR ALTER PROCEDURE dbo.usp_quote_build
    @user_id INT, @product_id INT, @uom_code NVARCHAR(20), @pcs_per_unit DECIMAL(18,3), @qty DECIMAL(18,3),
    @delivery_mode VARCHAR(20), @quote_id INT OUTPUT
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;

    IF @delivery_mode IS NULL OR @delivery_mode NOT IN ('test_rate', 'not_set')
        THROW 50613, 'Unknown delivery mode.', 1;
    IF @qty IS NULL OR @qty <= 0 OR @qty <> ROUND(@qty, 0)
        THROW 50601, 'Quantity must be a whole number of units above zero.', 1;
    IF @uom_code IS NULL OR @pcs_per_unit IS NULL
        THROW 50605, 'Unit and pack size are required.', 1;

    DECLARE @valid_minutes INT = TRY_CAST(dbo.fn_policy_value('quote_valid_minutes') AS INT);
    IF @valid_minutes IS NULL OR @valid_minutes <= 0
        THROW 50614, 'quote_valid_minutes is not set in dbo.policy_rule.', 1;

    -- Area limits apply to goods-only quotes only.
    DECLARE @policy BIT = CASE WHEN @delivery_mode = 'not_set' THEN 1 ELSE 0 END;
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
        price_id INT NULL, distance_km FLOAT NULL, in_policy BIT NOT NULL);
    INSERT #stock (lot_id, warehouse_id, sellable_qty, floor_price, unit_price, price_source, price_id,
                   distance_km, in_policy)
    SELECT x.lot_id, x.warehouse_id, x.sellable_qty, x.floor_price, x.unit_price, x.price_source, x.price_id,
           x.distance_km,
           CASE WHEN @policy = 0 OR x.warehouse_id = @home THEN 1
                WHEN x.distance_km IS NULL THEN 0
                WHEN x.distance_km <= @max_km
                     AND x.state IN (SELECT sc.state_name FROM dbo.state_code sc
                                     JOIN STRING_SPLIT(@states, N',') v ON sc.state_code = LTRIM(RTRIM(v.value)))
                THEN 1 ELSE 0 END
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
        rate_id INT NULL);

    DECLARE @home_ref_qty DECIMAL(18,3) = NULL, @home_ref_price DECIMAL(18,2) = NULL;
    IF @delivery_mode = 'not_set'
        SELECT @home_ref_qty = sellable_qty, @home_ref_price = unit_price
        FROM #stock WHERE warehouse_id = @home AND unit_price IS NOT NULL;

    IF EXISTS (SELECT 1 FROM #stock WHERE warehouse_id = @home AND sellable_qty >= @qty
                                      AND unit_price IS NOT NULL)
    BEGIN
        INSERT #pick
        SELECT lot_id, warehouse_id, floor_price, unit_price, price_source, price_id, 0, 0, 0, NULL
        FROM #stock WHERE warehouse_id = @home;
        IF @delivery_mode = 'not_set'
            INSERT #pick
            SELECT TOP (2) lot_id, warehouse_id, floor_price, unit_price, price_source, price_id,
                   distance_km, NULL, NULL, NULL
            FROM #stock
            WHERE warehouse_id <> @home AND sellable_qty >= @qty AND in_policy = 1
              AND unit_price IS NOT NULL AND distance_km IS NOT NULL
            ORDER BY distance_km, warehouse_id;
    END
    ELSE
        INSERT #pick
        SELECT TOP (2) lot_id, warehouse_id, floor_price, unit_price, price_source, price_id,
               distance_km,
               CASE WHEN @delivery_mode = 'test_rate' THEN distance_km * @road_factor END,
               CASE WHEN @delivery_mode = 'test_rate'
                    THEN CEILING(ROUND(@base + @per_km * distance_km * @road_factor, 6)) END,
               @rate_id
        FROM #stock
        WHERE warehouse_id <> @home AND sellable_qty >= @qty AND in_policy = 1
          AND unit_price IS NOT NULL AND distance_km IS NOT NULL
        ORDER BY distance_km, warehouse_id;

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
                          policy_max_km, policy_states)
        VALUES (@user_id, @home, @product_id, @uom_code, @pcs_per_unit, @qty,
                @status, @snapshot_date, @total, @short, @is_test, @now,
                DATEADD(MINUTE, @valid_minutes, @now), @delivery_mode, @home_ref_qty, @home_ref_price,
                @max_km, @states);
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

CREATE OR ALTER PROCEDURE app.usp_get_quote_goods @quote_id INT, @user_id INT AS
BEGIN
    SET NOCOUNT ON;
    SELECT q.quote_id, q.status, q.home_warehouse_id, hw.name AS home_warehouse,
           q.product_id, p.sku_code, p.name AS product, q.uom_code, q.pcs_per_unit, q.requested_qty,
           q.total_sellable_qty, q.short_qty, q.home_ref_qty, q.home_ref_unit_price,
           q.policy_max_km, q.policy_states,
           q.snapshot_date, q.created_at, q.expires_at,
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

-- Split suggestion when no single warehouse holds the full quantity: the nearest priced
-- warehouses within the area limits (home first, home always counts), each giving what it has,
-- until the quantity is covered. Nothing is saved or reserved. No floor price is returned.
CREATE PROCEDURE app.usp_split_goods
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
           ISNULL((SELECT SUM(qty) FROM #parts), 0) AS covered_qty,
           (SELECT COUNT(*) FROM #parts) AS parts,
           ISNULL((SELECT SUM(sellable_qty) FROM #s WHERE in_policy = 0), 0) AS outside_policy_qty,
           ISNULL((SELECT SUM(sellable_qty) FROM #s WHERE in_policy = 1 AND unit_price IS NULL), 0) AS unpriced_qty,
           @max_km AS policy_max_km, @states AS policy_states;

    SELECT pt.part_no, pt.warehouse_id, w.name AS warehouse, w.district, w.state,
           CAST(CASE WHEN pt.warehouse_id = @home THEN 1 ELSE 0 END AS BIT) AS is_home,
           CAST(ROUND(pt.distance_km, 2) AS DECIMAL(9,2)) AS distance_km,
           pt.qty, pt.unit_price, CAST(pt.unit_price * pt.qty AS DECIMAL(18,2)) AS goods_total
    FROM #parts pt JOIN dbo.warehouse w ON w.warehouse_id = pt.warehouse_id
    ORDER BY pt.part_no;
END
