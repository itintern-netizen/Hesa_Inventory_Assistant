-- Migration 022: multi-warehouse pilot readiness - real voice call records and the head office "Pilot" report.
--
-- * dbo.voice_call: one row per live call on the officer screen (a reconnect continues the same row).
--   Officer, home warehouse, language, start/end (UTC), how it ended, reconnects. No audio, no transcript.
-- * dbo.voice_call_turn: reply time per officer turn in ms, from the end of the officer's speech to the first
--   reply audio playing in the browser (reply_ms) and to the first audio leaving the server (sent_ms); tool
--   time. basis = 'speech_end' (measured from the end of speech) or 'tool_call' (no speech end seen).
-- * dbo.voice_call_product: products quoted during the call (from the quote card's SKU), and how often.
-- * dbo.voice_call_order: orders booked by a spoken yes during the call.
-- * Review by head office only: review_result correct | wrong_product | wrong_quantity | not_understood,
--   review_noise quiet | noisy. This is the only source of accuracy.
-- * app.usp_pilot_report: computed only from these rows and real orders (app_user.is_test = 0 and
--   sales_order.is_test = 0). NULL means "no data", never zero or an estimate. Dates are IST, inclusive.
-- Nothing existing is changed or deleted.

CREATE TABLE dbo.voice_call (
    call_id           INT IDENTITY(1,1) CONSTRAINT pk_voice_call PRIMARY KEY,
    user_id           INT NOT NULL CONSTRAINT fk_voice_call_user REFERENCES dbo.app_user (user_id),
    home_warehouse_id INT NULL CONSTRAINT fk_voice_call_wh REFERENCES dbo.warehouse (warehouse_id),
    language          VARCHAR(8) NULL,
    started_at        DATETIME2 NOT NULL CONSTRAINT df_voice_call_started DEFAULT SYSUTCDATETIME(),
    ended_at          DATETIME2 NULL,
    end_reason        VARCHAR(30) NULL,
    reconnects        INT NOT NULL CONSTRAINT df_voice_call_reconnects DEFAULT 0,
    review_result     VARCHAR(20) NULL CONSTRAINT ck_voice_call_review_result
                      CHECK (review_result IN ('correct', 'wrong_product', 'wrong_quantity', 'not_understood')),
    review_noise      VARCHAR(10) NULL CONSTRAINT ck_voice_call_review_noise CHECK (review_noise IN ('quiet', 'noisy')),
    reviewed_by       INT NULL CONSTRAINT fk_voice_call_reviewer REFERENCES dbo.app_user (user_id),
    reviewed_at       DATETIME2 NULL
);
CREATE INDEX ix_voice_call_started ON dbo.voice_call (started_at) INCLUDE (user_id, home_warehouse_id);

CREATE TABLE dbo.voice_call_turn (
    call_id   INT NOT NULL CONSTRAINT fk_voice_turn_call REFERENCES dbo.voice_call (call_id),
    turn_no   INT NOT NULL,
    reply_ms  INT NULL,
    sent_ms   INT NULL,
    tool_ms   INT NULL,
    basis     VARCHAR(12) NOT NULL CONSTRAINT ck_voice_turn_basis CHECK (basis IN ('speech_end', 'tool_call')),
    at        DATETIME2 NOT NULL CONSTRAINT df_voice_turn_at DEFAULT SYSUTCDATETIME(),
    CONSTRAINT pk_voice_call_turn PRIMARY KEY (call_id, turn_no)
);

CREATE TABLE dbo.voice_call_product (
    call_id     INT NOT NULL CONSTRAINT fk_voice_product_call REFERENCES dbo.voice_call (call_id),
    product_id  INT NOT NULL CONSTRAINT fk_voice_product_product REFERENCES dbo.product (product_id),
    times_asked INT NOT NULL CONSTRAINT df_voice_product_times DEFAULT 1,
    first_at    DATETIME2 NOT NULL CONSTRAINT df_voice_product_at DEFAULT SYSUTCDATETIME(),
    CONSTRAINT pk_voice_call_product PRIMARY KEY (call_id, product_id)
);

CREATE TABLE dbo.voice_call_order (
    call_id  INT NOT NULL CONSTRAINT fk_voice_order_call REFERENCES dbo.voice_call (call_id),
    order_id INT NOT NULL CONSTRAINT fk_voice_order_order REFERENCES dbo.sales_order (order_id),
    at       DATETIME2 NOT NULL CONSTRAINT df_voice_order_at DEFAULT SYSUTCDATETIME(),
    CONSTRAINT pk_voice_call_order PRIMARY KEY (call_id, order_id)
);
GO

DENY INSERT, UPDATE, DELETE ON dbo.voice_call TO app_executor;
DENY INSERT, UPDATE, DELETE ON dbo.voice_call_turn TO app_executor;
DENY INSERT, UPDATE, DELETE ON dbo.voice_call_product TO app_executor;
DENY INSERT, UPDATE, DELETE ON dbo.voice_call_order TO app_executor;
GO

-- ---------------------------------------------------------------- recording (the backend, during a call)

CREATE PROCEDURE app.usp_voice_call_start @user_id INT, @language VARCHAR(8) = NULL AS
BEGIN
    SET NOCOUNT ON;
    IF NOT EXISTS (SELECT 1 FROM dbo.app_user WHERE user_id = @user_id AND role = 'field_officer' AND is_active = 1)
        THROW 50950, 'Only an active field officer has voice calls.', 1;
    INSERT dbo.voice_call (user_id, home_warehouse_id, language)
    SELECT user_id, home_warehouse_id, LEFT(@language, 8) FROM dbo.app_user WHERE user_id = @user_id;
    SELECT CAST(SCOPE_IDENTITY() AS INT) AS call_id;
END
GO

-- A reconnect after a dropped connection continues the same call (within a day of its start).
CREATE PROCEDURE app.usp_voice_call_resume @user_id INT, @call_id INT AS
BEGIN
    SET NOCOUNT ON;
    UPDATE dbo.voice_call SET ended_at = NULL, end_reason = NULL, reconnects = reconnects + 1
    WHERE call_id = @call_id AND user_id = @user_id AND started_at >= DATEADD(DAY, -1, SYSUTCDATETIME());
    SELECT @@ROWCOUNT AS resumed;
END
GO

CREATE PROCEDURE app.usp_voice_call_turn
    @user_id INT, @call_id INT, @reply_ms INT, @sent_ms INT, @tool_ms INT, @basis VARCHAR(12)
AS
BEGIN
    SET NOCOUNT ON;
    SET XACT_ABORT ON;
    BEGIN TRANSACTION;
        DECLARE @n INT;
        SELECT @n = ISNULL(MAX(t.turn_no), 0) FROM dbo.voice_call c WITH (UPDLOCK, HOLDLOCK)
        LEFT JOIN dbo.voice_call_turn t ON t.call_id = c.call_id
        WHERE c.call_id = @call_id AND c.user_id = @user_id;
        IF @n IS NOT NULL AND @n < 2000
           AND (@reply_ms IS NULL OR @reply_ms BETWEEN 0 AND 600000)
           AND (@sent_ms IS NULL OR @sent_ms BETWEEN 0 AND 600000)
            INSERT dbo.voice_call_turn (call_id, turn_no, reply_ms, sent_ms, tool_ms, basis)
            VALUES (@call_id, @n + 1, @reply_ms, @sent_ms, @tool_ms,
                    CASE WHEN @basis = 'speech_end' THEN 'speech_end' ELSE 'tool_call' END);
    COMMIT TRANSACTION;
END
GO

CREATE PROCEDURE app.usp_voice_call_product @user_id INT, @call_id INT, @sku NVARCHAR(50) AS
BEGIN
    SET NOCOUNT ON;
    DECLARE @pid INT = (SELECT TOP (1) product_id FROM dbo.product WHERE sku_code = @sku);
    IF @pid IS NULL OR NOT EXISTS (SELECT 1 FROM dbo.voice_call WHERE call_id = @call_id AND user_id = @user_id)
        RETURN;
    UPDATE dbo.voice_call_product SET times_asked = times_asked + 1 WHERE call_id = @call_id AND product_id = @pid;
    IF @@ROWCOUNT = 0
        INSERT dbo.voice_call_product (call_id, product_id) VALUES (@call_id, @pid);
END
GO

CREATE PROCEDURE app.usp_voice_call_order @user_id INT, @call_id INT, @order_id INT AS
BEGIN
    SET NOCOUNT ON;
    IF EXISTS (SELECT 1 FROM dbo.voice_call WHERE call_id = @call_id AND user_id = @user_id)
       AND EXISTS (SELECT 1 FROM dbo.sales_order WHERE order_id = @order_id AND user_id = @user_id)
       AND NOT EXISTS (SELECT 1 FROM dbo.voice_call_order WHERE call_id = @call_id AND order_id = @order_id)
        INSERT dbo.voice_call_order (call_id, order_id) VALUES (@call_id, @order_id);
END
GO

CREATE PROCEDURE app.usp_voice_call_end @user_id INT, @call_id INT, @reason VARCHAR(30) AS
BEGIN
    SET NOCOUNT ON;
    UPDATE dbo.voice_call SET ended_at = SYSUTCDATETIME(), end_reason = LEFT(@reason, 30)
    WHERE call_id = @call_id AND user_id = @user_id;
END
GO

-- ---------------------------------------------------------------- head office

CREATE PROCEDURE app.usp_voice_call_review
    @user_id INT, @call_id INT, @result VARCHAR(20) = NULL, @noise VARCHAR(10) = NULL
AS
BEGIN
    SET NOCOUNT ON;
    IF NOT EXISTS (SELECT 1 FROM dbo.app_user WHERE user_id = @user_id AND role = 'head_office' AND is_active = 1)
        THROW 50801, 'Head office only.', 1;
    IF @result IS NOT NULL AND @result NOT IN ('correct', 'wrong_product', 'wrong_quantity', 'not_understood')
        THROW 50951, 'Unknown review result.', 1;
    IF @noise IS NOT NULL AND @noise NOT IN ('quiet', 'noisy')
        THROW 50952, 'Noise must be quiet or noisy.', 1;
    UPDATE dbo.voice_call
    SET review_result = ISNULL(@result, review_result), review_noise = ISNULL(@noise, review_noise),
        reviewed_by = @user_id, reviewed_at = SYSUTCDATETIME()
    WHERE call_id = @call_id;
    IF @@ROWCOUNT = 0
        THROW 50953, 'No such call.', 1;
    SELECT call_id, review_result, review_noise FROM dbo.voice_call WHERE call_id = @call_id;
END
GO

-- Pilot report for IST dates @from..@to (inclusive). Real officers and real orders only.
-- Set 1: one summary row (NULL = no data). Set 2: the calls, newest first (for review and the CSV).
CREATE PROCEDURE app.usp_pilot_report @user_id INT, @from DATE, @to DATE AS
BEGIN
    SET NOCOUNT ON;
    IF NOT EXISTS (SELECT 1 FROM dbo.app_user WHERE user_id = @user_id AND role = 'head_office' AND is_active = 1)
        THROW 50801, 'Head office only.', 1;
    IF @from IS NULL OR @to IS NULL OR @to < @from OR DATEDIFF(DAY, @from, @to) > 366
        THROW 50954, 'Pick a date range of at most one year.', 1;
    EXEC dbo.usp_order_expire_due_internal;

    -- IST day boundaries as UTC
    DECLARE @f DATETIME2 = DATEADD(MINUTE, -330, CAST(@from AS DATETIME2));
    DECLARE @t DATETIME2 = DATEADD(MINUTE, -330, CAST(DATEADD(DAY, 1, @to) AS DATETIME2));

    SELECT c.* INTO #calls
    FROM dbo.voice_call c JOIN dbo.app_user u ON u.user_id = c.user_id AND u.is_test = 0
    WHERE c.started_at >= @f AND c.started_at < @t;

    SELECT t.call_id, t.reply_ms INTO #turns
    FROM dbo.voice_call_turn t JOIN #calls c ON c.call_id = t.call_id
    WHERE t.basis = 'speech_end' AND t.reply_ms IS NOT NULL;

    SELECT o.order_id, o.status, o.order_type, o.home_warehouse_id INTO #orders
    FROM dbo.sales_order o JOIN dbo.app_user u ON u.user_id = o.user_id AND u.is_test = 0
    WHERE o.is_test = 0 AND o.created_at >= @f AND o.created_at < @t;

    DECLARE @median INT = (SELECT TOP (1) CAST(PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY reply_ms) OVER () AS INT) FROM #turns);

    SELECT
        NULLIF((SELECT COUNT(*) FROM #calls), 0) AS calls,
        NULLIF((SELECT COUNT(DISTINCT user_id) FROM #calls), 0) AS officers,
        NULLIF((SELECT COUNT(*) FROM (
            SELECT home_warehouse_id AS w FROM #calls WHERE home_warehouse_id IS NOT NULL
            UNION SELECT home_warehouse_id FROM #orders
            UNION SELECT i.warehouse_id FROM dbo.order_item i JOIN #orders o ON o.order_id = i.order_id) x), 0)
            AS warehouses,
        NULLIF((SELECT COUNT(*) FROM #turns), 0) AS timed_turns,
        @median AS median_reply_ms,
        (SELECT MAX(reply_ms) FROM #turns) AS slowest_reply_ms,
        NULLIF((SELECT COUNT(*) FROM #orders), 0) AS orders_booked,
        (SELECT COUNT(DISTINCT vo.order_id) FROM dbo.voice_call_order vo JOIN #calls c ON c.call_id = vo.call_id) AS voice_orders,
        (SELECT COUNT(*) FROM #orders WHERE status IN ('ready_for_delivery', 'dispatched', 'delivered')) AS approved,
        (SELECT COUNT(*) FROM #orders WHERE status = 'delivered') AS delivered,
        (SELECT COUNT(*) FROM #orders WHERE status = 'rejected') AS rejected,
        (SELECT COUNT(*) FROM #orders WHERE status IN ('pending_approval')) AS waiting_approval,
        (SELECT COUNT(*) FROM #orders WHERE status IN ('cancelled', 'expired')) AS cancelled_or_expired,
        (SELECT COUNT(*) FROM #orders WHERE order_type = 'split') AS split_orders,
        (SELECT COUNT(*) FROM #orders o WHERE EXISTS (SELECT 1 FROM dbo.order_item i
            WHERE i.order_id = o.order_id AND i.warehouse_id <> o.home_warehouse_id)) AS non_home_orders,
        (SELECT COUNT(*) FROM #calls WHERE review_result IS NOT NULL AND review_noise = 'quiet') AS reviewed_quiet,
        (SELECT COUNT(*) FROM #calls WHERE review_result = 'correct' AND review_noise = 'quiet') AS correct_quiet,
        (SELECT COUNT(*) FROM #calls WHERE review_result IS NOT NULL AND review_noise = 'noisy') AS reviewed_noisy,
        (SELECT COUNT(*) FROM #calls WHERE review_result = 'correct' AND review_noise = 'noisy') AS correct_noisy,
        (SELECT COUNT(*) FROM #calls WHERE review_result IS NULL OR review_noise IS NULL) AS not_reviewed;

    WITH t AS (
        SELECT call_id, COUNT(*) AS turns, MAX(reply_ms) AS slowest_ms,
               MAX(med) AS median_ms
        FROM (SELECT call_id, reply_ms,
                     CAST(PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY reply_ms) OVER (PARTITION BY call_id) AS INT) AS med
              FROM #turns) x
        GROUP BY call_id)
    SELECT c.call_id, u.name AS officer, w.name AS home_warehouse, c.language, c.started_at, c.ended_at,
           DATEDIFF(SECOND, c.started_at, c.ended_at) AS seconds, c.end_reason, c.reconnects,
           t.turns, t.median_ms, t.slowest_ms,
           (SELECT STRING_AGG(p.name + N' (SKU ' + p.sku_code + N')', N'; ') WITHIN GROUP (ORDER BY vp.first_at)
            FROM dbo.voice_call_product vp JOIN dbo.product p ON p.product_id = vp.product_id
            WHERE vp.call_id = c.call_id) AS products,
           (SELECT STRING_AGG(CAST(vo.order_id AS VARCHAR(12)), ', ') WITHIN GROUP (ORDER BY vo.order_id)
            FROM dbo.voice_call_order vo WHERE vo.call_id = c.call_id) AS orders,
           c.review_result, c.review_noise, c.reviewed_at
    FROM #calls c
    JOIN dbo.app_user u ON u.user_id = c.user_id
    LEFT JOIN dbo.warehouse w ON w.warehouse_id = c.home_warehouse_id
    LEFT JOIN t ON t.call_id = c.call_id
    ORDER BY c.started_at DESC;
END
GO

-- ---------------------------------------------------------------- split orders: each part, for head office
-- Read only. Each supplying warehouse's quantity, decision, part status and delivered amount (goods + its
-- delivery charge). No floor price.
CREATE PROCEDURE app.usp_head_office_order_parts @user_id INT, @order_id INT AS
BEGIN
    SET NOCOUNT ON;
    IF NOT EXISTS (SELECT 1 FROM dbo.app_user WHERE user_id = @user_id AND role = 'head_office' AND is_active = 1)
        THROW 50801, 'Head office only.', 1;
    SELECT i.part_no, w.name AS warehouse, i.qty, i.uom_code, i.line_total, i.delivery_rs,
           i.status AS part_status, a.decision, a.reason, a.decided_at
    FROM dbo.order_item i
    JOIN dbo.warehouse w ON w.warehouse_id = i.warehouse_id
    LEFT JOIN dbo.approval a ON a.order_id = i.order_id AND a.warehouse_id = i.warehouse_id
    WHERE i.order_id = @order_id
    ORDER BY i.part_no;
END
GO
