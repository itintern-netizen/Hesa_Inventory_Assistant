-- Migration 021: stock transfers between our own warehouses, from real unmet demand only.
--
-- * Unmet demand is recorded whenever the officer's HOME warehouse can't fill the whole request
--   (dbo.usp_unmet_demand_record, called from dbo.usp_quote_build). One row per officer, warehouse,
--   pack and IST day: asking again the same day (chat or live call) updates that row and never lowers
--   it, so one request is counted once. Rows before 021 keep their meaning (short across all warehouses).
-- * The generated demand history (dbo.demand_history) is NOT used here.
-- * app.usp_transfer_run (background job every transfer_check_minutes, or head office "Check now"):
--   destination = warehouse with real unmet demand in the last transfer_demand_days and not enough
--   sellable stock; source = nearest warehouse(s) in the enabled states within max_delivery_km with
--   spare stock of the SAME pack. Spare = sellable (already net of reserved, hold, expired/damaged)
--   - its own unmet demand - transfer_keep_percent of its sellable - other open suggestions from it.
--   No transport cost. No duplicate while one is open for the same product, pack and destination.
--   Suggestions that no longer apply are cancelled.
-- * Flow: suggested -> approved (head office; may lower the qty; stock held at the source)
--   -> dispatched (source manager) -> received (destination manager; only then sellable there).
--   Reject (suggested) / cancel (approved) release any hold. Every stock change is in one
--   transaction with a stock_movement row (transfer_id); repeating an action changes nothing.
-- * Received stock goes into the destination's one lot for that pack (created if missing). Its floor
--   price is carried from the source lot (stock_lot.transfer_floor_price, the higher of the two when the
--   lot already has a report floor). The floor price never leaves the database.

-- ---------------------------------------------------------------- settings
INSERT dbo.policy_rule (rule_key, rule_value, value_type, is_required, description, updated_at, updated_by)
VALUES ('transfer_keep_percent', N'20', 'decimal', 1,
        N'Stock transfers: a source warehouse keeps this percent of its sellable stock of a pack (never offered for transfer).',
        SYSUTCDATETIME(), N'migration 021'),
       ('transfer_check_minutes', N'15', 'integer', 1,
        N'Stock transfers: minutes between automatic checks for transfer suggestions (read by the backend each cycle).',
        SYSUTCDATETIME(), N'migration 021'),
       ('transfer_demand_days', N'30', 'integer', 1,
        N'Stock transfers: unmet demand from the last this many days counts.',
        SYSUTCDATETIME(), N'migration 021');
GO

-- ---------------------------------------------------------------- unmet demand: one row per request
ALTER TABLE dbo.unmet_demand ADD
    request_day     DATE NULL,          -- IST day of the request (021+); NULL on older rows
    last_seen_at    DATETIME2 NULL,     -- last time the same request was asked again that day
    times_asked     INT NOT NULL CONSTRAINT df_unmet_demand_times DEFAULT 1,
    shortfall_basis VARCHAR(10) NULL    -- 'home' (021+: requested - home sellable); NULL = older rows
        CONSTRAINT ck_unmet_demand_basis CHECK (shortfall_basis IS NULL OR shortfall_basis = 'home');
GO
CREATE UNIQUE INDEX ux_unmet_demand_request
    ON dbo.unmet_demand (user_id, warehouse_id, product_id, uom_code, pcs_per_unit, request_day)
    WHERE request_day IS NOT NULL;
GO

-- ---------------------------------------------------------------- lots and movements
ALTER TABLE dbo.stock_lot ADD transfer_floor_price DECIMAL(28,10) NULL;   -- internal; never returned
GO
ALTER TABLE dbo.stock_lot DROP CONSTRAINT ck_stock_lot_received_source;
ALTER TABLE dbo.stock_lot ADD CONSTRAINT ck_stock_lot_received_source
    CHECK (received_date_source IN ('TEST', 'report', 'manual', 'transfer'));
GO

DECLARE @ck SYSNAME = (SELECT name FROM sys.check_constraints
                       WHERE parent_object_id = OBJECT_ID('dbo.stock_movement') AND definition LIKE '%movement_type%');
IF @ck IS NOT NULL
    EXEC (N'ALTER TABLE dbo.stock_movement DROP CONSTRAINT ' + @ck);
ALTER TABLE dbo.stock_movement ADD CONSTRAINT ck_stock_movement_type CHECK (movement_type IN
    ('opening', 'receipt', 'reserve', 'release', 'dispatch', 'transfer', 'adjust', 'transfer_out', 'transfer_in'));
GO

-- ---------------------------------------------------------------- transfer tables
-- dbo.transfer_suggestion (schema.sql, never used, empty) is left as it is.
CREATE TABLE dbo.transfer_run (
    run_id          INT IDENTITY PRIMARY KEY,
    trigger_kind    VARCHAR(20) NOT NULL CONSTRAINT ck_transfer_run_trigger CHECK (trigger_kind IN ('timer', 'head_office')),
    user_id         INT NULL CONSTRAINT fk_transfer_run_user REFERENCES dbo.app_user,
    started_at      DATETIME2 NOT NULL CONSTRAINT df_transfer_run_started DEFAULT SYSUTCDATETIME(),
    finished_at     DATETIME2 NULL,
    created_count   INT NOT NULL CONSTRAINT df_transfer_run_created DEFAULT 0,
    cancelled_count INT NOT NULL CONSTRAINT df_transfer_run_cancelled DEFAULT 0
);

