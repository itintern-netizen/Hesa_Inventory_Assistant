-- Aged stock and demand planning (read-only for the app; suggestions never move stock).
--   * Settings: aged_stock_days = 90, demand_horizon_days = 7 (dbo.policy_rule, db/policy.py).
--   * dbo.demand_history: daily demand per warehouse and pack, with source ('generated' = made by
--     db/generate_demand.py, not real sales). The generator fills it; this migration only creates it.
--   * dbo.fn_priced_all: selling price of every lot (same rule as before: floor rounded up to the
--     paisa, or a higher current dbo.price). dbo.fn_priced_lots now reads from it, so the rule is
--     written once.
--   * app.usp_aged_stock: sellable stock older than aged_stock_days, with value at selling price,
--     highest value first. No floor price.
--   * app.usp_planning_inputs: sellable stock, average daily demand, stock age and warehouse
--     locations, for the planning agent (app/agents/planning.py). No prices.
-- Backup before this migration: backups/inventory_pre017_*.bak (db/backup.py).

INSERT dbo.policy_rule (rule_key, rule_value, value_type, is_required, description, updated_by) VALUES
    ('aged_stock_days', N'90', 'integer', 1, N'Stock received more than this many days ago counts as aged.',
     N'migration 017'),
    ('demand_horizon_days', N'7', 'integer', 1, N'Days ahead that demand planning looks for likely shortages.',
     N'migration 017');
INSERT dbo.policy_rule_history (rule_key, old_value, new_value, changed_by, reason) VALUES
    ('aged_stock_days', NULL, N'90', N'migration 017', N'initial setting'),
    ('demand_horizon_days', NULL, N'7', N'migration 017', N'initial setting');
GO

CREATE TABLE dbo.demand_history (
    demand_date  DATE          NOT NULL,
    warehouse_id INT           NOT NULL CONSTRAINT fk_demand_history_warehouse REFERENCES dbo.warehouse,
    product_id   INT           NOT NULL CONSTRAINT fk_demand_history_product REFERENCES dbo.product,
    uom_code     NVARCHAR(20)  NOT NULL,
    pcs_per_unit DECIMAL(18,3) NOT NULL,
    qty          DECIMAL(18,3) NOT NULL CONSTRAINT ck_demand_history_qty CHECK (qty >= 0 AND qty = ROUND(qty, 0)),
    source       VARCHAR(20)   NOT NULL CONSTRAINT ck_demand_history_source CHECK (source IN ('generated', 'actual')),
    created_at   DATETIME2     NOT NULL CONSTRAINT df_demand_history_created DEFAULT SYSUTCDATETIME(),
    CONSTRAINT pk_demand_history PRIMARY KEY (warehouse_id, product_id, uom_code, pcs_per_unit, demand_date, source)
);
GO

CREATE FUNCTION dbo.fn_priced_all (@today DATE)
RETURNS TABLE
AS RETURN
SELECT s.lot_id, s.warehouse_id, s.product_id, s.uom_code, s.pcs_per_unit, s.sellable_qty, s.floor_price,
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
             ORDER BY p.valid_from DESC) pr;
GO

CREATE OR ALTER FUNCTION dbo.fn_priced_lots (@product_id INT, @uom_code NVARCHAR(20), @pcs_per_unit DECIMAL(18,3), @today DATE)
RETURNS TABLE
AS RETURN
SELECT lot_id, warehouse_id, sellable_qty, floor_price, unit_price, price_source, price_id, state, latitude, longitude
FROM dbo.fn_priced_all(@today)
WHERE product_id = @product_id AND uom_code = @uom_code AND pcs_per_unit = @pcs_per_unit AND sellable_qty > 0;
GO

