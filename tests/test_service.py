"""Сервис на хранилище в памяти: множественные операции, повторы, границы суток, гонка."""
import threading
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from hypothesis import given, settings
from hypothesis import strategies as st

from app import service, simulate
from app.domain import APPROVED, DECLINED, Client
from app.repository import InMemoryRepository
from tests.conftest import CLIENT, NOW, RULES, SMALL, TZ, raw_tx


def run(repo, raw, now=NOW):
    return service.process(raw, repo, tz=TZ, now=now)


def test_series_reaches_daily_limit_exactly(repo):
    # CL-002: на операцию 15 000, в день 40 000. 15 000 + 15 000 + 10 000 = ровно 40 000
    amounts = ["15000.00", "15000.00", "10000.00", "0.01"]
    statuses = []
    for i, a in enumerate(amounts):
        ts = NOW - timedelta(hours=3) + timedelta(minutes=10 * i)
        statuses.append(run(repo, raw_tx(i, client="CL-002", amount=a, ts=ts, merchant=f"М{i}")).decision.status)
    assert statuses == [APPROVED, APPROVED, APPROVED, DECLINED]


def test_declined_operation_does_not_use_limit(repo):
    run(repo, raw_tx(1, client="CL-002", amount="15000.00", ts=NOW - timedelta(hours=2)))
    run(repo, raw_tx(2, client="CL-002", amount="15000.01", ts=NOW - timedelta(hours=1)))   # больше лимита операции
    third = run(repo, raw_tx(3, client="CL-002", amount="15000.00", merchant="М3"))
    assert third.decision.status == APPROVED
    assert repo.spent("CL-002", NOW - timedelta(days=1), NOW + timedelta(seconds=1)) == Decimal("30000.00")


def test_new_local_day_resets_daily_limit(repo):
    late = datetime(2026, 11, 24, 23, 50, tzinfo=TZ)
    for i in range(3):
        run(repo, raw_tx(i, client="CL-002", amount="13333.33", ts=late + timedelta(minutes=2 * i), merchant=f"М{i}"),
            now=NOW)
    same_day = run(repo, raw_tx(10, client="CL-002", amount="1.00", ts=late + timedelta(minutes=9)))
    next_day = run(repo, raw_tx(11, client="CL-002", amount="1.00", ts=datetime(2026, 11, 25, 0, 0, tzinfo=TZ)))
    assert same_day.decision.status == DECLINED      # 39 999,99 + 1,00 > 40 000
    assert next_day.decision.status == APPROVED      # 00:00 - уже новые сутки


def test_repeated_request_returns_same_decision(repo):
    first = run(repo, raw_tx(1))
    again = run(repo, raw_tx(1))
    assert again.duplicate_request and again.txn_id == first.txn_id
    assert len(repo.txns) == 1


def test_same_id_with_other_amount_is_an_error(repo):
    run(repo, raw_tx(1, amount="100.00"))
    again = run(repo, raw_tx(1, amount="900.00"))
    assert again.decision is None and again.conflict and not again.duplicate_request
    assert again.errors == ("операция T-00001 уже принята с другими данными (сумма: принято 100.00, пришло 900.00)",)
    assert len(repo.txns) == 1 and repo.rejected[-1][2] == again.errors[0]


def test_same_id_with_other_client_and_merchant_is_an_error(repo):
    run(repo, raw_tx(1))
    again = run(repo, raw_tx(1, client="CL-002", merchant="ВкусВилл"))
    assert again.conflict
    assert "клиент: принято CL-001, пришло CL-002" in again.errors[0]
    assert "получатель: принято Пятёрочка, пришло ВкусВилл" in again.errors[0]


def test_same_moment_in_other_time_zone_is_still_a_repeat(repo):
    """12:00 по Калининграду и 10:00 UTC - одно и то же время: это повтор, а не другие данные."""
    run(repo, raw_tx(1, ts=NOW.astimezone(TZ)))
    again = run(repo, raw_tx(1, ts=NOW))
    assert again.duplicate_request and not again.errors


class LateRepository(InMemoryRepository):
    """Гонка двух клиентов с одним номером: первая проверка номера ещё не видит операцию другого
    клиента (тот запрос не успел записать её), а к моменту записи она уже есть."""

    def __init__(self, first):
        super().__init__([CLIENT, SMALL], RULES)
        self.first_check = False
        run(self, first)                  # операцию с этим номером уже записал другой запрос
        self.first_check = True

    def find_txn(self, external_id):
        if self.first_check:
            self.first_check = False
            return None
        return super().find_txn(external_id)


def test_same_id_from_two_clients_at_once_is_a_conflict():
    repo = LateRepository(raw_tx(1))
    second = run(repo, raw_tx(1, client="CL-002", amount="500.00"))
    assert second.conflict and second.decision is None and second.txn_id == 1
    assert second.errors[0].startswith("операция T-00001 уже принята с другими данными (клиент: принято CL-001, "
                                       "пришло CL-002")
    assert len(repo.txns) == 1 and repo.rejected[-1][2] == second.errors[0]


