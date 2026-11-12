from datetime import datetime, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from app.domain import Client, Rule
from app.repository import InMemoryRepository

TZ = ZoneInfo("Europe/Kaliningrad")
# «сейчас» во всех тестах фиксировано: 25.11.2026 12:00 по Калининграду (10:00 UTC)
NOW = datetime(2026, 11, 25, 10, 0, tzinfo=timezone.utc)

# те же правила, что в db/init.sql
RULES = [
    Rule("R01", "client_blocked", "Клиент заблокирован", "DECLINE", {}, 10),
    Rule("R02", "currency", "Только рубли", "DECLINE", {"allowed": ["RUB"]}, 20),
    Rule("R03", "per_tx_limit", "Лимит на одну операцию", "DECLINE", {}, 30),
    Rule("R04", "daily_limit", "Дневной лимит", "DECLINE", {}, 40),
    Rule("R05", "monthly_limit", "Месячный лимит", "DECLINE", {}, 50),
    Rule("R06", "mcc_blocklist", "Запрещённые категории", "DECLINE", {"mcc": ["7995", "6051", "4829"]}, 60),
    Rule("R07", "duplicate", "Повтор за 2 минуты", "DECLINE", {"window_sec": 120}, 70),
    Rule("R08", "velocity", "Не больше 3 операций в минуту", "DECLINE", {"window_sec": 60, "max_count": 3}, 80),
    Rule("R09", "night_amount", "Крупная сумма ночью", "REVIEW",
         {"from_hour": 0, "to_hour": 6, "min_amount": "30000.00"}, 90),
    Rule("R10", "country_list", "Страна повышенного риска", "REVIEW", {"countries": ["KP", "IR", "SY"]}, 100),
]

CLIENT = Client("CL-001", "ООО «Балтийский берег»", Decimal("50000.00"), Decimal("150000.00"), Decimal("1500000.00"))
SMALL = Client("CL-002", "ИП Смирнова А.В.", Decimal("15000.00"), Decimal("40000.00"), Decimal("400000.00"))
BLOCKED = Client("CL-009", "ООО «Закрыто»", Decimal("1000.00"), Decimal("1000.00"), Decimal("1000.00"), True)


def raw_tx(n=1, client="CL-001", amount="1000.00", ts=None, **kw):
    data = {"external_id": f"T-{n:05d}", "client_code": client, "amount": amount, "currency": "RUB",
            "merchant": "Пятёрочка", "mcc": "5411", "country": "RU", "ts": (ts or NOW).isoformat()}
    data.update(kw)
    return data


@pytest.fixture
def repo():
    return InMemoryRepository([CLIENT, SMALL, BLOCKED], RULES)
