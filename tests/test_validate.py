"""Проверка входных данных: корректные, некорректные и граничные значения."""
from datetime import timedelta
from decimal import Decimal

import pytest

from app import validate
from tests.conftest import NOW, raw_tx


@pytest.mark.parametrize("text, expected", [
    ("0.01", "0.01"),                    # минимальная сумма
    ("1000000000", "1000000000.00"),     # ровно максимум
    ("1 500,50", "1500.50"),             # пробел и запятая из русской записи
    (1500, "1500.00"),
    ("10.5", "10.50"),
])
def test_amount_accepted(text, expected):
    assert validate.parse_amount(text) == Decimal(expected)


@pytest.mark.parametrize("text, message", [
    ("0", "больше нуля"),
    ("0.00", "больше нуля"),
    ("-0.01", "больше нуля"),
    ("1000000000.01", "больше 1 000 000 000"),   # на копейку больше максимума
    ("100.005", "двух знаков"),
    ("abc", "не является числом"),
    ("NaN", "не является числом"),
    ("", "не является числом"),
    (None, "не указана"),
    (True, "не указана"),
])
def test_amount_rejected(text, message):
    with pytest.raises(ValueError, match=message):
        validate.parse_amount(text)


def test_valid_transaction():
    tx, errors = validate.check_transaction(raw_tx(amount="15000.00"), now=NOW)
    assert errors == []
    assert tx.amount == Decimal("15000.00") and tx.client_code == "CL-001" and tx.ts == NOW


def test_codes_are_normalized():
    tx, errors = validate.check_transaction(raw_tx(client="cl-001", currency="rub", country="ru"), now=NOW)
    assert errors == [] and tx.client_code == "CL-001" and tx.currency == "RUB" and tx.country == "RU"


def test_all_errors_are_collected_at_once():
    raw = raw_tx(amount="-5", currency="РУБ", mcc="54", country="RUS", merchant="")
    tx, errors = validate.check_transaction(raw, now=NOW)
    assert tx is None
    assert len(errors) == 5


@pytest.mark.parametrize("shift, ok", [
    (timedelta(minutes=5), True),                   # ровно на границе допуска часов
    (timedelta(minutes=5, seconds=1), False),       # на секунду позже - «из будущего»
    (-timedelta(days=30), True),
    (-timedelta(days=30, seconds=1), False),        # старше 30 дней
])
def test_time_window(shift, ok):
    _, errors = validate.check_transaction(raw_tx(ts=NOW + shift), now=NOW)
    assert (errors == []) is ok


def test_time_without_zone_is_rejected():
    _, errors = validate.check_transaction(raw_tx(ts=None) | {"ts": "2026-11-25T12:00:00"}, now=NOW)
    assert errors == ["во времени операции нет часового пояса"]


def test_not_a_dict_gives_errors_not_crash():
    tx, errors = validate.check_transaction("мусор", now=NOW)
    assert tx is None and errors


def client_row(**kw):
    row = {"Код": "CL-100", "Наименование": "ООО «Тест»", "ЛимитОперации": "1000.00", "ДневнойЛимит": "5000.00",
           "МесячныйЛимит": "50000.00", "Заблокирован": "Нет"}
    row.update(kw)
    return row


def test_client_row_ok():
    client, errors = validate.check_client(client_row(Заблокирован="Да"))
    assert errors == [] and client.blocked and client.daily_limit == Decimal("5000.00")


@pytest.mark.parametrize("change, message", [
    ({"ЛимитОперации": "6000.00"}, "лимит операции больше дневного"),
    ({"МесячныйЛимит": "4999.99"}, "дневной лимит больше месячного"),
    ({"ДневнойЛимит": "0"}, "дневной лимит: сумма должна быть больше нуля"),
    ({"Код": ""}, "код клиента"),
    ({"Заблокирован": "может быть"}, "заблокирован"),
])
def test_client_row_rejected(change, message):
    client, errors = validate.check_client(client_row(**change))
    assert client is None and any(message in e for e in errors)


def test_client_limits_may_be_equal():
    client, errors = validate.check_client(client_row(ЛимитОперации="5000.00", МесячныйЛимит="5000.00"))
    assert errors == [] and client is not None
