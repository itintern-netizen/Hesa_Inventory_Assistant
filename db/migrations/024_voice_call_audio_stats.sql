-- Migration 024: audio measurements per voice call, for the pilot evidence (head office Pilot rows and CSV).
--
-- New nullable columns on dbo.voice_call (NULL = not measured, never zero):
--   input_level_avg_db / input_level_min_db  average and lowest microphone level while the officer spoke (dBFS)
--   noise_db                                 estimated background noise measured before the call connected (dBFS)
--   noisy_mode                               1 if the call ran in "noisy place" mode (chosen, or switched on by the noise)
--   asked_again                              times the assistant had to ask the officer again
--   interruptions                            times the officer spoke over the assistant
-- Times and levels only: no audio, no transcript. app.usp_voice_call_end takes them as optional parameters (older
-- callers keep working); app.usp_pilot_report returns them in its call list. Nothing existing is changed or deleted.
-- Taken a verified backup first: backups/inventory_pre024_*.bak.

ALTER TABLE dbo.voice_call ADD
    input_level_avg_db DECIMAL(6,1) NULL,
    input_level_min_db DECIMAL(6,1) NULL,
    noise_db           DECIMAL(6,1) NULL,
    noisy_mode         BIT NULL,
    asked_again        INT NULL CONSTRAINT ck_voice_call_asked_again CHECK (asked_again IS NULL OR asked_again >= 0),
    interruptions      INT NULL CONSTRAINT ck_voice_call_interruptions CHECK (interruptions IS NULL OR interruptions >= 0);
GO

CREATE OR ALTER PROCEDURE app.usp_voice_call_end
    @user_id INT, @call_id INT, @reason VARCHAR(30),
    @avg_level_db DECIMAL(6,1) = NULL, @min_level_db DECIMAL(6,1) = NULL, @noise_db DECIMAL(6,1) = NULL,
    @noisy_mode BIT = NULL, @asked_again INT = NULL, @interruptions INT = NULL
AS
BEGIN
    SET NOCOUNT ON;
    UPDATE dbo.voice_call
    SET ended_at = SYSUTCDATETIME(), end_reason = LEFT(@reason, 30),
        input_level_avg_db = COALESCE(@avg_level_db, input_level_avg_db),
        input_level_min_db = COALESCE(@min_level_db, input_level_min_db),
        noise_db           = COALESCE(@noise_db, noise_db),
        noisy_mode         = COALESCE(@noisy_mode, noisy_mode),
        asked_again        = CASE WHEN @asked_again IS NULL THEN asked_again ELSE ISNULL(asked_again, 0) + @asked_again END,
        interruptions      = CASE WHEN @interruptions IS NULL THEN interruptions ELSE ISNULL(interruptions, 0) + @interruptions END
    WHERE call_id = @call_id AND user_id = @user_id;
END
GO

CREATE OR ALTER PROCEDURE app.usp_pilot_report @user_id INT, @from DATE, @to DATE AS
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
           c.review_result, c.review_noise, c.reviewed_at,
           c.input_level_avg_db, c.input_level_min_db, c.noise_db, c.noisy_mode, c.asked_again, c.interruptions
    FROM #calls c
    JOIN dbo.app_user u ON u.user_id = c.user_id
    LEFT JOIN dbo.warehouse w ON w.warehouse_id = c.home_warehouse_id
    LEFT JOIN t ON t.call_id = c.call_id
    ORDER BY c.started_at DESC;
END
GO
