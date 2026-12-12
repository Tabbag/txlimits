"""Сценарии сервиса. Всё внешнее (хранилище, время, часовой пояс) передаётся аргументами."""
import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import rules, validate
from .domain import Decision

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Result:
    """Итог обработки: либо решение по операции, либо ошибки входных данных."""
    decision: Decision | None = None
    txn_id: int | None = None
    errors: tuple = ()
    duplicate_request: bool = False   # операция с таким идентификатором уже обработана


def process(raw, repo, tz=ZoneInfo("Europe/Kaliningrad"), now=None, source="api"):
    """Проверка данных -> блокировка клиента -> движок правил -> запись. Повторный запрос с тем же
    external_id не создаёт вторую операцию, а возвращает уже принятое решение."""
    now = now or datetime.now(timezone.utc)
    tx, errors = validate.check_transaction(raw, now=now)
    if errors:
        repo.save_rejected(source, json.dumps(raw, ensure_ascii=False, default=str), "; ".join(errors))
        return Result(errors=tuple(errors))

    with repo.locked(tx.client_code) as client:
        existing = repo.find_txn(tx.external_id)
        if existing:
            return Result(decision=existing[1], txn_id=existing[0], duplicate_request=True)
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
    log.debug("операция %s клиента %s на %s: %s", tx.external_id, tx.client_code, tx.amount, decision.status)
    return Result(decision=decision, txn_id=txn_id)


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