CREATE TABLE dbo.stock_transfer (
    transfer_id         INT IDENTITY PRIMARY KEY,
    run_id              INT NULL CONSTRAINT fk_stock_transfer_run REFERENCES dbo.transfer_run,
    product_id          INT NOT NULL CONSTRAINT fk_stock_transfer_product REFERENCES dbo.product,
    uom_code            NVARCHAR(20) NOT NULL,
    pcs_per_unit        DECIMAL(18,3) NOT NULL,
    from_warehouse_id   INT NOT NULL CONSTRAINT fk_stock_transfer_from REFERENCES dbo.warehouse,
    to_warehouse_id     INT NOT NULL CONSTRAINT fk_stock_transfer_to REFERENCES dbo.warehouse,
    from_lot_id         INT NOT NULL CONSTRAINT fk_stock_transfer_from_lot REFERENCES dbo.stock_lot,
    to_lot_id           INT NULL CONSTRAINT fk_stock_transfer_to_lot REFERENCES dbo.stock_lot,
    distance_km         DECIMAL(9,2) NOT NULL,
    suggested_qty       DECIMAL(18,3) NOT NULL,
    approved_qty        DECIMAL(18,3) NULL,
    received_qty        DECIMAL(18,3) NULL,
    status              VARCHAR(20) NOT NULL CONSTRAINT df_stock_transfer_status DEFAULT 'suggested',
    -- why (at suggestion time)
    units_asked         DECIMAL(18,3) NOT NULL,
    units_short         DECIMAL(18,3) NOT NULL,
    requests            INT NOT NULL,
    ordered_elsewhere   INT NOT NULL,
    dest_sellable       DECIMAL(18,3) NOT NULL,
    need_qty            DECIMAL(18,3) NOT NULL,
    carried_floor_price DECIMAL(28,10) NULL,       -- internal; never returned
    created_at          DATETIME2 NOT NULL CONSTRAINT df_stock_transfer_created DEFAULT SYSUTCDATETIME(),
    decided_at          DATETIME2 NULL,
    decided_by          INT NULL CONSTRAINT fk_stock_transfer_decided_by REFERENCES dbo.app_user,
    dispatched_at       DATETIME2 NULL,
    dispatched_by       INT NULL CONSTRAINT fk_stock_transfer_dispatched_by REFERENCES dbo.app_user,
    received_at         DATETIME2 NULL,
    received_by         INT NULL CONSTRAINT fk_stock_transfer_received_by REFERENCES dbo.app_user,
    closed_at           DATETIME2 NULL,
    closed_reason       NVARCHAR(300) NULL,
    updated_at          DATETIME2 NOT NULL CONSTRAINT df_stock_transfer_updated DEFAULT SYSUTCDATETIME(),
    CONSTRAINT ck_stock_transfer_status CHECK (status IN
        ('suggested', 'approved', 'dispatched', 'received', 'rejected', 'cancelled')),
    CONSTRAINT ck_stock_transfer_places CHECK (from_warehouse_id <> to_warehouse_id),
    CONSTRAINT ck_stock_transfer_suggested CHECK (suggested_qty > 0 AND suggested_qty = ROUND(suggested_qty, 0)),
    CONSTRAINT ck_stock_transfer_approved CHECK (approved_qty IS NULL OR
        (approved_qty > 0 AND approved_qty <= suggested_qty AND approved_qty = ROUND(approved_qty, 0))),
    CONSTRAINT ck_stock_transfer_received CHECK (received_qty IS NULL OR
        (received_qty >= 0 AND received_qty <= approved_qty AND received_qty = ROUND(received_qty, 0)))
);
CREATE INDEX ix_stock_transfer_open ON dbo.stock_transfer (product_id, to_warehouse_id, status);
CREATE INDEX ix_stock_transfer_from_lot ON dbo.stock_transfer (from_lot_id, status);
GO

ALTER TABLE dbo.stock_movement ADD transfer_id INT NULL
    CONSTRAINT fk_stock_movement_transfer REFERENCES dbo.stock_transfer;
GO

DENY INSERT, UPDATE, DELETE ON dbo.stock_transfer TO app_executor;
DENY INSERT, UPDATE, DELETE ON dbo.transfer_run TO app_executor;
GO

-- ---------------------------------------------------------------- sellable lots: received transfers
-- As before (migration 014 rule), plus: a lot that received a transfer has a carried floor price.
-- Without a row on the latest snapshot its sellable = on hand - reserved; its floor = the carried one.
-- With a snapshot row the floor is the higher of the report floor and the carried floor.
CREATE OR ALTER FUNCTION dbo.fn_sellable_lots ()
RETURNS TABLE
AS RETURN
SELECT l.lot_id, l.warehouse_id, l.product_id, l.uom_code, l.pcs_per_unit,
       latest.snapshot_date, l.on_hand_qty, l.reserved_qty, h.hold_units, h.expired_units,
       CAST(CASE WHEN s.warehouse_id IS NULL AND l.transfer_floor_price IS NULL THEN 0
                 WHEN r.raw_qty < 0 THEN 0
                 ELSE FLOOR(r.raw_qty) END AS DECIMAL(18,3)) AS sellable_qty,
       CAST(CASE WHEN f.report_floor IS NULL THEN l.transfer_floor_price
                 WHEN l.transfer_floor_price > f.report_floor THEN l.transfer_floor_price
                 ELSE f.report_floor END AS DECIMAL(28,10)) AS floor_price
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
CROSS APPLY (SELECT l.on_hand_qty - l.reserved_qty - h.hold_units - h.expired_units AS raw_qty) r
CROSS APPLY (SELECT
    CASE WHEN s.available_qty > 0 AND s.available_value > 0 AND s.available_loose_pcs >= 0 THEN
         CAST(CASE WHEN s.pcs_per_unit > 0
                   THEN CAST(s.available_value * s.pcs_per_unit AS DECIMAL(24,5))
                        / CAST(s.available_qty * s.pcs_per_unit + s.available_loose_pcs AS DECIMAL(19,6))
                   ELSE CAST(s.available_value AS DECIMAL(20,2)) / CAST(s.available_qty AS DECIMAL(18,3))
              END AS DECIMAL(28,10))
    END AS report_floor) f;
