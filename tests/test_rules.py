"""Движок правил: каждое правило на корректном, некорректном и граничном значении."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from app import rules
from app.domain import APPROVED, DECLINED, REVIEW, PastTx, Rule, Transaction
from tests.conftest import BLOCKED, CLIENT, NOW, RULES, TZ


def tx(amount="1000.00", ts=NOW, **kw):
    base = dict(external_id="T-1", client_code="CL-001", amount=Decimal(amount), currency="RUB", merchant="Пятёрочка",
                mcc="5411", country="RU", ts=ts)
    base.update(kw)
    return Transaction(**base)


def ctx(spent_day="0", spent_month="0", recent=(), client=CLIENT):
    return rules.Context(client, Decimal(spent_day), Decimal(spent_month), tuple(recent), TZ)


def codes(decision):
    return [h.rule_code for h in decision.hits]


def test_ordinary_operation_is_approved():
    d = rules.evaluate(tx(), ctx(), RULES)
    assert d.status == APPROVED and d.hits == ()


# ---------- лимит на операцию: 50 000,00 ----------

@pytest.mark.parametrize("amount, status", [("49999.99", APPROVED), ("50000.00", APPROVED), ("50000.01", DECLINED)])
def test_per_tx_limit_boundary(amount, status):
    d = rules.evaluate(tx(amount), ctx(), RULES)
    assert d.status == status
    assert ("R03" in codes(d)) is (status == DECLINED)


# ---------- дневной лимит 150 000,00: уже потрачено 120 000,00 ----------

@pytest.mark.parametrize("amount, status", [("29999.99", APPROVED), ("30000.00", APPROVED), ("30000.01", DECLINED)])
def test_daily_limit_boundary(amount, status):
    d = rules.evaluate(tx(amount), ctx(spent_day="120000.00"), RULES)
    assert d.status == status


def test_daily_limit_message_shows_what_is_left():
    d = rules.evaluate(tx("40000.00"), ctx(spent_day="120000.00"), RULES)
    assert d.hits[0].message == "превышен дневной лимит 150 000,00: доступно 30 000,00"


def test_daily_limit_fully_used():
    d = rules.evaluate(tx("0.01"), ctx(spent_day="150000.00"), RULES)
    assert d.status == DECLINED and codes(d) == ["R04"]


# ---------- месячный лимит 1 500 000,00 ----------

@pytest.mark.parametrize("spent, status", [("1499000.00", APPROVED), ("1499000.01", DECLINED)])
def test_monthly_limit_boundary(spent, status):
    assert rules.evaluate(tx("1000.00"), ctx(spent_month=spent), RULES).status == status


# ---------- прочие правила ----------

def test_blocked_client():
    d = rules.evaluate(tx("10.00"), ctx(client=BLOCKED), RULES)
    assert d.status == DECLINED and codes(d) == ["R01"]


@pytest.mark.parametrize("currency, status", [("RUB", APPROVED), ("USD", DECLINED), ("EUR", DECLINED)])
def test_currency(currency, status):
    assert rules.evaluate(tx(currency=currency), ctx(), RULES).status == status


@pytest.mark.parametrize("mcc, status", [
    ("5411", APPROVED), ("7995", DECLINED), ("6051", DECLINED), ("4829", DECLINED)])
def test_mcc_blocklist(mcc, status):
    assert rules.evaluate(tx(mcc=mcc), ctx(), RULES).status == status


def past(seconds_ago, amount="1000.00", merchant="Пятёрочка", status=APPROVED):
    return PastTx(NOW - timedelta(seconds=seconds_ago), Decimal(amount), merchant, status)


@pytest.mark.parametrize("recent, status", [
    ([past(120)], DECLINED),                     # ровно 2 минуты - ещё повтор
    ([past(121)], APPROVED),                     # 2 минуты и 1 секунда - уже нет
    ([past(30, amount="1000.01")], APPROVED),    # другая сумма
    ([past(30, merchant="ВкусВилл")], APPROVED),  # другой получатель
    ([past(30, status=DECLINED)], APPROVED),     # отклонённая не считается проведённой
    ([past(-30)], DECLINED),                     # проведённая на 30 с позже (пришла раньше) - тоже повтор
    ([past(-120)], DECLINED),
    ([past(-121)], APPROVED),
])
def test_duplicate(recent, status):
    d = rules.evaluate(tx(), ctx(recent=recent), RULES)
    assert d.status == status


@pytest.mark.parametrize("seconds, status", [
    ((10, 20, 30), DECLINED),         # 3 попытки за минуту - четвёртая отклоняется
    ((10, 20), APPROVED),             # третья проходит
    ((10, 20, 60), APPROVED),         # ровно 60 с назад - уже вне окна
    ((10, 20, 59), DECLINED),
    ((-10, -20, -30), DECLINED),      # три более поздние попытки пришли раньше - в окне уже 4
    ((-10, 20, 30), DECLINED),        # и с одной, и с другой стороны
    ((-60, 10, 20), APPROVED),        # ровно 60 с позже - вне окна
    ((30, 25, -35, -40), APPROVED),   # 5 попыток за 70 с, но в любом окне 60 с - не больше 3
    ((30, 25, -35, -29), DECLINED),   # окно [-30 с; +30 с) содержит 4 попытки
])
def test_velocity(seconds, status):
    recent = [past(s, amount=f"{100 + s}.00", merchant=f"М{s}") for s in seconds]
    assert rules.evaluate(tx(), ctx(recent=recent), RULES).status == status


def test_velocity_counts_declined_attempts_too():
    recent = [past(s, amount="99.00", merchant=f"М{s}", status=DECLINED) for s in (5, 10, 15)]
    d = rules.evaluate(tx(), ctx(recent=recent), RULES)
    assert codes(d) == ["R08"]


@pytest.mark.parametrize("local_time, amount, status", [
    ("00:00", "30000.00", REVIEW),     # начало ночи, ровно порог
    ("05:59", "45000.00", REVIEW),
    ("06:00", "45000.00", APPROVED),   # утро
    ("23:59", "45000.00", APPROVED),
    ("03:00", "29999.99", APPROVED),   # меньше порога
])
def test_night_amount(local_time, amount, status):
    h, m = map(int, local_time.split(":"))
    ts = datetime(2026, 11, 25, h, m, tzinfo=TZ).astimezone(timezone.utc)
    assert rules.evaluate(tx(amount, ts=ts), ctx(), RULES).status == status


def test_review_country():
    d = rules.evaluate(tx(country="IR"), ctx(), RULES)
    assert d.status == REVIEW and codes(d) == ["R10"]


# ---------- сочетание правил ----------

def test_decline_wins_over_review_and_all_reasons_are_kept():
    ts = datetime(2026, 11, 25, 2, 0, tzinfo=TZ)
    d = rules.evaluate(tx("60000.00", ts=ts, currency="USD", country="IR"), ctx(), RULES)
    assert d.status == DECLINED
    assert codes(d) == ["R02", "R03", "R09", "R10"]   # по приоритету


def test_disabled_rule_is_skipped():
    rules_off = [replace(r, enabled=False) if r.code == "R03" else r for r in RULES]
    assert rules.evaluate(tx("60000.00"), ctx(), rules_off).status == APPROVED


def test_rule_can_turn_decline_into_review():
    soft = [replace(r, action="REVIEW") if r.code == "R06" else r for r in RULES]
    assert rules.evaluate(tx(mcc="7995"), ctx(), soft).status == REVIEW


def test_rule_parameters_come_from_data():
    strict = [replace(r, params={"window_sec": 60, "max_count": 1}) if r.code == "R08" else r for r in RULES]
    d = rules.evaluate(tx(), ctx(recent=[past(10, amount="5.00", merchant="X")]), strict)
    assert codes(d) == ["R08"]


@pytest.mark.parametrize("rule, error", [
    (Rule("X", "unknown", "", "DECLINE"), "неизвестный вид"),
    (Rule("X", "velocity", "", "BLOCK"), "действие"),
    (Rule("X", "velocity", "", "DECLINE", {"window_sec": -1}), "window_sec"),
    (Rule("X", "velocity", "", "DECLINE", {"max_count": 0}), "max_count"),
])
def test_check_rule(rule, error):
    assert any(error in e for e in rules.check_rule(rule))


def test_seed_rules_are_valid():
    assert all(rules.check_rule(r) == [] for r in RULES)


# ---------- границы суток и месяца ----------

def test_day_bounds_use_local_midnight():
    ts = datetime(2026, 11, 25, 21, 59, 59, tzinfo=timezone.utc)   # 23:59:59 по Калининграду
    start, end, month = rules.day_bounds(ts, TZ)
    assert start == datetime(2026, 11, 25, tzinfo=TZ)
    assert end == datetime(2026, 11, 26, tzinfo=TZ)
    assert month == datetime(2026, 11, 1, tzinfo=TZ)


def test_day_bounds_next_local_day_starts_at_22_utc():
    ts = datetime(2026, 11, 25, 22, 0, 0, tzinfo=timezone.utc)      # 00:00 26.11 по Калининграду
    start, _, _ = rules.day_bounds(ts, TZ)
    assert start == datetime(2026, 11, 26, tzinfo=TZ)


def test_month_bounds_cover_whole_month_and_cross_the_year():
    assert rules.month_bounds(datetime(2026, 11, 25, 10, tzinfo=timezone.utc), TZ) == (
        datetime(2026, 11, 1, tzinfo=TZ), datetime(2026, 12, 1, tzinfo=TZ))
    assert rules.month_bounds(datetime(2026, 12, 31, 22, 30, tzinfo=timezone.utc), TZ) == (   # 01.01 00:30 местн.
        datetime(2027, 1, 1, tzinfo=TZ), datetime(2027, 2, 1, tzinfo=TZ))
