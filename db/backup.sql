-- Полная резервная копия базы limits в папку backup проекта (том ./backup:/var/opt/mssql/backup).
BACKUP DATABASE limits TO DISK = N'/var/opt/mssql/backup/limits.bak' WITH INIT, FORMAT, NAME = N'limits full';
GO
RESTORE VERIFYONLY FROM DISK = N'/var/opt/mssql/backup/limits.bak';
GO
