-- Head office login and its read-only order list. No order, quote, price or planning logic changes.
--   1. app_user.role also allows 'head_office' (the old role CHECK had a system-made name; it is
--      replaced by the named ck_app_user_role with the same values plus head_office).
--      A head office login is made with db/set_head_office_pin.py (phone + PIN, like managers).
--   2. app.usp_head_office_orders @user_id, @warehouse_id: orders across all warehouses, newest
--      first, open ones and those changed in the last 30 days. Only for an active head_office user
--      (checked here too, not only in the app). @warehouse_id limits to orders that warehouse
--      supplies or delivers to. Read only (apart from the usual expiry of overdue holds). No floor price.
-- Backup before this migration: backups/inventory_pre019_*.bak (db/backup.py).

DECLARE @old SYSNAME = (
    SELECT cc.name FROM sys.check_constraints cc
    JOIN sys.columns c ON c.object_id = cc.parent_object_id AND c.column_id = cc.parent_column_id
    WHERE cc.parent_object_id = OBJECT_ID(N'dbo.app_user') AND c.name = N'role');
DECLARE @drop NVARCHAR(400) = N'ALTER TABLE dbo.app_user DROP CONSTRAINT ' + QUOTENAME(@old);
IF @old IS NOT NULL
    EXEC sp_executesql @drop;
ALTER TABLE dbo.app_user WITH CHECK ADD CONSTRAINT ck_app_user_role
    CHECK (role IN ('field_officer', 'warehouse_manager', 'admin', 'head_office'));
GO

CREATE PROCEDURE app.usp_head_office_orders @user_id INT, @warehouse_id INT = NULL AS
BEGIN
    SET NOCOUNT ON;
    IF NOT EXISTS (SELECT 1 FROM dbo.app_user WHERE user_id = @user_id AND role = 'head_office' AND is_active = 1)
        THROW 50801, 'Head office only.', 1;
    EXEC dbo.usp_order_expire_due_internal;
    SELECT TOP (300)
           o.order_id, o.invoice_no, o.status, o.order_type, o.goods_total, o.created_at, o.updated_at,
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
GO
