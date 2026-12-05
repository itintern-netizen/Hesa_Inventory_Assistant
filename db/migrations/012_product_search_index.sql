-- Product Resolver agent: one read-only search index of every product's SKU, name and aliases,
-- so the app can search all three. No stock, price or warehouse data.
CREATE PROCEDURE app.usp_product_search_index AS
BEGIN
    SET NOCOUNT ON;
    SELECT p.product_id, p.sku_code, p.name,
           STRING_AGG(CAST(a.alias AS NVARCHAR(MAX)), N' | ') WITHIN GROUP (ORDER BY a.alias) AS aliases
    FROM dbo.product p
    LEFT JOIN dbo.product_alias a ON a.product_id = p.product_id
    GROUP BY p.product_id, p.sku_code, p.name
    ORDER BY p.product_id;
END
