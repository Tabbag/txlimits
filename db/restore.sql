-- Восстановление базы limits из backup/limits.bak. Открытые соединения закрываются.
USE master;
GO
ALTER DATABASE limits SET SINGLE_USER WITH ROLLBACK IMMEDIATE;
GO
RESTORE DATABASE limits FROM DISK = N'/var/opt/mssql/backup/limits.bak' WITH REPLACE;
GO
ALTER DATABASE limits SET MULTI_USER;
GO
