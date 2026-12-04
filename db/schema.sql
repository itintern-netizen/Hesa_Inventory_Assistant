-- Run once, on a new SQL Server.
IF DB_ID(N'inventory') IS NULL CREATE DATABASE inventory;
GO
USE inventory;
GO
CREATE SCHEMA stg;
GO

CREATE TABLE dbo.app_user (
    user_id INT IDENTITY PRIMARY KEY,
    name    NVARCHAR(150) NOT NULL,
    phone   VARCHAR(15) NULL,
    role    VARCHAR(30) NOT NULL
        CHECK (role IN ('field_officer','warehouse_manager','admin'))
);

CREATE TABLE dbo.warehouse (
    warehouse_id     INT IDENTITY PRIMARY KEY,
    name             NVARCHAR(200) NOT NULL UNIQUE,
    type             VARCHAR(20) NOT NULL DEFAULT 'physical'
        CHECK (type IN ('physical','reconciliation')),
    address1         NVARCHAR(500) NULL,
    city             NVARCHAR(100) NULL,
    district         NVARCHAR(100) NULL,
    state            NVARCHAR(100) NULL,
    pincode          CHAR(6) NULL,
    latitude         DECIMAL(9,6) NULL,
    longitude        DECIMAL(9,6) NULL,
    incharge_name    NVARCHAR(150) NULL,
    incharge_user_id INT NULL REFERENCES dbo.app_user,
    is_active        BIT NOT NULL DEFAULT 1
);

CREATE TABLE dbo.product (
    product_id INT IDENTITY PRIMARY KEY,
    sku_code   NVARCHAR(50) NOT NULL UNIQUE,
    name       NVARCHAR(300) NOT NULL
);

CREATE TABLE dbo.product_alias (
    alias_id   INT IDENTITY PRIMARY KEY,
    product_id INT NOT NULL REFERENCES dbo.product,
    alias      NVARCHAR(200) NOT NULL,
    language   VARCHAR(10) NULL,
    UNIQUE (alias, product_id)
);

CREATE TABLE dbo.price (
    price_id     INT IDENTITY PRIMARY KEY,
    warehouse_id INT NOT NULL REFERENCES dbo.warehouse,
    product_id   INT NOT NULL REFERENCES dbo.product,
    uom_code     NVARCHAR(20) NOT NULL,
    pcs_per_unit DECIMAL(18,3) NOT NULL DEFAULT 0,
    unit_price   DECIMAL(18,2) NOT NULL CHECK (unit_price > 0),
    valid_from   DATE NOT NULL,
    UNIQUE (warehouse_id, product_id, uom_code, pcs_per_unit, valid_from)
);

CREATE TABLE dbo.policy_rule (
    rule_id              INT IDENTITY PRIMARY KEY,
    product_id           INT NULL REFERENCES dbo.product,  -- NULL = all products
    uom_code             NVARCHAR(20) NULL,
    min_qty              DECIMAL(18,3) NULL CHECK (min_qty > 0),
    approval_above_value DECIMAL(18,2) NULL CHECK (approval_above_value >= 0)
);

CREATE TABLE dbo.mandi_rate (
    rate_id     INT IDENTITY PRIMARY KEY,
    product_id  INT NOT NULL REFERENCES dbo.product,
    market_name NVARCHAR(150) NOT NULL,
    rate_date   DATE NOT NULL,
    rate        DECIMAL(18,2) NOT NULL CHECK (rate > 0),
    verified_by INT NULL REFERENCES dbo.app_user,
    UNIQUE (product_id, market_name, rate_date)
);

CREATE TABLE dbo.stock_snapshot (
    snapshot_date       DATE NOT NULL,
    warehouse_id        INT NOT NULL REFERENCES dbo.warehouse,
    product_id          INT NOT NULL REFERENCES dbo.product,
    uom_code            NVARCHAR(20) NOT NULL,
    pcs_per_unit        DECIMAL(18,3) NOT NULL,  -- 0 = no pack size given
    issued_qty          DECIMAL(18,3) NOT NULL,
    issued_value        DECIMAL(18,2) NOT NULL,
    outward_qty         DECIMAL(18,3) NOT NULL,
    outward_loose_pcs   DECIMAL(18,3) NOT NULL,
    outward_value       DECIMAL(18,2) NOT NULL,
    available_qty       DECIMAL(18,3) NOT NULL,
    available_loose_pcs DECIMAL(18,3) NOT NULL,
    available_value     DECIMAL(18,2) NOT NULL,
    hold_qty_pcs        DECIMAL(18,3) NOT NULL,
    expired_damaged_qty DECIMAL(18,3) NOT NULL,
    PRIMARY KEY (snapshot_date, warehouse_id, product_id, uom_code, pcs_per_unit)
);

