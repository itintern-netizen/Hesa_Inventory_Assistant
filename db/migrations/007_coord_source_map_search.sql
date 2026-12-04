-- Adds coord_source 'map_search_approx': a point found by a manual map search on the address.
-- Approximate, like 'pincode_approx'; better than a pincode estimate, not verified.
-- dbo.usp_apply_pincode_coords only writes rows whose source is NULL or 'pincode_approx',
-- so it never overwrites these.

ALTER TABLE dbo.warehouse DROP CONSTRAINT ck_warehouse_coord_source;

ALTER TABLE dbo.warehouse ADD CONSTRAINT ck_warehouse_coord_source
    CHECK (coord_source IN ('pincode_approx', 'map_search_approx', 'geocoded', 'surveyed'));
