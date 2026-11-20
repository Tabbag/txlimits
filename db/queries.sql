-- Три запроса для отчёта (методичка 4). Выполнять в базе limits.

-- 1. Группировка: какие правила срабатывают чаще всего
SELECT r.code, r.title, COUNT(*) AS hits
FROM dbo.txn_reason tr JOIN dbo.[rule] r ON r.code = tr.rule_code
GROUP BY r.code, r.title
ORDER BY hits DESC;

-- 2. Соединение: клиенты, сумма одобренного за сегодня и остаток дневного лимита
SELECT c.code, c.name, c.daily_limit,
       COALESCE(SUM(CASE WHEN t.status = N'APPROVED' THEN t.amount END), 0) AS approved_today,
       c.daily_limit - COALESCE(SUM(CASE WHEN t.status = N'APPROVED' THEN t.amount END), 0) AS rest
FROM dbo.client c
LEFT JOIN dbo.txn t ON t.client_id = c.id
     AND CAST(DATEADD(HOUR, 2, t.ts_utc) AS DATE) = CAST(DATEADD(HOUR, 2, SYSUTCDATETIME()) AS DATE)
GROUP BY c.code, c.name, c.daily_limit
ORDER BY c.code;

-- 3. Фильтр по времени: решения за последние 6 часов по часам
SELECT DATEADD(HOUR, DATEDIFF(HOUR, 0, ts_utc), 0) AS hour_utc, status, COUNT(*) AS n
FROM dbo.txn
WHERE ts_utc >= DATEADD(HOUR, -6, SYSUTCDATETIME())
GROUP BY DATEADD(HOUR, DATEDIFF(HOUR, 0, ts_utc), 0), status
ORDER BY hour_utc, status;
