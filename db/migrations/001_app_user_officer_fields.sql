-- Officer identity: unique phone, home warehouse, hashed PIN, TEST label.
-- The PIN is hashed in Python (PBKDF2-SHA256); SQL stores hash, salt and iteration count only.

IF EXISTS (SELECT 1 FROM dbo.app_user WHERE phone IS NULL)
    THROW 50101, 'app_user has rows with no phone. Fix them before this migration.', 1;
GO

ALTER TABLE dbo.app_user ALTER COLUMN phone VARCHAR(16) NOT NULL;

ALTER TABLE dbo.app_user ADD
    home_warehouse_id INT NULL CONSTRAINT fk_app_user_home_warehouse REFERENCES dbo.warehouse,
    pin_hash          VARBINARY(32) NULL,
    pin_salt          VARBINARY(16) NULL,
    pin_iterations    INT NULL,
    pin_failed_count  INT NOT NULL CONSTRAINT df_app_user_pin_failed DEFAULT 0,
    pin_locked_until  DATETIME2 NULL,
    is_active         BIT NOT NULL CONSTRAINT df_app_user_active DEFAULT 1,
    is_test           BIT NOT NULL CONSTRAINT df_app_user_test DEFAULT 0,
    created_at        DATETIME2 NOT NULL CONSTRAINT df_app_user_created DEFAULT SYSUTCDATETIME();
GO

ALTER TABLE dbo.app_user ADD
    -- E.164 form, e.g. +919876543210. Normalise in the app before calling procedures.
    CONSTRAINT uq_app_user_phone UNIQUE (phone),
    CONSTRAINT ck_app_user_phone CHECK (phone LIKE '+[1-9]%' AND phone NOT LIKE '_%[^0-9]%'
                                        AND LEN(phone) BETWEEN 9 AND 16),
    CONSTRAINT ck_app_user_officer_home CHECK (role <> 'field_officer' OR home_warehouse_id IS NOT NULL),
    CONSTRAINT ck_app_user_pin_all_or_none CHECK (
        (pin_hash IS NULL AND pin_salt IS NULL AND pin_iterations IS NULL) OR
        (DATALENGTH(pin_hash) = 32 AND DATALENGTH(pin_salt) = 16 AND pin_iterations >= 100000)),
    CONSTRAINT ck_app_user_pin_failed CHECK (pin_failed_count >= 0),
    -- Test rows must say TEST in their name, so they are never mistaken for real people.
    CONSTRAINT ck_app_user_test_label CHECK (is_test = 0 OR name LIKE 'TEST %');
