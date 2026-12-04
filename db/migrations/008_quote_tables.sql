-- Quotes: one row per request, one line per source warehouse per option.
-- A quote is valid for 15 minutes. Step 3 (split orders) puts several lines under one option.
-- Quotes by TEST officers carry is_test = 1.

CREATE TABLE dbo.quote (
    quote_id           INT IDENTITY CONSTRAINT pk_quote PRIMARY KEY,
    user_id            INT NOT NULL CONSTRAINT fk_quote_user REFERENCES dbo.app_user,
    home_warehouse_id  INT NOT NULL CONSTRAINT fk_quote_home REFERENCES dbo.warehouse,
    product_id         INT NOT NULL CONSTRAINT fk_quote_product REFERENCES dbo.product,
    uom_code           NVARCHAR(20) NOT NULL,
    pcs_per_unit       DECIMAL(18,3) NOT NULL,
    requested_qty      DECIMAL(18,3) NOT NULL,
    status             VARCHAR(30) NOT NULL,
    snapshot_date      DATE NOT NULL,            -- the stock snapshot the quote was priced from
    total_sellable_qty DECIMAL(18,3) NOT NULL,   -- across all warehouses, priced or not
    short_qty          DECIMAL(18,3) NULL,       -- set when total sellable stock is short
    is_test            BIT NOT NULL,
    created_at         DATETIME2 NOT NULL CONSTRAINT df_quote_created DEFAULT SYSUTCDATETIME(),
    expires_at         DATETIME2 NOT NULL,
    CONSTRAINT ck_quote_qty CHECK (requested_qty > 0 AND requested_qty = ROUND(requested_qty, 0)),
    CONSTRAINT ck_quote_status CHECK (status IN
        ('quoted', 'no_single_warehouse', 'unavailable', 'needs_manual_price')),
    CONSTRAINT ck_quote_expiry CHECK (expires_at > created_at),
    CONSTRAINT ck_quote_short CHECK (
        (status = 'unavailable' AND short_qty > 0) OR (status <> 'unavailable' AND short_qty IS NULL))
);

CREATE TABLE dbo.quote_line (
    quote_line_id    INT IDENTITY CONSTRAINT pk_quote_line PRIMARY KEY,
    quote_id         INT NOT NULL CONSTRAINT fk_quote_line_quote REFERENCES dbo.quote,
    option_no        TINYINT NOT NULL,
    warehouse_id     INT NOT NULL CONSTRAINT fk_quote_line_warehouse REFERENCES dbo.warehouse,
    lot_id           INT NOT NULL CONSTRAINT fk_quote_line_lot REFERENCES dbo.stock_lot,
    qty              DECIMAL(18,3) NOT NULL,
    floor_price      DECIMAL(18,6) NOT NULL,     -- exact floor per unit, before rounding
    unit_price       DECIMAL(18,2) NOT NULL,     -- selling price per unit, rounded up to the paisa
    price_source     VARCHAR(20) NOT NULL,
    price_id         INT NULL CONSTRAINT fk_quote_line_price REFERENCES dbo.price,
    line_total       DECIMAL(18,2) NOT NULL,
    distance_km      DECIMAL(9,2) NOT NULL,      -- straight line from the home warehouse
    road_km          DECIMAL(9,2) NOT NULL,      -- distance_km times the rate's road factor
    delivery_rate_id INT NULL CONSTRAINT fk_quote_line_rate REFERENCES dbo.delivery_rate,
    delivery_charge  DECIMAL(18,2) NOT NULL,     -- whole rupees, rounded up; 0 from the home warehouse
    CONSTRAINT uq_quote_line UNIQUE (quote_id, option_no, warehouse_id),
    CONSTRAINT ck_quote_line_option CHECK (option_no >= 1),
    CONSTRAINT ck_quote_line_qty CHECK (qty > 0),
    CONSTRAINT ck_quote_line_floor_positive CHECK (floor_price > 0),
    -- Never sell below the floor.
    CONSTRAINT ck_quote_line_not_below_floor CHECK (unit_price >= floor_price),
    CONSTRAINT ck_quote_line_total CHECK (line_total = unit_price * qty),
    CONSTRAINT ck_quote_line_source CHECK (
        (price_source = 'floor' AND price_id IS NULL) OR (price_source = 'price_table' AND price_id IS NOT NULL)),
    CONSTRAINT ck_quote_line_distance CHECK (distance_km >= 0 AND road_km >= 0),
    CONSTRAINT ck_quote_line_delivery CHECK (
        delivery_charge >= 0 AND delivery_charge = ROUND(delivery_charge, 0)
        AND (delivery_charge = 0 OR delivery_rate_id IS NOT NULL))
);
CREATE INDEX ix_quote_line_quote ON dbo.quote_line (quote_id, option_no);

-- unmet_demand: who asked, which pack, how much was short, and whether it was a TEST request.
ALTER TABLE dbo.unmet_demand ADD
    user_id      INT NULL CONSTRAINT fk_unmet_demand_user REFERENCES dbo.app_user,
    pcs_per_unit DECIMAL(18,3) NULL,
    short_qty    DECIMAL(18,3) NULL,
    quote_id     INT NULL CONSTRAINT fk_unmet_demand_quote REFERENCES dbo.quote,
    is_test      BIT NOT NULL CONSTRAINT df_unmet_demand_test DEFAULT 0;
GO

ALTER TABLE dbo.unmet_demand ADD
    CONSTRAINT ck_unmet_demand_short CHECK (short_qty IS NULL OR (short_qty > 0 AND short_qty <= requested_qty));
