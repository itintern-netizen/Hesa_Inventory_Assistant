-- Three TEST field officers. Phones use +9100000000NN, which no Indian mobile number can be.
-- Dahod (Gujarat) and Jhabua (Madhya Pradesh) face each other across the state border,
-- for cross-state search tests. Palwancha (Telangana) is near the Andhra Pradesh border.
-- PINs are set afterwards by db/set_test_pins.py and kept only in .env.

DECLARE @officer TABLE (name NVARCHAR(150), phone VARCHAR(16), warehouse NVARCHAR(200));
INSERT @officer VALUES
    (N'TEST Officer 1 (Dahod)',    '+910000000001', N'GJ-Dahod'),
    (N'TEST Officer 2 (Jhabua)',   '+910000000002', N'MP-Jhabua-Kishanpuri'),
    (N'TEST Officer 3 (Palwancha)','+910000000003', N'TG-Kothagudem-Palwancha');

IF (SELECT COUNT(*) FROM @officer o JOIN dbo.warehouse w ON w.name = o.warehouse) <> 3
    THROW 50401, 'A TEST officer home warehouse was not found by name.', 1;

INSERT dbo.app_user (name, phone, role, home_warehouse_id, is_test)
SELECT o.name, o.phone, 'field_officer', w.warehouse_id, 1
FROM @officer o JOIN dbo.warehouse w ON w.name = o.warehouse;
