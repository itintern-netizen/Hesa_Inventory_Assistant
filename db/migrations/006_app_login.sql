-- migrate:no-transaction
-- Restricted login for the app: may only EXECUTE procedures in schema `app`.
-- No table access, no dbo procedures. Password comes from .env (APP_DB_PASSWORD);
-- db/migrate.py generates it there if missing. The app must never use sa.
-- Azure SQL: use a contained user (CREATE USER ... WITH PASSWORD) instead of a login.

IF SUSER_ID(N'wh_app') IS NULL
    CREATE LOGIN wh_app WITH PASSWORD = '$(APP_DB_PASSWORD)',
        DEFAULT_DATABASE = inventory, CHECK_POLICY = ON, CHECK_EXPIRATION = OFF;
GO
IF USER_ID(N'wh_app') IS NULL
    CREATE USER wh_app FOR LOGIN wh_app WITH DEFAULT_SCHEMA = app;
GO
IF DATABASE_PRINCIPAL_ID(N'app_executor') IS NULL
    CREATE ROLE app_executor;
GO
GRANT EXECUTE ON SCHEMA::app TO app_executor;
ALTER ROLE app_executor ADD MEMBER wh_app;