GO

-- ---------------------------------------------------------------- unmet demand recording
CREATE PROCEDURE dbo.usp_unmet_demand_record
    @product_id INT, @warehouse_id INT, @uom_code NVARCHAR(20), @pcs_per_unit DECIMAL(18,3),
    @qty DECIMAL(18,3), @home_sellable DECIMAL(18,3), @user_id INT, @quote_id INT, @is_test BIT
AS
BEGIN
    SET NOCOUNT ON;
    DECLARE @day DATE = CAST(SYSDATETIMEOFFSET() AT TIME ZONE 'India Standard Time' AS DATE);
    DECLARE @short DECIMAL(18,3) = @qty - CASE WHEN @home_sellable > 0 THEN @home_sellable ELSE 0 END;
    IF @warehouse_id IS NULL OR @short <= 0
        RETURN;
    -- The same request again the same day: counted once; keep the larger ask, never lower it.
    UPDATE dbo.unmet_demand WITH (UPDLOCK, HOLDLOCK)
    SET requested_qty = CASE WHEN @qty > requested_qty THEN @qty ELSE requested_qty END,
        short_qty = CASE WHEN @short > short_qty THEN @short ELSE short_qty END,
        last_seen_at = SYSUTCDATETIME(), times_asked = times_asked + 1
    WHERE user_id = @user_id AND warehouse_id = @warehouse_id AND product_id = @product_id
      AND uom_code = @uom_code AND pcs_per_unit = @pcs_per_unit AND request_day = @day;
    IF @@ROWCOUNT = 0
        INSERT dbo.unmet_demand (product_id, warehouse_id, uom_code, requested_qty, user_id, pcs_per_unit,
                                 short_qty, quote_id, is_test, request_day, last_seen_at, shortfall_basis)
        VALUES (@product_id, @warehouse_id, @uom_code, @qty, @user_id, @pcs_per_unit,
                @short, @quote_id, @is_test, @day, SYSUTCDATETIME(), 'home');
END
GO

-- ---------------------------------------------------------------- spare stock per lot
-- @except_transfer: leave this suggestion out of "other open suggestions" (when re-checking it).
CREATE FUNCTION dbo.fn_transfer_spare (@since DATETIME2, @keep_pct DECIMAL(9,4), @except_transfer INT)
RETURNS TABLE
AS RETURN
SELECT s.lot_id, s.warehouse_id, s.product_id, s.uom_code, s.pcs_per_unit, s.sellable_qty,
       CAST(CASE WHEN s.floor_price IS NULL THEN 0 ELSE 1 END AS BIT) AS priced,
       d.own_short, k.keep_qty, o.suggested_out,
       CAST(CASE WHEN x.spare > 0 THEN FLOOR(x.spare) ELSE 0 END AS DECIMAL(18,3)) AS spare_qty
FROM dbo.fn_sellable_lots() s
CROSS APPLY (SELECT CAST(CEILING(s.sellable_qty * @keep_pct / 100) AS DECIMAL(18,3)) AS keep_qty) k
OUTER APPLY (SELECT CAST(ISNULL(SUM(ISNULL(u.short_qty, u.requested_qty)), 0) AS DECIMAL(18,3)) AS own_short
             FROM dbo.unmet_demand u
             JOIN dbo.app_user au ON au.user_id = u.user_id AND au.is_test = 0
             WHERE u.is_test = 0 AND u.warehouse_id = s.warehouse_id AND u.product_id = s.product_id
               AND u.uom_code = s.uom_code AND u.pcs_per_unit = s.pcs_per_unit
               AND COALESCE(u.last_seen_at, u.created_at) >= @since) d
OUTER APPLY (SELECT CAST(ISNULL(SUM(t.suggested_qty), 0) AS DECIMAL(18,3)) AS suggested_out
             FROM dbo.stock_transfer t
             WHERE t.from_lot_id = s.lot_id AND t.status = 'suggested'
               AND t.transfer_id <> ISNULL(@except_transfer, -1)) o
CROSS APPLY (SELECT s.sellable_qty - d.own_short - k.keep_qty - o.suggested_out AS spare) x;
GO

