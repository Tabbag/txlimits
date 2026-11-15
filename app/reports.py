"""Запросы для отчётов, веб-панели и выгрузки в 1С. Только чтение, только параметры %s.

Три запроса из задания методички 4:
- группировка: decline_reasons - какие правила чаще всего отклоняют операции;
- соединение: clients_day - клиенты с суммой одобренного за сутки и остатком дневного лимита;
- фильтр по времени: hourly - операции за последние N часов по часам и статусам.
"""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal


def decline_reasons(repo, since: datetime):
    return repo.query(
        "SELECT r.code, r.title, COUNT(*) AS hits, SUM(CASE WHEN tr.action = N'DECLINE' THEN 1 ELSE 0 END) AS declines "
        "FROM dbo.txn_reason tr JOIN dbo.[rule] r ON r.code = tr.rule_code JOIN dbo.txn t ON t.id = tr.txn_id "
        "WHERE t.ts_utc >= %s GROUP BY r.code, r.title ORDER BY hits DESC, r.code",
        (since.astimezone(timezone.utc).replace(tzinfo=None),))


def clients_day(repo, day: date):
    rows = repo.query(
        "SELECT c.code, c.name, c.per_tx_limit, c.daily_limit, c.monthly_limit, c.blocked, "
        "COALESCE(v.total, 0) AS total, COALESCE(v.approved, 0) AS approved, COALESCE(v.declined, 0) AS declined, "
        "COALESCE(v.review, 0) AS review, COALESCE(v.approved_amount, 0) AS approved_amount "
        "FROM dbo.client c LEFT JOIN dbo.v_client_day v ON v.code = c.code AND v.local_day = %s "
        "ORDER BY c.code", (day,))
    for r in rows:
        r["approved_amount"] = Decimal(r["approved_amount"])
        r["rest_day"] = max(r["daily_limit"] - r["approved_amount"], Decimal("0"))
        r["used_pct"] = int(r["approved_amount"] * 100 / r["daily_limit"]) if r["daily_limit"] else 0
    return rows


def hourly(repo, hours=24, now=None):
    now = now or datetime.now(timezone.utc)
    since = (now - timedelta(hours=hours)).replace(tzinfo=None)
    return repo.query(
        "SELECT DATEADD(HOUR, DATEDIFF(HOUR, 0, ts_utc), 0) AS hour_utc, "
        "SUM(CASE WHEN status = N'APPROVED' THEN 1 ELSE 0 END) AS approved, "
        "SUM(CASE WHEN status = N'DECLINED' THEN 1 ELSE 0 END) AS declined, "
        "SUM(CASE WHEN status = N'REVIEW' THEN 1 ELSE 0 END) AS review "
        "FROM dbo.txn WHERE ts_utc >= %s GROUP BY DATEADD(HOUR, DATEDIFF(HOUR, 0, ts_utc), 0) ORDER BY hour_utc",
        (since,))


def totals(repo):
    return repo.query(
        "SELECT status, COUNT(*) AS n, SUM(amount) AS amount FROM dbo.txn GROUP BY status ORDER BY status")


def transactions(repo, status=None, client=None, limit=200):
    where, params = [], []
    if status:
        where.append("t.status = %s")
        params.append(status)
    if client:
        where.append("c.code = %s")
        params.append(client)
    sql = ("SELECT TOP (%s) t.id, t.external_id, c.code AS client, t.amount, t.currency, t.merchant, t.mcc, t.country, "
           "t.ts_utc, t.status, "
           "STUFF((SELECT N'; ' + tr.rule_code + N': ' + tr.message FROM dbo.txn_reason tr WHERE tr.txn_id = t.id "
           "ORDER BY tr.rule_code FOR XML PATH(''), TYPE).value('.', 'NVARCHAR(MAX)'), 1, 2, N'') AS reasons "
           "FROM dbo.txn t JOIN dbo.client c ON c.id = t.client_id "
           + ("WHERE " + " AND ".join(where) + " " if where else "") + "ORDER BY t.ts_utc DESC, t.id DESC")
    return repo.query(sql, tuple([limit] + params))


def rejected(repo, limit=100):
    return repo.query("SELECT TOP (%s) id, received_at, source, raw, reason FROM dbo.rejected_input ORDER BY id DESC",
                      (limit,))


def summary_for_1c(repo, day: date):
    """Строки сводки для 1С (колонки exchange.SUMMARY_COLUMNS)."""
    return [{"Код": r["code"], "Наименование": r["name"], "Дата": day.strftime("%d.%m.%Y"), "Операций": r["total"],
             "Одобрено": r["approved"], "Отклонено": r["declined"], "НаПроверке": r["review"],
             "СуммаОдобренных": r["approved_amount"], "ОстатокДневногоЛимита": r["rest_day"]}
            for r in clients_day(repo, day)]