CREATE TABLE dbo.stock_lot (
    lot_id        INT IDENTITY PRIMARY KEY,
    warehouse_id  INT NOT NULL REFERENCES dbo.warehouse,
    product_id    INT NOT NULL REFERENCES dbo.product,
    uom_code      NVARCHAR(20) NOT NULL,
    pcs_per_unit  DECIMAL(18,3) NOT NULL,
    received_date DATE NULL,
    on_hand_qty   DECIMAL(18,3) NOT NULL,
    on_hand_loose_pcs  DECIMAL(18,3) NOT NULL DEFAULT 0,
    reserved_qty  DECIMAL(18,3) NOT NULL DEFAULT 0,
    reserved_loose_pcs DECIMAL(18,3) NOT NULL DEFAULT 0,
    CHECK (reserved_qty >= 0 AND reserved_qty <= on_hand_qty),
    CHECK (reserved_loose_pcs >= 0 AND reserved_loose_pcs <= on_hand_loose_pcs)
);
CREATE INDEX ix_stock_lot_product ON dbo.stock_lot (product_id, warehouse_id);

CREATE TABLE dbo.stock_movement (
    movement_id   BIGINT IDENTITY PRIMARY KEY,
    lot_id        INT NOT NULL REFERENCES dbo.stock_lot,
    movement_type VARCHAR(20) NOT NULL CHECK (movement_type IN
        ('opening','receipt','reserve','release','dispatch','transfer','adjust')),
    qty           DECIMAL(18,3) NOT NULL,
    loose_pcs     DECIMAL(18,3) NOT NULL DEFAULT 0,
    created_at    DATETIME2 NOT NULL DEFAULT SYSUTCDATETIME()
);

CREATE TABLE dbo.sales_order (
    order_id      INT IDENTITY PRIMARY KEY,
    user_id       INT NOT NULL REFERENCES dbo.app_user,
    request_key   UNIQUEIDENTIFIER NOT NULL UNIQUE,  -- stops double orders
    status        VARCHAR(20) NOT NULL CHECK (status IN
        ('draft','pending_approval','confirmed','cancelled','fulfilled')),
    delivery_lat  DECIMAL(9,6) NULL,
    delivery_long DECIMAL(9,6) NULL,
    created_at    DATETIME2 NOT NULL DEFAULT SYSUTCDATETIME()
);

CREATE TABLE dbo.order_item (
    order_item_id INT IDENTITY PRIMARY KEY,
    order_id      INT NOT NULL REFERENCES dbo.sales_order,
    product_id    INT NOT NULL REFERENCES dbo.product,
    uom_code      NVARCHAR(20) NOT NULL,
    qty           DECIMAL(18,3) NOT NULL CHECK (qty > 0),
    unit_price    DECIMAL(18,2) NOT NULL CHECK (unit_price > 0)
);

CREATE TABLE dbo.order_allocation (
    allocation_id INT IDENTITY PRIMARY KEY,
    order_item_id INT NOT NULL REFERENCES dbo.order_item,
    lot_id        INT NOT NULL REFERENCES dbo.stock_lot,
    qty           DECIMAL(18,3) NOT NULL CHECK (qty > 0)
);

CREATE TABLE dbo.approval (
    approval_id INT IDENTITY PRIMARY KEY,
    order_id    INT NOT NULL REFERENCES dbo.sales_order,
    decided_by  INT NULL REFERENCES dbo.app_user,
    decision    VARCHAR(10) NOT NULL DEFAULT 'pending'
        CHECK (decision IN ('pending','approved','rejected')),
    decided_at  DATETIME2 NULL
);

CREATE TABLE dbo.unmet_demand (
    demand_id     INT IDENTITY PRIMARY KEY,
    product_id    INT NOT NULL REFERENCES dbo.product,
    warehouse_id  INT NULL REFERENCES dbo.warehouse,
    uom_code      NVARCHAR(20) NOT NULL,
    requested_qty DECIMAL(18,3) NOT NULL CHECK (requested_qty > 0),
    created_at    DATETIME2 NOT NULL DEFAULT SYSUTCDATETIME()
);

CREATE TABLE dbo.transfer_suggestion (
    suggestion_id     INT IDENTITY PRIMARY KEY,
    product_id        INT NOT NULL REFERENCES dbo.product,
    from_warehouse_id INT NOT NULL REFERENCES dbo.warehouse,
    to_warehouse_id   INT NOT NULL REFERENCES dbo.warehouse,
    uom_code          NVARCHAR(20) NOT NULL,
    qty               DECIMAL(18,3) NOT NULL CHECK (qty > 0),
    status            VARCHAR(10) NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending','accepted','rejected','done')),
    CHECK (from_warehouse_id <> to_warehouse_id)
);

