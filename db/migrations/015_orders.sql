-- Orders: book a quoted option (or the split suggestion) after an explicit yes, hold the stock,
-- manager approval per supplying warehouse, dispatch and delivery.
--
-- Extends the empty order tables from schema.sql (sales_order, order_item, order_allocation,
-- approval) instead of replacing them.
--   * Status: pending_approval -> ready_for_delivery (every supplying warehouse approved)
--     -> dispatched (every part dispatched) -> delivered. Closed: cancelled, rejected, expired.
--   * Booking re-checks quote expiry, price (never below the floor) and sellable stock under
--     UPDLOCK/HOLDLOCK on the lots, then reserves every part in one transaction or none.
--   * request_key makes a repeated yes return the same order; one order per quote.
--   * Reject, cancel (before dispatch) or no decision within order_hold_hours releases the stock.
--   * Dispatch lowers on_hand_qty and reserved_qty together, so sellable stock is unchanged by it.
--   * TEST manager logins: one per warehouse, named from warehouse.incharge_name, linked by
--     warehouse.incharge_user_id. PINs are set with db/set_manager_pin.py.
--   * No floor price is returned by any procedure here.
-- Backup before this migration: backups/inventory_pre015_*.bak (db/backup.py).

INSERT dbo.policy_rule (rule_key, rule_value, value_type, is_required, description, updated_by) VALUES
    ('order_hold_hours', N'24', 'integer', 1,
     N'Hours booked stock is held waiting for manager approval; then it is released.', N'migration 015');
INSERT dbo.policy_rule_history (rule_key, old_value, new_value, changed_by, reason)
VALUES ('order_hold_hours', NULL, N'24', N'migration 015', N'initial setting');
GO

-- ---- sales_order --------------------------------------------------------------------------
DECLARE @ck SYSNAME = (SELECT name FROM sys.check_constraints
                       WHERE parent_object_id = OBJECT_ID('dbo.sales_order') AND definition LIKE '%pending_approval%');
EXEC (N'ALTER TABLE dbo.sales_order DROP CONSTRAINT ' + @ck);
GO
ALTER TABLE dbo.sales_order ADD
    quote_id          INT NULL CONSTRAINT fk_sales_order_quote REFERENCES dbo.quote,
    home_warehouse_id INT NULL CONSTRAINT fk_sales_order_home REFERENCES dbo.warehouse,
    order_type        VARCHAR(10) NULL CONSTRAINT ck_sales_order_type CHECK (order_type IN ('single', 'split')),
    goods_total       DECIMAL(18,2) NULL,
    hold_until        DATETIME2 NULL,
    invoice_no        VARCHAR(20) NULL,
    is_test           BIT NOT NULL CONSTRAINT df_sales_order_test DEFAULT 0,
    closed_reason     NVARCHAR(200) NULL,
    updated_at        DATETIME2 NOT NULL CONSTRAINT df_sales_order_updated DEFAULT SYSUTCDATETIME();
GO
ALTER TABLE dbo.sales_order ADD CONSTRAINT ck_sales_order_status CHECK (status IN
    ('pending_approval', 'ready_for_delivery', 'dispatched', 'delivered', 'cancelled', 'rejected', 'expired'));
CREATE UNIQUE INDEX uq_sales_order_quote ON dbo.sales_order (quote_id) WHERE quote_id IS NOT NULL;
CREATE INDEX ix_sales_order_status ON dbo.sales_order (status, hold_until);
CREATE INDEX ix_sales_order_user ON dbo.sales_order (user_id, order_id);
GO

-- ---- order_item: one line per supplying warehouse ---------------------------------------
ALTER TABLE dbo.order_item ADD
    part_no      TINYINT NULL,
    warehouse_id INT NULL CONSTRAINT fk_order_item_warehouse REFERENCES dbo.warehouse,
    lot_id       INT NULL CONSTRAINT fk_order_item_lot REFERENCES dbo.stock_lot,
    pcs_per_unit DECIMAL(18,3) NULL,
    floor_price  DECIMAL(18,6) NULL,            -- kept for the check below; never returned
    line_total   DECIMAL(18,2) NULL,
    status       VARCHAR(12) NULL CONSTRAINT ck_order_item_status
                 CHECK (status IN ('reserved', 'dispatched', 'delivered', 'released')),
    dispatched_at DATETIME2 NULL,
    delivered_at  DATETIME2 NULL,
    released_at   DATETIME2 NULL;