-- Warehouse-wise aged stock. @warehouse_id NULL = every warehouse. Age is counted to the stock
-- snapshot date (the date the quantities are from).
CREATE PROCEDURE app.usp_aged_stock @warehouse_id INT = NULL AS
BEGIN
    SET NOCOUNT ON;
    DECLARE @aged INT = TRY_CAST(dbo.fn_policy_value('aged_stock_days') AS INT);
    IF @aged IS NULL THROW 50750, 'aged_stock_days is not set in dbo.policy_rule.', 1;
    DECLARE @as_of DATE = (SELECT MAX(snapshot_date) FROM dbo.stock_snapshot);
    DECLARE @today DATE = CAST(SYSDATETIMEOFFSET() AT TIME ZONE 'India Standard Time' AS DATE);
    SELECT w.warehouse_id, w.name AS warehouse, w.district, w.state, p.sku_code, p.name AS product,
           a.uom_code, a.pcs_per_unit, a.sellable_qty, l.received_date, l.received_date_source,
           DATEDIFF(DAY, l.received_date, @as_of) AS age_days, a.unit_price,
           CAST(a.unit_price * a.sellable_qty AS DECIMAL(18,2)) AS value, @as_of AS as_of, @aged AS aged_stock_days
    FROM dbo.fn_priced_all(@today) a
    JOIN dbo.stock_lot l ON l.lot_id = a.lot_id
    JOIN dbo.warehouse w ON w.warehouse_id = a.warehouse_id
    JOIN dbo.product p ON p.product_id = a.product_id
    WHERE a.sellable_qty > 0 AND l.received_date IS NOT NULL
      AND DATEDIFF(DAY, l.received_date, @as_of) > @aged
      AND (@warehouse_id IS NULL OR a.warehouse_id = @warehouse_id)
    ORDER BY w.name, CASE WHEN a.unit_price IS NULL THEN 1 ELSE 0 END, a.unit_price * a.sellable_qty DESC, p.name;
END
GO

-- Inputs for demand planning: one row per warehouse and pack with stock or demand history (with
-- the demand where there is any); the warehouses; the settings. No prices.
CREATE PROCEDURE app.usp_planning_inputs AS
BEGIN
    SET NOCOUNT ON;
    DECLARE @as_of DATE = (SELECT MAX(snapshot_date) FROM dbo.stock_snapshot);
    DECLARE @days INT = (SELECT COUNT(DISTINCT demand_date) FROM dbo.demand_history);

    WITH d AS (
        SELECT warehouse_id, product_id, uom_code, pcs_per_unit, SUM(qty) AS total,
               MIN(source) + CASE WHEN MIN(source) <> MAX(source) THEN ',' + MAX(source) ELSE '' END AS sources
        FROM dbo.demand_history
        GROUP BY warehouse_id, product_id, uom_code, pcs_per_unit),
    k AS (
        SELECT l.warehouse_id, l.product_id, l.uom_code, l.pcs_per_unit, l.received_date, s.sellable_qty
        FROM dbo.stock_lot l LEFT JOIN dbo.fn_sellable_lots() s ON s.lot_id = l.lot_id)
    SELECT COALESCE(k.warehouse_id, d.warehouse_id) AS warehouse_id, COALESCE(k.product_id, d.product_id) AS product_id,
           p.sku_code, p.name AS product, COALESCE(k.uom_code, d.uom_code) AS uom_code,
           COALESCE(k.pcs_per_unit, d.pcs_per_unit) AS pcs_per_unit,
           CAST(CASE WHEN d.warehouse_id IS NULL THEN 0 ELSE 1 END AS BIT) AS has_history,
           CAST(ISNULL(d.total, 0) AS DECIMAL(18,3)) AS demand_total, @days AS history_days,
           CAST(ISNULL(d.total, 0) / NULLIF(@days, 0) AS DECIMAL(18,4)) AS avg_daily, d.sources,
           ISNULL(k.sellable_qty, 0) AS sellable_qty, k.received_date,
           DATEDIFF(DAY, k.received_date, @as_of) AS age_days
    FROM k
    FULL JOIN d ON d.warehouse_id = k.warehouse_id AND d.product_id = k.product_id AND d.uom_code = k.uom_code
               AND d.pcs_per_unit = k.pcs_per_unit
    JOIN dbo.product p ON p.product_id = COALESCE(k.product_id, d.product_id)
    ORDER BY 1, 2;

    SELECT w.warehouse_id, w.name, w.district, w.state, sc.state_code,
           CAST(w.latitude AS FLOAT) AS latitude, CAST(w.longitude AS FLOAT) AS longitude
    FROM dbo.warehouse w LEFT JOIN dbo.state_code sc ON sc.state_name = w.state
    WHERE w.is_active = 1;

    SELECT @as_of AS as_of, @days AS history_days,
           (SELECT MIN(demand_date) FROM dbo.demand_history) AS history_from,
           (SELECT MAX(demand_date) FROM dbo.demand_history) AS history_to,
           TRY_CAST(dbo.fn_policy_value('aged_stock_days') AS INT) AS aged_stock_days,
           TRY_CAST(dbo.fn_policy_value('demand_horizon_days') AS INT) AS demand_horizon_days,
           TRY_CAST(dbo.fn_policy_value('max_delivery_km') AS DECIMAL(9,2)) AS max_delivery_km,
           dbo.fn_policy_value('enabled_states') AS enabled_states;
END
GO