-- Staging: the loader fills these, the procedure moves them into dbo.
CREATE TABLE stg.warehouse (
    name NVARCHAR(200) NOT NULL PRIMARY KEY,
    address1 NVARCHAR(500) NULL, city NVARCHAR(100) NULL,
    district NVARCHAR(100) NULL, state NVARCHAR(100) NULL,
    pincode CHAR(6) NULL, incharge_name NVARCHAR(150) NULL
);
CREATE TABLE stg.stock (
    warehouse NVARCHAR(200) NOT NULL, sku_code NVARCHAR(50) NOT NULL,
    product_name NVARCHAR(300) NOT NULL, uom_code NVARCHAR(20) NOT NULL,
    pcs_per_unit DECIMAL(18,3) NOT NULL,
    issued_qty DECIMAL(18,3) NOT NULL, issued_value DECIMAL(18,2) NOT NULL,
    outward_qty DECIMAL(18,3) NOT NULL, outward_loose_pcs DECIMAL(18,3) NOT NULL,
    outward_value DECIMAL(18,2) NOT NULL,
    available_qty DECIMAL(18,3) NOT NULL, available_loose_pcs DECIMAL(18,3) NOT NULL,
    available_value DECIMAL(18,2) NOT NULL,
    hold_qty_pcs DECIMAL(18,3) NOT NULL, expired_damaged_qty DECIMAL(18,3) NOT NULL,
    PRIMARY KEY (warehouse, sku_code, uom_code, pcs_per_unit)
);
GO

CREATE VIEW dbo.v_stock_with_address AS
SELECT s.snapshot_date, w.name AS warehouse, w.address1, w.city,
       w.district, w.state, w.pincode,
       p.sku_code, p.name AS product, s.uom_code, s.pcs_per_unit,
       s.available_qty, s.available_loose_pcs, s.available_value
FROM dbo.stock_snapshot s
JOIN dbo.warehouse w ON w.warehouse_id = s.warehouse_id
JOIN dbo.product   p ON p.product_id   = s.product_id;
GO

CREATE PROCEDURE dbo.usp_import @snapshot_date DATE AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;
    BEGIN TRANSACTION;

    IF EXISTS (SELECT 1 FROM stg.stock s
               WHERE NOT EXISTS (SELECT 1 FROM stg.warehouse w WHERE w.name = s.warehouse))
        THROW 50001, 'Stock has a warehouse that is not in the master.', 1;

    UPDATE w SET address1 = s.address1, city = s.city, district = s.district,
                 state = s.state, pincode = s.pincode, incharge_name = s.incharge_name
    FROM dbo.warehouse w JOIN stg.warehouse s ON s.name = w.name;

    INSERT dbo.warehouse (name, address1, city, district, state, pincode, incharge_name)
    SELECT s.name, s.address1, s.city, s.district, s.state, s.pincode, s.incharge_name
    FROM stg.warehouse s
    WHERE NOT EXISTS (SELECT 1 FROM dbo.warehouse w WHERE w.name = s.name);

    INSERT dbo.product (sku_code, name)
    SELECT s.sku_code, MIN(s.product_name)
    FROM stg.stock s
    WHERE NOT EXISTS (SELECT 1 FROM dbo.product p WHERE p.sku_code = s.sku_code)
    GROUP BY s.sku_code;

    DELETE dbo.stock_snapshot WHERE snapshot_date = @snapshot_date;

    INSERT dbo.stock_snapshot (snapshot_date, warehouse_id, product_id,
        uom_code, pcs_per_unit, issued_qty, issued_value,
        outward_qty, outward_loose_pcs, outward_value,
        available_qty, available_loose_pcs, available_value,
        hold_qty_pcs, expired_damaged_qty)
    SELECT @snapshot_date, w.warehouse_id, p.product_id,
        s.uom_code, s.pcs_per_unit, s.issued_qty, s.issued_value,
        s.outward_qty, s.outward_loose_pcs, s.outward_value,
        s.available_qty, s.available_loose_pcs, s.available_value,
        s.hold_qty_pcs, s.expired_damaged_qty
    FROM stg.stock s
    JOIN dbo.warehouse w ON w.name = s.warehouse
    JOIN dbo.product p ON p.sku_code = s.sku_code;

    -- Opening stock is created only once, so a reload never overwrites live stock.
    IF NOT EXISTS (SELECT 1 FROM dbo.stock_lot WITH (UPDLOCK, HOLDLOCK))
    BEGIN
        INSERT dbo.stock_lot (warehouse_id, product_id, uom_code, pcs_per_unit,
                              on_hand_qty, on_hand_loose_pcs)
        SELECT warehouse_id, product_id, uom_code, pcs_per_unit,
               available_qty, available_loose_pcs
        FROM dbo.stock_snapshot
        WHERE snapshot_date = @snapshot_date
          AND available_qty >= 0 AND available_loose_pcs >= 0
          AND available_qty + available_loose_pcs > 0;

        INSERT dbo.stock_movement (lot_id, movement_type, qty, loose_pcs)
        SELECT lot_id, 'opening', on_hand_qty, on_hand_loose_pcs FROM dbo.stock_lot;
    END

    COMMIT TRANSACTION;
END
GO