GO
ALTER TABLE dbo.order_item ADD
    CONSTRAINT ck_order_item_not_below_floor CHECK (floor_price IS NULL OR unit_price >= floor_price),
    CONSTRAINT ck_order_item_whole CHECK (qty = ROUND(qty, 0)),
    CONSTRAINT ck_order_item_total CHECK (line_total IS NULL OR line_total = unit_price * qty);
CREATE UNIQUE INDEX uq_order_item_part ON dbo.order_item (order_id, warehouse_id) WHERE warehouse_id IS NOT NULL;
GO

-- ---- approval: one per supplying warehouse -----------------------------------------------
ALTER TABLE dbo.approval ADD
    warehouse_id INT NULL CONSTRAINT fk_approval_warehouse REFERENCES dbo.warehouse,
    reason       NVARCHAR(300) NULL,
    created_at   DATETIME2 NOT NULL CONSTRAINT df_approval_created DEFAULT SYSUTCDATETIME();
GO
CREATE UNIQUE INDEX uq_approval_order_warehouse ON dbo.approval (order_id, warehouse_id) WHERE warehouse_id IS NOT NULL;
GO

ALTER TABLE dbo.stock_movement ADD order_id INT NULL CONSTRAINT fk_stock_movement_order REFERENCES dbo.sales_order;
GO

-- ---- TEST manager logins, one per warehouse ------------------------------------------------
-- Phone +9150000NNNNN (NNNNN = warehouse id); sign in with 50000NNNNN. No PIN yet.
INSERT dbo.app_user (name, phone, role, home_warehouse_id, is_test)
SELECT LEFT(N'TEST Manager ' + ISNULL(NULLIF(LTRIM(RTRIM(w.incharge_name)), N''), N'(no in-charge name)')
            + N' (' + w.name + N')', 150),
       '+9150000' + RIGHT('00000' + CAST(w.warehouse_id AS VARCHAR(10)), 5),
       'warehouse_manager', w.warehouse_id, 1
FROM dbo.warehouse w
WHERE w.is_active = 1 AND w.incharge_user_id IS NULL;

UPDATE w SET incharge_user_id = u.user_id
FROM dbo.warehouse w
JOIN dbo.app_user u ON u.phone = '+9150000' + RIGHT('00000' + CAST(w.warehouse_id AS VARCHAR(10)), 5)
                   AND u.role = 'warehouse_manager'
WHERE w.incharge_user_id IS NULL;
GO

-- ---- internal: close one order and release whatever it still holds -------------------------
-- Caller holds the transaction. @status: cancelled | rejected | expired.
CREATE PROCEDURE dbo.usp_order_close @order_id INT, @status VARCHAR(20), @reason NVARCHAR(200)
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;
    IF @status NOT IN ('cancelled', 'rejected', 'expired')
        THROW 50730, 'Unknown closing status.', 1;
    DECLARE @now DATETIME2 = SYSUTCDATETIME();

    SELECT i.lot_id, SUM(i.qty) AS qty
    INTO #rel
    FROM dbo.order_item i WITH (UPDLOCK)
    WHERE i.order_id = @order_id AND i.status = 'reserved'
    GROUP BY i.lot_id;

    UPDATE l SET reserved_qty = l.reserved_qty - r.qty
    FROM dbo.stock_lot l WITH (UPDLOCK, HOLDLOCK) JOIN #rel r ON r.lot_id = l.lot_id;

    INSERT dbo.stock_movement (lot_id, movement_type, qty, loose_pcs, order_id)
    SELECT lot_id, 'release', qty, 0, @order_id FROM #rel;

    UPDATE dbo.order_item SET status = 'released', released_at = @now
    WHERE order_id = @order_id AND status = 'reserved';

    UPDATE dbo.sales_order SET status = @status, closed_reason = @reason, updated_at = @now
    WHERE order_id = @order_id;
END
GO

-- Release every order still waiting for approval past its hold time. Runs before every order
-- action, so held stock comes back even without a scheduler. Also: db/orders_release_due.py.
CREATE PROCEDURE dbo.usp_order_expire_due_internal @n INT = NULL OUTPUT AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;
    DECLARE @id INT;
    SET @n = 0;
    WHILE 1 = 1
    BEGIN
        BEGIN TRANSACTION;
            SET @id = NULL;
            SELECT TOP (1) @id = order_id FROM dbo.sales_order WITH (UPDLOCK, READPAST)
            WHERE status = 'pending_approval' AND hold_until <= SYSUTCDATETIME()
            ORDER BY order_id;
            IF @id IS NOT NULL
                EXEC dbo.usp_order_close @id, 'expired', N'No manager decision within the hold time.';
        COMMIT TRANSACTION;
        IF @id IS NULL BREAK;
        SET @n += 1;
    END
