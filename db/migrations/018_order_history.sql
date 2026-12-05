-- Officer order history for the web app's My Orders screen. Read only; no order logic changes.
--   app.usp_order_history @user_id, @top: this officer's orders, newest first, with product, pack,
--   quantity, supplying warehouses and whether the officer may still cancel (the same statuses
--   app.usp_order_cancel accepts). No floor price.
-- Backup before this migration: backups/inventory_pre018_*.bak (db/backup.py).

CREATE PROCEDURE app.usp_order_history @user_id INT, @top INT = 50 AS
BEGIN
    SET NOCOUNT ON;
    EXEC dbo.usp_order_expire_due_internal;
    SELECT TOP (CASE WHEN @top BETWEEN 1 AND 200 THEN @top ELSE 50 END)
           o.order_id, o.invoice_no, o.status, o.order_type, o.goods_total, o.created_at, o.updated_at,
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
