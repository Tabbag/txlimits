"""Проверка входящих данных: превращает «сырой» словарь (JSON или строку CSV) в Transaction.

Чистые функции: на вход - данные и текущее время, на выходе - объект или список ошибок.
Ошибка формата - это не решение по операции: такие записи не доходят до движка правил
и сохраняются в таблицу rejected_input с причиной.
"""
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from .domain import Client, Transaction

MAX_AMOUNT = Decimal("1000000000")
CODE_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
EXT_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")


def parse_amount(value):
    """Сумма строкой или числом; не больше двух знаков после запятой, запятая как разделитель тоже допустима."""
    if value is None or isinstance(value, bool):
        raise ValueError("сумма не указана")
    text = str(value).strip().replace(",", ".").replace(" ", "")
    try:
        amount = Decimal(text)
    except InvalidOperation:
        raise ValueError(f"сумма «{value}» не является числом") from None
    if not amount.is_finite():
        raise ValueError(f"сумма «{value}» не является числом")
    if amount <= 0:
        raise ValueError("сумма должна быть больше нуля")
    if amount != amount.quantize(Decimal("0.01")):
        raise ValueError("в сумме больше двух знаков после запятой")
    if amount > MAX_AMOUNT:
        raise ValueError("сумма больше 1 000 000 000")
    return amount.quantize(Decimal("0.01"))


def parse_ts(value):
    if not value:
        raise ValueError("не указано время операции")
    try:
        ts = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except ValueError:
        raise ValueError(f"время «{value}» не в формате ISO 8601") from None
    if ts.tzinfo is None:
        raise ValueError("во времени операции нет часового пояса")
    return ts


def check_transaction(raw, now=None, max_future_minutes=5, max_age_days=30):
    """Возвращает (Transaction | None, список ошибок). Собираются все ошибки сразу, а не первая."""
    now = now or datetime.now(timezone.utc)
    errors = []
    raw = raw if isinstance(raw, dict) else {}

    def text(key):
        v = raw.get(key)
        return v.strip() if isinstance(v, str) else ("" if v is None else str(v).strip())

    external_id = text("external_id")
    if not EXT_ID_RE.match(external_id):
        errors.append("идентификатор операции: 1-64 символа (латиница, цифры, _ . : -)")
    client_code = text("client_code").upper()
    if not CODE_RE.match(client_code):
        errors.append("код клиента: 1-32 символа (латиница, цифры, _ -)")
    amount = None
    try:
        amount = parse_amount(raw.get("amount"))
    except ValueError as exc:
        errors.append(str(exc))
    currency = text("currency").upper()
    if not re.fullmatch(r"[A-Z]{3}", currency):
        errors.append("валюта: три латинские буквы (RUB)")
    merchant = text("merchant")
    if not 1 <= len(merchant) <= 100:
        errors.append("получатель: от 1 до 100 символов")
    mcc = text("mcc")
    if not re.fullmatch(r"\d{4}", mcc):
        errors.append("MCC: четыре цифры")
    country = text("country").upper()
    if not re.fullmatch(r"[A-Z]{2}", country):
        errors.append("страна: две латинские буквы (RU)")
    ts = None
    try:
        ts = parse_ts(raw.get("ts"))
        if ts > now + timedelta(minutes=max_future_minutes):
            errors.append("время операции в будущем")
        elif ts < now - timedelta(days=max_age_days):
            errors.append(f"операция старше {max_age_days} дней")
    except ValueError as exc:
        errors.append(str(exc))

    if errors:
        return None, errors
    return Transaction(external_id, client_code, amount, currency, merchant, mcc, country, ts), []


def check_client(row):
    """Строка справочника клиентов (из 1С). Возвращает (Client | None, ошибки)."""
    errors = []
    code = (row.get("Код") or "").strip().upper()
    name = (row.get("Наименование") or "").strip()
    if not CODE_RE.match(code):
        errors.append("код клиента: 1-32 символа (латиница, цифры, _ -)")
    if not 1 <= len(name) <= 200:
        errors.append("наименование: от 1 до 200 символов")
    limits = {}
    for key, title in (("ЛимитОперации", "лимит операции"), ("ДневнойЛимит", "дневной лимит"),
                       ("МесячныйЛимит", "месячный лимит")):
        try:
            limits[key] = parse_amount(row.get(key))
        except ValueError as exc:
            errors.append(f"{title}: {exc}")
    if len(limits) == 3:
        if limits["ЛимитОперации"] > limits["ДневнойЛимит"]:
            errors.append("лимит операции больше дневного")
        if limits["ДневнойЛимит"] > limits["МесячныйЛимит"]:
            errors.append("дневной лимит больше месячного")
    blocked_text = (row.get("Заблокирован") or "").strip().lower()
    if blocked_text not in ("да", "нет", "1", "0", "true", "false", ""):
        errors.append(f"заблокирован: ожидается «Да» или «Нет», получено «{row.get('Заблокирован')}»")
    if errors:
        return None, errors
    return Client(code, name, limits["ЛимитОперации"], limits["ДневнойЛимит"], limits["МесячныйЛимит"],
                  blocked_text in ("да", "1", "true")), []