END
GO

CREATE PROCEDURE app.usp_order_expire_due AS
BEGIN
    SET NOCOUNT ON;
    DECLARE @n INT;
    EXEC dbo.usp_order_expire_due_internal @n OUTPUT;
    SELECT @n AS expired_orders;
END
GO

-- ---- book --------------------------------------------------------------------------------
-- @option_no: one option of a 'quoted' quote. @parts: the split suggestion as JSON
-- [{"warehouse_id":..,"qty":..,"unit_price":..}] for a no_single_warehouse / outside_policy quote.
-- Returns order_id and already_booked (1 when this request_key was booked before).
CREATE PROCEDURE app.usp_order_place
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
            @qty DECIMAL(18,3), @home INT;
    SELECT @status = status, @expires = expires_at, @product = product_id, @uom = uom_code, @pcs = pcs_per_unit,
           @qty = requested_qty, @home = home_warehouse_id
    FROM dbo.quote WHERE quote_id = @quote_id AND user_id = @user_id AND delivery_mode = 'not_set';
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
                        floor_price DECIMAL(28,10) NOT NULL);
    DECLARE @type VARCHAR(10);

    IF @option_no IS NOT NULL
    BEGIN
        IF @status <> 'quoted' THROW 50718, 'This quote has no options to book.', 1;
        SET @type = 'single';
        INSERT #want
        SELECT 1, l.warehouse_id, l.lot_id, l.qty, l.unit_price, p.floor_price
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
               pt.warehouse_id, p.lot_id, pt.qty, p.unit_price, p.floor_price
        FROM #parts pt
        JOIN dbo.fn_priced_lots(@product, @uom, @pcs, @today) p ON p.warehouse_id = pt.warehouse_id
        WHERE p.unit_price = pt.unit_price AND p.floor_price IS NOT NULL
          AND (pt.warehouse_id = @home
               OR (dbo.fn_distance_km(@hlat, @hlon, p.latitude, p.longitude) <= @max_km
                   AND p.state IN (SELECT sc.state_name FROM dbo.state_code sc
                                   JOIN STRING_SPLIT(@states, N',') v ON sc.state_code = LTRIM(RTRIM(v.value)))));
        IF (SELECT COUNT(*) FROM #want) <> (SELECT COUNT(*) FROM #parts)
            THROW 50713, 'Prices or the allowed area changed since the suggestion. Ask for a new quote.', 1;
    END

    IF EXISTS (SELECT 1 FROM #want WHERE unit_price < floor_price)
        THROW 50616, 'A selling price is below the floor.', 1;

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
                                hold_until, is_test, created_at, updated_at)
        VALUES (@user_id, @request_key, 'pending_approval', @quote_id, @home, @type,
                (SELECT SUM(unit_price * qty) FROM #want), DATEADD(HOUR, @hold, @now), 0, @now, @now);
        SET @order_id = SCOPE_IDENTITY();
        UPDATE dbo.sales_order SET invoice_no = 'PF-' + RIGHT('000000' + CAST(@order_id AS VARCHAR(10)), 6)
        WHERE order_id = @order_id;

        INSERT dbo.order_item (order_id, product_id, uom_code, qty, unit_price, part_no, warehouse_id, lot_id,
                               pcs_per_unit, floor_price, line_total, status)
        SELECT @order_id, @product, @uom, qty, unit_price, part_no, warehouse_id, lot_id, @pcs,
               CAST(floor_price AS DECIMAL(18,6)), unit_price * qty, 'reserved'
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

-- ---- read --------------------------------------------------------------------------------
-- An order, for its officer or for the manager of one of its supplying warehouses. No floor price.
CREATE PROCEDURE app.usp_order_get @order_id INT, @user_id INT AS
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
           o.goods_total, o.closed_reason, o.quote_id,
           u.name AS officer, u.phone AS officer_phone, hw.name AS home_warehouse, hw.district AS home_district,
           hw.state AS home_state, p.sku_code, p.name AS product, i.uom_code, i.pcs_per_unit,
           (SELECT SUM(qty) FROM dbo.order_item WHERE order_id = o.order_id) AS qty
    FROM dbo.sales_order o
    JOIN dbo.app_user u ON u.user_id = o.user_id
    JOIN dbo.warehouse hw ON hw.warehouse_id = o.home_warehouse_id
    CROSS APPLY (SELECT TOP (1) * FROM dbo.order_item WHERE order_id = o.order_id ORDER BY part_no) i
    JOIN dbo.product p ON p.product_id = i.product_id
    WHERE o.order_id = @order_id;

    SELECT i.part_no, i.warehouse_id, w.name AS warehouse, w.district, w.state, i.qty, i.unit_price, i.line_total,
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

CREATE PROCEDURE app.usp_order_list @user_id INT AS
BEGIN
    SET NOCOUNT ON;
    EXEC dbo.usp_order_expire_due_internal;
    SELECT TOP (5) o.order_id, o.invoice_no, o.status, o.order_type, o.goods_total, o.created_at, o.hold_until,
           p.name AS product, (SELECT SUM(qty) FROM dbo.order_item WHERE order_id = o.order_id) AS qty,
           (SELECT TOP (1) uom_code FROM dbo.order_item WHERE order_id = o.order_id) AS uom_code
    FROM dbo.sales_order o
    CROSS APPLY (SELECT TOP (1) product_id FROM dbo.order_item WHERE order_id = o.order_id) i
    JOIN dbo.product p ON p.product_id = i.product_id
    WHERE o.user_id = @user_id
    ORDER BY o.order_id DESC;
END
GO

-- ---- officer: cancel before dispatch -------------------------------------------------------
CREATE PROCEDURE app.usp_order_cancel @user_id INT, @order_id INT AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;
    EXEC dbo.usp_order_expire_due_internal;
    BEGIN TRANSACTION;
        DECLARE @status VARCHAR(30);
        SELECT @status = status FROM dbo.sales_order WITH (UPDLOCK, HOLDLOCK)
        WHERE order_id = @order_id AND user_id = @user_id;
        IF @status IS NULL
            THROW 50720, 'Order not found.', 1;
        IF @status NOT IN ('pending_approval', 'ready_for_delivery')
           OR EXISTS (SELECT 1 FROM dbo.order_item WHERE order_id = @order_id AND status IN ('dispatched', 'delivered'))
        BEGIN
            DECLARE @m NVARCHAR(200) = N'This order can''t be cancelled: it is ' + REPLACE(@status, '_', ' ') + N'.';
            THROW 50721, @m, 1;
        END
        EXEC dbo.usp_order_close @order_id, 'cancelled', N'Cancelled by the officer.';
    COMMIT TRANSACTION;
    SELECT @order_id AS order_id, 'cancelled' AS status;
END
GO

-- ---- manager -----------------------------------------------------------------------------
CREATE PROCEDURE app.usp_manager_orders @manager_id INT AS
BEGIN
    SET NOCOUNT ON;
    EXEC dbo.usp_order_expire_due_internal;
    SELECT o.order_id, o.invoice_no, o.status, o.order_type, o.created_at, o.hold_until, o.closed_reason,
           u.name AS officer, hw.name AS home_warehouse, p.sku_code, p.name AS product, i.uom_code, i.pcs_per_unit,
           i.part_no, w.warehouse_id, w.name AS warehouse, i.qty, i.unit_price, i.line_total, i.status AS part_status,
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

CREATE PROCEDURE app.usp_order_decide
    @manager_id INT, @order_id INT, @decision VARCHAR(10), @reason NVARCHAR(300) = NULL
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;
    IF @decision NOT IN ('approved', 'rejected')
        THROW 50740, 'Decision must be approved or rejected.', 1;
    EXEC dbo.usp_order_expire_due_internal;
    BEGIN TRANSACTION;
        DECLARE @status VARCHAR(30), @wh INT;
        SELECT @status = status FROM dbo.sales_order WITH (UPDLOCK, HOLDLOCK) WHERE order_id = @order_id;
        SELECT @wh = a.warehouse_id FROM dbo.approval a WITH (UPDLOCK)
        JOIN dbo.warehouse w ON w.warehouse_id = a.warehouse_id
        JOIN dbo.app_user m ON m.user_id = @manager_id AND m.role = 'warehouse_manager' AND m.is_active = 1
        WHERE a.order_id = @order_id AND w.incharge_user_id = @manager_id;
        IF @status IS NULL OR @wh IS NULL
            THROW 50741, 'No such order for your warehouse.', 1;
        IF @status <> 'pending_approval'
        BEGIN
            DECLARE @m NVARCHAR(200) = N'This order is ' + REPLACE(@status, '_', ' ') + N'; it can''t be decided now.';
            THROW 50742, @m, 1;
        END
        IF EXISTS (SELECT 1 FROM dbo.approval WHERE order_id = @order_id AND warehouse_id = @wh AND decision <> 'pending')
            THROW 50743, 'Your warehouse has already decided on this order.', 1;

        UPDATE dbo.approval SET decision = @decision, decided_by = @manager_id, decided_at = SYSUTCDATETIME(),
                                reason = @reason
        WHERE order_id = @order_id AND warehouse_id = @wh;

        IF @decision = 'rejected'
        BEGIN
            DECLARE @why NVARCHAR(200) = LEFT(N'Rejected by the manager of ' + (SELECT name FROM dbo.warehouse WHERE warehouse_id = @wh)
                                              + ISNULL(N': ' + @reason, N''), 200);
            EXEC dbo.usp_order_close @order_id, 'rejected', @why;
        END
        ELSE IF NOT EXISTS (SELECT 1 FROM dbo.approval WHERE order_id = @order_id AND decision <> 'approved')
            UPDATE dbo.sales_order SET status = 'ready_for_delivery', updated_at = SYSUTCDATETIME()
            WHERE order_id = @order_id;
    COMMIT TRANSACTION;
    SELECT order_id, status FROM dbo.sales_order WHERE order_id = @order_id;
END
GO

-- Dispatch this manager's part: stock leaves the warehouse (on hand and reserved both go down).
CREATE PROCEDURE app.usp_order_dispatch @manager_id INT, @order_id INT AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;
    BEGIN TRANSACTION;
        DECLARE @status VARCHAR(30), @item INT, @lot INT, @qty DECIMAL(18,3);
        SELECT @status = status FROM dbo.sales_order WITH (UPDLOCK, HOLDLOCK) WHERE order_id = @order_id;
        SELECT @item = i.order_item_id, @lot = i.lot_id, @qty = i.qty
        FROM dbo.order_item i WITH (UPDLOCK)
        JOIN dbo.warehouse w ON w.warehouse_id = i.warehouse_id AND w.incharge_user_id = @manager_id
        WHERE i.order_id = @order_id AND i.status = 'reserved';
        IF @status IS NULL
            THROW 50741, 'No such order for your warehouse.', 1;
        IF @status NOT IN ('ready_for_delivery', 'dispatched') OR @item IS NULL
            THROW 50744, 'Nothing to dispatch: the order must be approved by every supplying warehouse first.', 1;

        UPDATE dbo.stock_lot WITH (UPDLOCK, HOLDLOCK)
        SET on_hand_qty = on_hand_qty - @qty, reserved_qty = reserved_qty - @qty
        WHERE lot_id = @lot;
        INSERT dbo.stock_movement (lot_id, movement_type, qty, loose_pcs, order_id) VALUES (@lot, 'dispatch', @qty, 0, @order_id);
        UPDATE dbo.order_item SET status = 'dispatched', dispatched_at = SYSUTCDATETIME() WHERE order_item_id = @item;
        IF NOT EXISTS (SELECT 1 FROM dbo.order_item WHERE order_id = @order_id AND status = 'reserved')
            UPDATE dbo.sales_order SET status = 'dispatched', updated_at = SYSUTCDATETIME() WHERE order_id = @order_id;
    COMMIT TRANSACTION;
    SELECT order_id, status FROM dbo.sales_order WHERE order_id = @order_id;
END
GO

CREATE PROCEDURE app.usp_order_deliver @manager_id INT, @order_id INT AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;
    BEGIN TRANSACTION;
        DECLARE @status VARCHAR(30), @item INT;
        SELECT @status = status FROM dbo.sales_order WITH (UPDLOCK, HOLDLOCK) WHERE order_id = @order_id;
        SELECT @item = i.order_item_id FROM dbo.order_item i WITH (UPDLOCK)
        JOIN dbo.warehouse w ON w.warehouse_id = i.warehouse_id AND w.incharge_user_id = @manager_id
        WHERE i.order_id = @order_id AND i.status = 'dispatched';
        IF @status IS NULL OR @item IS NULL
            THROW 50745, 'Nothing dispatched from your warehouse to mark delivered.', 1;
        UPDATE dbo.order_item SET status = 'delivered', delivered_at = SYSUTCDATETIME() WHERE order_item_id = @item;
        IF NOT EXISTS (SELECT 1 FROM dbo.order_item WHERE order_id = @order_id AND status <> 'delivered')
            UPDATE dbo.sales_order SET status = 'delivered', updated_at = SYSUTCDATETIME() WHERE order_id = @order_id;
    COMMIT TRANSACTION;
    SELECT order_id, status FROM dbo.sales_order WHERE order_id = @order_id;
END
GO

DENY INSERT, UPDATE, DELETE ON dbo.sales_order TO app_executor;
DENY INSERT, UPDATE, DELETE ON dbo.order_item TO app_executor;
DENY INSERT, UPDATE, DELETE ON dbo.approval TO app_executor;
DENY INSERT, UPDATE, DELETE ON dbo.stock_lot TO app_executor;
