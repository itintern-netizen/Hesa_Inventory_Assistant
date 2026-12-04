-- Schema `app` holds the only procedures the app login may run.
-- Admin procedures stay in dbo and are not granted to the app.

CREATE SCHEMA app;
GO

-- Phone (E.164) -> officer and home warehouse, plus what the app needs to check the PIN.
-- Returns no row for an unknown or inactive phone.
CREATE PROCEDURE app.usp_resolve_officer @phone VARCHAR(16) AS
BEGIN
    SET NOCOUNT ON;
    SELECT u.user_id, u.name, u.role, u.is_test,
           u.pin_hash, u.pin_salt, u.pin_iterations, u.pin_locked_until,
           w.warehouse_id AS home_warehouse_id, w.name AS home_warehouse,
           w.district, w.state, w.pincode,
           w.latitude, w.longitude, w.coord_source
    FROM dbo.app_user u
    LEFT JOIN dbo.warehouse w ON w.warehouse_id = u.home_warehouse_id
    WHERE u.phone = @phone AND u.is_active = 1;
END
GO

-- Record a PIN check. Five failures in a row lock the PIN for 15 minutes.
-- Returns whether the officer may proceed.
CREATE PROCEDURE app.usp_record_pin_attempt @user_id INT, @success BIT AS
BEGIN
    SET NOCOUNT ON;
    DECLARE @max_failures INT = 5, @lock_minutes INT = 15;

    UPDATE dbo.app_user SET
        -- The count restarts when a lock is set, so the next lock needs five new failures.
        pin_failed_count = CASE
            WHEN @success = 1 OR pin_failed_count + 1 >= @max_failures THEN 0
            ELSE pin_failed_count + 1 END,
        pin_locked_until = CASE
            WHEN @success = 0 AND pin_failed_count + 1 >= @max_failures
                THEN DATEADD(MINUTE, @lock_minutes, SYSUTCDATETIME())
            WHEN @success = 1 THEN NULL
            ELSE pin_locked_until END
    WHERE user_id = @user_id AND is_active = 1
      AND (pin_locked_until IS NULL OR pin_locked_until <= SYSUTCDATETIME());

    SELECT CAST(CASE WHEN @success = 1 AND @@ROWCOUNT = 1 THEN 1 ELSE 0 END AS BIT) AS allowed;
END
GO

-- Admin only: store a PIN hash made in Python.
CREATE PROCEDURE dbo.usp_set_officer_pin
    @user_id INT, @pin_hash VARBINARY(32), @pin_salt VARBINARY(16), @pin_iterations INT AS
BEGIN
    SET NOCOUNT ON;
    UPDATE dbo.app_user SET pin_hash = @pin_hash, pin_salt = @pin_salt,
        pin_iterations = @pin_iterations, pin_failed_count = 0, pin_locked_until = NULL
    WHERE user_id = @user_id;
    IF @@ROWCOUNT <> 1 THROW 50501, 'No such user.', 1;
END
