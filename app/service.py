"""Сценарии сервиса. Всё внешнее (хранилище, время, часовой пояс) передаётся аргументами."""
import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import rules, validate
from .domain import Decision
from .repository import DuplicateExternalId

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Result:
    """Итог обработки: либо решение по операции, либо ошибки входных данных."""
    decision: Decision | None = None
    txn_id: int | None = None
    errors: tuple = ()
    duplicate_request: bool = False   # операция с таким идентификатором уже обработана
    conflict: bool = False            # идентификатор уже занят операцией с другими данными


FIELDS_RU = {"client_code": "клиент", "amount": "сумма", "currency": "валюта", "merchant": "получатель",
             "mcc": "MCC", "country": "страна", "ts": "время"}


def differences(stored, tx):
    """Поля, которыми повторный запрос отличается от уже принятой операции. Время сравнивается с
    точностью до секунды - так оно хранится в базе."""
    diff = [name for name in FIELDS_RU if name != "ts" and getattr(stored, name) != getattr(tx, name)]
    if abs((stored.ts - tx.ts).total_seconds()) >= 1:
        diff.append("ts")
    return [f"{FIELDS_RU[name]}: принято {getattr(stored, name)}, пришло {getattr(tx, name)}" for name in diff]


def process(raw, repo, tz=ZoneInfo("Europe/Kaliningrad"), now=None, source="api"):
    """Проверка данных -> блокировка клиента -> движок правил -> запись. Повторный запрос с тем же
    external_id не создаёт вторую операцию, а возвращает уже принятое решение; если данные запроса
    отличаются от принятой операции - это ошибка (conflict), а не повтор."""
    now = now or datetime.now(timezone.utc)
    tx, errors = validate.check_transaction(raw, now=now)
    if errors:
        repo.save_rejected(source, json.dumps(raw, ensure_ascii=False, default=str), "; ".join(errors))
        return Result(errors=tuple(errors))

    try:
        with repo.locked(tx.client_code) as client:
            existing = repo.find_txn(tx.external_id)
            if existing:
                return already_saved(existing, tx, raw, repo, source)
            if client is None:
                reason = f"клиент {tx.client_code} не найден в справочнике"
                repo.save_rejected(source, json.dumps(raw, ensure_ascii=False, default=str), reason)
                return Result(errors=(reason,))
            day_start, day_end, _ = rules.day_bounds(tx.ts, tz)
            month_start, month_end = rules.month_bounds(tx.ts, tz)
            ctx = rules.Context(
                client=client,
                spent_day=repo.spent(client.code, day_start, day_end),
                spent_month=repo.spent(client.code, month_start, month_end),
                recent=tuple(repo.recent(client.code, tx.ts - timedelta(days=1), tx.ts + timedelta(days=1))),
                tz=tz,
            )
            decision = rules.evaluate(tx, ctx, repo.rules())
            txn_id = repo.save_txn(tx, decision)
    except DuplicateExternalId:
        # Тот же номер одновременно пришёл от другого клиента (блокировки у клиентов разные), и та операция
        # записалась первой. Наша транзакция откачена; отвечаем так же, как на обычный повтор номера.
        existing = repo.find_txn(tx.external_id)
        if existing:
            return already_saved(existing, tx, raw, repo, source)
        reason = f"операция {tx.external_id} одновременно принимается другим запросом, повторите позже"
        repo.save_rejected(source, json.dumps(raw, ensure_ascii=False, default=str), reason)
        return Result(errors=(reason,), conflict=True)
    log.debug("операция %s клиента %s на %s: %s", tx.external_id, tx.client_code, tx.amount, decision.status)
    return Result(decision=decision, txn_id=txn_id)


def already_saved(existing, tx, raw, repo, source):
    """Номер операции уже занят: те же данные - повтор запроса, другие данные - ошибка (conflict)."""
    txn_id, decision, stored = existing
    diff = differences(stored, tx)
    if diff:
        reason = f"операция {tx.external_id} уже принята с другими данными (" + "; ".join(diff) + ")"
        repo.save_rejected(source, json.dumps(raw, ensure_ascii=False, default=str), reason)
        return Result(errors=(reason,), txn_id=txn_id, conflict=True)
    return Result(decision=decision, txn_id=txn_id, duplicate_request=True)


def import_clients(rows, repo, source="import1c"):
    """Справочник клиентов из 1С: новые добавляются, существующие обновляются по коду.
    Возвращает (добавлено, обновлено, список (номер строки, причина))."""
    added = updated = 0
    rejected = []
    seen = set()
    for line_no, row in rows:
        client, errors = validate.check_client(row)
        if client and client.code in seen:
            errors = [f"код {client.code} повторяется в файле"]
            client = None
        if errors:
            reason = "; ".join(errors)
            rejected.append((line_no, reason))
            repo.save_rejected(source, f"строка {line_no}: " + ";".join(str(v or "") for v in row.values()), reason)
            continue
        seen.add(client.code)
        if repo.upsert_client(client):
            added += 1
        else:
            updated += 1
    log.info("справочник клиентов: добавлено %s, обновлено %s, отклонено %s", added, updated, len(rejected))
    return added, updated, rejected
