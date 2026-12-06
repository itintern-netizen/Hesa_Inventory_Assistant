-- 023: home-first plan. The app now quotes ONE plan: home alone when it covers the quantity, else all of home's
-- sellable stock plus the nearest allowed warehouse(s) (app.usp_split_goods, unchanged). That plan can be booked
-- from a quote whose status is 'quoted' (another single warehouse could have filled everything) as well as from
-- 'no_single_warehouse' / 'outside_policy'. A plan with one supplying warehouse is stored as order_type 'single'.
-- Everything else in usp_order_place is the migration 020 text: quote expiry, price = current price, floor check,
-- UPDLOCK/HOLDLOCK on the lots, all parts or none, request_key (a repeated yes returns the same order), one
-- order per quote. No change to quote, delivery rules or rates.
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
        IF @status NOT IN ('quoted', 'no_single_warehouse', 'outside_policy') OR @parts IS NULL OR ISJSON(@parts) <> 1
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
        IF (SELECT COUNT(*) FROM #parts) = 1 SET @type = 'single';   -- one supplying warehouse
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
GO
