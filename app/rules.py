"""Движок правил.

Правило - это данные: вид (kind), параметры (params), действие (DECLINE или REVIEW), приоритет и
признак «включено». Они хранятся в таблице dbo.rule, их можно менять без изменения кода.
Код содержит только «виды» правил - чистые функции. Каждая получает операцию, контекст (клиент и
его история) и параметры и возвращает причину срабатывания или None.

Итог: хотя бы одно DECLINE - операция отклонена; иначе хотя бы одно REVIEW - на проверку
оператору; иначе одобрена. Причины собираются все, а не только первая.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from .domain import ACTIONS, APPROVED, DECLINE, DECLINED, FLAG, REVIEW, Client, Decision, Hit, Rule, Transaction


@dataclass(frozen=True)
class Context:
    client: Client
    spent_day: Decimal      # сумма одобренных операций за местные сутки операции
    spent_month: Decimal    # то же за весь календарный месяц операции, включая более поздние операции
    recent: tuple           # PastTx за сутки до и сутки после времени операции (для частоты и повторов)
    tz: ZoneInfo


def money(x):
    return f"{x:,.2f}".replace(",", " ").replace(".", ",")


# ---------- виды правил ----------

def client_blocked(tx: Transaction, ctx: Context, p: dict):
    if ctx.client.blocked:
        return "клиент заблокирован"
    return None


def currency(tx, ctx, p):
    allowed = p.get("allowed", ["RUB"])
    if tx.currency not in allowed:
        return f"валюта {tx.currency} не принимается (разрешено: {', '.join(allowed)})"
    return None


def per_tx_limit(tx, ctx, p):
    if tx.amount > ctx.client.per_tx_limit:
        return f"сумма {money(tx.amount)} больше лимита операции {money(ctx.client.per_tx_limit)}"
    return None


def daily_limit(tx, ctx, p):
    total = ctx.spent_day + tx.amount
    if total > ctx.client.daily_limit:
        rest = max(ctx.client.daily_limit - ctx.spent_day, Decimal("0"))
        return f"превышен дневной лимит {money(ctx.client.daily_limit)}: доступно {money(rest)}"
    return None


def monthly_limit(tx, ctx, p):
    total = ctx.spent_month + tx.amount
    if total > ctx.client.monthly_limit:
        rest = max(ctx.client.monthly_limit - ctx.spent_month, Decimal("0"))
        return f"превышен месячный лимит {money(ctx.client.monthly_limit)}: доступно {money(rest)}"
    return None


def mcc_blocklist(tx, ctx, p):
    if tx.mcc in p.get("mcc", []):
        return f"категория получателя MCC {tx.mcc} запрещена"
    return None


def duplicate(tx, ctx, p):
    """Та же сумма тому же получателю, уже одобренная не дальше window_sec секунд от операции - раньше или
    позже неё: операции могут приходить не в порядке времени."""
    window = timedelta(seconds=int(p.get("window_sec", 120)))
    for past in ctx.recent:
        if (past.status == APPROVED and past.amount == tx.amount and past.merchant == tx.merchant
                and abs(tx.ts - past.ts) <= window):
            return f"повтор: {money(tx.amount)} получателю «{tx.merchant}» уже проведено {past.ts:%H:%M:%S}"
    return None


def velocity(tx, ctx, p):
    """Не больше max_count попыток в любом окне длиной window_sec секунд (считаются все попытки, включая
    отклонённые). Проверяются все окна, в которые попадает операция, - и с более ранними, и с более поздними
    попытками: иначе серию, присланную в обратном порядке времени, правило не видит."""
    window = timedelta(seconds=int(p.get("window_sec", 60)))
    max_count = int(p.get("max_count", 3))
    times = sorted([past.ts for past in ctx.recent if abs(tx.ts - past.ts) < window] + [tx.ts])
    count = max(sum(1 for t in times if start <= t < start + window)
                for start in times if start <= tx.ts < start + window)
    if count > max_count:
        return f"слишком часто: {count} операций за {window.seconds} с (не больше {max_count})"
    return None


def night_amount(tx, ctx, p):
    local = tx.ts.astimezone(ctx.tz)
    start, end = int(p.get("from_hour", 0)), int(p.get("to_hour", 6))
    if start <= local.hour < end and tx.amount >= Decimal(str(p.get("min_amount", "30000"))):
        return f"крупная сумма ночью ({local:%H:%M}, {money(tx.amount)})"
    return None


def country_list(tx, ctx, p):
    if tx.country in p.get("countries", []):
        return f"операция в стране {tx.country} требует проверки"
    return None


KINDS = {
    "client_blocked": client_blocked,
    "currency": currency,
    "per_tx_limit": per_tx_limit,
    "daily_limit": daily_limit,
    "monthly_limit": monthly_limit,
    "mcc_blocklist": mcc_blocklist,
    "duplicate": duplicate,
    "velocity": velocity,
    "night_amount": night_amount,
    "country_list": country_list,
}


def check_rule(rule: Rule):
    """Ошибки в описании правила (неизвестный вид, неверное действие, неверные параметры)."""
    errors = []
    if rule.kind not in KINDS:
        errors.append(f"неизвестный вид правила {rule.kind}")
    if rule.action not in ACTIONS:
        errors.append(f"действие должно быть {' или '.join(ACTIONS)}")
    p = rule.params if isinstance(rule.params, dict) else {}
    for key in ("window_sec", "max_count", "from_hour", "to_hour"):
        if key in p and (not isinstance(p[key], int) or p[key] < 0):
            errors.append(f"параметр {key} должен быть целым неотрицательным")
    if rule.kind == "velocity" and p.get("max_count", 3) < 1:
        errors.append("max_count должен быть не меньше 1")
    return errors


def evaluate(tx: Transaction, ctx: Context, rules):
    """Применяет включённые правила по возрастанию приоритета и возвращает Decision."""
    hits = []
    for rule in sorted((r for r in rules if r.enabled), key=lambda r: (r.priority, r.code)):
        message = KINDS[rule.kind](tx, ctx, rule.params)
        if message:
            hits.append(Hit(rule.code, rule.action, message))
    if any(h.action == DECLINE for h in hits):
        status = DECLINED
    elif any(h.action == FLAG for h in hits):
        status = REVIEW
    else:
        status = APPROVED
    return Decision(status, tuple(hits))


def day_bounds(ts: datetime, tz: ZoneInfo):
    """Начало местных суток и месяца операции и конец суток - в UTC, для запросов к базе."""
    local = ts.astimezone(tz)
    day_start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    month_start = day_start.replace(day=1)
    return day_start, day_start + timedelta(days=1), month_start


def month_bounds(ts: datetime, tz: ZoneInfo):
    """Начало и конец местного календарного месяца операции. Месячный расход считается за весь месяц, а не
    только до времени операции: иначе операция задним числом не видит более поздних и лимит превышается."""
    start = ts.astimezone(tz).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    end = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
    return start, end