def test_same_id_and_same_data_at_once_is_a_repeat():
    repo = LateRepository(raw_tx(1))
    again = run(repo, raw_tx(1))
    assert again.duplicate_request and again.txn_id == 1 and not again.errors


def test_concurrent_requests_with_one_id_from_two_clients():
    """Настоящая гонка в потоках: у клиентов разные блокировки, номер получает только одна операция."""
    repo = InMemoryRepository([CLIENT, SMALL], RULES)
    barrier = threading.Barrier(2)
    find = repo.find_txn

    def find_together(external_id):
        found = find(external_id)
        if not found:
            barrier.wait(timeout=5)      # оба запроса проверили номер до того, как кто-то его записал
        return found

    repo.find_txn = find_together
    results = []
    threads = [threading.Thread(target=lambda c=c: results.append(run(repo, raw_tx(1, client=c))))
               for c in ("CL-001", "CL-002")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(r.conflict for r in results) == [False, True]
    assert len(repo.txns) == 1


def test_invalid_data_goes_to_rejected(repo):
    result = run(repo, raw_tx(1, amount="100.005"))
    assert result.errors == ("в сумме больше двух знаков после запятой",)
    assert repo.rejected[0][0] == "api" and "100.005" in repo.rejected[0][1]
    assert repo.txns == []


def test_unknown_client_goes_to_rejected(repo):
    result = run(repo, raw_tx(1, client="CL-777"))
    assert result.errors == ("клиент CL-777 не найден в справочнике",)
    assert len(repo.rejected) == 1


def test_velocity_series(repo):
    results = [run(repo, raw_tx(i, amount=f"{100 + i}.00", merchant=f"М{i}", ts=NOW + timedelta(seconds=10 * i)),
                   now=NOW + timedelta(minutes=1)).decision.status for i in range(5)]
    assert results == [APPROVED, APPROVED, APPROVED, DECLINED, DECLINED]


def test_velocity_series_sent_in_reverse_time_order(repo):
    """Серия из 6 попыток за 30 с, присланная от поздней к ранней: одобрены только первые 3."""
    results = [run(repo, raw_tx(i, amount=f"{100 + i}.00", merchant=f"М{i}", ts=NOW - timedelta(seconds=5 * i)))
               .decision.status for i in range(6)]
    assert results.count(APPROVED) == 3
    assert results == [APPROVED, APPROVED, APPROVED, DECLINED, DECLINED, DECLINED]


def test_duplicate_sent_before_earlier_copy(repo):
    """Сначала пришла более поздняя операция, затем та же сумма тому же получателю на 30 с раньше."""
    a = run(repo, raw_tx(1, amount="2500.00"))
    b = run(repo, raw_tx(2, amount="2500.00", ts=NOW - timedelta(seconds=30)))
    assert a.decision.status == APPROVED
    assert [h.rule_code for h in b.decision.hits] == ["R07"]


def test_duplicate_after_approval(repo):
    a = run(repo, raw_tx(1, amount="2500.00"))
    b = run(repo, raw_tx(2, amount="2500.00", ts=NOW + timedelta(seconds=30)), now=NOW + timedelta(minutes=1))
    assert a.decision.status == APPROVED
    assert [h.rule_code for h in b.decision.hits] == ["R07"]


def test_concurrent_operations_never_exceed_daily_limit():
    """20 потоков одновременно списывают по 3 000 при дневном лимите 40 000: одобрено ровно 13."""
    repo = InMemoryRepository([SMALL], [r for r in RULES if r.code != "R08"])   # без ограничения частоты
    barrier = threading.Barrier(20)
    results = []

    def worker(i):
        barrier.wait()
        results.append(run(repo, raw_tx(i, client="CL-002", amount="3000.00", merchant=f"М{i}",
                                        ts=NOW - timedelta(seconds=i))).decision.status)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count(APPROVED) == 13
    assert repo.spent("CL-002", NOW - timedelta(days=1), NOW + timedelta(days=1)) == Decimal("39000.00")


@settings(max_examples=60, deadline=None)
@given(st.lists(st.decimals(min_value=Decimal("0.01"), max_value=Decimal("60000"), places=2), min_size=1, max_size=40))
def test_property_approved_sum_never_exceeds_limits(amounts):
    """Для любой последовательности сумм одобренное за сутки не больше дневного лимита,
    а каждая одобренная операция не больше лимита на операцию."""
    repo = InMemoryRepository([CLIENT], [r for r in RULES if r.code not in ("R07", "R08")])
    for i, a in enumerate(amounts):
        run(repo, raw_tx(i, amount=str(a), ts=NOW - timedelta(minutes=i)))
    approved = [tx.amount for _, tx, d in repo.txns if d.status == APPROVED]
    assert sum(approved, Decimal("0")) <= CLIENT.daily_limit
    assert all(a <= CLIENT.per_tx_limit for a in approved)


def test_import_clients_adds_updates_and_rejects(repo):
    rows = [
        (2, {"Код": "CL-001", "Наименование": "ООО «Балтийский берег»", "ЛимитОперации": "60000.00",
             "ДневнойЛимит": "150000.00", "МесячныйЛимит": "1500000.00", "Заблокирован": "Нет"}),
        (3, {"Код": "CL-050", "Наименование": "ООО «Новый»", "ЛимитОперации": "1000.00", "ДневнойЛимит": "2000.00",
             "МесячныйЛимит": "20000.00", "Заблокирован": "Нет"}),
        (4, {"Код": "CL-050", "Наименование": "Дубль", "ЛимитОперации": "1.00", "ДневнойЛимит": "2.00",
             "МесячныйЛимит": "3.00", "Заблокирован": "Нет"}),
        (5, {"Код": "CL-051", "Наименование": "Ошибка", "ЛимитОперации": "5000.00", "ДневнойЛимит": "1000.00",
             "МесячныйЛимит": "20000.00", "Заблокирован": "Нет"}),
    ]
    added, updated, rejected = service.import_clients(rows, repo)
    assert (added, updated) == (1, 1)
    assert rejected == [(4, "код CL-050 повторяется в файле"), (5, "лимит операции больше дневного")]
    assert repo.clients["CL-001"].per_tx_limit == Decimal("60000.00")
    assert service.import_clients(rows[:2], repo)[:2] == (0, 2)    # повторная загрузка не создаёт дублей


def test_time_now_is_utc_aware():
    assert NOW.tzinfo is timezone.utc


# ---------- месячный лимит и операции задним числом ----------

MONTHLY = Client("CL-007", "ООО «Месяц»", Decimal("50000.00"), Decimal("1000000.00"), Decimal("100000.00"))


def test_backdated_operation_sees_later_spending_in_month():
    """Операция задним числом учитывает и более поздние операции месяца: лимит 100 000 не превышается."""
    repo = InMemoryRepository([MONTHLY], RULES)
    for n, day in enumerate((20, 21)):
        assert run(repo, raw_tx(n, client="CL-007", amount="50000.00",
                                ts=datetime(2026, 11, day, 10, tzinfo=TZ))).decision.status == APPROVED
    late = run(repo, raw_tx(9, client="CL-007", amount="50000.00", ts=datetime(2026, 11, 10, 10, tzinfo=TZ)))
    assert late.decision.status == DECLINED
    assert [h.rule_code for h in late.decision.hits] == ["R05"]
    assert repo.spent("CL-007", datetime(2026, 11, 1, tzinfo=TZ), datetime(2026, 12, 1, tzinfo=TZ)) == Decimal(
        "100000.00")


def test_operation_of_previous_month_does_not_use_this_month():
    repo = InMemoryRepository([MONTHLY], RULES)
    run(repo, raw_tx(1, client="CL-007", amount="50000.00", ts=datetime(2026, 11, 20, 10, tzinfo=TZ)))
    run(repo, raw_tx(2, client="CL-007", amount="50000.00", ts=datetime(2026, 11, 21, 10, tzinfo=TZ)))
    older = run(repo, raw_tx(3, client="CL-007", amount="50000.00", ts=datetime(2026, 10, 31, 23, tzinfo=TZ)))
    assert older.decision.status == APPROVED


@settings(max_examples=60, deadline=None)
@given(st.lists(st.tuples(st.integers(min_value=0, max_value=24 * 24 - 1),
                          st.decimals(min_value=Decimal("1000"), max_value=Decimal("50000"), places=2)),
                min_size=1, max_size=15))
def test_property_month_limit_holds_for_any_order_of_time(ops):
    """Операции приходят в любом порядке по времени - одобренное за месяц не больше месячного лимита."""
    repo = InMemoryRepository([MONTHLY], [r for r in RULES if r.code not in ("R07", "R08")])
    for i, (hour, amount) in enumerate(ops):
        run(repo, raw_tx(i, client="CL-007", amount=str(amount),
                         ts=datetime(2026, 11, 1, 1, tzinfo=TZ) + timedelta(hours=hour)))
    approved = [tx.amount for _, tx, d in repo.txns if d.status == APPROVED]
    assert sum(approved, Decimal("0")) <= MONTHLY.monthly_limit


def test_simulate_twice_with_one_seed_gives_no_conflicts(repo):
    """Как два запуска python -m app.main simulate --seed 42 подряд: второй запуск не получает «номер уже
    принят с другими данными», ошибок данных столько же, сколько в первом (только испорченные записи)."""
    def simulate_run(now):
        results = [service.process(raw, repo, tz=TZ, now=now)
                   for raw in simulate.generate(200, ["CL-001", "CL-002"], seed=42, now=now)]
        return sum(r.conflict for r in results), sum(bool(r.errors) for r in results)

    first = simulate_run(NOW - timedelta(minutes=10))
    second = simulate_run(NOW)
    assert first[0] == second[0] == 0
    assert first[1] == second[1] and 0 < second[1] < 200 // 4