-- ---------------------------------------------------------------- the check (job / Check now)
CREATE PROCEDURE dbo.usp_transfer_run_internal @trigger VARCHAR(20), @user_id INT AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;
    BEGIN TRANSACTION;
    DECLARE @lock INT;
    EXEC @lock = sp_getapplock @Resource = 'stock_transfer_run', @LockMode = 'Exclusive',
                               @LockOwner = 'Transaction', @LockTimeout = 30000;
    IF @lock < 0
        THROW 50910, 'Another transfer check is running. Try again in a minute.', 1;

    DECLARE @days INT = TRY_CAST(dbo.fn_policy_value('transfer_demand_days') AS INT),
            @keep DECIMAL(9,4) = TRY_CAST(dbo.fn_policy_value('transfer_keep_percent') AS DECIMAL(9,4)),
            @max_km FLOAT = TRY_CAST(dbo.fn_policy_value('max_delivery_km') AS FLOAT),
            @states NVARCHAR(400) = dbo.fn_policy_value('enabled_states'),
            @interstate NVARCHAR(10) = LOWER(ISNULL(dbo.fn_policy_value('allow_interstate_transfer'), N'true'));
    IF @days IS NULL OR @keep IS NULL OR @max_km IS NULL OR @states IS NULL OR @keep < 0 OR @keep > 100 OR @days < 1
        THROW 50911, 'transfer_demand_days, transfer_keep_percent, max_delivery_km or enabled_states is not set.', 1;
    DECLARE @now DATETIME2 = SYSUTCDATETIME();
    DECLARE @since DATETIME2 = DATEADD(DAY, -@days, @now);

    INSERT dbo.transfer_run (trigger_kind, user_id, started_at) VALUES (@trigger, @user_id, @now);
    DECLARE @run INT = SCOPE_IDENTITY(), @created INT = 0, @cancelled INT = 0;

    SELECT LTRIM(RTRIM(value)) AS code INTO #enabled FROM STRING_SPLIT(@states, N',');

    -- Real unmet demand per warehouse and pack (TEST officers and TEST requests left out).
    SELECT u.warehouse_id, u.product_id, u.uom_code, u.pcs_per_unit,
           SUM(u.requested_qty) AS units_asked, SUM(ISNULL(u.short_qty, u.requested_qty)) AS units_short,
           COUNT(*) AS requests, SUM(od.ordered) AS ordered_elsewhere
    INTO #need
    FROM dbo.unmet_demand u
    JOIN dbo.app_user au ON au.user_id = u.user_id AND au.is_test = 0
    OUTER APPLY (SELECT CASE WHEN EXISTS (
                     SELECT 1 FROM dbo.sales_order so JOIN dbo.order_item oi ON oi.order_id = so.order_id
                     WHERE so.user_id = u.user_id AND so.home_warehouse_id = u.warehouse_id
                       AND oi.product_id = u.product_id AND oi.uom_code = u.uom_code
                       AND oi.pcs_per_unit = u.pcs_per_unit AND so.created_at >= u.created_at
                       AND so.status NOT IN ('cancelled', 'rejected', 'expired')) THEN 1 ELSE 0 END AS ordered) od
    WHERE u.is_test = 0 AND u.warehouse_id IS NOT NULL AND u.pcs_per_unit IS NOT NULL
      AND COALESCE(u.last_seen_at, u.created_at) >= @since
    GROUP BY u.warehouse_id, u.product_id, u.uom_code, u.pcs_per_unit;

    -- Gap = units short - sellable there now - already on the way (approved or dispatched to it).
    SELECT n.*, ISNULL(ds.qty, 0) AS dest_sellable, ISNULL(inc.qty, 0) AS incoming,
           n.units_short - ISNULL(ds.qty, 0) - ISNULL(inc.qty, 0) AS gap
    INTO #gap
    FROM #need n
    OUTER APPLY (SELECT SUM(s.sellable_qty) AS qty FROM dbo.fn_sellable_lots() s
                 WHERE s.warehouse_id = n.warehouse_id AND s.product_id = n.product_id
                   AND s.uom_code = n.uom_code AND s.pcs_per_unit = n.pcs_per_unit) ds
    OUTER APPLY (SELECT SUM(t.approved_qty) AS qty FROM dbo.stock_transfer t
                 WHERE t.to_warehouse_id = n.warehouse_id AND t.product_id = n.product_id
                   AND t.uom_code = n.uom_code AND t.pcs_per_unit = n.pcs_per_unit
                   AND t.status IN ('approved', 'dispatched')) inc;

    -- 1. Cancel suggestions that no longer apply.
    UPDATE t SET status = 'cancelled', closed_at = @now, updated_at = @now,
                 closed_reason = N'No longer needed: the destination now has enough stock, or the demand is older than '
                                 + CAST(@days AS NVARCHAR(10)) + N' days.'
    FROM dbo.stock_transfer t
    LEFT JOIN #gap g ON g.warehouse_id = t.to_warehouse_id AND g.product_id = t.product_id
                    AND g.uom_code = t.uom_code AND g.pcs_per_unit = t.pcs_per_unit
    WHERE t.status = 'suggested' AND (g.warehouse_id IS NULL OR g.gap <= 0);
    SET @cancelled += @@ROWCOUNT;

    DECLARE @tid INT, @lot INT, @sq DECIMAL(18,3), @spare DECIMAL(18,3), @ok BIT;
    DECLARE stale CURSOR LOCAL FAST_FORWARD FOR
        SELECT t.transfer_id, t.from_lot_id, t.suggested_qty,
               CAST(CASE WHEN w.is_active = 1 AND sc.state_code IN (SELECT code FROM #enabled)
                              AND dbo.fn_distance_km(CAST(w.latitude AS FLOAT), CAST(w.longitude AS FLOAT),
                                                     CAST(tw.latitude AS FLOAT), CAST(tw.longitude AS FLOAT)) <= @max_km
                              AND (@interstate <> N'false' OR w.state = tw.state)
                         THEN 1 ELSE 0 END AS BIT)
        FROM dbo.stock_transfer t
        JOIN dbo.warehouse w ON w.warehouse_id = t.from_warehouse_id
        JOIN dbo.warehouse tw ON tw.warehouse_id = t.to_warehouse_id
        LEFT JOIN dbo.state_code sc ON sc.state_name = w.state
        WHERE t.status = 'suggested'
        ORDER BY t.transfer_id DESC;
    OPEN stale;
    FETCH NEXT FROM stale INTO @tid, @lot, @sq, @ok;
    WHILE @@FETCH_STATUS = 0
    BEGIN
        SET @spare = ISNULL((SELECT spare_qty FROM dbo.fn_transfer_spare(@since, @keep, @tid) WHERE lot_id = @lot), 0);
        IF @ok = 0 OR @spare < @sq
        BEGIN
            UPDATE dbo.stock_transfer
            SET status = 'cancelled', closed_at = @now, updated_at = @now,
                closed_reason = CASE WHEN @ok = 0 THEN N'The source is no longer within the allowed states or distance.'
                                     ELSE N'The source no longer has that much spare stock (it can spare '
                                          + FORMAT(@spare, 'N0') + N' now).' END
            WHERE transfer_id = @tid;
            SET @cancelled += 1;
        END
        FETCH NEXT FROM stale INTO @tid, @lot, @sq, @ok;
    END
    CLOSE stale; DEALLOCATE stale;

    -- 2. New suggestions: nearest sources first (then oldest received), as many as needed.
    CREATE TABLE #src (lot_id INT NOT NULL, warehouse_id INT NOT NULL, spare DECIMAL(18,3) NOT NULL,
                       km FLOAT NOT NULL, received_date DATE NULL);
    DECLARE @to INT, @p INT, @u NVARCHAR(20), @pcs DECIMAL(18,3), @asked DECIMAL(18,3), @short DECIMAL(18,3),
            @req INT, @ordered INT, @dsell DECIMAL(18,3), @need DECIMAL(18,3),
            @to_lat FLOAT, @to_lon FLOAT, @to_state NVARCHAR(100);
    DECLARE needs CURSOR LOCAL FAST_FORWARD FOR
        SELECT g.warehouse_id, g.product_id, g.uom_code, g.pcs_per_unit, g.units_asked, g.units_short, g.requests,
               g.ordered_elsewhere, g.dest_sellable, CEILING(g.gap),
               CAST(w.latitude AS FLOAT), CAST(w.longitude AS FLOAT), w.state
        FROM #gap g
        JOIN dbo.warehouse w ON w.warehouse_id = g.warehouse_id AND w.is_active = 1 AND w.latitude IS NOT NULL
        JOIN dbo.state_code sc ON sc.state_name = w.state AND sc.state_code IN (SELECT code FROM #enabled)
        WHERE g.gap > 0
          AND NOT EXISTS (SELECT 1 FROM dbo.stock_transfer t
                          WHERE t.to_warehouse_id = g.warehouse_id AND t.product_id = g.product_id
                            AND t.uom_code = g.uom_code AND t.pcs_per_unit = g.pcs_per_unit
                            AND t.status IN ('suggested', 'approved', 'dispatched'))
        ORDER BY g.units_short DESC, g.warehouse_id, g.product_id;
    OPEN needs;
    FETCH NEXT FROM needs INTO @to, @p, @u, @pcs, @asked, @short, @req, @ordered, @dsell, @need, @to_lat, @to_lon, @to_state;
    WHILE @@FETCH_STATUS = 0
    BEGIN
        TRUNCATE TABLE #src;
        INSERT #src (lot_id, warehouse_id, spare, km, received_date)
        SELECT sp.lot_id, sp.warehouse_id, sp.spare_qty, d.km, l.received_date
        FROM dbo.fn_transfer_spare(@since, @keep, NULL) sp
        JOIN dbo.stock_lot l ON l.lot_id = sp.lot_id
        JOIN dbo.warehouse w ON w.warehouse_id = sp.warehouse_id AND w.is_active = 1 AND w.latitude IS NOT NULL
        JOIN dbo.state_code sc ON sc.state_name = w.state AND sc.state_code IN (SELECT code FROM #enabled)
        CROSS APPLY (SELECT dbo.fn_distance_km(@to_lat, @to_lon, CAST(w.latitude AS FLOAT), CAST(w.longitude AS FLOAT)) AS km) d
        WHERE sp.product_id = @p AND sp.uom_code = @u AND sp.pcs_per_unit = @pcs AND sp.warehouse_id <> @to
          AND sp.spare_qty > 0 AND sp.priced = 1 AND d.km <= @max_km
          AND (@interstate <> N'false' OR w.state = @to_state);

        INSERT dbo.stock_transfer (run_id, product_id, uom_code, pcs_per_unit, from_warehouse_id, to_warehouse_id,
                                   from_lot_id, distance_km, suggested_qty, units_asked, units_short, requests,
                                   ordered_elsewhere, dest_sellable, need_qty, created_at, updated_at)
        SELECT @run, @p, @u, @pcs, x.warehouse_id, @to, x.lot_id, CAST(ROUND(x.km, 2) AS DECIMAL(9,2)),
               CASE WHEN x.spare < @need - x.before THEN x.spare ELSE @need - x.before END,
               @asked, @short, @req, @ordered, @dsell, @need, @now, @now
        FROM (SELECT *, SUM(spare) OVER (ORDER BY km, received_date, warehouse_id ROWS UNBOUNDED PRECEDING) - spare AS before
              FROM #src) x
        WHERE x.before < @need;
        SET @created += @@ROWCOUNT;
        FETCH NEXT FROM needs INTO @to, @p, @u, @pcs, @asked, @short, @req, @ordered, @dsell, @need, @to_lat, @to_lon, @to_state;
    END
    CLOSE needs; DEALLOCATE needs;

    UPDATE dbo.transfer_run SET finished_at = SYSUTCDATETIME(), created_count = @created, cancelled_count = @cancelled
    WHERE run_id = @run;
    COMMIT TRANSACTION;
    SELECT run_id, trigger_kind, started_at, finished_at, created_count, cancelled_count
    FROM dbo.transfer_run WHERE run_id = @run;
END
GO

-- Background job (no user) or head office "Check now".
CREATE PROCEDURE app.usp_transfer_run @trigger VARCHAR(20), @user_id INT = NULL AS
BEGIN
    SET NOCOUNT ON;
    IF @trigger = 'head_office'
       AND NOT EXISTS (SELECT 1 FROM dbo.app_user WHERE user_id = @user_id AND role = 'head_office' AND is_active = 1)
        THROW 50801, 'Head office only.', 1;
    IF @trigger NOT IN ('timer', 'head_office')
        THROW 50912, 'Unknown trigger.', 1;
    EXEC dbo.usp_transfer_run_internal @trigger, @user_id;
END
GO

-- ---------------------------------------------------------------- head office: approve / reject / cancel
CREATE PROCEDURE app.usp_transfer_decide
    @user_id INT, @transfer_id INT, @action VARCHAR(10), @qty DECIMAL(18,3) = NULL, @reason NVARCHAR(200) = NULL
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;
    IF NOT EXISTS (SELECT 1 FROM dbo.app_user WHERE user_id = @user_id AND role = 'head_office' AND is_active = 1)
        THROW 50801, 'Head office only.', 1;
    IF @action NOT IN ('approve', 'reject', 'cancel')
        THROW 50902, 'Unknown action.', 1;
    DECLARE @now DATETIME2 = SYSUTCDATETIME(), @msg NVARCHAR(400);
    BEGIN TRANSACTION;
        DECLARE @status VARCHAR(20), @lot INT, @sq DECIMAL(18,3), @aq DECIMAL(18,3), @from_name NVARCHAR(200);
        SELECT @status = t.status, @lot = t.from_lot_id, @sq = t.suggested_qty, @aq = t.approved_qty, @from_name = w.name
        FROM dbo.stock_transfer t WITH (UPDLOCK, HOLDLOCK)
        JOIN dbo.warehouse w ON w.warehouse_id = t.from_warehouse_id
        WHERE t.transfer_id = @transfer_id;
        IF @status IS NULL
            THROW 50901, 'No such transfer.', 1;

        -- A repeated click: the transfer is already where this action takes it; nothing changes.
        IF (@action = 'approve' AND @status IN ('approved', 'dispatched', 'received'))
           OR (@action = 'reject' AND @status = 'rejected') OR (@action = 'cancel' AND @status = 'cancelled')
        BEGIN
            COMMIT TRANSACTION;
            SELECT transfer_id, status, CAST(1 AS BIT) AS unchanged FROM dbo.stock_transfer WHERE transfer_id = @transfer_id;
            RETURN;
        END

        IF @action = 'approve'
        BEGIN
            IF @status <> 'suggested'
            BEGIN
                SET @msg = N'This transfer is ' + @status + N'; it can no longer be approved.';
                THROW 50903, @msg, 1;
            END
            SET @qty = ISNULL(@qty, @sq);
            IF @qty <= 0 OR @qty > @sq OR @qty <> ROUND(@qty, 0)
            BEGIN
                SET @msg = N'The quantity must be a whole number from 1 to ' + FORMAT(@sq, 'N0') + N'.';
                THROW 50904, @msg, 1;
            END
            DECLARE @days INT = TRY_CAST(dbo.fn_policy_value('transfer_demand_days') AS INT),
                    @keep DECIMAL(9,4) = TRY_CAST(dbo.fn_policy_value('transfer_keep_percent') AS DECIMAL(9,4));
            IF @days IS NULL OR @keep IS NULL
                THROW 50911, 'transfer_demand_days or transfer_keep_percent is not set.', 1;
            -- Lock the source lot, then re-check what it can spare now (excluding this suggestion itself).
            DECLARE @x INT = (SELECT lot_id FROM dbo.stock_lot WITH (UPDLOCK, HOLDLOCK) WHERE lot_id = @lot);
            DECLARE @spare DECIMAL(18,3) = ISNULL((SELECT spare_qty
                FROM dbo.fn_transfer_spare(DATEADD(DAY, -@days, @now), @keep, @transfer_id) WHERE lot_id = @lot), 0);
            IF @spare < @qty
            BEGIN
                SET @msg = @from_name + N' can spare only ' + FORMAT(@spare, 'N0')
                           + N' now (it keeps its own demand and the reserve). Lower the quantity or reject.';
                THROW 50905, @msg, 1;
            END
            UPDATE dbo.stock_lot SET reserved_qty = reserved_qty + @qty WHERE lot_id = @lot;
            INSERT dbo.stock_movement (lot_id, movement_type, qty, loose_pcs, transfer_id) VALUES (@lot, 'reserve', @qty, 0, @transfer_id);
            UPDATE dbo.stock_transfer
            SET status = 'approved', approved_qty = @qty, decided_at = @now, decided_by = @user_id, updated_at = @now,
                closed_reason = CASE WHEN @qty < @sq THEN N'Approved ' + FORMAT(@qty, 'N0') + N' of ' + FORMAT(@sq, 'N0') + N' suggested.' END
            WHERE transfer_id = @transfer_id;
        END
        ELSE IF @action = 'reject'
        BEGIN
            IF @status <> 'suggested'
            BEGIN
                SET @msg = N'This transfer is ' + @status + N'; only a suggestion can be rejected.';
                THROW 50906, @msg, 1;
            END
            UPDATE dbo.stock_transfer
            SET status = 'rejected', decided_at = @now, decided_by = @user_id, closed_at = @now, updated_at = @now,
                closed_reason = ISNULL(NULLIF(LTRIM(RTRIM(@reason)), N''), N'Rejected by head office.')
            WHERE transfer_id = @transfer_id;
        END
        ELSE
        BEGIN
            IF @status <> 'approved'
            BEGIN
                SET @msg = N'This transfer is ' + @status + N'; only an approved transfer that is not dispatched can be cancelled.';
                THROW 50907, @msg, 1;
            END
            UPDATE dbo.stock_lot SET reserved_qty = reserved_qty - @aq WHERE lot_id = @lot;
            INSERT dbo.stock_movement (lot_id, movement_type, qty, loose_pcs, transfer_id) VALUES (@lot, 'release', @aq, 0, @transfer_id);
            UPDATE dbo.stock_transfer
            SET status = 'cancelled', closed_at = @now, updated_at = @now,
                closed_reason = ISNULL(NULLIF(LTRIM(RTRIM(@reason)), N''), N'Cancelled by head office; the hold was released.')
            WHERE transfer_id = @transfer_id;
        END
    COMMIT TRANSACTION;
    SELECT transfer_id, status, CAST(0 AS BIT) AS unchanged FROM dbo.stock_transfer WHERE transfer_id = @transfer_id;
END
GO

-- ---------------------------------------------------------------- source manager: dispatch
CREATE PROCEDURE app.usp_transfer_dispatch @manager_id INT, @transfer_id INT AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;
    DECLARE @now DATETIME2 = SYSUTCDATETIME(), @msg NVARCHAR(400);
    BEGIN TRANSACTION;
        DECLARE @status VARCHAR(20), @lot INT, @aq DECIMAL(18,3);
        SELECT @status = t.status, @lot = t.from_lot_id, @aq = t.approved_qty
        FROM dbo.stock_transfer t WITH (UPDLOCK, HOLDLOCK)
        JOIN dbo.warehouse w ON w.warehouse_id = t.from_warehouse_id AND w.incharge_user_id = @manager_id
        WHERE t.transfer_id = @transfer_id;
        IF @status IS NULL
            THROW 50921, 'No such outgoing transfer for your warehouse.', 1;
        IF @status IN ('dispatched', 'received')
        BEGIN
            COMMIT TRANSACTION;                       -- a repeated click: nothing moves again
            SELECT transfer_id, status, CAST(1 AS BIT) AS unchanged FROM dbo.stock_transfer WHERE transfer_id = @transfer_id;
            RETURN;
        END
        IF @status <> 'approved'
        BEGIN
            SET @msg = N'This transfer is ' + @status + N'; only an approved transfer can be dispatched.';
            THROW 50922, @msg, 1;
        END
        DECLARE @x INT = (SELECT lot_id FROM dbo.stock_lot WITH (UPDLOCK, HOLDLOCK) WHERE lot_id = @lot);
        -- The source lot's floor goes with the stock (internal only).
        DECLARE @floor DECIMAL(28,10) = (SELECT floor_price FROM dbo.fn_sellable_lots() WHERE lot_id = @lot);
        UPDATE dbo.stock_lot SET on_hand_qty = on_hand_qty - @aq, reserved_qty = reserved_qty - @aq WHERE lot_id = @lot;
        INSERT dbo.stock_movement (lot_id, movement_type, qty, loose_pcs, transfer_id) VALUES (@lot, 'transfer_out', @aq, 0, @transfer_id);
        UPDATE dbo.stock_transfer
        SET status = 'dispatched', dispatched_at = @now, dispatched_by = @manager_id, carried_floor_price = @floor, updated_at = @now
        WHERE transfer_id = @transfer_id;
    COMMIT TRANSACTION;
    SELECT transfer_id, status, CAST(0 AS BIT) AS unchanged FROM dbo.stock_transfer WHERE transfer_id = @transfer_id;
END
GO

-- ---------------------------------------------------------------- destination manager: receive
CREATE PROCEDURE app.usp_transfer_receive @manager_id INT, @transfer_id INT, @received_qty DECIMAL(18,3) AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;
    DECLARE @now DATETIME2 = SYSUTCDATETIME(), @msg NVARCHAR(400);
    DECLARE @today DATE = CAST(SYSDATETIMEOFFSET() AT TIME ZONE 'India Standard Time' AS DATE);
    BEGIN TRANSACTION;
        DECLARE @status VARCHAR(20), @aq DECIMAL(18,3), @to INT, @p INT, @u NVARCHAR(20), @pcs DECIMAL(18,3),
                @floor DECIMAL(28,10);
        SELECT @status = t.status, @aq = t.approved_qty, @to = t.to_warehouse_id, @p = t.product_id,
               @u = t.uom_code, @pcs = t.pcs_per_unit, @floor = t.carried_floor_price
        FROM dbo.stock_transfer t WITH (UPDLOCK, HOLDLOCK)
        JOIN dbo.warehouse w ON w.warehouse_id = t.to_warehouse_id AND w.incharge_user_id = @manager_id
        WHERE t.transfer_id = @transfer_id;
        IF @status IS NULL
            THROW 50931, 'No such incoming transfer for your warehouse.', 1;
        IF @status = 'received'
        BEGIN
            COMMIT TRANSACTION;                       -- a repeated click: nothing is added again
            SELECT transfer_id, status, CAST(1 AS BIT) AS unchanged FROM dbo.stock_transfer WHERE transfer_id = @transfer_id;
            RETURN;
        END
        IF @status <> 'dispatched'
        BEGIN
            SET @msg = N'This transfer is ' + @status + N'; it can be received only after the source dispatches it.';
            THROW 50932, @msg, 1;
        END
        IF @received_qty IS NULL OR @received_qty < 0 OR @received_qty > @aq OR @received_qty <> ROUND(@received_qty, 0)
        BEGIN
            SET @msg = N'Enter the quantity received: a whole number from 0 to ' + FORMAT(@aq, 'N0') + N'.';
            THROW 50933, @msg, 1;
        END

        -- The destination's one lot for this pack (quotes expect one lot per pack per warehouse).
        DECLARE @lot INT = (SELECT lot_id FROM dbo.stock_lot WITH (UPDLOCK, HOLDLOCK)
                            WHERE warehouse_id = @to AND product_id = @p AND uom_code = @u AND pcs_per_unit = @pcs);
        IF @lot IS NULL AND @received_qty > 0
        BEGIN
            INSERT dbo.stock_lot (warehouse_id, product_id, uom_code, pcs_per_unit, received_date, received_date_source,
                                  on_hand_qty, on_hand_loose_pcs, reserved_qty, reserved_loose_pcs)
            VALUES (@to, @p, @u, @pcs, @today, 'transfer', 0, 0, 0, 0);
            SET @lot = SCOPE_IDENTITY();
        END
        IF @received_qty > 0
        BEGIN
            UPDATE dbo.stock_lot
            SET on_hand_qty = on_hand_qty + @received_qty,
                transfer_floor_price = CASE WHEN @floor IS NULL THEN transfer_floor_price
                                            WHEN transfer_floor_price IS NULL OR @floor > transfer_floor_price THEN @floor
                                            ELSE transfer_floor_price END
            WHERE lot_id = @lot;
            INSERT dbo.stock_movement (lot_id, movement_type, qty, loose_pcs, transfer_id)
            VALUES (@lot, 'transfer_in', @received_qty, 0, @transfer_id);
        END
        UPDATE dbo.stock_transfer
        SET status = 'received', received_qty = @received_qty, received_at = @now, received_by = @manager_id,
            to_lot_id = @lot, closed_at = @now, updated_at = @now,
            closed_reason = CASE WHEN @received_qty < @aq
                                 THEN N'Received ' + FORMAT(@received_qty, 'N0') + N' of ' + FORMAT(@aq, 'N0') + N' dispatched.'
                                 ELSE closed_reason END
        WHERE transfer_id = @transfer_id;
    COMMIT TRANSACTION;
    SELECT transfer_id, status, CAST(0 AS BIT) AS unchanged FROM dbo.stock_transfer WHERE transfer_id = @transfer_id;
END
GO

-- ---------------------------------------------------------------- lists (no floor price)
-- Open transfers and those closed in the last 30 days. @warehouse_id: from or to that warehouse.
CREATE PROCEDURE dbo.usp_transfer_rows @warehouse_id INT = NULL, @manager_id INT = NULL AS
BEGIN
    SET NOCOUNT ON;
    DECLARE @since DATETIME2 = DATEADD(DAY, -30, SYSUTCDATETIME());
    SELECT TOP (400)
           t.transfer_id, t.status, t.product_id, p.sku_code, p.name AS product, t.uom_code, t.pcs_per_unit,
           t.from_warehouse_id, fw.name AS from_warehouse, t.to_warehouse_id, tw.name AS to_warehouse, t.distance_km,
           t.suggested_qty, t.approved_qty, t.received_qty, t.units_asked, t.units_short, t.requests,
           t.ordered_elsewhere, t.dest_sellable, t.need_qty, t.created_at, t.decided_at, du.name AS decided_by,
           t.dispatched_at, t.received_at, t.closed_at, t.closed_reason,
           CASE WHEN fw.incharge_user_id = @manager_id THEN 'outgoing'
                WHEN tw.incharge_user_id = @manager_id THEN 'incoming' END AS direction
    FROM dbo.stock_transfer t
    JOIN dbo.product p ON p.product_id = t.product_id
    JOIN dbo.warehouse fw ON fw.warehouse_id = t.from_warehouse_id
    JOIN dbo.warehouse tw ON tw.warehouse_id = t.to_warehouse_id
    LEFT JOIN dbo.app_user du ON du.user_id = t.decided_by
    WHERE (t.status IN ('suggested', 'approved', 'dispatched') OR t.updated_at >= @since)
      AND (@warehouse_id IS NULL OR @warehouse_id IN (t.from_warehouse_id, t.to_warehouse_id))
      AND (@manager_id IS NULL OR (@manager_id IN (fw.incharge_user_id, tw.incharge_user_id) AND t.status <> 'suggested'
                                   AND NOT (t.status = 'rejected')))
    ORDER BY CASE t.status WHEN 'suggested' THEN 0 WHEN 'approved' THEN 1 WHEN 'dispatched' THEN 2 ELSE 3 END,
             t.updated_at DESC, t.transfer_id DESC;
END
GO

CREATE PROCEDURE app.usp_transfer_list_head_office @user_id INT, @warehouse_id INT = NULL AS
BEGIN
    SET NOCOUNT ON;
    IF NOT EXISTS (SELECT 1 FROM dbo.app_user WHERE user_id = @user_id AND role = 'head_office' AND is_active = 1)
        THROW 50801, 'Head office only.', 1;
    EXEC dbo.usp_transfer_rows @warehouse_id = @warehouse_id;
    SELECT TOP (1) run_id, trigger_kind, started_at, finished_at, created_count, cancelled_count
    FROM dbo.transfer_run WHERE finished_at IS NOT NULL ORDER BY run_id DESC;
    SELECT TRY_CAST(dbo.fn_policy_value('transfer_check_minutes') AS INT) AS check_minutes,
           TRY_CAST(dbo.fn_policy_value('transfer_keep_percent') AS DECIMAL(9,2)) AS keep_percent,
           TRY_CAST(dbo.fn_policy_value('transfer_demand_days') AS INT) AS demand_days;
END
GO

-- A manager sees only transfers from or to their own warehouse, once approved.
CREATE PROCEDURE app.usp_transfer_list_manager @manager_id INT AS
BEGIN
    SET NOCOUNT ON;
    IF NOT EXISTS (SELECT 1 FROM dbo.warehouse WHERE incharge_user_id = @manager_id)
        THROW 50941, 'No warehouse for this manager.', 1;
    EXEC dbo.usp_transfer_rows @manager_id = @manager_id;
END
GO

-- Minutes between automatic checks (for the backend timer).
CREATE PROCEDURE app.usp_transfer_settings AS
BEGIN
    SET NOCOUNT ON;
    SELECT TRY_CAST(dbo.fn_policy_value('transfer_check_minutes') AS INT) AS check_minutes;
END
GO

-- ---------------------------------------------------------------- quote build: record unmet demand
CREATE OR ALTER   PROCEDURE dbo.usp_quote_build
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

        -- Migration 021: unmet demand whenever the HOME warehouse can't fill the whole request (not only
        -- when every warehouse together is short); one row per officer, warehouse, pack and IST day.
        DECLARE @home_sellable DECIMAL(18,3) = ISNULL((SELECT SUM(sellable_qty) FROM #stock WHERE warehouse_id = @home), 0);
        IF @home IS NOT NULL AND @home_sellable < @qty
            EXEC dbo.usp_unmet_demand_record @product_id, @home, @uom_code, @pcs_per_unit, @qty,
                                             @home_sellable, @user_id, @quote_id, @is_test;
    COMMIT TRANSACTION;
END
GO
