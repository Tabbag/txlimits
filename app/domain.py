"""Предметные объекты. Не зависят ни от базы, ни от сети, ни от веб-фреймворка.

Деньги - только Decimal с двумя знаками: float на суммах вроде 0.1 + 0.2 даёт ошибку округления,
а на границе лимита это меняет решение.
"""
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

APPROVED = "APPROVED"
DECLINED = "DECLINED"
REVIEW = "REVIEW"
STATUSES = (APPROVED, DECLINED, REVIEW)

DECLINE = "DECLINE"
FLAG = "REVIEW"
ACTIONS = (DECLINE, FLAG)


@dataclass(frozen=True)
class Client:
    code: str
    name: str
    per_tx_limit: Decimal
    daily_limit: Decimal
    monthly_limit: Decimal
    blocked: bool = False


@dataclass(frozen=True)
class Transaction:
    external_id: str
    client_code: str
    amount: Decimal
    currency: str
    merchant: str
    mcc: str
    country: str
    ts: datetime          # всегда с часовым поясом


@dataclass(frozen=True)
class PastTx:
    """Предыдущая операция клиента - то, что движку нужно знать о прошлом."""
    ts: datetime
    amount: Decimal
    merchant: str
    status: str


@dataclass(frozen=True)
class Rule:
    code: str
    kind: str
    title: str
    action: str
    params: dict = field(default_factory=dict)
    priority: int = 100
    enabled: bool = True


@dataclass(frozen=True)
class Hit:
    """Сработавшее правило: код, действие и понятная оператору причина."""
    rule_code: str
    action: str
    message: str


@dataclass(frozen=True)
class Decision:
    status: str
    hits: tuple = ()

    @property
    def reasons(self):
        return [f"{h.rule_code}: {h.message}" for h in self.hits]


class UnknownClient(Exception):
    """Операция пришла для клиента, которого нет в справочнике."""
